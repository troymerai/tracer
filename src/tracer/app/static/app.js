'use strict';
const $ = id => document.getElementById(id);
const make = (tag, cls, text) => {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
};
const small = () => matchMedia('(max-width:900px)').matches;

async function api(path, options = {}) {
  let response;
  try {
    response = await fetch(path, options);
  } catch {
    throw new Error(info.trial ? '연결이 끊겼습니다. 잠시 뒤에 다시 해 보고, 그래도 안 되면 링크를 보낸 사람에게 알려 주세요.' : 'Tracer가 꺼져 있습니다. 명령 창에서 다시 켜 주세요.');
  }
  const body = await response.json().catch(() => ({}));
  if (response.status >= 500 && !body.detail) {
    throw new Error(info.trial ? '지금은 Tracer에 연결할 수 없습니다. 링크를 보낸 사람에게 알려 주세요.' : 'Tracer에서 문제가 생겼습니다. 명령 창에 나온 내용을 알려 주세요.');
  }
  if (!response.ok) {
    const error = new Error(typeof body.detail === 'string' ? body.detail : '입력한 내용을 확인해 주세요.');
    error.status = response.status;
    throw error;
  }
  return body;
}
const post = (path, body) => api(path, {
  method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
});

let info = { companies: [], models: [] }; // 체험판이면 trial에 끝나는 날과 예시 초안이 있다
let tab = 'draft';
let stage = 'start'; // start, run, review
let job = null;
let result = null;
let cur = 0; // 보고 있는 문장. -1이면 마침이거나, 아직 확인할 문장이 나오지 않음
let editing = false;
const shown = { draft: null, ask: null }; // 탭마다 오른쪽에 띄운 근거

/* ---------- 공시 원문 ---------- */
let viewTurn = 0;
async function openSource(source, index) {
  const doc = source.spans[0].split('#')[0];
  const query = index === undefined ? `span=${encodeURIComponent(source.spans[0])}` : `index=${index}`;
  const turn = ++viewTurn;
  let part;
  try {
    part = await api(`/api/filings/${doc}/section?${query}`);
  } catch (error) {
    if (turn === viewTurn) emptyView(error.message);
    return;
  }
  if (turn !== viewTurn) return;
  $('where').textContent = `${part.report}, ${part.date} 접수`;
  $('file').innerHTML = part.html; // 서버가 글자만 골라 만든 HTML이다
  for (const table of $('file').querySelectorAll('table')) {
    const wrap = make('div', 'tw');
    table.replaceWith(wrap);
    wrap.append(table);
  }
  for (const cell of $('file').querySelectorAll('td')) {
    cell.classList.toggle('long', !/^[\s\d,.()%△▲\-−]*$/.test(cell.textContent));
  }
  for (const id of source.spans) {
    const spot = document.getElementById(id);
    for (const e of spot?.tagName === 'TABLE' ? hitRows(spot, source.words) : [spot]) e?.classList.add('hit');
  }
  $('prev').disabled = part.index === 0;
  $('next').disabled = part.index === part.count - 1;
  $('prev').onclick = () => openSource(source, part.index - 1);
  $('next').onclick = () => openSource(source, part.index + 1);
  $('dart').href = `https://dart.fss.or.kr/dsaf001/main.do?rcpNo=${doc.slice(0, 14)}`;
  for (const id of ['prev', 'next', 'dart']) $(id).hidden = false;
  const view = $('view');
  const hit = view.querySelector('.hit');
  view.scrollTop = 0;
  if (hit) {
    const wrap = hit.closest('.tw');
    if (wrap && hit.tagName === 'TD') wrap.scrollLeft = hit.offsetLeft + hit.offsetWidth - wrap.clientWidth + 8;
    const top = hit.getBoundingClientRect().top - view.getBoundingClientRect().top;
    view.scrollTop = Math.max(0, top - view.clientHeight * .3);
  }
}
// 표 전체가 근거일 때는 주장에 나온 낱말이 몰려 있는 줄만 칠한다. 여러 줄에 흔한 낱말은 덜 친다.
function hitRows(table, words) {
  const rows = [...table.rows].map(row => {
    const text = row.textContent.toLowerCase();
    return { row, text, numbers: new Set((text.match(/\d[\d,]*(?:\.\d+)?/g) ?? []).map(n => n.replace(/^0+/, ''))) };
  });
  const score = new Map(rows.map(r => [r, 0]));
  for (const word of words) {
    const found = rows.filter(r => (/^\d/.test(word) ? r.numbers.has(word) : r.text.includes(word)));
    for (const r of found) score.set(r, score.get(r) + 1 / found.length);
  }
  const best = Math.max(0, ...score.values());
  if (!best) return [table];
  return rows.filter(r => score.get(r) >= best * .6).map(r => r.row);
}
function emptyView(message) {
  viewTurn++;
  $('where').textContent = '공시 원문';
  $('file').replaceChildren(make('p', 'none', message));
  for (const id of ['prev', 'next', 'dart']) $(id).hidden = true;
}
function show(source) {
  shown[tab] = source;
  if (source) openSource(source);
  else if (tab === 'ask') emptyView('답을 받으면 근거가 여기에 열립니다.');
  else emptyView(cur < 0 ? '문장을 누르면 근거가 여기에 열립니다.' : '이 문장에는 보여 드릴 원문이 없습니다.');
}
function sourceButton(source) {
  const button = make('button', 'src', `원문: ${source.label}, ${source.date} 접수`);
  button.type = 'button';
  if (source === shown[tab]) button.classList.add('now');
  button.onclick = () => {
    document.querySelectorAll('.src.now').forEach(b => b.classList.remove('now'));
    button.classList.add('now');
    show(source);
    if (small()) $('right').scrollIntoView();
  };
  return button;
}

/* ---------- 초안 넣기 ---------- */
function fail(message) {
  $('err').textContent = message;
  $('err').hidden = !message;
}
async function takeFile(file) {
  if (!file) return;
  fail('');
  queued = false;
  drawCompany();
  if (!/\.(docx|hwpx?|pdf|txt)$/i.test(file.name)) {
    return fail(`${file.name}: 읽을 수 없는 형식입니다. docx, hwp, hwpx, pdf, txt 파일을 골라 주세요.`);
  }
  if (file.size > 10 * 1024 * 1024) return fail('파일이 10MB를 넘습니다.');
  $('fi').textContent = `${file.name}을 읽는 중입니다. 사진으로 붙은 표가 있으면 조금 더 걸립니다`;
  $('pickf').disabled = true;
  try {
    const { text, ...rest } = await api('/api/drafts/extract', {
      method: 'POST',
      headers: { 'Content-Type': 'application/octet-stream', 'X-File-Name': encodeURIComponent(file.name) },
      body: file,
    });
    $('txt').value = text;
    parts = rest;
    drawParts();
    byHand = false;
    findCompany();
    $('fn').textContent = file.name;
    $('fi').textContent = '아래에서 꺼낸 글을 확인하고, 깨진 곳이 있으면 고쳐 주세요';
    $('txt-label').textContent = '파일에서 꺼낸 글';
    $('pickf').textContent = '다른 파일';
  } catch (error) {
    $('fi').textContent = KINDS;
    fail(`${file.name}: ${error.message}`);
  } finally {
    $('pickf').disabled = false;
  }
}
const KINDS = 'PDF, Word(docx), 한글(hwp, hwpx), 텍스트(txt). 표와 그래프가 있으면 PDF로 저장해서 올려 주세요';
const NOTHING = { notes: [], tables: [], charts: [] };
let parts = NOTHING; // 파일에서 읽은 표와 그래프. 대조를 시작할 때 글과 함께 보낸다
function drawParts() {
  const box = [];
  const { tables, charts, notes } = parts;
  const found = [tables.length && `표 ${tables.length}개`, charts.length && `그래프 ${charts.length}개`].filter(Boolean);
  if (found.length) {
    box.push(make('p', '', `${found.join(', ')}를 함께 읽었습니다. 위의 글에서 "[표 1]" 같은 줄을 지우면 그 표는 대조하지 않습니다.`));
  }
  for (const note of notes) box.push(make('p', 'note', note));
  tables.forEach((table, i) => { if (table.photo) box.push(photoBox(table, i)); });
  $('parts').replaceChildren(...box);
  $('parts').hidden = !box.length;
}
// 사진에서 읽은 표. 잘못 읽었을 수 있어 사람이 사진과 견준 뒤에만 대조한다.
function photoBox(table, i) {
  const box = make('div', 'photo');
  box.append(make('b', '', `표 ${i + 1}. ${table.title}`), make('p', '', '사진에서 읽은 표입니다. 숫자를 견주어 보고 틀린 칸은 눌러서 고쳐 주세요.'));
  const picture = make('img');
  picture.src = table.photo;
  picture.alt = '초안에 붙은 사진';
  const wrap = make('div', 'tw'), grid = make('table');
  const cell = (tag, text, save) => {
    const c = make(tag, '', text);
    if (save) {
      c.contentEditable = 'plaintext-only';
      c.oninput = () => { save(c.textContent.trim()); check.checked = table.confirmed = false; };
    }
    return c;
  };
  const head = make('tr');
  head.append(cell('th', table.unit), ...table.head.map((h, k) => cell('th', h, text => { table.head[k] = text; })));
  grid.append(head, ...table.rows.map(row => {
    const line = make('tr');
    line.append(cell('th', row.label, text => { row.label = text; }), ...row.cells.map((t, k) => cell('td', t, text => { row.cells[k] = text; })));
    return line;
  }));
  wrap.append(grid);
  const label = make('label', 'check'), check = make('input');
  check.type = 'checkbox';
  check.checked = table.confirmed = Boolean(table.confirmed);
  check.onchange = () => { table.confirmed = check.checked; };
  label.append(check, ' 사진과 같습니다. 이 표도 대조합니다');
  box.append(picture, wrap, label);
  return box;
}
function resetStart() {
  $('txt').value = '';
  byHand = queued = false;
  fail('');
  findCompany();
  parts = NOTHING;
  drawParts();
  $('fn').textContent = '파일을 여기에 끌어다 놓으세요';
  $('fi').textContent = KINDS;
  $('txt-label').textContent = '또는 초안 붙여넣기';
  $('pickf').textContent = '파일 고르기';
}
let starting = false;
async function run() {
  if (starting) return;
  starting = true;
  drawCompany();
  try {
    await start();
  } finally {
    starting = false;
    drawCompany();
  }
}
async function start() {
  fail('');
  if (!$('txt').value.trim()) return fail('초안을 올리거나 붙여넣어 주세요.');
  if (!$('day').value) return fail('초안 작성일을 골라 주세요.');
  if (typing) findCompany();
  await looking;
  if (asking()) return fail('어느 회사의 초안인지 골라 주세요.');
  if (!company) return fail('회사를 먼저 골라 주세요.');
  if (!usable()) {
    if (!coming()) return fail(info.trial ? '체험판에서 지원하는 회사를 골라 주세요.' : '공시를 받지 못했습니다. 위의 내용을 확인해 주세요.');
    queued = true; // 공시를 다 받으면 이어서 대조한다
    return;
  }
  let begun;
  try {
    begun = await post('/api/verifications', {
      company: company.code, as_of: $('day').value, model: $('model').value, text: $('txt').value,
      tables: parts.tables.map(t => ({ ...t, photo: t.photo ? '사진' : '' })), charts: parts.charts,
    });
  } catch (error) {
    return fail(error.message);
  }
  job = begun.id;
  draftId = begun.saved ? begun.id : '';
  result = null;
  stage = 'run';
  progress({ step: '공시를 읽는 중입니다', done: 0, total: 1 });
  draw();
  loadList();
  watch(job);
}
function progress(state) {
  const left = state.left ? `, ${state.left}` : '';
  $('going').textContent = `대조하는 중 (${state.done ?? 0}/${state.total ?? 0})${left}`;
  $('wt').textContent = `${state.step}${state.done ? ` (${state.done}/${state.total})` : ''}${left}`;
  if (state.done) {
    $('pg').max = state.total;
    $('pg').value = state.done;
  } else {
    $('pg').removeAttribute('value');
  }
}
async function watch(id) {
  let seen = -1; // 받아 간 문장 수. 아직 받은 것이 없으면 -1
  while (job === id) {
    let state;
    try {
      state = await api(`/api/jobs/${id}?seen=${seen}`);
    } catch (error) {
      state = { error: error.message };
    }
    if (job !== id) return;
    progress(state);
    if (state.saved === false && draftId && result) result.unsaved = true;
    if (state.part) {
      seen = state.part.seen;
      take(state.part);
    }
    if (state.result || state.error) return end(state.result ?? {}, state.error);
    await new Promise(done => setTimeout(done, 300));
  }
}
// 끝난 문장부터 보여 준다. 나머지는 대조하는 동안에도 앞의 것을 고칠 수 있다.
function take({ pieces, changed = {} }) {
  const waited = result?.pieces[cur]?.waiting;
  const merge = (piece, i) => ({ ...piece, ...kept(result?.pieces[i] ?? {}) });
  if (!result) {
    cur = -1;
    resetStart(); // 이제 초안은 결과에 들어 있다
  }
  if (pieces) result = { ...result, pieces: pieces.map(merge) };
  for (const [i, piece] of Object.entries(changed)) result.pieces[i] = merge(piece, i);
  stage = 'review';
  const next = cur < 0 ? nextOne() : undefined;
  if (next !== undefined) pick(next);
  else if (waited && !result.pieces[cur].waiting) pick(cur); // 기다리며 보고 있던 문장이 끝났다
  else if (pieces) draw();
  else redraw();
}
// 다 대조했거나, 그만두었거나, 하다가 멈췄다. 나온 결과가 있으면 남겨 둔다.
function end(rest, problem = '') {
  forget();
  if (stage !== 'review') {
    // 나온 결과가 없고 초안은 화면에 그대로 있다. 다시 누르면 새로 기록한다
    if (draftId) api(`/api/history/${draftId}`, { method: 'DELETE' }).catch(() => {}).then(loadList);
    draftId = '';
    stage = 'start';
    draw();
    return fail(problem);
  }
  loadList();
  Object.assign(result, { ...rest, problem, pieces: rest.pieces?.map((p, i) => ({ ...p, ...kept(result.pieces[i]) })) ?? result.pieces });
  if (cur < 0) finish();
  else redraw();
}
const kept = ({ done, edited, open }) => ({ ...(done && { done, edited }), ...(open !== undefined && { open }) });
function forget() {
  if (job) fetch(`/api/jobs/${job}`, { method: 'DELETE', keepalive: true }).catch(() => {});
  job = null;
}

// 보던 초안을 접는다. 기록에 남기고 있으면 대조는 뒤에서 계속한다.
function leaveDraft() {
  if (!draftId) forget();
  if (stage === 'run') resetStart();
  job = result = null;
  draftId = '';
  stage = 'start';
  cur = 0;
  editing = false;
  shown.draft = null;
}

/* ---------- 문장 고치기 ---------- */
const isSentence = piece => piece.number !== undefined;
const toCheck = () => result.pieces.flatMap((p, i) => (p.check ? [i] : []));
const order = i => toCheck().indexOf(i) + 1;
const nextOne = () => {
  const left = toCheck().filter(i => !result.pieces[i].done);
  return left.find(i => i > cur) ?? left[0];
};
const now = piece => (piece.done === 'del' ? '' : piece.edited ?? piece.text);
const withSource = text => text.replace(/([.!?]?)(\s*)$/, '(회사 설명)$1$2');
const CALM = ['공시와 일치', '의견', '확인 대상 아님'];
const DONE = { fix: '고쳤습니다', source: '출처를 달았습니다', edit: '고쳤습니다', del: '문장을 뺐습니다', keep: '그대로 두었습니다', seen: '확인했습니다' };

function sentence(i) {
  const piece = result.pieces[i];
  const box = make('span', `s${i === cur ? ' on' : ''}${piece.waiting ? ' wait' : ''}`);
  box.role = 'button';
  box.tabIndex = 0;
  box.dataset.i = i;
  if (piece.done === 'del') {
    box.append(make('del', '', piece.text));
  } else if (piece.edited !== undefined) {
    // 바뀐 곳만 빨갛게 보이도록 앞뒤의 같은 글자는 그대로 둔다.
    const split = text => text.match(/\d[\d,.]*\d|[\s\S]/gu) ?? []; // 숫자는 쪼개지 않는다
    const a = split(piece.text), b = split(piece.edited);
    let head = 0, tail = 0;
    while (head < a.length && a[head] === b[head]) head++;
    while (tail < Math.min(a.length, b.length) - head && a.at(-1 - tail) === b.at(-1 - tail)) tail++;
    const cut = a.slice(head, a.length - tail).join(''), add = b.slice(head, b.length - tail).join('');
    box.append(a.slice(0, head).join(''));
    if (cut) box.append(make('del', '', cut), ' ');
    if (add) box.append(make('ins', '', add));
    box.append(a.slice(a.length - tail).join(''));
  } else {
    for (const part of piece.parts) box.append(part.wrong && !piece.done ? make('u', '', part.text) : part.text);
  }
  if (piece.check) box.append(make('sup', '', order(i)));
  return box;
}
function claimBox(claim) {
  const box = make('div', 'claim');
  const calm = CALM.includes(claim.verdict);
  box.append(make('p', `k${calm ? ' calm' : ''}`, claim.verdict), make('p', 'h', claim.headline));
  if (claim.draft && !calm) {
    const list = make('dl');
    list.append(make('dt', '', '초안'), make('dd', '', claim.draft));
    if (claim.filing) list.append(make('dt', '', '공시'), make('dd', '', claim.filing));
    box.append(list);
  }
  if (claim.reason) box.append(make('p', '', claim.reason));
  if (claim.formula) box.append(make('p', 'c', claim.formula));
  for (const note of claim.notes) box.append(make('p', 'c', note));
  for (const source of claim.sources) box.append(sourceButton(source));
  if (claim.places.length) box.append(make('p', 'c', '직접 확인할 곳'), ...claim.places.map(sourceButton));
  return box;
}

/* ---------- 표와 그래프 ---------- */
const TONE = { 다름: 'bad', '확실하지 않음': 'maybe', 같음: 'same' };
function partTable(rows, corner, headCells) {
  const wrap = make('div', 'tw'), table = make('table'), first = make('tr');
  first.append(make('th', '', corner), ...headCells.map(h => make('th', '', h)));
  table.append(first, ...rows);
  wrap.append(table);
  return wrap;
}
function partBox(i) {
  const piece = result.pieces[i];
  const box = make('details', `part${i === cur ? ' on' : ''}`);
  box.open = piece.open ?? piece.check;
  box.ontoggle = () => { piece.open = box.open; };
  const title = make('summary', '', `${piece.title} (${piece.page}쪽)`);
  if (piece.check) {
    title.append(make('sup', '', order(i)));
  }
  box.append(title);
  if (piece.kind === 'table') {
    let group = '';
    const rows = piece.rows.flatMap(row => {
      const line = make('tr'), out = [];
      if (row.group && row.group !== group) {
        const name = make('th', 'group', row.group), above = make('tr');
        name.colSpan = piece.head.length + 1;
        above.append(name);
        out.push(above);
      }
      group = row.group;
      const label = make('th', '', row.label);
      label.style.paddingLeft = `${6 + 12 * Math.max(0, row.level)}px`;
      line.append(label, ...row.cells.map(c => {
        const cell = make('td', TONE[c.status] ?? '', c.text);
        if (i === cur && c.claim === picked && piece.check) cell.classList.add('now');
        if (c.claim !== null) {
          cell.role = 'button';
          cell.tabIndex = 0;
          cell.dataset.i = i;
          cell.dataset.claim = c.claim;
          cell.title = c.status;
        }
        return cell;
      }));
      return [...out, line];
    });
    box.append(partTable(rows, piece.unit, piece.head));
    if (piece.counts.length) box.append(make('p', 'c', piece.counts.map(c => `${c.name} ${c.count}`).join(', ')));
  } else {
    const facts = [
      piece.units.length && `단위: ${piece.units.join(', ')}`, piece.scales.length && `축: ${piece.scales.join(', ')}`,
      piece.legend.length && `범례: ${piece.legend.join(', ')}`,
    ].filter(Boolean);
    for (const fact of facts) box.append(make('p', 'c', fact));
    if (piece.series.length) {
      const rows = piece.series.map((s, k) => {
        const line = make('tr');
        line.append(make('th', '', s.name || `${k + 1}번째 값`), ...s.values.map(v => make('td', '', v === null ? '' : `약 ${v.toLocaleString()}`)));
        return line;
      });
      box.append(partTable(rows, '', piece.ticks));
    }
  }
  for (const note of piece.notes) box.append(make('p', 'c', note));
  return box;
}
function card() {
  const box = make('div', 'fix');
  box.id = 'card';
  const row = make('div', 'row');
  const button = (label, action, main) => {
    const b = make('button', main ? 'go' : 'btn', label);
    b.type = 'button';
    b.onclick = action;
    row.append(b);
  };
  if (cur < 0 && job) {
    const left = result.pieces.filter(p => p.waiting).length;
    box.classList.add('calm');
    box.append(make('p', 'h', toCheck().length ? '지금까지 나온 곳은 모두 확인했습니다' : '대조가 끝난 문장부터 보여 드립니다'));
    box.append(make('p', '', `아직 ${left}문장을 대조하고 있습니다. 확인할 곳이 나오면 여기에 열립니다.`));
    return box;
  }
  if (cur < 0) {
    const checked = toCheck().map(i => result.pieces[i]);
    const all = checked.filter(isSentence), tables = checked.length - all.length;
    const kept = all.filter(p => p.done === 'keep').length;
    box.classList.add('calm');
    const nothing = result.pieces.every(p => !isSentence(p) || p.waiting) && result.pieces.some(p => p.waiting);
    box.append(make('p', 'h', nothing ? '대조하지 못한 초안입니다' : all.length ? '문장을 모두 확인했습니다' : '고칠 문장이 없습니다'));
    if (tables) box.append(make('p', '', `숫자가 다르거나 확실하지 않은 표와 그래프 ${tables}개를 확인했습니다`));
    const aside = result.pieces.filter(p => p.claims?.some(c => c.verdict === '확인 대상 아님')).length;
    if (aside) box.append(make('p', '', `전망, 주가, 투자의견을 말한 문장 ${aside}개는 공시로 확인할 수 없어 대조하지 않았습니다`));
    if (all.length) box.append(make('p', '', `고친 문장 ${all.length - kept}개, 그대로 둔 문장 ${kept}개`));
    const skipped = result.pieces.filter(p => p.waiting).length;
    if (skipped) box.append(make('p', '', `${(result.problem || '대조를 그만두었습니다').replace(/\.$/, '')}. ${skipped}문장은 대조하지 않았습니다`));
    const cost = result.cost ? `, 약 $${result.cost}` : '';
    if (result.as_of) box.append(make('p', 'c', `초안 작성일 ${result.as_of.replaceAll('-', '.')}`));
    if (result.model) box.append(make('p', 'c', `${result.model}, 호출 ${result.calls}번${cost}`));
    if (result.notice) box.append(make('p', 'c', result.notice));
    if (keeping && !draftId) box.append(make('p', 'c', '이 결과는 이전 기록에 남지 않았습니다'));
    else if (keeping && result.unsaved) box.append(make('p', 'c', '이 결과와 고친 것 가운데 이전 기록에 남지 않은 것이 있습니다'));
    button('고친 초안 복사', async event => {
      const target = event.currentTarget;
      try {
        await navigator.clipboard.writeText(result.pieces.map(p => (isSentence(p) ? now(p) : p.text)).join(''));
        target.textContent = '복사했습니다';
      } catch {
        target.textContent = '복사하지 못했습니다';
      }
    }, true);
    button('새 초안 대조', () => { leaveDraft(); draw(); });
    box.append(row);
    return box;
  }
  const piece = result.pieces[cur];
  const next = nextOne();
  const move = () => (next === undefined
    ? button('확인 마치기', finish, true)
    : button('다음 문장 보기', () => pick(nextOne()), true));
  const set = (done, edited) => {
    piece.done = done;
    piece.edited = edited;
    editing = false;
    remember(cur);
    drawNote();
    $('card').querySelector('.go').focus({ preventScroll: true });
  };
  if (editing) {
    box.append(make('p', 'h', '직접 고치기'));
    const area = make('textarea');
    area.setAttribute('aria-label', '고친 문장');
    area.value = now(piece) || piece.text;
    box.append(area);
    button('이렇게 고치기', () => {
      const text = area.value.trim();
      if (!text) set('del');
      else if (text === piece.text) set('keep');
      else set('edit', text);
    }, true);
    button('취소', () => { editing = false; drawNote(); });
    box.append(row);
    return box;
  }
  if (piece.done) {
    box.classList.add('calm');
    box.append(make('p', 'h', DONE[piece.done]));
    move();
    button('되돌리기', () => { delete piece.done; delete piece.edited; remember(cur); drawNote(); });
    box.append(row);
    return box;
  }
  if (!piece.check) box.classList.add('calm');
  if (piece.waiting && job) {
    box.append(make('p', 'h', '대조하는 중입니다'));
    if (next !== undefined) move();
    box.append(row);
    return box;
  }
  if (!isSentence(piece)) {
    piece.claims.forEach((claim, k) => {
      const one = claimBox(claim);
      if (k === picked) one.classList.add('now');
      box.append(one);
    });
    if (piece.check) button('확인했습니다', () => { set('seen'); }, true);
    else move();
    box.append(row);
    return box;
  }
  if (piece.problem) {
    box.append(make('p', 'k', '대조하지 못함'), make('p', '', piece.problem));
  } else if (piece.waiting) {
    box.append(make('p', 'h', '대조하지 않은 문장입니다'));
  } else if (!piece.claims.length) {
    box.append(make('p', 'h', '대조할 내용이 없는 문장입니다'));
  }
  for (const claim of piece.claims) box.append(claimBox(claim));
  if (piece.unchecked.length) box.append(make('p', 'c', `대조하지 않은 숫자: ${piece.unchecked.join(', ')}`));
  if (piece.check) {
    const missing = piece.claims.some(c => ['공시에 근거 없음', '공시로 확인할 수 없음'].includes(c.verdict));
    if (piece.fixed) button('공시 값으로 고치기', () => set('fix', piece.fixed), true);
    if (missing) button('"회사 설명"이라고 출처 달기', () => set('source', withSource(piece.text)), !piece.fixed);
    button('직접 고치기', () => { editing = true; drawNote(); $('card').querySelector('textarea').focus(); }, !piece.fixed && !missing);
    button('문장 빼기', () => set('del'));
    button('그대로 두기', () => set('keep'));
  } else {
    move();
    button('직접 고치기', () => { editing = true; drawNote(); $('card').querySelector('textarea').focus(); });
  }
  box.append(row);
  return box;
}
// 고친 것을 기록에 남긴다. 고친 차례대로 보낸다.
let sending = Promise.resolve();
function remember(i) {
  const id = draftId, mine = result;
  if (!id) return;
  const { done = null, edited = null } = mine.pieces[i];
  sending = sending.then(() => api(`/api/history/${id}/pieces/${i}`, {
    method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ done, edited }),
  })).catch(() => ({ saved: false })).then(({ saved }) => { if (!saved) mine.unsaved = true; });
}
function drawBar() {
  const left = toCheck().filter(i => !result.pieces[i].done).length;
  const skipped = job ? 0 : result.pieces.filter(p => p.waiting).length;
  $('cnt').textContent = left ? `확인할 곳 ${left}개 남음`
    : job ? '확인할 곳을 찾는 중' : skipped ? `대조하지 않은 문장 ${skipped}개` : '모두 확인함';
  $('going').hidden = $('halt').hidden = !job;
  $('nums').replaceChildren(...toCheck().map(i => {
    const b = make('button', `${i === cur ? 'on ' : ''}${result.pieces[i].done ? 'ok' : ''}`, order(i));
    b.setAttribute('aria-label', `${order(i)}번 문장`);
    b.onclick = () => pick(i);
    return b;
  }));
}
function drawNote() {
  drawBar();
  // 초안의 줄마다 문단 하나. 카드는 보고 있는 문장이 든 문단 바로 아래에 놓는다.
  const out = cur < 0 ? [card()] : [];
  let line = make('p'), inside = [];
  const close = () => {
    if (line.childNodes.length) {
      const text = inside.map(i => result.pieces[i].text).join(' ');
      if (inside.length === 1 && text.length <= 40 && !/[.!?다]$/.test(text)) line.className = 'head';
      out.push(line);
      if (inside.includes(cur)) out.push(card());
    }
    line = make('p');
    inside = [];
  };
  result.pieces.forEach((piece, i) => {
    if (isSentence(piece)) {
      inside.push(i);
      return line.append(sentence(i));
    }
    if (piece.kind) {
      close();
      out.push(partBox(i));
      if (i === cur) out.push(card());
      return;
    }
    piece.text.split('\n').forEach((text, k) => {
      if (k) close();
      if (text) line.append(text);
    });
  });
  close();
  $('note').replaceChildren(...out);
}
// 문장이 끝날 때마다 달라진 곳만 바꾼다. 통째로 다시 그리면 누르던 단추와 쓰던 글이 사라진다.
function redraw() {
  if (tab !== 'draft') return;
  drawBar();
  for (const box of $('note').querySelectorAll('.s')) swap(box, sentence(+box.dataset.i));
  if (!editing) swap($('card'), card());
}
function swap(old, fresh) {
  if (old.outerHTML === fresh.outerHTML) return;
  const places = box => [box, ...box.querySelectorAll('button, summary')];
  const held = places(old).indexOf(document.activeElement);
  old.replaceWith(fresh);
  if (held >= 0) places(fresh)[held]?.focus({ preventScroll: true });
}
let picked = 0; // 표에서 누른 칸
function pick(i, claim = 0) {
  cur = i;
  picked = claim;
  editing = false;
  const claims = result.pieces[i].claims;
  const bad = claims.filter(c => !CALM.includes(c.verdict));
  const first = isSentence(result.pieces[i]) ? [...bad, ...claims] : claims.slice(claim);
  shown.draft = first.flatMap(c => [...c.sources, ...c.places])[0] ?? null;
  if (tab !== 'draft') return; // 질문하는 동안에는 골라 두기만 한다
  draw();
  const cell = document.querySelector('.part td.now'), wrap = cell?.closest('.tw');
  if (wrap) {
    wrap.scrollLeft = cell.offsetLeft - wrap.clientWidth / 2;
    wrap.scrollTop = cell.offsetTop - wrap.clientHeight / 2;
  }
  $('card').scrollIntoView({ block: 'nearest' });
}
function finish() {
  const next = nextOne();
  if (next !== undefined) return pick(next); // 그사이 확인할 곳이 더 나왔다
  cur = -1;
  editing = false;
  shown.draft = null;
  if (tab !== 'draft') return;
  draw();
  $('s-note').scrollTop = 0;
}

/* ---------- 질문 ---------- */
const FIRST = ['3분기 영업이익률이 얼마야?', '전환사채는 얼마나 남았어?', '매출은 주로 어디서 나와?'];
let log = [];
let subject = null;
let chatTurn = 0;
const newId = () => crypto.randomUUID().replaceAll('-', '');
let chatId = newId(); // 이 대화의 기록. 첫 질문을 보낼 때 저장된다

function valueTable([head, ...rows]) {
  const table = make('table');
  const line = (cells, tag) => {
    const row = make('tr');
    row.append(...cells.map((text, i) => {
      const cell = make(i ? tag : 'th', '', text);
      cell.scope = tag === 'th' ? 'col' : 'row';
      return cell;
    }));
    return row;
  };
  table.append(line(head, 'th'), ...rows.map(cells => line(cells, 'td')));
  return table;
}
function drawLog() {
  const out = [make('div', 'it')];
  out[0].append(make('p', '', !company ? '위에서 회사를 먼저 골라 주세요.'
    : usable() ? `${company.name} 공시에 대해 물어보세요.` : info.trial ? NOT_IN_TRIAL : '공시를 다 받으면 물어볼 수 있습니다.'));
  for (const entry of log) {
    out.push(make('div', 'me', entry.question));
    const box = make('div', 'it');
    out.push(box);
    if (entry.error) box.append(make('p', '', entry.error));
    else if (!entry.reply) box.append(make('p', '', entry.wait || '공시를 찾는 중입니다'));
    else {
      const { text, detail, formula, tables, sources, unsure } = entry.reply;
      if (unsure) box.append(make('p', 'un', '확실하지 않은 답입니다'));
      box.append(make('p', 'an', text), ...tables.map(valueTable));
      if (formula) box.append(make('p', 'c', formula));
      if (detail) box.append(make('p', '', detail));
      box.append(...sources.map(sourceButton));
      if (keeping && !entry.saved) box.append(make('p', 'c', '이 답은 이전 기록에 남지 않았습니다'));
    }
  }
  const last = log.at(-1);
  if (usable() && (!last || last.reply || last.error)) {
    const box = make('div', 'sg');
    for (const text of last?.reply?.more.length ? last.reply.more : FIRST) {
      const b = make('button', '', text);
      b.onclick = () => say(text);
      box.append(b);
    }
    out.push(box);
  }
  $('log').replaceChildren(...out);
  markNow();
}
const answering = () => log.length > 0 && !log.at(-1).reply && !log.at(-1).error;
async function say(question) {
  if (!usable() || answering()) return;
  const entry = { question, saved: keeping };
  const turn = chatTurn;
  log.push(entry);
  drawLog();
  $('chat').scrollTop = $('chat').scrollHeight;
  const sent = answerTo({
    record: chatId, company: company.code, model: $('model').value, question, previous: subject,
  }, entry, turn);
  setTimeout(loadList, 300); // 질문은 답이 나오기 전에 저장된다
  try {
    const reply = await sent.finally(() => { loadList(); });
    if (turn !== chatTurn) return;
    entry.reply = reply;
    entry.saved = reply.saved;
    subject = reply.subject;
    if (reply.sources.length) {
      shown.ask = reply.sources[0];
      if (tab === 'ask') show(shown.ask);
    }
  } catch (error) {
    if (turn !== chatTurn) return;
    entry.error = error.message;
  }
  drawLog();
  if (tab === 'ask') $('chat').scrollTop = $('chat').scrollHeight;
}
// 체험판은 모델을 내려 두었다가 물으면 켠다. 켜질 때까지 까닭을 보여 주며 다시 묻는다.
async function answerTo(body, entry, turn) {
  for (;;) {
    try {
      return await post('/api/chat', body);
    } catch (error) {
      if (!info.trial || error.status !== 503 || turn !== chatTurn) throw error;
      if (entry.wait !== error.message) {
        entry.wait = error.message;
        drawLog();
      }
      await new Promise(done => setTimeout(done, 2000));
      if (turn !== chatTurn) throw error;
    }
  }
}
function newChat() {
  chatTurn++;
  chatId = newId();
  log = [];
  subject = null;
  shown.ask = null;
  drawLog();
  if (tab === 'ask') show(null);
}

/* ---------- 초안의 회사 찾기 ---------- */
let guess = null; // {found, maybe, problem} 초안에서 찾은 회사나 고를 후보
let looking = null; // 찾는 중이면 그 약속
let byHand = false; // 이 초안의 회사는 사람이 골랐다
let auto = ''; // 자동으로 찾아서 고른 회사
let queued = false; // 공시를 다 받으면 대조를 시작한다
let typing = 0;
let times = {}; // 모델마다, 이 초안을 대조하는 데 걸릴 시간
// 초안의 회사가 정해지지 않았거나, 채팅에서 다른 회사로 바꾸어 두었다.
const asking = () => Boolean(guess && (!guess.found || guess.found.code !== company?.code));

function findCompany() {
  const text = $('txt').value;
  clearTimeout(typing);
  typing = 0;
  if (!text.trim()) {
    guess = looking = null;
    times = {};
    drawModel();
    return drawCompany();
  }
  const answer = post('/api/drafts/company', { text }).catch(error => ({ maybe: [], problem: error.message }));
  answer.then(found => {
    if (text !== $('txt').value) return; // 그사이 초안이 바뀌었다
    times = found.times ?? {};
    drawModel();
  });
  if (byHand) return;
  const mine = looking = answer.then(({ company: found, maybe, problem }) => {
    if (looking !== mine) return; // 그사이 초안이 바뀌었거나 사람이 골랐다
    looking = null;
    guess = { found, maybe, problem };
    if (found && found.code !== company?.code) {
      choose(found);
      auto = found.code;
    } else {
      drawCompany();
    }
  });
}
function pickCompany(picked) {
  byHand = Boolean($('txt').value.trim());
  guess = looking = null;
  fail('');
  choose(picked);
}
function guessState() {
  if (!guess) return [];
  if (!asking()) return [make('p', '', '초안에서 찾은 회사입니다. 다르면 위의 이름을 눌러 바꿔 주세요.')];
  const { found, maybe, problem } = guess;
  const choices = maybe.length ? maybe : [found, company].filter(Boolean);
  const why = problem ? `초안의 회사를 찾지 못했습니다. ${problem}`
    : found ? `초안에서 찾은 회사는 ${found.name}인데 채팅에서 다른 회사를 골랐습니다.`
    : maybe.length ? '초안에서 회사를 하나로 정하지 못했습니다.' : '초안에서 상장사 이름을 찾지 못했습니다.';
  const row = make('div', 'pickone');
  row.append(...choices.map(c => {
    const b = make('button', 'btn sm', `${c.name} (${c.code})`);
    b.type = 'button';
    b.onclick = () => pickCompany(c);
    return b;
  }));
  return [make('p', '', `${why} 어느 회사의 초안인지 ${choices.length ? '골라 주세요. 없으면 위에 이름을 적어 찾으세요.' : '위에서 찾아 주세요.'}`), row];
}

/* ---------- 회사 고르기와 공시 받기 ---------- */
let company = null; // 고른 회사 {code, name, ready, checked, problem}
let fetching = null; // 서버가 알려 준 받기 상태
const isMine = () => fetching && company && fetching.code === company.code;
const usable = () => Boolean(company?.ready && !company.starting && !(isMine() && fetching.running));
// 공시가 오는 중이다. 다 받고 회사 목록을 다시 읽는 잠깐도 여기에 든다.
const coming = () => Boolean(company && (company.starting || company.waits || (isMine() && (fetching.running || fetching.message))));

function picker(id) {
  const input = $(id), list = $(`${id}-list`);
  let found = [], at = -1, turn = 0, timer = 0;
  const fill = () => { input.value = company ? `${company.name} (${company.code})` : ''; };
  const close = () => {
    turn++;
    clearTimeout(timer);
    list.hidden = true;
    input.setAttribute('aria-expanded', 'false');
    input.removeAttribute('aria-activedescendant');
  };
  const mark = next => {
    list.children[at]?.setAttribute('aria-selected', 'false');
    at = next;
    const row = found.length ? list.children[at] : null;
    if (!row) return input.removeAttribute('aria-activedescendant');
    row.setAttribute('aria-selected', 'true');
    row.scrollIntoView({ block: 'nearest' });
    input.setAttribute('aria-activedescendant', row.id);
  };
  const open = (companies, note) => {
    found = companies;
    at = -1;
    list.replaceChildren(...found.map((c, i) => {
      const row = make('div');
      row.role = 'option';
      row.id = `${id}-${i}`;
      row.setAttribute('aria-selected', 'false');
      row.append(make('b', '', c.name), make('span', '', c.code));
      if (!info.trial) row.append(make('i', '', c.ready ? '받아 둠' : c.old ? '예전 회사일 수 있음' : ''));
      row.onmousedown = event => event.preventDefault(); // 누르는 동안 목록이 닫히지 않게 한다
      row.onclick = () => take(c);
      return row;
    }));
    if (note) list.append(make('p', '', note));
    list.hidden = !list.childNodes.length;
    input.setAttribute('aria-expanded', String(!list.hidden));
  };
  const take = c => {
    close();
    if (id === 'company') pickCompany(c);
    else choose(c);
    fill();
    input.select(); // 바로 다른 이름을 치면 바뀌게 한다
  };
  const mine = () => open(info.companies.map(c => ({ ...c, ready: true })), info.trial ? '' : '다른 회사는 이름이나 종목코드로 찾으세요.');
  const look = async () => {
    const query = input.value.replace(/[ㄱ-ㅎㅏ-ㅣ]+$/, '').trim(); // 아직 덜 친 글자
    const now = ++turn;
    if (!query) return mine();
    const slow = setTimeout(() => { if (now === turn) open([], '찾는 중입니다.'); }, 400);
    try {
      const companies = await api(`/api/companies?q=${encodeURIComponent(query)}`);
      if (now !== turn) return;
      open(companies, companies.length ? '' : info.trial ? '체험판에 없는 회사입니다. 이 칸을 비우면 쓸 수 있는 회사가 모두 나옵니다.' : '찾는 상장사가 없습니다. 종목코드 6자리로도 찾아보세요.');
      if (companies.length) mark(0);
    } catch (error) {
      if (now === turn) open([], error.message);
    } finally {
      clearTimeout(slow);
    }
  };
  input.onfocus = mine;
  input.onclick = () => {
    if (company && input.value.endsWith(`(${company.code})`)) input.select();
    if (list.hidden) mine();
  };
  input.onblur = () => { close(); fill(); };
  input.oninput = () => { clearTimeout(timer); timer = setTimeout(look, 200); };
  input.onkeydown = event => {
    if (event.isComposing) return;
    if (event.key === 'Escape') return close();
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      if (list.hidden) return mine();
      if (found.length) mark((at + (event.key === 'ArrowDown' ? 1 : at < 0 ? 0 : -1) + found.length) % found.length);
    } else if (event.key === 'Enter') {
      event.preventDefault();
      if (!list.hidden && found[at]) take(found[at]);
    }
  };
}
function choose(picked, download = true) {
  const known = info.companies.find(c => c.code === picked.code);
  if (company?.code !== picked.code) {
    // 자동으로 찾은 회사를 처음 받던 중에 다른 회사로 바꾸었다. 받던 것은 남아 있어 나중에 이어서 받는다.
    if (isMine() && fetching.running && fetching.first && company.code === auto) api('/api/fetch', { method: 'DELETE' }).catch(() => {});
    company = { code: picked.code, name: picked.name, ready: Boolean(known), checked: known?.checked };
    localStorage.setItem('company', picked.code);
    newChat();
    if (known) post(`/api/companies/${picked.code}/open`).catch(() => {}); // 누르기 전에 공시를 읽어 두게 한다
  }
  // 오늘 이미 확인한 회사는 다시 묻지 않는다. 버튼으로는 언제든 확인할 수 있다.
  const today = new Date().toLocaleDateString('sv');
  if (info.trial || !download || (company.ready && company.checked?.slice(0, 10) === today)) drawCompany();
  else fetchCompany();
}
async function fetchCompany() {
  const wanted = company;
  delete wanted.problem;
  wanted.waits = false;
  wanted.starting = true;
  drawCompany();
  try {
    fetching = await api(`/api/companies/${wanted.code}/fetch`, { method: 'POST' });
  } catch (error) {
    const other = error.status === 409 && await api('/api/fetch').catch(() => null);
    if (other) {
      fetching = { ...other, running: true }; // 앞 회사를 다 받으면 이어서 받는다
      wanted.waits = true;
    } else {
      wanted.problem = error.message;
    }
  }
  wanted.starting = false;
  drawCompany();
  if (fetching?.running) watchFetch();
}
let watching = false;
async function watchFetch() {
  if (watching) return;
  watching = true;
  while (fetching?.running) {
    await new Promise(done => setTimeout(done, 700));
    try {
      fetching = await api('/api/fetch');
    } catch (error) {
      fetching = { ...fetching, running: false, error: error.message, can_retry: true };
    }
    drawCompany();
  }
  watching = false;
  if (company?.waits) fetchCompany();
  if (!fetching.message) return;
  try {
    info.companies = (await api('/api/start')).companies;
  } catch (error) {
    if (company) company.problem = error.message;
    return drawCompany();
  }
  const known = info.companies.find(c => c.code === company?.code);
  if (known) Object.assign(company, { ready: true, checked: known.checked });
  drawCompany();
}
function companyState() {
  const box = [];
  const button = (label, action) => {
    const b = make('button', 'btn sm', label);
    b.type = 'button';
    b.onclick = action;
    return b;
  };
  if (info.trial) return company.ready ? [] : [make('p', 'bad', NOT_IN_TRIAL)];
  const again = label => button(label, fetchCompany);
  if (company.waits) {
    box.push(make('b', '', `${fetching.name} 공시를 먼저 받고 있습니다. 끝나면 ${company.name} 공시를 이어서 받습니다.`), make('progress'));
    if (company.ready) box.push(make('p', '', OLD_ONES));
    return box;
  }
  const state = isMine() ? fetching : null;
  if (state?.running) {
    const bar = make('progress');
    if (state.total) {
      bar.max = state.total;
      bar.value = state.done;
    }
    box.push(make('b', '', state.total ? `${state.step} (${state.done}/${state.total})` : state.step), bar);
    if (state.first) box.push(make('p', '', FIRST_TIME));
    box.push(button('그만두기', async () => {
      await api('/api/fetch', { method: 'DELETE' }).catch(() => {});
    }));
    return box;
  }
  const problem = company.problem || state?.error;
  if (problem) {
    box.push(make('p', 'bad', problem));
    if (company.ready) box.push(make('p', '', OLD_ONES));
    if (company.problem || state.can_retry) box.push(again(company.ready || company.problem ? '다시 시도' : '이어서 받기'));
    return box;
  }
  if (!company.ready) {
    if (!company.starting) box.push(make('p', '', NO_FILINGS), again('공시 받기'));
    return box;
  }
  const at = company.checked ? `${company.checked.slice(0, 16).replace('T', ' ').replaceAll('-', '.')}에 확인했습니다.` : '';
  box.push(make('p', '', [state?.message, at].filter(Boolean).join(' ')));
  for (const note of state?.notes ?? []) box.push(make('p', '', note));
  box.push(again('새 공시 확인'));
  return box;
}
const NOT_IN_TRIAL = '체험판에서는 지원하지 않는 회사입니다. 위의 회사 칸을 눌러 목록에 있는 회사를 골라 주세요.';
const OLD_ONES = '예전에 받아 둔 공시로는 지금도 대조하고 물어볼 수 있습니다.';
const NO_FILINGS = '이 회사의 공시가 이 PC에 없습니다. 이어서 묻거나 원문을 보려면 먼저 받아 주세요.';
const FIRST_TIME = '처음 보는 회사라 최근 3년 공시를 모두 받습니다. 보통 10~20초 걸립니다. Tracer를 켜 둔 명령 창만 닫지 않으면 브라우저를 닫아도 계속 받습니다.';
function drawCompany() {
  for (const id of ['company', 'chat-company']) {
    const box = $(`${id}-state`);
    const known = company && !(id === 'company' && asking());
    box.replaceChildren(...(known ? companyState() : []));
    box.hidden = !box.childNodes.length;
    if (document.activeElement !== $(id)) $(id).value = known ? `${company.name} (${company.code})` : '';
  }
  $('guess').replaceChildren(...guessState());
  $('guess').hidden = !guess;
  const off = !usable();
  if ($('msg').disabled !== off) drawLog();
  $('send').disabled = $('msg').disabled = off;
  if (queued && (asking() || company.problem || (isMine() && !company.starting && fetching.error))) {
    queued = false;
    fail(company.ready ? '새 공시를 확인하지 못했습니다. 예전에 받아 둔 공시로 대조하려면 다시 눌러 주세요.' : '공시를 다 받지 못해 대조를 시작하지 않았습니다.');
  }
  $('run').disabled = queued || starting;
  $('run').textContent = queued ? '공시를 다 받으면 바로 대조합니다' : '공시와 대조하기';
  if (queued && !off && !starting) {
    queued = false;
    run();
  }
}
function resumeCompany() {
  fetching = info.fetch;
  const code = fetching?.running ? fetching.code : localStorage.getItem('company');
  const known = info.companies.find(c => c.code === code);
  if (fetching?.running && !known) {
    company = { code, name: fetching.name, ready: false };
    watchFetch();
  } else if (known) {
    choose(known);
  }
  drawCompany();
}

/* ---------- 이전 기록 ---------- */
const MORE = 100;
let records = [];
let keeping = true; // 기록 저장이 켜져 있는지
let draftId = ''; // 보고 있는 초안의 기록. 저장하지 않으면 비어 있다
let listSize = MORE, listTurn = 0, listTimer = 0, listSeen = '';
let naming = false; // 이름을 바꾸는 중이면 목록을 다시 그리지 않는다
let openTurn = 0;
const current = () => (info.trial ? '' : tab === 'draft' ? draftId : log.length ? chatId : '');

async function loadList() {
  clearTimeout(listTimer);
  if (info.trial) return; // 체험판은 아무것도 남기지 않는다
  const mine = ++listTurn;
  const query = $('find').value.trim();
  let found;
  try {
    found = await api(`/api/history?${new URLSearchParams({ q: query, limit: listSize })}`);
  } catch (error) {
    if (mine !== listTurn) return;
    listSeen = '';
    return $('records').replaceChildren(make('p', '', error.message));
  }
  if (mine !== listTurn) return;
  ({ records, on: keeping } = found);
  $('saving').textContent = `기록 저장: ${keeping ? '켜짐' : '꺼짐'}`;
  $('saving').setAttribute('aria-checked', keeping);
  $('saving-note').textContent = keeping ? '' : '지금부터 묻고 대조하는 것은 남지 않습니다. 이미 있는 기록은 그대로입니다.';
  if (records.some(one => one.busy)) listTimer = setTimeout(loadList, 2000);
  const seen = JSON.stringify([found, query, new Date().toDateString()]);
  if (naming || seen === listSeen) return;
  listSeen = seen;
  drawList(found.more, query);
}
function drawList(more, query) {
  const menu = $('records').querySelector('.menu')?.dataset.id;
  const held = document.activeElement.closest('.rec');
  const place = held ? [...held.querySelectorAll('button')].indexOf(document.activeElement) : -1;
  const out = [];
  let group = '';
  for (const one of records) {
    const name = dayGroup(one.used_at);
    if (name !== group) out.push(make('h2', '', group = name));
    out.push(recordRow(one));
  }
  if (!records.length) out.push(make('p', '', query ? '찾는 기록이 없습니다.' : '질문하거나 초안을 대조하면 여기에 남습니다.'));
  if (more) {
    const b = make('button', 'btn sm', '더 보기');
    b.onclick = () => { listSize += MORE; loadList(); };
    out.push(b);
  }
  $('records').replaceChildren(...out);
  if (menu) $('records').querySelector(`[data-id="${menu}"]`)?.classList.add('menu');
  markNow();
  if (held) $('records').querySelector(`[data-id="${held.dataset.id}"]`)?.querySelectorAll('button')[place]?.focus({ preventScroll: true });
}
function dayGroup(at) {
  const midnight = time => new Date(time).setHours(0, 0, 0, 0);
  const days = Math.round((midnight(Date.now()) - midnight(at)) / 86_400_000);
  return days <= 0 ? '오늘' : days <= 7 ? '지난 7일' : days <= 30 ? '지난 30일' : '그 전';
}
function recordRow(one) {
  const row = make('div', 'rec'), open = make('button', 'open'), acts = make('div', 'acts');
  const ask = one.kind === 'ask';
  row.dataset.id = one.id;
  open.title = one.title;
  const doing = one.busy && (ask ? '답하는 중' : '대조하는 중');
  open.append(make('span', '', one.title), make('span', '', [ask ? '질문' : '초안 대조', one.company, doing].filter(Boolean).join(' · ')));
  open.onclick = () => openRecord(one.id, one.kind);
  const rename = make('button', '', '이름 바꾸기'), remove = make('button', '', '지우기');
  rename.onclick = () => renameRow(row, one);
  remove.onclick = async () => {
    const what = ask ? '질문과 답이' : '초안과 대조 결과가';
    if (await sure('이 기록을 지울까요?', `"${one.title}"의 ${what} 이 PC에서 지워집니다. 되돌릴 수 없습니다.`, '지우기')) wipe(one.id);
  };
  acts.append(rename, remove);
  const more = make('button', 'more', '⋯');
  more.setAttribute('aria-label', `${one.title}: 이름 바꾸기, 지우기`);
  more.onclick = () => {
    for (const other of $('records').querySelectorAll('.menu')) if (other !== row) other.classList.remove('menu');
    more.setAttribute('aria-expanded', row.classList.toggle('menu'));
  };
  row.append(open, more, acts);
  return row;
}
function renameRow(row, one) {
  const input = make('input');
  input.value = one.title;
  input.maxLength = 200;
  input.setAttribute('aria-label', '기록 이름');
  naming = true;
  const close = async save => {
    if (!naming) return;
    naming = false;
    listSeen = '';
    const title = input.value.trim();
    if (save && title && title !== one.title) {
      await api(`/api/history/${one.id}`, {
        method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ title }),
      }).catch(() => {});
    }
    loadList();
  };
  input.onblur = () => close(true);
  input.onkeydown = event => {
    if (event.isComposing) return;
    if (event.key === 'Enter') close(true);
    if (event.key === 'Escape') close(false);
  };
  row.classList.remove('menu');
  row.replaceChildren(input);
  input.select();
}
// 기록을 지운다. 번호가 없으면 모두 지운다. 보고 있던 것이면 새로 시작한다.
async function wipe(id) {
  try {
    await api(id ? `/api/history/${id}` : '/api/history', { method: 'DELETE' });
  } catch (error) {
    listSeen = '';
    return $('records').prepend(make('p', '', error.message));
  }
  if (draftId && (!id || id === draftId)) leaveDraft();
  if (log.length && (!id || id === chatId)) newChat();
  draw();
  loadList();
}
// 떠나면 다시 볼 수 없는 작업이 있으면 먼저 묻는다.
async function mayLeave(kind) {
  const lost = kind === 'draft' ? stage !== 'start' && (!draftId || result?.unsaved) : log.some(e => !e.saved && !e.error);
  const why = info.trial ? '체험판은 작업을 저장하지 않습니다.'
    : keeping ? '지금 작업 가운데 이전 기록에 남지 않은 것이 있습니다.' : '기록 저장이 꺼져 있어 지금 작업은 남지 않습니다.';
  return !lost || sure('지금 작업을 닫을까요?', `${why} 닫으면 다시 볼 수 없습니다.`, '닫기');
}
async function startNew() {
  if (!await mayLeave(tab)) return;
  openTurn++;
  if (tab === 'ask') newChat();
  else if (stage === 'start') resetStart();
  else leaveDraft();
  draw();
  if (small()) fold(true);
  (tab === 'ask' ? $('msg') : $('txt')).focus({ preventScroll: true });
}
async function openRecord(id, kind) {
  const mine = ++openTurn;
  const loaded = kind === 'draft' ? id === draftId : log.length && id === chatId;
  if (!loaded) {
    if (kind && !await mayLeave(kind)) return;
    let record;
    try {
      record = await api(`/api/history/${id}`);
    } catch {
      listSeen = '';
      return loadList(); // 다른 창에서 지웠다
    }
    if (mine !== openTurn) return;
    if (record.kind === 'draft') showDraft(record);
    else showChat(record);
  } else {
    go(kind);
  }
  if (small()) fold(true);
}
function showDraft(record) {
  leaveDraft();
  draftId = record.id;
  result = { ...record.about, pieces: record.contents };
  stage = 'review';
  cur = -1;
  if (record.running) watch(job = record.id);
  go('draft');
  finish(); // 확인할 문장이 남아 있으면 그 문장을 연다
}
function showChat(record) {
  const known = info.companies.some(c => c.code === record.code);
  if (company?.code !== record.code) choose({ code: record.code, name: record.company }, known);
  newChat();
  chatId = record.id;
  fillChat(record);
  go('ask');
  $('chat').scrollTop = $('chat').scrollHeight;
  waitAnswer(chatTurn);
}
function fillChat({ contents }) {
  log = contents.map(({ question, reply, waiting }) => ({
    question, reply, saved: true, error: reply || waiting ? '' : '답을 받지 못한 질문입니다. 다시 물어봐 주세요.',
  }));
  const answers = log.flatMap(e => (e.reply ? [e.reply] : []));
  subject = answers.at(-1)?.subject ?? null;
  shown.ask = answers.findLast(a => a.sources.length)?.sources[0] ?? null;
}
// 답을 만드는 동안 다른 기록을 보다가 돌아왔다.
async function waitAnswer(turn) {
  while (turn === chatTurn && answering()) {
    await new Promise(done => setTimeout(done, 1000));
    const record = await api(`/api/history/${chatId}`).catch(() => null);
    if (turn !== chatTurn) return;
    if (record) fillChat(record);
    else log.at(-1).error = '답을 받지 못했습니다.';
    if (answering()) continue;
    if (tab === 'ask') draw();
    $('chat').scrollTop = $('chat').scrollHeight;
  }
}
// 보고 있는 기록을 목록과 주소에 표시한다. 새로 고쳐도 그 기록이 다시 열린다.
function markNow() {
  const id = current();
  for (const row of $('records').querySelectorAll('.rec')) {
    row.classList.toggle('on', row.dataset.id === id);
    row.querySelector('.open')?.setAttribute('aria-current', row.dataset.id === id);
  }
  history.replaceState(null, '', `#${tab}${id && `/${id}`}`);
}
function fold(closed) {
  $('side').classList.toggle('folded', closed);
  $('fold').textContent = closed ? '이전 기록 열기' : '접기';
  $('fold').setAttribute('aria-expanded', !closed);
}
function sure(title, text, label) {
  const box = $('sure');
  $('sure-title').textContent = title;
  $('sure-text').textContent = text;
  $('sure-yes').textContent = label;
  box.returnValue = '';
  box.showModal();
  $('sure-no').focus();
  return new Promise(done => { box.onclose = () => done(box.returnValue === 'yes'); });
}

/* ---------- 화면 ---------- */
function draw() {
  const onDraft = tab === 'draft', review = stage === 'review';
  for (const name of ['draft', 'ask']) {
    $(`p-${name}`).hidden = name !== tab;
    $(`t-${name}`).setAttribute('aria-selected', name === tab);
  }
  const alone = onDraft && !review;
  $('right').hidden = alone;
  $('main').className = alone ? 'one' : '';
  $('s-start').hidden = review;
  $('s-note').hidden = $('numbar').hidden = !review;
  $('setup').hidden = stage === 'run';
  $('wait').hidden = stage !== 'run';
  if (review) drawNote();
  if (!onDraft) drawLog();
  if (!alone) show(shown[tab]);
  markNow();
}
function drawModel() {
  const { local, to, price } = info.models.find(m => m.name === $('model').value) ?? {};
  if (info.trial) {
    $('hint').textContent = [times[info.model], '초안은 만든 사람의 PC에서만 처리하고 저장하지 않습니다.'].filter(Boolean).join(' ');
    $('chat-hint').textContent = '질문을 저장하지 않습니다';
    return;
  }
  $('hint').textContent = [times[$('model').value], local
    ? '이 PC에 설치한 모델을 씁니다. 초안은 PC 밖으로 나가지 않습니다.'
    : `시작하면 초안 문장과 관련 공시 일부가 ${to}로 전송됩니다. 비용은 10문장에 ${price}입니다.`].filter(Boolean).join(' ');
  $('chat-hint').textContent = local ? '질문이 PC 밖으로 나가지 않습니다' : `질문이 ${to}로 전송됩니다`;
}
function go(name) {
  tab = name;
  draw();
}

$('pickf').onclick = () => $('file-in').click();
$('file-in').onchange = event => { takeFile(event.target.files[0]); event.target.value = ''; };
addEventListener('dragover', event => { event.preventDefault(); $('drop').classList.add('over'); });
addEventListener('dragleave', event => { if (!event.relatedTarget) $('drop').classList.remove('over'); });
addEventListener('drop', event => {
  event.preventDefault();
  $('drop').classList.remove('over');
  if (tab === 'draft' && stage === 'start') takeFile(event.dataTransfer.files[0]);
});
$('txt').oninput = event => {
  const pasted = event.inputType === 'insertFromPaste';
  // 글을 비웠거나 새로 붙여넣었으면 다른 초안이다
  if (pasted || !$('txt').value.trim()) byHand = queued = false;
  fail('');
  clearTimeout(typing);
  typing = setTimeout(findCompany, pasted ? 0 : 700);
};
addEventListener('pagehide', () => { if (!draftId) forget(); }); // 기록에 남기는 대조는 브라우저를 닫아도 계속한다
$('run').onclick = run;
$('stop').onclick = $('halt').onclick = () => end({});
$('note').onclick = event => {
  const box = event.target.closest('.s, td[data-claim]');
  if (box) pick(+box.dataset.i, +(box.dataset.claim ?? 0));
};
$('note').onkeydown = event => {
  if ((event.key === 'Enter' || event.key === ' ') && event.target.matches('.s, td[data-claim]')) {
    event.preventDefault();
    pick(+event.target.dataset.i, +(event.target.dataset.claim ?? 0));
  }
};
$('ask').onsubmit = event => {
  event.preventDefault();
  const question = $('msg').value.trim();
  if (!question || answering()) return; // 답을 기다리는 동안 쓴 질문은 지우지 않고 둔다
  $('msg').value = '';
  say(question);
};
$('model').onchange = drawModel;
$('up').onclick = () => (tab === 'draft' ? $('card') : $('log').lastChild).scrollIntoView({ block: 'center' });
$('t-draft').onclick = () => go('draft');
$('t-ask').onclick = () => go('ask');
$('fresh').onclick = startNew;
$('fold').onclick = () => {
  const closed = !$('side').classList.contains('folded');
  fold(closed);
  localStorage.setItem('side', closed ? 'folded' : 'open');
};
let finding = 0;
$('find').oninput = () => { clearTimeout(finding); listSize = MORE; finding = setTimeout(loadList, 200); };
$('saving').onclick = async () => {
  await api('/api/history', {
    method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ on: !keeping }),
  }).catch(() => {});
  await loadList();
  drawLog();
};
$('wipe').onclick = async () => {
  if (await sure('이전 기록을 모두 지울까요?', '질문과 답, 초안과 대조 결과가 이 PC에서 모두 지워집니다. 되돌릴 수 없습니다. 받아 둔 공시는 그대로 둡니다.', '모두 지우기')) wipe();
};
$('sure-yes').onclick = () => $('sure').close('yes');
$('sure-no').onclick = () => $('sure').close('');

// 체험판. 이전 기록과 모델 고르기를 치우고 안내와 예시 초안을 놓는다.
function dressTrial() {
  const { until, example } = info.trial;
  const [, month, day] = until.split('-').map(Number);
  keeping = false;
  document.title = 'Tracer 체험판';
  document.body.classList.add('trial');
  document.querySelector('.bar b').textContent = 'Tracer 체험판';
  document.querySelector('.bar').append($('fresh'));
  $('side').hidden = document.querySelector('.bar .pick').hidden = true;
  $('company').placeholder = '초안에서 찾거나 직접 고르기';
  $('trial').hidden = false;
  $('trial-note').textContent = `시험판입니다. 입력한 내용은 저장하지 않지만, 공개되지 않은 초안은 넣지 말아 주세요.\n회사 ${info.companies.length}곳의 공시와 대조할 수 있고, ${month}월 ${day}일까지 열려 있습니다.`;
  $('example').onclick = () => {
    resetStart();
    $('txt').value = example;
    findCompany();
    $('run').scrollIntoView({ block: 'nearest' });
  };
}

(async () => {
  try {
    info = await api('/api/start');
  } catch (error) {
    return fail(error.message);
  }
  if (info.trial) dressTrial();
  const [name, id] = location.hash.slice(1).split('/');
  fold(small() || (localStorage.getItem('side') ?? (innerWidth < 1200 ? 'folded' : 'open')) === 'folded');
  const option = (value, text) => { const o = make('option', '', text); o.value = value; return o; };
  $('model').append(...info.models.map(m => option(m.name, m.label)));
  $('model').value = info.model;
  $('day').value = $('day').max = info.today;
  drawModel();
  for (const id of ['company', 'chat-company']) picker(id);
  resumeCompany();
  findCompany(); // 새로 고쳐도 브라우저가 글을 남겨 둘 때가 있다
  go(name === 'ask' ? 'ask' : 'draft');
  await loadList();
  if (id && !info.trial) openRecord(id);
})();
