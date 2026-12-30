"""miniagent 的工具层：薄封装统一 schema 与沙箱分发。

保留独立文件的意义：解题 agent 的工具集以后可能和出题/评审分叉
（例如加 todo、加子代理、限制写权限），改动集中在这里。
"""

from __future__ import annotations

from ....core.env import Workspace, dispatch_tool
from ....core.schema import tools_for

READ_ONLY = {"read_file", "list_dir", "grep"}
WRITE = {"write_file", "edit_file"}
EXEC = {"shell", "proc"}


def build(env_dir: str, *, timeout: int = 120, agent: str = "solve"):
    ws = Workspace(env_dir, timeout=timeout, tag="miniagent")
    tools = tools_for(agent)

    def dispatch(name: str, args: dict) -> str:
        return dispatch_tool(ws, name, args)

    return ws, tools, dispatch
