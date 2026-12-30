"""根据环境出题：产出多道题 + 每题的多轮骨架，落在 questions.py（不是 JSON）。

为什么用 .py 承载：题面里有换行、引号、多轮结构，JSON 转义容易坏；
Python 三引号更稳，而且 import 后能直接做结构校验。

产物格式：
    QUESTIONS = [
        {
            "id": "q1",
            "mode": "single" | "multi",
            "question": "第一轮用户原话",
            "turns": ["第一轮原话", "第二轮原话", ...],
            "expected": "最终应得到的结论",
            "must_call": ["工具名", ...],
            "reference": "参考答案要点",
            "difficulty": 1-5,
        },
    ]
"""

from __future__ import annotations

import importlib.util
import json
import os

from ...core.env import Workspace
from ...core.difficulty import inject_text
from ...core.novelty import NoveltyBuffer, jaccard
from ...core.utils import clip, rand_name
from ..base import RunContext

QUESTIONS_SYSTEM = """你是出题人。环境已经造好（工具实现 + schema + 场景说明），请基于这个环境出题。

出题要求：
1. 出 {k} 道题，每题都必须真的需要调用环境里的工具才能完成，不能靠常识直接答。
2. 题目之间必须有区分度（参考 Ornith 的新颖性要求）：
   - 考察不同的工具组合，不要都绕着同一个查询转；
   - 难度要有梯度：至少一道易、一道中、一道难；
   - 不要出同义改写的重复题。
3. 每题要给出最终结论 expected，评审会拿它比对。expected 必须是能从工具返回推出的确定结论，
   不能是"视情况而定"。
4. must_call 列出完成该题必须调用的工具名（可以是多个），用于检查是否真的用了工具。
5. 本轮的单/多轮配比已经定好：{mix}。
   - 单轮：一句话说清需求；
   - 多轮：2 到 4 轮，需求递进（第一轮宽泛，后续收紧、补充条件或改需求），
     每轮用户原话都要写出来，不能只写意图。
   - 必须严格按这个配比出，不要自己调整。
6. 题面要像真实用户说话，不要出现"请调用某某工具"。
7. 鼓励并行调用：题目要能自然地"一次同时查多个对象"，比如一次问 3 个 SKU 的库存、
   一次对比 2 个仓库的流水。模型应该在一个回复里发出多个 tool_calls，而不是串行一个个来。
8. 工具形态要多样：参数要有嵌套、枚举、可选/必填之分；
   也可以让一个工具返回多段文档内容（查文档类场景，一次调用就出结果）。
7. 题目类型要散开，不要都写成"帮我查一下 / 帮我看下"：
   - 查询核对：这个人/这个单现在什么状态
   - 统计汇总：这一批里有多少、合计多少
   - 批量操作：把这些都改成某状态
   - 规则校验：这批数据里哪些不合规
   - 异常排查：为什么这条结果不对
   - 多步编排：先查 A，再按 A 的结果处理 B
   开头方式也要换：直接给指令、描述现象、贴一段数据让处理、问一句话都行。

输出要求（非常重要）：
- 只输出一个 Python 文件的内容，不要 markdown 代码块，不要解释。
- 文件里只有一个变量 QUESTIONS，值是 list[dict]。
- 字符串一律用三引号，不要用 f-string，不要 import 任何东西。
- 字段：id / mode / question / turns / expected / must_call / reference / difficulty

示例结构：
QUESTIONS = [
    {
        "id": "q1",
        "mode": "single",
        "question": \"\"\"帮我看下...\"\"\",
        "turns": [\"\"\"帮我看下...\"\"\"],
        "expected": \"\"\"...\"\"\",
        "must_call": ["some_tool"],
        "reference": \"\"\"...\"\"\",
        "difficulty": 2,
    },
]
"""

QUESTIONS_USER = """## 场景
{scenario}

## 工具清单
{tools}

## 环境说明
{env_meta}

## 工具实现（供你判断能力边界）
```python
{code}
```

{difficulty}

请出 {k} 道题，直接输出 questions.py 的内容。
"""

FIX_SYSTEM = """你写的 questions.py 无法通过校验。请修正后输出完整文件内容。

要求：
- 只输出 Python 代码，不要 markdown 代码块，不要解释。
- 必须只有一个 QUESTIONS 变量，值是 list[dict]。
- 每项必须有 question / expected，多轮的 turns 至少 2 条。
"""


def _load(path: str):
    name = f"qs_{rand_name(6)}"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        return None, "无法加载文件"
    mod = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(mod)
    except Exception as exc:  # noqa: BLE001
        return None, f"{type(exc).__name__}: {exc}"
    return getattr(mod, "QUESTIONS", None), ""


def _validate(items, k: int) -> list[str]:
    problems = []
    if not isinstance(items, list) or not items:
        return ["QUESTIONS 不是非空列表"]
    for i, q in enumerate(items):
        if not isinstance(q, dict):
            problems.append(f"第 {i} 项不是 dict")
            continue
        if not str(q.get("question") or "").strip():
            problems.append(f"第 {i} 项缺少 question")
        if not str(q.get("expected") or "").strip():
            problems.append(f"第 {i} 项缺少 expected")
        mode = q.get("mode") or ("multi" if len(q.get("turns") or []) > 1 else "single")
        if mode not in ("single", "multi"):
            problems.append(f"第 {i} 项 mode 非法：{mode}")
        turns = q.get("turns") or []
        if mode == "multi" and len(turns) < 2:
            problems.append(f"第 {i} 项是多轮但 turns 少于 2 条")
    return problems


def _normalize(items: list) -> list[dict]:
    out = []
    for i, q in enumerate(items):
        turns = [str(t).strip() for t in (q.get("turns") or []) if str(t).strip()]
        mode = q.get("mode") or ("multi" if len(turns) > 1 else "single")
        if mode == "multi" and len(turns) < 2:
            mode = "single"
        if not turns:
            turns = [str(q.get("question") or "").strip()]
        out.append({
            "id": str(q.get("id") or f"q{i + 1}"),
            "mode": mode,
            "question": turns[0],
            "turns": turns,
            "expected": str(q.get("expected") or ""),
            "must_call": [str(x) for x in (q.get("must_call") or []) if str(x).strip()],
            "reference": str(q.get("reference") or ""),
            "difficulty": int(q.get("difficulty") or 3),
        })
    return out


def _dedupe(questions: list[dict], buf: NoveltyBuffer) -> tuple[list[dict], list[str]]:
    kept, dropped = [], []
    for q in questions:
        if not buf.is_fresh(q["question"]):
            dropped.append(q["id"])
            continue
        if any(q["question"] == k["question"] for k in kept):
            dropped.append(q["id"])
            continue
        kept.append(q)
    return kept, dropped


def run(ctx: RunContext, tid: str, env_dir: str, spec: dict, k: int | None = None) -> list[dict]:
    k = int(k or ctx.questions_per_env or 3)
    ws = Workspace(env_dir, timeout=60, tag="make-toolcall")

    try:
        code = open(os.path.join(env_dir, "toolcall.py"), encoding="utf-8", errors="replace").read()
    except OSError as exc:
        raise ValueError(f"读取 toolcall.py 失败：{exc}") from exc
    try:
        env_meta = json.load(open(os.path.join(env_dir, "_env.json"), encoding="utf-8"))
    except Exception:
        env_meta = {}
    try:
        schema = json.load(open(os.path.join(env_dir, "schema.json"), encoding="utf-8"))
    except Exception:
        schema = []
    tool_names = []
    for item in schema if isinstance(schema, list) else []:
        fn = (item or {}).get("function") or item or {}
        if isinstance(fn, dict) and fn.get("name"):
            tool_names.append(fn["name"])

    # multi 是"多轮题占比"，之前写进配置但没代码读，现在按它分配题目 mode
    multi_p = float((ctx.sec.get("multi") if hasattr(ctx, "sec") else 0) or 0.3)
    n_multi = max(0, min(k, round(k * multi_p)))
    mix_txt = (f"{k - n_multi} 道单轮、{n_multi} 道多轮" if n_multi
               else f"{k} 道全是单轮")
    user = QUESTIONS_USER.format(
        scenario=env_meta.get("scenario") or spec.get("point") or "通用业务场景",
        tools=", ".join(tool_names) or "(未知)",
        env_meta=json.dumps(env_meta, ensure_ascii=False, indent=2)[:2500],
        code=code[:9000],
        difficulty=inject_text(spec.get("difficulty")) or "## 难度要求\n- 整体偏简单，不要出需要长链路推理的题",
        k=k,
        mix=mix_txt,
    )
    raw = ctx.ask_llm.chat(
        [{"role": "system", "content": QUESTIONS_SYSTEM.replace("{k}", str(k)).replace("{mix}", mix_txt)},
         {"role": "user", "content": user}],
        temperature=ctx.t_ask,
    )["content"]
    text = _strip_fence(raw)
    ws.write_file("questions.py", text)

    items, err = _load(os.path.join(env_dir, "questions.py"))
    problems = ([err] if err else []) + _validate(items, k)
    if problems:
        fixed = ctx.ask_llm.chat(
            [{"role": "system", "content": FIX_SYSTEM},
             {"role": "user", "content": "报错：\n" + "\n".join(problems[:8]) + "\n\n原文件：\n" + text}],
            temperature=0.2,
        )["content"]
        ws.write_file("questions.py", _strip_fence(fixed))
        items, err = _load(os.path.join(env_dir, "questions.py"))
        problems = ([err] if err else []) + _validate(items, k)
    if problems:
        raise ValueError("questions.py 不合格：" + "; ".join(problems[:5]))

    questions = _normalize(items)
    kept, dropped = _dedupe(questions, ctx.novelty)
    for q in kept:
        ctx.novelty.add(q["question"], {"tid": tid, "id": q["id"]})
    if dropped:
        ctx.bus.publish("log", f"去重丢弃 {len(dropped)} 道题：{', '.join(dropped)}",
                        task=tid, line="toolcall")
    if not kept:
        raise ValueError("去重后没有可用的题目")

    ctx.bus.stage("ask", f"出题完成 · {len(kept)} 道（丢弃 {len(dropped)}）", task=tid, line="toolcall",
                  data={"questions": [{"id": q["id"], "mode": q["mode"],
                                       "q": q["question"][:90], "difficulty": q["difficulty"]}
                                      for q in kept]})
    return kept


def _strip_fence(text: str) -> str:
    text = (text or "").strip()
    if "```" in text:
        import re
        m = re.search(r"```(?:python)?\s*\n([\s\S]*?)```", text)
        if m:
            return m.group(1).strip()
    return text
