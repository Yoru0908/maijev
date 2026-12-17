/* maijev GUI — vanilla JS, no build step. Talks to server.py over
   fetch + SSE; all state is derived from the job's work_dir. */
'use strict';

const $ = (sel, root = document) => root.querySelector(sel);
const api = async (path, opts = {}) => {
  const res = await fetch(path, { headers: { 'Content-Type': 'application/json' }, ...opts });
  if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || res.statusText);
  return res.json();
};
const toast = (msg, ms = 2600) => {
  const el = $('#toast');
  el.textContent = msg; el.classList.add('show');
  clearTimeout(el._t); el._t = setTimeout(() => el.classList.remove('show'), ms);
};
const esc = (s) => String(s).replace(/[&<>]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;' }[c]));

let env = {};
let mode = 'zh';
let selected = null;
let es = null;

/* ---------- env chips ---------- */
async function loadEnv() {
  env = await api('/api/env');
  const chip = (ok, label, title) =>
    `<span class="chip ${ok ? 'ok' : 'no'}" title="${title || ''}">${label} ${ok ? '✓' : '✗'}</span>`;
  $('#envChips').innerHTML =
    chip(env.asr, 'ASR', 'OPENROUTER_API_KEY') +
    chip(env.llm, 'LLM', 'GEMINI_AGENT_PLATFORM_API_KEY / GEMINI_API_KEY / ANTHROPIC_API_KEY / OPENAI_API_KEY / LLM_RELAY_API_KEY') +
    chip(!!env.jev, env.jev ? `Jev·${env.jev}` : 'Jev', 'TYPESAFE_API_KEY 或 Cloudflare');
  $('#runsDir').textContent = `runs: ${env.runs}`;
  $('#segmentModel').options[0].textContent = `默认 ${env.segment_default}`;
  $('#translateModel').options[0].textContent = `默认 ${env.translate_default}`;
  $('#ocrHint').textContent = env.jev
    ? `有 Jev（${env.jev}）：OCR 先分类筛选再进 pre-pass。`
    : '没有 Jev 凭据：OCR 原文直接进 pre-pass，同样可用。';
  showVersion();
}

/* ---------- version + changelog ---------- */
const seenVersion = () => { try { return localStorage.getItem('maijev.version'); } catch { return null; } };
function showVersion() {
  const btn = $('#verBtn');
  btn.textContent = `v${env.version}`;
  btn.classList.toggle('new', seenVersion() !== env.version);
  const code = (s) => esc(s).replace(/`([^`]+)`/g, '<code>$1</code>');
  $('#verTitle').textContent = `更新内容 · 当前 v${env.version}`;
  $('#verBody').innerHTML = (env.changelog || []).map((sec) =>
    `<h3>${esc(sec.title)}</h3><ul>${sec.items.map((i) => `<li>${code(i)}</li>`).join('')}</ul>`).join('');
}
$('#verBtn').onclick = () => {
  $('#verDlg').showModal();
  $('#verBtn').classList.remove('new');
  try { localStorage.setItem('maijev.version', env.version); } catch {}
};
$('#verClose').onclick = () => $('#verDlg').close();

/* ---------- file browser ---------- */
async function browse(path) {
  const box = $('#browser');
  try {
    const d = await api(`/api/browse?path=${encodeURIComponent(path || '')}`);
    box.innerHTML =
      `<div class="path">${esc(d.path)}</div>` +
      (d.parent ? `<div class="item dir" data-dir="${esc(d.parent)}">..</div>` : '') +
      d.dirs.map((n) => `<div class="item dir" data-dir="${esc(d.path + '/' + n)}">${esc(n)}</div>`).join('') +
      d.files.map((n) => `<div class="item file" data-file="${esc(d.path + '/' + n)}">${esc(n)}</div>`).join('');
    box.classList.add('open');
  } catch (e) { toast(e.message); }
}
$('#browseBtn').onclick = () => {
  const box = $('#browser');
  if (box.classList.contains('open')) return box.classList.remove('open');
  const v = $('#input').value.trim();
  browse(v && v.startsWith('/') ? v.replace(/\/[^/]*$/, '') || '/' : '');
};
$('#browser').onclick = (e) => {
  const el = e.target.closest('.item');
  if (!el) return;
  if (el.dataset.dir) browse(el.dataset.dir);
  else { $('#input').value = el.dataset.file; $('#browser').classList.remove('open'); }
};

/* ---------- shared glossary: written and saved before a job starts ---------- */
let glossDirty = false;
const recallGloss = () => { try { return localStorage.getItem('maijev.glossary') || ''; } catch { return ''; } };
const rememberGloss = (name) => { try { localStorage.setItem('maijev.glossary', name); } catch {} };

async function loadGlossaries(pick) {
  const names = await api('/api/glossaries');
  const sel = $('#glossSel');
  sel.innerHTML = '<option value="">不使用</option>' + names.map((n) => `<option>${esc(n)}</option>`).join('');
  sel.value = names.includes(pick) ? pick : '';
  await showGlossary();
}
async function showGlossary() {
  const sel = $('#glossSel');
  const name = sel.value;
  $('#glossText').value = name ? (await api(`/api/glossaries/${encodeURIComponent(name)}`)).text : '';
  $('#glossName').value = name;
  $('#glossDel').disabled = !name;
  glossDirty = false;
  rememberGloss(name);
  $('#glossHint').textContent = sel.options.length > 1
    ? '改完点「保存」；换个名字保存就是另存一份新词库。'
    : '还没有共享词库：在上面写好条目，填个名字点「保存」，以后每个任务都能直接选。';
}
async function saveSharedGlossary() {
  const name = $('#glossName').value.trim();
  if (!name) throw new Error('先在「词库名」里给词库起个名字');
  const r = await api(`/api/glossaries/${encodeURIComponent(name)}`,
    { method: 'PUT', body: JSON.stringify({ text: $('#glossText').value }) });
  await loadGlossaries(name);
  return { name, ...r };
}
$('#glossText').oninput = () => { glossDirty = true; };
$('#glossSel').onchange = async () => {
  try {
    if (glossDirty && $('#glossName').value.trim()) await saveSharedGlossary();
    await showGlossary();
  } catch (e) { toast(e.message, 4000); }
};
$('#glossSave').onclick = async () => {
  try {
    const r = await saveSharedGlossary();
    toast(`词库「${r.name}」已保存（${r.lines} 条）`);
  } catch (e) { toast(e.message, 4000); }
};
$('#glossDel').onclick = async () => {
  const name = $('#glossSel').value;
  if (!name || !confirm(`删除共享词库「${name}」？用过它的任务重跑时会提示找不到。`)) return;
  try {
    await api(`/api/glossaries/${encodeURIComponent(name)}`, { method: 'DELETE' });
    await loadGlossaries('');
    toast(`已删除词库「${name}」`);
  } catch (e) { toast(e.message, 4000); }
};

/* ---------- PaddleOCR ---------- */
let ocrState, ocrTimer;
function renderOcr() {
  const s = ocrState;
  const engine = $('#ocrEngine');
  const external = !!$('#ocr').value.trim();
  $('#ocrPanel').hidden = !$('#frames').checked;
  engine.disabled = external || !s;
  const local = !external && engine.value === 'local';
  const button = $('#ocrDownload');
  button.hidden = !local || !s?.installed || s.ready || s.running;
  button.textContent = s?.error ? '重试下载' : '下载本地模型（约 132 MiB）';
  $('#ocrProgress').hidden = !local || !s?.running;
  let msg;
  if (external) msg = '本次使用外部 JSON，跳过自动识别。';
  else if (!s) msg = '正在检查模型…';
  else if (engine.value === 'frames') msg = '只保存代表帧，不调用 OCR。';
  else if (!local) msg = s.api ? '已配置令牌。抽取的图片会上传到百度 AI Studio。'
    : '请在 .env 填写 PADDLEOCR_TOKEN 并重启，或切换到本机识别。';
  else if (!s.installed) msg = '请用启动脚本重启，或执行 uv sync --extra gui --extra ocr 后重启。';
  else if (s.running) msg = s.count === s.total ? '正在加载并检查模型…'
    : '正在准备检测和识别模型，已完成 ' + s.count + ' / ' + s.total + '。可以离开此页面。';
  else msg = s.error || (s.ready ? '检测和识别模型已就绪。OCR 在本机运行。'
    : '首次使用需下载检测和识别模型。画面在本机识别，无需令牌。');
  $('#ocrStatus').textContent = msg;
}
async function updateOcr(download = false) {
  clearTimeout(ocrTimer);
  const button = $('#ocrDownload');
  button.disabled = true;
  try {
    const state = await api('/api/ocr/models', download
      ? { method: 'POST', headers: {'X-Maijev-Action': 'download'} } : {});
    if (!ocrState && state.api) $('#ocrEngine').value = 'api';
    ocrState = state;
    renderOcr();
    if (state.running) ocrTimer = setTimeout(updateOcr, 1500);
  } catch (e) {
    $('#ocrStatus').textContent = '无法获取模型状态，稍后自动重试。';
    ocrTimer = setTimeout(updateOcr, 4000);
  } finally { button.disabled = false; }
}
$('#ocrDownload').onclick = () => updateOcr(true);
$('#ocrEngine').onchange = $('#frames').onchange = $('#ocr').oninput = renderOcr;
updateOcr();

/* ---------- new job form ---------- */
$('#modes').onclick = (e) => {
  const b = e.target.closest('button'); if (!b) return;
  mode = b.dataset.mode;
  [...$('#modes').children].forEach((x) => x.classList.toggle('on', x === b));
  $('#extractOnly').hidden = mode === 'zh';
  $('#zhOpts').style.display = mode === 'zh' ? '' : 'none';
};
$('#startBtn').onclick = async () => {
  const input = $('#input').value.trim();
  if (!input) return toast('先填输入路径或来源');
  const body = {
    input, mode,
    name: $('#name').value.trim() || null,
    prepass: $('#prepass').checked,
    bilingual: $('#bilingual').checked,
    ocr_json: mode === 'zh' ? $('#ocr').value.trim() || null : null,
    extract_frames: mode === 'zh' ? $('#frames').checked && !$('#ocr').value.trim() : $('#onlyFrames').checked,
    ocr_engine: mode === 'zh' ? $('#ocrEngine').value : 'frames',
    segment_model: $('#segmentModel').value || null,
    translate_model: $('#translateModel').value || null,
    thinking_level: $('#thinking').value || null,
    max_gap: $('#maxGap').value ? Number($('#maxGap').value) : null,
  };
  try {
    $('#startBtn').disabled = true;
    if (mode === 'zh' && glossDirty) await saveSharedGlossary();
    body.glossary = mode === 'zh' ? $('#glossSel').value || null : null;
    const snap = await api('/api/jobs', { method: 'POST', body: JSON.stringify(body) });
    toast(`已启动 ${snap.id}`);
    await refreshJobs();
    select(snap.id);
  } catch (e) { toast(e.message, 4000); } finally { $('#startBtn').disabled = false; }
};

/* ---------- job list ---------- */
async function refreshJobs() {
  const jobs = await api('/api/jobs');
  $('#jobs').innerHTML = jobs.map((j) => {
    const dot = j.running ? 'run' : j.exit_code ? 'err' : (j.zh || j.ja || j.asr) ? 'ok' : '';
    const what = j.zh ? 'zh' : j.ja ? 'ja' : j.asr ? 'asr' : '…';
    return `<li data-id="${esc(j.id)}" class="${j.id === selected ? 'sel' : ''}">
      <span class="dot ${dot}"></span><span class="name">${esc(j.id)}</span>
      <span class="hint" style="margin:0">${what}</span></li>`;
  }).join('') || '<li class="hint">还没有任务</li>';
}
$('#jobs').onclick = (e) => { const li = e.target.closest('li[data-id]'); if (li) select(li.dataset.id); };

/* ---------- detail ---------- */
function stageModel(s) {
  const job = s.job || {};
  const m = job.mode || (s.zh ? 'zh' : s.ja ? 'ja' : 'asr');
  const wantGloss = m === 'zh' && (job.prepass !== false || job.ocr_json || job.extract_frames);
  const st = [
    { n: '01', t: '音频', done: s.audio, sub: s.audio ? 'audio.wav' : (s.running ? '下载 / 抽取中' : '') },
    { n: '02', t: 'ASR', done: s.asr, sub: s.chunks_total ? `${s.chunks_done}/${s.chunks_total} chunks` : '' },
    { n: '03', t: '合并', done: s.ja, skip: m === 'asr', sub: s.merge_batches ? `${s.merge_batches} batch` : '' },
    { n: '04', t: '词库', done: s.glossary, skip: !wantGloss, sub: s.glossary ? 'glossary.md' : '' },
    { n: '05', t: '校正', done: s.corrected, skip: !(m === 'zh' && job.bilingual), sub: s.corrected ? `改 ${s.fixed} 行` : '' },
    { n: '06', t: '翻译', done: s.zh, skip: m !== 'zh', sub: s.zh_batches ? `${s.zh_batches} batch` : '' },
    { n: '07', t: '完成', done: s.finished, sub: s.finished && s.timings ? `${Math.round(s.timings.wall_seconds)}s` : '' },
  ];
  let activeSet = false;
  for (const x of st) {
    if (x.skip) { x.cls = 'skip'; continue; }
    if (x.done) x.cls = 'done';
    else if (s.running && !activeSet) { x.cls = 'active'; activeSet = true; }
    else if (!s.running && s.exit_code && !activeSet) { x.cls = 'err'; x.sub = `exit ${s.exit_code}`; activeSet = true; }
    else x.cls = '';
  }
  return st;
}

function renderState(s) {
  const d = $('#detail');
  if (!d.dataset.id || d.dataset.id !== s.id) {
    d.innerHTML = ''; d.dataset.id = s.id;
    d.appendChild($('#detailTpl').content.cloneNode(true));
    $('.jid', d).textContent = s.id;
    $('.rerunBtn', d).onclick = () => rerun(s.id);
    $('.cancelBtn', d).onclick = () => api(`/api/jobs/${s.id}`, { method: 'DELETE' }).then(() => toast('已停止')).catch((e) => toast(e.message));
    $('.saveGloss', d).onclick = () => saveGlossary(s.id, false);
    $('.saveRerun', d).onclick = () => saveGlossary(s.id, true);
    loadGlossary(s.id);
  }
  const job = s.job || {};
  $('.src', d).textContent = [job.input, job.model && `model=${job.model}`, job.segment_model && `合并=${job.segment_model}`, job.translate_model && `翻译=${job.translate_model}`, job.max_gap && `停顿≥${job.max_gap}s 分行`, job.glossary && `词库=${job.glossary}`, job.ocr_json && 'OCR JSON', job.extract_frames && ({local:'本地 OCR',api:'托管 OCR'}[job.ocr_engine] || '只抽帧'), job.prepass && 'prepass', job.bilingual && '中日双语', job.version && `v${job.version}`].filter(Boolean).join('  ·  ');
  $('.cancelBtn', d).disabled = !s.running;
  $('.rerunBtn', d).disabled = s.running || !job.input;
  $('.saveRerun', d).disabled = s.running || !job.input;

  $('.stages', d).innerHTML = stageModel(s).map((x) =>
    `<div class="stage ${x.cls}"><div class="n">${x.n}</div><div class="t">${x.t}</div><div class="s">${esc(x.sub || '')}</div></div>`).join('');

  const t = s.timings || {};
  const facts = [];
  if (t.asr_seconds) facts.push(`ASR <b>${t.asr_seconds.toFixed(0)}s</b>`);
  if (t.merge_seconds) facts.push(`合并 <b>${t.merge_seconds.toFixed(0)}s</b>`);
  if (t.prepass_seconds) facts.push(`pre-pass <b>${t.prepass_seconds.toFixed(0)}s</b>`);
  if (t.correct_seconds) facts.push(`校正 <b>${t.correct_seconds.toFixed(0)}s</b>`);
  if (t.translate_seconds) facts.push(`翻译 <b>${t.translate_seconds.toFixed(0)}s</b>`);
  if (s.cost_usd != null) facts.push(`ASR 费用 <b>$${s.cost_usd.toFixed(4)}</b>`);
  $('.facts', d).innerHTML = facts.map((f) => `<div class="fact">${f}</div>`).join('');

  const main = s.bilingual ? 'out_ja_zh.srt' : s.zh ? 'out_zh.srt' : s.ja ? 'out_llm_ja.srt' : s.asr ? 'out.srt' : null;
  const fileLabels = {'ocr.json': '画面文字 JSON', 'out_ja_zh.srt': '中日双语 SRT', 'out_zh.srt': '中文 SRT', 'out_llm_ja.srt': '日文 SRT', 'out.srt': 'ASR 原始 SRT', 'glossary_effective.md': '合并后人工词库', 'ja_corrections.json': '日文校正记录'};
  $('.files', d).innerHTML = s.files.filter((f) => f.endsWith('.srt') || f in fileLabels || f === 'timings.json' || f === 'source_meta.json')
    .map((f) => `<a class="${f === main ? 'main' : ''}" href="/api/jobs/${s.id}/files/${f}?download=1">↓ ${fileLabels[f] || f}</a>`).join('');
  if (main && $('.srt', d).dataset.file !== main + s.mtime) {
    $('.srt', d).dataset.file = main + s.mtime;
    $('.srtTitle', d).textContent = `字幕预览 · ${main}`;
    fetch(`/api/jobs/${s.id}/files/${main}`).then((r) => r.text()).then((txt) => { $('.srt', d).textContent = txt; });
  }
  if (s.glossary && !s.running && $('.glossAuto', d).dataset.m !== String(s.mtime)) {
    $('.glossAuto', d).dataset.m = String(s.mtime);
    loadGlossary(s.id, true);
  }
}

function appendLog(line) {
  const pre = $('#detail .log'); if (!pre) return;
  const cls = /SUCCESS/.test(line) ? 'ok' : /ERROR|Traceback|failed/.test(line) ? 'err' : line.startsWith('$ ') ? 'cmd' : '';
  const atBottom = pre.scrollHeight - pre.scrollTop - pre.clientHeight < 40;
  const span = document.createElement('span');
  span.className = cls; span.textContent = line + '\n';
  pre.appendChild(span);
  while (pre.childNodes.length > 2000) pre.removeChild(pre.firstChild);
  if (atBottom) pre.scrollTop = pre.scrollHeight;
}

function select(id) {
  selected = id;
  [...$('#jobs').children].forEach((li) => li.classList.toggle('sel', li.dataset.id === id));
  if (es) es.close();
  $('#detail').dataset.id = '';
  es = new EventSource(`/api/jobs/${id}/events`);
  es.onmessage = (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.type === 'log') appendLog(msg.line);
    else if (msg.type === 'state') { renderState(msg); refreshJobs(); }
    else if (msg.type === 'end') { es.close(); refreshJobs(); }
  };
  es.onerror = () => { es.close(); };
}

/* ---------- glossary ---------- */
async function loadGlossary(id, autoOnly = false) {
  const g = await api(`/api/jobs/${id}/glossary`);
  const d = $('#detail');
  $('.glossAuto', d).value = g.auto;
  if (!autoOnly) $('.glossUser', d).value = g.user;
}
async function saveGlossary(id, andRerun) {
  const text = $('#detail .glossUser').value;
  try {
    const r = await api(`/api/jobs/${id}/glossary`, { method: 'PUT', body: JSON.stringify({ text }) });
    toast(`词库已保存（${r.lines} 条）`);
    if (andRerun) await rerun(id);
  } catch (e) { toast(e.message, 4000); }
}
async function rerun(id) {
  try {
    await api(`/api/jobs/${id}/rerun`, { method: 'POST' });
    toast('已重跑');
    select(id);
  } catch (e) { toast(e.message, 4000); }
}

/* ---------- boot ---------- */
loadEnv().then(() => loadGlossaries(recallGloss())).then(refreshJobs).then(() => {
  const first = $('#jobs li[data-id]');
  if (first) select(first.dataset.id);
});
setInterval(() => { if (!es || es.readyState === EventSource.CLOSED) refreshJobs(); }, 8000);
