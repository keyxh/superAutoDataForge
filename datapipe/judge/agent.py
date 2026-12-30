"""统一 judge agent：三条线共用一个实现。

流程
1. 把题目、参考、产物摘要（以及可执行的代码文件）落到一个独立工作目录
2. judge agent 在目录里查看 / 写测试 / 真跑；能验证就自己验
3. 无法运行验证 → 调用 transfer，由系统转 LLM 直审并立即结束
4. 任何路径都收敛成一个结构化的 score，交给 reward.py
"""

from __future__ import annotations

import json
import os

from ..core.agent_loop import tool_loop
from ..core.env import Workspace, dispatch_tool
from ..core.schema import tools_for
from ..core.utils import clip, ensure_dir, extract_json, rand_name
from .prompt import DIRECT_SYSTEM, direct_user_prompt, judge_system, judge_user_prompt
from .reward import compute_reward, normalize_score


# ---------------------------------------------------------------- 直审

def judge_direct(llm, line: str, task: dict, material: str, *,
                 objective: dict | None = None, rubric: str = "") -> dict:
    """LLM as judge：不跑工具，直接按 rubric 打分。"""
    user = direct_user_prompt(line, task, material, objective, rubric)
    try:
        obj = llm.ask_json(DIRECT_SYSTEM, user, retries=2)
    except Exception as exc:  # noqa: BLE001
        return {
            "score": normalize_score({"task": 0, "teacher": 0, "format": 0, "cot": 0}),
            "pass": False, "cheat": False, "reason": f"评审模型调用失败：{exc}",
            "evidence": [], "violations": [], "mode": "direct_error",
        }
    obj["mode"] = "direct"
    obj["score"] = normalize_score(obj.get("score") if isinstance(obj.get("score"), dict) else obj)
    obj["pass"] = bool(obj.get("pass"))
    obj["cheat"] = bool(obj.get("cheat"))
    obj["evidence"] = [str(e) for e in (obj.get("evidence") or [])][:8]
    return obj


# ---------------------------------------------------------------- agent

def run_judge(llm, line: str, task: dict, *, artifact_text: str,
              objective: dict | None = None, env_dir: str | None = None,
              work_dir: str, max_steps: int = 5, bus=None, task_id: str = "") -> dict:
    """跑 judge agent，返回 {score, pass, cheat, reason, evidence, violations, mode, steps}"""
    ensure_dir(work_dir)
    ws = Workspace(work_dir, timeout=120, tag="judge")

    # 材料落盘：judge 必须能自己读到题目与产物
    material = _material_text(line, task, artifact_text, objective)
    ws.write_file("_task.md", material)

    tools = tools_for("judge")
    messages = [
        {"role": "system", "content": judge_system()},
        {"role": "user", "content": judge_user_prompt(line, task, clip(artifact_text, 120000), objective)},
    ]

    transferred: dict | None = None

    def dispatch(name, args):
        if name == "transfer":
            nonlocal transferred
            transferred = {
                "reason": (args or {}).get("reason", ""),
                "material": (args or {}).get("material", "") or artifact_text,
                "rubric": (args or {}).get("rubric", ""),
            }
            return "已转交评审模型，本次评审结束。"
        return dispatch_tool(ws, name, args)

    def on_step(step):
        if bus:
            name = step["name"]
            obs = clip(step.get("observation") or "", 400)
            bus.publish("stage", f"judge · {name}", task=task_id, line=line, stage="judge",
                        data={"tool": name, "args": _short_args(step.get("arguments")), "obs": obs})

    result = tool_loop(
        llm, messages, tools, dispatch,
        max_steps=max_steps, done_name="done", stop_names=("done", "transfer"),
        on_step=on_step,
    )

    if transferred:
        verdict = judge_direct(llm, line, task, transferred["material"],
                               objective=objective, rubric=transferred["rubric"])
        verdict["mode"] = "transfer"
        verdict["transfer_reason"] = transferred.get("reason", "")
        verdict["steps"] = len(result["steps"])
        return verdict

    if result["stop_reason"] == "done" and result["final_args"]:
        args = result["final_args"]
        score = args.get("score")
        if not isinstance(score, dict):
            score = extract_json(json.dumps(score, ensure_ascii=False)) or {}
        verdict = {
            "score": normalize_score(score),
            "pass": bool(args.get("pass")),
            "cheat": bool(args.get("cheat")),
            "reason": str(args.get("reason") or ""),
            "evidence": [str(e) for e in (args.get("evidence") or [])][:8],
            "violations": [str(v) for v in (args.get("violations") or [])][:8],
            "mode": "agent",
            "steps": len(result["steps"]),
        }
        return verdict

    # 没给结论 → 用已发生的过程兜底直审
    transcript = _transcript(result["steps"])
    verdict = judge_direct(
        llm, line, task,
        f"{artifact_text}\n\n## judge 过程记录\n{transcript}",
        objective=objective,
        rubric="judge agent 未在步数内给出结论，请依据材料自行判定。",
    )
    verdict["mode"] = "fallback_direct"
    verdict["agent_stop_reason"] = result["stop_reason"]
    verdict["steps"] = len(result["steps"])
    return verdict


def judge_and_score(llm, line: str, task: dict, *, artifact_text: str,
                    objective: dict | None = None, env_dir: str | None = None,
                    work_dir: str, max_steps: int = 5, bus=None, task_id: str = "",
                    reward_cfg: dict | None = None,
                    solve_steps: int | None = None,
                    solve_max_steps: int | None = None) -> dict:
    verdict = run_judge(
        llm, line, task, artifact_text=artifact_text, objective=objective,
        env_dir=env_dir, work_dir=work_dir, max_steps=max_steps, bus=bus, task_id=task_id,
    )
    # 步数惩罚用解题侧步数与预算，不用 judge 自己的探索步数。
    reward = compute_reward(
        line, verdict,
        objective=objective,
        steps=int(solve_steps if solve_steps is not None else verdict.get("steps") or 0),
        max_steps=int(solve_max_steps if solve_max_steps is not None else max_steps),
        violations=verdict.get("violations") or [],
        weights=(reward_cfg or {}).get("weights"),
        penalty=(reward_cfg or {}).get("penalty"),
    )
    return {"judge": verdict, "reward": reward}


# ---------------------------------------------------------------- 辅助

def _material_text(line: str, task: dict, artifact: str, objective: dict | None) -> str:
    parts = [
        f"# 评审材料（{line}）",
        "",
        "## 题目",
        str(task.get("question") or task.get("prompt") or ""),
        "",
    ]
    if task.get("reference"):
        parts += ["## 参考要点", str(task["reference"])[:3000], ""]
    if task.get("meta"):
        parts += ["## 元信息", json.dumps(task["meta"], ensure_ascii=False), ""]
    if objective:
        parts += ["## 客观验证结果", json.dumps(objective, ensure_ascii=False)[:3000], ""]
    parts += ["## 交付物", str(artifact)[:120000], ""]
    return "\n".join(parts)


def _short_args(args, limit: int = 220) -> str:
    try:
        text = json.dumps(args or {}, ensure_ascii=False)
    except Exception:
        text = str(args)
    return clip(text, limit)


def _transcript(steps: list[dict], limit: int = 5000) -> str:
    lines = []
    for s in steps[-12:]:
        lines.append(f"- {s['name']}({_short_args(s.get('arguments'), 160)}) -> {clip(s.get('observation'), 400)}")
    return clip("\n".join(lines), limit)


def judge_workdir(run_dir: str, task_id: str) -> str:
    return os.path.join(run_dir, "temp", f"judge-{task_id}-{rand_name(4)}")
