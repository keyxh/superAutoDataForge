"""mix 管线：按比重串调度 chat / toolcall / agent。

调度规则
- 比重串形如 "6:1:3"，依次对应 chatcode : toolcall : agent。总题数 n 用最大余数法
  按权重分摊，保证三者和恰好等于 n；再叠一层伪随机抖动（±权重内浮动），
  让每次的绝对条数略有差异，但长期比例稳定。
- 调度顺序也是伪随机：三条管线按权重抽签排先后（权重高的更可能先跑），
  不再固定 chat→toolcall→agent。seed 固定时结果可复现。
- 面板上每条管线有"退出"按钮：写入退出标记后该管线余额清零、状态置 exited，
  调度回到剩余管线继续跑（不会卡死在已退出的管线）。
"""

from __future__ import annotations

import os
import random
import time

from ..core import shellenv
from ..core.settings import output_root, section
from ..core.utils import ensure_dir, run_id, write_json
from .base import RunContext

RATIO_LINES = ("chat", "toolcall", "agent")  # 比重串位序：chatcode:toolcall:agent


def parse_weights(value) -> dict[str, float]:
    """把 "6:1:3" / [6,1,3] / {"chat":6,...} 解析成三条管线权重。"""
    if value is None or value == "":
        raise ValueError("mix 必须接收比重值，例如 --ratio 6:1:3（chatcode:toolcall:agent）")
    weights: dict[str, float] = {}
    if isinstance(value, str):
        parts = [p.strip() for p in value.split(":")]
        if len(parts) != len(RATIO_LINES):
            raise ValueError(f"mix 比重必须是 3 段（chat:toolcall:agent），收到：{value!r}")
        for line, p in zip(RATIO_LINES, parts):
            try:
                w = float(p)
            except ValueError as exc:
                raise ValueError(f"mix 比重不是数字：{p!r}") from exc
            if w < 0:
                raise ValueError(f"mix 比重不能为负：{p!r}")
            weights[line] = w
    elif isinstance(value, (list, tuple)):
        if len(value) != len(RATIO_LINES):
            raise ValueError(f"mix 比重必须是 3 项，收到：{value!r}")
        for line, w in zip(RATIO_LINES, value):
            weights[line] = float(w)
    elif isinstance(value, dict):
        for line in RATIO_LINES:
            v = value.get(line, 0)
            if isinstance(v, dict):
                v = v.get("max", v.get("min", 0))
            weights[line] = float(v or 0)
    else:
        raise ValueError(f"不支持的 mix 比重格式：{type(value).__name__}")
    if any(w < 0 for w in weights.values()):
        raise ValueError("mix 比重不能为负")
    if not any(w > 0 for w in weights.values()):
        raise ValueError("mix 比重不能全为 0")
    return weights


def allocation(weights: dict[str, float], total: int) -> dict[str, int]:
    """最大余数法把 total 按权重分摊；权重为 0 的管线不参与。"""
    active = {k: w for k, w in weights.items() if w > 0}
    s = sum(active.values())
    exact = {k: total * w / s for k, w in active.items()}
    counts = {k: int(v) for k, v in exact.items()}
    left = total - sum(counts.values())
    for k in sorted(active, key=lambda x: (exact[x] - counts[x], active[x]), reverse=True)[:left]:
        counts[k] += 1
    return {k: v for k, v in counts.items() if v > 0}


def weighted_order(counts: dict[str, int], rng: random.Random) -> list[str]:
    """按权重抽签决定管线先后：权重高的更可能排前，seed 固定可复现。"""
    pool = list(counts)
    order: list[str] = []
    while pool:
        total_w = sum(counts[k] for k in pool)
        r = rng.random() * total_w
        pick = pool[-1]
        for k in pool:
            r -= counts[k]
            if r <= 0:
                pick = k
                break
        order.append(pick)
        pool.remove(pick)
    return order


def exit_flag_path(parent_dir: str, line: str) -> str:
    return os.path.join(parent_dir, f".exit-{line}")


def run(cfg, args) -> int:
    from . import agent, chat, toolcall
    from ..server.app import serve

    env = shellenv.resolve()
    print(f"[env] {env['platform']} · shell={env['kind']} ({env['path']})", flush=True)

    ratio = getattr(args, "ratio", None) or cfg.get("mix_ratio")
    weights = parse_weights(ratio)
    total = args.n
    if total is None:
        common = cfg.get("common") or {}
        total = int(common.get("n") or 0)
    if not total:
        total = sum(int(w) for w in weights.values()) or 10
    counts = allocation(weights, total)

    root = args.output or output_root(cfg, section(cfg, "chat"))
    parent_id = run_id()
    parent_dir = ensure_dir(os.path.join(root, parent_id))
    seed = (cfg.get("common") or {}).get("seed")
    rng = random.Random(seed)
    order = weighted_order(counts, rng)

    children = [
        {"line": line, "n": counts[line], "left": counts[line],
         "run": f"{parent_id}-{line}", "status": "queued"}
        for line in order if counts.get(line)
    ]
    child_by_line = {c["line"]: c for c in children}
    meta = {"run": parent_id, "line": "mix", "schema_version": 2, "mode": args.mode or "sft",
            "n": sum(counts.values()), "ratio": ratio, "allocation": counts, "order": order,
            "children": children, "status": "running", "started": time.time()}

    def save():
        meta["updated"] = time.time()
        write_json(os.path.join(parent_dir, "meta.json"), meta)

    save()
    url, _ = serve(run_id=parent_id, open_browser=not args.no_open, port=args.port, output=root)
    print(f"[ui ] {url}", flush=True)
    runners = {"chat": chat.run, "toolcall": toolcall.run, "agent": agent.run}

    def apply_exits():
        """面板退出按钮：读标记文件，清掉对应管线的余额。"""
        changed = False
        for line, child in child_by_line.items():
            if child.get("exit_flag") or child.get("left", 0) <= 0:
                continue
            if os.path.isfile(exit_flag_path(parent_dir, line)):
                child["exit_flag"] = True
                child["left"] = 0
                child["status"] = "exited"
                print(f"[mix] {line}: 面板退出，跳过剩余", flush=True)
                changed = True
        return changed

    try:
        for line in order:
            child = child_by_line.get(line)
            if not child or child.get("left", 0) <= 0:
                continue
            apply_exits()
            if child.get("left", 0) <= 0:
                save()
                continue
            child["status"] = "running"
            save()
            try:
                ctx = RunContext(line, cfg, mode=meta["mode"], n=child["left"], slots=args.slots,
                                 output=root, run_id_override=child["run"],
                                 stop_flag=exit_flag_path(parent_dir, line))
                stats = runners[line](ctx)
                child["stats"] = stats
                child["left"] = 0
                child["status"] = "exited" if child.get("exit_flag") else "finished"
            except Exception as exc:
                child.update(status="error", error=str(exc))
                print(f"[mix] {line}: {exc}", flush=True)
            save()
        apply_exits()
    except KeyboardInterrupt:
        meta["status"] = "interrupted"
        save()
        return 130
    meta["status"] = "error" if any(c["status"] == "error" for c in children) else "finished"
    save()
    print("[mix] Done. Ctrl+C 关闭看板。", flush=True)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        return int(meta["status"] == "error")
