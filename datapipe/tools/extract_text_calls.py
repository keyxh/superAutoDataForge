"""从 events 里捞出被当作普通文本输出的工具调用，提取题面。

背景：有些模型不走原生 tool_calls，而是把调用写成
<tool_call>{"name": "...", "question": "..."}</tool_call> 文本。
旧版解析器只认原生字段，这些调用被当成普通回复丢掉，题目就埋在 events 里了。

这里按 task 把 ask 阶段的流式 delta 拼起来，正则找 <tool_call>，解析出 question。
"""

from __future__ import annotations

import argparse
import collections
import json
import os
import re
import sys

CALL = re.compile(r"<tool_call>\s*(\{.*?\})\s*</tool_call>", re.S)


def extract_run(events_path: str) -> list[dict]:
    if not os.path.isfile(events_path):
        return []
    buf: dict[str, str] = collections.defaultdict(str)
    with open(events_path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                e = json.loads(line)
            except Exception:
                continue
            if e.get("kind") != "delta":
                continue
            d = e.get("data") or {}
            stage = e.get("stage") or ""
            if stage and stage != "ask":
                continue
            text = d.get("text") or ""
            if not text:
                continue
            buf[e.get("task") or ""] += text

    out = []
    for task, text in buf.items():
        for m in CALL.finditer(text):
            raw = m.group(1)
            try:
                obj = json.loads(raw)
            except Exception:
                continue
            q = obj.get("question") or (obj.get("arguments") or {}).get("question")
            if not q or len(str(q)) < 50:
                continue
            out.append({
                "task": task,
                "model": obj.get("model"),
                "language": obj.get("language") or "",
                "constraints": obj.get("constraints") or "",
                "question": str(q),
                "run": os.path.basename(os.path.dirname(events_path)),
            })
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default="output")
    ap.add_argument("--out", default="output/_extracted_questions.jsonl")
    args = ap.parse_args()

    rows: list[dict] = []
    seen = set()
    for run in sorted(os.listdir(args.root)):
        p = os.path.join(args.root, run, "events.jsonl")
        if not os.path.isfile(p):
            continue
        got = extract_run(p)
        for r in got:
            key = r["question"][:120]
            if key in seen:
                continue
            seen.add(key)
            rows.append(r)
        if got:
            print(f"  {run}: {len(got)} 条")

    with open(args.out, "w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(f"合计 {len(rows)} 条 -> {args.out}")
    if rows:
        langs = collections.Counter(r["language"] or "?" for r in rows)
        print("语言:", dict(langs))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
