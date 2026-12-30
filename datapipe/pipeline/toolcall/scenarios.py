"""toolcall 的业务项与数据形态。

设计原则（按用户要求：配置不要乱）：
- 业务项是一个扁平的字符串列表，放在 config.toolcall.business，加一行就多一个方向
- 数据形态由业务项在代码里映射，不占配置
- 重复率用全局注册表压，不靠配置调参

每项业务都对应一种「工具返回形态」，保证环境结构不雷同：
分页长列表 / 时间序列 / 树形 / 嵌套对象 / 宽表 / 日志流 / 键值配置 / 长文本
"""

from __future__ import annotations

import json
import os

from ...core.novelty import jaccard

SHAPES: dict[str, tuple[str, str]] = {
    "订单查询与核对": ("分页长列表", "返回 20 条以上订单，带 total 与 next_cursor"),
    "库存扣减与校验": ("嵌套对象", "SKU 含仓库、批次、锁定数量，三层嵌套"),
    "日志检索与统计": ("日志流", "返回多行日志，单条 ≥120 字，含时间戳与级别"),
    "报表汇总与导出": ("宽表行", "每行 10 个以上字段，含同比/环比"),
    "文件与目录处理": ("树形结构", "返回带 children 的目录树，深度 ≥3"),
    "配置读写与覆盖": ("键值配置", "返回默认值、覆盖值、生效值三层"),
    "数据校验与清洗": ("宽表行", "返回原始行 + 校验结果 + 问题清单"),
    "汇率与单位换算": ("时间序列", "返回按日汇率序列，含缺失点"),
    "工单流转与回写": ("分页长列表", "返回工单列表，带状态机与处理记录"),
    "内容审核与折叠": ("树形结构", "评论树，含举报与折叠分"),
    "运单路由与时效": ("时间序列", "路由节点按时间排列，含异常节点"),
    "设备读数与告警": ("时间序列", "读数序列 + 阈值 + 告警窗口"),
    "renderhtml 渲染": ("长文本", "返回完整 HTML 片段，≥600 字符，含内联样式"),
    "csv 与 json 转换": ("嵌套对象", "返回记录数组，含类型与空值处理"),
}

DEFAULT_SHAPE = ("嵌套对象", "至少一个工具返回 3 层嵌套对象")


def pick_business(items: list[str] | None, index: int = 0) -> dict:
    """按 index 轮转取业务项，保证同一批里不连续重复。"""
    items = [str(x) for x in (items or []) if str(x).strip()]
    if not items:
        items = list(SHAPES.keys())
    name = items[index % len(items)]
    shape, require = SHAPES.get(name, DEFAULT_SHAPE)
    return {"business": name, "shape": shape, "shape_require": require}


def describe(slot: dict) -> str:
    return f"{slot.get('business')} · {slot.get('shape')}"


class EnvRegistry:
    """全局环境指纹库：跨 run 去重，压住「换名不换骨架」。"""

    def __init__(self, path: str, threshold: float = 0.55):
        self.path = path
        self.threshold = float(threshold)
        self.items: list[dict] = []
        self._load()

    def _load(self) -> None:
        try:
            with open(self.path, encoding="utf-8") as f:
                self.items = (json.load(f) or {}).get("items") or []
        except Exception:
            self.items = []

    def save(self) -> None:
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"items": self.items[-500:]}, f, ensure_ascii=False, indent=1)
            os.replace(tmp, self.path)
        except Exception:
            pass

    def similarity(self, scenario: str, tool_names: list[str], fields: list[str]) -> dict:
        if not self.items:
            return {"max": 0.0, "scenario": 0.0, "tools": 0.0, "fields": 0.0}
        best = {"max": 0.0, "scenario": 0.0, "tools": 0.0, "fields": 0.0}
        tools_txt = " ".join(tool_names)
        fields_txt = " ".join(fields)
        for it in self.items:
            s = jaccard(scenario, it.get("scenario") or "")
            t = jaccard(tools_txt, " ".join(it.get("tools") or []))
            f = jaccard(fields_txt, " ".join(it.get("fields") or []))
            score = max(s, (t + f) / 2.0)
            if score > best["max"]:
                best = {"max": round(score, 3), "scenario": round(s, 3),
                        "tools": round(t, 3), "fields": round(f, 3)}
        return best

    def is_fresh(self, scenario: str, tool_names: list[str], fields: list[str]) -> tuple[bool, dict]:
        sim = self.similarity(scenario, tool_names, fields)
        return sim["max"] < self.threshold, sim

    def add(self, meta: dict) -> None:
        self.items.append({
            "scenario": meta.get("scenario") or "",
            "business": meta.get("business") or "",
            "shape": meta.get("shape") or "",
            "tools": meta.get("tools") or [],
            "fields": meta.get("fields") or [],
            "run": meta.get("run") or "",
            "ts": meta.get("ts"),
        })
        self.save()
