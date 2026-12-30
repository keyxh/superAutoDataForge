"""toolcall 验证器：import 出题产出的 toolcall.py，按轨迹重放并比对。

判据
- schema 合法：数组、每项有 name / description / parameters，且与实现函数同名
- 调用成功：轨迹里每次调用的参数能对上函数签名并正常返回
- 重放一致：同样的 arguments 再调一次，结果与轨迹里的 observation 相同
- 有最终答复：解题方给出了面向用户的结论
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import traceback

from ...core.utils import clip, rand_name


def load_schema(env_dir: str) -> list[dict]:
    path = os.path.join(env_dir, "schema.json")
    if not os.path.isfile(path):
        return []
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return []
    if isinstance(data, dict):
        data = data.get("tools") or data.get("functions") or []
    if not isinstance(data, list):
        return []
    out = []
    for item in data:
        if not isinstance(item, dict):
            continue
        if "function" in item:
            out.append(item)
        elif "name" in item:
            out.append({"type": "function", "function": item})
    return out


def load_module(env_dir: str):
    """独立加载 toolcall.py；模块名带随机后缀避免缓存串味。"""
    path = os.path.join(env_dir, "toolcall.py")
    if not os.path.isfile(path):
        raise FileNotFoundError("缺少 toolcall.py")
    name = f"tc_{rand_name(6)}"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError("无法加载 toolcall.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def call_tool(mod, name: str, args: dict) -> tuple[bool, str]:
    fn = getattr(mod, name, None)
    if fn is None or not callable(fn):
        return False, f"工具不存在：{name}"
    try:
        result = fn(**(args if isinstance(args, dict) else {}))
        if isinstance(result, str):
            return True, result
        return True, json.dumps(result, ensure_ascii=False, default=str)
    except TypeError as exc:
        return False, f"参数不匹配：{exc}"
    except Exception as exc:  # noqa: BLE001
        return False, f"执行异常：{exc}\n{traceback.format_exc()[-600:]}"


def schema_problems(schema: list[dict], mod) -> list[str]:
    problems = []
    if not schema:
        return ["schema.json 为空或无法解析"]
    names = set()
    for i, item in enumerate(schema):
        fn = item.get("function") or {}
        name = fn.get("name")
        if not name:
            problems.append(f"第 {i} 项缺少 name")
            continue
        if name in names:
            problems.append(f"工具重名：{name}")
        names.add(name)
        if not fn.get("description"):
            problems.append(f"{name} 缺少 description")
        params = fn.get("parameters")
        if not isinstance(params, dict) or params.get("type") != "object":
            problems.append(f"{name} 的 parameters 不是 object")
        if mod is not None and not callable(getattr(mod, name, None)):
            problems.append(f"{name} 在 toolcall.py 中没有对应函数")
    if mod is not None:
        for attr in dir(mod):
            if attr.startswith("_"):
                continue
            obj = getattr(mod, attr)
            if callable(obj) and getattr(obj, "__module__", "") == mod.__name__:
                if attr not in names:
                    problems.append(f"实现里的 {attr} 未在 schema 中登记")
    return problems


def verify(env_dir: str, trace: list[dict], final_answer: str = "") -> dict:
    try:
        mod = load_module(env_dir)
    except Exception as exc:  # noqa: BLE001
        return {
            "checked": True, "pass": False, "ratio": 0.0,
            "detail": f"toolcall.py 加载失败：{exc}", "schema_ok": False,
            "calls": {"total": len(trace), "ok": 0, "fail": len(trace)},
            "mismatch": 0, "final_answer": bool(final_answer),
        }

    schema = load_schema(env_dir)
    problems = schema_problems(schema, mod)
    schema_ok = not problems

    total = 0
    ok = 0
    mismatch = 0
    samples = []
    for rec in trace:
        if rec.get("name") in ("done",):
            continue
        total += 1
        good, obs = call_tool(mod, rec.get("name"), rec.get("arguments") or {})
        if good:
            ok += 1
        if good and rec.get("observation") and obs != rec.get("observation"):
            mismatch += 1
        samples.append({
            "name": rec.get("name"),
            "arguments": rec.get("arguments"),
            "ok": good,
            "observation": clip(obs, 400),
        })

    has_answer = bool((final_answer or "").strip())
    success_rate = ok / total if total else 0.0
    no_mismatch = 1.0 if (total and mismatch == 0) else 0.0
    ratio = (0.2 * (1.0 if schema_ok else 0.0)
             + 0.4 * success_rate
             + 0.2 * no_mismatch
             + 0.2 * (1.0 if has_answer else 0.0))
    passed = bool(schema_ok and total >= 1 and success_rate >= 1.0 and has_answer)

    detail = (f"schema={'ok' if schema_ok else '问题:' + '; '.join(problems[:3])}；"
              f"调用 {ok}/{total} 成功；重放不一致 {mismatch} 条；"
              f"最终答复={'有' if has_answer else '无'}")

    return {
        "checked": True,
        "pass": passed,
        "ratio": round(ratio, 4),
        "detail": detail,
        "schema_ok": schema_ok,
        "schema_problems": problems[:6],
        "calls": {"total": total, "ok": ok, "fail": total - ok},
        "mismatch": mismatch,
        "final_answer": has_answer,
        "samples": samples[:20],
    }
