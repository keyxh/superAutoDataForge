"""OpenAI 兼容 LLM 客户端（httpx 手写，不依赖 openai 包）。

设计要点
- trust_env=False：本机 HTTP_PROXY 指向未启动的 127.0.0.1:7890，httpx 默认读环境变量
  会把所有请求转到死代理 → 表现为 TCP 能连、HTTP 报 10061。必须显式关掉。
- 内建 RPM 限流 + 并发信号量（thread）。
- 解析 reasoning_content / reasoning（think 格式），保留原始 arguments 字符串。
- 429/5xx/超时 指数退避重试；400 且带 max_tokens 时降级重发一次。
"""

from __future__ import annotations

import json
import random
import threading
import time
from collections import Counter, deque
from typing import Any

import httpx

from .utils import extract_json, log


class LLMError(RuntimeError):
    pass


# 循环检测总开关：12-03 用户要求暂时关闭，让模型自己跑。
# 原因：reasoning 里写代码草稿/长推理时合法重复会被误杀。要恢复改回 True。
LOOP_DETECT_ENABLED = False


def _looks_like_loop(text: str, *, window: int = 2400, min_hits: int = 8) -> bool:
    """检测生成流里短片段被机械重复的情况（例如状态名来回刷）。"""
    if not LOOP_DETECT_ENABLED:
        return False
    s = text[-window:]
    if len(s) < 240:
        return False
    for n in (12, 20, 32, 48, 64):
        if len(s) <= n:
            continue
        counts = Counter(s[i:i + n] for i in range(len(s) - n + 1))
        top = counts.most_common(1)
        if top and top[0][1] >= min_hits:
            return True
    return False


def _gen_id(prefix: str = "call") -> str:
    return f"{prefix}_{random.randint(100000, 999999)}"


def _parse_message(data: dict) -> dict:
    choices = data.get("choices") or []
    if not choices:
        raise LLMError(f"响应缺少 choices：{str(data)[:300]}")
    ch = choices[0]
    msg = ch.get("message") or {}
    content = msg.get("content")
    if isinstance(content, list):  # 少数实现返回分段数组
        content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
    content = content or ""
    reasoning = msg.get("reasoning_content") or msg.get("reasoning") or ""

    calls = []
    for i, tc in enumerate(msg.get("tool_calls") or []):
        fn = tc.get("function") or {}
        raw_args = fn.get("arguments")
        if isinstance(raw_args, str):
            try:
                parsed = json.loads(raw_args) if raw_args.strip() else {}
            except Exception:
                parsed = {"_raw": raw_args}
            raw_str = raw_args
        elif isinstance(raw_args, dict):
            parsed = raw_args
            raw_str = json.dumps(raw_args, ensure_ascii=False)
        else:
            parsed, raw_str = {}, "{}"
        calls.append({
            "id": tc.get("id") or _gen_id(f"call{i}"),
            "name": fn.get("name") or "",
            "arguments": parsed if isinstance(parsed, dict) else {"value": parsed},
            "raw_arguments": raw_str,
        })

    return {
        "content": content,
        "reasoning": reasoning or "",
        "tool_calls": calls,
        "finish_reason": ch.get("finish_reason"),
        "usage": data.get("usage") or {},
        "raw": data,
    }


class _Slot:
    """占一个并发额度，同时记录 in-flight，供调度器挑最闲实例。"""

    __slots__ = ("llm",)

    def __init__(self, llm):
        self.llm = llm

    def __enter__(self):
        self.llm._sem.acquire()
        with self.llm._inflight_lock:
            self.llm._inflight += 1
        return self

    def __exit__(self, *exc):
        with self.llm._inflight_lock:
            self.llm._inflight -= 1
        self.llm._sem.release()
        return False


class LLM:
    def __init__(self, cfg: dict | None = None, *, tag: str = "llm", sem=None, **overrides):
        cfg = dict(cfg or {})
        cfg.update({k: v for k, v in overrides.items() if v is not None})
        self.base_url = str(cfg.get("base_url") or "").rstrip("/")
        self.api_key = cfg.get("api_key") or ""
        self.model = cfg.get("model") or ""
        self.timeout = float(cfg.get("timeout") or 180)
        self.temperature = float(cfg.get("temperature") if cfg.get("temperature") is not None else 0.7)
        self.max_tokens = cfg.get("max_tokens")
        self.rpm = int(cfg.get("rpm") or 0)
        self.thread = max(1, int(cfg.get("thread") or 8))
        # 该端点最多能同时跑几个请求（上游额度）。轮转调度用它做"忙碌比例"。
        self.capacity = max(1, int(cfg.get("concurrency") or self.thread))
        self.tag = tag
        if not self.base_url:
            raise LLMError("api.base_url 未配置")
        if not self.model:
            raise LLMError("api.model 未配置")

        # pool 模式下由 ModelPool 传入跨角色共享的信号量：同一个上游端点
        #（base_url + model）的总并发被限制在 concurrency 以内，避免 ask/judge
        # 各自以为还有额度、合起来打穿上游。
        self._sem = sem if sem is not None else threading.Semaphore(self.thread)
        self._inflight = 0
        self._inflight_lock = threading.Lock()
        self._rpm_lock = threading.Lock()
        self._calls: deque[float] = deque()
        # 限流倒计时：同一端点共享一个 ticker，避免多线程刷屏。
        self._rpm_state_lock = threading.Lock()
        self._rpm_last_tick = float("-inf")
        self._rpm_wait_until = 0.0
        self._client = httpx.Client(
            trust_env=False,
            timeout=httpx.Timeout(self.timeout, connect=20.0),
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            limits=httpx.Limits(max_connections=max(8, self.thread * 2),
                                max_keepalive_connections=max(4, self.thread)),
        )
        self.stats = {"calls": 0, "errors": 0, "in_tokens": 0, "out_tokens": 0}
        self._stats_lock = threading.Lock()

    def _slot(self):
        return _Slot(self)

    @property
    def inflight(self) -> int:
        """当前正在跑的请求数。调度器用它挑最闲的实例。"""
        with self._inflight_lock:
            return self._inflight

    # ------------------------------------------------------------ 限流
    @property
    def rpm_state(self) -> dict:
        """当前限流状态，便于看板/日志展示倒计时。"""
        with self._rpm_state_lock:
            remaining = max(0.0, self._rpm_wait_until - time.time()) if self._rpm_wait_until else 0.0
            return {
                "rpm": self.rpm,
                "waiting": remaining > 0,
                "remaining": round(remaining, 1),
                "resets_at": self._rpm_wait_until,
            }

    def _wait_rpm(self) -> None:
        if self.rpm <= 0:
            return
        while True:
            with self._rpm_lock:
                now = time.time()
                while self._calls and now - self._calls[0] > 60.0:
                    self._calls.popleft()
                if len(self._calls) < self.rpm:
                    self._calls.append(now)
                    with self._rpm_state_lock:
                        self._rpm_wait_until = 0.0
                    return
                wait = 60.0 - (now - self._calls[0]) + 0.05
            # 同一端点最多每 5 秒打一条倒计时，既看得到进度又不刷屏。
            with self._rpm_state_lock:
                self._rpm_wait_until = now + wait
                if now - self._rpm_last_tick >= 5.0:
                    self._rpm_last_tick = now
                    remaining = max(0.0, self._rpm_wait_until - time.time())
                    reset = time.strftime("%H:%M:%S", time.localtime(self._rpm_wait_until))
                    log(f"{self.tag} RPM {self.rpm}/min 限速中，剩 {remaining:.1f}s（约 {reset} 恢复）", "llm")
            time.sleep(max(0.05, wait))

    # ------------------------------------------------------------ 主调用
    def chat(
        self,
        messages: list[dict],
        *,
        tools: list[dict] | None = None,
        tool_choice: str | dict | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        retries: int = 3,
        extra: dict | None = None,
    ) -> dict:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": self.temperature if temperature is None else temperature,
        }
        mt = max_tokens or self.max_tokens
        if mt:
            payload["max_tokens"] = int(mt)
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = tool_choice or "auto"
        if extra:
            payload.update(extra)

        url = f"{self.base_url}/chat/completions"
        last_err: Exception | None = None
        for attempt in range(retries + 1):
            self._wait_rpm()
            try:
                with self._slot():
                    resp = self._client.post(url, json=payload)
                if resp.status_code >= 400:
                    body = resp.text[:600]
                    if resp.status_code == 400 and "max_tokens" in payload:
                        payload.pop("max_tokens", None)
                        log(f"{self.tag} 400 降级去 max_tokens 重试", "llm")
                        continue
                    raise LLMError(f"HTTP {resp.status_code}: {body}")
                data = resp.json()
                result = _parse_message(data)
                # 只对 reasoning 做循环检测；content 是代码/正文，合法重复多，不检测。
                if _looks_like_loop(result.get("reasoning") or ""):
                    result["loop_detected"] = True
                    log(f"{self.tag} 检测到重复循环，跳过该请求", "llm")
                with self._stats_lock:
                    self.stats["calls"] += 1
                    usage = data.get("usage") or {}
                    self.stats["in_tokens"] += int(usage.get("prompt_tokens") or 0)
                    self.stats["out_tokens"] += int(usage.get("completion_tokens") or 0)
                return result
            except Exception as exc:  # noqa: BLE001
                last_err = exc
                with self._stats_lock:
                    self.stats["errors"] += 1
                if attempt >= retries:
                    break
                delay = min(20.0, 1.2 * (2 ** attempt) + random.random())
                log(f"{self.tag} 调用失败({attempt + 1}/{retries + 1})，{delay:.1f}s 后重试：{exc}", "llm")
                time.sleep(delay)
        raise LLMError(f"{self.tag} 调用最终失败：{last_err}")

    # ------------------------------------------------------------ 流式
    def chat_stream(
        self,
        messages: list[dict],
        *,
        tools: list[dict] | None = None,
        tool_choice: str | dict | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        on_delta=None,
        retries: int = 2,
        extra: dict | None = None,
    ) -> dict:
        """流式调用：逐块回调 on_delta(channel, text, name)。

        channel: say（正文）/ reason（思考）/ tool（工具参数片段）
        返回结构与 chat 一致，便于上层无感切换。
        """
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": self.temperature if temperature is None else temperature,
            "stream": True,
        }
        mt = max_tokens or self.max_tokens
        if mt:
            payload["max_tokens"] = int(mt)
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = tool_choice or "auto"
        if extra:
            payload.update(extra)

        url = f"{self.base_url}/chat/completions"
        last_err: Exception | None = None
        for attempt in range(retries + 1):
            self._wait_rpm()
            try:
                content: list[str] = []
                reasoning: list[str] = []
                slots: dict[int, dict] = {}
                finish = None
                stream_buf = ""
                loop_detected = False
                with self._slot():
                    with self._client.stream("POST", url, json=payload) as resp:
                        if resp.status_code >= 400:
                            body = resp.read().decode("utf-8", "replace")[:600]
                            raise LLMError(f"HTTP {resp.status_code}: {body}")
                        for raw in resp.iter_lines():
                            line = raw.strip()
                            if not line:
                                continue
                            if line.startswith("data:"):
                                line = line[5:].strip()
                            if line == "[DONE]":
                                break
                            try:
                                obj = json.loads(line)
                            except Exception:
                                continue
                            choices = obj.get("choices") or []
                            if not choices:
                                continue
                            ch = choices[0]
                            finish = ch.get("finish_reason") or finish
                            delta = ch.get("delta") or {}
                            rc = delta.get("reasoning_content") or delta.get("reasoning")
                            if rc:
                                reasoning.append(rc)
                                if on_delta:
                                    on_delta("reason", rc, None)
                            text = delta.get("content")
                            if text:
                                content.append(text)
                                if on_delta:
                                    on_delta("say", text, None)
                            if rc:
                                # 只对 reasoning 通道做循环检测；content 是代码/正文，
                                # 合法重复片段很多（HTML/CSS 标签、样式），不能按推理循环掐。
                                stream_buf = (stream_buf + rc)[-4800:]
                                if _looks_like_loop(stream_buf):
                                    loop_detected = True
                                    log(f"{self.tag} 检测到重复循环，提前终止该流", "llm")
                                    break
                            for tc in delta.get("tool_calls") or []:
                                idx = int(tc.get("index") or 0)
                                slot = slots.setdefault(idx, {"id": "", "name": "", "args": ""})
                                if tc.get("id"):
                                    slot["id"] = tc["id"]
                                fn = tc.get("function") or {}
                                if fn.get("name"):
                                    slot["name"] = fn["name"]
                                frag = fn.get("arguments")
                                if frag:
                                    slot["args"] += frag
                                    if on_delta:
                                        on_delta("tool", frag, slot["name"])
                calls = []
                for idx in sorted(slots):
                    s = slots[idx]
                    raw_args = s["args"]
                    try:
                        parsed = json.loads(raw_args) if raw_args.strip() else {}
                    except Exception:
                        parsed = {"_raw": raw_args}
                    calls.append({
                        "id": s["id"] or _gen_id(f"call{idx}"),
                        "name": s["name"] or "",
                        "arguments": parsed if isinstance(parsed, dict) else {"value": parsed},
                        "raw_arguments": raw_args,
                    })
                with self._stats_lock:
                    self.stats["calls"] += 1
                return {
                    "content": "".join(content),
                    "reasoning": "".join(reasoning),
                    "tool_calls": calls,
                    "finish_reason": finish,
                    "loop_detected": loop_detected,
                    "usage": {},
                    "raw": {},
                }
            except Exception as exc:  # noqa: BLE001
                last_err = exc
                with self._stats_lock:
                    self.stats["errors"] += 1
                if attempt >= retries:
                    break
                delay = min(15.0, 1.2 * (2 ** attempt) + random.random())
                log(f"{self.tag} 流式失败({attempt + 1}/{retries + 1})，{delay:.1f}s 后重试：{exc}", "llm")
                time.sleep(delay)
        raise LLMError(f"{self.tag} 流式调用最终失败：{last_err}")

    # ------------------------------------------------------------ 便捷
    def ask(self, system: str, user: str, **kw) -> str:
        msgs = []
        if system:
            msgs.append({"role": "system", "content": system})
        msgs.append({"role": "user", "content": user})
        return self.chat(msgs, **kw)["content"]

    def ask_json(self, system: str, user: str, *, retries: int = 2, **kw) -> dict:
        msgs = []
        if system:
            msgs.append({"role": "system", "content": system})
        msgs.append({"role": "user", "content": user})
        last = ""
        for _ in range(retries + 1):
            res = self.chat(msgs, **kw)
            last = res["content"]
            obj = extract_json(last)
            if isinstance(obj, dict):
                return obj
            msgs = msgs + [
                {"role": "assistant", "content": last or ""},
                {"role": "user", "content": "这不是合法 JSON。只输出一个 JSON 对象，不要解释，不要 markdown 代码块。"},
            ]
        raise LLMError(f"无法解析 JSON：{last[:400]}")

    def close(self):
        try:
            self._client.close()
        except Exception:
            pass
