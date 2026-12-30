"""Flask 服务：结果页 + 实时看板 + 静态报告 + 人工审核。

对外契约刻意对齐参考项目（datagen）的成熟前端：
    /api/meta/<run>                     {total, accepted, rejected, errors}
    /api/samples/<run>?kind=&limit=     {rows: [{messages, _meta:{...}}]}
    /api/stream/<run>?tail=200          SSE：先 hello（threads/meta/backlog），再逐条推
    /api/events/<run>?after=&limit=     历史事件（静态快照用）
    /api/runcode                        {code} -> {output}
    /api/review/<run>/<idx>             {verdict: pass|reject}

内部事件/样本由 legacy.py 转换，前端零改动复用。
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import time

from flask import Flask, Response, jsonify, redirect, render_template, request, url_for

from . import legacy, runs
from ..core.utils import read_jsonl

logging.getLogger("werkzeug").setLevel(logging.WARNING)

app = Flask(__name__, template_folder="templates", static_folder="static")
app.config["JSON_AS_ASCII"] = False


# ---------------------------------------------------------------- 工具

def _read_rows(run_dir: str, kind: str = "", limit: int = 2000) -> list[dict]:
    rows = []
    for bucket in ("accepted", "rejected"):
        if kind and kind != bucket:
            continue
        rows += read_jsonl(os.path.join(run_dir, f"{bucket}.jsonl"))
    # 人工改判兜底：按 review.jsonl 最后一条覆盖 accepted（兼容历史只写 review 的记录）
    rev = runs.reviews(run_dir)
    if rev:
        for row in rows:
            rec = rev.get(str(row.get("id")))
            if rec:
                row["accepted"] = (rec.get("decision") == "accepted")
    return rows


def _meta_brief(run_dir: str) -> dict:
    meta = runs.run_meta(run_dir)
    st = meta.get("stats") or {}
    counts = runs.counts(run_dir)
    total = st.get("total") or 0
    planned = int(meta.get("n") or 0)
    samples = 1 if (meta.get("mode") or "sft") == "sft" else int(meta.get("grpo_samples") or 3)
    return {
        "total": max(total, planned * samples * int(meta.get("questions_per_env") or 1))
        if meta.get("status") == "running" else total,
        "planned_tasks": planned,
        "status": meta.get("status"),
        "mode": meta.get("mode"),
        "line": meta.get("line"),
        "jobs_done": st.get("jobs_done", 0),
        "accepted": st.get("accepted") or counts.get("accepted") or 0,
        "rejected": st.get("rejected") or counts.get("rejected") or 0,
        "errors": st.get("error") or 0,
        "threads": _threads(meta),
    }


def _threads(meta: dict) -> dict:
    api = meta.get("api") or {}
    out = {}
    for role in ("ask", "solve", "judge"):
        val = api.get(role)
        out[role] = len(val) if isinstance(val, list) else (1 if val else "—")
    # pool 模式：配额按上游额度之和算（qwen 5 + deepseek 8 = 13），
    # 不是按条数，否则会显示成 5 而实际能跑 13 个任务。
    cap = meta.get("capacity") or {}
    if cap:
        total = sum(int(v or 0) for v in cap.values())
        # pool 轮转制：ask / solve / judge 共用同一批槽，三者都是总数
        out["ask"] = out["solve"] = out["judge"] = total
        out["capacity"] = {str(k).split("|")[-1]: int(v or 0) for k, v in cap.items()}
        out["schedule"] = meta.get("schedule") or "pool"
    return out


def _idx_of_row(row: dict) -> int:
    m = re.search(r"-(\d+)", str(row.get("id") or ""))
    return int(m.group(1)) + 1 if m else 0


def _row_by_idx(run_dir: str, idx: int) -> dict | None:
    for row in _read_rows(run_dir):
        if _idx_of_row(row) == idx:
            return row
    return None


def _slim(row: dict) -> dict:
    return {
        "id": row.get("id"),
        "line": row.get("line"),
        "mode": row.get("mode"),
        "model": row.get("model"),
        "question": row.get("question"),
        "reference": row.get("reference"),
        "messages": row.get("messages") or [],
        "trace": (row.get("trace") or [])[:60],
        "meta": row.get("meta"),
        "objective": row.get("objective"),
        "judge": row.get("judge"),
        "reward": row.get("reward"),
        "accepted": row.get("accepted"),
        "ts": row.get("ts"),
    }


# ---------------------------------------------------------------- 页面

@app.route("/")
def index():
    """看板是唯一的入口：直接进最新一批，不再有独立的"样本结果"页。"""
    items = runs.list_runs(limit=50)
    if not items:
        return render_template("index.html", runs=[], current="")
    return redirect(url_for("live", run_id=items[0]["run"]))


@app.route("/live/<run_id>")
def live(run_id: str):
    run_dir = runs.find_run(run_id)
    if not run_dir:
        return redirect(url_for("index"))
    meta = runs.run_meta(run_dir)
    if meta.get("line") == "mix":
        return render_template("mix.html", run=run_id)
    return render_template("live.html", run=run_id,
                           pipeline=meta.get("line") or "",
                           total=meta.get("n") or 0)


@app.route("/preview/<run_id>")
def preview(run_id: str):
    """最近几条产物的可视化预览。

    只取最新 8 条、每条超 400KB 截断、iframe 懒加载——1800 条全塞进来会直接 OOM。
    页面 HTML 以 base64 内联进 iframe，不产生子请求（外部静态服务只放行单入口）。
    """
    import base64
    import glob

    run_dir = runs.find_run(run_id)
    if not run_dir:
        return redirect(url_for("index"))

    sd = os.path.join(run_dir, "samples")
    files = sorted(glob.glob(os.path.join(sd, "*.json")),
                   key=os.path.getmtime, reverse=True)[:8]
    block = re.compile("```(?:html|HTML)?\\s*(.*?)```", re.S)
    cards = []
    for f in files:
        try:
            o = json.load(open(f, encoding="utf-8"))
        except Exception:
            continue
        ms = o.get("messages") or []
        user = next((str(m.get("content") or "") for m in ms if m.get("role") == "user"), "")
        asst = next((str(m.get("content") or "") for m in ms if m.get("role") == "assistant"), "")
        body = ""
        for m in block.finditer(asst):
            b = m.group(1).strip()
            if "<html" in b.lower() or "<!doctype" in b.lower():
                body = b
                break
        if not body:
            hit = re.search(r"(<!doctype html.*?</html>)", asst, re.S | re.I)
            body = hit.group(1).strip() if hit else ""
        if not body:
            continue
        raw = body.encode()[:400_000]
        b64 = base64.b64encode(raw).decode()
        cards.append(
            '<div class="c"><div class="h">%s · %dk</div>'
            '<div class="q">%s</div>'
            '<iframe loading="lazy" src="data:text/html;base64,%s"></iframe></div>'
            % (os.path.basename(f), len(raw) // 1024,
               (user[:80] + "…") if len(user) > 80 else user, b64))

    html_doc = """<!doctype html><html lang="zh"><head><meta charset="utf-8">
<title>预览 · %s</title><style>
body{margin:0;padding:16px;background:#0f1115;color:#e6e8ec;
font:13px/1.6 -apple-system,"Segoe UI",system-ui,sans-serif}
h1{font-size:15px;margin:0 0 3px}.sub{color:#9aa3b2;margin-bottom:12px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(500px,1fr));gap:12px}
.c{background:#171a21;border:1px solid #262b36;border-radius:9px;overflow:hidden}
.h{padding:7px 11px;font:600 11px/1.4 ui-monospace,monospace;color:#6ea8fe;
border-bottom:1px solid #262b36}
.q{padding:6px 11px;color:#9aa3b2;font-size:12px;border-bottom:1px solid #262b36;
white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
iframe{width:100%%;height:420px;border:0;background:#fff;display:block}
</style></head><body>
<h1>产物预览</h1><div class="sub">最近 %d 条 · 只渲染最新的，避免内存被打爆</div>
<div class="grid">%s</div></body></html>""" % (run_id, len(cards), "".join(cards))
    return Response(html_doc, mimetype="text/html")


@app.route("/report/<run_id>")
def report(run_id: str):
    run_dir = runs.find_run(run_id)
    if not run_dir:
        return redirect(url_for("index"))
    path = os.path.join(run_dir, "report.html")
    if not os.path.isfile(path):
        try:
            from .report import build_report
            build_report(run_dir)
        except Exception:
            pass
    if os.path.isfile(path):
        with open(path, encoding="utf-8") as f:
            return Response(f.read(), mimetype="text/html")
    return redirect(url_for("live", run_id=run_id))


# ---------------------------------------------------------------- API：批次

@app.route("/api/runs")
def api_runs():
    out = []
    for m in runs.list_runs(limit=100):
        run_dir = m.get("dir") or ""
        st = m.get("stats") or {}
        counts = runs.counts(run_dir) if run_dir else {}
        out.append({
            "name": m.get("run"),
            "pipeline": m.get("line"),
            "mode": m.get("mode"),
            "model": m.get("model"),
            "status": runs.status_of(m),
            "accepted": st.get("accepted") or counts.get("accepted") or 0,
            "rejected": st.get("rejected") or counts.get("rejected") or 0,
            "human_reject": 0,
            "total": st.get("total") or 0,
            "avg_score": st.get("avg_score") or 0,
            "has_report": os.path.isfile(os.path.join(run_dir, "report.html")),
            "updated": m.get("updated"),
            "domain": "",
        })
    return jsonify({"runs": out})


@app.route("/api/meta/<run_id>")
def api_meta(run_id: str):
    run_dir = runs.find_run(run_id)
    if not run_dir:
        return jsonify({"total": 0, "accepted": 0, "rejected": 0, "errors": 0})
    return jsonify(_meta_brief(run_dir))


@app.route("/api/run/<run_id>")
def api_run(run_id: str):
    run_dir = runs.find_run(run_id)
    if not run_dir:
        return jsonify({"ok": False, "error": "run 不存在"}), 404
    meta = runs.run_meta(run_dir)
    if meta.get("line") == "mix":
        for child in meta.get("children", []):
            child_dir = runs.find_run(child["run"])
            if child_dir:
                child["counts"] = runs.counts(child_dir)
                child["stats"] = runs.run_meta(child_dir).get("stats") or {}
    return jsonify({"ok": True, "meta": meta, "counts": runs.counts(run_dir),
                    "status": runs.status_of(meta)})


# ---------------------------------------------------------------- API：样本

@app.route("/api/samples/<run_id>")
def api_samples(run_id: str):
    run_dir = runs.find_run(run_id)
    if not run_dir:
        return jsonify({"rows": []})
    kind = (request.args.get("kind") or "").strip()
    limit = int(request.args.get("limit") or 2000)
    rows = _read_rows(run_dir, kind, limit)
    group_samples = _read_rows(run_dir) if kind and any(r.get("mode") == "grpo" for r in rows) else None
    return jsonify({"rows": legacy.build_rows([_slim(r) for r in rows], run_id,
                                               group_samples=group_samples)})


@app.route("/api/sample/<run_id>/<path:sample_id>")
def api_sample(run_id: str, sample_id: str):
    run_dir = runs.find_run(run_id)
    if not run_dir:
        return jsonify({"ok": False}), 404
    row = runs.load_sample(run_dir, sample_id)
    if not row:
        return jsonify({"ok": False, "error": "样本不存在"}), 404
    return jsonify({"ok": True, "sample": row,
                    "review": runs.reviews(run_dir).get(sample_id),
                    "row": legacy.build_rows([row], run_id, group_samples=(
                        _read_rows(run_dir) if row.get("mode") == "grpo" else None))[0]})


# ---------------------------------------------------------------- API：事件流

@app.route("/api/events/<run_id>")
def api_events(run_id: str):
    run_dir = runs.find_run(run_id)
    if not run_dir:
        return jsonify({"events": []})
    after = int(request.args.get("after") or 0)
    limit = int(request.args.get("limit") or 500)
    adapter = legacy.Adapter()
    out = []
    for ev in runs.events_since(run_dir, after)[-limit:]:
        leg = legacy.to_legacy(ev, adapter)
        if leg:
            out.append(leg)
    return jsonify({"events": out})


@app.route("/api/stream/<run_id>")
def api_stream(run_id: str):
    run_dir = runs.find_run(run_id)
    if not run_dir:
        return jsonify({"error": "run 不存在"}), 404
    tail = int(request.args.get("tail") or 0)
    after = int(request.args.get("after") or 0)
    meta = runs.run_meta(run_dir)

    def gen():
        adapter = legacy.Adapter()
        history = runs.events_since(run_dir, after)
        if tail:
            history = history[-tail:]
        backlog = [x for x in (legacy.to_legacy(e, adapter) for e in history) if x]
        hello = {
            "threads": _threads(meta),
            "meta": _meta_brief(run_dir),
            "backlog": backlog,
        }
        yield f"event: hello\ndata: {json.dumps(hello, ensure_ascii=False)}\n\n"

        last = history[-1].get("seq", 0) if history else after
        idle = 0
        finished = False
        while True:
            new = runs.events_since(run_dir, last)
            for ev in new:
                last = max(last, int(ev.get("seq") or 0))
                if ev.get("kind") == "done":
                    finished = True
                leg = legacy.to_legacy(ev, adapter)
                if leg:
                    yield f"data: {json.dumps(leg, ensure_ascii=False)}\n\n"
            if finished:
                time.sleep(0.2)
                return
            idle = 0 if new else idle + 1
            if idle and idle % 40 == 0:
                yield ": ping\n\n"
            time.sleep(0.4)

    return Response(gen(), mimetype="text/event-stream", headers={
        "Cache-Control": "no-cache",
        "X-Accel-Buffering": "no",
        "Connection": "keep-alive",
    })


# ---------------------------------------------------------------- API：运行代码 / 审核

@app.route("/api/runcode", methods=["POST"])
def api_runcode():
    code = str((request.get_json(silent=True) or {}).get("code") or "")
    if not code.strip():
        return jsonify({"output": "(空代码)"})
    tmp = tempfile.mkdtemp(prefix="runcode-")
    path = os.path.join(tmp, "main.py")
    with open(path, "w", encoding="utf-8") as f:
        f.write(code)
    env = dict(os.environ)
    env.setdefault("PYTHONIOENCODING", "utf-8")
    try:
        proc = subprocess.run([sys.executable, path], capture_output=True,
                              timeout=15, cwd=tmp, env=env, stdin=subprocess.DEVNULL)
        out = (proc.stdout or b"").decode("utf-8", "replace")
        err = (proc.stderr or b"").decode("utf-8", "replace")
        text = out + (("\n[stderr]\n" + err) if err.strip() else "")
        return jsonify({"output": text.strip() or f"(exit {proc.returncode}，无输出)"})
    except subprocess.TimeoutExpired:
        return jsonify({"output": "超时（>15s）"})
    except Exception as exc:  # noqa: BLE001
        return jsonify({"output": f"执行失败：{exc}"})


@app.route("/api/review/<run_id>/<int:idx>", methods=["POST"])
def api_review(run_id: str, idx: int):
    run_dir = runs.find_run(run_id)
    if not run_dir:
        return jsonify({"ok": False, "error": "run 不存在"}), 404
    payload = request.get_json(silent=True) or {}
    verdict = str(payload.get("verdict") or "")
    decision = "accepted" if verdict == "pass" else "rejected"
    sample_id = payload.get("sample_id")
    row = runs.load_sample(run_dir, sample_id) if isinstance(sample_id, str) else _row_by_idx(run_dir, idx)
    if not row:
        return jsonify({"ok": False, "error": "找不到对应样本"}), 404
    rec = runs.append_review(run_dir, row.get("id"), decision, str(payload.get("note") or ""))
    return jsonify({"ok": True, "review": rec})


@app.route("/api/review", methods=["POST"])
def api_review_legacy():
    payload = request.get_json(silent=True) or {}
    run_id = str(payload.get("run") or "")
    sample_id = str(payload.get("id") or "")
    decision = str(payload.get("decision") or "")
    run_dir = runs.find_run(run_id)
    if not run_dir or not sample_id:
        return jsonify({"ok": False, "error": "参数不完整"}), 400
    try:
        rec = runs.append_review(run_dir, sample_id, decision, str(payload.get("note") or ""))
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    return jsonify({"ok": True, "review": rec})


@app.route("/api/mix/<run_id>/exit/<line>", methods=["POST"])
def api_mix_exit(run_id: str, line: str):
    """mix 面板：让某条管线退出，调度回到剩余管线（初始序列）。"""
    from ..pipeline.mix import RATIO_LINES, exit_flag_path
    if line not in RATIO_LINES:
        return jsonify({"ok": False, "error": f"未知管线 {line}"}), 400
    run_dir = runs.find_run(run_id)
    if not run_dir:
        return jsonify({"ok": False, "error": "运行不存在"}), 404
    flag = exit_flag_path(run_dir, line)
    with open(flag, "w", encoding="utf-8") as f:
        f.write(str(time.time()))
    return jsonify({"ok": True, "line": line, "exited": True})


@app.route("/api/mix/<run_id>/reset", methods=["POST"])
def api_mix_reset(run_id: str):
    """回到初始管线：清掉所有退出标记，让后续管线按原调度继续。"""
    from ..pipeline.mix import RATIO_LINES, exit_flag_path
    run_dir = runs.find_run(run_id)
    if not run_dir:
        return jsonify({"ok": False, "error": "运行不存在"}), 404
    cleared = []
    for line in RATIO_LINES:
        flag = exit_flag_path(run_dir, line)
        if os.path.isfile(flag):
            os.replace(flag, flag + ".done")  # 纯改名，绕开 Windows 删除拦截
            cleared.append(line)
    return jsonify({"ok": True, "cleared": cleared})


@app.route("/api/report/<run_id>/rebuild", methods=["POST"])
def api_rebuild(run_id: str):
    run_dir = runs.find_run(run_id)
    if not run_dir:
        return jsonify({"ok": False, "error": "run 不存在"}), 404
    from .report import build_report
    return jsonify({"ok": True, "path": build_report(run_dir)})


# ---------------------------------------------------------------- 启动

def serve(host: str = "0.0.0.0", port: int = 0, open_browser: bool = True,
          run_id: str | None = None, output: str | None = None):
    """启动服务；port=0 时由系统随机分配。返回 (url, server)。

    默认绑 0.0.0.0：WSL 里跑时 Windows 本机用 127.0.0.1:<port> 即可访问看板。
    """
    import threading
    import webbrowser

    from werkzeug.serving import make_server

    runs._output_override = output
    httpd = make_server(host, port, app, threaded=True)
    show_host = "127.0.0.1" if host in ("0.0.0.0", "") else host
    url = f"http://{show_host}:{httpd.server_port}/"
    if run_id:
        url = f"{url}live/{run_id}"

    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    return url, httpd
