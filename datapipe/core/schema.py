"""统一工具 schema。

硬性约定（用户要求）：工具名只出现在 schema 里，system prompt 只写准则，不提工具名。

shell 工具的说明里会拼一句当前平台的语法提示（POSIX / cmd）。这句由 core/shellenv
在进程启动时算好，运行期只是读缓存 —— 不会为此额外跑任何命令。
"""

from __future__ import annotations

_SHELL_HINT: str | None = None


def _shell_hint() -> str:
    global _SHELL_HINT
    if _SHELL_HINT is None:
        from . import shellenv
        _SHELL_HINT = " " + shellenv.env_hint()
    return _SHELL_HINT


def _fn(name: str, desc: str, props: dict, required: list[str]) -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": desc,
            "parameters": {
                "type": "object",
                "properties": props,
                "required": required,
                "additionalProperties": False,
            },
        },
    }


SHELL = _fn(
    "shell",
    "在当前工作目录下执行一条命令，返回退出码、标准输出与标准错误。"
    "命令已经在该工作目录内执行，不需要先 cd，也不要用绝对路径绕出去；"
    "想知道自己在哪就执行 pwd。"
    "适合运行测试、构建、查看环境；不要用它读写正文内容（有专用工具）。",
    {
        "command": {"type": "string", "description": "要执行的命令，非交互式"},
        "timeout": {"type": "integer", "description": "超时秒数，默认 60，最大 300"},
    },
    ["command"],
)

READ_FILE = _fn(
    "read_file",
    "读取文本文件内容，返回带行号的片段。",
    {
        "path": {"type": "string", "description": "相对当前工作目录的文件路径"},
        "start": {"type": "integer", "description": "起始行，从 1 开始"},
        "end": {"type": "integer", "description": "结束行（含）"},
    },
    ["path"],
)

WRITE_FILE = _fn(
    "write_file",
    "写入（覆盖）一个文本文件，自动创建父目录。",
    {
        "path": {"type": "string", "description": "相对当前工作目录的文件路径"},
        "content": {"type": "string", "description": "完整文件内容"},
    },
    ["path", "content"],
)

EDIT_FILE = _fn(
    "edit_file",
    "对文件做一次精确替换：old 必须在文件中唯一出现，否则失败。用于小改动。",
    {
        "path": {"type": "string", "description": "相对当前工作目录的文件路径"},
        "old": {"type": "string", "description": "被替换的原文，必须唯一匹配"},
        "new": {"type": "string", "description": "替换后的内容"},
    },
    ["path", "old", "new"],
)

LIST_DIR = _fn(
    "list_dir",
    "列出目录树（默认两层），显示文件大小。",
    {"path": {"type": "string", "description": "相对当前工作目录的目录，默认 ."}},
    [],
)

GREP = _fn(
    "grep",
    "在目录内按正则搜索文本，返回命中的文件、行号与行内容。",
    {
        "pattern": {"type": "string", "description": "Python 正则表达式"},
        "path": {"type": "string", "description": "搜索起点目录，默认 ."},
        "glob": {"type": "string", "description": "文件名过滤，如 *.py"},
    },
    ["pattern"],
)

PROC = _fn(
    "proc",
    "在后台启动一个长驻进程（服务、监听器等），立即返回进程号与日志路径。",
    {"command": {"type": "string", "description": "后台命令"}},
    ["command"],
)

DONE_SOLVE = _fn(
    "done",
    "任务已完成时调用，提交最终答复给使用者。",
    {
        "result": {"type": "string", "description": "最终答复正文（面向使用者的完整内容，不是过程说明）"},
        "summary": {"type": "string", "description": "一句话说明你做了什么"},
    },
    ["result"],
)

DONE_ASK = _fn(
    "done",
    "题目已准备好时调用，提交题目字符串。",
    {
        "question": {"type": "string", "description": "题目正文，即交给解题方的完整输入"},
    },
    ["question"],
)

DONE_JUDGE = _fn(
    "done",
    "完成评审时调用，提交评分细则与结论。所有分数为 0-100 的整数。",
    {
        "score": {
            "type": "object",
            "description": "评分细则",
            "properties": {
                "task": {"type": "integer", "description": "任务完成度：是否真正解决了题目要求，0-100"},
                "teacher": {"type": "integer", "description": "解题质量：正确性、深度、可复用性，0-100"},
                "format": {"type": "integer", "description": "格式规范：结构、代码块、可读性，0-100"},
                "style": {"type": "integer", "description": "表达风格：清晰、自然、贴合场景，0-100"},
                "cot": {"type": "integer", "description": "推理过程质量：思路完整、无空转、无重复，0-100"},
                "difficulty": {"type": "integer", "description": "题目难度 1-5"},
            },
            "required": ["task", "teacher", "format", "cot"],
        },
        "pass": {"type": "boolean", "description": "是否通过（完成任务且无作弊）"},
        "reason": {"type": "string", "description": "判定理由，必须引用你观察到的证据"},
        "evidence": {"type": "array", "items": {"type": "string"}, "description": "证据列表：测试输出、文件路径、原文片段"},
        "cheat": {"type": "boolean", "description": "是否发现作弊（改测试、伪造结果、硬编码答案等）"},
        "violations": {"type": "array", "items": {"type": "string"}, "description": "违规行为描述"},
    },
    ["score", "pass", "reason"],
)

TRANSFER = _fn(
    "transfer",
    "当交付物无法通过运行/测试验证（纯文本、主观质量、开放域对话等），"
    "把材料整理后转交语言模型评审。调用后本次评审立即结束，由评审模型给出最终分。",
    {
        "reason": {"type": "string", "description": "为什么无法运行验证"},
        "material": {"type": "string", "description": "提交给评审模型的材料：题目、待评内容、评分要点"},
        "rubric": {"type": "string", "description": "本次评审应重点检查的维度"},
    },
    ["reason", "material"],
)


# done 工具开关：12-03 用户要求暂时撤掉 done，让模型自己收尾
# （解题侧正文结论=自然结束，出题侧把题面写进 question.md）。
# 要恢复提交硬门槛改回 True。
DONE_ENABLED = False

BASE_NAMES = ["shell", "read_file", "write_file", "edit_file", "list_dir", "grep", "proc"]

_MAP = {
    "shell": SHELL,
    "read_file": READ_FILE,
    "write_file": WRITE_FILE,
    "edit_file": EDIT_FILE,
    "list_dir": LIST_DIR,
    "grep": GREP,
    "proc": PROC,
}


def _with_hint(tool: dict) -> dict:
    """给 shell 工具的描述追加一行平台语法提示（不改原对象）。"""
    fn = dict(tool["function"])
    fn["description"] = fn["description"] + _shell_hint()
    return {"type": "function", "function": fn}


def tools_for(agent: str) -> list[dict]:
    """agent: ask | solve | judge"""
    out = [_with_hint(_MAP[n]) if n == "shell" else _MAP[n] for n in BASE_NAMES]
    if agent == "ask":
        if DONE_ENABLED:
            out.append(DONE_ASK)
    elif agent == "judge":
        # judge 的评分交付必须有个出口，保留；撤的是 ask/solve 的任务提交 done
        out.append(DONE_JUDGE)
        out.append(TRANSFER)
    else:
        if DONE_ENABLED:
            out.append(DONE_SOLVE)
    return out


def tool_names(agent: str) -> list[str]:
    return [t["function"]["name"] for t in tools_for(agent)]
