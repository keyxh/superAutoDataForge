"""运行环境档案：进程启动时解析一次，全局复用。

为什么必须在启动期做：

1. shell 是**平台属性**，不是每个工作目录的事。Windows 只能是 Git Bash 或 cmd，
   Linux/macOS 就是 /bin/bash，不需要每次建 Workspace 都去"找一个能用的 bash"。
2. 运行期探测要真的执行命令（`bash --version` 之类）才能确认可用，而任何一次
   真实执行都会出现在 agent 的轨迹里 —— 那就是混进训练数据的垃圾。
   这里只用 os.path.isfile / os.access 判断，**一条命令都不执行**。
3. 一旦定下来就写进 meta，出了问题能直接看出这次跑的是哪套 shell。

Windows 上要特别绕开 `System32\\bash.exe`：它是 WSL 启动器，不是 Git Bash，
用它执行 `bash -c "..."` 会被 WSL relay 接管并报
`execvpe(/bin/bash) failed: Exec format error`。
"""

from __future__ import annotations

import os
import shutil
import sys
import threading

_LOCK = threading.Lock()
_PROFILE: dict | None = None

# Git for Windows 的默认安装位置（安装路径是常量，不是探测）
_WIN_BASH_PATHS = (
    r"C:\Program Files\Git\bin\bash.exe",
    r"C:\Program Files\Git\usr\bin\bash.exe",
    r"C:\Program Files (x86)\Git\bin\bash.exe",
    r"C:\Program Files (x86)\Git\usr\bin\bash.exe",
)

_POSIX_SHELLS = ("/bin/bash", "/usr/bin/bash", "/bin/sh")


def _win_bash() -> str | None:
    """按安装路径找 Git Bash。返回绝对路径或 None。"""
    cands = list(_WIN_BASH_PATHS)
    for env in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)"):
        base = os.environ.get(env)
        if base:
            cands.append(os.path.join(base, "Git", "bin", "bash.exe"))
            cands.append(os.path.join(base, "Git", "usr", "bin", "bash.exe"))
    local = os.environ.get("LOCALAPPDATA")
    if local:
        cands.append(os.path.join(local, "Programs", "Git", "bin", "bash.exe"))
    root = os.environ.get("GIT_INSTALL_ROOT")
    if root:
        cands.append(os.path.join(root, "bin", "bash.exe"))
    for p in cands:
        if os.path.isfile(p):
            return p
    # PATH 里的 bash：必须排除 System32（WSL 启动器）
    found = shutil.which("bash")
    if found and "system32" not in found.lower():
        return found
    return None


def _resolve() -> dict:
    if os.name == "nt":
        bash = _win_bash()
        if bash:
            return {"platform": "windows", "kind": "gitbash", "style": "posix",
                    "path": bash, "argv": [bash, "-c"]}
        comspec = os.environ.get("ComSpec") or "cmd.exe"
        return {"platform": "windows", "kind": "cmd", "style": "cmd",
                "path": comspec, "argv": [comspec, "/c"]}

    platform = "macos" if sys.platform == "darwin" else "linux"
    for p in _POSIX_SHELLS:
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return {"platform": platform, "kind": os.path.basename(p), "style": "posix",
                    "path": p, "argv": [p, "-c"]}
    raise RuntimeError("找不到可用的 shell（/bin/bash 与 /bin/sh 都不存在）")


def resolve(force: bool = False) -> dict:
    """解析并缓存运行环境档案。进程内只真正执行一次。"""
    global _PROFILE
    with _LOCK:
        if _PROFILE is None or force:
            profile = _resolve()
            profile["python"] = os.path.abspath(sys.executable)
            # posix 风格才支持 && | $VAR，cmd 需要不同的命令写法
            profile["posix"] = profile.get("style") == "posix"
            _PROFILE = profile
        return dict(_PROFILE)


def get() -> dict:
    """取档案，未解析则先解析。调用方不要自己再判断平台。"""
    if _PROFILE is None:
        return resolve()
    return dict(_PROFILE or {})


def argv(command: str) -> list[str]:
    """把一条命令包装成当前 shell 的 argv。"""
    return list(get()["argv"]) + [command]


def python_exe() -> str:
    return get().get("python") or os.path.abspath(sys.executable)


def describe() -> str:
    p = get()
    return f"{p['kind']} ({p['path']}) · python {p['python']}"


def env_hint() -> str:
    """给提示词用的一句话：告诉模型这台机器上的命令该怎么写。"""
    p = get()
    if p.get("posix"):
        return (f"当前 shell 是 {p['kind']}（POSIX 兼容），可以使用 &&、|、$VAR、"
                f"通配符等 Unix 语法。执行 Python 用这个绝对路径：{p['python']}"
                f"（本机不一定有 python / python3 这两个命令名）。")
    return ("当前 shell 是 Windows cmd，不支持 &&、|、$VAR 这类 POSIX 语法；"
            f"多条命令请用 & 或分多次调用。执行 Python 用这个绝对路径：{p['python']}。")
