"""产物提取：把解题输出里的代码块落到工作目录，供 judge 真跑。

chatcode / toolcall / agent 三条线都会用到：
- chatcode：提取 HTML / Python / JS 单文件
- toolcall：提取 toolcall.py 与 schema.json
- agent：产物本身就在环境目录里，这里只做兜底
"""

from __future__ import annotations

import re

from ..core.env import Workspace

_FENCE = re.compile(r"```([a-zA-Z0-9_+-]*)\s*\n([\s\S]*?)```")

_EXT = {
    "python": "py", "py": "py", "javascript": "js", "js": "js", "typescript": "ts",
    "html": "html", "css": "css", "json": "json", "bash": "sh", "sh": "sh",
    "shell": "sh", "java": "java", "cpp": "cpp", "c": "c", "go": "go", "rust": "rs",
}

_DEFAULT_NAME = {
    "html": "index.html", "py": "main.py", "js": "main.js", "ts": "main.ts",
    "css": "style.css", "json": "data.json", "sh": "run.sh", "java": "Main.java",
    "cpp": "main.cpp", "c": "main.c", "go": "main.go", "rs": "main.rs",
}


def extract_code_blocks(text: str) -> list[dict]:
    blocks = []
    for m in _FENCE.finditer(text or ""):
        lang = (m.group(1) or "").strip().lower()
        code = m.group(2)
        if not code.strip():
            continue
        blocks.append({"lang": lang, "code": code})
    return blocks


def _pick_name(block: dict, index: int) -> str:
    ext = _EXT.get(block["lang"], "")
    if not ext:
        code = block["code"]
        if "<html" in code.lower() or "<!doctype" in code.lower():
            ext = "html"
        elif code.lstrip().startswith(("{", "[")):
            ext = "json"
        elif "def " in code or "import " in code:
            ext = "py"
        else:
            ext = "txt"
    base = _DEFAULT_NAME.get(ext, f"block_{index}.{ext}")
    return base


def materialize_code(artifact_text: str, ws: Workspace, *, prefer: str = "") -> list[str]:
    """把代码块写进工作区，返回写出的相对路径列表。"""
    blocks = extract_code_blocks(artifact_text)
    if prefer:
        blocks.sort(key=lambda b: 0 if _EXT.get(b["lang"]) == prefer else 1)
    written = []
    used = set()
    for i, block in enumerate(blocks):
        name = _pick_name(block, i)
        stem, dot, ext = name.partition(".")
        if name in used:
            name = f"{stem}_{i}.{ext}" if dot else f"{name}_{i}"
        used.add(name)
        ws.write_file(name, block["code"])
        written.append(name)
    return written


def primary_code_path(written: list[str]) -> str:
    for name in written:
        if name.endswith(".html"):
            return name
    for name in written:
        if name.endswith(".py"):
            return name
    return written[0] if written else ""


def looks_like_code(text: str) -> bool:
    return bool(_FENCE.search(text or ""))
