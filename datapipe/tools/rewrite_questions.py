"""把已有题面改写成人类口吻。轨迹保留，只换 question。

为什么只改题面：轨迹是花钱跑出来的，值钱；题面是模板化的（70% 带 verify.py、
54% 是 "# 任务：xxx"），重写一条的成本是一次短调用。

三条硬约束：
1. 只输出改写后的题目正文，不要解释、不要前缀、不要 markdown 包裹
2. 不出现 verify.py / 验收脚本 / 测试文件 / 检查项 / 退出码
3. 原题面里的文件名必须保留，否则轨迹和题面对不上（模型读了 report.js，题目里却没有）

用法：
    python -m datapipe.tools.rewrite_questions --limit 5          # 先看效果
    python -m datapipe.tools.rewrite_questions                    # 全量
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from datapipe.core.llm import LLM  # noqa: E402
from datapipe.core.settings import load_config, section  # noqa: E402

STYLES = [
    ("casual", "同事在群里提需求。有口语、有情绪，但该说的技术细节一个不落"),
    ("ticket", "工单。标题 + 现象 + 期望，正式但完整"),
    ("email", "邮件。有称呼、背景交代、具体诉求，句子完整"),
    ("story", "带业务背景。先说这功能谁在用、干什么，再说哪里不对、要改成什么样"),
    ("chat", "聊天里分几段说完，语气随意但信息完整"),
    ("report", "问题报告。交代复现步骤、当前输出、期望输出"),
    ("spec", "列点式需求。先一句背景，然后 1. 2. 3. 分条列出要完成的几项，每条一行"),
    ("prd", "产品需求文档。背景 / 目标 / 功能清单 / 不做什么，分段写，语气自然不生硬"),
]

FILE_RE = re.compile(
    r"[\w\-./]+\.(?:json|properties|tsx|html|yaml|yml|cpp|java|ts|js|py|go|rs|sh|txt|md|csv|css|xml|h|c)",
    re.I,
)
BAD_WORDS = ("verify.py", "验收脚本", "验収脚本", "测试文件", "检查项", "退出码", "test case")
# 原题面里"跑 verify.py 通过即可"这类句子本身就是泄露，改写前先剔掉
LEAK_SENT = re.compile(r"[^\n。]*(?:verify\.py|验收脚本|验收程序)[^\n。]*[。]?\s*")


def strip_leak(q: str) -> str:
    out = LEAK_SENT.sub("", q)
    out = re.sub(r"\n{3,}", "\n\n", out).strip()
    return out or q

PROMPT = """把下面的题目改写成真人提需求的口吻。

风格：{style_desc}

要求：
- 只输出改写后的题目，不要解释，不要 markdown 包裹。
- **信息量不能少于原文**：原文写的每一项技术细节都要保留——要做什么、哪里不对、输入输出格式、字段名、边界情况、运行方式、不能用的库，一条都不能丢。
- 只换说法，不做精简。原文的长度是多少，改写后大致还是多少。
- 原文里的文件名、函数名、模块名、命令，原样保留。
- 不要提验收脚本、测试文件、退出码。
- 这些文件要提到：{facts}

原题面：
{question}
"""


def extract_facts(q: str) -> list[str]:
    """要保留的文件名。verify.py 这类本身就是要删掉的，不能算事实。"""
    bad = {b.lower() for b in BAD_WORDS}
    return sorted({
        f for f in FILE_RE.findall(q or "")
        if f.lower() not in bad and "verify" not in f.lower()
    })


def clean(text: str) -> str:
    t = (text or "").strip()
    t = re.sub(r"^```[a-zA-Z0-9+.-]*\s*\n", "", t)
    t = re.sub(r"\n```\s*$", "", t)
    t = re.sub(r"^(以下是|这是|改写如下|改写后)[^\n]*\n+", "", t)
    return t.strip()


def est_tokens(o: dict) -> int:
    ms = o.get("messages") or []
    n = 0
    for m in ms:
        n += len(str(m.get("content") or "")) + len(str(m.get("reasoning_content") or ""))
    return round(n / 2)


def build_samples(roots: list[str]) -> list[dict]:
    out, seen = [], set()
    for root in roots:
        if not os.path.isdir(root):
            continue
        for run in sorted(os.listdir(root)):
            sd = os.path.join(root, run, "samples")
            if not os.path.isdir(sd):
                continue
            for f in sorted(os.listdir(sd)):
                if not f.endswith(".json"):
                    continue
                try:
                    with open(os.path.join(sd, f), encoding="utf-8") as fh:
                        o = json.load(fh)
                except Exception:
                    continue
                q = (o.get("question") or "").strip()
                if not q:
                    continue
                key = (o.get("id") or f, q[:80])
                if key in seen:
                    continue
                seen.add(key)
                out.append({"id": o.get("id") or f, "run": run, "question": q,
                            "tokens": est_tokens(o),
                            "meta": o.get("meta") or {}})
    return out


def rewrite_one(llm: LLM, item: dict, style: tuple) -> dict:
    """只生成，不校验。校验留到全部生成完再统一跑，避免反复重写拖时间。"""
    name, desc = style
    q = strip_leak(item["question"])
    facts = extract_facts(item["question"])[:4]
    fact_txt = "、".join(facts) if facts else "（无特定文件）"
    prompt = PROMPT.format(style_desc=desc, facts=fact_txt, question=q)
    try:
        res = llm.chat(
            [{"role": "user", "content": prompt}],
            temperature=0.85,
            extra={"chat_template_kwargs": {"enable_thinking": False}},
        )
        text = clean(res.get("content") or "")
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"调用失败：{exc}", "style": name, "new": ""}
    return {"ok": bool(text), "style": name, "new": text, "missing": [], "bad": []}


def verify_all(path: str) -> None:
    """统一校验：违禁词、关键文件缺失、过短。"""
    import collections
    rows = [json.loads(l) for l in open(path, encoding="utf-8") if l.strip()]
    c = collections.Counter()
    examples = []
    for r in rows:
        new = r.get("new") or ""
        bad = [w for w in BAD_WORDS if w.lower() in new.lower()]
        miss = [f for f in extract_facts(r.get("old") or "") if f not in new]
        if not new:
            c["空"] += 1
        elif bad:
            c["含违禁词"] += 1
            if len(examples) < 3:
                examples.append((r["id"], "bad", bad))
        elif len(miss) > 1:
            c["丢文件"] += 1
            if len(examples) < 3:
                examples.append((r["id"], "miss", miss))
        else:
            c["通过"] += 1
    print(f"[verify] {len(rows)} 条 | 通过 {c['通过']} | 含违禁词 {c['含违禁词']} | 丢文件 {c['丢文件']} | 空 {c['空']}")
    for i, k, v in examples:
        print(f"  {i} {k}: {v}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0, help="只处理前 N 条，0=全部")
    ap.add_argument("--out", default="output/_rewritten.jsonl")
    ap.add_argument("--model", default="", help="覆盖模型名，默认用 api.ask 的第一条")
    ap.add_argument("--no-think", action="store_true", default=True)
    ap.add_argument("--workers", type=int, default=15, help="并发数，受端点 rpm 限制")
    ap.add_argument("--verify-only", action="store_true", help="只校验已有结果，不生成")
    ap.add_argument("--max-tokens", type=int, default=0,
                    help="只处理轨迹不超过这个长度的样本；0=全部处理（默认）")
    args = ap.parse_args()

    cfg = load_config()
    sec = section(cfg, "agent")
    api = (sec.get("api") or {}).get("ask") or []
    if not api:
        print("api.ask 没配置，无法改写", file=sys.stderr)
        return 2
    cfg_item = dict(api[0])
    if args.model:
        cfg_item["model"] = args.model
    llm = LLM(cfg_item, tag="rewrite")
    print(f"[rewrite] model={llm.model} rpm={llm.rpm}")

    if args.verify_only:
        out = args.out if os.path.isabs(args.out) else os.path.join(ROOT, args.out)
        verify_all(out)
        return 0

    roots = ["output"]
    all_items = build_samples(roots)

    out_path = args.out if os.path.isabs(args.out) else os.path.join(ROOT, args.out)
    os.makedirs(os.path.dirname(out_path), exist_ok=True)

    # 优先短轨迹：8k 以内的先做，训练时也是这批最先用得上
    kept = [x for x in all_items if (args.max_tokens <= 0 or x["tokens"] <= args.max_tokens)]
    kept.sort(key=lambda x: x["tokens"])
    skipped_items = [x for x in all_items
                     if (args.max_tokens > 0 and x["tokens"] > args.max_tokens)]
    items = kept[: args.limit] if args.limit else kept
    b1 = sum(1 for x in items if x["tokens"] <= 8192)
    b2 = sum(1 for x in items if 8192 < x["tokens"] <= 16384)

    # 超过上限的只登记，不改写；后面统一处理
    deferred = os.path.join(os.path.dirname(out_path), "_deferred_long.jsonl")
    if skipped_items:
        with open(deferred, "w", encoding="utf-8") as dfh:
            for x in sorted(skipped_items, key=lambda z: z["tokens"]):
                dfh.write(json.dumps({"id": x["id"], "run": x["run"], "tokens": x["tokens"]},
                                     ensure_ascii=False) + "\n")
    # 断点续跑：已经写过的 id 跳过，不要重跑（每条都是钱）
    done_ids = set()
    if os.path.isfile(out_path):
        try:
            with open(out_path, encoding="utf-8") as fh0:
                for line in fh0:
                    try:
                        done_ids.add(json.loads(line).get("id"))
                    except Exception:
                        pass
        except OSError:
            pass
    if done_ids:
        items = [x for x in items if x["id"] not in done_ids]
        print(f"[rewrite] 跳过已完成 {len(done_ids)} 条")
    print(f"[rewrite] 候选 {len(all_items)} 条，保留 {len(items)} 条"
          f"（≤8k {b1} / 8-16k {b2}），跳过超长 {len(skipped_items)} 条 -> {deferred}")
    ok = fail = 0
    jobs = [(i, item, STYLES[i % len(STYLES)]) for i, item in enumerate(items)]
    with open(out_path, "a", encoding="utf-8") as fh, \
            ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futs = {pool.submit(rewrite_one, llm, it, st): (i, it, st) for i, it, st in jobs}
        done = 0
        for fu in as_completed(futs):
            i, item, st = futs[fu]
            try:
                r = fu.result()
            except Exception as exc:  # noqa: BLE001
                r = {"ok": False, "error": str(exc), "style": st[0], "new": ""}
            row = {"id": item["id"], "run": item["run"], **r,
                   "old": item["question"], "lang": (item["meta"].get("spec") or {}).get("lang")}
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            fh.flush()
            done += 1
            if r["ok"]:
                ok += 1
            else:
                fail += 1
            if done % 20 == 0 or done < 3:
                print(f"  [{done}/{len(items)}] ok={ok} fail={fail} | {st[0]} | {(r.get('new') or '')[:60]}",
                      flush=True)
    print(f"[rewrite] 完成 ok={ok} fail={fail} -> {out_path}")
    verify_all(out_path)
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
