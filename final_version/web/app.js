/* Repo Agent live UI -- talks only to the FastAPI backend (same origin).
 * Every pipeline event arrives over Server-Sent Events and is folded into one
 * state object; the same reducer drives live runs and replays of saved runs. */
(function () {
  'use strict';
  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => [...r.querySelectorAll(s)];
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const fmt = (n) => (n ?? 0).toLocaleString();
  const dur = (s) => (s == null ? '' : s < 1 ? Math.round(s * 1000) + ' ms' : s.toFixed(1) + ' s');
  const short = (id) => String(id).split('::').pop();

  const BASE_STAGES = ['workspace', 'issue', 'analyze', 'baseline', 'ground', 'retrieve', 'plan'];
  const TAIL_STAGES = ['promote', 'git'];
  const STAGE_LABEL = {
    workspace: 'Workspace', issue: 'Issue', analyze: 'Analyze', baseline: 'Baseline', ground: 'Grounding', retrieve: 'Retrieve',
    plan: 'Plan', code: 'Code', verify: 'Verify', regress: 'Confirm', diagnose: 'Diagnose', repair: 'Repair', promote: 'Promote', git: 'Git',
  };

  let catalog = { fixtures: {}, scenarios: [] };
  let selected = null; // selected scenario id
  let S = null; // run state
  let es = null; // EventSource
  let replayTimer = null;
  let tab = 'live';
  let userTab = false;
  let renderQueued = false;

  /* ---------------------------------------------------------- state */
  function newState() {
    return {
      runId: null, status: 'queued', run: null, stages: [], iters: [], calls: {}, callOrder: [], activeCall: null,
      patches: [], tests: [], baseline: null, logs: [], tokens: { input_tokens: 0, output_tokens: 0, calls: 0 },
      budget: 40000, final: null, retrieval: null, lastSeq: 0, finished: false, t0: Date.now(),
    };
  }
  const stageKey = (id, it) => (it ? `${id}:${it}` : id);
  function findStage(id, it) { return S.stages.find((x) => x.key === stageKey(id, it)); }
  function runningStage() { return [...S.stages].reverse().find((x) => x.status === 'running'); }

  function apply(ev) {
    S.lastSeq = Math.max(S.lastSeq, ev.seq);
    const d = ev.data || {};
    S.logs.push(ev);
    switch (ev.type) {
      case 'run.queued': S.status = 'queued'; break;
      case 'run.start':
        S.run = d; S.status = 'running'; S.budget = d.token_budget || S.budget; break;
      case 'stage.start': {
        const it = ev.data.iteration || 0;
        S.stages.push({ key: stageKey(ev.stage, it), id: ev.stage, iter: it, title: ev.message, status: 'running', summary: '', data: {}, notes: [], lines: [], calls: [], t: ev.t });
        break;
      }
      case 'stage.end': {
        const st = findStage(ev.stage, d.iteration || 0);
        if (st) { st.status = d.outcome || 'ok'; st.summary = ev.message; st.data = d; st.duration = d.duration; }
        if (ev.stage === 'baseline') S.baseline = d;
        if (ev.stage === 'retrieve') S.retrieval = { title: 'Initial retrieval', ...d };
        if (ev.stage === 'repair' && d.chunks) S.retrieval = { title: `After repair (attempt ${d.iteration})`, ...d };
        break;
      }
      case 'iteration.start': S.iters.push({ n: d.iteration, retry: d.retry, status: 'running', verdict: null }); break;
      case 'llm.start': {
        S.calls[d.call_id] = { id: d.call_id, purpose: d.purpose, prompt: d.prompt, text: '', mode: d.mode, estIn: d.est_input_tokens, t: ev.t, done: false };
        S.callOrder.push(d.call_id); S.activeCall = d.call_id;
        const rs = runningStage(); if (rs) rs.calls.push(d.call_id);
        break;
      }
      case 'llm.chunk': { const c = S.calls[d.call_id]; if (c) c.text += d.text; break; }
      case 'llm.reset': { const c = S.calls[d.call_id]; if (c) c.text = ''; break; }
      case 'llm.end': {
        const c = S.calls[d.call_id];
        if (c) Object.assign(c, { done: true, failed: !!d.failed, provider: d.provider, model: d.model, inTok: d.input_tokens, outTok: d.output_tokens, seconds: d.seconds, text: d.text || c.text, errors: d.errors });
        if (d.usage) S.tokens = d.usage;
        break;
      }
      case 'patch.proposed': S.patches.push({ iteration: d.iteration, files: d.files, diff: d.unified_diff, summary: ev.message, edits: d.edits, verdict: null }); break;
      case 'test.line': { const rs = runningStage(); if (rs && rs.lines.length < 60) rs.lines.push(ev.message); break; }
      case 'tests.result': {
        S.tests.push({ iteration: d.iteration, ...d });
        const p = S.patches.filter((x) => x.iteration === d.iteration).pop(); if (p) p.verdict = d;
        const it = S.iters.find((x) => x.n === d.iteration); if (it) it.verdict = d.reason;
        break;
      }
      case 'log': {
        const rs = runningStage(); if (rs && ev.level !== 'info') rs.notes.push(ev.message);
        break;
      }
      case 'run.end':
        S.final = d; S.status = d.status === 'success' ? d.verdict : (d.failure_reason === 'cancelled by user' ? 'cancelled' : 'failed');
        S.finished = true; if (d.tokens) S.tokens = d.tokens;
        S.iters.forEach((i) => { if (i.status === 'running') i.status = 'done'; });
        break;
    }
  }

  /* ---------------------------------------------------------- rendering */
  function scheduleRender() {
    if (renderQueued) return; renderQueued = true;
    requestAnimationFrame(() => { renderQueued = false; renderAll(); });
  }

  function renderAll() {
    if (!S) return;
    renderHead(); renderStrip(); renderTimeline(); renderInspector(); renderTokens();
  }

  function pill(status) { return `<span class="pill ${esc(status)}">${esc(status)}</span>`; }

  function renderHead() {
    const r = S.run || {};
    const live = !S.finished;
    $('#runhead').innerHTML = `
      <div class="q"><div class="issue-quote">${esc(r.issue_text || '...')}</div></div>
      <div>${pill(S.status)}<div class="meta">${esc(r.repo || '')} &middot; ${esc(r.provider || '')} &middot; ${esc(r.mode || '')}</div></div>
      <div class="meta">attempt ${S.iters.length || 0}/${r.max_iterations || '?'}<br>${S.final ? 'finished in ' + dur(S.final.elapsed) : 'running...'}</div>
      ${live && S.runId ? '<button class="danger" id="btn-cancel">Cancel</button>' : ''}`;
    const c = $('#btn-cancel'); if (c) c.onclick = () => fetch(`/api/runs/${S.runId}/cancel`, { method: 'POST' });
  }

  function nodeStatus(id) {
    const st = S.stages.filter((x) => x.id === id);
    if (!st.length) return 'pending';
    const last = st[st.length - 1];
    return last.status === 'running' ? 'running' : last.status;
  }
  function renderStrip() {
    const parts = [];
    const node = (id) => `<div class="node ${nodeStatus(id)}"><span class="dot"></span>${STAGE_LABEL[id]}</div>`;
    BASE_STAGES.forEach((id) => { if (id === 'workspace' && S.run && S.run.mode !== 'workspace') return; parts.push(node(id)); });
    const dots = S.iters.map((i) => {
      const cls = i.status === 'running' && !i.verdict ? 'running' : (i.verdict === 'targets_fixed' || i.verdict === 'no_regressions_no_target' || i.verdict === 'accepted' ? 'ok' : (i.verdict ? 'failed' : 'running'));
      return `<i class="${cls}" title="attempt ${i.n}: ${esc(i.verdict || 'running')}"></i>`;
    }).join('');
    const loopCls = S.iters.length ? (S.status === 'running' || S.status === 'queued' ? 'running' : 'ok') : 'pending';
    parts.push(`<div class="node ${loopCls}"><span class="dot"></span>Repair loop <span class="dots">${dots}</span></div>`);
    TAIL_STAGES.forEach((id) => parts.push(node(id)));
    $('#strip').innerHTML = parts.join('<span class="arrow">&rsaquo;</span>');
  }

  function renderTokens() {
    const used = (S.tokens.input_tokens || 0) + (S.tokens.output_tokens || 0);
    $('#tm-text').textContent = `tokens ${fmt(used)} / ${fmt(S.budget)}  (${S.tokens.calls || 0} LLM calls)`;
    $('#tm-fill').style.width = Math.min(100, (used / S.budget) * 100) + '%';
  }

  const ICON = { running: '&#9679;', ok: '&#10003;', failed: '&#10007;', error: '&#10007;', cancelled: '&#8856;', skipped: '&#8631;' };
  const openState = new Map();

  function renderTimeline() {
    const out = []; let lastIter = -1;
    S.stages.forEach((st) => {
      if (st.iter !== lastIter && st.iter > 0) {
        const it = S.iters.find((i) => i.n === st.iter);
        out.push(`<div class="iterhead">Attempt ${st.iter}${it && it.retry ? ' &middot; retry with feedback' : ''}</div>`);
      }
      lastIter = st.iter;
      const open = openState.has(st.key) ? openState.get(st.key) : (st.status === 'running' || st.status === 'failed' || st.status === 'error');
      out.push(`<div class="st ${st.status}" data-key="${esc(st.key)}">
        <div class="st-h"><span class="st-ic">${ICON[st.status] || '&middot;'}</span>
          <div><div class="st-t">${esc(st.title)}${st.id === 'ground' ? '<span class="novel">novel</span>' : ''}</div><div class="st-s">${esc(st.summary)}</div></div>
          <span class="st-d">${st.duration != null ? dur(st.duration) : ''}</span></div>
        <div class="st-b ${open ? '' : 'collapsed'}">${stageBody(st)}</div></div>`);
    });
    const tl = $('#timeline');
    const keep = tl.scrollTop;
    tl.innerHTML = out.join('') || '<div class="hint">Waiting for the first event...</div>';
    tl.scrollTop = keep;
    $$('.st-h', tl).forEach((h) => (h.onclick = () => {
      const key = h.parentElement.dataset.key; const b = $('.st-b', h.parentElement);
      b.classList.toggle('collapsed'); openState.set(key, !b.classList.contains('collapsed'));
    }));
    const run = [...tl.querySelectorAll('.st.running')].pop();
    if (run && $('#follow').checked) run.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
  }

  function kv(rows) { return `<div class="kv">${rows.filter((r) => r[1] !== undefined && r[1] !== '').map((r) => `<b>${esc(r[0])}</b><span>${r[1]}</span>`).join('')}</div>`; }
  function notes(st) { return st.notes.map((n) => `<div class="note">${esc(n)}</div>`).join(''); }

  function stageBody(st) {
    const d = st.data || {}; let h = '';
    switch (st.id) {
      case 'issue': h = kv([['Expected', esc(d.expected_behavior)], ['Observed', esc(d.observed_behavior)], ['Accept when', esc((d.acceptance_criteria || []).join('; '))]]); break;
      case 'analyze': h = (d.files || []).map((f) => `<div class="tline">${f.is_test ? '<span class="badge test">test</span>' : '<span class="badge source">src</span>'} ${esc(f.path)} &mdash; ${esc(f.symbols.join(', ') || 'no symbols')}</div>`).join(''); break;
      case 'baseline':
        h = kv([['Tests', d.total != null ? `${d.passed} pass / ${(d.failing || []).length} fail` : ''], ['Sandbox', esc(d.sandbox)]]) +
          (d.failing || []).map((t) => `<div class="tline FAILED">&#10007; ${esc(t)}</div>`).join('') +
          (d.output_tail ? `<pre class="code">${esc(d.output_tail)}</pre>` : ''); break;
      case 'ground': {
        const sc = Object.entries(d.scores || {}).sort((a, b) => b[1] - a[1]);
        h = `<div class="hint">Match the issue to the failing test, then read its traceback &mdash; observed evidence, zero LLM tokens.</div>` +
          (d.targets && d.targets.length ? kv([['Targets', d.targets.map((t) => `<span class="star">&#9733;</span> ${esc(short(t))}`).join('<br>')], ['Confidence', (d.confidence || 0).toFixed(2) + (d.user_supplied ? ' (user supplied)' : '')], ['Error', esc(d.error_line)]]) : '<div class="note">No single failing test clearly matches &mdash; the result can only be UNVERIFIED.</div>') +
          (sc.length ? '<table class="t"><tr><th>failing test</th><th>relevance</th></tr>' + sc.map(([t, v]) => `<tr><td>${(d.targets || []).includes(t) ? '<span class="star">&#9733;</span> ' : ''}${esc(short(t))}</td><td><div class="bar"><i style="width:${Math.round(v * 100)}%"></i></div></td></tr>`).join('') + '</table>' : '') +
          ((d.suspects || []).length ? '<div style="margin-top:6px"><b>Suspect code (from traceback / calls):</b></div>' + d.suspects.map((s) => `<div class="tline">&rarr; ${esc(s.symbol)} <span class="badge">${esc(s.file)}</span> ${esc(s.why)}</div>`).join('') : ''); break;
      }
      case 'retrieve': h = chunkTable(d.chunks || [], d); break;
      case 'plan': h = kv([['Source', d.source === 'grounded' ? '<span class="badge src-grounded">built from evidence &middot; 0 tokens</span>' : 'LLM plan'], ['Hypothesis', esc(d.root_cause_hypothesis)], ['Steps', esc((d.steps || []).join(' / '))], ['Test strategy', esc(d.test_strategy)]]); break;
      case 'code': h = kv([['Files', esc((d.files || []).join(', '))], ['Edits', d.edits]]) + liveCallsFor(st); break;
      case 'verify': h = verifyBody(d, st); break;
      case 'regress': h = kv([['Result', esc(d.reason)], ['Verified', String(d.verified)]]); break;
      case 'diagnose': h = kv([['Category', `<b>${esc(d.category)}</b>`], ['Error', esc(d.error_type)], ['In', esc(d.offending_symbol)]]) + (d.detail ? `<pre class="code">${esc(d.detail)}</pre>` : ''); break;
      case 'repair': h = kv([['Strategy', esc(d.strategy)]]) + chunkTable(d.chunks || [], d, true); break;
      case 'git': h = kv([['Branch', esc(d.branch)], ['Commit', esc(d.commit_sha ? d.commit_sha.slice(0, 7) : '')], ['Pushed', String(!!d.pushed)], ['PR', esc(d.pr_url || (d.pr_opened ? 'opened' : 'not opened'))]]); break;
      default: h = '';
    }
    return h + notes(st);
  }

  function liveCallsFor(st) {
    return st.calls.map((id) => { const c = S.calls[id]; if (!c) return ''; return `<div class="tline">LLM ${esc(c.purpose)} &mdash; ${esc(c.provider || c.mode || '')} ${c.done ? `${c.inTok}&rarr;${c.outTok} tokens, ${dur(c.seconds)}` : 'streaming...'}</div>`; }).join('');
  }

  function verifyBody(d, st) {
    if (!d || d.reason === undefined) return `<div class="tline">running tests in the sandbox...</div>` + st.lines.slice(-12).map((l) => `<div class="tline ${/PASSED/.test(l) ? 'PASSED' : /FAILED|ERROR/.test(l) ? 'FAILED' : ''}">${esc(l)}</div>`).join('');
    const cls = d.passed ? (d.verified ? 'good' : 'mid') : 'bad';
    return `<div class="verdict ${cls}">${esc(d.passed ? (d.verified ? 'VERIFIED' : 'No regressions, but unverified') : 'REJECTED: ' + d.reason)}</div>` +
      kv([['Tests', `${d.n_passed}/${d.total} passing &middot; ${esc(d.sandbox)} sandbox &middot; ${dur(d.seconds)}`], ['Fixed', esc((d.fixed_tests || []).map(short).join(', ') || 'none')], ['Still failing (not new)', esc((d.still_failing || []).length)], ['Target not fixed', esc((d.targets_unfixed || []).map(short).join(', '))], ['New failures', esc((d.new_failures || []).map(short).join(', '))], ['Lost / skipped', esc((d.lost_tests || []).map(short).join(', '))]]) +
      (d.output_tail ? `<details><summary>test output tail</summary><pre class="code">${esc(d.output_tail)}</pre></details>` : '');
  }

  function chunkTable(chunks, d, compact) {
    if (!chunks.length) return '';
    const head = d && d.retrievers ? `<div class="hint">${esc(d.issue_type)} issue &rarr; ${d.retrievers.map((r) => `<span class="badge src-${r}">${r}</span>`).join(' ')}${d.embedder ? ' &middot; embedder: ' + esc(d.embedder) : ''}</div>` : '';
    return head + '<table class="t"><tr><th>#</th><th>symbol</th><th>found by</th><th>score</th></tr>' + chunks.map((c, i) => `<tr><td>${i + 1}</td><td>${esc(c.symbol)}<br><span class="hint">${esc(c.file)}:${esc(c.lines)} ${c.role === 'test' ? '<span class="badge test">read-only test</span>' : ''}</span>${compact ? '' : `<br><span class="hint">${esc(c.reason)}</span>`}</td><td>${c.sources.map((s) => `<span class="badge src-${s}">${s}${c.ranks && c.ranks[s] ? ' #' + c.ranks[s] : ''}</span>`).join(' ')}</td><td><div class="bar"><i style="width:${Math.round(c.score * 100)}%"></i></div></td></tr>`).join('') + '</table>';
  }

  /* ---- inspector -------------------------------------------------- */
  function renderInspector() {
    $$('#insp-tabs button').forEach((b) => b.classList.toggle('active', b.dataset.tab === tab));
    const body = $('#insp-body');
    if (tab === 'live') { renderLive(body); return; }
    const fns = { diff: tabDiff, retrieval: tabRetrieval, tests: tabTests, calls: tabCalls, events: tabEvents, report: tabReport };
    const keep = body.scrollTop; body.innerHTML = fns[tab](); body.scrollTop = tab === 'events' ? body.scrollHeight : keep;
  }

  let promptOpen = false; let chosenCall = null;
  function renderLive(body) {
    const ids = S.callOrder;
    if (!ids.length) { body.innerHTML = '<div class="hint">LLM output streams here as the model writes the patch. Steps that need no LLM (grounding, retrieval, tests) show in the pipeline on the left.</div>'; return; }
    const id = chosenCall && S.calls[chosenCall] ? chosenCall : S.activeCall; const c = S.calls[id];
    let pre = $('#stream', body);
    if (!pre || body.dataset.call !== id) {
      body.dataset.call = id;
      body.innerHTML = `<select class="sel-call" id="sel-call">${ids.map((i) => `<option value="${i}" ${i === id ? 'selected' : ''}>${esc(S.calls[i].purpose)}${S.calls[i].done ? '' : ' (live)'}</option>`).join('')}</select>
        <div id="callmeta" class="hint"></div><pre class="code stream" id="stream"></pre>
        <label class="check"><input type="checkbox" id="showprompt" ${promptOpen ? 'checked' : ''}> show the exact prompt sent</label><pre class="code hidden" id="promptview"></pre>`;
      $('#sel-call', body).onchange = (e) => { chosenCall = e.target.value; body.dataset.call = ''; renderLive(body); };
      $('#showprompt', body).onchange = (e) => { promptOpen = e.target.checked; $('#promptview', body).classList.toggle('hidden', !promptOpen); };
      pre = $('#stream', body);
    }
    $('#promptview', body).textContent = c.prompt || ''; $('#promptview', body).classList.toggle('hidden', !promptOpen);
    pre.classList.toggle('caret', !c.done);
    pre.textContent = c.text || (c.done ? '' : '...waiting for the first tokens...');
    pre.scrollTop = pre.scrollHeight;
    $('#callmeta', body).innerHTML = c.done ? `${esc(c.provider)}/${esc(c.model)} &middot; ${fmt(c.inTok)} in &rarr; ${fmt(c.outTok)} out tokens &middot; ${dur(c.seconds)}` : `streaming &middot; ~${fmt(c.estIn)} input tokens &middot; ${esc(c.mode)}`;
  }

  function diffHtml(diff) {
    return (diff || '(no diff)').split('\n').map((l) => `<span class="${l.startsWith('+++') || l.startsWith('---') ? 'm' : l.startsWith('@@') ? 'h' : l.startsWith('+') ? 'a' : l.startsWith('-') ? 'd' : ''}">${esc(l) || ' '}</span>`).join('');
  }
  function tabDiff() {
    if (!S.patches.length) return '<div class="hint">The proposed patch appears here as soon as the coding agent returns it.</div>';
    return S.patches.map((p) => {
      const v = p.verdict; const chip = v ? (v.passed ? (v.verified ? '<span class="pill verified">verified</span>' : '<span class="pill unverified">unverified</span>') : `<span class="pill failed">${esc(v.reason)}</span>`) : '<span class="pill running">testing...</span>';
      return `<div class="card"><h3>Attempt ${p.iteration} ${chip}</h3><div class="hint">${esc(p.summary)} &middot; ${p.edits} edit(s) in ${esc(p.files.join(', '))}</div><pre class="code diff">${diffHtml(p.diff)}</pre></div>`;
    }).join('');
  }
  function tabRetrieval() {
    const r = S.retrieval; if (!r) return '<div class="hint">Waiting for retrieval...</div>';
    return `<h3>${esc(r.title)}</h3>` + chunkTable(r.chunks || [], r) + `<div class="hint" style="margin-top:6px">Rank fusion: each retriever contributes weight/(60+rank). The grounded retriever (observed evidence) has the highest weight. Test chunks are read-only context.</div>`;
  }
  function tabTests() {
    if (!S.baseline || !S.baseline.outcomes) return '<div class="hint">The baseline run shows up first; each attempt adds a column.</div>';
    const ids = Object.keys(S.baseline.outcomes);
    const targets = (S.stages.find((x) => x.id === 'ground') || { data: {} }).data.targets || [];
    const cols = S.tests.map((t) => ({ label: 'A' + t.iteration, o: t.outcomes || {} }));
    const cell = (o) => `<span class="cell ${o || 'MISSING'}">${o === 'PASSED' ? '&#10003;' : o === 'FAILED' || o === 'ERROR' ? '&#10007;' : o === 'SKIPPED' ? 's' : '&ndash;'}</span>`;
    return '<table class="t"><tr><th>test</th><th>before</th>' + cols.map((c) => `<th>${c.label}</th>`).join('') + '</tr>' +
      ids.map((id) => `<tr><td>${targets.includes(id) ? '<span class="star">&#9733;</span> ' : ''}${esc(short(id))}</td><td>${cell(S.baseline.outcomes[id])}</td>${cols.map((c) => `<td>${cell(c.o[id])}</td>`).join('')}</tr>`).join('') +
      '</table><div class="hint" style="margin-top:6px">&#9733; = target test the fix must turn green. A missing test (&ndash;) after a patch is rejected as tampering.</div>';
  }
  function tabCalls() {
    if (!S.callOrder.length) return '<div class="hint">No LLM calls yet.</div>';
    return S.callOrder.map((id) => { const c = S.calls[id];
      return `<details><summary>${esc(c.purpose)} &mdash; ${esc(c.provider || c.mode)} ${c.done ? `${c.inTok}&rarr;${c.outTok} tok, ${dur(c.seconds)}` : '(live)'}${c.failed ? ' FAILED' : ''}</summary><b>Prompt</b><pre class="code">${esc(c.prompt)}</pre><b>Response</b><pre class="code">${esc(c.text)}</pre></details>`; }).join('');
  }
  function tabEvents() {
    return S.logs.filter((e) => e.type !== 'llm.chunk').map((e) => `<div class="ev ${esc(e.level)}">${e.t.toFixed(2).padStart(7)}s <b>${esc(e.type)}</b> ${esc(e.stage || '')} ${esc((e.message || '').slice(0, 160))}</div>`).join('');
  }
  function tabReport() {
    if (!S.final) return '<div class="hint">The final report appears when the run ends.</div>';
    const f = S.final; const sc = S.run && S.run.scenario_id ? catalog.scenarios.find((x) => x.id === S.run.scenario_id) : null;
    let ans = '';
    if (sc) { const changed = (S.patches.filter((p) => p.verdict && p.verdict.passed).pop() || { files: [] }).files; const hit = changed.some((x) => x.endsWith(sc.answer_key.file)); ans = `<div class="ans"><b>Answer key:</b> ${esc(sc.answer_key.file)} &rsaquo; ${esc(sc.answer_key.symbol)} &mdash; ${esc(sc.answer_key.explanation)}<br>${f.status === 'success' ? (hit ? '&#10003; the agent changed the expected file.' : '&#9888; the agent changed a different file than the answer key.') : ''}</div>`; }
    const u = f.tokens || S.tokens;
    return `<div class="verdict ${f.status === 'success' ? (f.verdict === 'verified' ? 'good' : 'mid') : 'bad'}">${esc(f.status === 'success' ? f.verdict.toUpperCase() : 'FAILED')}</div><p>${esc(f.summary)}</p>` +
      kv([['Iterations', f.iterations], ['Time', dur(f.elapsed)], ['Tokens', `${fmt(u.input_tokens)} in + ${fmt(u.output_tokens)} out = ${fmt(u.input_tokens + u.output_tokens)} (${u.calls} calls)`], ['Failure reason', esc(f.failure_reason || '')]]) +
      (f.unified_diff ? `<h3>Final patch</h3><pre class="code diff">${diffHtml(f.unified_diff)}</pre>` : '') + ans +
      `<p><a class="link" href="/api/runs/${esc(S.runId)}" target="_blank">full JSON report</a></p>`;
  }

  /* ---------------------------------------------------------- run control */
  function closeStream() { if (es) { es.close(); es = null; } if (replayTimer) { clearTimeout(replayTimer); replayTimer = null; } }

  function showRun() { $('#welcome').classList.add('hidden'); $('#run').classList.remove('hidden'); }

  function startStream(runId, after = 0) {
    closeStream();
    if (after === 0) { S = newState(); S.runId = runId; openState.clear(); chosenCall = null; userTab = false; tab = 'live'; }
    showRun(); scheduleRender();
    es = new EventSource(`/api/runs/${runId}/stream?after=${after}`);
    es.onmessage = (m) => { const ev = JSON.parse(m.data); apply(ev); autoFollow(ev); streamRender(ev); };
    es.addEventListener('end', () => { closeStream(); refreshHistory(); scheduleRender(); });
    es.onerror = () => { if (S.finished) { closeStream(); return; } closeStream(); setTimeout(() => !S.finished && startStream(runId, S.lastSeq), 1200); };
  }

  function streamRender(ev) {
    if (ev.type === 'llm.chunk' && tab === 'live') {
      const body = $('#insp-body'); const pre = $('#stream', body); const c = S.calls[ev.data.call_id];
      if (pre && body.dataset.call === ev.data.call_id) { pre.textContent = c.text; pre.scrollTop = pre.scrollHeight; return; }
    }
    scheduleRender();
  }

  function autoFollow(ev) {
    if (userTab && !$('#follow').checked) return;
    if (!$('#follow').checked) return;
    const go = (t) => { tab = t; };
    if (ev.type === 'llm.start') go('live');
    else if (ev.type === 'patch.proposed') go('diff');
    else if (ev.type === 'tests.result') go('tests');
    else if (ev.type === 'stage.end' && ev.stage === 'retrieve') go('retrieval');
    else if (ev.type === 'run.end') go('report');
  }

  async function replay(runId) {
    closeStream();
    const r = await fetch(`/api/runs/${runId}`); const rep = await r.json();
    const evs = rep.events || []; S = newState(); S.runId = runId; openState.clear(); chosenCall = null; tab = 'live'; showRun();
    let i = 0;
    const step = () => {
      if (i >= evs.length) { S.finished = true; scheduleRender(); return; }
      const ev = evs[i++]; apply(ev); autoFollow(ev); streamRender(ev);
      const gap = i < evs.length && !/fast/.test(location.hash) ? Math.min(0.35, Math.max(0.004, (evs[i].t - ev.t))) : 0;
      replayTimer = setTimeout(step, gap * 1000);
    };
    step();
  }

  async function launch(body) {
    const btnList = $$('button.primary'); btnList.forEach((b) => (b.disabled = true));
    try {
      const r = await fetch('/api/runs', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
      const j = await r.json(); if (!r.ok) throw new Error(j.detail || 'failed to start');
      startStream(j.run_id); refreshHistory();
    } catch (e) { alert(e.message); } finally { btnList.forEach((b) => (b.disabled = false)); }
  }

  /* ---------------------------------------------------------- sidebar */
  function renderScenarios() {
    const box = $('#side-scenarios'); const groups = {};
    catalog.scenarios.forEach((s) => (groups[s.fixture] = groups[s.fixture] || []).push(s));
    box.innerHTML = `<div class="row" style="margin-bottom:8px"><div><label style="margin-top:0">Provider</label><select id="s-provider"><option value="auto">auto</option><option value="gemini">Gemini</option><option value="groq">Groq</option><option value="mock">offline mock</option></select></div><div><label style="margin-top:0">Max attempts</label><select id="s-iters"><option>1</option><option>2</option><option selected>3</option><option>4</option></select></div></div>` +
      Object.entries(groups).map(([fx, list]) => `<div class="fx"><div class="fx-head"><strong>${esc(catalog.fixtures[fx].title)}</strong><span>${list.length} bugs</span></div><p class="fx-blurb">${esc(catalog.fixtures[fx].blurb)}</p>` +
        list.map((s) => `<div class="sc ${selected === s.id ? 'sel' : ''}" data-id="${s.id}"><div class="sc-t">${esc(s.title)}</div><div class="sc-m"><span class="badge ${s.difficulty}">${s.difficulty}</span>${s.has_retry_demo ? '<span class="badge retry" title="the offline mock gets this one wrong first">retry demo</span>' : ''}${s.tags.slice(0, 2).map((t) => `<span class="badge">${esc(t)}</span>`).join('')}</div></div>`).join('') + '</div>').join('') +
      '<button class="primary" id="s-run" disabled>Select a bug, then run</button>';
    $$('.sc', box).forEach((el) => (el.onclick = () => { selected = el.dataset.id; renderScenarios(); renderWelcome(); }));
    const rb = $('#s-run'); if (selected) { rb.disabled = false; rb.textContent = 'Run pipeline on this bug'; }
    rb.onclick = () => launch({ scenario_id: selected, issue_text: '', provider: $('#s-provider').value, max_iterations: +$('#s-iters').value });
  }

  function renderWelcome() {
    const sc = catalog.scenarios.find((s) => s.id === selected);
    $('#welcome').innerHTML = `<div class="welcome"><h1>Watch an AI agent fix a bug &mdash; every layer visible</h1>
      <p>Pick a seeded bug (or write your own issue). The pipeline streams every step live: what it understood, which failing test it targets, what code it retrieved and why, the model writing the patch token by token, the sandbox test run, and the verdict.</p>
      ${sc ? `<div class="card"><h3>${esc(sc.title)} <span class="badge ${sc.difficulty}">${sc.difficulty}</span></h3><div class="issue-quote">${esc(sc.issue_text)}</div><div class="hint" style="margin-top:6px">repo: ${esc(catalog.fixtures[sc.fixture].title)} &middot; tags: ${esc(sc.tags.join(', '))}</div></div>` : ''}
      <div class="steps">
        <div class="step"><b>1 &middot; Understand</b><small>LLM extracts expected vs observed behaviour</small></div>
        <div class="step"><b>2 &middot; Baseline</b><small>run the tests before touching anything</small></div>
        <div class="step"><b>3 &middot; Ground</b><small>match the issue to a failing test, read its traceback (0 tokens)</small></div>
        <div class="step"><b>4 &middot; Retrieve</b><small>5 retrievers + rank fusion, packed into a small prompt</small></div>
        <div class="step"><b>5 &middot; Patch</b><small>model returns tiny SEARCH/REPLACE edits</small></div>
        <div class="step"><b>6 &middot; Verify</b><small>sandbox: target test must pass, nothing may regress</small></div>
        <div class="step"><b>7 &middot; Learn</b><small>on failure: diagnose, refresh evidence, retry with the failed patch in view</small></div>
        <div class="step"><b>8 &middot; Commit</b><small>only a verified fix is written, on its own git branch</small></div></div></div>`;
  }

  async function refreshHistory() {
    const r = await fetch('/api/runs'); const j = await r.json();
    $('#side-history').innerHTML = j.runs.length ? j.runs.map((h) => `<div class="hist" data-id="${h.run_id}"><div class="h1"><span>${esc(h.scenario_id || h.repo || 'custom')}</span>${pill(h.live ? 'running' : (h.verdict || h.status))}</div><div class="h2">${esc(h.issue_text)}</div><div class="h1"><span>${h.iterations ?? '-'} attempt(s) &middot; ${fmt((h.tokens.input_tokens || 0) + (h.tokens.output_tokens || 0))} tok</span><span>${h.live ? 'live' : 'replay'}</span></div></div>`).join('') : '<div class="hint">No runs yet.</div>';
    $$('.hist').forEach((el) => (el.onclick = () => { const row = j.runs.find((x) => x.run_id === el.dataset.id); row.live ? startStream(el.dataset.id) : replay(el.dataset.id); }));
  }

  async function renderHealth() {
    try {
      const h = await (await fetch('/api/health')).json();
      const chip = (t, cls) => `<span class="chip ${cls || ''}">${t}</span>`;
      $('#health').innerHTML = chip('Gemini ' + (h.providers.gemini ? 'key set' : 'no key'), h.providers.gemini ? 'ok' : 'warn') + chip('Groq ' + (h.providers.groq ? 'key set' : 'no key'), h.providers.groq ? 'ok' : 'warn') +
        chip('sandbox: ' + h.sandbox_mode + (h.docker_available ? ' (docker up)' : ' (docker down &rarr; local)'), h.docker_available ? 'ok' : 'warn') + chip('embedder: ' + h.embedder, /hashing/.test(h.embedder) ? 'warn' : 'ok') + chip('planner: ' + h.planner_mode);
    } catch (e) { /* ignore */ }
  }

  /* ---------------------------------------------------------- misc wiring */
  async function browseCode() {
    const fx = $('#c-fixture').value; const files = (await (await fetch(`/api/fixtures/${fx}/files`)).json()).files;
    $('#modal').classList.remove('hidden'); $('#modal-title').textContent = catalog.fixtures[fx].title;
    $('#modal-files').innerHTML = files.map((f) => `<li data-f="${esc(f)}">${esc(f)}</li>`).join('');
    const open = async (f) => { $$('#modal-files li').forEach((li) => li.classList.toggle('sel', li.dataset.f === f)); $('#modal-code').textContent = (await (await fetch(`/api/fixtures/${fx}/file?path=${encodeURIComponent(f)}`)).json()).content; };
    $$('#modal-files li').forEach((li) => (li.onclick = () => open(li.dataset.f))); open(files.find((f) => !f.includes('test') && f.endsWith('.py')) || files[0]);
  }

  async function init() {
    catalog = await (await fetch('/api/scenarios')).json();
    $('#c-fixture').innerHTML = Object.entries(catalog.fixtures).map(([k, v]) => `<option value="${k}">${esc(v.title)}</option>`).join('');
    renderScenarios(); renderWelcome(); refreshHistory(); renderHealth();
    $$('#side-tabs button').forEach((b) => (b.onclick = () => {
      $$('#side-tabs button').forEach((x) => x.classList.toggle('active', x === b));
      ['scenarios', 'custom', 'history'].forEach((t) => $('#side-' + t).classList.toggle('hidden', t !== b.dataset.tab));
      if (b.dataset.tab === 'history') refreshHistory();
    }));
    $$('#insp-tabs button').forEach((b) => (b.onclick = () => { tab = b.dataset.tab; userTab = true; $('#follow').checked = false; $('#insp-body').dataset.call = ''; renderInspector(); }));
    $('#follow').onchange = (e) => { if (e.target.checked) userTab = false; };
    $('#c-browse').onclick = browseCode; $('#modal-close').onclick = () => $('#modal').classList.add('hidden');
    $('#c-run').onclick = () => {
      const path = $('#c-path').value.trim();
      launch({ fixture: path ? null : $('#c-fixture').value, repo_path: path || null, issue_text: $('#c-issue').value, provider: $('#c-provider').value,
        max_iterations: +$('#c-iters').value, max_tokens: +$('#c-tokens').value, mode: $('#c-inplace').checked && path ? 'in_place' : 'workspace',
        targets: $('#c-targets').value.split(',').map((x) => x.trim()).filter(Boolean) });
    };
    const dl = location.hash.match(/run=([0-9a-f]+)/); if (dl) replay(dl[1]);
    setInterval(() => { if (S && !S.finished && S.run) renderTokens(); }, 1000);
    setInterval(renderHealth, 15000);
  }
  init();
})();
