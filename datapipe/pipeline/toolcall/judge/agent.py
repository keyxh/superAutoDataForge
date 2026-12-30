"""toolcall 的评审：直接把材料给模型打分，不走 agent 循环。

为什么不用 judge agent：
- 工具调用的对错是确定的（调没调、参数对不对、返回对不对），
  验证器重放已经给了客观信号，评审只需要判"最终结论对不对"；
- 让模型自己去跑命令既慢又容易跑偏，还多占一次额度。

输入：题目、期望结论、工具调用轨迹、验证器结果
输出：{"score": 0-100, "pass": bool, "reason": "..."}
"""

from __future__ import annotations

import json
import re

from ....judge.reward import compute_reward
from ....core.utils import clip

SYSTEM = """你是评审。执行器已经重放过每一次工具调用，确认它们都能成功执行（没有报错、没有越权）。
执行器判断不了的部分由你来判：

1. 工具选择是否正确：该调 query_logs 的调了 get_trace，即使 get_trace 也能返回数据，也算选错
2. 参数是否合理：时间范围、过滤条件、ID 是否对得上题面
3. 推理是否站得住：从工具返回推到结论的链条有没有跳步、有没有想当然
4. 最终结论是否回答了题面问的那件事

只输出一个 JSON 对象，不要解释、不要 markdown：
{"score": <0-100 的整数>, "pass": <true|false>, "reason": "<一句话说明>"}

按顺序判定，命中即停：
1. 最终结论和期望不一致 → 0-39
2. 结论对，但选错工具或参数不合理 → 40-69
3. 结论对、工具对，但推理有跳步或冗余 → 70-85
4. 结论对、工具对、推理干净 → 86-100
"""


def _material(task: dict, artifact_text: str, objective: dict | None) -> str:
    parts = ["## 题目", str(task.get("question") or ""), ""]
    if task.get("expected"):
        parts += ["## 期望结论", str(task["expected"]), ""]
    if task.get("must_call"):
        parts += ["## 必须调用的工具", ", ".join(task["must_call"]), ""]
    if objective:
        parts += ["## 验证器结果", json.dumps(objective, ensure_ascii=False)[:2000], ""]
    parts += ["## 实际轨迹", clip(artifact_text, 24000)]
    return "\n".join(parts)


def _parse(text: str) -> dict:
    text = (text or "").strip()
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return {"score": 0, "pass": False, "reason": "评审输出无法解析"}
    try:
        obj = json.loads(m.group(0))
    except Exception:
        return {"score": 0, "pass": False, "reason": "评审 JSON 解析失败"}
    try:
        score = float(obj.get("score") or 0)
    except Exception:
        score = 0.0
    return {
        "score": max(0.0, min(100.0, score)),
        "pass": bool(obj.get("pass")),
        "reason": str(obj.get("reason") or ""),
    }


def judge_question(ctx, *, tid: str, task: dict, artifact_text: str,
                   objective: dict | None, env_dir: str) -> dict:
    """两层判定。

    第一层：执行器重放，工具调用能不能成功跑通。跑不通直接不合格，不用 LLM。
    第二层：执行器过了，交给 LLM 判断它判不了的部分——工具选得对不对、
    参数合不合理、推理有没有跳步、结论对不对。
    """
    checked = bool(objective and objective.get("checked"))
    passed = bool(objective and objective.get("pass"))
    ratio = max(0.0, min(1.0, float((objective or {}).get("ratio") or 0.0)))

    if checked and not passed:
        verdict = {
            "score": round(60.0 * ratio, 1),
            "pass": False,
            "reason": str(objective.get("detail") or "执行器未通过"),
            "mode": "verifier_gate",
        }
        reward = compute_reward(
            "toolcall", verdict, objective=objective, steps=0,
            max_steps=ctx.judge_max_steps, violations=[],
            weights=(ctx.reward_cfg or {}).get("weights"),
            penalty=(ctx.reward_cfg or {}).get("penalty"),
        )
        return {"judge": verdict, "reward": reward}

    messages = [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": _material(task, artifact_text, objective)},
    ]
    try:
        res = ctx.judge_llm.chat(messages, temperature=0.2)
        verdict = _parse(res.get("content") or "")
    except Exception as exc:  # noqa: BLE001
        verdict = {"score": 0, "pass": False, "reason": f"评审调用失败：{exc}"}
    verdict["mode"] = "llm_after_verifier"
    reward = compute_reward(
        "toolcall", verdict, objective=objective, steps=0,
        max_steps=ctx.judge_max_steps, violations=[],
        weights=(ctx.reward_cfg or {}).get("weights"),
        penalty=(ctx.reward_cfg or {}).get("penalty"),
    )
    return {"judge": verdict, "reward": reward}


__all__ = ["judge_question"]
