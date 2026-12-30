"""agent 出题内部的二级菜单：任务形态。

这不是配置项，而是出题 agent 在选择「出什么题」时的一个子维度。
放在代码里，配置文件只留语言和步数，避免 config 变成大杂烩。

direct      空目录从零做一个项目（没有初始环境，出题人只给需求和验收脚本）
env_new     已有项目上加功能
env_fix     修 bug（修完要求前后联调：先记录修复前行为，修完对比验证）
env_check   环境里埋了一个会报错的坑，考察模型的排查定位能力
env_read    读代码写文档
env_test    补测试
"""

from __future__ import annotations

import random

from .settings import weighted_pick

CHAINS: dict[str, float] = {
    "direct": 0.34,
    "env_new": 0.24,
    "env_fix": 0.18,
    "env_check": 0.12,
    "env_read": 0.07,
    "env_test": 0.04,
    "other": 0.01,
}

BRIEF = {
    "direct": "空目录从零做项目：只给需求和验收标准，不提供初始代码",
    "env_new": "在已有项目上新增一块功能，原有代码可运行但不能满足新需求",
    "env_fix": "项目能跑但结果不对，需要定位并修复缺陷；修复前先运行一遍记录当前（错误）行为作为基线，修完再跑一遍对比确认前后联调通过",
    "env_check": "环境里埋了一个会导致报错/异常的问题，不告诉模型错在哪；模型需要自己跑、看报错、定位根因并修复，考察排查能力",
    "env_read": "读现有代码，产出一份准确的设计说明 / 接口文档",
    "env_test": "给现有项目补测试，覆盖题目指定的行为",
    "other": "其他形态（由出题人自行设计，但必须可客观验收）",
}

NEEDS_ENV = {"env_new", "env_fix", "env_check", "env_read", "env_test"}


def pick_chain(rng: random.Random | None = None) -> str:
    return weighted_pick(CHAINS, rng or random)


def needs_env(chain: str) -> bool:
    """direct 不需要预置项目；其余形态要先搭出可运行的底子。"""
    return chain in NEEDS_ENV


def brief(chain: str) -> str:
    return BRIEF.get(chain, BRIEF["other"])
