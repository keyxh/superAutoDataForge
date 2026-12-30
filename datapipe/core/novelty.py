"""题目多样性控制（参考 Ornith-1.5 的三因子思路）。

Ornith 的任务奖励 = 有效性 × 前沿难度 × 新颖性：
- 有效性：脚手架能跑、答案可判定 —— 由 verify / judge 负责
- 前沿难度：采样成功率接近 0.2 的题最有价值 —— 由 judge 的 difficulty 与后续成功率统计负责
- 新颖性：与历史题目的最大相似度反向计分 —— 就是本文件

这里只做可落地的最小版：字符 n-gram Jaccard 去重 + 同批次缓冲。
"""

from __future__ import annotations

import hashlib
import re

_PUNCT = re.compile(r"[\s，。！？、；：“”‘’（）【】《》,.!?;:\"'()\[\]{}<>~`@#$%^&*+=|\\/—-]+")


def normalize(text: str) -> str:
    text = (text or "").lower()
    text = _PUNCT.sub(" ", text)
    return " ".join(text.split())


def ngrams(text: str, n: int = 3) -> set[str]:
    text = normalize(text)
    if len(text) <= n:
        return {text} if text else set()
    return {text[i:i + n] for i in range(len(text) - n + 1)}


def jaccard(a: str, b: str, n: int = 3) -> float:
    ga, gb = ngrams(a, n), ngrams(b, n)
    if not ga or not gb:
        return 0.0
    inter = len(ga & gb)
    return inter / max(1, len(ga | gb))


def fingerprint(text: str) -> str:
    return hashlib.md5(normalize(text).encode("utf-8")).hexdigest()[:12]


class NoveltyBuffer:
    """同一次 run 内的题目缓冲，用来压掉同质化。"""

    def __init__(self, threshold: float = 0.62, n: int = 3):
        self.threshold = float(threshold)
        self.n = int(n)
        self.items: list[dict] = []
        self._prints: set[str] = set()

    def max_sim(self, text: str) -> float:
        if not self.items:
            return 0.0
        return max(jaccard(text, it["text"], self.n) for it in self.items)

    def is_fresh(self, text: str) -> bool:
        fp = fingerprint(text)
        if fp in self._prints:
            return False
        return self.max_sim(text) < self.threshold

    def add(self, text: str, meta: dict | None = None) -> None:
        if not text:
            return
        self.items.append({"text": text, "meta": meta or {}, "fp": fingerprint(text)})
        self._prints.add(fingerprint(text))

    def best_of(self, candidates: list, *, key=lambda x: x, limit: int = 0) -> list:
        """从候选里挑出彼此不重复的前若干个（贪心，相似度高的丢弃）。"""
        picked = []
        for cand in candidates:
            text = key(cand)
            if not text:
                continue
            if any(jaccard(text, key(p), self.n) >= self.threshold for p in picked):
                continue
            picked.append(cand)
            if limit and len(picked) >= limit:
                break
        return picked

    def __len__(self) -> int:
        return len(self.items)
