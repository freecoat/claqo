/* v3.5.0-alpha.172.294 — Vista "Timeline (canvas)" — planning_canvas.js
 *
 * Alternativa strutturale a vis-timeline per /planning. Il problema di vis non
 * è una regressione: ogni barra è un nodo DOM (anzi 4-6, con icona stato,
 * badge n/m, ⚠ cross-reparto, 🔒 lock) generato come stringa HTML, più lo
 * stacking O(N²); su una finestra mese+pad sono ~1.200 item, ricostruiti da
 * zero a ogni zoom/pan fuori buffer. Da lì i picchi di memoria su Firefox e le
 * soglie di densità che degradano la vista ad heatmap proprio quando serve il
 * dettaglio.
 *
 * Qui il DOM è costante (canvas + tooltip + label host): la memoria è
 * proporzionale ai DATI, non agli item visibili, e zoom/pan sono un ridisegno
 * su rAF senza alcuna ricostruzione.
 *
 * Dati: `/planning/api/bookings/compact` (payload colonnare — misurato: mese
 * +pad45 1,17 MB → 95 KB, 20 KB con gzip). I testi lunghi NON viaggiano: il
 * dettaglio per tooltip/modal si chiede per singolo booking quando serve.
 *
 * Integrazione (planning.html):
 *   - tab `.pl-tab[data-view="canvas"]` → setView('canvas') → pcRender()
 *   - toolbar statica #view-canvas con pcNav/pcZoomPreset/pcToday
 *   - riusa da planning_page.js: getFilterParams, api, toast, todoOpenDetail,
 *     RESOURCES_SEED, DEPARTMENTS_SEED (tutti con guardia: degrade, no crash).
 *
 * Interazioni: wheel = scroll verticale, ctrl/⌘+wheel = zoom sul cursore,
 * shift+wheel = pan orizzontale, drag su vuoto = pan, drag su barra = sposta
 * (risorsa e/o tempo), click = modal booking. Stesse guardie della vista
 * Settimana: ferie/malattia hard, festivo e cambio reparto con conferma;
 * l'autorità resta il server (409/422 gestiti dal wrapper api()).
 *
 * Convenzioni: funzioni globali (no moduli), stato in window._pcState.
 */

window._pcState = {
  from: null,          // Date — inizio finestra visibile
  to: null,            // Date — fine finestra visibile
  loadedFrom: null,    // Date — estremi dei dati in memoria (finestra + pad)
  loadedTo: null,
  bars: [],            // [{aid,bid,rid,s,e,st,fl}] s/e = epoch ms
  byRow: new Map(),    // rid -> bars ordinate per start
  bk: {},              // booking_id -> {l,j,p,c,d,n}
  rows: [],            // [{id,name,color,role,deptId,deptName,count,hours}]
  hard: new Set(),     // 'rid|YYYY-MM-DD' ferie/malattia (blocco hard)
  holidays: new Set(), // 'YYYY-MM-DD'
  scrollY: 0,
  hover: null,         // barra sotto il mouse
  drag: null,          // {mode:'pan'|'bar', ...}
  busy: false,
  pending: false,
  dirty: false,
  raf: 0,
  bound: false,
  hideEmpty: false,
  colorBy: 'resource',  // 'resource' | 'state' | 'project'
  error: null,         // messaggio da mostrare sul canvas (fetch fallito)
};

// Altezze/metriche in CSS px (il canvas è poi scalato per devicePixelRatio).
const PC_ROW_H = 34;
const PC_BAR_H = 22;
const PC_HEADER_H = 44;
const PC_GUTTER_W = 190;
const PC_MIN_SPAN_MS = 6 * 3600000;          // zoom max: 6 ore in vista
const PC_MAX_SPAN_MS = 400 * 86400000;       // zoom min: ~13 mesi
const PC_PAD_RATIO = 0.6;                    // prefetch ai lati della vista

const PC_STATE_BAND = {
  tentative: '#fbbf24',
  confirmed: null,
  in_progress: '#fb923c',
  done: '#10b981',
  not_done: '#ef4444',
};
const PC_STATE_GLYPH = {
  tentative: '⏳', confirmed: '', in_progress: '▶', done: '✓', not_done: '✗',
};
const PC_FLAG_CROSS = 1;
const PC_FLAG_LOCK = 2;
const PC_FLAG_INTERNAL = 4;

// ── Utility ─────────────────────────────────────────────────────────────────

function _pcPad2(n) { return String(n).padStart(2, '0'); }

function _pcDayKey(d) {
  return d.getFullYear() + '-' + _pcPad2(d.getMonth() + 1) + '-' + _pcPad2(d.getDate());
}

function _pcParseDayKey(k) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(k || ''));
  if (!m) return new Date(NaN);
  return new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]));
}

function _pcAddDays(d, n) {
  const x = new Date(d);
  x.setDate(x.getDate() + n);
  return x;
}

function _pcStartOfDay(d) {
  const x = new Date(d);
  x.setHours(0, 0, 0, 0);
  return x;
}

function _pcFmtLocalInput(d) {
  if (typeof _toLocalDtInput === 'function') return _toLocalDtInput(d);
  return d.getFullYear() + '-' + _pcPad2(d.getMonth() + 1) + '-' + _pcPad2(d.getDate())
    + 'T' + _pcPad2(d.getHours()) + ':' + _pcPad2(d.getMinutes());
}

function _pcToast(msg, type) {
  if (typeof toast === 'function') toast(msg, type || 'info');
}

// Colori dal tema: letti una volta per paint dal computed style del canvas,
// così la vista segue le CSS variables senza duplicare la palette.
function _pcTheme(canvas) {
  const cs = getComputedStyle(canvas);
  const v = (name, fallback) => (cs.getPropertyValue(name) || '').trim() || fallback;
  return {
    text: v('--text', '#e5e7eb'),
    text2: v('--text2', '#9ca3af'),
    text3: v('--text3', '#6b7280'),
    border: v('--border', '#2a2f45'),
    card: v('--card', '#161a2b'),
    bg: v('--bg', '#0f1222'),
    indigo: v('--indigo', '#6272f5'),
  };
}

// Hash deterministico label → colore (stessa logica di _tlHashColor).
function _pcHashColor(s) {
  let h = 0;
  const str = String(s || '');
  for (let i = 0; i < str.length; i++) h = (h * 31 + str.charCodeAt(i)) | 0;
  return `hsl(${Math.abs(h) % 360}, 58%, 52%)`;
}

// ── Finestra temporale ──────────────────────────────────────────────────────

const PC_ZOOM_PRESETS = {
  day:     1,
  week:    7,
  twoweeks: 14,
  month:   31,
  quarter: 92,
};

function _pcSpanMs() {
  const st = window._pcState;
  return st.to - st.from;
}

function pcZoomPreset(key) {
  const st = window._pcState;
  const days = PC_ZOOM_PRESETS[key] || 7;
  const mid = new Date((st.from.getTime() + st.to.getTime()) / 2);
  const half = (days * 86400000) / 2;
  st.from = new Date(mid.getTime() - half);
  st.to = new Date(mid.getTime() + half);
  _pcSyncZoomSelect(key);
  pcRender();
}

function _pcSyncZoomSelect(key) {
  const sel = document.getElementById('pc-zoom');
  if (!sel) return;
  if (key) { sel.value = key; return; }
  // Nessun preset esatto: scegli quello più vicino come span.
  const days = _pcSpanMs() / 86400000;
  let best = 'week', bd = Infinity;
  for (const [k, d] of Object.entries(PC_ZOOM_PRESETS)) {
    const diff = Math.abs(d - days);
    if (diff < bd) { bd = diff; best = k; }
  }
  sel.value = best;
}

function pcNav(dir) {
  const st = window._pcState;
  if (dir === 0) {
    const span = _pcSpanMs();
    const now = Date.now();
    st.from = new Date(now - span * 0.3);
    st.to = new Date(now + span * 0.7);
  } else {
    const step = _pcSpanMs() * 0.8 * dir;
    st.from = new Date(st.from.getTime() + step);
    st.to = new Date(st.to.getTime() + step);
  }
  pcRender();
}

function pcZoomBy(factor, anchorRatio) {
  const st = window._pcState;
  const span = _pcSpanMs();
  let next = span * factor;
  next = Math.max(PC_MIN_SPAN_MS, Math.min(PC_MAX_SPAN_MS, next));
  if (next === span) return;
  const r = (anchorRatio == null) ? 0.5 : anchorRatio;
  const anchor = st.from.getTime() + span * r;
  st.from = new Date(anchor - next * r);
  st.to = new Date(anchor + next * (1 - r));
  _pcSyncZoomSelect(null);
  pcRender();
}

// ── Fetch ───────────────────────────────────────────────────────────────────

// True se la finestra visibile esce dai dati già caricati: solo allora si
// rifà la richiesta. Dentro il buffer, pan e zoom sono puro ridisegno.
function _pcNeedsFetch() {
  const st = window._pcState;
  if (!st.loadedFrom || !st.loadedTo) return true;
  return st.from < st.loadedFrom || st.to > st.loadedTo;
}

async function pcRender(force) {
  const st = window._pcState;
  const host = document.getElementById('pc-host');
  if (!host) return;
  if (!st.from || !st.to) {
    const now = Date.now();
    const span = 14 * 86400000;
    st.from = new Date(now - span * 0.3);
    st.to = new Date(now + span * 0.7);
  }
  _pcEnsureCanvas(host);
  _pcBind();

  if (!force && !_pcNeedsFetch()) { _pcInvalidate(); return; }
  if (st.busy) { st.pending = true; return; }
  st.busy = true;
  _pcSetStatus('Caricamento…');

  const padMs = Math.max(_pcSpanMs() * PC_PAD_RATIO, 3 * 86400000);
  let wFrom = new Date(st.from.getTime() - padMs);
  let wTo = new Date(st.to.getTime() + padMs);

  const fp = (typeof getFilterParams === 'function') ? (getFilterParams() || {}) : {};
  // Le date della sidebar sono un limite ESTERNO, non la finestra: lezione di
  // α.172.292, dove il ramo "filtro data manuale" saltava ogni scoping e
  // caricava l'intero periodo. Qui la finestra fetch = vista±pad ∩ filtro.
  if (fp.from_date) {
    const b = new Date(fp.from_date);
    if (!isNaN(b.getTime()) && b > wFrom) wFrom = b;
  }
  if (fp.to_date) {
    const b = new Date(fp.to_date);
    if (!isNaN(b.getTime())) {
      b.setHours(23, 59, 59, 0);
      if (b < wTo) wTo = b;
    }
  }
  if (wTo <= wFrom) wTo = new Date(wFrom.getTime() + 86400000);

  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(fp)) { if (v) q.set(k, v); }
  q.set('from_date', _pcFmtLocalInput(wFrom) + ':00');
  q.set('to_date', _pcFmtLocalInput(wTo) + ':00');

  const uq = new URLSearchParams();
  if (fp.resource_id) uq.set('resource_id', fp.resource_id);
  uq.set('from_date', _pcDayKey(wFrom));
  uq.set('to_date', _pcDayKey(wTo));
  uq.set('include_holidays', 'true');
  uq.set('include_weekends', 'false');

  let payload = null, unav = [];
  try {
    const res = await Promise.all([
      api('GET', '/planning/api/bookings/compact?' + q.toString()),
      api('GET', '/planning/api/unavailabilities?' + uq.toString()).catch(() => []),
    ]);
    payload = res[0];
    unav = Array.isArray(res[1]) ? res[1] : [];
  } catch (e) {
    st.busy = false;
    const status = e && (e.status || e.code);
    // 404 sull'endpoint compatto = quasi sempre skew fra codice su disco e
    // processo in esecuzione: i template Jinja si ricaricano da soli, il
    // codice Python no. Senza questo messaggio la vista sembrava solo vuota.
    st.error = (status === 404)
      ? 'Endpoint /planning/api/bookings/compact non trovato: il server in esecuzione è una versione precedente. Riavvialo.'
      : ('Caricamento fallito: ' + ((e && e.message) || e));
    // Righe comunque, così si distingue "errore" da "nessun booking".
    _pcIngest({ b: [], bk: {}, t0: Date.now(), step: 60000 }, [], wFrom, wTo);
    st.loadedFrom = st.loadedTo = null;   // il prossimo giro riprova davvero
    _pcSetStatus(st.error);
    _pcInvalidate();
    return;
  }

  st.error = null;
  _pcIngest(payload, unav, wFrom, wTo);
  st.busy = false;
  if (st.pending) { st.pending = false; return pcRender(true); }
  _pcInvalidate();
}

// Filtri che le altre viste applicano client-side dopo il fetch: "Stato
// booking" (#f-status) e "nascondi non fatte". Qui agiscono sulle barre —
// il payload compatto espone lo stato, quindi non serve il dettaglio.
function _pcApplyClientFilters(bars) {
  const sel = document.getElementById('f-status');
  const want = sel && sel.value ? sel.value : '';
  const hideNotDone = (typeof _isHideNotDoneActive === 'function') && _isHideNotDoneActive();
  if (!want && !hideNotDone) return bars;
  return bars.filter(b => {
    if (want && b.st !== want) return false;
    if (hideNotDone && b.st === 'not_done') return false;
    return true;
  });
}

// Trasforma il payload colonnare nelle strutture di disegno. Qui si paga
// l'unica allocazione per booking: dopo, pan/zoom non allocano più nulla.
function _pcIngest(payload, unav, wFrom, wTo) {
  const st = window._pcState;
  const t0 = payload.t0 || 0;
  const step = payload.step || 60000;
  const states = payload.states || ['tentative', 'confirmed', 'in_progress', 'done', 'not_done'];

  const bars = new Array((payload.b || []).length);
  for (let i = 0; i < (payload.b || []).length; i++) {
    const r = payload.b[i];
    bars[i] = {
      aid: r[0], bid: r[1], rid: r[2],
      s: t0 + r[3] * step,
      e: t0 + r[4] * step,
      st: states[r[5]] || 'confirmed',
      fl: r[6] || 0,
    };
  }
  st.bars = _pcApplyClientFilters(bars);
  st.bk = payload.bk || {};
  st.loadedFrom = wFrom;
  st.loadedTo = wTo;

  // Righe: seed risorse + eventuali risorse orfane presenti nei dati.
  const seed = (typeof RESOURCES_SEED !== 'undefined' && RESOURCES_SEED) ? RESOURCES_SEED : [];
  const depts = (typeof DEPARTMENTS_SEED !== 'undefined' && DEPARTMENTS_SEED) ? DEPARTMENTS_SEED : [];
  const rows = [];
  const byId = new Map();
  for (const r of seed) {
    const dept = depts.find(x => x.id === r.dept);
    const row = {
      id: r.id, name: r.name || ('Risorsa #' + r.id), color: r.color || '#6272f5',
      role: r.role || '', deptId: r.dept || null, deptName: dept ? dept.name : '',
      count: 0, hours: 0,
    };
    rows.push(row); byId.set(row.id, row);
  }

  const byRow = new Map();
  for (const b of st.bars) {
    let row = byId.get(b.rid);
    if (!row) {
      row = {
        id: b.rid, name: 'Risorsa #' + b.rid, color: '#6272f5', role: '',
        deptId: null, deptName: '', count: 0, hours: 0,
      };
      rows.push(row); byId.set(b.rid, row);
    }
    row.count += 1;
    row.hours += Math.max(0, b.e - b.s) / 3600000;
    let arr = byRow.get(b.rid);
    if (!arr) { arr = []; byRow.set(b.rid, arr); }
    arr.push(b);
  }
  for (const arr of byRow.values()) arr.sort((a, b) => a.s - b.s);

  // Lane: due barre che si sovrappongono nella stessa risorsa vanno su due
  // righe interne. Calcolato una volta qui (greedy sul primo lane libero),
  // non a ogni frame come lo stacking di vis.
  for (const arr of byRow.values()) {
    const laneEnds = [];
    for (const b of arr) {
      let lane = 0;
      while (lane < laneEnds.length && laneEnds[lane] > b.s) lane++;
      laneEnds[lane] = b.e;
      b.lane = lane;
    }
  }
  for (const row of rows) {
    const arr = byRow.get(row.id);
    row.lanes = arr ? (Math.max(...arr.map(b => b.lane)) + 1) : 1;
  }

  st.rows = rows;
  st.byRow = byRow;

  // Indisponibilità: ferie/malattia = blocco hard, festività = conferma.
  const hard = new Set();
  const holidays = new Set();
  for (const u of (unav || [])) {
    if (!u || !u.start_date || !u.end_date) continue;
    const s = _pcParseDayKey(u.start_date);
    const e = _pcParseDayKey(u.end_date);
    if (isNaN(s.getTime()) || isNaN(e.getTime())) continue;
    if (u.kind === 'holiday') {
      for (let d = new Date(s); d <= e; d = _pcAddDays(d, 1)) holidays.add(_pcDayKey(d));
      continue;
    }
    if (u.kind === 'weekend') continue;
    if (u.status && u.status !== 'approved') continue;
    for (let d = new Date(s); d <= e; d = _pcAddDays(d, 1)) {
      hard.add(u.resource_id + '|' + _pcDayKey(d));
    }
  }
  st.hard = hard;
  st.holidays = holidays;
}

// ── Canvas, layout, paint ───────────────────────────────────────────────────

function _pcEnsureCanvas(host) {
  if (host.querySelector('canvas')) return;
  host.innerHTML = '';
  window._pcState.bound = false;   // i listener vecchi stavano sul canvas rimosso
  host.style.position = 'relative';
  const cv = document.createElement('canvas');
  cv.id = 'pc-canvas';
  cv.style.cssText = 'display:block; width:100%; height:100%; cursor:default;';
  host.appendChild(cv);
  const tip = document.createElement('div');
  tip.id = 'pc-tip';
  tip.className = 'pc-tip';
  tip.hidden = true;
  host.appendChild(tip);
}

function _pcVisibleRows() {
  const st = window._pcState;
  return st.hideEmpty ? st.rows.filter(r => r.count > 0) : st.rows;
}

function _pcRowTops(rows) {
  // Altezza variabile per numero di lane: una risorsa con sovrapposizioni
  // occupa più spazio invece di nascondere barre.
  const tops = new Array(rows.length);
  let y = 0;
  for (let i = 0; i < rows.length; i++) {
    tops[i] = y;
    y += Math.max(1, rows[i].lanes || 1) * PC_ROW_H;
  }
  return { tops, total: y };
}

function _pcInvalidate() {
  const st = window._pcState;
  st.dirty = true;
  if (st.raf) return;
  st.raf = requestAnimationFrame(() => {
    st.raf = 0;
    if (!st.dirty) return;
    st.dirty = false;
    _pcPaint();
  });
}

function _pcPaint() {
  const st = window._pcState;
  const host = document.getElementById('pc-host');
  const cv = document.getElementById('pc-canvas');
  if (!host || !cv) return;

  const dpr = window.devicePixelRatio || 1;
  const w = host.clientWidth;
  const h = host.clientHeight;
  if (!w || !h) return;
  if (cv.width !== Math.round(w * dpr) || cv.height !== Math.round(h * dpr)) {
    cv.width = Math.round(w * dpr);
    cv.height = Math.round(h * dpr);
  }
  const ctx = cv.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  const T = _pcTheme(cv);

  ctx.clearRect(0, 0, w, h);
  ctx.fillStyle = T.card;
  ctx.fillRect(0, 0, w, h);

  const plotX = PC_GUTTER_W;
  const plotW = Math.max(10, w - plotX);
  const plotY = PC_HEADER_H;
  const plotH = Math.max(10, h - plotY);
  const t0 = st.from.getTime();
  const span = Math.max(1, st.to.getTime() - t0);
  const xOf = (ms) => plotX + ((ms - t0) / span) * plotW;
  const msOf = (x) => t0 + ((x - plotX) / plotW) * span;

  const rows = _pcVisibleRows();
  const { tops, total } = _pcRowTops(rows);
  st.scrollY = Math.max(0, Math.min(st.scrollY, Math.max(0, total - plotH)));
  st._layout = { plotX, plotW, plotY, plotH, rows, tops, total, xOf, msOf, w, h };

  _pcPaintBackground(ctx, T);
  _pcPaintRows(ctx, T);
  _pcPaintBars(ctx, T);
  _pcPaintDragGhost(ctx);
  _pcPaintHeader(ctx, T);
  _pcPaintGutter(ctx, T);
  _pcPaintScrollbar(ctx, T);
  _pcPaintNotice(ctx, T);
  _pcUpdateStatusBar();
}

// Granularità delle tacche in funzione dello span: ore → giorni → settimane
// → mesi. Senza questo, a 3 mesi si disegnerebbero 2.200 linee.
function _pcTicks() {
  const st = window._pcState;
  const days = _pcSpanMs() / 86400000;
  const out = [];
  const push = (d, label, major) => out.push({ t: d.getTime(), label, major });

  if (days <= 2) {
    const d = new Date(st.from); d.setMinutes(0, 0, 0);
    while (d <= st.to) {
      push(d, _pcPad2(d.getHours()) + ':00', d.getHours() === 0);
      d.setHours(d.getHours() + (days <= 1 ? 1 : 3));
    }
  } else if (days <= 70) {
    const d = _pcStartOfDay(st.from);
    while (d <= st.to) {
      push(d, d.toLocaleDateString('it-IT', { day: 'numeric', month: days <= 10 ? 'short' : undefined }),
           d.getDay() === 1);
      d.setDate(d.getDate() + 1);
    }
  } else if (days <= 200) {
    const d = _pcStartOfDay(st.from);
    d.setDate(d.getDate() - ((d.getDay() + 6) % 7));   // lunedì
    while (d <= st.to) {
      push(d, d.toLocaleDateString('it-IT', { day: 'numeric', month: 'short' }), d.getDate() <= 7);
      d.setDate(d.getDate() + 7);
    }
  } else {
    const d = new Date(st.from.getFullYear(), st.from.getMonth(), 1);
    while (d <= st.to) {
      push(d, d.toLocaleDateString('it-IT', { month: 'short', year: '2-digit' }), d.getMonth() === 0);
      d.setMonth(d.getMonth() + 1);
    }
  }
  return out;
}

function _pcPaintBackground(ctx, T) {
  const st = window._pcState;
  const L = st._layout;
  ctx.save();
  ctx.beginPath();
  ctx.rect(L.plotX, L.plotY, L.plotW, L.plotH);
  ctx.clip();

  // Weekend + festività: bande verticali sotto tutto.
  const days = _pcSpanMs() / 86400000;
  if (days <= 200) {
    const d = _pcStartOfDay(st.from);
    while (d <= st.to) {
      const dow = d.getDay();
      const key = _pcDayKey(d);
      const isHol = st.holidays.has(key);
      if (dow === 0 || dow === 6 || isHol) {
        const x1 = L.xOf(d.getTime());
        const x2 = L.xOf(_pcAddDays(d, 1).getTime());
        ctx.fillStyle = isHol ? 'rgba(239,68,68,0.10)' : 'rgba(255,255,255,0.055)';
        ctx.fillRect(x1, L.plotY, Math.max(1, x2 - x1), L.plotH);
      }
      d.setDate(d.getDate() + 1);
    }
  }

  // Griglia verticale.
  for (const tk of _pcTicks()) {
    const x = Math.round(L.xOf(tk.t)) + 0.5;
    ctx.strokeStyle = tk.major ? 'rgba(255,255,255,0.13)' : 'rgba(255,255,255,0.05)';
    ctx.beginPath();
    ctx.moveTo(x, L.plotY);
    ctx.lineTo(x, L.plotY + L.plotH);
    ctx.stroke();
  }

  // Linea "adesso".
  const nowX = L.xOf(Date.now());
  if (nowX >= L.plotX && nowX <= L.plotX + L.plotW) {
    ctx.strokeStyle = '#f87171';
    ctx.lineWidth = 1.5;
    ctx.beginPath();
    ctx.moveTo(Math.round(nowX) + 0.5, L.plotY);
    ctx.lineTo(Math.round(nowX) + 0.5, L.plotY + L.plotH);
    ctx.stroke();
    ctx.lineWidth = 1;
  }
  ctx.restore();
}

function _pcPaintRows(ctx, T) {
  const st = window._pcState;
  const L = st._layout;
  ctx.save();
  ctx.beginPath();
  ctx.rect(L.plotX, L.plotY, L.plotW, L.plotH);
  ctx.clip();
  for (let i = 0; i < L.rows.length; i++) {
    const y = L.plotY + L.tops[i] - st.scrollY;
    const hgt = Math.max(1, L.rows[i].lanes || 1) * PC_ROW_H;
    if (y + hgt < L.plotY || y > L.plotY + L.plotH) continue;   // fuori viewport
    if (i % 2 === 1) {
      ctx.fillStyle = 'rgba(255,255,255,0.016)';
      ctx.fillRect(L.plotX, y, L.plotW, hgt);
    }
    ctx.strokeStyle = 'rgba(255,255,255,0.055)';
    ctx.beginPath();
    ctx.moveTo(L.plotX, Math.round(y + hgt) + 0.5);
    ctx.lineTo(L.plotX + L.plotW, Math.round(y + hgt) + 0.5);
    ctx.stroke();
  }
  ctx.restore();
}

function _pcBarColor(b, row) {
  const st = window._pcState;
  if (st.colorBy === 'state') {
    return { tentative: '#9ca3af', confirmed: '#6272f5', in_progress: '#fb923c',
             done: '#10b981', not_done: '#ef4444' }[b.st] || '#6272f5';
  }
  if (st.colorBy === 'project') {
    const meta = st.bk[b.bid];
    return _pcHashColor(meta && (meta.p != null ? 'p' + meta.p : meta.j) || 'interno');
  }
  return row.color || '#6272f5';
}

// Prima barra con e > from: le barre di una riga sono ordinate per start, ma
// possono sovrapporsi, quindi la ricerca binaria trova il punto di partenza e
// si risale di qualche posizione per non perdere quelle lunghe.
function _pcFirstIndex(arr, fromMs) {
  let lo = 0, hi = arr.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (arr[mid].s < fromMs) lo = mid + 1; else hi = mid;
  }
  let i = lo;
  while (i > 0 && arr[i - 1].e > fromMs) i--;
  return i;
}

function _pcPaintBars(ctx, T) {
  const st = window._pcState;
  const L = st._layout;
  const fromMs = st.from.getTime();
  const toMs = st.to.getTime();
  ctx.save();
  ctx.beginPath();
  ctx.rect(L.plotX, L.plotY, L.plotW, L.plotH);
  ctx.clip();
  ctx.textBaseline = 'middle';
  ctx.font = '11px system-ui, -apple-system, Segoe UI, sans-serif';

  let drawn = 0;
  for (let i = 0; i < L.rows.length; i++) {
    const row = L.rows[i];
    const rowY = L.plotY + L.tops[i] - st.scrollY;
    const rowH = Math.max(1, row.lanes || 1) * PC_ROW_H;
    if (rowY + rowH < L.plotY || rowY > L.plotY + L.plotH) continue;
    const arr = st.byRow.get(row.id);
    if (!arr || !arr.length) continue;

    for (let k = _pcFirstIndex(arr, fromMs); k < arr.length; k++) {
      const b = arr[k];
      if (b.s > toMs) break;
      if (b.e < fromMs) continue;
      const x1 = Math.max(L.plotX - 2, L.xOf(b.s));
      const x2 = Math.min(L.plotX + L.plotW + 2, L.xOf(b.e));
      const bw = Math.max(2, x2 - x1);
      const by = rowY + (b.lane || 0) * PC_ROW_H + (PC_ROW_H - PC_BAR_H) / 2;

      const hovered = st.hover && st.hover.aid === b.aid;
      const fill = _pcBarColor(b, row);
      ctx.globalAlpha = (b.st === 'tentative') ? 0.72 : 1;
      _pcRoundRect(ctx, x1, by, bw, PC_BAR_H, 3);
      ctx.fillStyle = fill;
      ctx.fill();

      // Banda sinistra: lock viola > cross-reparto ambra > stato.
      let band = null;
      if (b.fl & PC_FLAG_LOCK) band = '#a855f7';
      else if (b.fl & PC_FLAG_CROSS) band = '#f59e0b';
      else band = PC_STATE_BAND[b.st];
      if (band && bw > 6) {
        ctx.fillStyle = band;
        ctx.fillRect(x1, by, 3, PC_BAR_H);
      }
      if (b.st === 'tentative') {
        ctx.strokeStyle = 'rgba(255,255,255,0.65)';
        ctx.setLineDash([3, 2]);
        _pcRoundRect(ctx, x1 + 0.5, by + 0.5, bw - 1, PC_BAR_H - 1, 3);
        ctx.stroke();
        ctx.setLineDash([]);
      }
      if (hovered) {
        ctx.strokeStyle = '#ffffff';
        ctx.lineWidth = 1.5;
        _pcRoundRect(ctx, x1 + 0.5, by + 0.5, bw - 1, PC_BAR_H - 1, 3);
        ctx.stroke();
        ctx.lineWidth = 1;
      }
      ctx.globalAlpha = 1;

      // Etichetta: progressiva. Tanto spazio → codice + lavorazione; poco
      // spazio → solo il codice job; pochissimo → niente (il tooltip resta).
      if (bw > 26) {
        const meta = st.bk[b.bid] || {};
        const glyph = PC_STATE_GLYPH[b.st] || '';
        const full = (meta.j ? meta.j + ' · ' : '') + (meta.l || '');
        const label = (glyph ? glyph + ' ' : '')
          + (bw > 110 ? full : (meta.j || meta.l || ''));
        ctx.save();
        ctx.beginPath();
        ctx.rect(x1 + 5, by, bw - 10, PC_BAR_H);
        ctx.clip();
        ctx.fillStyle = 'rgba(0,0,0,0.78)';
        ctx.fillText(label, x1 + 7, by + PC_BAR_H / 2 + 1);
        ctx.fillStyle = '#ffffff';
        ctx.fillText(label, x1 + 6, by + PC_BAR_H / 2);
        ctx.restore();
      }
      drawn++;
    }
  }
  ctx.restore();
  st._drawn = drawn;
}

function _pcRoundRect(ctx, x, y, w, h, r) {
  const rr = Math.min(r, w / 2, h / 2);
  ctx.beginPath();
  ctx.moveTo(x + rr, y);
  ctx.arcTo(x + w, y, x + w, y + h, rr);
  ctx.arcTo(x + w, y + h, x, y + h, rr);
  ctx.arcTo(x, y + h, x, y, rr);
  ctx.arcTo(x, y, x + w, y, rr);
  ctx.closePath();
}

function _pcPaintHeader(ctx, T) {
  const st = window._pcState;
  const L = st._layout;
  ctx.save();
  ctx.fillStyle = T.card;
  ctx.fillRect(0, 0, L.w, PC_HEADER_H);
  ctx.beginPath();
  ctx.rect(L.plotX, 0, L.plotW, PC_HEADER_H);
  ctx.clip();
  ctx.textBaseline = 'middle';

  const days = _pcSpanMs() / 86400000;
  // Riga alta: mese/anno. Riga bassa: tacca.
  if (days > 2) {
    const d = new Date(st.from.getFullYear(), st.from.getMonth(), 1);
    ctx.font = '600 11px system-ui, -apple-system, Segoe UI, sans-serif';
    while (d <= st.to) {
      const x = L.xOf(Math.max(d.getTime(), st.from.getTime()));
      ctx.fillStyle = T.text2;
      ctx.fillText(d.toLocaleDateString('it-IT', { month: 'long', year: 'numeric' }), x + 6, 14);
      d.setMonth(d.getMonth() + 1);
    }
  }
  ctx.font = '11px system-ui, -apple-system, Segoe UI, sans-serif';
  for (const tk of _pcTicks()) {
    const x = L.xOf(tk.t);
    ctx.fillStyle = tk.major ? T.text : T.text3;
    ctx.fillText(tk.label, x + 4, PC_HEADER_H - 13);
  }
  ctx.restore();

  ctx.strokeStyle = T.border;
  ctx.beginPath();
  ctx.moveTo(0, PC_HEADER_H + 0.5);
  ctx.lineTo(L.w, PC_HEADER_H + 0.5);
  ctx.stroke();
}

function _pcPaintGutter(ctx, T) {
  const st = window._pcState;
  const L = st._layout;
  ctx.save();
  ctx.fillStyle = T.card;
  ctx.fillRect(0, PC_HEADER_H, PC_GUTTER_W, L.h - PC_HEADER_H);
  ctx.beginPath();
  ctx.rect(0, L.plotY, PC_GUTTER_W, L.plotH);
  ctx.clip();
  ctx.textBaseline = 'middle';

  for (let i = 0; i < L.rows.length; i++) {
    const row = L.rows[i];
    const y = L.plotY + L.tops[i] - st.scrollY;
    const hgt = Math.max(1, row.lanes || 1) * PC_ROW_H;
    if (y + hgt < L.plotY || y > L.plotY + L.plotH) continue;
    ctx.fillStyle = row.color || '#6272f5';
    ctx.fillRect(0, y + 4, 3, hgt - 8);
    ctx.font = '600 12px system-ui, -apple-system, Segoe UI, sans-serif';
    ctx.fillStyle = T.text;
    _pcClippedText(ctx, row.name, 10, y + (row.count ? 13 : hgt / 2), PC_GUTTER_W - 60);
    if (row.count) {
      ctx.font = '10px system-ui, -apple-system, Segoe UI, sans-serif';
      ctx.fillStyle = T.text3;
      const sub = (row.role ? row.role + ' · ' : '') + `${row.count} · ${row.hours.toFixed(0)}h`;
      _pcClippedText(ctx, sub, 10, y + 26, PC_GUTTER_W - 20);
    }
    ctx.strokeStyle = 'rgba(255,255,255,0.055)';
    ctx.beginPath();
    ctx.moveTo(0, Math.round(y + hgt) + 0.5);
    ctx.lineTo(PC_GUTTER_W, Math.round(y + hgt) + 0.5);
    ctx.stroke();
  }
  ctx.restore();

  ctx.strokeStyle = T.border;
  ctx.beginPath();
  ctx.moveTo(PC_GUTTER_W + 0.5, 0);
  ctx.lineTo(PC_GUTTER_W + 0.5, L.h);
  ctx.stroke();
}

function _pcClippedText(ctx, text, x, y, maxW) {
  let s = String(text == null ? '' : text);
  if (ctx.measureText(s).width <= maxW) { ctx.fillText(s, x, y); return; }
  while (s.length > 1 && ctx.measureText(s + '…').width > maxW) s = s.slice(0, -1);
  ctx.fillText(s + '…', x, y);
}

function _pcPaintScrollbar(ctx, T) {
  const st = window._pcState;
  const L = st._layout;
  if (L.total <= L.plotH) return;
  const trackH = L.plotH;
  const thumbH = Math.max(24, trackH * (L.plotH / L.total));
  const maxScroll = L.total - L.plotH;
  const ty = L.plotY + (st.scrollY / maxScroll) * (trackH - thumbH);
  ctx.fillStyle = 'rgba(255,255,255,0.06)';
  _pcRoundRect(ctx, L.w - 8, L.plotY, 6, trackH, 3);
  ctx.fill();
  ctx.fillStyle = 'rgba(255,255,255,0.38)';
  _pcRoundRect(ctx, L.w - 8, ty, 6, thumbH, 3);
  ctx.fill();
}

// Banner su due casi che altrimenti si vedrebbero identici: fetch fallito e
// finestra senza lavoro pianificato.
function _pcPaintNotice(ctx, T) {
  const st = window._pcState;
  const L = st._layout;
  const empty = !st.error && st.bars.length === 0;
  if (!st.error && !empty) return;
  const msg = st.error || 'Nessun booking in questo periodo.';
  const w = Math.min(L.plotW - 40, 560);
  const x = L.plotX + (L.plotW - w) / 2;
  const y = L.plotY + 24;

  ctx.save();
  ctx.font = '12px system-ui, -apple-system, Segoe UI, sans-serif';
  const words = String(msg).split(' ');
  const lines = [];
  let line = '';
  for (const word of words) {
    const next = line ? line + ' ' + word : word;
    if (ctx.measureText(next).width > w - 28 && line) { lines.push(line); line = word; }
    else line = next;
  }
  if (line) lines.push(line);

  const h = 20 + lines.length * 17;
  ctx.fillStyle = st.error ? 'rgba(127,29,29,0.94)' : 'rgba(22,26,43,0.94)';
  _pcRoundRect(ctx, x, y, w, h, 6);
  ctx.fill();
  ctx.strokeStyle = st.error ? '#ef4444' : T.border;
  ctx.stroke();
  ctx.fillStyle = st.error ? '#fecaca' : T.text2;
  ctx.textBaseline = 'middle';
  lines.forEach((ln, i) => ctx.fillText(ln, x + 14, y + 18 + i * 17));
  ctx.restore();
}

function _pcSetStatus(msg) {
  const el = document.getElementById('pc-status');
  if (el) el.textContent = msg;
}

function _pcUpdateStatusBar() {
  const st = window._pcState;
  const lbl = document.getElementById('pc-range-label');
  if (lbl) {
    const f = d => d.toLocaleDateString('it-IT', { day: 'numeric', month: 'short', year: '2-digit' });
    lbl.textContent = `${f(st.from)} – ${f(st.to)}`;
  }
  if (st.error) return;          // il messaggio d'errore resta in chiaro
  const rows = _pcVisibleRows();
  const visible = st._drawn || 0;
  _pcSetStatus(`${st.bars.length} assegnazioni caricate · ${visible} disegnate · ${rows.length} risorse`);
}

// ── Hit-test e interazioni ──────────────────────────────────────────────────

function _pcBarAt(px, py) {
  const st = window._pcState;
  const L = st._layout;
  if (!L || px < L.plotX || py < L.plotY) return null;
  const yIn = py - L.plotY + st.scrollY;
  let idx = -1;
  for (let i = 0; i < L.rows.length; i++) {
    const hgt = Math.max(1, L.rows[i].lanes || 1) * PC_ROW_H;
    if (yIn >= L.tops[i] && yIn < L.tops[i] + hgt) { idx = i; break; }
  }
  if (idx < 0) return null;
  const row = L.rows[idx];
  const arr = st.byRow.get(row.id);
  if (!arr) return null;
  const lane = Math.floor((yIn - L.tops[idx]) / PC_ROW_H);
  const ms = L.msOf(px);
  for (let k = _pcFirstIndex(arr, st.from.getTime()); k < arr.length; k++) {
    const b = arr[k];
    if (b.s > L.msOf(px + 40)) break;
    if ((b.lane || 0) !== lane) continue;
    // Tolleranza: una barra sotto i 4px resterebbe altrimenti incliccabile.
    const x1 = L.xOf(b.s), x2 = L.xOf(b.e);
    if (px >= x1 - 2 && px <= Math.max(x2, x1 + 4) + 2) return { bar: b, row, rowIndex: idx };
  }
  return null;
}

function _pcRowAtY(py) {
  const st = window._pcState;
  const L = st._layout;
  if (!L) return null;
  const yIn = py - L.plotY + st.scrollY;
  for (let i = 0; i < L.rows.length; i++) {
    const hgt = Math.max(1, L.rows[i].lanes || 1) * PC_ROW_H;
    if (yIn >= L.tops[i] && yIn < L.tops[i] + hgt) return L.rows[i];
  }
  return null;
}

function _pcCanvasPos(ev) {
  const cv = document.getElementById('pc-canvas');
  const r = cv.getBoundingClientRect();
  return { x: ev.clientX - r.left, y: ev.clientY - r.top };
}

function _pcBind() {
  const st = window._pcState;
  const host = document.getElementById('pc-host');
  const cv = document.getElementById('pc-canvas');
  if (!host || !cv || st.bound) return;
  st.bound = true;

  cv.addEventListener('wheel', (ev) => {
    const L = st._layout;
    if (!L) return;
    if (ev.ctrlKey || ev.metaKey) {
      ev.preventDefault();
      const { x } = _pcCanvasPos(ev);
      const r = Math.max(0, Math.min(1, (x - L.plotX) / L.plotW));
      pcZoomBy(ev.deltaY > 0 ? 1.25 : 0.8, r);
      return;
    }
    if (ev.shiftKey) {
      ev.preventDefault();
      const step = _pcSpanMs() * 0.12 * (ev.deltaY > 0 ? 1 : -1);
      st.from = new Date(st.from.getTime() + step);
      st.to = new Date(st.to.getTime() + step);
      pcRender();
      return;
    }
    // Scroll verticale: preventDefault solo se c'è davvero dove scorrere,
    // altrimenti la pagina resta bloccata sotto il canvas.
    const maxScroll = Math.max(0, L.total - L.plotH);
    if (maxScroll <= 0) return;
    const next = Math.max(0, Math.min(maxScroll, st.scrollY + ev.deltaY));
    if (next !== st.scrollY) {
      ev.preventDefault();
      st.scrollY = next;
      _pcInvalidate();
    }
  }, { passive: false });

  cv.addEventListener('mousemove', (ev) => {
    const { x, y } = _pcCanvasPos(ev);
    if (st.drag) return _pcDragMove(ev, x, y);
    const hit = _pcBarAt(x, y);
    const prev = st.hover;
    st.hover = hit ? hit.bar : null;
    cv.style.cursor = hit ? 'grab' : (x > PC_GUTTER_W ? 'crosshair' : 'default');
    if ((prev && prev.aid) !== (st.hover && st.hover.aid)) {
      _pcInvalidate();
      _pcTooltip(hit, ev);
    } else if (hit) {
      _pcTooltipMove(ev);
    }
  });

  cv.addEventListener('mouseleave', () => {
    st.hover = null;
    _pcTooltip(null);
    _pcInvalidate();
  });

  cv.addEventListener('mousedown', (ev) => {
    if (ev.button !== 0) return;
    const { x, y } = _pcCanvasPos(ev);
    if (x < PC_GUTTER_W) return;
    const hit = _pcBarAt(x, y);
    if (hit) {
      st.drag = {
        mode: 'bar', bar: hit.bar, row: hit.row,
        x0: x, y0: y, moved: false, dMs: 0, targetRow: hit.row,
      };
    } else {
      st.drag = { mode: 'pan', x0: x, y0: y, from0: st.from, to0: st.to, scroll0: st.scrollY, moved: false };
    }
    _pcTooltip(null);
  });

  if (window._pcGlobalBound) return;
  window._pcGlobalBound = true;

  window.addEventListener('mouseup', () => {
    const d = st.drag;
    if (!d) return;
    st.drag = null;
    const cvEl = document.getElementById('pc-canvas');
    if (cvEl) cvEl.style.cursor = 'default';
    if (d.mode === 'bar') {
      if (!d.moved) {
        if (typeof todoOpenDetail === 'function') todoOpenDetail(Number(d.bar.bid));
      } else {
        _pcCommitMove(d);
      }
    }
    _pcInvalidate();
  });

  window.addEventListener('resize', () => _pcInvalidate());

  // Ridisegno quando il contenitore cambia taglia (sidebar filtri che si apre
  // e chiude): senza questo il canvas resta alla vecchia larghezza. L'host è
  // lo stesso nodo per tutta la sessione, quindi un observer solo.
  if (typeof ResizeObserver === 'function') {
    st._ro = new ResizeObserver(() => _pcInvalidate());
    st._ro.observe(host);
  }
}

function _pcDragMove(ev, x, y) {
  const st = window._pcState;
  const d = st.drag;
  const L = st._layout;
  if (!d || !L) return;
  const dx = x - d.x0;
  const dy = y - d.y0;
  if (!d.moved && Math.abs(dx) < 3 && Math.abs(dy) < 3) return;
  d.moved = true;

  if (d.mode === 'pan') {
    const perPx = _pcSpanMs() / L.plotW;
    st.from = new Date(d.from0.getTime() - dx * perPx);
    st.to = new Date(d.to0.getTime() - dx * perPx);
    const maxScroll = Math.max(0, L.total - L.plotH);
    st.scrollY = Math.max(0, Math.min(maxScroll, d.scroll0 - dy));
    pcRender();
    return;
  }

  // Drag barra: snap a 15 minuti sotto i 3 giorni di vista, al giorno sopra.
  const perPx = _pcSpanMs() / L.plotW;
  const rawMs = dx * perPx;
  const snap = (_pcSpanMs() / 86400000 <= 3) ? 15 * 60000 : 86400000;
  d.dMs = Math.round(rawMs / snap) * snap;
  const tgt = _pcRowAtY(y);
  d.targetRow = tgt || d.row;
  const cv = document.getElementById('pc-canvas');
  if (cv) cv.style.cursor = 'grabbing';
  _pcInvalidate();
}

// Il ghost è disegnato subito dopo il frame corrente: niente DOM, solo un
// rettangolo tratteggiato sopra il canvas già dipinto.
function _pcPaintDragGhost(ctx) {
  const st = window._pcState;
  const d = st.drag;
  const L = st._layout;
  if (!d || d.mode !== 'bar' || !d.moved || !L) return;
  const idx = L.rows.indexOf(d.targetRow);
  if (idx < 0) return;
  const y = L.plotY + L.tops[idx] - st.scrollY + (PC_ROW_H - PC_BAR_H) / 2;
  const x1 = L.xOf(d.bar.s + d.dMs);
  const x2 = L.xOf(d.bar.e + d.dMs);
  ctx.save();
  ctx.beginPath();
  ctx.rect(L.plotX, L.plotY, L.plotW, L.plotH);
  ctx.clip();
  ctx.setLineDash([4, 3]);
  ctx.strokeStyle = '#ffffff';
  ctx.lineWidth = 1.5;
  _pcRoundRect(ctx, x1, y, Math.max(3, x2 - x1), PC_BAR_H, 3);
  ctx.stroke();
  ctx.setLineDash([]);
  ctx.restore();
}

async function _pcCommitMove(d) {
  const st = window._pcState;
  const bar = d.bar;
  const sameRow = d.targetRow.id === bar.rid;
  if (!d.dMs && sameRow) return;

  const ns = new Date(bar.s + d.dMs);
  const ne = new Date(bar.e + d.dMs);
  const tgtDay = _pcDayKey(ns);

  // Guardia 1 — ferie/malattia sulla risorsa di destinazione: blocco hard.
  if (st.hard.has(d.targetRow.id + '|' + tgtDay)) {
    _pcToast('Risorsa non disponibile in questo giorno (ferie/malattia).', 'error');
    return pcRender(true);
  }
  // Guardia 2 — festività: conferma.
  if (st.holidays.has(tgtDay)) {
    if (!confirm('Il ' + ns.toLocaleDateString('it-IT', { weekday: 'long', day: 'numeric', month: 'long' })
                 + ' è un giorno festivo. Spostare comunque?')) return pcRender(true);
  }
  // Guardia 3 — cambio risorsa su reparto diverso dalla lavorazione.
  if (!sameRow) {
    const meta = st.bk[bar.bid] || {};
    if (meta.d && d.targetRow.deptId && meta.d !== d.targetRow.deptId) {
      if (!confirm('Attenzione: reparto del task diverso dal reparto della risorsa di destinazione.\n\n'
                   + 'Spostare su “' + d.targetRow.name + '”?')) return pcRender(true);
    } else if (!confirm('Spostare il booking su “' + d.targetRow.name + '”?')) {
      return pcRender(true);
    }
  }

  const fd = new FormData();
  fd.append('start_datetime', _pcFmtLocalInput(ns));
  fd.append('end_datetime', _pcFmtLocalInput(ne));
  if (!sameRow) fd.append('resource_id', String(d.targetRow.id));

  try {
    await api('PUT', '/planning/api/booking-assignments/' + bar.aid, fd);
    const parts = [];
    if (d.dMs) parts.push('spostato');
    if (!sameRow) parts.push('riassegnato a ' + d.targetRow.name);
    _pcToast('Booking ' + (parts.join(' · ') || 'aggiornato'), 'success');
  } catch (err) {
    if (!(err && err._toastShown)) {
      _pcToast('Spostamento non riuscito: ' + ((err && err.message) || err), 'error');
    }
  } finally {
    pcRender(true);   // refetch: l'autorità è il server
  }
}

// ── Tooltip (un solo nodo DOM, riusato) ─────────────────────────────────────

function _pcTooltip(hit, ev) {
  const tip = document.getElementById('pc-tip');
  if (!tip) return;
  if (!hit) { tip.hidden = true; return; }
  const st = window._pcState;
  const b = hit.bar;
  const meta = st.bk[b.bid] || {};
  const fmt = (ms) => new Date(ms).toLocaleString('it-IT',
    { weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
  const hours = Math.max(0, b.e - b.s) / 3600000;
  const esc = (s) => (typeof escapeHtml === 'function') ? escapeHtml(String(s == null ? '' : s))
    : String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const badges = [];
  if (b.fl & PC_FLAG_CROSS) badges.push('⚠ reparto diverso');
  if (b.fl & PC_FLAG_LOCK) badges.push('🔒 periodo fatturato');
  if (b.fl & PC_FLAG_INTERNAL) badges.push('interno');
  if (meta.n > 1) badges.push(meta.n + ' risorse');

  tip.innerHTML =
    `<div class="pc-tip-title">${esc(meta.j ? meta.j + ' · ' : '')}${esc(meta.l || 'Booking')}</div>`
    + `<div class="pc-tip-row">${esc(hit.row.name)}</div>`
    + `<div class="pc-tip-row">${esc(fmt(b.s))} → ${esc(fmt(b.e))} · ${hours.toFixed(1)}h</div>`
    + `<div class="pc-tip-row pc-tip-state">${esc(PC_STATE_GLYPH[b.st] || '')} ${esc(b.st)}</div>`
    + (badges.length ? `<div class="pc-tip-row pc-tip-badges">${esc(badges.join(' · '))}</div>` : '')
    + '<div class="pc-tip-hint">Click per aprire · trascina per spostare</div>';
  tip.hidden = false;
  _pcTooltipMove(ev);
}

function _pcTooltipMove(ev) {
  const tip = document.getElementById('pc-tip');
  const host = document.getElementById('pc-host');
  if (!tip || tip.hidden || !host || !ev) return;
  const r = host.getBoundingClientRect();
  let x = ev.clientX - r.left + 14;
  let y = ev.clientY - r.top + 14;
  const tw = tip.offsetWidth, th = tip.offsetHeight;
  if (x + tw > r.width - 6) x = Math.max(6, ev.clientX - r.left - tw - 12);
  if (y + th > r.height - 6) y = Math.max(6, ev.clientY - r.top - th - 12);
  tip.style.left = x + 'px';
  tip.style.top = y + 'px';
}

// ── Toolbar ─────────────────────────────────────────────────────────────────

function pcToday() { pcNav(0); }

function pcSetColorBy(mode) {
  window._pcState.colorBy = mode || 'resource';
  try { localStorage.setItem('pc-color-by', window._pcState.colorBy); } catch (_) {}
  _pcInvalidate();
}

function pcToggleHideEmpty() {
  const cb = document.getElementById('pc-hide-empty');
  window._pcState.hideEmpty = !!(cb && cb.checked);
  try { localStorage.setItem('pc-hide-empty', window._pcState.hideEmpty ? '1' : '0'); } catch (_) {}
  _pcInvalidate();
}

function pcInitPrefs() {
  const st = window._pcState;
  try {
    st.hideEmpty = localStorage.getItem('pc-hide-empty') === '1';
    st.colorBy = localStorage.getItem('pc-color-by') || 'resource';
  } catch (_) { /* localStorage negato: default */ }
  const cb = document.getElementById('pc-hide-empty');
  if (cb) cb.checked = st.hideEmpty;
  const sel = document.getElementById('pc-color-by');
  if (sel) sel.value = st.colorBy;
}
