"""配置加载与加权抽样。

配置是「单配置、按管线分节」：
{
  "api": {...默认...},
  "common": {...},
  "chat": {...}, "chatcode": {...}, "toolcall": {...}, "agent": {...}
}
每节可写自己的 "api" 覆盖默认（合并而非替换）。
"""

from __future__ import annotations

import json
import os
import random

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CONFIG_PATH = os.path.join(ROOT, "config", "config.json")

LINES = ("chat", "toolcall", "agent")
ROLES = ("ask", "solve", "judge")

_cache: dict = {"mtime": 0.0, "path": "", "cfg": None}


def normalize_api(api: dict | None, defaults: dict | None = None,
                  models: dict | None = None) -> dict:
    """把 api 配置归一化成 {role: [endpoint, ...]}。

    支持的写法：
    - 单对象 {"base_url": ..., "model": ...} → 三角色共用一条
    - 角色映射 {"ask": [{...}], "solve": [...], "judge": [...]}
    - 条目里用 {"model_ref": "qwen", "count": 5} 引用 models 并展开并发条数

    条目数就是该角色的并发上限；ask 的条数 = 同时进行的任务数（终端数）。
    """
    api = api or {}
    defaults = {k: v for k, v in (defaults or {}).items() if not str(k).startswith("_")}
    models = models or {}

    def merge(entry: dict) -> dict:
        e = {k: v for k, v in entry.items() if not str(k).startswith("_")}
        ref = e.pop("model_ref", None)
        base = dict((models or {}).get(ref) or {}) if ref else {}
        return {**defaults, **base, **e}

    def expand(entry: dict) -> list[dict]:
        merged = merge(entry)
        count = int(merged.pop("count", 1) or 1)
        return [dict(merged) for _ in range(max(1, min(count, 64)))]

    if api.get("base_url"):
        base = merge(api)
        return {role: [dict(base)] for role in ROLES}

    out: dict[str, list[dict]] = {}
    for role in ROLES:
        value = api.get(role)
        if isinstance(value, dict):
            value = [value]
        items: list[dict] = []
        for entry in value or []:
            if isinstance(entry, dict):
                items.extend(expand(entry))
        out[role] = items

    fallback = out["ask"] or out["solve"] or out["judge"]
    if not fallback:
        raise ValueError("api 里没有任何可用模型配置")
    for role in ROLES:
        if not out[role]:
            out[role] = [dict(x) for x in fallback]
    return out


def load_config(path: str | None = None) -> dict:
    path = path or CONFIG_PATH
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        raise FileNotFoundError(f"配置不存在：{path}")
    if _cache["cfg"] is not None and _cache["path"] == path and _cache["mtime"] == mtime:
        return _cache["cfg"]
    with open(path, encoding="utf-8") as f:
        cfg = json.load(f)
    cfg["_path"] = path
    cfg["_root"] = ROOT
    _cache.update({"mtime": mtime, "path": path, "cfg": cfg})
    return cfg


def section(cfg: dict, line: str) -> dict:
    """取某条线的配置，并把顶层 api / common 合并进来。"""
    if line not in cfg:
        raise KeyError(f"配置缺少管线节：{line}")
    legacy = line == "chat" and "chatcode" in cfg
    sec = dict(cfg["chatcode"] if legacy else cfg[line])
    defaults = cfg.get("api_defaults") or {}
    models = cfg.get("models") or {}
    # 调度模式必须先定：pool（轮转制）用 models 控制端点 rpm/thread；
    # agent（按 agent 配置）只用 api 条目的 count/thread/rpm，两种模式不混。
    schedule = str(sec.get("schedule") or cfg.get("schedule") or "role").lower()
    api_models = models if schedule == "pool" else None
    api = normalize_api(cfg.get("api") or {}, defaults, api_models)
    if sec.get("api"):
        api = normalize_api(sec.get("api"), defaults, api_models)
    sec["api"] = api
    sec["schedule"] = schedule
    common = dict(cfg.get("common") or {})
    common.update({k: v for k, v in (sec.get("common") or {}).items() if v is not None})
    sec["common"] = common
    # chatcode 没有独立技术点表时，继承 chat 的 topic3（语言 → 技术点）
    if legacy:
        base = cfg.get("chat") or {}
        if not sec.get("topic3"):
            sec["topic3"] = base.get("topic3") or {}
    # 顶层难度配置下发到各线，允许各节用 difficulty 覆盖
    if not isinstance(sec.get("difficulty"), dict) or not sec.get("difficulty"):
        sec["difficulty"] = cfg.get("difficulty") or {}
    sec["line"] = line
    return sec


def weighted_pick(weights: dict, rng: random.Random | None = None) -> str:
    """按权重抽一个 key。空字典返回空串；权重全 0 时均匀抽。"""
    if not weights:
        return ""
    rng = rng or random
    items = [(str(k), max(0.0, float(v or 0))) for k, v in weights.items()]
    total = sum(w for _, w in items)
    if total <= 0:
        return rng.choice([k for k, _ in items])
    r = rng.random() * total
    acc = 0.0
    for k, w in items:
        acc += w
        if r <= acc:
            return k
    return items[-1][0]


def normalize(weights: dict) -> dict:
    total = sum(max(0.0, float(v or 0)) for v in weights.values())
    if total <= 0:
        n = len(weights) or 1
        return {k: 1.0 / n for k in weights}
    return {k: max(0.0, float(v or 0)) / total for k, v in weights.items()}


def resolve_topic3(sec: dict, lang: str) -> dict:
    """语言 → 技术点权重。细粒度子主题直接写在 topic3 里。"""
    topic3 = sec.get("topic3") or {}
    if lang in topic3:
        return topic3[lang]
    # toolcall 这类只有 theme 的线
    return sec.get("theme") or {"other": 1.0}


def sample_spec(line: str, sec: dict, rng: random.Random) -> dict:
    """抽一条任务规格：单/多轮 → 语言 → 主题 → 具体技术点 → 难度档。"""
    from .difficulty import pick_difficulty

    # agent 是"一个任务描述"，没有单轮/多轮的概念，固定 1 轮；
    # 只有对话类（chat / chatcode）和 toolcall 才按 multi 概率抽轮次
    if line == "agent":
        multi, turns = False, 1
    else:
        multi_ratio = float(sec.get("multi", 0.0) or 0.0)
        multi = rng.random() < multi_ratio
        turns = 1
        if multi:
            lo, hi = (2, 4) if line in ("chat", "chatcode") else (2, 3)
            turns = rng.randint(lo, hi)

    # agent 层级：topic=语言，topic2=任务形态，topic3=按语言分的主题
    topics = sec.get("Topic") or sec.get("topic") or sec.get("topic1") or {}
    lang = weighted_pick(topics, rng) if topics else ""

    theme = ""
    domain = ""
    if line in ("chat", "chatcode"):
        theme = weighted_pick(sec.get("topic2") or {}, rng)

    if line == "agent":
        from .task_chains import pick_chain
        from .domains import DOMAINS
        # 形态走 topic2（env_new / direct / env_fix ...），没配才退回代码默认
        forms = sec.get("topic2") or {}
        point = weighted_pick(forms, rng) if forms else pick_chain(rng)
        # 主题走 topic3[lang]，细粒度子主题直接按权重写在这里
        lang_themes = (sec.get("topic3") or {}).get(lang) or {}
        theme = ""
        domain = weighted_pick(lang_themes, rng) if lang_themes else DOMAINS[rng.randrange(len(DOMAINS))]
    elif line == "toolcall":
        # 业务项轮转 + 一点随机，保证一批里不连续撞车
        biz = [str(x) for x in (sec.get("business") or []) if str(x).strip()]
        point = biz[rng.randrange(len(biz))] if biz else "通用"
    else:
        lang_weights = resolve_topic3(sec, lang) if lang else (sec.get("theme") or {})
        point = weighted_pick(lang_weights, rng)

    # chat 管线里，题材（topic1/lang）决定这条走纯对话还是代码题：
    # 题材命中 code_topics（如"网页小工具/单文件脚本"）→ chatcode；否则纯 chat。
    # 显式 pipeline=chatcode 时强制走代码题。
    code_topics = {str(x) for x in (sec.get("code_topics") or [])}
    if line == "chatcode":
        code_mode = True
    elif line == "chat":
        code_mode = lang in code_topics
    else:
        code_mode = False

    return {
        "line": line,
        "multi": multi,
        "turns": turns,
        "lang": lang,
        "theme": theme,
        "point": point,
        "domain": domain,
        "difficulty": pick_difficulty(sec.get("difficulty"), rng),
        "fullstack": bool(sec.get("fullstack")),
        "code_mode": code_mode,
    }


def describe_spec(spec: dict) -> str:
    from .difficulty import describe as describe_difficulty

    bits = []
    if spec.get("lang"):
        bits.append(spec["lang"])
    if spec.get("theme"):
        bits.append(spec["theme"])
    if spec.get("point"):
        bits.append(spec["point"])
    mode = f"多轮×{spec['turns']}" if spec.get("multi") else "单轮"
    diff = describe_difficulty(spec.get("difficulty"))
    tail = f" | {diff}" if diff else ""
    return f"{mode} | " + " / ".join(bits) + tail


def output_root(cfg: dict, sec: dict) -> str:
    out = (sec.get("common") or {}).get("output") or (cfg.get("common") or {}).get("output") or "output"
    if not os.path.isabs(out):
        out = os.path.join(ROOT, out)
    return out
