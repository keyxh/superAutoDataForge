"""奖励函数（VR）。

公式
    R = Rgate × ( w_task·Rtask + w_judge·Rjudge + w_cot·Rcot − P_step − P_violate − P_cheat )

分量口径
- Rgate      0 / 1。没完成任务（客观验证不通过，或 judge 判 pass=false）直接 0，一票否决。
- Rtask      客观可验部分优先：测试通过率 / observation 命中率；没有客观信号时退回 judge 的 task 分。
- Rjudge     (teacher + format + style) / 3，judge agent 或评审模型给的主观质量分。
- Rcot       推理质量，judge 按扣分制给出（100 起扣），这里归一化后正向计入。
- P_step     步数惩罚：步数接近上限（>90%）视为原地打转，扣 step 分。
- P_violate  违规工具调用，每次扣 violate 分。
- P_cheat    作弊，直接扣满，样本 reject。
"""

from __future__ import annotations

DEFAULT_WEIGHTS = {
    "chat":     {"task": 50, "judge": 30, "cot": 20},
    "chatcode": {"task": 50, "judge": 30, "cot": 20},
    "toolcall": {"task": 70, "judge": 10, "cot": 10},
    "agent":    {"task": 70, "judge": 10, "cot": 10},
}

DEFAULT_PENALTY = {"step": 5, "violate": 10, "cheat": 100}


def _num(value, default=0.0) -> float:
    try:
        if value is None or value == "":
            return default
        v = float(value)
        if v != v:  # NaN
            return default
        return v
    except (TypeError, ValueError):
        return default


def _clamp(value: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, value))


def normalize_score(raw: dict | None) -> dict:
    """把 judge 返回的 score 规整成固定字段，全部 clip 到 0-100。

    两种输入都要吃：
      - dict：多维度打分 {task, teacher, format, style, cot, difficulty}
      - 数字：单一总分（toolcall 的评审只给一个 0-100），全部维度取这个值——
        之前这里把数字当成空 dict，各维度落回默认 60，所有样本算出同一个 91.1。
    """
    if isinstance(raw, (int, float)):
        v = _clamp(_num(raw, 60))
        return {"task": v, "teacher": v, "format": v, "style": v, "cot": v, "difficulty": 3}
    raw = raw if isinstance(raw, dict) else {}
    teacher = _clamp(_num(raw.get("teacher"), 60))
    fmt = _clamp(_num(raw.get("format", raw.get("formatting")), teacher))
    style = _clamp(_num(raw.get("style"), teacher))
    return {
        "task": _clamp(_num(raw.get("task"), 60)),
        "teacher": teacher,
        "format": fmt,
        "style": style,
        "cot": _clamp(_num(raw.get("cot"), 60)),
        "difficulty": int(max(1, min(5, _num(raw.get("difficulty"), 3)))),
    }


def compute_reward(
    line: str,
    judge: dict,
    *,
    objective: dict | None = None,
    steps: int = 0,
    max_steps: int = 40,
    violations: list | None = None,
    weights: dict | None = None,
    penalty: dict | None = None,
) -> dict:
    """返回 {reward, gate, passed, detail}。"""
    w = dict(DEFAULT_WEIGHTS.get(line, DEFAULT_WEIGHTS["agent"]))
    if weights:
        w.update({k: _num(v, w[k]) for k, v in weights.items() if k in w})
    p = dict(DEFAULT_PENALTY)
    if penalty:
        p.update({k: _num(v, p[k]) for k, v in penalty.items() if k in p})

    score = normalize_score(judge.get("score") if isinstance(judge, dict) else None)
    # 只统计「真正的违规」（工具越权、改测试等外部传入项）。
    # judge 的 violations 常被模型写成"遗漏了某个要点"，那是扣 task 分的理由，
    # 不能再按每条 -10 二次惩罚，否则同一件事被罚两遍、分数直接腰斩。
    violations = [v for v in (violations or []) if v]
    cheat = bool((judge or {}).get("cheat"))

    # ---- gate
    # objective.gate=False 表示客观检查只作参考（例如验收脚本本身可能是模型写的、有 bug）
    use_obj_gate = bool(objective is not None and objective.get("checked")
                        and objective.get("gate", True))
    # judge 没真正给出结论时不能一票否决：agent 步数耗尽 / 模型返回残缺结构
    # （mode=fallback_direct|direct_error|direct_invalid 且 reason 为空，甚至把
    # tool_call 的 name/args 当成 verdict 返回）属于「评审失败」，不是「评审判不通过」。
    # 这类情况改用分数闸门（task 分数）裁决，并在 detail 里标 judge_incomplete，
    # 避免一条完好的交付物因为 judge 卡壳被静默打成 0 分。
    jd = judge if isinstance(judge, dict) else {}
    judge_incomplete = (
        not use_obj_gate
        and jd.get("mode") in ("fallback_direct", "direct_error", "direct_invalid")
        and not str(jd.get("reason") or "").strip()
    )
    if use_obj_gate:
        gate = 1 if objective.get("pass") else 0
    elif judge_incomplete:
        gate = 1 if score["task"] >= 60 else 0
    else:
        gate = 1 if jd.get("pass") else 0

    # ---- task ratio：客观优先
    if objective is not None and objective.get("checked") and objective.get("ratio") is not None:
        task_ratio = _clamp(_num(objective.get("ratio"), 0.0), 0.0, 1.0)
    else:
        task_ratio = score["task"] / 100.0

    judge_ratio = (score["teacher"] + score["format"] + score["style"]) / 300.0
    cot_ratio = score["cot"] / 100.0

    p_step = p["step"] if (steps and max_steps and steps > max_steps * 0.9) else 0.0
    p_violate = p["violate"] * len(violations)
    p_cheat = p["cheat"] if cheat else 0.0

    raw = (w["task"] * task_ratio + w["judge"] * judge_ratio + w["cot"] * cot_ratio
           - p_step - p_violate - p_cheat)
    total_w = w["task"] + w["judge"] + w["cot"]
    reward = raw / total_w * 100.0 if total_w > 0 else 0.0
    reward = _clamp(reward)
    if gate == 0:
        reward = 0.0

    return {
        "reward": round(reward, 2),
        "gate": gate,
        "passed": bool(gate and reward > 0 and not cheat),
        "detail": {
            "weights": w,
            "scores": score,
            "ratios": {"task": round(task_ratio, 4), "judge": round(judge_ratio, 4),
                       "cot": round(cot_ratio, 4)},
            "penalty": {"step": p_step, "violate": p_violate, "cheat": p_cheat},
            "violations": violations,
            "judge_notes": [str(v) for v in ((judge or {}).get("violations") or [])][:8],
            "judge_incomplete": judge_incomplete,
            "steps": steps,
            "max_steps": max_steps,
            "objective": objective,
        },
    }
