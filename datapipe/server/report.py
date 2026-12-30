"""生成自包含 report.html（单文件，离线可看）。

报告只依赖三种数据：meta、accepted/rejected 的样本、review 的人工改判。
详情内嵌但做裁剪（messages / trace 截断），避免单文件过大。
"""

from __future__ import annotations

import html
import json
import os

from ..core.utils import read_json, read_jsonl, write_text


def _trim_sample(row: dict) -> dict:
    judge = row.get("judge") or {}
    reward = row.get("reward") or {}
    messages = []
    for m in (row.get("messages") or [])[:40]:
        messages.append({
            "role": m.get("role"),
            "content": str(m.get("content") or "")[:6000],
            "reasoning_content": str(m.get("reasoning_content") or "")[:2500],
        })
    trace = []
    for t in (row.get("trace") or [])[:120]:
        trace.append({
            "step": t.get("step") or t.get("turn"),
            "name": t.get("name"),
            "arguments": t.get("arguments"),
            "observation": str(t.get("observation") or "")[:1500],
        })
    return {
        "id": row.get("id"),
        "line": row.get("line"),
        "mode": row.get("mode"),
        "model": row.get("model"),
        "question": row.get("question") or "",
        "reference": str(row.get("reference") or "")[:4000],
        "meta": row.get("meta") or {},
        "messages": messages,
        "trace": trace,
        "final": str(row.get("final") or row.get("final_answer") or "")[:4000],
        "judge": {
            "score": judge.get("score"),
            "pass": judge.get("pass"),
            "cheat": judge.get("cheat"),
            "reason": str(judge.get("reason") or "")[:3000],
            "evidence": (judge.get("evidence") or [])[:10],
            "violations": (judge.get("violations") or [])[:10],
            "mode": judge.get("mode"),
            "steps": judge.get("steps"),
        },
        "reward": reward,
        "accepted": row.get("accepted"),
        "ts": row.get("ts"),
    }


def collect(run_dir: str) -> dict:
    meta = read_json(os.path.join(run_dir, "meta.json"), {}) or {}
    samples = []
    for bucket in ("accepted", "rejected"):
        for row in read_jsonl(os.path.join(run_dir, f"{bucket}.jsonl")):
            try:
                item = _trim_sample(row)
            except Exception:
                continue
            item["bucket"] = bucket
            samples.append(item)

    samples.sort(key=lambda x: (x.get("reward") or {}).get("reward") or 0, reverse=True)
    reviews = {}
    for row in read_jsonl(os.path.join(run_dir, "review.jsonl")):
        if row.get("id"):
            reviews[row["id"]] = row
    return {
        "run": meta.get("run") or os.path.basename(run_dir),
        "meta": {k: v for k, v in meta.items() if k not in ("api",)},
        "stats": meta.get("stats") or {},
        "samples": samples,
        "reviews": reviews,
        "generated": __import__("time").time(),
    }


def build_report(run_dir: str) -> str:
    data = collect(run_dir)
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    page = TEMPLATE.replace("__RUN__", html.escape(str(data.get("run") or ""))).replace("__DATA__", payload)
    path = os.path.join(run_dir, "report.html")
    write_text(path, page)
    return path


TEMPLATE = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>报告 · __RUN__</title>
<style>
  :root{--bg:#f6f7f9;--card:#fff;--line:#e4e7ec;--line2:#eef1f4;--ink:#111827;--ink2:#4b5563;--ink3:#8b95a5;
        --blue:#2563eb;--blue-bg:#eef4ff;--green:#0f9d6e;--green-bg:#e9f8f1;--red:#dc2626;--red-bg:#fdeeee;
        --amber:#b45309;--amber-bg:#fdf3e3;
        --mono:ui-monospace,SFMono-Regular,"SF Mono",Menlo,Consolas,monospace;
        --sans:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif}
  *{box-sizing:border-box}html,body{margin:0;padding:0}
  body{background:var(--bg);color:var(--ink);font-family:var(--sans);font-size:14px;line-height:1.55}
  .wrap{max-width:1400px;margin:0 auto;padding:22px}
  h1{font-size:20px;margin:0 0 4px;font-weight:650}
  .sub{color:var(--ink3);font-size:13px}
  .mono{font-family:var(--mono)}
  .cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin:16px 0}
  .card{background:#fff;border:1px solid var(--line);border-radius:11px;padding:14px 16px}
  .card b{display:block;font-size:22px;font-variant-numeric:tabular-nums;line-height:1.25}
  .card span{font-size:12px;color:var(--ink3)}
  .toolbar{display:flex;gap:8px;align-items:center;margin:14px 0 10px;flex-wrap:wrap}
  .btn{display:inline-flex;align-items:center;height:32px;padding:0 12px;border-radius:8px;border:1px solid var(--line);
       background:#fff;color:var(--ink2);font-size:13px;cursor:pointer;font-family:inherit}
  .btn:hover{background:#fafbfc;color:var(--ink)}
  .btn.on{background:var(--blue);border-color:var(--blue);color:#fff}
  input[type=search]{height:32px;border:1px solid var(--line);border-radius:8px;padding:0 10px;font-size:13px;
                     font-family:inherit;width:240px;outline:none;background:#fff}
  input[type=search]:focus{border-color:#b9cdf3;box-shadow:0 0 0 3px rgba(37,99,235,.08)}
  table{width:100%;border-collapse:collapse;background:#fff;border:1px solid var(--line);border-radius:11px;
        overflow:hidden}
  th,td{padding:9px 12px;text-align:left;border-bottom:1px solid var(--line2);font-size:13px;vertical-align:top}
  th{background:#fbfcfd;color:var(--ink3);font-weight:550;font-size:12px;position:sticky;top:0;z-index:1}
  tr:last-child td{border-bottom:none}
  tbody tr{cursor:pointer}
  tbody tr:hover{background:#fafbfd}
  .title{max-width:560px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
  .num{font-family:var(--mono);font-variant-numeric:tabular-nums}
  .chip{display:inline-flex;align-items:center;height:21px;padding:0 7px;border-radius:6px;font-size:11.5px;
        font-weight:550;background:#f2f4f7;color:var(--ink2);white-space:nowrap}
  .chip.blue{background:var(--blue-bg);color:var(--blue)}
  .chip.green{background:var(--green-bg);color:var(--green)}
  .chip.red{background:var(--red-bg);color:var(--red)}
  .chip.amber{background:var(--amber-bg);color:var(--amber)}
  .ok{color:var(--green)}.bad{color:var(--red)}
  .empty{padding:50px;text-align:center;color:var(--ink3);background:#fff;border:1px dashed var(--line);border-radius:11px}
  /* 抽屉 */
  #mask{position:fixed;inset:0;background:rgba(17,24,39,.32);opacity:0;pointer-events:none;transition:.18s;z-index:40}
  #mask.on{opacity:1;pointer-events:auto}
  #drawer{position:fixed;top:0;right:0;height:100vh;width:min(880px,94vw);background:#fff;z-index:50;
          transform:translateX(102%);transition:transform .22s cubic-bezier(.22,.61,.36,1);
          display:flex;flex-direction:column;box-shadow:-16px 0 40px rgba(16,24,40,.14)}
  #drawer.on{transform:translateX(0)}
  .dhead{display:flex;align-items:center;gap:10px;padding:14px 18px;border-bottom:1px solid var(--line);flex:none}
  .dhead .x{margin-left:auto;cursor:pointer;color:var(--ink3);font-size:20px;line-height:1;padding:2px 6px}
  .dbody{flex:1;overflow:auto;padding:16px 18px 40px}
  .sec{margin-bottom:18px}
  .sec h3{font-size:12.5px;margin:0 0 7px;color:var(--ink3);font-weight:600;letter-spacing:.3px;text-transform:uppercase}
  .box{background:#fbfcfd;border:1px solid var(--line2);border-radius:9px;padding:11px 13px;font-size:13px;
       white-space:pre-wrap;word-break:break-word;max-height:340px;overflow:auto}
  .box.dark{background:#0f172a;color:#dbe4f0;font-family:var(--mono);font-size:11.5px;line-height:1.7;border-color:#0f172a}
  .grid2{display:grid;grid-template-columns:1fr 1fr;gap:12px}
  .kv{display:flex;gap:8px;font-size:13px;padding:3px 0}
  .kv b{color:var(--ink3);font-weight:500;min-width:88px}
  .msg{padding:9px 0;border-bottom:1px dashed var(--line2)}
  .msg:last-child{border-bottom:none}
  .msg .role{font-size:11.5px;font-weight:650;color:var(--blue);margin-bottom:3px;text-transform:uppercase;letter-spacing:.4px}
  .msg.assistant .role{color:var(--green)}
  .msg .txt{white-space:pre-wrap;word-break:break-word;font-size:13px}
  .msg .think{margin-top:6px;padding:8px 10px;background:#f6f8fb;border-left:2px solid #cfd8e6;
              color:var(--ink2);font-size:12px;white-space:pre-wrap;border-radius:0 6px 6px 0}
  .trace{font-family:var(--mono);font-size:11.5px;line-height:1.7;white-space:pre-wrap;word-break:break-word}
  .revbar{display:flex;gap:8px;align-items:center;padding:10px 18px;border-top:1px solid var(--line);flex:none;
          background:#fbfcfd}
  .revbar .note{flex:1;height:32px;border:1px solid var(--line);border-radius:8px;padding:0 10px;font-family:inherit;
                font-size:13px;outline:none;background:#fff}
  .revbar .state{font-size:12px;color:var(--ink3)}
  @media(max-width:720px){.grid2{grid-template-columns:1fr}.title{max-width:220px}}
</style>
</head>
<body>
<div class="wrap">
  <div style="display:flex;align-items:flex-end;gap:16px;flex-wrap:wrap">
    <div>
      <h1 id="ttl">报告</h1>
      <div class="sub" id="subttl"></div>
    </div>
    <div style="margin-left:auto;display:flex;gap:8px">
      <a class="btn" href="/live/__RUN__">看板</a>
      <a class="btn" href="/">运行列表</a>
    </div>
  </div>

  <div class="cards" id="cards"></div>

  <div class="toolbar">
    <button class="btn on" data-f="all">全部</button>
    <button class="btn" data-f="accepted">通过</button>
    <button class="btn" data-f="rejected">驳回</button>
    <button class="btn" data-f="review">已人工审核</button>
    <input type="search" id="q" placeholder="搜索 id / 题面">
    <span class="sub" id="cnt" style="margin-left:auto"></span>
  </div>

  <div id="tablewrap"></div>
</div>

<div id="mask"></div>
<aside id="drawer">
  <div class="dhead">
    <span class="mono" id="did" style="font-weight:650"></span>
    <span id="dchips"></span>
    <span class="x" onclick="closeDrawer()">×</span>
  </div>
  <div class="dbody" id="dbody"></div>
  <div class="revbar">
    <input class="note" id="revnote" placeholder="人工备注（可选）">
    <span class="state" id="revstate"></span>
    <button class="btn" onclick="review('accepted')" style="color:var(--green)">通过</button>
    <button class="btn" onclick="review('rejected')" style="color:var(--red)">驳回</button>
  </div>
</aside>

<script>
const DATA = __DATA__;
const RUN = DATA.run;
let filter = 'all', query = '', current = null;

const esc = s => String(s == null ? '' : s).replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const num = v => (v == null ? '-' : (typeof v === 'number' ? (Math.round(v*10)/10) : v));

function chips(s){
  const r = s.reward || {}, m = s.meta || {}, spec = m.spec || {};
  const out = [];
  out.push('<span class="chip blue">' + esc(s.line || '') + '</span>');
  if (spec.lang) out.push('<span class="chip">' + esc(spec.lang) + '</span>');
  if (spec.point) out.push('<span class="chip">' + esc(spec.point) + '</span>');
  if (spec.difficulty) out.push('<span class="chip amber">' + esc(spec.difficulty.level || '') + '</span>');
  if (s.accepted) out.push('<span class="chip green">通过</span>');
  else out.push('<span class="chip red">驳回</span>');
  if (DATA.reviews[s.id]) out.push('<span class="chip">人工:' + esc(DATA.reviews[s.id].decision) + '</span>');
  return out.join('');
}

function renderCards(){
  const st = DATA.stats || {};
  const total = st.total || (DATA.samples || []).length;
  const acc = st.accepted || 0, rej = st.rejected || 0;
  const cards = [
    ['总数', total], ['通过', acc], ['驳回', rej],
    ['通过率', (total ? (acc/total*100).toFixed(1) : '0') + '%'],
    ['均分', num(st.avg_score)], ['最高', num(st.max_score)], ['最低', num(st.min_score)],
  ];
  document.getElementById('cards').innerHTML = cards.map(([k,v]) =>
    '<div class="card"><b>' + esc(v) + '</b><span>' + esc(k) + '</span></div>').join('');
}

function rows(){
  return (DATA.samples || []).filter(s => {
    if (filter === 'accepted' && !s.accepted) return false;
    if (filter === 'rejected' && s.accepted) return false;
    if (filter === 'review' && !DATA.reviews[s.id]) return false;
    if (query){
      const hay = (s.id + ' ' + (s.question||'')).toLowerCase();
      if (!hay.includes(query)) return false;
    }
    return true;
  });
}

function diffChip(level){
  const map = {easy:'green', medium:'amber', hard:'red'};
  if (!level) return '-';
  return '<span class="chip ' + (map[level] || '') + '">' + esc(level) + '</span>';
}

function renderTable(){
  const list = rows();
  document.getElementById('cnt').textContent = list.length + ' 条';
  if (!list.length){ document.getElementById('tablewrap').innerHTML = '<div class="empty">没有匹配的样本</div>'; return; }
  const head = '<tr><th style="width:150px">id</th><th>题面</th><th style="width:74px">难度</th>' +
               '<th style="width:70px">分数</th><th style="width:92px">评审</th><th style="width:76px">状态</th></tr>';
  const body = list.map((s, i) => {
    const r = s.reward || {}, spec = (s.meta||{}).spec || {};
    const d = spec.difficulty ? (spec.difficulty.level || '') : '';
    const sc = r.reward;
    const cls = s.accepted ? 'ok' : 'bad';
    const rev = DATA.reviews[s.id];
    return '<tr data-i="' + DATA.samples.indexOf(s) + '">' +
      '<td class="mono">' + esc(s.id) + (rev ? ' <span class="chip">人工</span>' : '') + '</td>' +
      '<td><div class="title">' + esc((s.question||'').split('\n')[0]) + '</div></td>' +
      '<td>' + diffChip(d) + '</td>' +
      '<td class="num ' + cls + '" style="font-weight:600">' + num(sc) + '</td>' +
      '<td class="sub">' + esc((s.judge||{}).mode || '-') + '</td>' +
      '<td>' + (s.accepted ? '<span class="chip green">通过</span>' : '<span class="chip red">驳回</span>') + '</td>' +
      '</tr>';
  }).join('');
  document.getElementById('tablewrap').innerHTML = '<table><thead>' + head + '</thead><tbody>' + body + '</tbody></table>';
  document.querySelectorAll('tbody tr').forEach(tr => tr.addEventListener('click', () => openDrawer(Number(tr.dataset.i))));
}

function openDrawer(i){
  const s = DATA.samples[i];
  if (!s) return;
  current = s;
  document.getElementById('mask').classList.add('on');
  document.getElementById('drawer').classList.add('on');
  document.getElementById('did').textContent = s.id;
  document.getElementById('dchips').innerHTML = chips(s);
  const r = s.reward || {}, d = r.detail || {}, sc = d.scores || {};
  const j = s.judge || {};
  const parts = [];

  parts.push('<div class="sec"><h3>奖励分解</h3><div class="grid2">' +
    '<div class="box">' +
      '<div class="kv"><b>总分</b><span class="ok" style="font-weight:650">' + num(r.reward) + '</span></div>' +
      '<div class="kv"><b>gate</b><span>' + esc(r.gate) + '</span></div>' +
      '<div class="kv"><b>task 分</b><span>' + num(sc.task) + '</span></div>' +
      '<div class="kv"><b>teacher</b><span>' + num(sc.teacher) + '</span></div>' +
      '<div class="kv"><b>format</b><span>' + num(sc.format) + '</span></div>' +
      '<div class="kv"><b>style</b><span>' + num(sc.style) + '</span></div>' +
      '<div class="kv"><b>cot</b><span>' + num(sc.cot) + '</span></div>' +
      '<div class="kv"><b>难度</b><span>' + num(sc.difficulty) + '</span></div>' +
    '</div>' +
    '<div class="box">' +
      '<div class="kv"><b>步数惩罚</b><span>' + num((d.penalty||{}).step) + '</span></div>' +
      '<div class="kv"><b>违规惩罚</b><span>' + num((d.penalty||{}).violate) + '</span></div>' +
      '<div class="kv"><b>作弊惩罚</b><span>' + num((d.penalty||{}).cheat) + '</span></div>' +
      '<div class="kv"><b>步数</b><span>' + num(d.steps) + ' / ' + num(d.max_steps) + '</span></div>' +
      '<div class="kv"><b>评审方式</b><span>' + esc(j.mode) + '</span></div>' +
      '<div class="kv"><b>作弊</b><span>' + (j.cheat ? '<span class="bad">是</span>' : '否') + '</span></div>' +
    '</div>' +
  '</div></div>');

  if (s.question) parts.push('<div class="sec"><h3>题目</h3><div class="box">' + esc(s.question) + '</div></div>');
  if (s.reference) parts.push('<div class="sec"><h3>参考要点</h3><div class="box">' + esc(s.reference) + '</div></div>');
  if (j.reason) parts.push('<div class="sec"><h3>评审理由</h3><div class="box">' + esc(j.reason) + '</div></div>');
  if ((j.evidence||[]).length)
    parts.push('<div class="sec"><h3>证据</h3><div class="box">' + j.evidence.map(e => '· ' + esc(e)).join('\n') + '</div></div>');
  if ((j.violations||[]).length)
    parts.push('<div class="sec"><h3>违规</h3><div class="box bad">' + j.violations.map(e => '· ' + esc(e)).join('\n') + '</div></div>');

  if ((s.messages||[]).length){
    const ms = s.messages.map(m => {
      const role = m.role === 'assistant' ? '助手' : (m.role === 'user' ? '用户' : m.role);
      const think = m.reasoning_content ? '<div class="think">' + esc(m.reasoning_content) + '</div>' : '';
      return '<div class="msg ' + esc(m.role) + '"><div class="role">' + esc(role) + '</div><div class="txt">' + esc(m.content) + '</div>' + think + '</div>';
    }).join('');
    parts.push('<div class="sec"><h3>对话</h3><div class="box" style="max-height:none">' + ms + '</div></div>');
  }

  if ((s.trace||[]).length){
    const tr = s.trace.map(t =>
      '[' + esc(t.step) + '] ' + esc(t.name) + '(' + esc(JSON.stringify(t.arguments)) + ')\n    -> ' + esc(t.observation)
    ).join('\n');
    parts.push('<div class="sec"><h3>工具轨迹</h3><div class="box dark">' + tr + '</div></div>');
  }

  if (s.final) parts.push('<div class="sec"><h3>最终答复</h3><div class="box">' + esc(s.final) + '</div></div>');
  if ((d.objective)) parts.push('<div class="sec"><h3>客观验证</h3><div class="box dark">' + esc(JSON.stringify(d.objective, null, 2)) + '</div></div>');

  parts.push('<div class="sec"><h3>原始 JSON</h3><div class="box dark" style="max-height:260px">' + esc(JSON.stringify(s, null, 2)) + '</div></div>');
  document.getElementById('dbody').innerHTML = parts.join('');

  const rev = DATA.reviews[s.id];
  document.getElementById('revstate').textContent = rev ? ('已人工判定：' + rev.decision) : '';
  document.getElementById('revnote').value = rev ? (rev.note || '') : '';
  document.getElementById('dbody').scrollTop = 0;
}

function closeDrawer(){
  document.getElementById('mask').classList.remove('on');
  document.getElementById('drawer').classList.remove('on');
  current = null;
}
document.getElementById('mask').addEventListener('click', closeDrawer);
document.addEventListener('keydown', e => { if (e.key === 'Escape') closeDrawer(); });

async function review(decision){
  if (!current) return;
  const note = document.getElementById('revnote').value || '';
  try{
    const r = await fetch('/api/review', {method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({run: RUN, id: current.id, decision, note})});
    const j = await r.json();
    if (!j.ok){ alert('提交失败：' + (j.error || '未知错误') + '\n（静态打开报告时无法提交，请通过服务访问）'); return; }
    DATA.reviews[current.id] = j.review;
    document.getElementById('revstate').textContent = '已人工判定：' + decision;
    renderTable();
    openDrawer(DATA.samples.indexOf(current));
  }catch(e){ alert('提交失败：' + e.message); }
}

document.querySelectorAll('[data-f]').forEach(b => b.addEventListener('click', () => {
  document.querySelectorAll('[data-f]').forEach(x => x.classList.remove('on'));
  b.classList.add('on'); filter = b.dataset.f; renderTable();
}));
document.getElementById('q').addEventListener('input', e => { query = e.target.value.trim().toLowerCase(); renderTable(); });

document.getElementById('ttl').textContent = '报告 · ' + DATA.run;
const m = DATA.meta || {};
document.getElementById('subttl').textContent = [m.line, m.mode, m.model, (m.n ? (m.n + ' 题') : '')].filter(Boolean).join(' · ');
renderCards();
renderTable();
// 支持 ?id=xxx 直接打开详情（便于分享与排查）
try{
  const qid = new URLSearchParams(location.search).get('id');
  if (qid){
    const idx = DATA.samples.findIndex(s => s.id === qid);
    if (idx >= 0) setTimeout(() => openDrawer(idx), 60);
  }
}catch(e){}
</script>
</body>
</html>
"""
