"""上下文预算管理（参考 mini-claude-code 的两级压缩）。

背景：agent 多轮工具调用会把上下文迅速撑满，工具输出往往占 80% 以上。
策略：
1. 未超预算 → 原样返回
2. 超预算 → 先把旧工具输出 stub 成摘要（便宜、无损语义）
3. 还超 → 丢最早的完整轮次（保留 system 与最近若干轮）

硬约束：system 消息和最近 keep_recent 条永不压缩/删除；
assistant.tool_calls 与其后的 tool 响应必须成组处理，不能拆散。
"""

from __future__ import annotations

from ....core.utils import clip


def estimate_chars(messages: list[dict]) -> int:
    total = 0
    for m in messages:
        total += len(str(m.get("content") or ""))
        total += len(str(m.get("reasoning_content") or ""))
        for tc in m.get("tool_calls") or []:
            total += len(str((tc.get("function") or {}).get("arguments") or ""))
    return total


class ContextManager:
    def __init__(self, *, max_chars: int = 120_000, keep_recent: int = 10,
                 stub_chars: int = 260):
        self.max_chars = int(max_chars)
        self.keep_recent = int(keep_recent)
        self.stub_chars = int(stub_chars)
        self.stats = {"compressions": 0, "stubbed": 0, "dropped": 0}

    def maybe_compress(self, messages: list[dict]) -> list[dict]:
        if estimate_chars(messages) <= self.max_chars:
            return messages
        msgs = self._stub_old_tools(list(messages))
        if estimate_chars(msgs) <= self.max_chars:
            return msgs
        msgs = self._drop_old_rounds(msgs)
        self.stats["compressions"] += 1
        return msgs

    # ---------------------------------------------------------- 一级：stub
    def _stub_old_tools(self, messages: list[dict]) -> list[dict]:
        # 从后往前保留最近 keep_recent 条不动，之前的 tool 输出做摘要
        cut = max(1, len(messages) - self.keep_recent)
        for i in range(cut):
            m = messages[i]
            if m.get("role") != "tool":
                continue
            content = str(m.get("content") or "")
            if len(content) <= self.stub_chars:
                continue
            head = content[: self.stub_chars // 2]
            tail = content[-self.stub_chars // 2:]
            messages[i] = {**m, "content": f"{head}\n...[已省略 {len(content)} 字符]...\n{tail}"}
            self.stats["stubbed"] += 1
        return messages

    # ---------------------------------------------------------- 二级：丢轮次
    def _drop_old_rounds(self, messages: list[dict]) -> list[dict]:
        if len(messages) <= self.keep_recent + 1:
            return messages
        head = messages[:1] if messages and messages[0].get("role") == "system" else []
        body = messages[len(head):]
        keep = body[-self.keep_recent:]

        # 保证 keep 不从一个 tool 消息开始（否则孤立）
        while keep and keep[0].get("role") == "tool":
            if not body:
                break
            keep = [body[len(body) - len(keep) - 1]] + keep
            if len(keep) > self.keep_recent + 2:
                break

        dropped = len(body) - len(keep)
        if dropped <= 0:
            return messages
        self.stats["dropped"] += dropped
        note = {"role": "user", "content": f"[早期 {dropped} 条消息已省略，以保持上下文预算；后续判断请基于最近观察]"}
        return head + [note] + keep


def compress_if_needed(messages: list[dict], cm: ContextManager) -> list[dict]:
    return cm.maybe_compress(messages)


__all__ = ["ContextManager", "estimate_chars", "compress_if_needed", "clip"]
