"""外部 CLI 后端：把解题委托给本机已安装的 coding CLI（claude / codex 等）。

适用场景：想用更强/更熟的 CLI agent 产轨迹，而不是走内置循环。
约定：
- 命令模板里可用 {prompt} 与 {workdir}
- 在目标工作目录内执行，超时可配
- 产物：stdout 作为最终答复；文件快照 diff 作为粗粒度轨迹（CLI 不暴露逐工具调用）
- 不可用（未配置/命令不存在）时由调用方回退到内置循环，不抛错

配置（config.agent.miniagent.cli）：
    {"enabled": true, "command": "claude -p {prompt} --output-format text", "timeout": 900}
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess

from ....core.utils import clip


def available(cfg: dict | None) -> bool:
    cfg = cfg or {}
    if not cfg.get("enabled"):
        return False
    template = str(cfg.get("command") or "")
    if not template:
        return False
    exe = template.split()[0]
    return bool(shutil.which(exe))


def run(env_dir: str, question: str, cfg: dict, *, tag: str = "cli") -> dict:
    cfg = cfg or {}
    template = str(cfg.get("command") or "")
    timeout = int(cfg.get("timeout") or 900)
    if not template:
        raise ValueError("未配置外部 CLI 命令")

    prompt = question.replace('"', "'")
    try:
        cmd = template.format(prompt=shlex.quote(prompt), workdir=env_dir)
    except (KeyError, IndexError):
        cmd = template + " " + shlex.quote(prompt)

    before = _snapshot(env_dir)
    env = dict(os.environ)
    env.setdefault("PYTHONIOENCODING", "utf-8")
    try:
        proc = subprocess.run(
            cmd, shell=True, cwd=env_dir, capture_output=True,
            timeout=timeout, env=env, stdin=subprocess.DEVNULL,
        )
        stdout = (proc.stdout or b"").decode("utf-8", "replace")
        stderr = (proc.stderr or b"").decode("utf-8", "replace")
    except subprocess.TimeoutExpired as exc:
        stdout = (getattr(exc, "stdout", b"") or b"").decode("utf-8", "replace")
        stderr = f"超时（>{timeout}s）"
        proc = None

    after = _snapshot(env_dir)
    changed = sorted(set(after) - set(before))
    removed = sorted(set(before) - set(after))
    trace = [{
        "name": "cli",
        "arguments": {"command": clip(cmd, 400)},
        "observation": clip(f"stdout:\n{stdout}\nstderr:\n{stderr}", 4000),
        "changed_files": changed,
        "removed_files": removed,
    }]

    return {
        "backend": "cli",
        "messages": [{"role": "user", "content": question},
                     {"role": "assistant", "content": stdout}],
        "trace": trace,
        "final": stdout.strip(),
        "returncode": getattr(proc, "returncode", None),
        "stderr": clip(stderr, 1000),
    }


def _snapshot(root: str) -> list[str]:
    out = []
    for base, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in {".git", "__pycache__", "node_modules", ".proc"}]
        for f in files:
            out.append(os.path.relpath(os.path.join(base, f), root).replace("\\", "/"))
    return out
