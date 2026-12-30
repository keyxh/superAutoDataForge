"""看板契约适配层。

参考项目（datagen）的前端是成熟实现，这里不改它，只把我们的事件/样本
转换成它认识的形状：
    事件  → {kind: step|delta|sample|meta|error|done, idx, phase, tool, info, ...}
    样本  → {messages, _meta: {idx, accepted, reward:{parts}, judge_agent, ...}}

关键约束：idx 必须稳定且与 /api/samples 里的 _meta.idx 一致，否则抽屉打不开。
规则：取 task id 里 -数字 的部分 + 1；同一 base（# 之前）归并为一个面板。
"""

from __future__ import annotations

import re

TASK_RE = re.compile(r"-(\d+)")


class Adapter:
    def __init__(self):
        self._idx: dict[str, int] = {}

    def idx(self, task: str | None):
        if not task:
            return None
        base = str(task).split("#")[0]
        if base in self._idx:
            return self._idx[base]
        m = TASK_RE.search(base)
        idx = int(m.group(1)) + 1 if m else len(self._idx) + 1
        self._idx[base] = idx
        return idx


# ---------------------------------------------------------------- 事件

_TOOL_HINT = [
    ("问题就绪", "ask"),
    ("题面就绪", "ask"),
    ("骨架就绪", "ask"),
    ("环境就绪", "env"),
    ("出题完成", "ask"),
    ("答案完成", "final"),
    ("作答完成", "final"),
    ("评审完成", "judge"),
    ("评审中", "judge"),
    ("验证", "judge"),
]


def _tool_of(msg: str, stage: str, data: dict) -> str:
    if data.get("tool"):
        return str(data["tool"])
    for key, tool in _TOOL_HINT:
        if key in msg:
            return tool
    return {"ask": "ask", "solve": "final", "judge": "judge"}.get(stage, "log")


def to_legacy(ev: dict, adapter: Adapter) -> dict | None:
    kind = ev.get("kind")
    data = ev.get("data") or {}
    msg = ev.get("msg") or ""
    stage = ev.get("stage") or ""
    ts = ev.get("ts")
    idx = adapter.idx(ev.get("task"))

    if kind == "run":
        return {
            "kind": "meta", "ts": ts, "total": data.get("total"),
            "threads": data.get("threads") or {},
        }

    if kind == "progress":
        spec = data.get("spec") or {}
        return {
            "kind": "step", "ts": ts, "idx": idx, "phase": "ask", "tool": "start",
            "info": msg, "topic1": spec.get("lang"),
            "topic2": spec.get("theme") or spec.get("point"),
            "slot": data.get("slot"), "question": "", "args": "", "obs": "",
        }

    if kind == "delta":
        return {
            "kind": "delta", "ts": ts, "idx": idx,
            "phase": stage or "solve",
            "channel": data.get("channel") or "say",
            "text": data.get("text") or "",
            "name": data.get("name") or "",
        }

    if kind == "stage":
        phase = stage or "solve"
        return {
            "kind": "step", "ts": ts, "idx": idx, "phase": phase,
            "tool": _tool_of(msg, phase, data), "info": msg,
            "args": data.get("args") or "", "obs": data.get("obs") or "",
            "model": data.get("model") or "",
            "question": data.get("question") or "",
        }

    if kind in ("sample", "done_sample"):
        return {
            "kind": "sample", "ts": ts, "idx": idx,
            "accepted": bool(data.get("accepted")),
            "score": data.get("score"),
            "question": data.get("title") or "",
        }

    if kind == "error":
        return {"kind": "error", "ts": ts, "idx": idx, "error": msg}

    if kind == "log":
        return {"kind": "step", "ts": ts, "idx": idx, "phase": "agent",
                "tool": "log", "info": msg}

    if kind == "done":
        return {"kind": "done", "ts": ts}

    return None


# ---------------------------------------------------------------- 样本

def _num(v, default=0.0):
    try:
        return float(v) if v is not None else default
    except (TypeError, ValueError):
        return default


def to_row(sample: dict, idx: int, run_id: str) -> dict:
    reward = sample.get("reward") or {}
    detail = reward.get("detail") or {}
    scores = detail.get("scores") or {}
    judge_raw = sample.get("judge") or {}
    # 有些评审只回了 judge.score 这个 dict，detail.scores 是空的，
    # 直接按空算会让 Rtask 显示成 0/70，看着像"完全没做"
    if not scores and isinstance(judge_raw.get("score"), dict):
        scores = judge_raw["score"]
    ratios = detail.get("ratios") or {}
    if not ratios and scores:
        ratios = {k: _num(v) / 100.0 for k, v in scores.items() if k in ("task", "cot")}
    weights = detail.get("weights") or {}
    pen = detail.get("penalty") or {}
    judge = sample.get("judge") or {}
    objective = sample.get("objective") or detail.get("objective") or {}
    meta = sample.get("meta") or {}
    spec = meta.get("spec") or {}

    w_task = _num(weights.get("task"), 70)
    w_judge = _num(weights.get("judge"), 10)
    w_cot = _num(weights.get("cot"), 10)
    per = w_judge / 3.0

    def part(points, maxv, source="judge"):
        return {"points": round(_num(points), 1), "max": round(_num(maxv), 1), "source": source}

    source = "test" if objective.get("checked") else "judge"
    parts = {
        "task": part(w_task * _num(ratios.get("task")), w_task, source),
        "teacher": part(per * _num(scores.get("teacher")) / 100.0, per),
        "format": part(per * _num(scores.get("format")) / 100.0, per),
        "style": part(per * _num(scores.get("style")) / 100.0, per),
        "cot": part(w_cot * _num(ratios.get("cot")), w_cot),
        "step": {"points": -_num(pen.get("step")), "count": int(_num(detail.get("steps")))},
        "violate": {"points": -_num(pen.get("violate")), "count": len(detail.get("violations") or [])},
        "cheat": {"points": -_num(pen.get("cheat")), "flag": bool(judge.get("cheat"))},
    }

    flags = [str(x) for x in (detail.get("violations") or [])][:6]
    if judge.get("cheat"):
        flags.append("判定作弊")

    formula = (f"Rgate × ({w_task:g}·Rtask + {w_judge:g}·Rjudge + {w_cot:g}·Rcot"
               " − 罚分)")

    judge_score = (judge.get("score") or {})
    verify_ok = objective.get("pass") if objective.get("checked") else None

    return {
        "messages": sample.get("messages") or [],
        "trace": sample.get("trace") or [],
        "_run": run_id,
        "_meta": {
            "idx": idx,
            "ts": sample.get("ts"),
            "pipeline": sample.get("line"),
            "mode": sample.get("mode"),
            "accepted": bool(sample.get("accepted")),
            "question": sample.get("question") or "",
            "topic1": spec.get("lang"),
            "topic2": spec.get("theme") or spec.get("point"),
            "domain": spec.get("point"),
            "difficulty": (spec.get("difficulty") or {}).get("level"),
            "model": {"answer": sample.get("model")},
            "scores": [reward.get("reward")],
            "reward": {
                "score": reward.get("reward"),
                "gate": reward.get("gate"),
                "parts": parts,
                "flags": flags,
                "formula": formula,
                "min_score": 60,
            },
            "judge_agent": {
                "pass": judge.get("pass"),
                "score": judge_score.get("task") if isinstance(judge_score, dict) else None,
                "reason": judge.get("reason") or "",
                "mode": judge.get("mode"),
                "evidence": judge.get("evidence") or [],
            },
            "verify_ok": verify_ok,
            "verify_out": objective.get("detail") or (judge.get("verification") or {}).get("detail") or "",
            "candidates": [],
            "multi": bool(spec.get("multi")),
        },
    }


def build_rows(samples: list[dict], run_id: str, *, group_samples: list[dict] | None = None) -> list[dict]:
    """按 id 排序后统一编号，保证与事件 idx 一致。"""
    groups = {}
    for sample in (samples if group_samples is None else group_samples):
        meta = sample.get("meta") or {}
        group = meta.get("group_id")
        if sample.get("mode") != "grpo" or not group:
            continue
        reward = sample.get("reward") or {}
        answers = [m["content"] for m in sample.get("messages", [])
                   if m.get("role") == "assistant" and m.get("content")]
        groups.setdefault(group, []).append({
            "index": meta.get("candidate_index", 0),
            "score": reward.get("reward"),
            "verdict": "pass" if sample.get("accepted") else "fail",
            "answer": "\n\n".join(answers),
        })
    for candidates in groups.values():
        candidates.sort(key=lambda candidate: candidate["index"])

    rows = []
    for sample in samples:
        sid = str(sample.get("id") or "")
        m = re.search(r"-(\d+)", sid)
        idx = int(m.group(1)) + 1 if m else len(rows) + 1
        row = to_row(sample, idx, run_id)
        group = (sample.get("meta") or {}).get("group_id")
        row["_meta"]["sample_id"] = sample.get("id")
        row["_meta"]["candidates"] = groups.get(group, [])
        rows.append(row)
    rows.sort(key=lambda r: (r["_meta"].get("idx") or 0))
    return rows
