"""toolcall 管线调度。

一个任务 = 一个环境：
    造环境（make_env_agent） → 出题（make_toolcall，多题 + 骨架）
    → 每题采样若干解答（多解答） → 验证器重放 → judge → 落盘

环境只造一次；同一环境的多道题共享它。grpo 的多次采样在题内进行。
"""

from __future__ import annotations

import json
import os
import time

from ...core.env import Workspace
from ...core.utils import clip, ensure_dir, write_json
from ..base import RunContext
from . import make_env_agent
from .judge import judge_question
from .make_toolcall import run as make_questions
from .prompt import SOLVE_SYSTEM
from .verifier import call_tool, load_module, load_schema, verify


# ---------------------------------------------------------------- 解题

def solve_question(ctx: RunContext, tid: str, env_dir: str, q: dict) -> tuple[list[dict], list[dict], str]:
    """按题目骨架跑工具调用轨迹。非 agent：工具是本地模拟实现。"""
    schema = load_schema(env_dir)
    mod = load_module(env_dir)

    turns = q.get("turns") or [q["question"]]
    messages = [{"role": "system", "content": SOLVE_SYSTEM}]
    trace: list[dict] = []
    final_answer = ""

    for turn_idx, user_text in enumerate(turns):
        messages.append({"role": "user", "content": user_text})
        for step_idx in range(ctx.solve_max_steps):
            res = ctx.solve_llm.chat(messages, tools=schema)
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
                final_answer = res["content"]
            if not calls:
                break
            for c in calls:
                ok, obs = call_tool(mod, c["name"], c.get("arguments") or {})
                messages.append({"role": "tool", "tool_call_id": c["id"], "content": obs})
                trace.append({
                    "turn": turn_idx,
                    "step": step_idx,
                    "name": c["name"],
                    "arguments": c.get("arguments") or {},
                    "observation": obs,
                    "ok": ok,
                })
                ctx.bus.publish("stage", f"解答 · {q['id']} · {c['name']} {'✓' if ok else '✗'}",
                                task=tid, line="toolcall", stage="solve",
                                data={"tool": c["name"],
                                      "args": clip(json.dumps(c.get("arguments"), ensure_ascii=False), 260),
                                      "obs": clip(obs, 400)})
    return messages, trace, final_answer


def render_trace(trace: list[dict]) -> str:
    parts = []
    for i, rec in enumerate(trace, 1):
        parts.append(
            f"[{i}] (第{rec.get('turn', 0) + 1}轮) {rec['name']}"
            f"({json.dumps(rec.get('arguments'), ensure_ascii=False)})\n"
            f"    -> {clip(rec.get('observation'), 700)}"
        )
    return "\n".join(parts) if parts else "(没有工具调用)"


def _coverage(trace: list[dict], must_call: list[str]) -> dict:
    used = {r["name"] for r in trace if r.get("ok")}
    missing = [m for m in must_call if m not in used]
    return {
        "must_call": must_call,
        "used": sorted(used),
        "missing": missing,
        "ratio": round((len(must_call) - len(missing)) / len(must_call), 4) if must_call else 1.0,
    }


# ---------------------------------------------------------------- 主流程

def run_task(ctx: RunContext, task: dict, sample_idx: int):
    tid = task["id"]
    spec = task["spec"]

    # 1. 造环境
    ctx.bus.stage("ask", f"造环境 · {task['desc']}", task=tid, line="toolcall")
    env = make_env_agent.run(ctx, tid, spec)
    env_dir = env["env_dir"]

    # 2. 出题（多题 + 骨架）
    questions = make_questions(ctx, tid, env_dir, spec)

    # 3. 每题 × 多解答
    per_q = 1 if ctx.mode == "sft" else ctx.grpo_samples
    samples = []
    for q in questions:
        for r in range(per_q):
            sid = f"{tid}#{q['id']}" + (f"-r{r}" if per_q > 1 else "")
            ctx.bus.stage("solve", f"解答 · {q['id']} · {q['mode']} · #{r + 1}", task=sid, line="toolcall")
            messages, trace, final_answer = solve_question(ctx, sid, env_dir, q)

            objective = verify(env_dir, trace, final_answer)
            cov = _coverage(trace, q["must_call"])
            objective["coverage"] = cov
            objective["ratio"] = round(0.75 * float(objective["ratio"]) + 0.25 * cov["ratio"], 4)
            if cov["missing"]:
                objective["pass"] = False
            ctx.bus.stage("judge", f"验证 · {objective['detail']}", task=sid, line="toolcall",
                          data={"objective": {k: objective.get(k) for k in ("pass", "ratio", "detail")},
                                "coverage": cov})

            artifact = "\n".join([
                "## 题目",
                q["question"],
                "",
                "## 多轮骨架",
                json.dumps(q.get("turns"), ensure_ascii=False, indent=2),
                "",
                "## 期望结论（出题人给出，供比对）",
                q.get("expected") or "(无)",
                "",
                "## 必须调用的工具",
                json.dumps(q.get("must_call") or [], ensure_ascii=False),
                "",
                "## 工具调用轨迹",
                render_trace(trace),
                "",
                "## 最终答复",
                final_answer or "(无)",
                "",
                "## 验证器报告",
                objective["detail"],
                "",
                f"## 工具覆盖\n{json.dumps(cov, ensure_ascii=False)}",
            ])

            ws = Workspace(env_dir, timeout=60, tag="tc")
            ws.write_file(f"_trace_{q['id']}.json", json.dumps(trace, ensure_ascii=False, indent=2))
            ws.write_file(f"_answer_{q['id']}.md", final_answer or "")

            judged = judge_question(
                ctx, tid=sid,
                task={"question": q["question"], "reference": q.get("reference") or "",
                      "meta": {"spec": spec, "expected": q.get("expected"),
                               "must_call": q.get("must_call"), "question_id": q["id"],
                               "schema": env["schema"]}},
                artifact_text=artifact,
                objective=objective,
                env_dir=env_dir,
            )
            verdict, reward = judged["judge"], judged["reward"]
            ctx.bus.stage("judge", f"{q['id']} · {reward['reward']:.1f} 分 · {verdict.get('mode')}",
                          task=sid, line="toolcall",
                          data={"score": reward["reward"], "mode": verdict.get("mode"),
                                "reason": clip(verdict.get("reason"), 600)})

            samples.append({
                "id": sid,
                "line": "toolcall",
                "mode": ctx.mode,
                "model": ctx.model_name,
                "meta": {
                    "group_id": f"{tid}#{q['id']}",
                    "candidate_index": r,
                         "spec": spec, "question": q, "tools": env["tools"],
                         "scenario": env["meta"].get("scenario", "")},
                "question": q["question"],
                "turns": len(q.get("turns") or [q.get("question") or ""]),
                "turn_mode": q.get("mode") or (
                    "multi" if len(q.get("turns") or []) > 1 else "single"),
                "reference": q.get("reference") or "",
                "messages": messages,
                "trace": trace,
                "final_answer": final_answer,
                "objective": objective,
                "judge": verdict,
                "reward": reward,
                "ts": time.time(),
            })
    return samples


def run(ctx: RunContext) -> dict:
    ctx.internal_sampling = True
    return ctx.execute(run_task)
