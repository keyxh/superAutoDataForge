"""造环境 agent：真实操作目录，写出 toolcall.py + schema.json + _env.json。

重复率控制（toolcall 没有天然主题，这是最容易塌的地方）：
1. 业务项轮转：config.toolcall.business 是一个扁平列表，按 index 取
2. 三层指纹：业务项 + 场景描述 / 工具名集合 / schema 字段名集合，Jaccard 取最大
3. 全局注册表：output/_env_registry.json，跨 run 持久化
相似度过高 → 换业务项重生成，最多 3 次。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import time

from ....core.agent_loop import tool_loop
from ....core.env import Workspace, dispatch_tool
from ....core.schema import tools_for
from ....core.utils import clip, ensure_dir, write_json
from ...base import RunContext
from ..scenarios import EnvRegistry, describe, pick_business
from .prompt import ENV_SYSTEM, ENV_USER, FIX_SYSTEM


def _fields_of(schema: list[dict]) -> list[str]:
    fields: list[str] = []
    for item in schema or []:
        fn = (item or {}).get("function") or item or {}
        if not isinstance(fn, dict):
            continue
        params = (fn.get("parameters") or {}).get("properties") or {}
        if isinstance(params, dict):
            fields.extend(str(k) for k in params.keys())
    return sorted(set(fields))


def _validate(env_dir: str) -> dict:
    problems = []
    for name in ("toolcall.py", "schema.json", "_env.json"):
        if not os.path.isfile(os.path.join(env_dir, name)):
            problems.append(f"缺少 {name}")
    if problems:
        return {"ok": False, "problems": problems, "tools": [], "schema": [], "fields": []}

    try:
        with open(os.path.join(env_dir, "schema.json"), encoding="utf-8") as f:
            schema = json.load(f)
        if isinstance(schema, dict):
            schema = schema.get("tools") or []
        if not isinstance(schema, list) or not schema:
            problems.append("schema.json 不是非空数组")
    except Exception as exc:  # noqa: BLE001
        problems.append(f"schema.json 解析失败：{exc}")
        schema = []

    ws = Workspace(env_dir)
    out = ws.python_code('import toolcall; print("ok")', timeout=60)
    if "exit=0" not in out:
        problems.append(f"toolcall.py 无法 import：{clip(out, 400)}")

    names = []
    for item in schema if isinstance(schema, list) else []:
        fn = (item or {}).get("function") or item or {}
        if isinstance(fn, dict) and fn.get("name"):
            names.append(fn["name"])
    if len(names) < 3:
        problems.append(f"工具数量不足（{len(names)}）")

    return {"ok": not problems, "problems": problems, "tools": names,
            "schema": schema, "fields": _fields_of(schema)}


def _fix_file(ctx: RunContext, env_dir: str, filename: str, err: str) -> bool:
    path = os.path.join(env_dir, filename)
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            original = f.read()
    except OSError:
        return False
    out = ctx.ask_llm.chat(
        [{"role": "system", "content": FIX_SYSTEM},
         {"role": "user", "content": f"文件名：{filename}\n\n报错：{err}\n\n当前内容：\n{original}"}],
        temperature=0.2,
    )["content"]
    if not out.strip():
        return False
    Workspace(env_dir).write_file(filename, out)
    return True


def _index_of(tid: str) -> int:
    m = re.search(r"-(\d+)", tid)
    return int(m.group(1)) if m else 0


def _generate(ctx: RunContext, tid: str, env_dir: str, spec: dict, slot: dict) -> dict:
    ws = Workspace(env_dir, timeout=90, tag="make-env")
    messages = [
        {"role": "system", "content": ENV_SYSTEM},
        {"role": "user", "content": ENV_USER.format(
            business=slot["business"],
            shape=slot["shape"], shape_require=slot["shape_require"],
            lang=spec.get("lang") or "python",
            workdir=env_dir,
            topic_stats=ctx.topic_snapshot(),
        )},
    ]

    def on_step(step):
        ctx.bus.publish("stage", f"造环境 · {step['name']}", task=tid, line="toolcall",
                        stage="ask",
                        data={"tool": step["name"],
                              "args": clip(json.dumps(step.get("arguments"), ensure_ascii=False), 300),
                              "obs": clip(step.get("observation"), 400)})

    result = tool_loop(ctx.ask_llm, messages, tools_for("solve"),
                       lambda n, a: dispatch_tool(ws, n, a),
                       max_steps=max(10, ctx.max_steps // 2), done_name="done",
                       stop_names=(), on_step=on_step)

    check = _validate(env_dir)
    if not check["ok"]:
        err = "; ".join(check["problems"])
        if "import" in err or "语法" in err:
            _fix_file(ctx, env_dir, "toolcall.py", err)
        check = _validate(env_dir)
    if not check["ok"]:
        raise ValueError("环境不合格：" + "; ".join(check["problems"]))

    try:
        with open(os.path.join(env_dir, "_env.json"), encoding="utf-8") as f:
            env_meta = json.load(f)
    except Exception:
        env_meta = {}

    return {
        "ok": True,
        "env_dir": env_dir,
        "tools": check["tools"],
        "schema": check["schema"],
        "fields": check["fields"],
        "meta": env_meta,
        "slot": slot,
        "note": (result.get("content") or "")[:500],
    }


def run(ctx: RunContext, tid: str, spec: dict) -> dict:
    env_dir = ctx.task_envdir(tid.replace("#", "-s"))
    out_root = os.path.dirname(ctx.run_dir)
    registry = EnvRegistry(os.path.join(out_root, "_env_registry.json"))

    base_index = _index_of(tid)
    business = ctx.sec.get("business") or []
    errors: list[str] = []

    for attempt in range(3):
        slot = pick_business(business, base_index + attempt)
        if os.path.isdir(env_dir):
            shutil.rmtree(env_dir, ignore_errors=True)
        ensure_dir(env_dir)
        try:
            result = _generate(ctx, tid, env_dir, spec, slot)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{describe(slot)} → {exc}")
            ctx.bus.publish("log", f"环境生成失败（第 {attempt + 1} 次）：{exc}",
                            task=tid, line="toolcall")
            continue

        scene = slot["business"] + " " + (result["meta"].get("scenario") or "")
        fresh, sim = registry.is_fresh(scene, result["tools"], result["fields"])
        if not fresh:
            errors.append(f"{describe(slot)} → 相似度 {sim['max']}")
            ctx.bus.publish("log",
                            f"环境与历史重复（相似度 {sim['max']}；场景 {sim['scenario']} / "
                            f"工具 {sim['tools']} / 字段 {sim['fields']}），换业务项重造",
                            task=tid, line="toolcall", data={"sim": sim})
            continue

        registry.add({
            "scenario": scene, "business": slot["business"], "shape": slot["shape"],
            "tools": result["tools"], "fields": result["fields"],
            "run": ctx.run_id, "ts": time.time(),
        })
        files = Workspace(env_dir).snapshot()
        write_json(os.path.join(env_dir, "_ready.json"), {
            "tid": tid, "scenario": result["meta"].get("scenario", ""),
            "tools": result["tools"], "files": files,
            "slot": slot, "similarity": sim,
        })
        ctx.bus.stage("ask",
                      f"环境就绪 · {len(result['tools'])} 工具 · {slot['shape']} · 相似度 {sim['max']}",
                      task=tid, line="toolcall",
                      data={"tools": result["tools"],
                            "scenario": result["meta"].get("scenario", ""),
                            "slot": slot, "similarity": sim, "files": files[:20]})
        result["similarity"] = sim
        result["files"] = files
        return result

    raise ValueError("环境生成连续失败：" + " | ".join(errors[-3:]))
