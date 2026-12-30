"""通用小工具：日志、随机名、jsonl 落盘、JSON 提取、文本截断。

Windows 注意：写文件一律「临时文件 + os.replace」，避免被杀软/索引器占用时报
errno 13；临时名带 pid + 线程 id，防止并发互相抢。
"""

from __future__ import annotations

import json
import os
import random
import re
import string
import threading
import time
from datetime import datetime

_IO_LOCK = threading.RLock()


# ---------------------------------------------------------------- 日志

def log(msg, tag="pipe"):
    ts = datetime.now().strftime("%H:%M:%S")
    line = f"[{ts}] [{tag}] {msg}"
    print(line, flush=True)
    return line


# ---------------------------------------------------------------- 基础

def rand_name(n: int = 8) -> str:
    alphabet = string.ascii_lowercase + string.digits
    return "".join(random.choices(alphabet, k=n))


def run_id() -> str:
    return time.strftime("%Y%m%d-%H%M%S") + "-" + rand_name(4)


def ensure_dir(path: str) -> str:
    if path:
        os.makedirs(path, exist_ok=True)
    return path


def clip(text, limit: int = 8000) -> str:
    text = "" if text is None else str(text)
    if len(text) <= limit:
        return text
    head = text[: int(limit * 0.7)]
    tail = text[-int(limit * 0.25):]
    return f"{head}\n...（已截断 {len(text) - len(head) - len(tail)} 字符）...\n{tail}"


def safe_name(text, limit: int = 40) -> str:
    keep = "".join(ch if (ch.isalnum() or ch in "._-") else "_" for ch in str(text))
    return keep[:limit].strip("._-") or "item"


# ---------------------------------------------------------------- JSON / JSONL

def append_jsonl(path: str, obj) -> None:
    line = json.dumps(obj, ensure_ascii=False, default=str)
    with _IO_LOCK:
        ensure_dir(os.path.dirname(path) or ".")
        with open(path, "a", encoding="utf-8") as f:
            f.write(line + "\n")


def write_json(path: str, obj, indent: int = 2) -> None:
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    with _IO_LOCK:
        ensure_dir(os.path.dirname(path) or ".")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=indent, default=str)
        try:
            os.replace(tmp, path)
        except OSError:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(obj, f, ensure_ascii=False, indent=indent, default=str)
            try:
                os.remove(tmp)
            except OSError:
                pass


def write_text(path: str, text: str) -> None:
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    with _IO_LOCK:
        ensure_dir(os.path.dirname(path) or ".")
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        try:
            os.replace(tmp, path)
        except OSError:
            with open(path, "w", encoding="utf-8", newline="\n") as f:
                f.write(text)
            try:
                os.remove(tmp)
            except OSError:
                pass


def read_json(path: str, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def read_jsonl(path: str, limit=None):
    rows = []
    if not os.path.isfile(path):
        return rows
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except Exception:
                continue
    if limit:
        rows = rows[-limit:]
    return rows


# ---------------------------------------------------------------- JSON 提取

_FENCE_RE = re.compile(r"```(?:json|JSON)?\s*([\s\S]*?)```")


def extract_json(text: str):
    """从模型输出里抠出第一个 JSON 对象/数组，容忍 markdown 围栏与前后废话。"""
    if not text:
        return None
    text = str(text).strip()
    for m in _FENCE_RE.finditer(text):
        candidate = m.group(1).strip()
        try:
            return json.loads(candidate)
        except Exception:
            pass
    try:
        return json.loads(text)
    except Exception:
        pass
    # 扫第一个 { 或 [ 到匹配的收尾
    for opener, closer in (("{", "}"), ("[", "]")):
        start = text.find(opener)
        if start < 0:
            continue
        depth = 0
        in_str = False
        esc = False
        for i in range(start, len(text)):
            ch = text[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == opener:
                depth += 1
            elif ch == closer:
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(text[start: i + 1])
                    except Exception:
                        break
    return None


# ---------------------------------------------------------------- 文本处理

def last_n_chars(text: str, n: int = 4000) -> str:
    text = "" if text is None else str(text)
    return text if len(text) <= n else "..." + text[-n:]


def strip_think(text: str) -> str:
    return re.sub(r"<think(?:ing)?>[\s\S]*?</think(?:ing)?>", "", text or "", flags=re.I).strip()
