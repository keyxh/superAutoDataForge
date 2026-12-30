"""出题难度注入。

思路：难度不是让模型自己"感觉"，而是：
1. 按配置的分布抽一个档位（easy / medium / hard）
2. 把该档的具体约束写进出题提示词（可执行的要求，不是形容词）
3. judge 给出实际难度，回写样本，便于事后核对是否跑偏

默认走 easy：明确目标、常见场景、一步推理、不设陷阱。
"""

from __future__ import annotations

import random

from .settings import weighted_pick

PROFILES = {
    "easy": {"easy": 0.62, "medium": 0.33, "hard": 0.05},
    "balanced": {"easy": 0.3, "medium": 0.5, "hard": 0.2},
    "hard": {"easy": 0.1, "medium": 0.4, "hard": 0.5},
}

LEVEL_SPEC = {
    "easy": {
        "target": 2,
        "label": "简单",
        "rules": [
            "单一明确目标：一句话能说清用户想要什么，不要夹带第二个诉求",
            "常见场景：日常开发或生活里真会遇到，不需要专门领域知识",
            "最多一步推理，或一次信息查找就能得出结论",
            "不设陷阱：不考冷门边界、不要求权衡取舍、不故意留歧义",
            "答案长度适中：不需要长篇论证，代码不超过 60 行",
            "条件给全：需要的数据、约束、输入示例都直接写在题面里",
        ],
    },
    "medium": {
        "target": 3,
        "label": "中等",
        "rules": [
            "目标明确，但需要两步以上处理（例如先取数再加工）",
            "至少有一个约束条件需要自行落实（边界、格式、兼容性）",
            "允许一处需要判断的取舍，但要有明显更优解",
            "答案长度中等，代码不超过 150 行",
        ],
    },
    "hard": {
        "target": 4,
        "label": "较难",
        "rules": [
            "多约束并存，需要设计取舍",
            "至少一个容易被忽略的边界或失败路径",
            "需要组合多个能力点，单点知识不够",
            "允许较长答案，但必须有明确可判定的完成标准",
        ],
    },
}

ORDER = ["easy", "medium", "hard"]


def pick_difficulty(cfg: dict | None, rng: random.Random | None = None) -> dict:
    cfg = cfg or {}
    profile = str(cfg.get("profile") or "easy")
    levels = cfg.get("levels") if isinstance(cfg.get("levels"), dict) and cfg.get("levels") else PROFILES.get(profile)
    if not levels:
        levels = PROFILES["easy"]

    max_level = int(cfg.get("max_level") or 5)
    allowed = {}
    for level, weight in levels.items():
        if level not in LEVEL_SPEC:
            continue
        if LEVEL_SPEC[level]["target"] > max_level:
            continue
        allowed[level] = weight
    if not allowed:
        allowed = {"easy": 1.0}

    level = weighted_pick(allowed, rng or random)
    spec = LEVEL_SPEC[level]
    return {
        "level": level,
        "target": spec["target"],
        "label": spec["label"],
        "profile": profile,
    }


def inject_text(difficulty: dict | None) -> str:
    """生成可直接拼进出题提示词的难度约束段。"""
    if not difficulty:
        return ""
    level = difficulty.get("level") or "easy"
    spec = LEVEL_SPEC.get(level) or LEVEL_SPEC["easy"]
    lines = [f"## 难度要求（{spec['label']}，目标难度 {spec['target']}/5）"]
    lines += [f"- {r}" for r in spec["rules"]]
    lines.append("- 难度靠题目本身控制，不要在题面里写\"这题很简单\"之类的话")
    return "\n".join(lines)


def describe(difficulty: dict | None) -> str:
    if not difficulty:
        return ""
    return f"{difficulty.get('level', 'easy')}({difficulty.get('target', 2)}/5)"
