"""出题 agent：在空目录里搭项目、留缺陷、写题面。

与 chat 的出题不同，这里的产物是「一个真实环境 + 一份题面 + 一份验收脚本」，
后续解题和评审都在这个环境上发生。
"""

from __future__ import annotations

import json
import os

from ....core.env import Workspace, dispatch_tool
from ....core.events import DeltaPump
from ....core.schema import tools_for
from ....core.utils import clip
from .prompt import ASK_SYSTEM, ASK_SYSTEM_DIRECT, CHAIN_HINTS, ask_user_prompt


def _ask_fail(msg: str) -> None:
    err = ValueError(msg)
    err.ask_failed = True
    raise err


import re as _re

_LINE_NO_RE = _re.compile(r"(?m)^\s*\d{1,5}\|\s?")


def _strip_line_numbers(text: str) -> str:
    """剥掉 `   1| ` 这类行号前缀（Workspace.read_file 的格式），
    防止带行号的文本被当成题面。只对行首的行号生效，不动正文里的 `total: 4`。"""
    return _LINE_NO_RE.sub("", text or "")


def run(ctx, tid: str, spec: dict) -> dict:
    env_dir = ctx.task_envdir(tid)
    ws = Workspace(env_dir, timeout=120, tag="askagent")
    chain = str(spec.get("point") or "env_new")
    system = ASK_SYSTEM_DIRECT if chain == "direct" else ASK_SYSTEM
    if spec.get("fullstack"):
        system += (
            "\n\n【联调模式覆盖】本次是前后端联调专项：允许用目标语言标准库起 127.0.0.1 本地 HTTP 服务"
            "（http.server / node http / net/http / HttpServer 等），用 proc 后台启动、curl 或前端 fetch 联通；"
            "数据存内存或本地文件。上面『不依赖网络/外部服务』一条在此仅限『不连外网、不连真实数据库、不引第三方包』，"
            "本地回环互通是允许的，且正是本题要考的核心。仍控制规模、缺陷要能被真实请求观察到。"
        )
    avoid = ctx.recent_title_list()
    topic_stats = ctx.topic_snapshot()
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": ask_user_prompt(spec, avoid, topic_stats)},
    ]
    ctx.bus.stage("ask", f"出题 · {chain} · {CHAIN_HINTS.get(chain, '')[:24]}", task=tid, line="agent")

    # direct 形态不建项目，但题面仍必须走原生提交工具调用产出（chat-toolcall），
    # 不能从正文里抓，否则 40% 的题目绕过提交规则。
    if chain == "direct":
        from ....core.agent_loop import tool_loop

        pump = DeltaPump(ctx.bus, tid, "ask")
        result = tool_loop(
            ctx.ask_llm, messages, tools_for("ask"),
            lambda n, a: dispatch_tool(ws, n, a),
            max_steps=ctx.max_steps, done_name="done",
            on_delta=lambda step, ch, txt, name=None: pump.push(ch, txt, name),
        )
        pump.flush()
        question = _strip_line_numbers(str((result.get("final_args") or {}).get("question") or "").strip())
        # direct 只需要一轮把题面出来即可：模型常把题面写进 question.md 却没调 done 工具。
        # 与非 direct 分支一致，工作目录里已有 question.md 就算交付，不再强制工具提交。
        if not question:
            for name in ("question.md", "_task.md"):
                text = ws.read_text(name)
                if str(text or "").strip():
                    question = _strip_line_numbers(str(text).strip())
                    break
        if not question:
            question = str(result.get("content") or "").strip()
        if not question:
            _ask_fail("出题 agent 既未交付题面、工作目录也没有 question.md")
        _PSEUDO = ("<tool_call>", "<tool call>", "<function=", "tool_name",
                   "<question>", "submit_question")
        if any(mark in question for mark in _PSEUDO):
            _ask_fail("题面含正文形态的工具调用标记")
        ctx.add_title(question)
        ctx.bus.publish("stage", "题面就绪", task=tid, line="agent", stage="ask",
                        data={"question": question[:4000]})
        return {
            "question": question,
            "env_dir": env_dir,
            "files": [],
            "chain": chain,
            "trace": [],
        }

    def on_step(step):
        ctx.bus.publish("stage", f"出题 · {step['name']}", task=tid, line="agent", stage="ask",
                        data={"tool": step["name"],
                              "args": clip(json.dumps(step.get("arguments"), ensure_ascii=False), 600),
                              "obs": clip(step.get("observation"), 3000)})

    # 出题 agent 用 ask 工具集（done 提交题面）；出题过程也流式上屏
    from ....core.agent_loop import tool_loop
    pump = DeltaPump(ctx.bus, tid, "ask")
    result = tool_loop(ctx.ask_llm, messages, tools_for("ask"),
                       lambda n, a: dispatch_tool(ws, n, a),
                       max_steps=ctx.max_steps, done_name="done",
                       on_step=on_step,
                       on_delta=lambda step, ch, txt, name=None: pump.push(ch, txt, name))
    pump.flush()

    # 题面交付：done 开着走提交参数；撤掉后从 question.md / 正文兜底。
    # 出题 agent 若用 read_file 读回题面，内容会带 `   1| ` 行号，统一剥掉。
    question = _strip_line_numbers(str((result["final_args"] or {}).get("question") or "").strip())
    if not question:
        for name in ("question.md", "_task.md"):
            text = ws.read_text(name)  # 原始文本，不带行号；read_file 会带 `   1| ` 前缀污染题面
            if str(text or "").strip():
                question = _strip_line_numbers(str(text).strip())
                break
    if not question:
        question = str(result.get("content") or "").strip()
    # 正文形态的伪调用污染：题面里绝不能出现工具标记。
    _PSEUDO = ("<tool_call>", "<tool call>", "<function=", "tool_name",
               "<question>", "submit_question")
    if any(mark in question for mark in _PSEUDO):
        _ask_fail("题面含正文形态的工具调用标记")

    files = ws.snapshot()
    # direct 形态本来就不该建项目（题面说"空目录，你从零写"），没文件是正常的；
    # 其他形态必须先在环境里搭出项目，否则解题方无题可做。
    if not files and chain != "direct":
        _ask_fail("出题 agent 没有创建任何文件")

    ctx.add_title(question)
    return {
        "question": question,
        "env_dir": env_dir,
        "files": files,
        "chain": chain,
        "trace": result.get("steps") or [],   # 出题轨迹：收集但暂不用于训练
        "note": (result.get("content") or "")[:400],
    }
