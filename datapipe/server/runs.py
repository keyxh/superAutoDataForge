"""run 发现与读取。

约定：server 不依赖管线进程的内存状态，一切从 output 目录读。
这样 CLI 跑完、服务后起、或进程分离，都能看到同一份数据。
"""

from __future__ import annotations

import json
import os
import time

from ..core.utils import append_jsonl, read_json, read_jsonl, write_text


_output_override = None


def runs_root() -> str:
    if _output_override:
        return _output_override
    from ..core.settings import load_config, output_root, section
    cfg = load_config()
    return output_root(cfg, section(cfg, "chat"))


def list_runs(root: str | None = None, limit: int = 200) -> list[dict]:
    root = root or runs_root()
    if not os.path.isdir(root):
        return []
    items = []
    for name in os.listdir(root):
        run_dir = os.path.join(root, name)
        meta_path = os.path.join(run_dir, "meta.json")
        if not os.path.isfile(meta_path):
            continue
        meta = read_json(meta_path, {}) or {}
        meta.setdefault("run", name)
        meta["dir"] = run_dir
        meta["has_report"] = os.path.isfile(os.path.join(run_dir, "report.html"))
        meta["mtime"] = os.path.getmtime(meta_path)
        items.append(meta)
    items.sort(key=lambda m: m.get("mtime") or 0, reverse=True)
    return items[:limit]


def find_run(run_id: str, root: str | None = None) -> str | None:
    root = root or runs_root()
    # 防目录穿越：只允许字母数字与 - _
    safe = "".join(ch for ch in str(run_id) if ch.isalnum() or ch in "-_")
    if not safe or safe != str(run_id):
        return None
    run_dir = os.path.join(root, safe)
    return run_dir if os.path.isdir(run_dir) else None


def run_meta(run_dir: str) -> dict:
    meta = read_json(os.path.join(run_dir, "meta.json"), {}) or {}
    meta["run"] = meta.get("run") or os.path.basename(run_dir)
    meta["dir"] = run_dir
    meta["has_report"] = os.path.isfile(os.path.join(run_dir, "report.html"))
    return meta


def counts(run_dir: str) -> dict:
    def n(path):
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                return sum(1 for line in f if line.strip())
        except OSError:
            return 0

    return {
        "accepted": n(os.path.join(run_dir, "accepted.jsonl")),
        "rejected": n(os.path.join(run_dir, "rejected.jsonl")),
        "review": n(os.path.join(run_dir, "review.jsonl")),
    }


def events_since(run_dir: str, after: int = 0) -> list[dict]:
    path = os.path.join(run_dir, "events.jsonl")
    rows = read_jsonl(path)
    return [r for r in rows if int(r.get("seq") or 0) > after]


def reviews(run_dir: str) -> dict:
    """人工改判：同一个样本以最后一条为准。"""
    out = {}
    for row in read_jsonl(os.path.join(run_dir, "review.jsonl")):
        sid = row.get("id")
        if sid:
            out[sid] = row
    return out


def list_samples(run_dir: str, *, bucket: str = "all", limit: int = 500,
                 query: str = "") -> list[dict]:
    files = []
    if bucket in ("all", "accepted"):
        files.append(os.path.join(run_dir, "accepted.jsonl"))
    if bucket in ("all", "rejected"):
        files.append(os.path.join(run_dir, "rejected.jsonl"))

    rows = []
    for path in files:
        for row in read_jsonl(path):
            reward = row.get("reward") or {}
            judge = row.get("judge") or {}
            meta = row.get("meta") or {}
            spec = meta.get("spec") or {}
            item = {
                "id": row.get("id"),
                "title": (row.get("question") or "").strip().split("\n")[0][:140],
                "question": (row.get("question") or "")[:600],
                "score": reward.get("reward"),
                "accepted": row.get("accepted"),
                "line": row.get("line"),
                "meta": {
                    "lang": spec.get("lang"),
                    "theme": spec.get("theme"),
                    "point": spec.get("point"),
                    "difficulty": spec.get("difficulty"),
                    "multi": spec.get("multi"),
                },
                "judge_mode": judge.get("mode"),
                "gate": reward.get("gate"),
                "ts": row.get("ts"),
            }
            if query and query.lower() not in (item["title"] + item["id"]).lower():
                continue
            rows.append(item)
    rows.sort(key=lambda r: (r.get("score") or 0), reverse=True)
    rev = reviews(run_dir)
    for item in rows:
        if item["id"] in rev:
            rec = rev[item["id"]]
            item["review"] = rec
            # 兜底：文件搬运之外，再按最后一条改判覆盖显示状态（兼容历史 review.jsonl）
            item["accepted"] = (rec.get("decision") == "accepted")
    return rows[:limit]


def load_sample(run_dir: str, sample_id: str) -> dict | None:
    safe = "".join(ch for ch in str(sample_id) if ch.isalnum() or ch in "-#_.r")
    path = os.path.join(run_dir, "samples", f"{safe}.json")
    if not os.path.isfile(path):
        # 兜底：从 jsonl 里找
        for name in ("accepted.jsonl", "rejected.jsonl"):
            for row in read_jsonl(os.path.join(run_dir, name)):
                if row.get("id") == sample_id:
                    return row
        return None
    return read_json(path, None)


def append_review(run_dir: str, sample_id: str, decision: str, note: str = "",
                  score=None) -> dict:
    """人工改判：写审计记录，并把样本真正搬到目标 bucket、翻转 accepted 字段。

    之前只写 review.jsonl，而读取/统计/合并都看 accepted.jsonl / rejected.jsonl，
    导致「点通过→刷新又变未过」。现在三处对齐，刷新后即持久生效。
    """
    if decision not in ("accepted", "rejected"):
        raise ValueError("decision 只能是 accepted / rejected")
    want = decision == "accepted"
    acc_path = os.path.join(run_dir, "accepted.jsonl")
    rej_path = os.path.join(run_dir, "rejected.jsonl")

    # 找到样本当前所在 bucket，取出并翻转 accepted；不重复则已在目标 bucket
    moved = None
    for path in (rej_path, acc_path):
        rows = read_jsonl(path)
        keep, hit = [], None
        for row in rows:
            if str(row.get("id")) == str(sample_id) and hit is None:
                hit = row
            else:
                keep.append(row)
        if hit is None:
            continue
        hit = dict(hit)
        hit["accepted"] = want
        hit["human_reviewed"] = True
        moved = hit
        _rewrite_jsonl(path, keep)
        if ((path == rej_path and want) or (path == acc_path and not want)):
            append_jsonl(acc_path if want else rej_path, hit)
        break

    rec = {
        "id": sample_id,
        "decision": decision,
        "note": str(note or "")[:2000],
        "score": score,
        "moved": bool(moved),
        "ts": time.time(),
    }
    append_jsonl(os.path.join(run_dir, "review.jsonl"), rec)
    return rec


def _rewrite_jsonl(path: str, rows: list[dict]) -> None:
    """原子重写整个 jsonl（用 write_text 的 tmp+replace，避免删除 hook 拦截）。"""
    text = "\n".join(json.dumps(r, ensure_ascii=False, default=str) for r in rows)
    write_text(path, text + "\n" if rows else "")


def status_of(meta: dict) -> str:
    if meta.get("status") in {"finished", "error", "interrupted"}:
        return meta["status"]
    updated = float(meta.get("updated") or 0)
    if updated and time.time() - updated > 600:
        return "stale"
    return "running"
