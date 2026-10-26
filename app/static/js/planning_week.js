/* v3.5.0-alpha.172.289 — Vista "Settimana" (prototipo) — planning_week.js
 *
 * Griglia risorse × giorni per /planning. Nata dal pain "timeline buggata e
 * lenta" (vis-timeline: DOM items + stacking O(N²) + decine di mitigazioni):
 * qui niente librerie — una griglia statica di celle (1 cella = risorsa ×
 * giorno) popolata con micro-card, costruita in un singolo innerHTML.
 *
 * Costo: DOM ∝ booking della settimana visibile (fetch windowed
 * `from_date`/`to_date`), indipendente dal totale DB.
 *
 * Integrazione (planning.html):
 *   - tab `.pl-tab[data-view="week"]` → setView('week') → renderView → pwRender()
 *   - toolbar statica (#view-week) con pwNav(-7|0|7) / pwTogglePrefs()
 *   - riusa da planning.html: getFilterParams, filterBookingsHideNotDone,
 *     filterBookingsByState, api, toast, escapeHtml, todoOpenDetail,
 *     RESOURCES_SEED, DEPARTMENTS_SEED (tutti con guardia: degrade senza crash).
 *
 * Drag&drop (HTML5 nativo), granularità (risorsa × giorno):
 *   - giorno diverso  → shift di N giorni dell'assignment (orari invariati)
 *   - risorsa diversa → riassegnazione (stesso giorno e orario)
 *   - guardie client: ferie/malattia (hard, rifiuto), festivo (confirm),
 *     cambio reparto (confirm). L'autorità resta il server: 409/422 gestiti
 *     dal wrapper api() globale (incluso slice-lock con conferma+retry).
 *
 * Convenzioni: funzioni globali (no moduli) come media_library.js; stato in
 * window._pwState per debug in console.
 */

window._pwState = {
  weekStart: null,   // Date (lunedì 00:00) della settimana visualizzata
  busy: false,       // fetch in corso (guard anti-doppio)
  pending: false,    // richiesta ricevuta durante fetch → re-run a fine fetch
  drag: null,        // payload drag corrente (impostato da dragstart)
  last: null,        // snapshot ultimo fetch { days, rows, segs, hard, holidays, itemsByAid, ... }
  hideEmpty: false,  // toggle "Nascondi risorse vuote"
  hideWeekend: false,// toggle "Nascondi weekend"
  bindDone: false,   // listener delegati agganciati al host
};

// ── Utility ──────────────────────────────────────────────────────────────────

function _pwEsc(s) {
  if (typeof escapeHtml === 'function') return escapeHtml(s == null ? '' : String(s));
  return String(s == null ? '' : s).replace(/[&<>"']/g, c => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
  ));
}

function _pwPad(n) { return String(n).padStart(2, '0'); }

// Chiave giorno locale 'YYYY-MM-DD' (ATTENZIONE: no toISOString → UTC shift).
function _pwDayKey(d) {
  return d.getFullYear() + '-' + _pwPad(d.getMonth() + 1) + '-' + _pwPad(d.getDate());
}

function _pwParseDayKey(k) {
  // Difensivo: solo 'YYYY-MM-DD' esatto, altrimenti Invalid Date (il chiamante
  // che fa aritmetica DEVE validare: un delta sbagliato sposta l'assignment di
  // decenni).
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(k || ''));
  if (!m) return new Date(NaN);
  return new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]));
}

function _pwAddDays(d, n) {
  const x = new Date(d);
  x.setDate(x.getDate() + n);
  return x;
}

// Lunedì 00:00 della settimana di d (ISO week: lun=primo giorno).
function _pwStartOfWeek(d) {
  const x = new Date(d);
  x.setHours(0, 0, 0, 0);
  x.setDate(x.getDate() - ((x.getDay() + 6) % 7));
  return x;
}

function _pwHM(d) {
  return _pwPad(d.getHours()) + ':' + _pwPad(d.getMinutes());
}

// Formato datetime per input/FormData del backend (stesso di _toLocalDtInput).
function _pwFmtLocalInput(d) {
  if (typeof _toLocalDtInput === 'function') return _toLocalDtInput(d);
  return d.getFullYear() + '-' + _pwPad(d.getMonth() + 1) + '-' + _pwPad(d.getDate())
    + 'T' + _pwPad(d.getHours()) + ':' + _pwPad(d.getMinutes());
}

function _pwDateLabel(dayKey) {
  const d = _pwParseDayKey(dayKey);
  return d.toLocaleDateString('it-IT', { weekday: 'long', day: 'numeric', month: 'long' });
}

function _pwToast(msg, type) {
  if (typeof toast === 'function') toast(msg, type || 'info');
}

// ── Preferenze (persistite in localStorage) ─────────────────────────────────

function _pwLoadPrefs() {
  const st = window._pwState;
  try {
    st.hideEmpty = localStorage.getItem('pw-hide-empty') === '1';
    st.hideWeekend = localStorage.getItem('pw-hide-weekend') === '1';
  } catch (_) { /* localStorage negato: default */ }
  const he = document.getElementById('pw-hide-empty');
  const hw = document.getElementById('pw-hide-weekend');
  if (he) he.checked = st.hideEmpty;
  if (hw) hw.checked = st.hideWeekend;
}

function pwTogglePrefs() {
  const st = window._pwState;
  const he = document.getElementById('pw-hide-empty');
  const hw = document.getElementById('pw-hide-weekend');
  st.hideEmpty = !!(he && he.checked);
  st.hideWeekend = !!(hw && hw.checked);
  try {
    localStorage.setItem('pw-hide-empty', st.hideEmpty ? '1' : '0');
    localStorage.setItem('pw-hide-weekend', st.hideWeekend ? '1' : '0');
  } catch (_) {}
  if (st.last) _pwPaint();   // ri-render senza refetch
  else pwRender();
}

// ── Navigazione settimana ────────────────────────────────────────────────────

function pwNav(deltaDays) {
  const st = window._pwState;
  if (!st.weekStart || deltaDays === 0) st.weekStart = _pwStartOfWeek(new Date());
  else st.weekStart = _pwStartOfWeek(_pwAddDays(st.weekStart, deltaDays));
  pwRender();
}

// ── Render (fetch + paint) ──────────────────────────────────────────────────

async function pwRender() {
  const st = window._pwState;
  const host = document.getElementById('pw-host');
  if (!host) return;                        // vista non montata
  if (!st.weekStart) { st.weekStart = _pwStartOfWeek(new Date()); _pwLoadPrefs(); }
  if (st.busy) { st.pending = true; return; }
  st.busy = true;
  st.pending = false;
  _pwBindHost();

  host.innerHTML = '<div class="pl-empty">Caricamento…</div>';

  const startD = new Date(st.weekStart);
  const endD = _pwAddDays(startD, 7);       // lunedì 00:00 della settimana dopo
  const sunD = _pwAddDays(startD, 6);

  // Filtri sidebar (stessi delle altre viste). NOTA: storyboard invia
  // `from`/`to` che l'endpoint IGNORA (bug pre-esistente); qui la finestra
  // è corretta e windowed: from_date/to_date sovrascrivono eventuali filtri
  // Dal/Al della sidebar (la settimana è la finestra di questa vista).
  const fp = (typeof getFilterParams === 'function') ? (getFilterParams() || {}) : {};
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(fp)) { if (v) q.set(k, v); }
  q.set('from_date', _pwDayKey(startD) + 'T00:00:00');
  q.set('to_date', _pwDayKey(sunD) + 'T23:59:59');

  const uq = new URLSearchParams();
  // α.172.300 — ferie/festività: l'endpoint accetta UNA risorsa (un elenco = 422).
  if (fp.resource_id && !String(fp.resource_id).includes(',')) uq.set('resource_id', fp.resource_id);
  uq.set('from_date', _pwDayKey(startD));
  uq.set('to_date', _pwDayKey(sunD));
  uq.set('include_holidays', 'true');
  uq.set('include_weekends', 'false');

  let items = [];
  let unav = [];
  try {
    const res = await Promise.all([
      api('GET', '/planning/api/bookings?' + q.toString()),
      (typeof api === 'function'
        ? api('GET', '/planning/api/unavailabilities?' + uq.toString()).catch(() => [])
        : Promise.resolve([])),
    ]);
    items = Array.isArray(res[0]) ? res[0] : ((res[0] && res[0].items) || []);
    unav = Array.isArray(res[1]) ? res[1] : [];
  } catch (e) {
    host.innerHTML = '<div class="pl-empty" style="color:#f87171;">Errore: '
      + _pwEsc(e && e.message ? e.message : e) + '</div>';
    st.busy = false;
    return;
  }

  // Filtri client-side condivisi con le altre viste (stato booking + nascondi non fatte).
  if (typeof filterBookingsHideNotDone === 'function') items = filterBookingsHideNotDone(items);
  if (typeof filterBookingsByState === 'function') items = filterBookingsByState(items);

  st.last = _pwBuildSnapshot(startD, items, unav);
  st.busy = false;
  _pwPaint();

  if (st.pending) pwRender();               // richieste arrivate durante il fetch
}

// Trasforma la risposta API in uno snapshot pronto per il paint.
function _pwBuildSnapshot(startD, items, unav) {
  const days = [];
  const todayKey = _pwDayKey(new Date());
  for (let i = 0; i < 7; i++) {
    const d = _pwAddDays(startD, i);
    const dow = d.getDay();
    days.push({
      key: _pwDayKey(d),
      date: d,
      weekend: (dow === 0 || dow === 6),
      today: _pwDayKey(d) === todayKey,
      hours: 0,
    });
  }

  // Ferie/malattia = hard block (come timeline: ['vacation','sick']);
  // festività = soft (confirm al drop). Weekend: shading client-side.
  const hard = new Set();        // 'resId|dayKey'
  const holidays = new Set();    // dayKey
  for (const u of (unav || [])) {
    if (!u || !u.start_date || !u.end_date) continue;
    const s = _pwParseDayKey(u.start_date);
    const e = _pwParseDayKey(u.end_date);
    if (u.kind === 'holiday') {
      for (let d = new Date(s); d <= e; d = _pwAddDays(d, 1)) holidays.add(_pwDayKey(d));
      continue;
    }
    if (u.kind === 'weekend') continue;
    // vacation / sick (endpoint già filtra status=approved; doppia guardia)
    if (u.status && u.status !== 'approved') continue;
    for (let d = new Date(s); d <= e; d = _pwAddDays(d, 1)) {
      const k = u.resource_id + '|' + _pwDayKey(d);
      hard.add(k);
    }
  }

  // Righe: risorse del seed (+ eventuali risorse "orfane" presenti nei booking).
  const seed = (typeof RESOURCES_SEED !== 'undefined' && RESOURCES_SEED) ? RESOURCES_SEED : [];
  const depts = (typeof DEPARTMENTS_SEED !== 'undefined' && DEPARTMENTS_SEED) ? DEPARTMENTS_SEED : [];
  const rowsById = new Map();
  const rows = [];
  for (const r of seed) {
    const dept = depts.find(x => x.id === r.dept);
    const row = {
      id: r.id, name: r.name || ('Risorsa #' + r.id), color: r.color || '#6272f5',
      role: r.role || '', deptName: dept ? dept.name : '', hours: 0, count: 0,
    };
    rows.push(row);
    rowsById.set(row.id, row);
  }
  for (const r of rows) { r._hasItems = false; }

  // Segmenti: ogni assignment è spezzato nei giorni della settimana che copre.
  const segs = new Map();        // 'resId|dayKey' -> [ {it, dayKey, s, e, contS, contE} ]
  const itemsByAid = new Map();

  for (const it of (items || [])) {
    if (!it) continue;
    const p = it.extendedProps || {};
    const resId = (p.resource_id != null) ? p.resource_id : it.resource_id;
    const s = new Date(it.start);
    const e = new Date(it.end);
    if (resId == null || isNaN(s.getTime()) || isNaN(e.getTime())) continue;

    const aid = (it.assignment_id != null)
      ? it.assignment_id
      : (typeof it.id === 'string' && it.id.startsWith('a') ? it.id.substring(1) : it.id);
    itemsByAid.set(Number(aid), it);

    let row = rowsById.get(resId);
    if (!row) {                  // risorsa non nel seed (es. disattivata): riga sintetica
      row = { id: resId, name: 'Risorsa #' + resId, color: '#6272f5', role: '', deptName: '', hours: 0, count: 0, _hasItems: false };
      rows.push(row);
      rowsById.set(resId, row);
    }

    for (const day of days) {
      const ds = day.date;
      const de = _pwAddDays(ds, 1);
      const ss = s > ds ? s : ds;
      const ee = e < de ? e : de;
      if (ee <= ss) continue;
      const key = resId + '|' + day.key;
      if (!segs.has(key)) segs.set(key, []);
      segs.get(key).push({ it, dayKey: day.key, s: ss, e: ee, contS: s < ds, contE: e > de });
      const h = (ee - ss) / 3600000;
      row.hours += h;
      row._hasItems = true;
      day.hours += h;
    }
    row.count += 1;
  }
  for (const arr of segs.values()) arr.sort((a, b) => a.s - b.s);

  const totalHours = days.reduce((a, d) => a + d.hours, 0);
  return {
    days, segs, hard, holidays, rows, itemsByAid,
    totalHours,
    totalItems: items ? items.length : 0,
  };
}

// ── Paint (solo DOM, nessun fetch) ──────────────────────────────────────────

function _pwPaint() {
  const st = window._pwState;
  const snap = st.last;
  const host = document.getElementById('pw-host');
  if (!snap || !host) return;

  // Label settimana
  const lbl = document.getElementById('pw-week-label');
  if (lbl) {
    const a = snap.days[0].date;
    const b = snap.days[6].date;
    const fmt = d => d.toLocaleDateString('it-IT', { day: 'numeric', month: 'short' });
    lbl.textContent = `${fmt(a)} – ${fmt(b)} ${b.getFullYear()}`;
  }
  const tot = document.getElementById('pw-totals');
  if (tot) {
    tot.textContent = `${snap.totalItems} booking · ${snap.totalHours.toFixed(1)}h`;
  }

  const cols = st.hideWeekend ? snap.days.filter(d => !d.weekend) : snap.days;
  const rows = snap.rows.filter(r => !st.hideEmpty || r._hasItems);

  if (!rows.length) {
    host.innerHTML = '<div class="pl-empty">' + (snap.rows.length
      ? 'Nessun booking in questa settimana.'
      : 'Nessuna risorsa attiva.') + '</div>';
    return;
  }

  const DOW = ['Lun', 'Mar', 'Mer', 'Gio', 'Ven', 'Sab', 'Dom'];
  const h = [];
  h.push('<div class="pw-grid" style="--pw-cols:' + cols.length + '">');

  // Header
  h.push('<div class="pw-corner">Risorsa</div>');
  for (const d of cols) {
    const cls = 'pw-hcell' + (d.weekend ? ' is-weekend' : '') + (d.today ? ' is-today' : '');
    const dow = DOW[(d.date.getDay() + 6) % 7];
    h.push(`<div class="${cls}">
      <div class="pw-h-top"><span class="pw-h-day">${dow} ${d.date.getDate()}</span>
      <span class="pw-h-hours">${d.hours > 0 ? d.hours.toFixed(1) + 'h' : ''}</span></div>
      <div class="pw-h-mon">${_pwEsc(d.date.toLocaleDateString('it-IT', { month: 'short' }))}</div>
    </div>`);
  }

  // Righe risorse
  for (const r of rows) {
    h.push(`<div class="pw-rlabel" title="${_pwEsc(r.name + (r.role ? ' — ' + r.role : ''))}">
      <span class="pw-res-dot" style="background:${_pwEsc(r.color)};"></span>
      <span class="pw-res-name">${_pwEsc(r.name)}</span>
      <span class="pw-res-hours">${r.hours > 0 ? r.hours.toFixed(1) + 'h' : ''}</span>
    </div>`);
    for (const d of cols) {
      const key = r.id + '|' + d.key;
      const segs = snap.segs.get(key) || [];
      const blocked = snap.hard.has(key);
      const isHol = snap.holidays.has(d.key);
      const cls = ['pw-cell'];
      if (d.weekend) cls.push('is-weekend');
      if (d.today) cls.push('is-today');
      if (blocked) cls.push('is-blocked');
      else if (isHol) cls.push('is-holiday');
      h.push(`<div class="${cls.join(' ')}" data-res="${r.id}" data-day="${d.key}">`);
      for (const sg of segs) h.push(_pwCardHtml(sg, r));
      h.push('</div>');
    }
  }
  h.push('</div>');
  host.innerHTML = h.join('');
}

function _pwCardHtml(sg, row) {
  const it = sg.it;
  const p = it.extendedProps || {};
  const aid = (it.assignment_id != null)
    ? it.assignment_id
    : (typeof it.id === 'string' && it.id.startsWith('a') ? it.id.substring(1) : it.id);

  // Stato unificato (canonica α.66.5 extendedProps.state, fallback legacy).
  let state = p.state;
  if (!state) {
    if (p.status === 'cancelled') state = 'cancelled';
    else if (p.status === 'tentative') state = 'tentative';
    else if (p.execution_status === 'in_progress') state = 'in_progress';
    else if (p.execution_status === 'done') state = 'done';
    else if (p.execution_status === 'not_done') state = 'not_done';
    else state = 'confirmed';
  }
  const ICON = { tentative: '⏳', confirmed: '✓', in_progress: '▶', done: '✅', not_done: '✗', cancelled: '✕' };

  const cls = ['pw-card', 'pw-st-' + state];
  if (p.cross_department) cls.push('pw-cross');
  if (p.slice_lock) cls.push('pw-lock');

  const timeLbl = (sg.contS ? '…' : _pwHM(sg.s)) + '–' + (sg.contE ? '…' : _pwHM(sg.e));
  const code = p.job_code || '';
  const what = p.cost_line_description || p.job_title || it.title || '';

  // Tooltip: intervallo completo (anche se multi-giorno), durata, contesto.
  const fs = new Date(it.start);
  const fe = new Date(it.end);
  const durH = Math.max(0, (fe - fs) / 3600000);
  const durLbl = durH >= 24 ? (Math.floor(durH / 24) + 'g ' + (durH % 24).toFixed(1) + 'h') : durH.toFixed(1) + 'h';
  const tips = [
    _pwHM(fs) + ' ' + _pwDayKey(fs) + ' → ' + _pwHM(fe) + ' ' + _pwDayKey(fe) + ' (' + durLbl + ')',
    (code ? code + ' — ' : '') + what,
    'Risorsa: ' + row.name + (row.deptName ? ' (' + row.deptName + ')' : ''),
    'Stato: ' + state + (p.cross_department ? ' · ⚠ cross-reparto' : '') + (p.slice_lock ? ' · 🔒 periodo fatturato' : ''),
  ];
  if (p.notes) tips.push('Note: ' + p.notes);

  const bid = (p.booking_id != null) ? p.booking_id : it.booking_id;
  const icons = (ICON[state] || '')
    + (p.cross_department ? ' <span class="pw-ic-warn" title="Reparto task ≠ reparto risorsa">⚠</span>' : '')
    + (p.slice_lock ? ' <span title="In periodo già fatturato">🔒</span>' : '');

  return `<div class="${cls.join(' ')}" draggable="true"
    data-aid="${aid}" data-bid="${bid != null ? bid : ''}" data-res="${row.id}" data-day="${sg.dayKey}"
    title="${_pwEsc(tips.join('\n'))}">
    <div class="pw-c-top"><span class="pw-c-time">${timeLbl}</span><span class="pw-c-ic">${icons}</span></div>
    <div class="pw-c-txt">${code ? '<span class="pw-c-code">' + _pwEsc(code) + '</span> · ' : ''}${_pwEsc(what)}</div>
  </div>`;
}

// ── Drag & drop (delega sul host, agganciata una volta) ─────────────────────

function _pwBindHost() {
  const st = window._pwState;
  const host = document.getElementById('pw-host');
  if (!host || st.bindDone) return;
  st.bindDone = true;

  let overCell = null;
  const clearOver = () => { if (overCell) { overCell.classList.remove('pw-over'); overCell = null; } };

  // Click su card → dettaglio booking (stesso modal delle altre viste).
  host.addEventListener('click', (e) => {
    const card = e.target.closest('.pw-card');
    if (!card) return;
    const bid = card.dataset.bid;
    if (bid && typeof todoOpenDetail === 'function') todoOpenDetail(Number(bid));
  });

  host.addEventListener('dragstart', (e) => {
    const card = e.target.closest('.pw-card');
    if (!card) return;
    const drag = {
      aid: Number(card.dataset.aid),
      resId: Number(card.dataset.res),
      dayKey: card.dataset.day,
      start: null,
      end: null,
    };
    // start/end completi NON stanno nel dataset card (solo il segmento del
    // giorno); li rileggo dallo snapshot itemsByAid per avere l'intervallo
    // intero. Senza snapshot valido la card non è trascinabile (no-op,
    // niente spostamenti su date sbagliate tipo epoch).
    const it = st.last && st.last.itemsByAid.get(drag.aid);
    if (!it || !it.start || !it.end) return;
    drag.start = it.start;
    drag.end = it.end;
    st.drag = drag;
    try {
      e.dataTransfer.setData('text/plain', JSON.stringify(drag));
      e.dataTransfer.effectAllowed = 'move';
    } catch (_) {}
    card.classList.add('pw-dragging');
  });

  host.addEventListener('dragend', (e) => {
    const card = e.target.closest && e.target.closest('.pw-card');
    if (card) card.classList.remove('pw-dragging');
    clearOver();
    st.drag = null;
  });

  host.addEventListener('dragover', (e) => {
    if (!st.drag) return;
    const cell = e.target.closest('.pw-cell');
    if (!cell) return;
    e.preventDefault();                       // necessario per abilitare il drop
    try { e.dataTransfer.dropEffect = 'move'; } catch (_) {}
    if (overCell !== cell) { clearOver(); overCell = cell; cell.classList.add('pw-over'); }
  });

  host.addEventListener('dragleave', (e) => {
    const cell = e.target.closest('.pw-cell');
    if (cell && cell === overCell && !cell.contains(e.relatedTarget)) clearOver();
  });

  host.addEventListener('drop', (e) => {
    if (!st.drag) return;
    const cell = e.target.closest('.pw-cell');
    if (!cell) return;
    e.preventDefault();
    const drag = st.drag;
    clearOver();
    _pwHandleDrop(Number(cell.dataset.res), cell.dataset.day, drag);
  });
}

async function _pwHandleDrop(tgtRes, tgtDay, drag) {
  const st = window._pwState;
  st.drag = null;
  if (!drag || drag.aid == null) return;

  const srcParsed = _pwParseDayKey(drag.dayKey);
  const tgtParsed = _pwParseDayKey(tgtDay);
  if (isNaN(srcParsed.getTime()) || isNaN(tgtParsed.getTime())) {
    _pwToast('Trascinamento non valido (giorno mancante).', 'error');
    return;
  }
  const delta = Math.round((tgtParsed - srcParsed) / 86400000);
  const sameRes = tgtRes === drag.resId;
  if (!delta && sameRes) return;              // drop su stessa cella: no-op

  const snap = st.last;

  // Guard 1: ferie/malattia sulla cella target (hard block, come timeline).
  if (snap && snap.hard.has(tgtRes + '|' + tgtDay)) {
    _pwToast('Risorsa non disponibile in questo giorno (ferie/malattia).', 'error');
    return;
  }

  // Guard 2: festività (soft → confirm).
  if (snap && snap.holidays.has(tgtDay)) {
    if (!confirm('Il ' + _pwDateLabel(tgtDay) + ' è un giorno festivo. Spostare comunque?')) return;
  }

  const targetRes = ((typeof RESOURCES_SEED !== 'undefined' && RESOURCES_SEED) || [])
    .find(x => x.id === tgtRes);

  // Guard 3: cambio risorsa su reparto diverso dal task → confirm (come α.32).
  if (!sameRes) {
    const it = snap && snap.itemsByAid.get(drag.aid);
    const p = (it && it.extendedProps) || {};
    const lineDept = p.cost_line_department_id;
    if (lineDept && targetRes && targetRes.dept && targetRes.dept !== lineDept) {
      if (!confirm('Attenzione: reparto del task diverso dal reparto della risorsa di destinazione.\n\nSpostare su “' + targetRes.name + '”?')) return;
    } else {
      const rName = targetRes ? targetRes.name : ('risorsa #' + tgtRes);
      if (!confirm('Spostare il booking su “' + rName + '” (stesso giorno e orario)?')) return;
    }
  }

  if (st.busy) return;                        // fetch in corso: evita race
  const ns = _pwAddDays(new Date(drag.start), delta);
  const ne = _pwAddDays(new Date(drag.end), delta);
  if (isNaN(ns.getTime()) || isNaN(ne.getTime())) {
    _pwToast('Impossibile determinare le nuove date.', 'error');
    return;
  }

  const fd = new FormData();
  fd.append('start_datetime', _pwFmtLocalInput(ns));
  fd.append('end_datetime', _pwFmtLocalInput(ne));
  if (!sameRes) fd.append('resource_id', String(tgtRes));

  try {
    st.busy = true;
    await api('PUT', '/planning/api/booking-assignments/' + drag.aid, fd);
    const msgs = [];
    if (delta) msgs.push('spostato di ' + (delta > 0 ? '+' : '') + delta + 'g');
    if (!sameRes) msgs.push('riassegnato a ' + (targetRes ? targetRes.name : '#' + tgtRes));
    _pwToast('Booking ' + (msgs.join(' · ') || 'aggiornato'), 'success');
  } catch (err) {
    // api() mostra già toastBlock sui 409; aggiungo contesto solo se serve.
    if (!(err && err._toastShown)) {
      _pwToast('Spostamento non riuscito: ' + ((err && err.message) || err), 'error');
    }
  } finally {
    st.busy = false;
    pwRender();                               // refetch: riallinea UI al DB (autorità server)
  }
}
