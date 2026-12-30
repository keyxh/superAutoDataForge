"""工作目录沙箱：统一工具的真实实现。

- 所有路径限制在 root 内（防 ../ 越界）
- shell 由 core/shellenv 在进程启动时定好，这里只负责拼 argv，不再探测
- 输出统一截断，避免把上下文撑爆
- proc 后台进程日志落 .proc/ 下，便于后续追踪
"""

from __future__ import annotations

import fnmatch
import os
import re
import shutil
import subprocess
import threading

from . import shellenv
from .utils import clip, ensure_dir

SKIP_DIRS = {".git", "__pycache__", "node_modules", ".proc", ".venv", "venv", ".idea", ".pytest_cache"}
MAX_OUT = 9000


def _child_env() -> dict:
    """子进程环境：固定 python 指向当前解释器，避免 PATH 里的 WindowsApps 占位符挂死。"""
    env = dict(os.environ)
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env.setdefault("NO_COLOR", "1")
    py_dir = os.path.dirname(shellenv.python_exe())
    if py_dir:
        parts = env.get("PATH", "").split(os.pathsep)
        if py_dir not in parts:
            env["PATH"] = py_dir + os.pathsep + env.get("PATH", "")
    return env


def _decode(raw) -> str:
    if not raw:
        return ""
    if isinstance(raw, bytes):
        return raw.decode("utf-8", "replace")
    return str(raw)


class Workspace:
    def __init__(self, root: str, *, timeout: int = 60, tag: str = "env"):
        self.root = os.path.abspath(root)
        ensure_dir(self.root)
        self.timeout = timeout
        self.tag = tag
        self._proc_seq = 0
        self._proc_lock = threading.Lock()
        self._shell = shellenv.get()

    # ------------------------------------------------------------ 路径
    def path(self, p: str = ".") -> str:
        raw = str(p or ".").replace("\\", "/").strip()
        if not raw:
            raw = "."
        if raw in (".", "./"):
            return self.root
        full = os.path.abspath(raw) if os.path.isabs(raw) else os.path.abspath(os.path.join(self.root, raw))
        if full != self.root and not full.startswith(self.root + os.sep):
            raise PermissionError(f"路径越界，只允许工作目录内：{p}")
        return full

    def rel(self, p: str) -> str:
        return os.path.relpath(self.path(p), self.root).replace("\\", "/")

    # ------------------------------------------------------------ 命令
    def _cmd(self, command: str) -> list[str]:
        return list(self._shell["argv"]) + [command]

    def shell(self, command: str, timeout: int | None = None) -> str:
        command = str(command or "").strip()
        if not command:
            return "exit=2\n命令为空"
        to = max(5, min(int(timeout or self.timeout), 300))
        env = _child_env()
        try:
            proc = subprocess.run(
                self._cmd(command), cwd=self.root, capture_output=True,
                timeout=to, env=env, stdin=subprocess.DEVNULL,
            )
            out = _decode(proc.stdout)
            err = _decode(proc.stderr)
            return clip(f"exit={proc.returncode}\n--- stdout ---\n{out}\n--- stderr ---\n{err}", MAX_OUT)
        except subprocess.TimeoutExpired as exc:
            out = _decode(getattr(exc, "stdout", b""))
            return clip(f"exit=timeout（超过 {to}s，已终止）\n--- stdout ---\n{out}", MAX_OUT)
        except Exception as exc:  # noqa: BLE001
            return f"exit=error\n{exc}"

    def exec_argv(self, argv: list[str], timeout: int | None = None) -> str:
        """直接执行 argv，不经过 shell。避免引号/转义在不同平台上不一致。"""
        to = max(5, min(int(timeout or self.timeout), 300))
        try:
            proc = subprocess.run(
                [str(a) for a in argv], cwd=self.root, capture_output=True,
                timeout=to, env=_child_env(), stdin=subprocess.DEVNULL,
            )
            out = _decode(proc.stdout)
            err = _decode(proc.stderr)
            return clip(f"exit={proc.returncode}\n--- stdout ---\n{out}\n--- stderr ---\n{err}", MAX_OUT)
        except subprocess.TimeoutExpired as exc:
            out = _decode(getattr(exc, "stdout", b""))
            return clip(f"exit=timeout（超过 {to}s，已终止）\n--- stdout ---\n{out}", MAX_OUT)
        except Exception as exc:  # noqa: BLE001
            return f"exit=error\n{exc}"

    def python_code(self, code: str, timeout: int | None = None) -> str:
        """用当前解释器执行一段内联代码，不依赖 PATH 里的 python / python3。"""
        return self.exec_argv([shellenv.python_exe(), "-c", code], timeout=timeout)

    # ------------------------------------------------------------ 文件
    def read_file(self, path: str, start=None, end=None) -> str:
        full = self.path(path)
        if not os.path.isfile(full):
            return f"文件不存在：{path}"
        try:
            with open(full, encoding="utf-8", errors="replace") as f:
                lines = f.read().splitlines()
        except Exception as exc:  # noqa: BLE001
            return f"读取失败：{exc}"
        if not lines:
            return "(空文件)"
        s = max(1, int(start or 1))
        e = min(len(lines), int(end or len(lines)))
        if s > e:
            return f"行号区间无效：{s}-{e}（文件共 {len(lines)} 行）"
        body = "\n".join(f"{i:4d}| {lines[i - 1]}" for i in range(s, e + 1))
        return clip(body, MAX_OUT)

    def read_text(self, path: str) -> str:
        """读原始文本（不带行号）。供内部取用文件内容（如题面兜底），
        与给模型看的 read_file（带行号）区分开，避免把 `   1| ` 前缀带进题面。"""
        full = self.path(path)
        if not os.path.isfile(full):
            return ""
        try:
            with open(full, encoding="utf-8", errors="replace") as f:
                return f.read()
        except Exception:
            return ""

    def write_file(self, path: str, content) -> str:
        full = self.path(path)
        ensure_dir(os.path.dirname(full))
        try:
            with open(full, "w", encoding="utf-8", newline="\n") as f:
                f.write("" if content is None else str(content))
        except Exception as exc:  # noqa: BLE001
            return f"写入失败：{exc}"
        size = os.path.getsize(full)
        return f"已写入 {self.rel(full)}（{size} 字节）"

    def edit_file(self, path: str, old: str, new: str) -> str:
        full = self.path(path)
        if not os.path.isfile(full):
            return f"文件不存在：{path}"
        old = "" if old is None else str(old)
        if not old:
            return "old 不能为空"
        try:
            with open(full, encoding="utf-8", errors="replace") as f:
                text = f.read()
        except Exception as exc:  # noqa: BLE001
            return f"读取失败：{exc}"
        hits = text.count(old)
        if hits == 0:
            return "替换失败：old 在文件中不存在（请先读取确认原文）"
        if hits > 1:
            return f"替换失败：old 出现 {hits} 次，不唯一，请给出更长的上下文"
        self.write_file(path, text.replace(old, str(new), 1))
        return f"已替换 {self.rel(full)} 中 1 处"

    def list_dir(self, path: str = ".", depth: int = 2) -> str:
        base = self.path(path)
        if not os.path.isdir(base):
            return f"目录不存在：{path}"
        lines: list[str] = []
        base_depth = base.rstrip(os.sep).count(os.sep)
        for root, dirs, files in os.walk(base):
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
            cur = root.rstrip(os.sep).count(os.sep) - base_depth
            if cur >= depth:
                dirs[:] = []
            indent = "  " * cur
            name = os.path.basename(root) or root
            lines.append(f"{indent}{name}/")
            for f in sorted(files):
                try:
                    size = os.path.getsize(os.path.join(root, f))
                except OSError:
                    size = 0
                lines.append(f"{indent}  {f}  ({size}B)")
            if len(lines) > 400:
                lines.append("...（列表过长已截断）")
                return "\n".join(lines)
        return "\n".join(lines) or "(空目录)"

    def grep(self, pattern: str, path: str = ".", glob: str | None = None, max_hits: int = 120) -> str:
        try:
            rx = re.compile(pattern)
        except re.error as exc:
            return f"正则语法错误：{exc}"
        base = self.path(path)
        if os.path.isfile(base):
            files = [base]
        else:
            files = []
            for root, dirs, names in os.walk(base):
                dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
                for n in names:
                    if glob and not fnmatch.fnmatch(n, glob):
                        continue
                    files.append(os.path.join(root, n))
        hits = []
        for fp in files:
            try:
                if os.path.getsize(fp) > 3_000_000:
                    continue
                with open(fp, encoding="utf-8", errors="ignore") as f:
                    for i, line in enumerate(f, 1):
                        if rx.search(line):
                            hits.append(f"{self.rel(fp)}:{i}: {line.rstrip()[:300]}")
                            if len(hits) >= max_hits:
                                return "\n".join(hits) + f"\n...（命中超过 {max_hits} 条已截断）"
            except (OSError, UnicodeError):
                continue
        return "\n".join(hits) if hits else "（无命中）"

    def proc(self, command: str) -> str:
        command = str(command or "").strip()
        if not command:
            return "命令为空"
        with self._proc_lock:
            self._proc_seq += 1
            idx = self._proc_seq
        log_dir = ensure_dir(os.path.join(self.root, ".proc"))
        log_path = os.path.join(log_dir, f"{idx}.log")
        env = _child_env()
        try:
            fh = open(log_path, "w", encoding="utf-8", errors="replace")
            popen = subprocess.Popen(
                self._cmd(command), cwd=self.root, stdout=fh, stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL, env=env, start_new_session=(os.name != "nt"),
            )
        except Exception as exc:  # noqa: BLE001
            return f"启动失败：{exc}"
        return (f"已在后台启动，pid={popen.pid}\n日志：{self.rel(log_path)}\n"
                f"注意：进程可能在任务结束后仍存活，需要时自行终止。")

    # ------------------------------------------------------------ 快照
    def snapshot(self, max_files: int = 300) -> list[dict]:
        out = []
        for root, dirs, files in os.walk(self.root):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            for f in files:
                fp = os.path.join(root, f)
                try:
                    st = os.stat(fp)
                except OSError:
                    continue
                out.append({"path": self.rel(fp), "size": st.st_size})
                if len(out) >= max_files:
                    return out
        return out

    def copy_to(self, dst: str) -> str:
        dst = os.path.abspath(dst)
        ensure_dir(os.path.dirname(dst))
        if os.path.exists(dst):
            shutil.rmtree(dst, ignore_errors=True)
        shutil.copytree(self.root, dst, dirs_exist_ok=True)
        return dst


# ---------------------------------------------------------------- 统一分发

def dispatch_tool(ws: Workspace, name: str, args: dict) -> str:
    """把一次 tool_call 落到 Workspace 上，永远返回字符串（异常也变字符串）。"""
    args = args if isinstance(args, dict) else {}
    try:
        if name == "shell":
            return ws.shell(args.get("command", ""), args.get("timeout"))
        if name == "read_file":
            return ws.read_file(args.get("path", ""), args.get("start"), args.get("end"))
        if name == "write_file":
            return ws.write_file(args.get("path", ""), args.get("content", ""))
        if name == "edit_file":
            return ws.edit_file(args.get("path", ""), args.get("old", ""), args.get("new", ""))
        if name == "list_dir":
            return ws.list_dir(args.get("path", "."))
        if name == "grep":
            return ws.grep(args.get("pattern", ""), args.get("path", "."), args.get("glob"))
        if name == "proc":
            return ws.proc(args.get("command", ""))
        return f"未知工具：{name}"
    except Exception as exc:  # noqa: BLE001
        return f"工具执行异常（{name}）：{exc}"
