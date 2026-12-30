"""统一 agent 循环：OpenAI toolcall 格式，支持只读工具并行。

并行策略（保守）
- 同一批 tool_calls 全部是只读工具（read_file / list_dir / grep）→ 线程池并发
- 只要出现写操作或 shell/proc → 全部串行（避免竞态）
- done / transfer 单独处理，由调用方决定语义
"""

from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor

from .schema import tool_names
from .utils import clip

READ_ONLY = {"read_file", "list_dir", "grep"}

# 有些模型（尤其非 OpenAI 系）不走原生 tool_calls 字段，而是把调用写成
# <tool_call>{"name": ..., "arguments": {...}}</tool_call> 这样的文本。
# 只认 res["tool_calls"] 会把这些调用整个丢掉，表现就是"agent 什么都没做"。
_TEXT_CALL = re.compile(r"<(?:tool_call|function_call)>\s*(\{.*?\})\s*(?:</(?:tool_call|function_call)>|$)",
                        re.S)
# 变体二：XML 风格，模型把参数写成了 <question>…</question>
_TEXT_XML = re.compile(r"<(?:tool_call|function_call)>\s*<question>\s*([\s\S]*?)\s*(?:</question>|</(?:tool_call|function_call)>|$)",
                       re.I)
# 变体三：<function=submit_question>…</tool_call>
_TEXT_FN = re.compile(r"<function=([A-Za-z_]\w*)>\s*([\s\S]*?)\s*(?:</function>|</tool_call>|$)", re.S)
# 变体四：没有标签，只有 "submit_question\n{\"question\": ...}"
_BARE_CALL = re.compile(r"^\s*(submit_question|submit_answer|submit|done)\s*(\{[\s\S]*\})\s*$", re.S)
# 模型爱自己发明提交工具名，统一映射回 done
# 只保留 done 作为唯一提交/成功工具名。submit 等是旧管线别名，不再归一。
_ALIAS: dict[str, str] = {}

# 成功标志：只有 done 算"完成任务"。正文里写 <tool_call> 不算。
SUCCESS_STOPS = ("done",)


def _normalize_call(call: dict) -> dict:
    """把原生 tool_calls 里的 submit 家族统一映射成 done，便于统一判定。"""
    name = str(call.get("name") or "").lower()
    out = dict(call)
    out["name"] = _ALIAS.get(name, call.get("name"))
    return out


def _calls_from_text(text: str) -> list[dict]:
    out: list[dict] = []
    for i, m in enumerate(_TEXT_CALL.finditer(text or "")):
        try:
            obj = json.loads(m.group(1))
        except Exception:
            continue
        fn = obj.get("function") if isinstance(obj.get("function"), dict) else {}
        name = obj.get("name") or fn.get("name")
        args = obj.get("arguments") or fn.get("arguments") or {}
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except Exception:
                args = {}
        name = _ALIAS.get(str(name).lower(), name)
        if not isinstance(args, dict) or not name:
            continue
        out.append({"id": f"text_{i}", "name": name, "arguments": args,
                    "raw_arguments": json.dumps(args, ensure_ascii=False)})

    # 变体二：<tool_call><question>…</question>，参数只有题面本身
    if not out:
        for i, m in enumerate(_TEXT_XML.finditer(text or "")):
            q = m.group(1).strip()
            if q:
                out.append({"id": f"xml_{i}", "name": "done", "arguments": {"question": q},
                            "raw_arguments": json.dumps({"question": q}, ensure_ascii=False)})
                break

    # 变体三：<function=submit_question>{"question": ...}
    if not out:
        for i, m in enumerate(_TEXT_FN.finditer(text or "")):
            fname = _ALIAS.get(m.group(1).lower(), m.group(1))
            body = m.group(2).strip()
            args: dict = {}
            if body.startswith("{"):
                try:
                    args = json.loads(body)
                except Exception:
                    args = {}
            if not args and body:
                args = {"question": body}
            if fname and args:
                out.append({"id": f"fn_{i}", "name": fname, "arguments": args,
                            "raw_arguments": json.dumps(args, ensure_ascii=False)})
                break

    # 变体四：没有标签，只有 "submit_question\n{...}"
    if not out:
        m = _BARE_CALL.match(text or "")
        if m:
            try:
                args = json.loads(m.group(2))
            except Exception:
                args = {}
            if isinstance(args, dict) and args:
                out.append({"id": "bare_0", "name": _ALIAS.get(m.group(1).lower(), "done"),
                            "arguments": args,
                            "raw_arguments": json.dumps(args, ensure_ascii=False)})
    return out


def _exec(dispatch, call, stop_names: tuple[str, ...] = ()) -> str:
    name = call.get("name") or ""
    # done / transfer 是控制信号，不是真工具，不能丢给沙箱分发
    if name in stop_names:
        return "(已提交)"
    try:
        obs = dispatch(name, call.get("arguments") or {})
    except Exception as exc:  # noqa: BLE001
        obs = f"工具执行异常：{exc}"
    return clip(obs if isinstance(obs, str) else str(obs), 9000)


def tool_loop(
    llm,
    messages: list[dict],
    tools: list[dict],
    dispatch,
    *,
    max_steps: int = 30,
    done_name: str = "done",
    stop_names: tuple[str, ...] = ("done",),
    on_step=None,
    on_assistant=None,
    on_delta=None,
    parallel: bool = True,
    allow_text_calls: bool = False,
) -> dict:
    """跑 agent 循环。

    返回 {messages, steps, content, stop_reason, final_args}
    stop_reason: done | no_tool | max_steps

    allow_text_calls=False（默认）：正文里的 <tool_call> 等伪调用一律忽略，
    只认原生 tool_calls 字段。这样就不会出现"正文写工具调用、字段里又是另一套"的双协议。
    成功标志只有 done 一个名字；submit 等旧别名不再接受。

    on_delta: 可选，(step_idx, channel, text, name) 逐块回调，用于流式显示
    """
    msgs = list(messages)
    steps: list[dict] = []
    content = ""
    final_args = None
    stop_reason = "max_steps"
    valid = set(tool_names_for(tools))

    for step_idx in range(max_steps):
        if on_delta:
            res = llm.chat_stream(
                msgs, tools=tools, tool_choice="auto",
                on_delta=lambda ch, txt, name=None: on_delta(step_idx, ch, txt, name),
            )
        else:
            res = llm.chat(msgs, tools=tools, tool_choice="auto")
        # 生成流陷入机械重复：直接跳过这一轮，不再执行任何工具调用。
        if res.get("loop_detected"):
            stop_reason = "loop"
            break
        # 只认原生 tool_calls；submit 家族归一成 done。
        calls = [_normalize_call(c) for c in (res.get("tool_calls") or [])]
        calls = [c for c in calls if c.get("name") in valid]
        content = res.get("content") or content
        if not calls and allow_text_calls:
            # 显式打开时才解析正文里的伪调用；默认关闭，避免双协议污染。
            calls = [c for c in _calls_from_text(content) if c.get("name") in valid]

        assistant_msg = {"role": "assistant", "content": res.get("content") or ""}
        if res.get("reasoning"):
            assistant_msg["reasoning_content"] = res["reasoning"]
        if calls:
            assistant_msg["tool_calls"] = [
                {
                    "id": c["id"],
                    "type": "function",
                    "function": {"name": c["name"], "arguments": c["raw_arguments"]},
                }
                for c in calls
            ]
        msgs.append(assistant_msg)

        if on_assistant:
            on_assistant(step_idx, res.get("content") or "", res.get("reasoning") or "")

        if not calls:
            stop_reason = "no_tool"
            break

        # ---- 执行
        if parallel and len(calls) > 1 and all(c["name"] in READ_ONLY for c in calls):
            with ThreadPoolExecutor(max_workers=min(4, len(calls))) as pool:
                observations = list(pool.map(lambda c: _exec(dispatch, c, stop_names), calls))
        else:
            observations = []
            for c in calls:
                observations.append(_exec(dispatch, c, stop_names))
                if c["name"] in stop_names:
                    break

        hit_stop = False
        for c, obs in zip(calls, observations):
            msgs.append({"role": "tool", "tool_call_id": c["id"], "content": obs})
            record = {
                "step": step_idx,
                "tool": c["name"],
                "think": res.get("reasoning") or "",
                "name": c["name"],
                "arguments": c.get("arguments") or {},
                "observation": obs,
                "reasoning": res.get("reasoning") or "",
            }
            steps.append(record)
            if on_step:
                on_step(record)
            if c["name"] in stop_names:
                final_args = c.get("arguments") or {}
                stop_reason = c["name"]
                hit_stop = True
        if hit_stop:
            # 补齐未执行的 tool 响应，保证 messages 结构合法（虽然不再发请求）
            for c in calls[len(observations):]:
                msgs.append({"role": "tool", "tool_call_id": c["id"], "content": "(跳过：判定已结束)"})
            break

    return {
        "messages": msgs,
        "steps": steps,
        "content": content,
        "stop_reason": stop_reason,
        "final_args": final_args,
        "final": (final_args or {}),
    }


def tool_names_for(tools: list[dict]) -> list[str]:
    return [((t.get("function") or {}).get("name") or "") for t in tools]
