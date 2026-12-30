/* 共享渲染层：实时页与静态报告共用。
   防卡死：一次只渲染一条样本、整块替换 DOM、不做 markdown 全文正则。 */
(function (global) {
  'use strict';

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function clip(s, n) { s = String(s || ''); return s.length > n ? s.slice(0, n) + ' …' : s; }

  // 综合分：百分制。旧批次（1-5 分制）按 x20 折算，保证历史数据也能读。
  function scoreOf(row) {
    var m = (row && row._meta) || {};
    if (m.reward && typeof m.reward.score === 'number') return m.reward.score;
    var sc = (m.scores || [])[0];
    if (sc == null || sc === '') return null;
    var v = Number(sc);
    if (!isFinite(v)) return null;
    return v <= 5 ? v * 20 : v;
  }
  function fmtScore(v) {
    if (v == null || !isFinite(v)) return '—';
    return (Math.round(v * 10) / 10).toFixed(1).replace(/\.0$/, '');
  }
  function scoreClass(v) { return v == null ? '' : (v >= 80 ? 'hi' : (v < 60 ? 'lo' : '')); }

  // 回答字数：取首个候选或最后一条 assistant 正文，去代码块围栏与空白。
  function answerLen(row) {
    var c = ((row._meta || {}).candidates || [])[0];
    var text = c && (c.answer || c.content) || '';
    if (!text) {
      var msgs = row.messages || [];
      for (var i = msgs.length - 1; i >= 0; i--) {
        if (msgs[i].role === 'assistant' && msgs[i].content) { text = msgs[i].content; break; }
      }
    }
    return String(text || '').replace(/```[a-zA-Z0-9_+-]*\n?/g, '').replace(/```/g, '').replace(/\s/g, '').length;
  }

  // agent 的 _meta.question 可能是 __agent_task_N__ 占位符，回退到 user message。
  function questionOf(row) {
    var m = row._meta || {}, q = m.question || '';
    if (q && !/^__agent_task_\d+__$/.test(q)) return q;
    var msgs = row.messages || [];
    for (var i = 0; i < msgs.length; i++) if (msgs[i].role === 'user') return msgs[i].content || '';
    return q || '(无题目)';
  }

  // 把助手文本里的 ```lang ... ``` 拆成 文本 / 代码 片段。
  function segments(text) {
    text = String(text || '');
    var re = /```([a-zA-Z0-9_+-]*)\n?([\s\S]*?)```/g, out = [], last = 0, m;
    while ((m = re.exec(text)) !== null) {
      if (m.index > last) out.push({ t: 'text', v: text.slice(last, m.index) });
      out.push({ t: 'code', lang: (m[1] || 'text').toLowerCase(), v: m[2] });
      last = re.lastIndex;
    }
    if (last < text.length) out.push({ t: 'text', v: text.slice(last) });
    if (!out.length) out.push({ t: 'text', v: text });
    return out;
  }

  function runCode(btn) {
    var bar = btn.parentNode.parentNode;
    var pre = bar.querySelector('pre');
    var code = pre ? pre.textContent : '';
    var out = bar.querySelector('.run-out');
    if (!out) { out = document.createElement('pre'); out.className = 'run-out'; bar.appendChild(out); }
    out.textContent = '运行中…'; btn.disabled = true;
    if (!global.DP_API || !global.DP_API.runcode) {
      out.textContent = '暂无环境执行，跳过（静态报告无服务，实时页可运行）'; btn.disabled = false; return;
    }
    global.DP_API.runcode(code).then(function (r) {
      out.textContent = r.output || '(无输出)'; btn.disabled = false;
    }).catch(function () { out.textContent = '暂无环境执行，跳过'; btn.disabled = false; });
  }

  function renderText(text) {
    var parts = segments(text), html = '';
    for (var i = 0; i < parts.length; i++) {
      var p = parts[i];
      if (p.t === 'text') {
        if (p.v.trim()) html += '<div class="txt">' + esc(p.v) + '</div>';
        continue;
      }
      var lang = p.lang;
      if (lang === 'html' || lang === 'htm') {
        html += '<div class="code-block"><div class="code-bar"><span class="lang">HTML · 页面效果</span><span class="spacer"></span>'
          + '<button class="btn sm" data-act="toggle-frame">收起预览</button></div>'
          + '<iframe class="preview-frame" sandbox="allow-scripts" srcdoc="' + esc(p.v) + '"></iframe></div>';
      } else {
        var isPy = /^(py|python)$/.test(lang);
        html += '<div class="code-block"><div class="code-bar"><span class="lang">' + esc(lang || 'text') + '</span><span class="spacer"></span>'
          + (isPy ? '<button class="btn sm" data-act="runcode">▶ 运行</button>' : '')
          + '<button class="btn sm ghost" data-act="copy">复制</button></div>'
          + '<pre>' + esc(p.v) + '</pre></div>';
      }
    }
    return html || '<div class="txt muted">（空）</div>';
  }

  function msgBlock(role, body, label) {
    // 不画头像块（S/U 那种方块很花），只留一个角色标签
    return '<div class="msg ' + esc(role) + '"><div class="bubble">'
      + '<div class="who">' + esc(label || role) + '</div>' + body + '</div></div>';
  }

  function renderChat(row) {
    var msgs = row.messages || [], html = '';
    for (var i = 0; i < msgs.length; i++) {
      var m = msgs[i], role = m.role || '';
      if (role === 'system') {
        html += msgBlock('system', '<details><summary>系统提示词（' + clip(m.content, 22) + '…）</summary><div class="txt" style="margin-top:6px">' + esc(m.content) + '</div></details>', '系统');
        continue;
      }
      var body = renderText(m.content);
      if (m.reasoning_content) {
        body += '<details><summary>思考过程</summary><div class="txt" style="margin-top:6px">' + esc(clip(m.reasoning_content, 4000)) + '</div></details>';
      }
      var label = role === 'user' ? '用户提问' : (role === 'assistant' ? '模型回答' : role);
      html += msgBlock(role, body, label);
    }
    return html;
  }

  function agentFiles(msgs) {
    var files = [];
    for (var i = 0; i < msgs.length; i++) {
      var tcs = msgs[i].tool_calls || [];
      for (var k = 0; k < tcs.length; k++) {
        var fn = ((tcs[k].function || {}).name || '');
        if (fn !== 'dump_file' && fn !== 'write_file') continue;
        try {
          var a = JSON.parse(tcs[k].function.arguments || '{}');
          var p = a.target || a.path || a.file || '';
          if (p && files.indexOf(p) < 0) files.push(p);
        } catch (e) { /* ignore */ }
      }
    }
    return files;
  }

  function renderTrace(row) {
    var msgs = row.messages || [], html = '<div class="tl">', step = 0;
    for (var i = 0; i < msgs.length; i++) {
      var m = msgs[i], role = m.role || '';
      if (role === 'system') continue;
      if (role === 'user') {
        html += '<div class="tl-step" style="--c:var(--chat)"><div class="cap">任务 / 提问</div>'
          + '<div class="txt">' + esc(clip(m.content, 3000)) + '</div></div>';
        continue;
      }
      if (role === 'assistant' && (m.tool_calls || []).length) {
        var tcs = m.tool_calls;
        for (var k = 0; k < tcs.length; k++) {
          step++;
          var f = tcs[k].function || {}, args = f.arguments || '';
          html += '<div class="tl-step" style="--c:var(--toolcall)"><div class="cap">'
            + '<span class="pill">#' + step + '</span> 调用 <code>' + esc(f.name || '?') + '</code></div>'
            + '<pre>' + esc(clip(args, 1500)) + '</pre></div>';
        }
      } else if (role === 'tool') {
        html += '<div class="tl-step" style="--c:var(--warn)"><div class="cap">工具返回</div>'
          + '<pre>' + esc(clip(m.content, 1800)) + '</pre></div>';
      } else if (role === 'assistant') {
        html += '<div class="tl-step" style="--c:var(--ok)"><div class="cap">未提交回复（非最终结果）</div>' + renderText(m.content) + '</div>';
      }
    }
    return html + '</div>';
  }

  function renderAgent(row) {
    var meta = row._meta || {}, div = row.diversity || {};
    if (typeof div === 'string') { try { div = JSON.parse(div); } catch (e) { div = {}; } }
    var env = div.env_name || meta.env || '—';
    var files = agentFiles(row.messages || []);
    var shape = String(div.shape || ''), sm = shape.match(/#(\d+)#/), steps = sm ? sm[1] : null;
    if (steps == null) {
      var n = 0, msgs = row.messages || [];
      for (var q = 0; q < msgs.length; q++) n += ((msgs[q].tool_calls || []).length);
      steps = String(n);
    }
    var html = '<div class="env-grid">'
      + '<div class="env-kv"><div class="k">环境包</div><div class="v">' + esc(env) + '</div></div>'
      + '<div class="env-kv"><div class="k">流程</div><div class="v">' + esc(meta.pipeline || 'agent') + '</div></div>'
      + '<div class="env-kv"><div class="k">模式</div><div class="v">' + esc(meta.mode || '') + '</div></div>'
      + '<div class="env-kv"><div class="k">工具步数</div><div class="v">' + esc(steps) + ' 步 · ' + esc(files.length) + ' 文件</div></div>'
      + '</div><div class="sec-title">环境文件</div>';
    if (files.length) {
      html += '<div class="tree">';
      for (var i = 0; i < files.length; i++) html += '<div class="f">▤ ' + esc(files[i]) + '</div>';
      html += '</div>';
    } else {
      html += '<div class="muted" style="font-size:12.5px">暂无环境执行，跳过（本次轨迹未写入文件）</div>';
    }
    html += '<div class="sec-title">执行过程</div>' + renderTrace(row);
    return html;
  }

  function renderCandidates(meta) {
    var cand = meta.candidates || [];
    if (cand.length < 2) return '';
    var h = '<div class="cands"><div class="sec-title" style="margin-top:0">GRPO 候选 · ' + cand.length + ' 个回答</div>';
    for (var i = 0; i < cand.length; i++) {
      var c = cand[i];
      var cls = scoreClass(c.score);
      h += '<div class="cand"><div class="row"><span class="pill">#' + (i + 1) + '</span>'
        + '<span class="score ' + cls + '">' + esc(fmtScore(c.score)) + ' 分</span>'
        + (c.verdict === 'pass' ? '<span class="pill ok">过审</span>' : '<span class="pill no">未过</span>')
        + '</div><div class="txt">' + esc(clip(c.answer, 3000)) + '</div></div>';
    }
    return h + '</div>';
  }

  // 奖励拆解：严格对应 Ragent / RChat 的加分与扣分项
  function renderReward(rw) {
    if (!rw || typeof rw !== 'object') return '';
    var p = rw.parts || {};
    function cell(label, val, max, hint, cls) {
      var num = (val == null) ? '—' : (Math.round(val * 10) / 10);
      return '<div class="rw-cell ' + (cls || '') + '"><span class="k">' + esc(label) + '</span>'
        + '<span class="v">' + esc(String(num)) + (max ? '<i>/' + esc(String(max)) + '</i>' : '') + '</span>'
        + (hint ? '<span class="h">' + esc(hint) + '</span>' : '') + '</div>';
    }
    var src = { test: '测试用例', llm: 'LLM 评判', judge: 'LLM 评判', judge_missing: 'LLM 缺失·中性分',
                policy: '模型策略', off: '不启用' };
    var taskInfo = p.task || {}, cotInfo = p.cot || {}, stepInfo = p.step || {},
        vioInfo = p.violate || {}, cheatInfo = p.cheat || {};
    var tch = p.teacher || {}, fmt = p.format || {}, sty = p.style || {};

    var cells = '';
    cells += cell('Rtask 任务', taskInfo.points, taskInfo.max,
      '来源：' + (src[taskInfo.source] || taskInfo.source || '—'), (taskInfo.points || 0) < 0 ? 'neg' : 'pos');
    cells += cell('Rteacher 主观', tch.points, tch.max, '来源：' + (src[tch.source] || '—'), 'pos');
    cells += cell('Rformat 格式', fmt.points, fmt.max, '', 'pos');
    if (sty.max) cells += cell('Rstyle 风格', sty.points, sty.max, '', 'pos');
    var cotHint;
    if (cotInfo.length != null) {
      var lh = (cotInfo.difficulty ? ('难度 ' + cotInfo.difficulty + ' · ') : '')
        + '长度 ' + Math.round((cotInfo.length || 0) * 100) + '% · ' + (cotInfo.chars || 0) + ' 字';
      cotHint = (cotInfo.reason == null) ? (lh + ' · 未评合理性')
        : (lh + ' · 合理性 ' + (cotInfo.reason > 0 ? '好' : (cotInfo.reason < 0 ? '有问题' : '中性')));
    } else {
      cotHint = '来源：' + (src[cotInfo.source] || '—');
    }
    cells += cell('R_COT 思维链', cotInfo.points, cotInfo.max, cotHint,
      (cotInfo.points || 0) < 0 ? 'neg' : ((cotInfo.points || 0) > 0 ? 'pos' : ''));
    cells += cell('Rgate 门控', rw.gate, null, rw.gate ? '沙盒通过' : '未通过', rw.gate ? 'pos' : 'neg');
    cells += cell('Rstep 步数', stepInfo.points, null, (stepInfo.count || 0) + ' 步 × -2',
      (stepInfo.points || 0) < 0 ? 'neg' : '');
    cells += cell('Rviolate 违规', vioInfo.points, null, (vioInfo.count || 0) + ' 次 × -10',
      vioInfo.count ? 'neg' : '');
    cells += cell('Rcheat 作弊', cheatInfo.points, null, cheatInfo.flag ? '已判定作弊' : '无',
      cheatInfo.flag ? 'neg' : '');

    var flags = (rw.flags || []).map(function (f) { return '<span>' + esc(f) + '</span>'; }).join('');
    return '<div class="rw">'
      + '<div class="rw-head"><span class="rw-big ' + scoreClass(rw.score) + '">' + esc(fmtScore(rw.score)) + '</span>'
      + '<span class="rw-unit">/ 100 分</span>'
      + '<span class="pill ghost">' + esc(rw.formula || '') + '</span>'
      + (rw.gate ? '<span class="pill ok">门控 1</span>' : '<span class="pill no">门控 0</span>')
      + '<span class="spacer"></span><span class="muted" style="font-size:12px">过审线 '
      + esc(fmtScore(rw.min_score)) + ' 分</span></div>'
      + '<div class="rw-grid">' + cells + '</div>'
      + (flags ? '<div class="rw-flags">' + flags + '</div>' : '')
      + '</div>';
  }

  function renderDetail(row, idx) {
    var meta = row._meta || {}, p = meta.pipeline || 'chat';
    var scores = meta.scores || [];
    var showIdx = (meta.idx == null ? idx : meta.idx);
    var bits = [p, meta.domain || '', answerLen(row) + ' 字'];
    var head = '<div class="det-head">'
      + '<span class="det-id">#' + esc(showIdx) + '</span>'
      + '<span class="det-meta">' + esc(bits.filter(Boolean).join(' · ')) + '</span>'
      + (scores.length ? '<span class="score ' + scoreClass(scoreOf(row)) + '">' + fmtScore(scoreOf(row)) + ' 分</span>' : '')
      + '<span class="spacer"></span>'
      + '<span class="vdot ' + (meta.accepted ? 'ok' : 'no') + '"></span>'
      + '<span class="vtext ' + (meta.accepted ? 'ok' : 'no') + '">' + (meta.accepted ? '通过' : '未通过') + '</span></div>';
    var body = p === 'agent' ? renderAgent(row) : (p === 'toolcall' ? renderTrace(row) : renderChat(row));
    var review;
    if (global.DP_READONLY) {
      review = '<div class="review-bar"><span class="muted">静态报告 · 人工判定只读</span></div>';
    } else {
      review = '<div class="review-bar"><span class="muted">人工审批：</span>'
        + '<button class="btn sm" data-act="human-pass">✓ 确认合格</button>'
        + '<button class="btn sm" data-act="human-reject">✗ 标记不合格</button>'
        + '<span class="spacer"></span><span class="muted human-state"></span></div>';
    }
    return head + renderReward(meta.reward) + '<div style="margin-top:16px">' + body + renderCandidates(meta) + '</div>' + review;
  }

  /* ---------------------------------------------------------------- 可视化图表
     纯 SVG + DOM，无外部依赖：静态报告离线打开也有完整图表。 */
  var PALETTE = ['#5b5bd6', '#16867e', '#c07b26', '#dd4f4f', '#6d5bd0', '#4f9ecf', '#7ea32e', '#a568b8'];

  function donut(items, main, sub, note) {
    var total = 0, i;
    for (i = 0; i < items.length; i++) total += items[i].value;
    var r = 50, circ = 2 * Math.PI * r, off = 0;
    var s = '<div class="chart-donut"><svg viewBox="0 0 140 140" role="img">'
      + '<g transform="rotate(-90 70 70)"><circle cx="70" cy="70" r="' + r + '" fill="none" stroke="#eef1f5" stroke-width="18"/>';
    for (i = 0; i < items.length; i++) {
      var it = items[i];
      if (!it.value) continue;
      var len = it.value / (total || 1) * circ, col = it.color || PALETTE[i % PALETTE.length];
      s += '<circle cx="70" cy="70" r="' + r + '" fill="none" stroke="' + esc(col) + '" stroke-width="18"'
        + ' stroke-dasharray="' + len.toFixed(2) + ' ' + (circ - len).toFixed(2) + '"'
        + ' stroke-dashoffset="' + (-off).toFixed(2) + '"><title>' + esc(it.label) + ' · ' + it.value + '</title></circle>';
      off += len;
    }
    s += '</g><text x="70" y="' + (sub ? 67 : 79) + '" text-anchor="middle" font-size="' + (sub ? 23 : 26) + '" font-weight="700" fill="#1b2230">'
      + esc(main) + '</text>';
    if (sub) s += '<text x="70" y="86" text-anchor="middle" font-size="10" fill="#7b8596">' + esc(sub) + '</text>';
    s += '</svg><div class="legend">';
    for (i = 0; i < items.length; i++) {
      var it2 = items[i], c2 = it2.color || PALETTE[i % PALETTE.length];
      s += '<span class="lg"><i style="background:' + esc(c2) + '"></i>' + esc(it2.label)
        + ' <b>' + it2.value + '</b></span>';
    }
    s += '</div>';
    if (note) s += '<div class="chart-note">' + esc(note) + '</div>';
    return s + '</div>';
  }

  function hbars(items) {
    var max = 1, i;
    for (i = 0; i < items.length; i++) max = Math.max(max, items[i].value);
    var s = '<div class="chart-bars">';
    for (i = 0; i < items.length; i++) {
      var it = items[i], col = it.color || PALETTE[i % PALETTE.length];
      s += '<div class="bar-row"><span class="bar-l">' + esc(it.label) + '</span>'
        + '<div class="bar-track"><i style="width:' + (it.value / max * 100).toFixed(1) + '%;background:' + esc(col) + '"></i></div>'
        + '<span class="bar-v">' + it.value + '</span></div>';
    }
    return s + '</div>';
  }

  function chartStats(rows, reviews) {
    var acc = 0, rej = 0, domains = {}, bins = [0, 0, 0, 0, 0], lens = [0, 0, 0, 0], hr = 0;
    reviews = reviews || {};
    function isReject(v) { return v === 'reject' || (v && v.verdict === 'reject'); }
    for (var k in reviews) if (isReject(reviews[k])) hr++;
    for (var i = 0; i < rows.length; i++) {
      var row = rows[i], m = row._meta || {};
      if (m.accepted) acc++; else rej++;
      var d = m.domain || '未分类'; domains[d] = (domains[d] || 0) + 1;
      var sc = scoreOf(row);
      if (sc != null) bins[sc < 60 ? 0 : (sc < 70 ? 1 : (sc < 80 ? 2 : (sc < 90 ? 3 : 4)))]++;
      var len = answerLen(row);
      lens[len < 100 ? 0 : (len < 300 ? 1 : (len < 800 ? 2 : 3))]++;
    }
    function pairs(obj) {
      var a = [];
      for (var key in obj) a.push({ label: key, value: obj[key] });
      a.sort(function (x, y) { return y.value - x.value; });
      return a;
    }
    return {
      total: rows.length, acc: acc, rej: rej, hr: hr,
      domains: pairs(domains), scoreBins: bins, lens: lens
    };
  }

  function renderCharts(el, rows, reviews) {
    if (!el) return;
    var s = chartStats(rows, reviews), n = s.total || 1;
    var verdict = [
      { label: '机器过审', value: s.acc, color: '#0f8a5f' },
      { label: '机器未过', value: s.rej, color: '#d63c3c' }
    ];
    var dItems = s.domains.length ? s.domains : [{ label: '暂无数据', value: 0 }];
    var scItems = [
      { label: '<60', value: s.scoreBins[0], color: '#d63c3c' },
      { label: '60-69', value: s.scoreBins[1], color: '#c07b26' },
      { label: '70-79', value: s.scoreBins[2], color: '#9a8a1f' },
      { label: '80-89', value: s.scoreBins[3], color: '#16867e' },
      { label: '90-100', value: s.scoreBins[4], color: '#0f8a5f' }
    ];
    var lenItems = [
      { label: '<100 字', value: s.lens[0], color: '#9aa6b8' },
      { label: '100–299 字', value: s.lens[1], color: '#5b5bd6' },
      { label: '300–799 字', value: s.lens[2], color: '#16867e' },
      { label: '≥800 字', value: s.lens[3], color: '#c07b26' }
    ];
    el.innerHTML =
      '<div class="chart-card"><h3>题目判定比例 · 共 ' + (s.acc + s.rej) + ' 题</h3>'
        + donut(verdict, String(s.acc), '',
                s.hr ? '人工另判不合格 ' + s.hr + ' 条（不计入比例）' : '') + '</div>'
      + '<div class="chart-card"><h3>题目域比例 · ' + s.domains.length + ' 个域</h3>'
        + donut(dItems, String(s.domains.length), '') + '</div>'
      + '<div class="chart-card"><h3>评分分布 · 百分制</h3>' + hbars(scItems) + '</div>'
      + '<div class="chart-card"><h3>回答字数分布</h3>' + hbars(lenItems) + '</div>';
  }

  global.DPRender = {
    esc: esc, clip: clip, answerLen: answerLen, questionOf: questionOf, segments: segments,
    scoreOf: scoreOf, fmtScore: fmtScore, scoreClass: scoreClass, renderReward: renderReward,
    renderText: renderText, renderChat: renderChat, renderTrace: renderTrace,
    renderAgent: renderAgent, renderDetail: renderDetail, runCode: runCode,
    chartStats: chartStats, renderCharts: renderCharts, donut: donut, hbars: hbars
  };
})(window);
