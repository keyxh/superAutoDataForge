"""VR 数据合成管线。

三条线：
  chat     出题(LLM) → 解题(LLM) → 统一 judge agent（多为 LLM 直审）
  toolcall 出题(agent 写 toolcall.py+schema) → 解题(LLM 产轨迹) → 验证器 + judge
  agent    出题(agent 建环境) → 解题(agent 多轮) → judge(副本上真跑测试)
"""

__version__ = "0.1.0"
