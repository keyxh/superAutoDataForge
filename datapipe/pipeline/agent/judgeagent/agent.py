"""评审 agent：harness 线的入口（实现共享在 datapipe.judge）。

与另外两条线的差别：这里的产物是真实工作目录，评审在副本上跑，
所以必须传 env_dir。验收脚本由 judge 自己决定要不要跑，管线不代跑。
"""

from __future__ import annotations

from ....judge.agent import judge_and_score


def judge(ctx, *, tid: str, task: dict, artifact_text: str, env_dir: str,
          solve_steps: int | None = None, solve_max_steps: int | None = None) -> dict:
    return judge_and_score(
        ctx.judge_llm, "agent", task,
        artifact_text=artifact_text,
        objective=None,
        env_dir=env_dir,
        work_dir=env_dir,
        max_steps=ctx.judge_max_steps,
        bus=ctx.bus,
        task_id=tid,
        reward_cfg=ctx.reward_cfg,
        solve_steps=solve_steps,
        solve_max_steps=solve_max_steps,
    )


__all__ = ["judge"]
