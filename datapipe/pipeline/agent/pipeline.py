"""harness agent 管线调度。

三个 agent 各占一个文件夹：
    askagent/    出题 + 建环境 + 写验收脚本
    miniagent/   解题（内置循环 / 外部 CLI 可切）
    judgeagent/  评审（副本上真跑）

环境只造一次：grpo 的多次采样共用同一个题目环境，但每次解题都在独立副本里，
避免第 2 次采样面对已被修好的环境。
"""

from __future__ import annotations

import json
import os
import shutil
import threading
import time

from ...core.events import DeltaPump
from ...core.utils import clip, ensure_dir, rand_name, write_json
from ..base import RunContext
from . import askagent, judgeagent, miniagent
from .miniagent.prompt import SOLVE_SYSTEM


_ENV_LOCKS: dict[str, threading.Lock] = {}
_GUARD = threading.Lock()


def _lock(key: str) -> threading.Lock:
    with _GUARD:
        return _ENV_LOCKS.setdefault(key, threading.Lock())


def ensure_env(ctx: RunContext, task: dict) -> dict:
    """一个任务只造一次环境；并发到达的采样在这里排队。"""
    tid = task["id"]
    env_dir = ctx.task_envdir(tid)
    ready_path = os.path.join(env_dir, "_ready.json")

    if os.path.isfile(ready_path):
        try:
            with open(ready_path, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass

    with _lock(tid):
        if os.path.isfile(ready_path):
            try:
                with open(ready_path, encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                pass
        ctx.bus.stage("ask", f"出题 · 搭环境 · {task['desc']}", task=tid, line="agent")
        env = askagent.run(ctx, tid, task["spec"])
        payload = {
            "tid": tid,
            "question": env["question"],
            "files": env["files"],
            "chain": env.get("chain"),
            "trace": env.get("trace") or [],
        }
        write_json(ready_path, payload)
        ctx.bus.stage("ask", f"环境就绪 · {len(env['files'])} 个文件", task=tid, line="agent",
                      data={"question": env["question"], "files": env["files"][:30]})
        return payload


# 出题时常见的"答案痕迹"：备份文件、缺陷命名、原版对照
_LEAK_PATTERNS = (
    "_ready.json",
    "*.bak", "*.orig", "*.old", "*.save",
    "*.buggy.*", "*_defect.*", "*_broken.*",
    "*solution*", "*answer*",
)


def _copy_env(src: str, dst: str) -> str:
    """复制环境，顺手剔掉会暴露答案的文件。

    `.bak` / `.buggy.` / `_defect` 这类名字直接告诉解题方"这里有 bug、这是原版"，
    等于把答案写在文件名上。复制阶段统一过滤，比事后清理可靠。
    """
    ensure_dir(dst)
    shutil.copytree(src, dst, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns(*_LEAK_PATTERNS))
    return dst


def run_task(ctx: RunContext, task: dict, sample_idx: int) -> dict:
    tid = task["id"]
    spec = task["spec"]
    env = ensure_env(ctx, task)
    env_dir = ctx.task_envdir(tid)
    question = env["question"]

    sid = tid if sample_idx == 0 else f"{tid}#s{sample_idx}"
    work_root = os.path.join(ctx.temp_dir, f"{tid}-s{sample_idx}-{rand_name(3)}")
    work_dir = _copy_env(env_dir, os.path.join(work_root, "work"))

    # ---- 解题
    ctx.bus.stage("solve", f"解题 · {'外部CLI' if _cli_enabled(ctx) else '内置循环'}",
                  task=sid, line="agent")
    pump = DeltaPump(ctx.bus, sid, "solve")
    solve = miniagent.run(
        ctx, work_dir, question,
        system=SOLVE_SYSTEM,
        max_steps=ctx.max_steps,
        backend="cli" if _cli_enabled(ctx) else "internal",
        cli_cfg=(ctx.sec.get("miniagent") or {}).get("cli"),
        cm_max_chars=int((ctx.sec.get("miniagent") or {}).get("context_chars") or 120_000),
        on_delta=pump.push,
        on_step=lambda s: ctx.bus.publish(
            "stage", f"解题 · {s['name']}", task=sid, line="agent", stage="solve",
            data={"tool": s["name"],
                  "args": clip(json.dumps(s.get("arguments"), ensure_ascii=False), 600),
                  "obs": clip(s.get("observation"), 3000)}),
    )
    pump.flush()
    ctx.bus.stage("solve", f"解题完成 · {solve.get('steps', 0)} 步 · {solve.get('stop_reason')}",
                  task=sid, line="agent",
                  data={"steps": solve.get("steps"), "reason": solve.get("stop_reason"),
                        "context": solve.get("context")})

    # ---- judge 副本（评审只读，不动解题产物）
    judge_copy = _copy_env(work_dir, os.path.join(work_root, "judge"))

    files_after = _snapshot(judge_copy)
    artifact = "\n".join([
        "## 解题轨迹",
        "\n".join(
            f"[{s['step']}] {s['name']}({json.dumps(s.get('arguments'), ensure_ascii=False)[:360]})\n"
            f"    -> {clip(s.get('observation'), 700)}"
            for s in (solve.get("trace") or [])[-60:]
        ) or "(无工具调用)",
        "",
        "## 初始文件",
        json.dumps(env.get("files") or [], ensure_ascii=False)[:3000],
        "",
        "## 结束时文件",
        json.dumps(files_after, ensure_ascii=False)[:3000],
        "",
        "## 最终说明",
        solve.get("final") or "(无)",
    ])

    ctx.bus.stage("judge", "评审中（副本上真跑）", task=sid, line="agent")
    judged = judgeagent.judge(
        ctx, tid=sid,
        task={"question": question, "reference": "",
              "meta": {"spec": spec, "files_initial": env.get("files")}},
        artifact_text=artifact,
        env_dir=judge_copy,
        solve_steps=solve.get("steps"),
        solve_max_steps=ctx.max_steps,
    )
    verdict, reward = judged["judge"], judged["reward"]
    ctx.bus.stage("judge", f"评审完成 · {reward['reward']:.1f} 分 · {verdict.get('mode')}",
                  task=sid, line="agent",
                  data={"score": reward["reward"], "mode": verdict.get("mode"),
                        "reason": clip(verdict.get("reason"), 600)})

    return {
        "id": sid,
        "line": "agent",
        "mode": ctx.mode,
        "model": ctx.model_name,
        "meta": {"spec": spec, "files_initial": env.get("files"),
                 "files_final": files_after,
                 "backend": solve.get("backend"), "chain": env.get("chain")},
        "ask_trace": env.get("trace") or [],   # 出题轨迹：留档，不进训练数据
        "question": question,
        "reference": "",
        "messages": solve.get("messages") or [],
        "trace": solve.get("trace") or [],
        "final": solve.get("final") or "",
        "stop_reason": solve.get("stop_reason") or "",
        "judge": verdict,
        "reward": reward,
        "ts": time.time(),
    }


def _cli_enabled(ctx: RunContext) -> bool:
    cfg = (ctx.sec.get("miniagent") or {}).get("cli") or {}
    if not cfg.get("enabled"):
        return False
    from .miniagent import cli as cli_mod
    return cli_mod.available(cfg)


def _snapshot(root: str) -> list[dict]:
    out = []
    for base, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in {".git", "__pycache__", "node_modules", ".proc"}]
        for f in files:
            fp = os.path.join(base, f)
            try:
                size = os.path.getsize(fp)
            except OSError:
                size = 0
            out.append({"path": os.path.relpath(fp, root).replace("\\", "/"), "size": size})
    return out


def run(ctx: RunContext) -> dict:
    return ctx.execute(run_task)
