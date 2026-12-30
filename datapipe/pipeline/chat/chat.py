"""chat / chatcode 管线主体。

生成是分步的（用户要求：不要一次性生成整段对话）：
    骨架 → 第 1 轮问题 → 第 1 轮答案（含 COT） → 第 2 轮问题 → 第 2 轮答案 → ...
                ↑ 每一步都单独调用、单独发事件、增量落盘

职责划分：
- 骨架 make_skeleton：只规划走向（每轮意图）
- 问题 ask_first / ask_next：第 1 轮由出题模型出题并给参考；后续轮按意图实例化
- 答案 answer_round：解题模型作答，保留 think
- 评审 judge_sample：统一 judge（能跑就写测试，跑不了 transfer 直审）
"""

from __future__ import annotations

import json
import os
import re
import time

from ...core.env import Workspace
from ...core.events import DeltaPump
from ...core.extract import materialize_code
from ...core.utils import clip, ensure_dir, write_json
from ..base import RunContext
from .judge.agent import judge_sample, page_source
from .prompt import (ASK_FIRST_SYSTEM, ASK_FIRST_SYSTEM_CODE, SIMULATE_USER_SYSTEM,
                     SKELETON_SYSTEM, SOLVE_SYSTEM, SOLVE_SYSTEM_CODE, ask_first_prompt,
                     next_question_prompt, skeleton_user)


# ---------------------------------------------------------------- 骨架

def make_skeleton(ctx: RunContext, spec: dict) -> dict:
    """单轮返回空骨架；多轮让模型规划走向（需求递进 + 转折）。"""
    if not spec.get("multi"):
        return {"mode": "single", "turns": [], "twist": ""}
    try:
        obj = ctx.ask_llm.ask_json(SKELETON_SYSTEM, skeleton_user(spec),
                                   temperature=ctx.t_ask, retries=2)
        turns = obj.get("turns") if isinstance(obj.get("turns"), list) else []
        turns = [t for t in turns if isinstance(t, dict) and t.get("user_intent")][:4]
        if len(turns) < 2:
            raise ValueError("骨架轮数不足")
        return {"mode": "multi", "turns": turns, "twist": str(obj.get("twist") or "")}
    except Exception:
        n = max(2, min(4, int(spec.get("turns") or 3)))
        turns = [{"user_intent": "提出主要需求", "assistant_should": "给出完整可执行的方案"}]
        for i in range(1, n):
            turns.append({
                "user_intent": "追加约束或追问边界情况" if i < n - 1 else "要求按新约束给最终版本",
                "assistant_should": "在保留前文结论的前提下补充或修正",
            })
        return {"mode": "multi", "turns": turns, "twist": ""}


# ---------------------------------------------------------------- 问题

def ask_first(ctx: RunContext, line: str, spec: dict, skeleton: dict) -> dict:
    """第 1 轮：出题 + 参考 + 评分要点（只出这一轮）。"""
    system = ASK_FIRST_SYSTEM_CODE if line == "chatcode" else ASK_FIRST_SYSTEM
    obj = ctx.ask_llm.ask_json(system, ask_first_prompt(line, spec, skeleton),
                               temperature=ctx.t_ask, retries=2)
    question = str(obj.get("question") or "").strip()
    if not question:
        # 兜底：模型有时把出题包成工具调用结构 {"name": "submit", "arguments": {"question": …}}，
        # 或者干脆多套一层 {"function": {...}}，都往下挖一层再取。
        for key in ("arguments", "parameters", "function"):
            inner = obj.get(key)
            if isinstance(inner, dict):
                question = str(inner.get("question") or inner.get("text") or "").strip()
                if question:
                    break
    if not question:
        raise ValueError("第 1 轮出题缺少 question")
    return {
        "question": question,
        "reference": str(obj.get("reference") or ""),
        "test_points": [str(t) for t in (obj.get("test_points") or [])][:8],
        "difficulty": int(obj.get("difficulty") or 3),
    }


def ask_next(ctx: RunContext, skeleton: dict, index: int, messages: list[dict]) -> str:
    """第 i 轮（i>=1）：按骨架意图 + 已有对话，生成真实用户原话。"""
    turns = skeleton.get("turns") or []
    intent = turns[index].get("user_intent") if index < len(turns) else "继续追问一个相关问题"
    history = []
    for m in messages:
        role = "用户" if m.get("role") == "user" else "助手"
        history.append(f"{role}：{m.get('content') or ''}")
    try:
        text = ctx.ask_llm.chat(
            [{"role": "system", "content": SIMULATE_USER_SYSTEM},
             {"role": "user", "content": next_question_prompt(
                 clip("\n".join(history), 6000), str(intent), index + 1)}],
            temperature=ctx.t_ask,
        )["content"].strip()
    except Exception:
        text = ""
    # 同样的污染：模型可能回 <tool_call>{"question": …} 或 <question>…</question>，
    # 这里剥一层，只留用户真正会说的话
    if text and ("<tool_call>" in text or "<question>" in text or '"question"' in text):
        from datapipe.core.agent_loop import _calls_from_text
        calls = _calls_from_text(text)
        if calls:
            text = str((calls[0].get("arguments") or {}).get("question") or "").strip() or text
        else:
            m = re.search(r"<question>\s*([\s\S]*?)\s*(?:</question>|$)", text, re.I)
            if m and m.group(1).strip():
                text = m.group(1).strip()
    return text or str(intent)


# ---------------------------------------------------------------- 答案

def answer_round(ctx: RunContext, messages: list[dict], question: str, *,
                 code_mode: bool = False, task_id: str = "", phase: str = "solve") -> dict:
    """一轮作答，返回 {content, reasoning}（reasoning 即 COT）。流式推送。"""
    system = SOLVE_SYSTEM_CODE if code_mode else SOLVE_SYSTEM
    if ctx.answer_skill:
        system = system + "\n\n## 参考技能 / 规范\n" + ctx.answer_skill
    req = [{"role": "system", "content": system}] + [
        {"role": m["role"], "content": m["content"]} for m in messages
    ] + [{"role": "user", "content": question}]

    pump = DeltaPump(ctx.bus, task_id, phase)
    res = ctx.solve_llm.chat_stream(req, temperature=ctx.t_solve, on_delta=pump.push)
    pump.flush()
    # 两种空交付都要重试：
    # a) 完全空流（请求成功但一个 token 都没回来，实测约 9%）；
    # b) 模型把代码/正文全写进思考后直接停（content 空、reasoning 有货）——
    #    拿去评审只会被判"交付物为空/没有 html 文档"，纯浪费。
    for attempt in range(2):
        if (res.get("content") or "").strip():
            break
        ctx.bus.stage("solve", f"空正文，重试第 {attempt + 1} 次", task=task_id, line="chatcode" if code_mode else "chat")
        pump2 = DeltaPump(ctx.bus, task_id, phase + f"-retry{attempt + 1}")
        res2 = ctx.solve_llm.chat_stream(req, temperature=ctx.t_solve, on_delta=pump2.push)
        pump2.flush()
        if (res2.get("content") or "").strip():
            res = res2
    return {"content": res["content"], "reasoning": res.get("reasoning") or ""}


def render_conversation(messages: list[dict]) -> str:
    parts = []
    for m in messages:
        role = {"user": "用户", "assistant": "助手", "system": "系统"}.get(m.get("role"), m.get("role"))
        parts.append(f"### {role}\n{m.get('content') or ''}")
        if m.get("reasoning_content"):
            parts.append(f"<details><summary>思考过程</summary>\n\n{m['reasoning_content']}\n\n</details>")
    return "\n\n".join(parts)


def flush_partial(work_dir: str, messages: list[dict], meta: dict) -> None:
    """每轮结束增量落盘，进程中断也能看到已生成的部分。"""
    try:
        write_json(os.path.join(work_dir, "partial.json"),
                   {"messages": messages, **meta, "updated": time.time()})
    except Exception:
        pass


# ---------------------------------------------------------------- 主流程

def run_task(ctx: RunContext, task: dict, sample_idx: int) -> dict:
    spec = task["spec"]
    # chat 管线按题材分流：code_mode 为真走 chatcode（写代码），否则纯 chat（对话）。
    line = "chatcode" if spec.get("code_mode") else "chat"
    tid = task["id"] if sample_idx == 0 else f"{task['id']}#{sample_idx}"

    # 1. 骨架
    ctx.bus.stage("ask", f"骨架 · {task['desc']}", task=tid, line=line)
    with task["prepare_lock"]:
        if "opening" not in task:
            skeleton = make_skeleton(ctx, spec)
            task["opening"] = skeleton, ask_first(ctx, line, spec, skeleton)
        skeleton, first = task["opening"]
    rounds = len(skeleton["turns"]) or 1
    ctx.bus.stage("ask", f"骨架就绪 · {'多轮×' + str(rounds) if skeleton['turns'] else '单轮'}",
                  task=tid, line=line,
                  data={"twist": skeleton.get("twist"), "turns": skeleton.get("turns")})

    work_dir = ensure_dir(os.path.join(ctx.temp_dir, f"{tid.replace('#', '-s')}"))
    ws = Workspace(work_dir, timeout=90, tag="chat")
    messages: list[dict] = []
    meta = {"line": line, "spec": spec, "skeleton": skeleton}

    # 2. 逐轮：问题 → 答案
    for i in range(rounds):
        if i == 0:
            question = first["question"]
            meta.update({"test_points": first["test_points"], "difficulty": first["difficulty"]})
        else:
            question = ask_next(ctx, skeleton, i, messages)

        ctx.bus.stage("ask", f"第 {i + 1}/{rounds} 轮 · 问题就绪：{question[:70]}",
                      task=tid, line=line,
                      data={"round": i + 1, "total": rounds, "question": question})
        messages.append({"role": "user", "content": question})
        flush_partial(work_dir, messages, meta)

        ans = answer_round(ctx, messages[:-1], question,
                           code_mode=bool(spec.get("code_mode")), task_id=tid)
        messages.append({
            "role": "assistant",
            "content": ans["content"],
            "reasoning_content": ans["reasoning"],
        })
        flush_partial(work_dir, messages, meta)
        ctx.bus.stage("solve",
                      f"第 {i + 1}/{rounds} 轮 · 答案完成 · {len(ans['content'])} 字"
                      + ("（含 COT）" if ans["reasoning"] else ""),
                      task=tid, line=line,
                      data={"round": i + 1, "total": rounds,
                            "chars": len(ans["content"]),
                            "cot": bool(ans["reasoning"])})

    # 3. 产物落地：把答案里的代码块写成真实文件，judge 才有东西可跑
    artifact = render_conversation(messages)
    ws.write_file("conversation.md", artifact)
    write_json(os.path.join(work_dir, "conversation.json"), messages)

    submission = "\n\n".join(
        msg["content"] for msg in messages if msg["role"] == "assistant"
    )
    files = set()
    for message in messages:
        if message["role"] == "assistant":
            files.update(materialize_code(message["content"], ws, prefer="html"))
    page = page_source(submission)
    if page:
        ws.write_file("index.html", page)
        files.add("index.html")
    ctx.bus.stage("judge", "评审中", task=tid, line=line)
    judged = judge_sample(
        ctx, line=line,
        task={"question": first.get("question", ""), "reference": first.get("reference", ""),
              "meta": {"spec": spec, "skeleton": skeleton,
                       "test_points": first.get("test_points"),
                       "difficulty": first.get("difficulty")}},
        artifact_text=artifact,
        env_dir=work_dir, task_id=tid,
        submission=submission, files=sorted(files),
    )
    verdict, reward = judged["judge"], judged["reward"]
    ctx.bus.stage("judge", f"评审完成 · {reward['reward']:.1f} 分 · {verdict.get('mode')}",
                  task=tid, line=line,
                  data={"score": reward["reward"], "mode": verdict.get("mode"),
                        "reason": clip(verdict.get("reason"), 600)})

    return {
        "id": tid,
        "line": line,
        "mode": ctx.mode,
        "model": ctx.model_name,
        "meta": {"spec": spec, "skeleton": skeleton, "rounds": rounds,
                 "test_points": first.get("test_points", []),
                 "difficulty": first.get("difficulty")},
        "question": first.get("question", ""),
        "reference": first.get("reference", ""),
        "messages": messages,
        "trace": [],
        "judge": verdict,
        "reward": reward,
        "ts": time.time(),
    }


def run(ctx: RunContext) -> dict:
    return ctx.execute(run_task)
