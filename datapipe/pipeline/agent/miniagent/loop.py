"""miniagent 主循环。

比通用 tool_loop 多三件事（参考 mini-claude-code 的实现取舍）：
1. 上下文预算管理（压缩旧工具输出 / 丢弃早期轮次）
2. 打转检测（同一工具同一参数连续重复 → 注入提醒）
3. 后端可切换（内置循环 / 外部 CLI）

system prompt 只写准则；工具名只出现在 schema。
"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor

from ....core.schema import DONE_ENABLED
from ....core.utils import clip
from . import cli as cli_backend
from .context import ContextManager, estimate_chars
from .tools import READ_ONLY, build


def _exec(dispatch, call) -> str:
    try:
        obs = dispatch(call["name"], call.get("arguments") or {})
    except Exception as exc:  # noqa: BLE001
        obs = f"工具执行异常：{exc}"
    return clip(obs if isinstance(obs, str) else str(obs), 9000)


def _sig(call) -> str:
    try:
        return call["name"] + ":" + json.dumps(call.get("arguments") or {}, ensure_ascii=False, sort_keys=True)
    except Exception:
        return call["name"]


def run(ctx, env_dir: str, question: str, *, system: str, max_steps: int = 40,
        on_step=None, on_delta=None, backend: str = "internal", cli_cfg: dict | None = None,
        cm_max_chars: int = 120_000, keep_recent: int = 10) -> dict:
    # 外部 CLI 后端
    if backend == "cli" and cli_backend.available(cli_cfg):
        out = cli_backend.run(env_dir, question, cli_cfg or {})
        out["stop_reason"] = "cli"
        return out

    ws, tools, dispatch = build(env_dir, agent="solve")
    cm = ContextManager(max_chars=cm_max_chars, keep_recent=keep_recent)
    messages: list[dict] = [
        {"role": "system", "content": system},
        {"role": "user", "content": question},
    ]
    trace: list[dict] = []
    final = ""
    stop_reason = "max_steps"
    recent_sigs: list[str] = []
    steps = 0
    submit_reminders = 0
    MAX_SUBMIT_REMINDERS = 3

    for step_idx in range(max_steps):
        messages = cm.maybe_compress(messages)
        if on_delta:
            res = ctx.solve_llm.chat_stream(
                messages, tools=tools, tool_choice="auto",
                on_delta=lambda ch, txt, name=None: on_delta(ch, txt, name))
        else:
            res = ctx.solve_llm.chat(messages, tools=tools, tool_choice="auto")
        # 推理流机械重复：跳过这轮，不继续烧 token。
        if res.get("loop_detected"):
            stop_reason = "loop"
            break
        calls = res.get("tool_calls") or []

        assistant = {"role": "assistant", "content": res.get("content") or ""}
        if res.get("reasoning"):
            assistant["reasoning_content"] = res["reasoning"]
        if calls:
            assistant["tool_calls"] = [
                {"id": c["id"], "type": "function",
                 "function": {"name": c["name"], "arguments": c["raw_arguments"]}}
                for c in calls
            ]
        messages.append(assistant)
        if res.get("content"):
            final = res["content"]

        if not calls:
            # 撤 done 模式：正文结论 = 模型自己收尾，自然终止；空回合直接进下一轮。
            if not DONE_ENABLED:
                if (res.get("content") or "").strip():
                    stop_reason = "text_end"
                    break
                continue
            # 有 done 时：没有工具调用（包括空回合）都不算完成，提醒循环直到提交或上限。
            if submit_reminders < MAX_SUBMIT_REMINDERS:
                submit_reminders += 1
                messages.append({
                    "role": "user",
                    "content": "请用一句话总结你做了什么、验证结果如何，并通过提交工具把这句话作为最终答复交付；不要只输出空白或正文结论。",
                })
                continue
            stop_reason = "no_tool"
            break

        # 只读工具并发，其余串行
        if len(calls) > 1 and all(c["name"] in READ_ONLY for c in calls):
            with ThreadPoolExecutor(max_workers=min(4, len(calls))) as pool:
                observations = list(pool.map(lambda c: _exec(dispatch, c), calls))
        else:
            observations = []
            for c in calls:
                # done 是终止信号，不是工具：不交给 dispatch，否则会记成"未知工具"
                if c["name"] == "done":
                    observations.append("(已提交)")
                    break
                observations.append(_exec(dispatch, c))

        hit_done = False
        for c, obs in zip(calls, observations):
            steps += 1
            # 打转提醒
            sig = _sig(c)
            recent_sigs = (recent_sigs + [sig])[-6:]
            if recent_sigs.count(sig) >= 3 and sig not in ("done:", ):
                obs = obs + "\n\n[提醒] 你已经用相同参数调用同一个工具多次，结果不会变。换一种方式，或先总结当前已知信息。"
            messages.append({"role": "tool", "tool_call_id": c["id"], "content": obs})

            record = {
                "step": steps,
                "tool": c["name"],
                "think": clip(res.get("reasoning"), 2000),
                "name": c["name"],
                "arguments": c.get("arguments") or {},
                "observation": clip(obs, 4000),
                "reasoning": clip(res.get("reasoning"), 2000),
            }
            trace.append(record)
            if on_step:
                on_step(record)
            if c["name"] == "done":
                args = c.get("arguments") or {}
                final = str(args.get("result") or args.get("answer") or "").strip() or final
                stop_reason = "done"
                hit_done = True

        if hit_done:
            for c in calls[len(observations):]:
                messages.append({"role": "tool", "tool_call_id": c["id"], "content": "(跳过：任务已结束)"})
            break

    return {
        "backend": "internal",
        "messages": messages,
        "trace": trace,
        "final": final,
        "stop_reason": stop_reason,
        "success": stop_reason == "done",
        "steps": steps,
        "context": {"chars": estimate_chars(messages), **cm.stats},
        "files": ws.snapshot(),
    }
