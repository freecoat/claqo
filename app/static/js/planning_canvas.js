/* v3.5.0-alpha.172.294 — Vista "Timeline (canvas)" — planning_canvas.js
 *
 * Sostituto strutturale di vis-timeline per /planning (unica timeline dalla
 * α.172.311, vis rimossa nella α.172.312). Il problema di vis non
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
 * shift+wheel = pan orizzontale, drag su vuoto = pan, drag su barra = sposta,
 * drag sul bordo = resize (α.172.297; Esc annulla il trascinamento)
 * (risorsa e/o tempo; la selezione intera se la barra è selezionata),
 * click = seleziona (Ctrl aggiunge, Shift intervallo), Shift+drag o tasto S =
 * area, doppio click = modal booking, tasto destro = menu. Selezione, bulk,
 * undo e copia/incolla passano dall'adattatore PlanningView (planning_page.js)
 * e sono condivisi con la vista vis (α.172.295). Stesse guardie della vista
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
  byAid: new Map(),    // assignment_id -> barra (lookup selezione/adattatore)
  sel: new Map(),      // assignment_id -> {aid,bid,rid,s,e,st} selezionati
  selAnchor: null,     // ultima barra cliccata (Shift+click = intervallo)
  areaMode: false,     // tasto S / bottone ⬚: drag sul vuoto = area
  pasteAt: null,       // {ms, rid} posizione del mouse in paste-mode
  look: null,          // cache delle preferenze ⚙ (vedi _pcLook)
  collapsed: new Set(),// id reparto chiusi (click sull'intestazione)
  // Fase 6 (α.172.298) — sfondi e milestone
  unav: new Map(),     // rid -> [{k, s, e, status, reason}] ferie/malattia/altro
  punches: new Map(),  // rid -> [{s, e, k, label, h}] timbrature (⚙ Mostra timbrature)
  punchesOn: null,     // valore della preferenza al momento del fetch
  milestones: [],      // [{id, day, s, e, lane, m}] dalla /projects/api/milestones-all
  msLanes: 0,
  showMs: true,        // toggle ⭐ Milestones
  tipKey: null,        // cosa mostra ora il tooltip (evita di ricostruirlo a ogni mousemove)
  // Fase 7 (α.172.299) — vista "Per progetto"
  groupBy: 'resource', // 'resource' | 'project' (stessa preferenza della vista vis)
  byJob: new Map(),    // 'j<job_id>' -> barre ordinate per start (lane in b.plane)
  jobRows: [],         // righe job: {id, job:true, ji, pid, name, role, projName, color, lanes}
};

// Barre di una riga e lane di una barra secondo il raggruppamento attivo:
// per risorsa stanno in byRow/b.lane, per progetto in byJob/b.plane.
function _pcRowBars(row) {
  const st = window._pcState;
  return (row.job ? st.byJob.get(row.id) : st.byRow.get(row.id)) || null;
}
function _pcLaneOf(b) {
  return (window._pcState.groupBy === 'project' ? b.plane : b.lane) || 0;
}
function _pcRowKeyOf(b) {
  return window._pcState.groupBy === 'project' ? b.prow : b.rid;
}

// Altezze/metriche in CSS px (il canvas è poi scalato per devicePixelRatio).
// α.172.296 — allineate al look della vista vis: riga risorsa 48px minimo,
// header reparto 38px, barre ~26px con angoli 9px come .vis-item.
const PC_ROW_MIN_H = 48;
const PC_LANE_H = 30;     // una lane in più per ogni sovrapposizione
const PC_BAR_H = 26;
const PC_BAR_R = 9;
const PC_HDR_H = 38;      // riga di intestazione reparto
const PC_HEADER_H = 44;
const PC_GUTTER_W = 200;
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
// Icona di stato all'inizio della barra, come .tl-state-icon nella vista vis.
const PC_STATE_ICON = {
  tentative:   { g: '⏳', c: '#fde68a', a: 1 },
  confirmed:   { g: '✓', c: '#6ee7b7', a: 0.85 },
  in_progress: { g: '▶', c: '#fb923c', a: 1 },
  done:        { g: '✅', c: '#6ee7b7', a: 1 },
  not_done:    { g: '✗', c: '#fca5a5', a: 1 },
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
    elev: v('--bg-elev', ''),
    indigo: v('--indigo', '#6272f5'),
  };
}

// Colore progetto: stessa funzione e stessa chiave (codice progetto) della
// vista vis, così un progetto ha lo stesso colore nelle due timeline.
function _pcHashColor(s) {
  if (typeof _tlHashColor === 'function') return _tlHashColor(String(s || ''));
  let h = 0;
  const str = String(s || '');
  for (let i = 0; i < str.length; i++) h = ((h << 5) - h + str.charCodeAt(i)) | 0;
  const P = ['#6272f5', '#22c55e', '#fb923c', '#a78bfa', '#f472b6', '#fbbf24',
             '#3b82f6', '#ef4444', '#14b8a6', '#eab308', '#8b5cf6', '#10b981'];
  return P[Math.abs(h) % P.length];
}

function _pcRgba(hex, a) {
  const m = String(hex || '#6272f5').replace('#', '').match(/.{1,2}/g);
  if (!m || m.length < 3) return `rgba(98,114,245,${a})`;
  return `rgba(${parseInt(m[0], 16)},${parseInt(m[1], 16)},${parseInt(m[2], 16)},${a})`;
}

function _pcContrastOn(hex) {
  if (typeof _tlContrastTextOn === 'function') return _tlContrastTextOn(hex);
  if (!hex || hex.length < 7) return '#fff';
  const yiq = (parseInt(hex.slice(1, 3), 16) * 299 + parseInt(hex.slice(3, 5), 16) * 587
               + parseInt(hex.slice(5, 7), 16) * 114) / 1000;
  return yiq >= 140 ? '#111827' : '#ffffff';
}

// ── Look (α.172.296) ────────────────────────────────────────────────────────
// La canvas legge le STESSE preferenze della vista vis: il pannello ⚙ "Look
// timeline" (localStorage mf_tl_prefs) e lo stile label risorse
// (mf_tl_res_label_style). Un cambio in una vista vale per entrambe:
// tlPrefsApply / tlSetResourceLabelStyle chiamano pcLookChanged().

const PC_FONT_FAMILIES = {
  'dm-sans': "'DM Sans', sans-serif",
  inter: "'Inter', system-ui, sans-serif",
  system: "-apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif",
  serif: "Georgia, 'Times New Roman', serif",
  mono: "'DM Mono', 'JetBrains Mono', Consolas, monospace",
};
const PC_TEXT_COLORS = {
  white: '#ffffff', soft: '#e8eaf3', amber: '#fbbf24', dark: '#1a1d2c', indigo: '#a8b3ff',
};
const PC_BG_COLORS = {
  dark: '#14171f', darker: '#0a0c12', warm: '#221c14', cool: '#11162a',
  forest: '#0f1a13', paper: '#e6e9f0',
};

function _pcIsLightColor(c) {
  const m = /^#?([0-9a-f]{6})$/i.exec(String(c || '').trim());
  if (m) {
    const n = parseInt(m[1], 16);
    return ((n >> 16) * 299 + ((n >> 8) & 255) * 587 + (n & 255) * 114) / 1000 > 150;
  }
  const r = /rgba?\((\d+),\s*(\d+),\s*(\d+)/.exec(String(c || ''));
  return r ? (r[1] * 299 + r[2] * 587 + r[3] * 114) / 1000 > 150 : false;
}

function pcLookChanged() {
  const st = window._pcState;
  st.look = null;
  // ⚙ "Mostra timbrature" cambia i DATI da scaricare, non solo il disegno.
  if (st.punchesOn !== null && st.punchesOn !== _pcPunchesPref()) {
    if (!_pcPunchesPref()) { st.punches = new Map(); st.punchesOn = false; }
    else { const host = document.getElementById('pc-host'); if (host && host.offsetParent) pcRender(true); }
  }
  _pcInvalidate();
}

function _pcLook(canvas) {
  const st = window._pcState;
  if (st.look) return st.look;
  const T = _pcTheme(canvas);
  let p = {};
  try { p = (typeof tlPrefsLoad === 'function') ? tlPrefsLoad() : {}; } catch (_) { p = {}; }
  let labelStyle = 'auto';
  try { labelStyle = localStorage.getItem('mf_tl_res_label_style') || 'auto'; } catch (_) {}

  const bg = PC_BG_COLORS[p.bg] || T.elev || T.card;
  const light = _pcIsLightColor(bg);
  const ink = light ? '0,0,0' : '255,255,255';
  const textPref = PC_TEXT_COLORS[p.text_color] || null;
  const family = PC_FONT_FAMILIES[p.font_family]
    || getComputedStyle(canvas).fontFamily || 'system-ui, -apple-system, Segoe UI, sans-serif';
  const accent = p.accent || 'indigo';

  st.look = {
    bg, light,
    ink: (a) => `rgba(${ink},${a})`,
    family,
    font: (size, weight) => `${weight || 400} ${size}px ${family}`,
    itemPx: parseFloat(p.font) || 11.5,
    itemText: textPref || '#ffffff',
    labelText: textPref || (p.bg === 'paper' ? '#1a1d2c' : T.text),
    subText: p.bg === 'paper' ? '#4a5068' : T.text2,
    axisText: textPref || (p.bg === 'paper' ? '#2a2e44' : T.text2),
    axisMajor: textPref || (p.bg === 'paper' ? '#4a55b8' : T.indigo),
    indigo: T.indigo,
    accent,
    labelStyle,
    anim: p.anim !== false,
    todayGlow: p.today_glow !== false,
    weekendBg: p.weekend_bg !== false,
  };
  return st.look;
}

// Colore e stile dell'intestazione reparto secondo "Accent reparto".
function _pcDeptAccent(look, dept) {
  if (look.accent === 'mono') return { line: '#9aa1b8', text: '#cdd5e8', tint: 'rgba(160,170,200,' };
  if (look.accent === 'dept' && dept && dept.color) {
    const c = dept.color;
    return { line: c, text: c, tint: _pcRgba(c, 1).replace(/,1\)$/, ',') };
  }
  return { line: look.indigo, text: look.indigo, tint: 'rgba(98,114,245,' };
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
  _pcRegisterView();
  _pcEnsureCanvas(host);
  _pcBind();

  // α.172.299 — un cambio di filtri nella sidebar arriva qui senza `force`
  // (setView → pcRender()): senza confrontare i filtri la canvas ridisegnava
  // i dati già caricati e reparto/progetto/stato/lavorazione restavano
  // ignorati finché il pan non usciva dalla finestra caricata.
  const sig = _pcFilterSig();
  if (!force && !_pcNeedsFetch() && sig === st.filterSig) { _pcInvalidate(); return; }
  st.filterSig = sig;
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
  // α.172.300 — ferie/festività: l'endpoint accetta UNA risorsa (un elenco = 422).
  if (fp.resource_id && !String(fp.resource_id).includes(',')) uq.set('resource_id', fp.resource_id);
  uq.set('from_date', _pcDayKey(wFrom));
  uq.set('to_date', _pcDayKey(wTo));
  uq.set('include_holidays', 'true');
  uq.set('include_weekends', 'false');

  // Timbrature solo con ⚙ "Mostra timbrature" attivo (come vis); milestone
  // solo col toggle ⭐. Un fetch fallito su questi due non blocca la vista.
  const punchesOn = _pcPunchesPref();
  const pq = new URLSearchParams({ from_date: _pcDayKey(wFrom), to_date: _pcDayKey(wTo) });
  if (fp.resource_id && !String(fp.resource_id).includes(',')) pq.set('resource_id', fp.resource_id);

  let payload = null, unav = [], extras = {};
  try {
    const res = await Promise.all([
      api('GET', '/planning/api/bookings/compact?' + q.toString()),
      api('GET', '/planning/api/unavailabilities?' + uq.toString()).catch(() => []),
      punchesOn ? api('GET', '/hr/api/punches?' + pq.toString()).catch(() => []) : Promise.resolve([]),
      st.showMs ? api('GET', '/projects/api/milestones-all?from_date=' + _pcDayKey(wFrom)
                         + '&to_date=' + _pcDayKey(wTo)).catch(() => []) : Promise.resolve([]),
    ]);
    payload = res[0];
    unav = Array.isArray(res[1]) ? res[1] : [];
    extras = { punches: Array.isArray(res[2]) ? res[2] : [], milestones: Array.isArray(res[3]) ? res[3] : [],
               punchesOn };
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
  _pcIngest(payload, unav, wFrom, wTo, extras);
  st.busy = false;
  if (st.pending) { st.pending = false; return pcRender(true); }
  _pcInvalidate();
}

// Firma di tutti i filtri che cambiano cosa si scarica o cosa si tiene.
function _pcFilterSig() {
  const fp = (typeof getFilterParams === 'function') ? (getFilterParams() || {}) : {};
  const stSel = document.getElementById('f-status');
  return JSON.stringify([
    fp,
    stSel ? stSel.value : '',
    (typeof _isHideNotDoneActive === 'function') && _isHideNotDoneActive(),
    (typeof tlSelectedLavorazioni === 'function') ? tlSelectedLavorazioni() : [],
    (typeof getTimeRangeFilter === 'function') ? getTimeRangeFilter() : null,
    (typeof tlGetResOrderMode === 'function') ? tlGetResOrderMode() : '',
  ]);
}

// Filtri che le altre viste applicano client-side dopo il fetch: "Stato
// booking" (#f-status) e "nascondi non fatte". Qui agiscono sulle barre —
// il payload compatto espone lo stato, quindi non serve il dettaglio.
// α.172.299 — anche "Tipo lavorazione" (prima la canvas lo ignorava): stessa
// funzione di vis sull'etichetta del payload compatto.
function _pcApplyClientFilters(bars, bk) {
  const sel = document.getElementById('f-status');
  const want = sel && sel.value ? sel.value : '';
  const hideNotDone = (typeof _isHideNotDoneActive === 'function') && _isHideNotDoneActive();
  const lav = (typeof tlSelectedLavorazioni === 'function') ? tlSelectedLavorazioni() : [];
  // α.172.312 — filtro "Orario da/a" (prima lo applicava solo la vista vis).
  const range = (typeof getTimeRangeFilter === 'function') ? getTimeRangeFilter() : null;
  if (!want && !hideNotDone && !lav.length && !range) return bars;
  return bars.filter(b => {
    if (want && b.st !== want) return false;
    if (hideNotDone && b.st === 'not_done') return false;
    if (lav.length && !tlLavorazioneMatches((bk[b.bid] || {}).l || '', lav)) return false;
    if (range && !assignmentInTimeRange(b.s, b.e, range)) return false;
    return true;
  });
}

// Trasforma il payload colonnare nelle strutture di disegno. Qui si paga
// l'unica allocazione per booking: dopo, pan/zoom non allocano più nulla.
function _pcIngest(payload, unav, wFrom, wTo, extras) {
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
  st.bk = payload.bk || {};
  st.bars = _pcApplyClientFilters(bars, st.bk);
  st.loadedFrom = wFrom;
  st.loadedTo = wTo;

  // Righe: seed risorse + eventuali risorse orfane presenti nei dati.
  let seed = (typeof RESOURCES_SEED !== 'undefined' && RESOURCES_SEED) ? RESOURCES_SEED : [];
  // α.172.312 — ordine risorse scelto nel modal "🔀 Ordina risorse"
  // (alfabetico / categoria / manuale), prima rispettato solo dalla vista vis.
  if (typeof _tlApplyResourceOrder === 'function') seed = _tlApplyResourceOrder(seed);
  const depts = (typeof DEPARTMENTS_SEED !== 'undefined' && DEPARTMENTS_SEED) ? DEPARTMENTS_SEED : [];
  const rows = [];
  const byId = new Map();
  for (const r of seed) {
    const dept = depts.find(x => x.id === r.dept);
    const row = {
      id: r.id, name: r.name || ('Risorsa #' + r.id), color: r.color || '#6272f5',
      role: r.role || '', type: r.type || '', deptId: r.dept || null, deptName: dept ? dept.name : '',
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

  // Badge "n/m" dei booking multi-risorsa: posizione per inizio, come
  // group_position lato server.
  const byBid = new Map();
  for (const b of st.bars) {
    let g = byBid.get(b.bid);
    if (!g) { g = []; byBid.set(b.bid, g); }
    g.push(b);
  }
  for (const g of byBid.values()) {
    if (g.length < 2) continue;
    g.sort((a, b) => a.s - b.s || a.aid - b.aid);
    g.forEach((b, i) => { b.gp = i + 1; });
  }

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

  // Fase 7 — righe per la vista "Per progetto": una per job (come vis), con
  // lane proprie (più risorse sullo stesso job nello stesso momento). I
  // booking senza job non hanno riga in questa vista, come in vis.
  const byJob = new Map();
  const jobRows = new Map();
  const projs = (typeof PROJECTS_SEED !== 'undefined' && PROJECTS_SEED) ? PROJECTS_SEED : [];
  for (const b of st.bars) {
    const meta = st.bk[b.bid] || {};
    if (!meta.ji) { b.prow = null; continue; }
    const id = 'j' + meta.ji;
    b.prow = id;
    let row = jobRows.get(id);
    if (!row) {
      const proj = meta.p != null ? projs.find(x => x.id === meta.p) : null;
      row = {
        id, job: true, ji: meta.ji, pid: meta.p,
        name: meta.t || meta.j || ('Job #' + meta.ji), role: meta.j || '',
        projName: proj ? (proj.title || proj.code) : ('Progetto #' + meta.p),
        projCode: proj ? proj.code : '',
        color: _pcHashColor((proj && proj.code) || ('p' + (meta.p != null ? meta.p : 'X'))),
        count: 0, hours: 0,
      };
      jobRows.set(id, row);
    }
    row.count += 1;
    row.hours += Math.max(0, b.e - b.s) / 3600000;
    let arr = byJob.get(id);
    if (!arr) { arr = []; byJob.set(id, arr); }
    arr.push(b);
  }
  for (const [id, arr] of byJob) {
    arr.sort((a, b) => a.s - b.s);
    const laneEnds = [];
    for (const b of arr) {
      let lane = 0;
      while (lane < laneEnds.length && laneEnds[lane] > b.s) lane++;
      laneEnds[lane] = b.e;
      b.plane = lane;
    }
    jobRows.get(id).lanes = laneEnds.length || 1;
  }
  st.byJob = byJob;
  st.jobRows = [...jobRows.values()];

  st.rows = rows;
  st.byRow = byRow;
  st.byAid = new Map(st.bars.map(b => [b.aid, b]));
  _pcSelReconcile(wFrom, wTo);

  // Indisponibilità: ferie/malattia = blocco hard, festività = conferma.
  const hard = new Set();
  const holidays = new Set();
  const unavByRow = new Map();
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
    // Sfondo sulla riga: tutte le indisponibilità della risorsa (anche in
    // attesa, come vis); il blocco hard solo per ferie/malattia approvate.
    if (u.resource_id) {
      let a = unavByRow.get(u.resource_id);
      if (!a) { a = []; unavByRow.set(u.resource_id, a); }
      a.push({ k: u.kind, s: s.getTime(), e: _pcAddDays(e, 1).getTime(),
               status: u.status || 'approved', reason: u.reason || '', sd: u.start_date, ed: u.end_date });
    }
    if (u.status && u.status !== 'approved') continue;
    if (u.kind !== 'vacation' && u.kind !== 'sick') continue;
    for (let d = new Date(s); d <= e; d = _pcAddDays(d, 1)) {
      hard.add(u.resource_id + '|' + _pcDayKey(d));
    }
  }
  st.hard = hard;
  st.holidays = holidays;
  st.unav = unavByRow;

  // Timbrature: intervalli chiusi per risorsa.
  const ex = extras || {};
  const punches = new Map();
  for (const p of (ex.punches || [])) {
    if (!p || !p.end_datetime || !p.resource_id) continue;
    const s = new Date(p.start_datetime).getTime(), e = new Date(p.end_datetime).getTime();
    if (!(e > s)) continue;
    let a = punches.get(p.resource_id);
    if (!a) { a = []; punches.set(p.resource_id, a); }
    a.push({ s, e, k: p.kind || 'shift', label: p.kind_label || p.kind || 'turno', h: p.duration_h });
  }
  st.punches = punches;
  st.punchesOn = !!ex.punchesOn;

  // Milestone: un giorno intero ciascuna; più milestone nello stesso giorno
  // vanno su lane diverse (l'altezza della banda dipende dal massimo).
  const perDay = new Map();
  st.milestones = (ex.milestones || []).filter(m => m && m.target_date).map(m => {
    const d = _pcParseDayKey(m.target_date);
    const lane = perDay.get(m.target_date) || 0;
    perDay.set(m.target_date, lane + 1);
    return { id: m.id, s: d.getTime(), e: _pcAddDays(d, 1).getTime(), lane, m };
  });
  st.msLanes = Math.max(1, ...perDay.values());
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

// Righe come nella vista vis: intestazione per reparto (cliccabile, chiude e
// apre il gruppo) e sotto le risorse nell'ordine scelto da 🔀 Ordina risorse.
// Le intestazioni hanno `hdr: true` e id stringa 'd<id>': non ricevono barre
// né drop. Il filtro reparto/risorsa della sidebar limita le righe come in vis.
function _pcVisibleRows() {
  const st = window._pcState;
  if (st.groupBy === 'project') return _pcProjectRows();
  let res = st.hideEmpty ? st.rows.filter(r => r.count > 0) : st.rows.slice();
  const fp = (typeof getFilterParams === 'function') ? (getFilterParams() || {}) : {};
  const deptIds = fp.department_id
    ? String(fp.department_id).split(',').map(s => Number(s.trim())).filter(Boolean) : [];
  if (deptIds.length) res = res.filter(r => deptIds.includes(r.deptId));
  // Filtro Risorsa multi (CSV), anche da una vista risorse salvata.
  const resIds = fp.resource_id ? String(fp.resource_id).split(',').map(s => Number(s.trim())).filter(Boolean) : [];
  if (resIds.length) res = res.filter(r => resIds.includes(r.id));
  if (typeof _tlApplyResourceOrder === 'function') res = _tlApplyResourceOrder(res);

  const depts = (typeof DEPARTMENTS_SEED !== 'undefined' && DEPARTMENTS_SEED) ? DEPARTMENTS_SEED : [];
  const out = [];
  const pushGroup = (key, name, dept, members) => {
    if (!members.length) return;
    out.push({ hdr: true, id: 'd' + key, name, dept, n: members.length });
    if (!st.collapsed.has('d' + key)) out.push(...members);
  };
  for (const d of depts) pushGroup(d.id, d.name, d, res.filter(r => r.deptId === d.id));
  const known = new Set(depts.map(d => d.id));
  pushGroup(0, 'Senza reparto', null, res.filter(r => !r.deptId || !known.has(r.deptId)));
  return out;
}

// Vista "Per progetto": intestazione per progetto (chiudibile, colore del
// progetto) e sotto i suoi job. Ordine alfabetico di progetto e poi di codice
// job: deterministico, non quello di arrivo dei dati.
function _pcProjectRows() {
  const st = window._pcState;
  const byProj = new Map();
  for (const r of st.jobRows) {
    let g = byProj.get(r.pid);
    if (!g) {
      g = { hdr: true, proj: true, id: 'p' + r.pid, pid: r.pid, name: r.projName, code: r.projCode,
            color: r.color, n: 0, jobs: [] };
      byProj.set(r.pid, g);
    }
    g.jobs.push(r);
    g.n++;
  }
  const cmp = (a, b) => String(a || '').localeCompare(String(b || ''), 'it', { sensitivity: 'base' });
  const out = [];
  for (const g of [...byProj.values()].sort((a, b) => cmp(a.name, b.name))) {
    out.push(g);
    if (!st.collapsed.has(g.id)) out.push(...g.jobs.sort((a, b) => cmp(a.role, b.role) || cmp(a.name, b.name)));
  }
  return out;
}

function _pcRowH(row) {
  if (row.hdr) return PC_HDR_H;
  return Math.max(PC_ROW_MIN_H, (row.lanes || 1) * PC_LANE_H + 8);
}

// Y della barra dentro la riga: il blocco delle lane è centrato verticalmente.
function _pcBarOffset(row, lane) {
  const lanes = row.lanes || 1;
  return (_pcRowH(row) - lanes * PC_LANE_H) / 2 + (lane || 0) * PC_LANE_H + (PC_LANE_H - PC_BAR_H) / 2;
}

function _pcLaneAt(row, yInRow) {
  const lanes = row.lanes || 1;
  const l = Math.floor((yInRow - (_pcRowH(row) - lanes * PC_LANE_H) / 2) / PC_LANE_H);
  return Math.max(0, Math.min(lanes - 1, l));
}

function _pcRowTops(rows) {
  // Altezza variabile per numero di lane: una risorsa con sovrapposizioni
  // occupa più spazio invece di nascondere barre.
  const tops = new Array(rows.length);
  let y = 0;
  for (let i = 0; i < rows.length; i++) {
    tops[i] = y;
    y += _pcRowH(rows[i]);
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

  _pcFitHeight();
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
  T.look = _pcLook(cv);

  ctx.clearRect(0, 0, w, h);
  ctx.fillStyle = T.look.bg;
  ctx.fillRect(0, 0, w, h);

  const plotX = PC_GUTTER_W;
  const plotW = Math.max(10, w - plotX);
  const msH = _pcMsBandH();
  const plotY = PC_HEADER_H + msH;
  const plotH = Math.max(10, h - plotY);
  const t0 = st.from.getTime();
  const span = Math.max(1, st.to.getTime() - t0);
  const xOf = (ms) => plotX + ((ms - t0) / span) * plotW;
  const msOf = (x) => t0 + ((x - plotX) / plotW) * span;

  const rows = _pcVisibleRows();
  const { tops, total } = _pcRowTops(rows);
  st.scrollY = Math.max(0, Math.min(st.scrollY, Math.max(0, total - plotH)));
  st._layout = { plotX, plotW, plotY, plotH, rows, tops, total, xOf, msOf, w, h, msH };

  _pcPaintBackground(ctx, T);
  _pcPaintRows(ctx, T);
  _pcPaintBars(ctx, T);
  _pcPaintNow(ctx, T);
  _pcPaintDragGhost(ctx);
  _pcPaintArea(ctx);
  _pcPaintPastePreview(ctx);
  _pcPaintHeader(ctx, T);
  _pcPaintGutter(ctx, T);
  _pcPaintMilestones(ctx, T);
  _pcPaintScrollbar(ctx, T);
  _pcPaintNotice(ctx, T);
  _pcUpdateStatusBar();
  _pcScheduleAnim();
}

// "▶ In corso" pulsa come in vis (animazione tl-pulse, 1,6 s) se ⚙ Animazioni
// è attivo. Ridisegno a 10 fps e solo mentre una barra in corso è a schermo e
// la scheda è visibile: un'animazione CSS non costa nulla a vis, qui ogni
// fotogramma è un paint completo.
function _pcScheduleAnim() {
  const st = window._pcState;
  if (st._animTimer || !st._pulsing || !st.look || !st.look.anim) return;
  st._animTimer = setTimeout(() => {
    st._animTimer = 0;
    const host = document.getElementById('pc-host');
    if (document.hidden || !host || !host.offsetParent || st.drag) return;
    _pcInvalidate();
  }, 100);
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

  const look = T.look;
  // Velo indigo in alto, come il gradiente di fondo di .vis-timeline.
  const veil = ctx.createLinearGradient(0, L.plotY, 0, L.plotY + L.plotH * 0.3);
  veil.addColorStop(0, 'rgba(98,114,245,0.025)');
  veil.addColorStop(1, 'rgba(98,114,245,0)');
  ctx.fillStyle = veil;
  ctx.fillRect(L.plotX, L.plotY, L.plotW, L.plotH);

  // Weekend (indigo, ⚙ "Sfondo weekend") + festività: bande sotto tutto.
  const days = _pcSpanMs() / 86400000;
  if (days <= 200) {
    const d = _pcStartOfDay(st.from);
    while (d <= st.to) {
      const dow = d.getDay();
      const key = _pcDayKey(d);
      const isHol = st.holidays.has(key);
      const isWe = (dow === 0 || dow === 6) && look.weekendBg;
      if (isWe || isHol) {
        const x1 = L.xOf(d.getTime());
        const x2 = L.xOf(_pcAddDays(d, 1).getTime());
        ctx.fillStyle = isHol ? 'rgba(239,68,68,0.10)' : 'rgba(98,114,245,0.05)';
        ctx.fillRect(x1, L.plotY, Math.max(1, x2 - x1), L.plotH);
      }
      d.setDate(d.getDate() + 1);
    }
  }

  // Griglia verticale: confine di giorno/settimana 2px indigo, minori 1px tenui.
  for (const tk of _pcTicks()) {
    const x = Math.round(L.xOf(tk.t));
    if (tk.major) {
      ctx.fillStyle = 'rgba(98,114,245,0.22)';
      ctx.fillRect(x, L.plotY, 2, L.plotH);
    } else {
      ctx.fillStyle = look.ink(0.04);
      ctx.fillRect(x, L.plotY, 1, L.plotH);
    }
  }
  ctx.restore();
}

// Linea "oggi" arancio come .vis-current-time: 2px, glow e pallino in cima
// (⚙ "Linea oggi con glow"). Dipinta sopra le barre, come in vis.
function _pcPaintNow(ctx, T) {
  const L = window._pcState._layout;
  const nowX = L.xOf(Date.now());
  if (nowX < L.plotX || nowX > L.plotX + L.plotW) return;
  ctx.save();
  ctx.beginPath();
  ctx.rect(L.plotX, L.plotY - 6, L.plotW, L.plotH + 6);
  ctx.clip();
  const x = Math.round(nowX);
  if (T.look.todayGlow) {
    ctx.shadowColor = 'rgba(251,146,60,0.6)';
    ctx.shadowBlur = 10;
  }
  ctx.fillStyle = '#fb923c';
  ctx.fillRect(x - 1, L.plotY, 2, L.plotH);
  if (T.look.todayGlow) {
    ctx.beginPath();
    ctx.arc(x, L.plotY + 5, 5, 0, Math.PI * 2);
    ctx.fill();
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
  const look = T.look;
  for (let i = 0; i < L.rows.length; i++) {
    const row = L.rows[i];
    const y = L.plotY + L.tops[i] - st.scrollY;
    const hgt = _pcRowH(row);
    if (y + hgt < L.plotY || y > L.plotY + L.plotH) continue;   // fuori viewport
    if (row.hdr) {
      const acc = row.proj ? _pcColorAccent(row.color) : _pcDeptAccent(look, row.dept);
      ctx.fillStyle = acc.tint + '0.05)';
      ctx.fillRect(L.plotX, y, L.plotW, hgt);
      ctx.fillStyle = acc.tint + '0.15)';
      ctx.fillRect(L.plotX, Math.round(y + hgt) - 1, L.plotW, 1);
      continue;
    }
    // Tinta della riga secondo lo stile label (come .vis-group.tl-res-N).
    const tint = { auto: 0.045, solid: 0.045, outline: 0.03 }[look.labelStyle];
    if (tint) {
      ctx.fillStyle = _pcRgba(row.color, tint);
      ctx.fillRect(L.plotX, y, L.plotW, hgt);
    }
    if (i % 2 === 1) {
      ctx.fillStyle = look.ink(0.012);
      ctx.fillRect(L.plotX, y, L.plotW, hgt);
    }
    _pcPaintRowBackgrounds(ctx, row, y, hgt);
    ctx.fillStyle = look.ink(0.04);
    ctx.fillRect(L.plotX, Math.round(y + hgt) - 1, L.plotW, 1);
  }
  ctx.restore();
}

// Fase 6 — sotto le barre, nella riga della risorsa:
// - ferie / malattia / altro: tinta + tratteggio 45° (.tl-bg-vacation/sick/other);
// - timbrature: ombra leggera verticale + linea punteggiata in basso, nel
//   colore del tipo (turno verde, straordinario arancio, ...), come vis.
const PC_UNAV_STYLE = {
  vacation: { fill: 'rgba(98,114,245,0.12)', stripe: 'rgba(98,114,245,0.20)', icon: '🏖', label: 'Ferie' },
  sick:     { fill: 'rgba(239,68,68,0.12)', stripe: 'rgba(239,68,68,0.20)', icon: '🏥', label: 'Malattia' },
  other:    { fill: 'rgba(156,163,175,0.10)', stripe: 'rgba(156,163,175,0.18)', icon: '⏸', label: 'Non disponibile' },
};
const PC_PUNCH_COLORS = {
  shift: '#10b981', overtime: '#fb923c', break: '#fbbf24', sick: '#f87171', leave: '#c084fc', idle: '#9ca3af',
};

function _pcStripePattern(ctx, color) {
  const cache = window._pcStripes || (window._pcStripes = {});
  if (cache[color] !== undefined) return cache[color];
  const t = document.createElement('canvas');
  t.width = t.height = 8;
  const c = t.getContext('2d');
  c.strokeStyle = color;
  c.lineWidth = 2.8;   // 4px pieni su 8 di periodo, misurati in perpendicolare
  c.beginPath();
  for (const o of [-8, 0, 8]) { c.moveTo(o, 8); c.lineTo(o + 8, 0); }
  c.stroke();
  cache[color] = ctx.createPattern(t, 'repeat') || null;
  return cache[color];
}

function _pcPaintRowBackgrounds(ctx, row, y, hgt) {
  const st = window._pcState;
  const L = st._layout;
  const f = st.from.getTime(), t = st.to.getTime();
  for (const u of (st.unav.get(row.id) || [])) {
    if (u.e < f || u.s > t) continue;
    const sty = PC_UNAV_STYLE[u.k] || PC_UNAV_STYLE.other;
    const x1 = Math.max(L.plotX, L.xOf(u.s)), x2 = Math.min(L.plotX + L.plotW, L.xOf(u.e));
    if (x2 <= x1) continue;
    ctx.fillStyle = sty.fill;
    ctx.fillRect(x1, y, x2 - x1, hgt);
    const pat = _pcStripePattern(ctx, sty.stripe);
    if (pat) { ctx.fillStyle = pat; ctx.fillRect(x1, y, x2 - x1, hgt); }
  }
  for (const p of (st.punches.get(row.id) || [])) {
    if (p.e < f || p.s > t) continue;
    const x1 = L.xOf(p.s), x2 = L.xOf(p.e);
    if (x2 - x1 < 0.5) continue;
    const c = PC_PUNCH_COLORS[p.k] || PC_PUNCH_COLORS.shift;
    const g = ctx.createLinearGradient(0, y, 0, y + hgt);
    g.addColorStop(0, _pcRgba(c, 0.063));
    g.addColorStop(1, _pcRgba(c, 0.10));
    ctx.fillStyle = g;
    ctx.fillRect(x1, y, x2 - x1, hgt);
    ctx.fillStyle = _pcRgba(c, 0.31);
    for (let x = x1; x < x2; x += 3) ctx.fillRect(x, y + hgt - 2, 1, 1);
  }
}

// Colore barra. "Risorsa" è il default di vis (b.color = colore risorsa);
// "Progetto" usa la stessa palette/chiave di vis (codice progetto).
function _pcBarColor(b, row) {
  const st = window._pcState;
  // Vista "Per progetto": la riga è già il job, il colore distingue la
  // lavorazione.
  if (st.groupBy === 'project') return _pcHashColor((st.bk[b.bid] || {}).l || 'Senza lavorazione');
  if (st.colorBy === 'state') {
    return { tentative: '#9ca3af', confirmed: '#6272f5', in_progress: '#fb923c',
             done: '#10b981', not_done: '#ef4444' }[b.st] || '#6272f5';
  }
  if (st.colorBy === 'project') {
    const meta = st.bk[b.bid] || {};
    const projs = (typeof PROJECTS_SEED !== 'undefined' && PROJECTS_SEED) ? PROJECTS_SEED : [];
    const proj = meta.p != null ? projs.find(x => x.id === meta.p) : null;
    return _pcHashColor((proj && proj.code) || ('p' + (meta.p != null ? meta.p : 'X')));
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
  const look = T.look;
  const fromMs = st.from.getTime();
  const toMs = st.to.getTime();
  const H = PC_BAR_H;
  ctx.save();
  ctx.beginPath();
  ctx.rect(L.plotX, L.plotY, L.plotW, L.plotH);
  ctx.clip();
  ctx.textBaseline = 'middle';

  // Oggetti per-paint riusati da tutte le barre: rilievo (inset chiaro in
  // alto, scuro in basso, come il box-shadow di .vis-item), tratteggio "non
  // fatto", grigio dei booking interni.
  const bevel = ctx.createLinearGradient(0, 0, 0, H);
  bevel.addColorStop(0, 'rgba(255,255,255,0.22)');
  bevel.addColorStop(0.1, 'rgba(255,255,255,0.06)');
  bevel.addColorStop(0.6, 'rgba(0,0,0,0)');
  bevel.addColorStop(1, 'rgba(0,0,0,0.22)');
  const internal = ctx.createLinearGradient(0, 0, 0, H);
  internal.addColorStop(0, '#7a8290');
  internal.addColorStop(1, '#5a6272');
  const hatch = _pcHatchPattern(ctx);
  const selBids = new Set();
  for (const e of st.sel.values()) selBids.add(e.bid);
  // Pulsazione "in corso": 0..1 su 1,6 s, ferma a metà se ⚙ Animazioni è off.
  const pulse = look.anim ? (Math.sin(performance.now() / 1600 * Math.PI * 2) + 1) / 2 : 0.6;
  const itemFont = look.font(look.itemPx, 500);
  const iconFont = look.font(13, 700);
  const badgeFont = look.font(10, 600);

  let drawn = 0, pulsing = false;
  for (let i = 0; i < L.rows.length; i++) {
    const row = L.rows[i];
    if (row.hdr) continue;
    const rowY = L.plotY + L.tops[i] - st.scrollY;
    const rowH = _pcRowH(row);
    if (rowY + rowH < L.plotY || rowY > L.plotY + L.plotH) continue;
    const arr = _pcRowBars(row);
    if (!arr || !arr.length) continue;

    for (let k = _pcFirstIndex(arr, fromMs); k < arr.length; k++) {
      const b = arr[k];
      if (b.s > toMs) break;
      if (b.e < fromMs) continue;
      const x1 = Math.max(L.plotX - 12, L.xOf(b.s));
      const x2 = Math.min(L.plotX + L.plotW + 12, L.xOf(b.e));
      const bw = Math.max(2, x2 - x1);
      const by = Math.round(rowY + _pcBarOffset(row, _pcLaneOf(b)));
      const meta = st.bk[b.bid] || {};

      const hovered = st.hover && st.hover.aid === b.aid;
      const selected = st.sel.has(b.aid);
      const linked = !selected && selBids.has(b.bid);
      const fill = (b.fl & PC_FLAG_INTERNAL) ? null : _pcBarColor(b, row);
      const alpha = { tentative: 0.7, not_done: 0.9, done: 0.92 }[b.st] || 1;

      // Ombra portata (senza blur: costa come un secondo riempimento).
      if (bw > 3) {
        ctx.globalAlpha = alpha * 0.9;
        ctx.fillStyle = 'rgba(0,0,0,0.28)';
        _pcRoundRect(ctx, x1, by + 2, bw, H, PC_BAR_R);
        ctx.fill();
      }
      ctx.globalAlpha = alpha;
      ctx.translate(0, by);
      _pcRoundRect(ctx, x1, 0, bw, H, PC_BAR_R);
      ctx.fillStyle = fill || internal;
      ctx.fill();
      ctx.fillStyle = bevel;
      ctx.fill();
      ctx.translate(0, -by);
      _pcRoundRect(ctx, x1, by, bw, H, PC_BAR_R);
      if (b.st === 'not_done' && hatch) {
        ctx.fillStyle = hatch;
        ctx.fill();
      }
      if (hovered) {
        ctx.fillStyle = 'rgba(255,255,255,0.10)';
        ctx.fill();
      }

      // Bordo: 1px scuro; rosso se "non fatto"; tratteggiato se tentative.
      if (b.st === 'tentative') {
        ctx.setLineDash([4, 3]);
        ctx.lineWidth = 2;
        ctx.strokeStyle = 'rgba(255,255,255,0.5)';
        _pcRoundRect(ctx, x1 + 1, by + 1, bw - 2, H - 2, PC_BAR_R);
        ctx.stroke();
        ctx.setLineDash([]);
      } else {
        ctx.lineWidth = 1;
        ctx.strokeStyle = b.st === 'not_done' ? '#ef4444'
          : (hovered ? 'rgba(255,255,255,0.22)' : 'rgba(0,0,0,0.45)');
        _pcRoundRect(ctx, x1 + 0.5, by + 0.5, bw - 1, H - 1, PC_BAR_R);
        ctx.stroke();
      }
      // Anello interno di stato: "in corso" arancio pulsante, "fatto" verde.
      if ((b.st === 'in_progress' || b.st === 'done') && bw > 6) {
        ctx.lineWidth = 2;
        ctx.strokeStyle = b.st === 'done' ? 'rgba(16,185,129,0.55)'
          : `rgba(251,146,60,${(0.55 + 0.45 * pulse).toFixed(3)})`;
        _pcRoundRect(ctx, x1 + 1.5, by + 1.5, bw - 3, H - 3, PC_BAR_R - 1);
        ctx.stroke();
        if (b.st === 'in_progress') pulsing = true;
      }
      // Banda sinistra 4px: lock viola > cross-reparto ambra > stato
      // (tentative ambra, fatto verde). Una sola: vince l'allarme più grave.
      let band = null, ring = null;
      if (b.fl & PC_FLAG_LOCK) { band = '#a855f7'; ring = 'rgba(168,85,247,0.5)'; }
      else if (b.fl & PC_FLAG_CROSS) { band = '#f59e0b'; ring = 'rgba(245,158,11,0.5)'; }
      else if (b.st === 'tentative') band = '#fbbf24';
      else if (b.st === 'done') band = '#10b981';
      if (band && bw > 8) {
        ctx.save();
        _pcRoundRect(ctx, x1, by, bw, H, PC_BAR_R);
        ctx.clip();
        ctx.fillStyle = band;
        ctx.fillRect(x1, by, 4, H);
        ctx.restore();
      }
      if (ring) {
        ctx.lineWidth = 1;
        ctx.strokeStyle = ring;
        _pcRoundRect(ctx, x1 - 0.5, by - 0.5, bw + 1, H + 1, PC_BAR_R);
        ctx.stroke();
      }
      ctx.globalAlpha = 1;
      // Maniglie di resize al passaggio del mouse (.vis-drag-left/right).
      if (hovered && bw >= 14 && !st.drag) {
        ctx.fillStyle = 'rgba(255,255,255,0.6)';
        ctx.fillRect(x1 + 3, by + 7, 2, H - 14);
        ctx.fillRect(x1 + bw - 5, by + 7, 2, H - 14);
      }

      // Selezione: anello bianco + alone indigo (.vis-item.vis-selected).
      // Le altre righe dello stesso booking: contorno indigo (tl-link-highlight).
      if (selected) {
        ctx.lineWidth = 2;
        ctx.strokeStyle = 'rgba(98,114,245,0.45)';
        _pcRoundRect(ctx, x1 - 4, by - 4, bw + 8, H + 8, PC_BAR_R + 4);
        ctx.stroke();
        ctx.strokeStyle = '#ffffff';
        _pcRoundRect(ctx, x1 - 1, by - 1, bw + 2, H + 2, PC_BAR_R + 1);
        ctx.stroke();
      } else if (linked) {
        ctx.lineWidth = 2;
        ctx.strokeStyle = 'rgba(98,114,245,0.85)';
        _pcRoundRect(ctx, x1 - 2, by - 2, bw + 4, H + 4, PC_BAR_R + 2);
        ctx.stroke();
      }
      ctx.lineWidth = 1;

      // Contenuto: icona stato · titolo · badge n/m · 🔒, clippato nella barra;
      // a destra ✓ (fatto) oppure ⚠ (reparto diverso).
      if (bw > 16) {
        const rightMark = b.st === 'done' ? { g: '✓', c: '#6ee7b7', f: look.font(12, 700) }
          : ((b.fl & PC_FLAG_CROSS) ? { g: '⚠', c: '#fbbf24', f: look.font(11, 400) } : null);
        const showMark = rightMark && bw > 34;
        const padL = band ? 10 : 8;
        const innerR = x1 + bw - (showMark ? 18 : 6);
        ctx.save();
        ctx.beginPath();
        ctx.rect(x1 + 2, by, Math.max(0, innerR - x1 - 2), H);
        ctx.clip();
        let tx = x1 + padL;
        const ty = by + H / 2 + 0.5;
        const ic = PC_STATE_ICON[b.st];
        if (ic) {
          ctx.font = iconFont;
          ctx.globalAlpha = ic.a;
          ctx.fillStyle = 'rgba(0,0,0,0.55)';
          ctx.fillText(ic.g, tx + 0.5, ty + 0.5);
          ctx.fillStyle = ic.c;
          ctx.fillText(ic.g, tx, ty);
          ctx.globalAlpha = 1;
          tx += ctx.measureText(ic.g).width + 4;
        }
        ctx.font = itemFont;
        ctx.fillStyle = look.itemText;
        const title = _pcBarTitle(meta, b);
        ctx.fillText(title, tx, ty);
        tx += ctx.measureText(title).width + 4;
        if (meta.n > 1 && b.gp && tx < innerR) {
          const txt = b.gp + '/' + meta.n;
          ctx.font = badgeFont;
          const tw = ctx.measureText(txt).width + 8;
          ctx.fillStyle = 'rgba(0,0,0,0.35)';
          _pcRoundRect(ctx, tx, by + H / 2 - 7, tw, 14, 3);
          ctx.fill();
          ctx.fillStyle = look.itemText;
          ctx.fillText(txt, tx + 4, ty);
          tx += tw + 4;
        }
        if ((b.fl & PC_FLAG_LOCK) && tx < innerR) {
          ctx.font = look.font(10, 400);
          ctx.fillText('🔒', tx, ty);
        }
        ctx.restore();
        if (showMark) {
          ctx.font = rightMark.f;
          ctx.fillStyle = 'rgba(0,0,0,0.7)';
          ctx.fillText(rightMark.g, x1 + bw - 13.5, by + (b.st === 'done' ? H / 2 + 1 : 8.5));
          ctx.fillStyle = rightMark.c;
          ctx.fillText(rightMark.g, x1 + bw - 14, by + (b.st === 'done' ? H / 2 + 0.5 : 8));
        }
      }
      drawn++;
    }
  }
  ctx.restore();
  st._drawn = drawn;
  st._pulsing = pulsing;
}

// Testo della barra come il titolo vis (job · lavorazione); senza job resta
// l'etichetta o il codice.
function _pcBarTitle(meta, b) {
  // Per progetto il job è la riga: la barra dice cosa e chi.
  if (b && window._pcState.groupBy === 'project') {
    return (meta.l || 'Senza lavorazione') + ' · ' + _pcResName(b.rid);
  }
  const head = meta.t || meta.j || '';
  if (head && meta.l) return head + ' · ' + meta.l;
  return head || meta.l || 'Booking';
}

function _pcResName(rid) {
  const st = window._pcState;
  if (!st._resNames || st._resNamesFor !== st.rows) {
    st._resNames = new Map(st.rows.map(r => [r.id, r.name]));
    st._resNamesFor = st.rows;
  }
  return st._resNames.get(rid) || ('Risorsa #' + rid);
}

// Accent di un'intestazione colorata da un hex (progetto), stesso schema di
// _pcDeptAccent.
function _pcColorAccent(hex) {
  return { line: hex, text: hex, tint: _pcRgba(hex, 1).replace(/,1\)$/, ',') };
}

// Tratteggio 45° rosso di "non fatto" (repeating-linear-gradient di
// .tl-exec-not_done): un tile 16×16 creato una volta.
function _pcHatchPattern(ctx) {
  if (window._pcHatch !== undefined) return window._pcHatch;
  const t = document.createElement('canvas');
  t.width = t.height = 16;
  const c = t.getContext('2d');
  c.strokeStyle = 'rgba(239,68,68,0.45)';
  c.lineWidth = 7;
  c.beginPath();
  for (const o of [-16, 0, 16]) { c.moveTo(o, 16); c.lineTo(o + 16, 0); }
  c.stroke();
  window._pcHatch = ctx.createPattern(t, 'repeat') || null;
  return window._pcHatch;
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
  const look = T.look;
  ctx.save();
  ctx.fillStyle = look.bg;
  ctx.fillRect(0, 0, L.w, PC_HEADER_H);
  // Gradiente dell'asse come .vis-time-axis.
  const g = ctx.createLinearGradient(0, 0, 0, PC_HEADER_H);
  g.addColorStop(0, 'rgba(98,114,245,0.06)');
  g.addColorStop(0.6, look.ink(0.015));
  g.addColorStop(1, 'rgba(0,0,0,0)');
  ctx.fillStyle = g;
  ctx.fillRect(0, 0, L.w, PC_HEADER_H);
  ctx.beginPath();
  ctx.rect(L.plotX, 0, L.plotW, PC_HEADER_H);
  ctx.clip();
  ctx.textBaseline = 'middle';

  const days = _pcSpanMs() / 86400000;
  // Colonna di oggi appena tinta d'arancio (.vis-grid.vis-today).
  if (days <= 70) {
    const t = _pcStartOfDay(new Date());
    const x1 = L.xOf(t.getTime()), x2 = L.xOf(_pcAddDays(t, 1).getTime());
    ctx.fillStyle = 'rgba(251,146,60,0.05)';
    ctx.fillRect(x1, 0, x2 - x1, PC_HEADER_H);
  }
  const spaced = ('letterSpacing' in ctx);
  // Riga alta: mese/anno (major, indigo). Riga bassa: tacche (minor, maiuscolo).
  if (days > 2) {
    const d = new Date(st.from.getFullYear(), st.from.getMonth(), 1);
    ctx.font = look.font(11.5, 700);
    if (spaced) ctx.letterSpacing = '0.6px';
    while (d <= st.to) {
      const x = L.xOf(Math.max(d.getTime(), st.from.getTime()));
      ctx.fillStyle = look.axisMajor;
      ctx.fillText(d.toLocaleDateString('it-IT', { month: 'long', year: 'numeric' }).toUpperCase(), x + 6, 14);
      d.setMonth(d.getMonth() + 1);
    }
  }
  ctx.font = look.font(10.5, 500);
  if (spaced) ctx.letterSpacing = '0.5px';
  for (const tk of _pcTicks()) {
    const x = L.xOf(tk.t);
    ctx.fillStyle = tk.major ? look.axisMajor : look.axisText;
    ctx.fillText(String(tk.label).toUpperCase(), x + 6, PC_HEADER_H - 13);
    // Tacca: 2px indigo sui confini maggiori, 1px tenue sugli altri.
    ctx.fillStyle = tk.major ? 'rgba(98,114,245,0.45)' : look.ink(0.05);
    ctx.fillRect(Math.round(x), PC_HEADER_H - 22, tk.major ? 2 : 1, 22);
  }
  if (spaced) ctx.letterSpacing = '0px';
  ctx.restore();

  ctx.fillStyle = look.ink(0.07);
  ctx.fillRect(0, PC_HEADER_H, L.w, 1);
}

// Colonna risorse come le label vis: intestazione reparto (17px/800, banda
// accent 4px, gradiente) e sotto le risorse (nome 14px/800, ruolo 11px)
// colorate secondo lo stile label scelto (tint/font/pieno/outline/neutro).
function _pcPaintGutter(ctx, T) {
  const st = window._pcState;
  const L = st._layout;
  const look = T.look;
  const W = PC_GUTTER_W;
  ctx.save();
  ctx.fillStyle = look.bg;
  ctx.fillRect(0, PC_HEADER_H, W, L.h - PC_HEADER_H);
  ctx.beginPath();
  ctx.rect(0, L.plotY, W, L.plotH);
  ctx.clip();
  ctx.textBaseline = 'middle';
  const SUBT = { studio: 'Sala/struttura', equipment: 'Attrezzatura', software: 'Software', vehicle: 'Veicolo' };

  for (let i = 0; i < L.rows.length; i++) {
    const row = L.rows[i];
    const y = L.plotY + L.tops[i] - st.scrollY;
    const hgt = _pcRowH(row);
    if (y + hgt < L.plotY || y > L.plotY + L.plotH) continue;

    if (row.hdr) {
      const acc = row.proj ? _pcColorAccent(row.color) : _pcDeptAccent(look, row.dept);
      const g = ctx.createLinearGradient(0, 0, W, 0);
      g.addColorStop(0, acc.tint + '0.30)');
      g.addColorStop(0.7, acc.tint + '0.10)');
      g.addColorStop(1, acc.tint + '0)');
      ctx.fillStyle = g;
      ctx.fillRect(0, y, W, hgt);
      ctx.fillStyle = acc.line;
      ctx.fillRect(0, y, 4, hgt);
      ctx.fillStyle = acc.tint + '0.15)';
      ctx.fillRect(0, Math.round(y + hgt) - 1, W, 1);
      const closed = st.collapsed.has(row.id);
      ctx.fillStyle = acc.text;
      ctx.font = look.font(10, 400);
      ctx.fillText(closed ? '▶' : '▼', 10, y + hgt / 2);
      // Reparto 17px come vis; i titoli progetto sono lunghi: 14px.
      ctx.font = look.font(row.proj ? 14 : 17, 800);
      _pcClippedText(ctx, row.name, 24, y + hgt / 2, W - 32 - (closed ? 26 : 0));
      if (closed) {
        ctx.font = look.font(11, 600);
        ctx.textAlign = 'right';
        ctx.fillText(String(row.n), W - 8, y + hgt / 2);
        ctx.textAlign = 'left';
      }
      continue;
    }

    const c = row.color || '#6272f5';
    let nameColor = look.labelText, subColor = look.subText, weight = 800;
    let border = 0, borderColor = null;
    switch (look.labelStyle) {
      case 'text':
        nameColor = c; weight = 600; border = 2; borderColor = c;
        break;
      case 'solid':
        ctx.fillStyle = c;
        ctx.fillRect(0, y, W, hgt);
        nameColor = subColor = _pcContrastOn(c); weight = 600; border = 3; borderColor = c;
        break;
      case 'outline':
        nameColor = c; weight = 700; border = 5; borderColor = c;
        break;
      case 'plain':
        break;
      default:   // auto: tinta sottile
        ctx.fillStyle = _pcRgba(c, 0.07);
        ctx.fillRect(0, y, W, hgt);
        border = 3; borderColor = _pcRgba(c, 0.55);
    }
    if (i % 2 === 1 && look.labelStyle !== 'solid') {
      ctx.fillStyle = look.ink(0.012);
      ctx.fillRect(0, y, W, hgt);
    }
    if (border) {
      ctx.fillStyle = borderColor;
      ctx.fillRect(0, y, border, hgt);
    }
    const midY = y + hgt / 2;
    // Contatore discreto a destra: booking · ore nel periodo caricato.
    let countW = 0;
    if (row.count) {
      const cnt = `${row.count} · ${row.hours.toFixed(0)}h`;
      ctx.font = look.font(10, 500);
      countW = ctx.measureText(cnt).width + 6;
      ctx.fillStyle = look.labelStyle === 'solid' ? subColor : T.text3;
      ctx.textAlign = 'right';
      ctx.fillText(cnt, W - 8, midY - 8);
      ctx.textAlign = 'left';
    }
    ctx.font = look.font(14, weight);
    ctx.fillStyle = nameColor;
    _pcClippedText(ctx, row.name, 22, midY - 8, W - 30 - countW);
    ctx.font = look.font(11, 500);
    ctx.fillStyle = subColor;
    _pcClippedText(ctx, row.role || SUBT[row.type] || '', 22, midY + 9, W - 30);
    ctx.fillStyle = look.ink(0.04);
    ctx.fillRect(0, Math.round(y + hgt) - 1, W, 1);
  }
  ctx.restore();

  ctx.fillStyle = T.border;
  ctx.fillRect(W, 0, 1, L.h);
}

// ── Fase 6: milestone ───────────────────────────────────────────────────────
// Banda fissa sotto l'asse (non scorre con le righe), visibile col toggle
// ⭐ Milestones. Altezza: 36px come la riga vis, una lane in più per ogni
// milestone in più nello stesso giorno.

const PC_MS_STATUS = {
  done:     { c: '#22c55e', label: 'completata' },
  missed:   { c: '#ef4444', label: 'scaduta' },
  imminent: { c: '#EF9F27', label: 'imminente' },
  pending:  { c: '#D85A30', label: 'in programma' },
};

function _pcMsBandH() {
  const st = window._pcState;
  return st.showMs ? Math.max(36, st.msLanes * 24 + 12) : 0;
}

function _pcMsColor(m) {
  const clean = String(m.color || '').trim().replace(/^#/, '');
  if (/^[0-9a-fA-F]{6}$/.test(clean)) return { c: '#' + clean, custom: true };
  return { c: (PC_MS_STATUS[m.status] || PC_MS_STATUS.pending).c, custom: false };
}

function _pcMsRect(ms) {
  const L = window._pcState._layout;
  const x1 = L.xOf(ms.s) + 1, x2 = L.xOf(ms.e) - 1;
  return { x: x1, y: PC_HEADER_H + 6 + ms.lane * 24, w: Math.max(12, x2 - x1), h: 20 };
}

function _pcPaintMilestones(ctx, T) {
  const st = window._pcState;
  const L = st._layout;
  if (!L.msH) return;
  const look = T.look;
  const y0 = PC_HEADER_H + 1, h = L.msH - 1;
  ctx.save();
  ctx.fillStyle = look.bg;
  ctx.fillRect(0, y0, L.w, h);
  ctx.fillStyle = 'rgba(216,90,48,0.05)';
  ctx.fillRect(0, y0, L.w, h);
  ctx.textBaseline = 'middle';
  ctx.font = look.font(12.5, 700);
  ctx.fillStyle = look.labelText;
  ctx.fillText('⭐ Milestones', 12, y0 + h / 2);

  ctx.beginPath();
  ctx.rect(L.plotX, y0, L.plotW, h);
  ctx.clip();
  const f = st.from.getTime(), t = st.to.getTime();
  ctx.font = look.font(12, 600);
  for (const ms of st.milestones) {
    if (ms.e < f || ms.s > t) continue;
    const r = _pcMsRect(ms);
    const col = _pcMsColor(ms.m);
    const hovered = st.tipKey === 'ms' + ms.id;
    _pcRoundRect(ctx, r.x, r.y, r.w, r.h, 4);
    ctx.fillStyle = _pcRgba(col.c, col.custom ? 0.15 : 0.16);
    ctx.fill();
    if (hovered) { ctx.fillStyle = 'rgba(255,255,255,0.10)'; ctx.fill(); }
    if (col.custom) {
      ctx.save();
      ctx.clip();
      ctx.fillStyle = col.c;
      ctx.fillRect(r.x, r.y, 4, r.h);
      ctx.restore();
    } else {
      ctx.lineWidth = 1;
      ctx.strokeStyle = col.c;
      _pcRoundRect(ctx, r.x + 0.5, r.y + 0.5, r.w - 1, r.h - 1, 4);
      ctx.stroke();
    }
    // Il testo può uscire dal giorno verso destra (a zoom mese un giorno è
    // stretto) ma non oltre l'inizio della milestone successiva sulla lane.
    const next = st.milestones.find(o => o.lane === ms.lane && o.s > ms.s);
    const limit = next ? L.xOf(next.s) - 4 : L.plotX + L.plotW;
    const label = '⭐ ' + (ms.m.project_code || '#' + ms.m.project_id) + ' · ' + (ms.m.title || '');
    ctx.save();
    ctx.beginPath();
    ctx.rect(r.x, r.y, Math.max(r.w, limit - r.x), r.h);
    ctx.clip();
    ctx.fillStyle = look.labelText;
    ctx.fillText(label, r.x + (col.custom ? 8 : 6), r.y + r.h / 2 + 0.5);
    ctx.restore();
  }
  ctx.restore();
  ctx.fillStyle = look.ink(0.07);
  ctx.fillRect(0, PC_HEADER_H + L.msH, L.w, 1);
}

function _pcMilestoneAt(px, py) {
  const st = window._pcState;
  const L = st._layout;
  if (!L || !L.msH || px < L.plotX || py < PC_HEADER_H || py >= L.plotY) return null;
  for (const ms of st.milestones) {
    const r = _pcMsRect(ms);
    if (px >= r.x - 2 && px <= r.x + r.w + 2 && py >= r.y && py <= r.y + r.h) return ms;
  }
  return null;
}

function _pcPunchesPref() {
  try { return (typeof tlPrefsLoad === 'function') ? tlPrefsLoad().show_punches !== false : true; }
  catch (_) { return true; }
}

function pcToggleMilestones() {
  const cb = document.getElementById('pc-show-ms');
  const st = window._pcState;
  st.showMs = !cb || cb.checked;
  try { localStorage.setItem('pc-show-ms', st.showMs ? '1' : '0'); } catch (_) {}
  if (!st.showMs) { st.milestones = []; st.msLanes = 0; _pcInvalidate(); return; }
  pcRender(true);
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
  const L = st._layout;
  const nRes = L ? L.rows.reduce((n, r) => n + (r.hdr ? 0 : 1), 0) : 0;
  const visible = st._drawn || 0;
  const sel = st.sel.size ? ` · ${st.sel.size} selezionat${st.sel.size === 1 ? 'a' : 'e'}` : '';
  // Risorse visibili / totali quando un filtro o una vista ne nasconde alcune
  // (come il badge "33/40 risorse (filtrate)" della vista vis).
  let count = `${nRes} job`;
  if (st.groupBy !== 'project') {
    const total = st.rows.length;
    count = nRes < total ? `${nRes}/${total} risorse (filtrate)` : `${nRes} risorse`;
  }
  _pcSetStatus(`${st.bars.length} assegnazioni caricate · ${visible} disegnate · ${count}${sel}`);
}

// ── Hit-test e interazioni ──────────────────────────────────────────────────

function _pcBarAt(px, py) {
  const st = window._pcState;
  const L = st._layout;
  if (!L || px < L.plotX || py < L.plotY) return null;
  const yIn = py - L.plotY + st.scrollY;
  let idx = -1;
  for (let i = 0; i < L.rows.length; i++) {
    const hgt = _pcRowH(L.rows[i]);
    if (yIn >= L.tops[i] && yIn < L.tops[i] + hgt) { idx = i; break; }
  }
  if (idx < 0) return null;
  const row = L.rows[idx];
  if (row.hdr) return null;
  const arr = _pcRowBars(row);
  if (!arr) return null;
  const lane = _pcLaneAt(row, yIn - L.tops[idx]);
  // Fuori dalla fascia verticale della barra (margini della riga): niente hit.
  const off = _pcBarOffset(row, lane);
  if (yIn - L.tops[idx] < off - 2 || yIn - L.tops[idx] > off + PC_BAR_H + 2) return null;
  // Vince la barra che contiene il punto; la tolleranza (±2px, minimo 4px di
  // larghezza) vale solo se nessuna lo contiene: con due barre che si
  // toccano, il bordo condiviso apparterrebbe altrimenti alla prima.
  let near = null;
  for (let k = _pcFirstIndex(arr, st.from.getTime()); k < arr.length; k++) {
    const b = arr[k];
    if (b.s > L.msOf(px + 40)) break;
    if (_pcLaneOf(b) !== lane) continue;
    const x1 = L.xOf(b.s), x2 = L.xOf(b.e);
    if (px >= x1 && px < x2) return { bar: b, row, rowIndex: idx };
    if (!near && px >= x1 - 2 && px <= Math.max(x2, x1 + 4) + 2) near = { bar: b, row, rowIndex: idx };
  }
  return near;
}

function _pcRowAtY(py) {
  const st = window._pcState;
  const L = st._layout;
  if (!L) return null;
  const yIn = py - L.plotY + st.scrollY;
  for (let i = 0; i < L.rows.length; i++) {
    const hgt = _pcRowH(L.rows[i]);
    // Intestazioni reparto: non sono una destinazione (drop, incolla, nuovo).
    if (yIn >= L.tops[i] && yIn < L.tops[i] + hgt) return L.rows[i].hdr ? null : L.rows[i];
  }
  return null;
}

// Intestazione reparto sotto il puntatore (click = chiudi/apri il gruppo).
function _pcHeaderAtY(py) {
  const st = window._pcState;
  const L = st._layout;
  if (!L || py < L.plotY) return null;
  const yIn = py - L.plotY + st.scrollY;
  for (let i = 0; i < L.rows.length; i++) {
    if (yIn >= L.tops[i] && yIn < L.tops[i] + _pcRowH(L.rows[i])) return L.rows[i].hdr ? L.rows[i] : null;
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
    if (window._tlPasteMode) {
      // Si incolla su una risorsa: nella vista "Per progetto" le righe sono job.
      const row = (x > PC_GUTTER_W && st.groupBy !== 'project') ? _pcRowAtY(y) : null;
      st.pasteAt = row ? { ms: st._layout.msOf(x), rid: row.id } : null;
      cv.style.cursor = row ? 'copy' : 'default';
      _pcTooltip(null);
      _pcInvalidate();
      return;
    }
    const ms = _pcMilestoneAt(x, y);
    if (ms) {
      if (st.hover) { st.hover = null; _pcInvalidate(); }
      cv.style.cursor = 'pointer';
      _pcShowTip('ms' + ms.id, _pcMilestoneTipHtml(ms.m), ev);
      _pcInvalidate();
      return;
    }
    const hit = _pcBarAt(x, y);
    const prev = st.hover;
    st.hover = hit ? hit.bar : null;
    if (!hit) {
      // Nel vuoto: ferie/malattia o timbratura sotto il puntatore.
      const bg = (x > PC_GUTTER_W) ? _pcBackgroundAt(x, y) : null;
      cv.style.cursor = x > PC_GUTTER_W ? (st.areaMode ? 'cell' : 'crosshair') : ((_pcHeaderAtY(y) || _pcRowAtY(y)) ? 'pointer' : 'default');
      if (prev) _pcInvalidate();
      if (bg) _pcShowTip(bg.key, bg.html, ev);
      else if (st.tipKey) { _pcTooltip(null); _pcInvalidate(); }
      return;
    }
    cv.style.cursor = _pcEdgeAt(hit.bar, x) ? 'ew-resize' : 'grab';
    if ((prev && prev.aid) !== hit.bar.aid || st.tipKey !== 'b' + hit.bar.aid) {
      _pcInvalidate();
      _pcTooltip(hit, ev);
    } else if (hit) {
      _pcTooltipMove(ev);
    }
  });

  cv.addEventListener('mouseleave', () => {
    st.hover = null;
    st.pasteAt = null;
    _pcTooltip(null);
    _pcInvalidate();
  });

  cv.addEventListener('mousedown', (ev) => {
    if (ev.button !== 0) return;
    const { x, y } = _pcCanvasPos(ev);
    // Click sull'intestazione reparto (colonna sinistra): chiude/apre il
    // gruppo, come le nesting group di vis.
    const hdr = _pcHeaderAtY(y);
    if (hdr) {
      if (x < PC_GUTTER_W) {
        if (st.collapsed.has(hdr.id)) st.collapsed.delete(hdr.id); else st.collapsed.add(hdr.id);
        try { localStorage.setItem('pc-collapsed', JSON.stringify([...st.collapsed])); } catch (_) {}
        _pcInvalidate();
      }
      return;
    }
    if (x < PC_GUTTER_W) {
      // Click sul nome: dettaglio risorsa (popover di vis); per progetto il
      // nome è un job → dettaglio job.
      const row = _pcRowAtY(y);
      if (row && row.job && typeof showJobDetail === 'function') showJobDetail(row.ji);
      else if (row && !row.job && typeof tlShowResourceDetail === 'function') tlShowResourceDetail(row.id);
      return;
    }
    // Banda milestone: click su una milestone = modal di modifica (stesso di
    // vis); il resto della banda non avvia pan né selezione.
    if (st._layout && y >= PC_HEADER_H && y < st._layout.plotY) {
      const ms = _pcMilestoneAt(x, y);
      if (ms && typeof tlMilestoneEdit === 'function') {
        _pcTooltip(null);
        tlMilestoneEdit(ms.m);
      }
      return;
    }
    _pcTooltip(null);
    if (window._tlPasteMode) {
      const row = _pcRowAtY(y);
      if (!row) return;
      if (row.job) {
        _pcToast('Per incollare scegli una risorsa: passa a 👥 Per risorsa.', 'info');
        return;
      }
      ev.preventDefault();
      const target = _pcPasteTarget(st._layout.msOf(x));
      Promise.resolve(typeof tlPasteAt === 'function' ? tlPasteAt(target, row.id) : null)
        .finally(() => { if (typeof tlExitPasteMode === 'function') tlExitPasteMode(); });
      return;
    }
    const hit = _pcBarAt(x, y);
    const mods = { add: ev.ctrlKey || ev.metaKey, range: ev.shiftKey };
    const edge = hit ? _pcEdgeAt(hit.bar, x) : null;
    if (hit && edge) {
      // Fase 5 — resize: si muove solo il bordo afferrato, sulla barra singola.
      st.drag = {
        mode: 'resize', edge, bar: hit.bar, row: hit.row,
        x0: x, y0: y, moved: false, s: hit.bar.s, e: hit.bar.e,
      };
    } else if (hit) {
      st.drag = {
        mode: 'bar', bar: hit.bar, row: hit.row, mods,
        x0: x, y0: y, moved: false, dMs: 0, targetRow: hit.row,
      };
    } else if (ev.shiftKey || st.areaMode) {
      // Area: le aree successive si sommano alla selezione (come il ROI vis).
      st.drag = { mode: 'area', x0: x, y0: y, x1: x, y1: y, moved: false };
    } else {
      st.drag = { mode: 'pan', x0: x, y0: y, from0: st.from, to0: st.to, scroll0: st.scrollY, moved: false, mods };
    }
  });

  // Doppio click: barra → dettaglio booking; vuoto → nuovo booking lì
  // (stesso comportamento della vista vis).
  cv.addEventListener('dblclick', (ev) => {
    const { x, y } = _pcCanvasPos(ev);
    if (x < PC_GUTTER_W || window._tlPasteMode) return;
    // Doppio click nel vuoto della banda milestone: nuova milestone quel giorno.
    if (st._layout && y >= PC_HEADER_H && y < st._layout.plotY) {
      if (!_pcMilestoneAt(x, y) && typeof tlMilestoneNewFromPicker === 'function') {
        tlMilestoneNewFromPicker(_pcNoonAt(st._layout.msOf(x)));
      }
      return;
    }
    const hit = _pcBarAt(x, y);
    if (hit) {
      if (typeof todoOpenDetail === 'function') todoOpenDetail(Number(hit.bar.bid));
      return;
    }
    const row = _pcRowAtY(y);
    // Vista "Per progetto": doppio click sul vuoto di un job = nuova milestone
    // del suo progetto (come vis); per risorsa = nuovo booking.
    if (row && row.job) {
      if (typeof tlMilestoneNew === 'function') {
        tlMilestoneNew(row.pid, row.projCode || '#' + row.pid, _pcNoonAt(st._layout.msOf(x)));
      }
    } else if (row && typeof tlbOpen === 'function') tlbOpen(row.id, new Date(st._layout.msOf(x)));
  });

  cv.addEventListener('contextmenu', (ev) => {
    const { x, y } = _pcCanvasPos(ev);
    if (x < PC_GUTTER_W || y < PC_HEADER_H) return;
    ev.preventDefault();
    _pcTooltip(null);
    if (st._layout && y < st._layout.plotY) { _pcMilestoneMenu(ev, x, y); return; }
    _pcContextMenu(ev, x, y);
  });

  if (window._pcGlobalBound) return;
  window._pcGlobalBound = true;

  window.addEventListener('mouseup', () => {
    const d = st.drag;
    if (!d) return;
    st.drag = null;
    const cvEl = document.getElementById('pc-canvas');
    if (cvEl) cvEl.style.cursor = 'default';
    _pcTooltip(null);
    if (d.mode === 'resize') {
      if (d.moved) _pcCommitResize(d);
      else _pcClickSelect(d.bar, {});
    } else if (d.mode === 'bar') {
      if (!d.moved) {
        _pcClickSelect(d.bar, d.mods);
      } else if (st.sel.has(d.bar.aid) && st.sel.size > 1) {
        _pcCommitMultiMove(d.dMs, 'Spostamento');
      } else {
        _pcCommitMove(d);
      }
    } else if (d.mode === 'area') {
      if (d.moved) _pcAreaSelect(d);
    } else if (d.mode === 'pan' && !d.moved && !(d.mods && d.mods.add) && st.sel.size) {
      _pcSelSet([]);   // click sul vuoto = azzera
    }
    _pcInvalidate();
  });

  // Esc durante un trascinamento/resize: annulla senza salvare. In cattura
  // su window, prima della tastiera condivisa (che con Esc azzererebbe la
  // selezione).
  window.addEventListener('keydown', (ev) => {
    if (ev.key !== 'Escape' || !st.drag) return;
    ev.preventDefault();
    ev.stopPropagation();
    st.drag = null;
    _pcTooltip(null);
    const cvEl = document.getElementById('pc-canvas');
    if (cvEl) cvEl.style.cursor = 'default';
    _pcInvalidate();
  }, true);

  // Tasto S = modalità area (stessa scorciatoia della vista vis).
  window.addEventListener('keydown', (ev) => {
    if (ev.key !== 's' && ev.key !== 'S') return;
    if (ev.ctrlKey || ev.metaKey || ev.altKey || ev.shiftKey) return;
    const tab = document.querySelector('.pl-tab.active');
    if (!tab || tab.dataset.view !== 'canvas') return;
    const ae = document.activeElement;
    if (ae && (/^(INPUT|TEXTAREA|SELECT)$/.test(ae.tagName) || ae.isContentEditable)) return;
    if (document.querySelector('.modal-overlay.open')) return;
    ev.preventDefault();
    pcToggleAreaMode();
  });

  window.addEventListener('resize', () => _pcInvalidate());
  // Riprende la pulsazione "in corso" quando la scheda torna visibile.
  document.addEventListener('visibilitychange', () => { if (!document.hidden) _pcInvalidate(); });

  // α.172.297 — Tema, font e scala dell'app cambiano solo classi/stile su
  // <html> (setTheme/setFont/scala UI): i colori del canvas sono letti dalle
  // CSS variables e messi in cache, quindi senza questo restavano i vecchi
  // fino al reload (segnalato da Matteo).
  if (typeof MutationObserver === 'function') {
    new MutationObserver(() => pcLookChanged())
      .observe(document.documentElement, { attributes: true, attributeFilter: ['class', 'style'] });
  }
  // Stesse preferenze cambiate da un'altra scheda (es. Impostazioni aperte a
  // parte): riallinea tema/font della pagina e ridisegna.
  window.addEventListener('storage', (ev) => {
    if (ev.key === 'mf_theme' && typeof applyTheme === 'function') applyTheme();
    else if (ev.key === 'mf_font' && typeof applyFont === 'function') applyFont();
    else if (ev.key === 'mf_tl_prefs' || ev.key === 'mf_tl_res_label_style') pcLookChanged();
  });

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

  if (d.mode === 'area') {
    d.x1 = Math.max(L.plotX, Math.min(L.plotX + L.plotW, x));
    d.y1 = Math.max(L.plotY, Math.min(L.plotY + L.plotH, y));
    _pcInvalidate();
    return;
  }

  if (d.mode === 'pan') {
    const perPx = _pcSpanMs() / L.plotW;
    st.from = new Date(d.from0.getTime() - dx * perPx);
    st.to = new Date(d.to0.getTime() - dx * perPx);
    const maxScroll = Math.max(0, L.total - L.plotH);
    st.scrollY = Math.max(0, Math.min(maxScroll, d.scroll0 - dy));
    pcRender();
    return;
  }

  const perPx = _pcSpanMs() / L.plotW;
  const rawMs = dx * perPx;
  const cv = document.getElementById('pc-canvas');

  if (d.mode === 'resize') {
    // Snap del bordo su orari puliti: 15 min fino a 3 giorni di vista, 1 ora
    // fino a un mese, poi giorno intero (relativo, per non finire sulla
    // mezzanotte UTC). Durata minima 15 minuti.
    const days = _pcSpanMs() / 86400000;
    const MIN = 15 * 60000;
    const orig = d.edge === 'l' ? d.bar.s : d.bar.e;
    let v;
    if (days > 31) v = orig + Math.round(rawMs / 86400000) * 86400000;
    else {
      const q = days <= 3 ? MIN : 3600000;
      v = Math.round((orig + rawMs) / q) * q;
    }
    if (d.edge === 'l') { d.s = Math.min(v, d.bar.e - MIN); d.e = d.bar.e; }
    else { d.e = Math.max(v, d.bar.s + MIN); d.s = d.bar.s; }
    if (cv) cv.style.cursor = 'ew-resize';
    const clash = _pcOverlaps(d.bar.rid, d.s, d.e, d.bar.aid);
    _pcDragTip(ev, d.s, d.e, _pcIsBlockedHard(d.bar.rid, d.s, d.e) ? '⛔ ferie/malattia'
      : (clash ? '⚠ si sovrappone a un altro booking' : ''));
    _pcInvalidate();
    return;
  }

  // Drag barra: snap a 15 minuti sotto i 3 giorni di vista, al giorno sopra.
  const snap = (_pcSpanMs() / 86400000 <= 3) ? 15 * 60000 : 86400000;
  d.dMs = Math.round(rawMs / snap) * snap;
  // Selezione multipla: si sposta solo nel tempo (il cambio risorsa di N
  // barre di risorse diverse non ha un significato univoco).
  const multi = st.sel.has(d.bar.aid) && st.sel.size > 1;
  const tgt = (multi || st.groupBy === 'project') ? null : _pcRowAtY(y);
  d.targetRow = tgt || d.row;
  if (cv) cv.style.cursor = 'grabbing';
  const extra = multi ? `${st.sel.size} barre`
    : (d.targetRow !== d.row ? '→ ' + d.targetRow.name : '');
  _pcDragTip(ev, d.bar.s + d.dMs, d.bar.e + d.dMs, extra);
  _pcInvalidate();
}

// Sovrapposizione con un'altra barra della stessa risorsa (barre caricate):
// è il conflitto che il server rifiuta con 409, mostrato prima del rilascio
// come il tl-conflict di vis.
function _pcOverlaps(rid, s, e, exceptAid) {
  for (const b of (window._pcState.byRow.get(rid) || [])) {
    if (b.aid !== exceptAid && b.s < e && b.e > s) return true;
  }
  return false;
}

// Bordo afferrabile per il resize: ±6px dal bordo, solo su barre di almeno
// 14px (sotto, tutta la barra serve per spostarla). Mai in paste-mode.
function _pcEdgeAt(bar, x) {
  const L = window._pcState._layout;
  if (!L || window._tlPasteMode) return null;
  const x1 = L.xOf(bar.s), x2 = L.xOf(bar.e);
  if (x2 - x1 < 14) return null;
  if (Math.abs(x - x1) <= 6) return 'l';
  if (Math.abs(x - x2) <= 6) return 'r';
  return null;
}

// Orario durante trascinamento e resize (come #tl-drag-overlay di vis):
// riusa il nodo del tooltip.
function _pcDragTip(ev, s, e, extra) {
  const tip = document.getElementById('pc-tip');
  if (!tip) return;
  const sd = new Date(s), ed = new Date(e);
  const sameDay = _pcDayKey(sd) === _pcDayKey(ed);
  const hm = d => _pcPad2(d.getHours()) + ':' + _pcPad2(d.getMinutes());
  const day = d => d.toLocaleDateString('it-IT', { weekday: 'short', day: 'numeric', month: 'short' });
  const h = (e - s) / 3600000;
  const dur = h >= 24 ? `${Math.floor(h / 24)}g ${+(h % 24).toFixed(2)}h` : `${+h.toFixed(2)}h`;
  const esc = s2 => String(s2).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  tip.innerHTML = `<div class="pc-tip-title">${esc(day(sd))} ${hm(sd)} → ${sameDay ? '' : esc(day(ed)) + ' '}${hm(ed)}</div>`
    + `<div class="pc-tip-row pc-tip-dur">${esc(dur)}</div>`
    + (extra ? `<div class="pc-tip-row pc-tip-badges">${esc(extra)}</div>` : '');
  tip.hidden = false;
  window._pcState.tipKey = 'drag';
  _pcTooltipMove(ev);
}

// Il ghost è disegnato subito dopo il frame corrente: niente DOM, solo un
// rettangolo tratteggiato sopra il canvas già dipinto.
function _pcPaintDragGhost(ctx) {
  const st = window._pcState;
  const d = st.drag;
  const L = st._layout;
  if (d && d.mode === 'resize' && d.moved && L) {
    const idx = _pcRowIndex(_pcRowKeyOf(d.bar));
    if (idx < 0) return;
    const y = L.plotY + L.tops[idx] - st.scrollY + _pcBarOffset(L.rows[idx], _pcLaneOf(d.bar));
    const blocked = _pcIsBlockedHard(d.bar.rid, d.s, d.e) || _pcOverlaps(d.bar.rid, d.s, d.e, d.bar.aid);
    ctx.save();
    ctx.beginPath();
    ctx.rect(L.plotX, L.plotY, L.plotW, L.plotH);
    ctx.clip();
    _pcRoundRect(ctx, L.xOf(d.s), y, Math.max(3, L.xOf(d.e) - L.xOf(d.s)), PC_BAR_H, PC_BAR_R);
    ctx.fillStyle = blocked ? 'rgba(239,68,68,0.35)' : 'rgba(255,255,255,0.12)';
    ctx.fill();
    ctx.setLineDash([4, 3]);
    ctx.strokeStyle = blocked ? '#ef4444' : '#ffffff';
    ctx.lineWidth = 1.5;
    ctx.stroke();
    ctx.setLineDash([]);
    ctx.restore();
    return;
  }
  if (!d || d.mode !== 'bar' || !d.moved || !L) return;
  const multi = st.sel.has(d.bar.aid) && st.sel.size > 1;
  // Ghost alla lane originale della barra, sulla riga di destinazione.
  const ghosts = multi
    ? [...st.sel.values()].map(b => { const full = st.byAid.get(b.aid) || b;
        return { b, rid: _pcRowKeyOf(full), lane: _pcLaneOf(full) }; })
    : [{ b: d.bar, rid: d.targetRow.id, lane: d.targetRow === d.row ? _pcLaneOf(d.bar) : 0 }];
  ctx.save();
  ctx.beginPath();
  ctx.rect(L.plotX, L.plotY, L.plotW, L.plotH);
  ctx.clip();
  ctx.setLineDash([4, 3]);
  ctx.strokeStyle = '#ffffff';
  ctx.lineWidth = 1.5;
  for (const g of ghosts) {
    const idx = _pcRowIndex(g.rid);
    if (idx < 0) continue;
    const row = L.rows[idx];
    const y = L.plotY + L.tops[idx] - st.scrollY + _pcBarOffset(row, Math.min(g.lane, (row.lanes || 1) - 1));
    const x1 = L.xOf(g.b.s + d.dMs);
    const x2 = L.xOf(g.b.e + d.dMs);
    _pcRoundRect(ctx, x1, y, Math.max(3, x2 - x1), PC_BAR_H, PC_BAR_R);
    ctx.stroke();
  }
  ctx.setLineDash([]);
  ctx.restore();
}

function _pcRowIndex(rid) {
  const L = window._pcState._layout;
  if (!L) return -1;
  for (let i = 0; i < L.rows.length; i++) if (L.rows[i].id === rid) return i;
  return -1;
}

// Rettangolo di selezione area: dipinto, non un overlay DOM da riposizionare.
function _pcPaintArea(ctx) {
  const st = window._pcState;
  const d = st.drag;
  if (!d || d.mode !== 'area' || !d.moved) return;
  const x = Math.min(d.x0, d.x1), y = Math.min(d.y0, d.y1);
  const w = Math.abs(d.x1 - d.x0), h = Math.abs(d.y1 - d.y0);
  ctx.save();
  ctx.fillStyle = 'rgba(98,114,245,0.14)';
  ctx.fillRect(x, y, w, h);
  ctx.setLineDash([4, 3]);
  ctx.strokeStyle = '#7e8ef7';
  ctx.lineWidth = 1.5;
  ctx.strokeRect(Math.round(x) + 0.5, Math.round(y) + 0.5, Math.round(w), Math.round(h));
  ctx.setLineDash([]);
  ctx.restore();
}

// Anteprima del paste-mode: le N barre del clipboard agganciate al mouse,
// rosse dove atterrerebbero su ferie/malattia. Stessa regola di tlPasteAt:
// il primo elemento va sulla riga puntata, gli altri restano sulla loro risorsa.
function _pcPaintPastePreview(ctx) {
  const st = window._pcState;
  const L = st._layout;
  const clip = window._tlClipboard || [];
  if (!window._tlPasteMode || !st.pasteAt || !L || !clip.length) return;
  const target = _pcPasteTarget(st.pasteAt.ms);
  const offset = target - new Date(clip[0].start).getTime();
  ctx.save();
  ctx.beginPath();
  ctx.rect(L.plotX, L.plotY, L.plotW, L.plotH);
  ctx.clip();
  const rowsHit = new Set();
  const marks = [];
  clip.forEach((it, i) => {
    const p = it.extendedProps || {};
    const rid = i === 0 ? st.pasteAt.rid : p.resource_id;
    const s = new Date(it.start).getTime() + offset;
    const e = new Date(it.end).getTime() + offset;
    const idx = _pcRowIndex(rid);
    if (idx < 0) return;
    rowsHit.add(idx);
    marks.push({ idx, s, e, blocked: _pcIsBlockedHard(rid, s, e) });
  });
  for (const idx of rowsHit) {
    const y = L.plotY + L.tops[idx] - st.scrollY;
    ctx.fillStyle = 'rgba(251,146,60,0.08)';
    ctx.fillRect(L.plotX, y, L.plotW, _pcRowH(L.rows[idx]));
  }
  for (const m of marks) {
    const y = L.plotY + L.tops[m.idx] - st.scrollY + _pcBarOffset(L.rows[m.idx], 0);
    const x1 = L.xOf(m.s), x2 = L.xOf(m.e);
    _pcRoundRect(ctx, x1, y, Math.max(3, x2 - x1), PC_BAR_H, PC_BAR_R);
    ctx.fillStyle = m.blocked ? 'rgba(239,68,68,0.55)' : 'rgba(251,146,60,0.45)';
    ctx.fill();
    ctx.setLineDash([4, 3]);
    ctx.strokeStyle = m.blocked ? '#ef4444' : '#fb923c';
    ctx.lineWidth = 1.5;
    ctx.stroke();
    ctx.setLineDash([]);
  }
  ctx.restore();
}

// Punto di atterraggio del paste: sotto i 3 giorni di vista snap a 15 min;
// sopra si sceglie il GIORNO e si conserva l'orario del primo elemento (a
// zoom mese uno snap orario farebbe atterrare i turni a orari casuali).
function _pcPasteTarget(ms) {
  const clip = window._tlClipboard || [];
  if (_pcSpanMs() / 86400000 <= 3 || !clip.length) {
    const q = 15 * 60000;
    return Math.round(ms / q) * q;
  }
  const a = new Date(clip[0].start);
  const d = _pcStartOfDay(new Date(ms));
  d.setHours(a.getHours(), a.getMinutes(), 0, 0);
  return d.getTime();
}

// Ferie/malattia note alla vista (finestra caricata). Fuori finestra non si
// sa: decide il server.
function _pcIsBlockedHard(rid, sMs, eMs) {
  const st = window._pcState;
  let d = _pcStartOfDay(new Date(sMs));
  const end = eMs - 1;
  for (let i = 0; d.getTime() <= end && i < 400; i++) {
    if (st.hard.has(rid + '|' + _pcDayKey(d))) return true;
    d = _pcAddDays(d, 1);
  }
  return false;
}

async function _pcCommitMove(d) {
  const st = window._pcState;
  const bar = d.bar;
  // Nella vista "Per progetto" la riga è il job: la barra resta sulla sua
  // risorsa (targetRow === row), cambia solo l'orario.
  const sameRow = d.targetRow === d.row || d.targetRow.id === bar.rid;
  if (!d.dMs && sameRow) return;
  const tgtRid = sameRow ? bar.rid : d.targetRow.id;

  const ns = new Date(bar.s + d.dMs);
  const ne = new Date(bar.e + d.dMs);
  const tgtDay = _pcDayKey(ns);

  // Guardia 1 — ferie/malattia sulla risorsa di destinazione: blocco hard.
  if (st.hard.has(tgtRid + '|' + tgtDay)) {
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
    // Stack undo condiviso con la vista vis: il toast con "Annulla" sostituisce
    // quello di conferma.
    if (typeof tlPushUndo === 'function') {
      tlPushUndo({ type: 'update_assignment', assignment_id: bar.aid,
                   prev: { start: bar.s, end: bar.e, resource_id: bar.rid } },
                 'Booking ' + (parts.join(' · ') || 'aggiornato'));
    } else {
      _pcToast('Booking ' + (parts.join(' · ') || 'aggiornato'), 'success');
    }
  } catch (err) {
    if (!(err && err._toastShown)) {
      _pcToast('Spostamento non riuscito: ' + ((err && err.message) || err), 'error');
    }
  } finally {
    pcRender(true);   // refetch: l'autorità è il server
  }
}

// Fase 5 — resize: stesse guardie dello spostamento sul nuovo intervallo
// (ferie/malattia blocco, festivo conferma solo se il resize ne aggiunge
// uno), PUT sull'assegnazione e voce di undo `update_assignment`.
async function _pcCommitResize(d) {
  const st = window._pcState;
  const bar = d.bar;
  if (d.s === bar.s && d.e === bar.e) return;
  if (_pcIsBlockedHard(bar.rid, d.s, d.e)) {
    _pcToast('Risorsa non disponibile in quei giorni (ferie/malattia).', 'error');
    return _pcInvalidate();
  }
  const newHol = [];
  for (let t = _pcStartOfDay(new Date(d.s)); t.getTime() < d.e; t = _pcAddDays(t, 1)) {
    const k = _pcDayKey(t);
    const inOld = t.getTime() < bar.e && _pcAddDays(t, 1).getTime() > bar.s;
    if (st.holidays.has(k) && !inOld) newHol.push(t);
  }
  if (newHol.length && !confirm('Il nuovo orario include un giorno festivo ('
      + newHol[0].toLocaleDateString('it-IT', { weekday: 'long', day: 'numeric', month: 'long' })
      + '). Continuare?')) return _pcInvalidate();

  const fd = new FormData();
  fd.append('start_datetime', _pcFmtLocalInput(new Date(d.s)));
  fd.append('end_datetime', _pcFmtLocalInput(new Date(d.e)));
  try {
    await api('PUT', '/planning/api/booking-assignments/' + bar.aid, fd);
    const h = (d.e - d.s) / 3600000;
    const label = 'Durata ' + (+h.toFixed(2)) + 'h';
    if (typeof tlPushUndo === 'function') {
      tlPushUndo({ type: 'update_assignment', assignment_id: bar.aid,
                   prev: { start: bar.s, end: bar.e, resource_id: bar.rid } }, label);
    } else {
      _pcToast(label, 'success');
    }
  } catch (err) {
    if (!(err && err._toastShown)) {
      _pcToast('Ridimensionamento non riuscito: ' + ((err && err.message) || err), 'error');
    }
  } finally {
    pcRender(true);
  }
}

// ── Selezione multipla ──────────────────────────────────────────────────────
// La selezione è per assignment_id e vive oltre i refetch: si tiene uno
// snapshot della barra, così resta valida anche se il pan la porta fuori dalla
// finestra caricata.

function _pcSelEntry(b) {
  return { aid: b.aid, bid: b.bid, rid: b.rid, s: b.s, e: b.e, st: b.st, lane: b.lane };
}

function _pcSelSet(ids) {
  const st = window._pcState;
  st.sel = new Map();
  for (const id of ids || []) {
    const b = st.byAid.get(Number(id));
    if (b) st.sel.set(b.aid, _pcSelEntry(b));
  }
  if (!st.sel.size) st.selAnchor = null;
  _pcSelChanged();
}

function _pcSelChanged() {
  _pcInvalidate();
  if (typeof tlOnSelectionChange === 'function') tlOnSelectionChange();
}

// Click = seleziona solo questa · Ctrl/⌘ = aggiungi/togli · Shift = intervallo
// sulla riga dell'ultima barra cliccata (altra riga: come Ctrl).
function _pcClickSelect(bar, mods) {
  const st = window._pcState;
  mods = mods || {};
  const a = st.selAnchor;
  if (mods.range && a && _pcRowKeyOf(a) === _pcRowKeyOf(bar)) {
    const lo = Math.min(a.s, bar.s), hi = Math.max(a.s, bar.s);
    const rowBars = st.groupBy === 'project' ? st.byJob.get(bar.prow) : st.byRow.get(bar.rid);
    for (const b of (rowBars || [])) {
      if (b.s >= lo && b.s <= hi) st.sel.set(b.aid, _pcSelEntry(b));
    }
  } else if (mods.add || mods.range) {
    if (st.sel.has(bar.aid)) st.sel.delete(bar.aid);
    else st.sel.set(bar.aid, _pcSelEntry(bar));
    st.selAnchor = bar;
  } else {
    st.sel = new Map([[bar.aid, _pcSelEntry(bar)]]);
    st.selAnchor = bar;
  }
  _pcSelChanged();
}

// Area: aggiunge alla selezione le barre che intersecano il rettangolo.
function _pcAreaSelect(d) {
  const st = window._pcState;
  const L = st._layout;
  if (!L) return;
  const x1 = Math.min(d.x0, d.x1), x2 = Math.max(d.x0, d.x1);
  const y1 = Math.min(d.y0, d.y1), y2 = Math.max(d.y0, d.y1);
  const msA = L.msOf(x1), msB = L.msOf(x2);
  for (let i = 0; i < L.rows.length; i++) {
    const rowY = L.plotY + L.tops[i] - st.scrollY;
    const rowH = _pcRowH(L.rows[i]);
    if (rowY + rowH < y1 || rowY > y2) continue;
    const arr = _pcRowBars(L.rows[i]);
    if (!arr) continue;
    for (const b of arr) {
      if (b.e < msA || b.s > msB) continue;
      const by = rowY + _pcBarOffset(L.rows[i], _pcLaneOf(b));
      if (by + PC_BAR_H < y1 || by > y2) continue;
      st.sel.set(b.aid, _pcSelEntry(b));
    }
  }
  _pcSelChanged();
}

// Dopo un refetch: aggiorna gli snapshot e scarta le barre che dovrebbero
// esserci (cadono nella finestra caricata) ma non ci sono più (eliminate,
// filtrate). Quelle fuori finestra restano: non si sa, e non si perde lavoro.
function _pcSelReconcile(wFrom, wTo) {
  const st = window._pcState;
  if (st.error || !st.sel.size) return;
  const f = wFrom.getTime(), t = wTo.getTime();
  let changed = false;
  for (const [aid, ent] of [...st.sel]) {
    const b = st.byAid.get(aid);
    if (b) { st.sel.set(aid, _pcSelEntry(b)); continue; }
    if (ent.e >= f && ent.s <= t) { st.sel.delete(aid); changed = true; }
  }
  if (changed && typeof tlOnSelectionChange === 'function') tlOnSelectionChange();
}

function pcToggleAreaMode(force) {
  const st = window._pcState;
  st.areaMode = (force == null) ? !st.areaMode : !!force;
  const btn = document.getElementById('pc-area-btn');
  if (btn) {
    btn.classList.toggle('active', st.areaMode);
    btn.setAttribute('aria-pressed', st.areaMode ? 'true' : 'false');
  }
  _pcToast(st.areaMode
    ? 'Modalità area: trascina sul vuoto per selezionare (le aree si sommano). S per uscire.'
    : 'Modalità area disattivata', 'info');
}

// ── Spostamento di gruppo (drag della selezione, frecce) ────────────────────
// Una sola /multi-move atomica: all-or-nothing lato server, un solo passo di
// undo. Come la vista vis, gli split della stessa risorsa (stesso booking,
// stessa risorsa) seguono la barra.
async function _pcCommitMultiMove(dMs, label) {
  const st = window._pcState;
  if (!dMs || !st.sel.size) return;
  const moving = new Map(st.sel);
  for (const ent of st.sel.values()) {
    for (const b of (st.byRow.get(ent.rid) || [])) {
      if (b.bid === ent.bid && !moving.has(b.aid)) moving.set(b.aid, _pcSelEntry(b));
    }
  }
  const items = [...moving.values()];

  for (const b of items) {
    if (_pcIsBlockedHard(b.rid, b.s + dMs, b.e + dMs)) {
      const row = st.rows.find(r => r.id === b.rid);
      _pcToast('Spostamento bloccato: ' + (row ? row.name : 'risorsa') + ' in ferie/malattia nel periodo di arrivo.', 'error');
      return;
    }
  }
  const hol = items.map(b => _pcDayKey(new Date(b.s + dMs))).find(k => st.holidays.has(k));
  if (hol && !confirm('Il ' + _pcParseDayKey(hol).toLocaleDateString('it-IT', { weekday: 'long', day: 'numeric', month: 'long' })
                      + ' è un giorno festivo. Spostare comunque?')) return;

  const moves = items.map(b => ({
    assignment_id: b.aid,
    new_start: _pcFmtLocalInput(new Date(b.s + dMs)),
    new_end: _pcFmtLocalInput(new Date(b.e + dMs)),
    new_resource_id: b.rid,
  }));
  const pre = items.map(b => ({ assignment_id: b.aid, start: b.s, end: b.e, resource_id: b.rid }));
  const fd = new FormData();
  fd.append('moves', JSON.stringify(moves));
  try {
    const res = await api('POST', '/planning/api/multi-move', fd);
    if (!res || !res.success) {
      _pcToast('Spostamento annullato: ' + ((res && res.message) || 'conflitto'), 'error');
    } else if (typeof tlPushUndo === 'function') {
      const h = dMs / 3600000;
      const shift = Math.abs(h) >= 24 ? (h / 24).toFixed(0) + 'g' : (Math.round(h * 4) / 4) + 'h';
      tlPushUndo({ type: 'multi_move', pre },
                 `${label}: ${res.moved} assegnazion${res.moved === 1 ? 'e' : 'i'} (${dMs > 0 ? '+' : ''}${shift})`);
    }
  } catch (err) {
    if (!(err && err._toastShown)) _pcToast('Spostamento non riuscito: ' + ((err && err.message) || err), 'error');
  } finally {
    pcRender(true);
  }
}

async function pcNudgeSelection(minutes) {
  return _pcCommitMultiMove(minutes * 60000, 'Nudge');
}

// ── Menu contestuale (riusa tlContextMenu: DOM puro) ───────────────────────

const PC_STATE_LABELS = {
  tentative: '⏳ Tentative',
  confirmed: '✓ Confermato',
  in_progress: '▶ In lavorazione',
  done: '✅ Fatto',
  not_done: '✗ Non fatto',
};

async function _pcFullOf(bar) {
  const v = window.PlanningView && PlanningView._views.canvas;
  const all = v ? await v.getFullBookingsOf([bar.bid]) : [];
  return { all, it: all.find(x => Number(x.assignment_id) === bar.aid) || null };
}

// Tasto destro sulla banda milestone: modifica quella sotto il puntatore,
// oppure nuova milestone in quel giorno (modal esistente di vis).
async function _pcMilestoneMenu(ev, x, y) {
  if (typeof tlContextMenu !== 'function') return;
  const st = window._pcState;
  const ms = _pcMilestoneAt(x, y);
  const menu = [];
  if (ms) menu.push({ label: '✏ Modifica milestone…', value: 'edit' });
  menu.push({ label: '⭐ Nuova milestone qui…', value: 'new' });
  menu.push({ label: '✕ Annulla', value: null });
  const choice = await tlContextMenu(ev.clientX, ev.clientY, menu);
  if (choice === 'edit' && typeof tlMilestoneEdit === 'function') tlMilestoneEdit(ms.m);
  else if (choice === 'new' && typeof tlMilestoneNewFromPicker === 'function') {
    tlMilestoneNewFromPicker(_pcNoonAt(st._layout.msOf(x)));
  }
}

async function _pcContextMenu(ev, x, y) {
  const st = window._pcState;
  if (typeof tlContextMenu !== 'function') return;
  const L = st._layout;
  const hit = _pcBarAt(x, y);

  if (!hit) {
    const row = _pcRowAtY(y);
    if (!row) return;
    const ms = L.msOf(x);
    if (row.job) {
      // Riga job (vista "Per progetto"): niente booking/incolla senza risorsa.
      const c = await tlContextMenu(ev.clientX, ev.clientY, [
        { label: '⭐ Nuova milestone per ' + (row.projCode || row.projName) + '…', value: 'ms' },
        { label: '✕ Annulla', value: null },
      ]);
      if (c === 'ms' && typeof tlMilestoneNew === 'function') {
        tlMilestoneNew(row.pid, row.projCode || '#' + row.pid, _pcNoonAt(ms));
      }
      return;
    }
    const clip = window._tlClipboard || [];
    const menu = [{ label: '+ Nuovo booking qui…', value: 'new' }];
    if (clip.length) menu.push({ label: `📋  Incolla qui (${clip.length})`, value: 'paste' });
    menu.push({ label: '✕ Annulla', value: null });
    const choice = await tlContextMenu(ev.clientX, ev.clientY, menu);
    if (choice === 'new' && typeof tlbOpenWithRange === 'function') {
      const s = new Date(ms); s.setMinutes(0, 0, 0);
      tlbOpenWithRange(row.id, s, new Date(s.getTime() + 3600000));
    } else if (choice === 'paste' && typeof tlPasteAt === 'function') {
      await tlPasteAt(_pcPasteTarget(ms), row.id);
    }
    return;
  }

  const bar = hit.bar;
  // Click destro fuori selezione = seleziona quella barra (come i file manager).
  if (!st.sel.has(bar.aid)) _pcClickSelect(bar, {});
  const n = st.sel.size;
  const cur = bar.st || 'confirmed';
  const stateSub = ['tentative', 'confirmed', 'in_progress', 'done', 'not_done']
    .filter(s => s !== cur)
    .map(s => ({ label: '   ' + PC_STATE_LABELS[s], value: 'state_' + s }));
  const menu = [
    { label: '✎  Modifica…', value: 'edit' },
    { label: '🏷  Stato: ' + PC_STATE_LABELS[cur].slice(2).trim(), submenu: stateSub },
    { label: n > 1 ? `📋  Copia selezione (${n})` : '📋  Copia', value: 'copy' },
    { label: '⊕  Duplica qui', value: 'duplicate' },
    { label: '📅  Duplica giorno dopo', value: 'duplicate_day' },
    { label: '📅  Duplica settimana dopo', value: 'duplicate_week' },
    { label: '↪  Sposta su altra risorsa…', value: 'reassign' },
  ];
  if (n > 1) menu.push({ label: `✏  Modifica in blocco (${n})`, value: 'bulk' });
  menu.push(n > 1
    ? { label: `🗑  Elimina selezione (${n})`, value: 'bulk_delete' }
    : { label: '🗑  Elimina assegnazione', value: 'delete' });
  menu.push({ label: '✕  Annulla', value: null });

  const choice = await tlContextMenu(ev.clientX, ev.clientY, menu);
  if (!choice) return;
  try {
    if (choice === 'edit') {
      if (typeof tlbOpenEdit === 'function') await tlbOpenEdit(bar.bid);
      else if (typeof todoOpenDetail === 'function') todoOpenDetail(bar.bid);
    } else if (String(choice).startsWith('state_')) {
      const newState = String(choice).replace(/^state_/, '');
      let reason = '';
      if (newState === 'not_done') {
        reason = prompt('Motivo "Non fatto" (richiesto):', '') || '';
        if (!reason.trim()) { _pcToast('Motivo obbligatorio per "Non fatto"', 'warning'); return; }
      }
      const fd = new FormData();
      fd.append('state', newState);
      if (reason) fd.append('not_done_reason', reason);
      await api('PATCH', `/planning/api/bookings/${bar.bid}/state`, fd);
      _pcToast('Stato: ' + PC_STATE_LABELS[newState].slice(2).trim(), 'success');
      pcRender(true);
    } else if (choice === 'copy') {
      await pcCopySelection();
    } else if (choice === 'duplicate') {
      const { all, it } = await _pcFullOf(bar);
      if (!it) throw new Error('Booking non trovato');
      const end = new Date(it.end).getTime();
      await _tlDoDuplicate({ start: new Date(end + 3600000), end: new Date(end + 7200000) }, it, all);
      pcRender(true);
    } else if (choice === 'duplicate_day' || choice === 'duplicate_week') {
      const { it } = await _pcFullOf(bar);
      if (!it) throw new Error('Booking non trovato');
      await tlInstantPaste([it], choice === 'duplicate_week' ? 7 : 1);
    } else if (choice === 'reassign') {
      const res = (typeof RESOURCES_SEED !== 'undefined' ? RESOURCES_SEED : [])
        .filter(r => r.id !== bar.rid)
        .slice().sort((a, b) => String(a.name || '').localeCompare(String(b.name || ''), 'it', { sensitivity: 'base' }));
      const rid = await tlContextMenu(ev.clientX, ev.clientY, res.map(r => ({ label: r.name, value: r.id })));
      const target = rid && st.rows.find(r => r.id === rid);
      if (target) {
        await _pcCommitMove({ bar, row: hit.row, targetRow: target, dMs: 0 });
      }
    } else if (choice === 'bulk') {
      tlOpenBulkModal();
    } else if (choice === 'bulk_delete') {
      await tlBulkDeleteSelection();
    } else if (choice === 'delete') {
      const r = await api('DELETE', `/planning/api/booking-assignments/${bar.aid}`);
      if (typeof tlPushUndo === 'function') {
        tlPushUndo({ type: 'remove_assignment', assignment_id: bar.aid,
                     snapshot: { booking_id: bar.bid, resource_id: bar.rid, start: bar.s, end: bar.e } },
                   r && r.booking_cancelled ? 'Assegnazione eliminata (booking annullato)' : 'Assegnazione eliminata');
      }
      st.sel.delete(bar.aid);
      _pcSelChanged();
      pcRender(true);
    }
  } catch (e) {
    if (!(e && e._toastShown)) _pcToast((e && e.message) || 'Errore', 'error');
  }
}

async function pcCopySelection() {
  const st = window._pcState;
  const v = window.PlanningView && PlanningView._views.canvas;
  if (!v || !st.sel.size) return;
  const full = await v.getFullBookings([...st.sel.keys()]);
  full.sort((a, b) => new Date(a.start) - new Date(b.start));
  window._tlClipboard = full;
  _pcToast(`Copiati ${full.length} booking. Ctrl+V incolla il giorno dopo · Ctrl+Shift+V scegli dove.`, 'info');
}

// ── Adattatore PlanningView (contratto in planning_page.js) ─────────────────
// planning_canvas.js carica PRIMA di planning_page.js: la registrazione
// avviene al primo render, quando PlanningView esiste.
function _pcRegisterView() {
  if (!window.PlanningView || PlanningView._views.canvas) return;
  const st = window._pcState;
  const fetchFull = async (bids) => {
    const ids = [...new Set((bids || []).map(Number).filter(Boolean))];
    if (!ids.length) return [];
    const r = await api('GET', '/planning/api/bookings?booking_id=' + ids.join(','));
    return Array.isArray(r) ? r : [];
  };
  const bidOf = (aid) => {
    const b = st.sel.get(Number(aid)) || st.byAid.get(Number(aid));
    return b ? b.bid : null;
  };
  PlanningView.register({
    id: 'canvas',
    getSelection() { return [...st.sel.keys()]; },
    setSelection(ids) { _pcSelSet(ids); },
    refresh() { return pcRender(true); },
    bookingIdsOf(aids) { return [...new Set((aids || []).map(bidOf).filter(Boolean))]; },
    assignmentsOfBookings(bids) {
      const want = new Set((bids || []).map(Number));
      return st.bars.filter(b => want.has(b.bid)).map(b => b.aid);
    },
    snapshot(aid) {
      const b = st.byAid.get(Number(aid)) || st.sel.get(Number(aid));
      return b ? { start: b.s, end: b.e, resource_id: b.rid } : null;
    },
    async getFullBookings(aids) {
      const want = new Set((aids || []).map(Number));
      const all = await fetchFull(this.bookingIdsOf(aids));
      return all.filter(x => want.has(Number(x.assignment_id)));
    },
    getFullBookingsOf(bids) { return fetchFull(bids); },
    isBlockedHard(rid, s, e) { return _pcIsBlockedHard(Number(rid), s, e); },
    // Il target del paste è già calcolato da _pcPasteTarget: niente arrotondamento.
    snapMinutes() { return 1; },
    hostEl() { return document.getElementById('pc-host'); },
    onPasteMode(on) {
      if (!on) st.pasteAt = null;
      const cv = document.getElementById('pc-canvas');
      if (cv) cv.style.cursor = on ? 'copy' : 'default';
      _pcInvalidate();
    },
  });
}

// ── Tooltip (un solo nodo DOM, riusato) ─────────────────────────────────────

function _pcTooltip(hit, ev) {
  const tip = document.getElementById('pc-tip');
  if (!tip) return;
  const st = window._pcState;
  if (!hit) { tip.hidden = true; st.tipKey = null; return; }
  st.tipKey = 'b' + hit.bar.aid;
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
    + `<div class="pc-tip-row">${esc(_pcResName(b.rid))}${hit.row.job ? ' · ' + esc(meta.l || '') : ''}</div>`
    + `<div class="pc-tip-row">${esc(fmt(b.s))} → ${esc(fmt(b.e))} · ${hours.toFixed(1)}h</div>`
    + `<div class="pc-tip-row pc-tip-state">${esc(PC_STATE_GLYPH[b.st] || '')} ${esc(b.st)}</div>`
    + (badges.length ? `<div class="pc-tip-row pc-tip-badges">${esc(badges.join(' · '))}</div>` : '')
    + '<div class="pc-tip-hint">Click seleziona · doppio click apre · trascina per spostare · bordi: durata · tasto destro: menu</div>';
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

// Tooltip generico con chiave: si ricostruisce solo quando cambia l'oggetto
// sotto il puntatore, altrimenti si sposta e basta.
function _pcShowTip(key, html, ev) {
  const st = window._pcState;
  const tip = document.getElementById('pc-tip');
  if (!tip) return;
  if (st.tipKey !== key) {
    tip.innerHTML = html;
    st.tipKey = key;
  }
  tip.hidden = false;
  _pcTooltipMove(ev);
}

function _pcEsc(s) {
  if (typeof escapeHtml === 'function') return escapeHtml(String(s == null ? '' : s));
  return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

function _pcFmtDay(iso) {
  return _pcParseDayKey(iso).toLocaleDateString('it-IT', { weekday: 'short', day: 'numeric', month: 'short', year: 'numeric' });
}

function _pcMilestoneTipHtml(m) {
  const sty = PC_MS_STATUS[m.status] || PC_MS_STATUS.pending;
  return `<div class="pc-tip-title">⭐ ${_pcEsc(m.project_code || '#' + m.project_id)} · ${_pcEsc(m.title)}</div>`
    + (m.project_title ? `<div class="pc-tip-row">${_pcEsc(m.project_title)}</div>` : '')
    + `<div class="pc-tip-row">${_pcEsc(_pcFmtDay(m.target_date))} · ${_pcEsc(sty.label)}</div>`
    + (m.description ? `<div class="pc-tip-row">${_pcEsc(String(m.description).slice(0, 200))}</div>` : '')
    + '<div class="pc-tip-hint">Click per modificare</div>';
}

// Ferie/malattia o timbratura sotto il puntatore, nel vuoto di una riga.
function _pcBackgroundAt(px, py) {
  const st = window._pcState;
  const L = st._layout;
  if (!L || px < L.plotX || py < L.plotY) return null;
  const row = _pcRowAtY(py);
  if (!row) return null;
  const ms = L.msOf(px);
  for (const u of (st.unav.get(row.id) || [])) {
    if (ms < u.s || ms >= u.e) continue;
    const sty = PC_UNAV_STYLE[u.k] || PC_UNAV_STYLE.other;
    const days = Math.round((u.e - u.s) / 86400000);
    const range = u.sd === u.ed ? _pcFmtDay(u.sd) : `${_pcFmtDay(u.sd)} → ${_pcFmtDay(u.ed)} (${days} giorni)`;
    return {
      key: 'u' + row.id + u.s + u.k,
      html: `<div class="pc-tip-title">${sty.icon} ${_pcEsc(sty.label)}</div>`
        + `<div class="pc-tip-row">👤 ${_pcEsc(row.name)}</div>`
        + `<div class="pc-tip-row">${_pcEsc(range)}</div>`
        + (u.reason ? `<div class="pc-tip-row">📝 ${_pcEsc(u.reason)}</div>` : '')
        + (u.status === 'pending' ? '<div class="pc-tip-row pc-tip-badges">⏳ In attesa di approvazione</div>' : ''),
    };
  }
  for (const p of (st.punches.get(row.id) || [])) {
    if (ms < p.s || ms >= p.e) continue;
    const f = (t) => new Date(t).toLocaleString('it-IT', { dateStyle: 'short', timeStyle: 'short' });
    return {
      key: 'p' + row.id + p.s,
      html: `<div class="pc-tip-title">Timbratura · ${_pcEsc(p.label)}</div>`
        + `<div class="pc-tip-row">👤 ${_pcEsc(row.name)}</div>`
        + `<div class="pc-tip-row">${_pcEsc(f(p.s))} → ${_pcEsc(f(p.e))}${p.h != null ? ' · ⏱ ' + _pcEsc(p.h) + 'h' : ''}</div>`,
    };
  }
  return null;
}

// Data a mezzogiorno del giorno sotto il puntatore: i modal milestone
// tagliano la data con toISOString, e la mezzanotte locale diventerebbe il
// giorno prima in UTC.
function _pcNoonAt(ms) {
  const d = _pcStartOfDay(new Date(ms));
  d.setHours(12, 0, 0, 0);
  return d;
}

// ── Toolbar ─────────────────────────────────────────────────────────────────

function pcToday() { pcNav(0); }

// ── Fase 8 (α.172.301) — contorno ───────────────────────────────────────────

// "Vai a": porta la data scelta vicino al bordo sinistro, stesso zoom.
function pcGoTo() {
  const inp = document.getElementById('pc-goto-date');
  const d = inp && inp.value ? _pcParseDayKey(inp.value) : null;
  if (!d || isNaN(d.getTime())) return;
  const st = window._pcState;
  const span = _pcSpanMs();
  st.from = new Date(d.getTime() - span * 0.1);
  st.to = new Date(st.from.getTime() + span);
  pcRender();
}

// Finestra dedicata senza menu (stessa pagina /planning/full della vista
// vis, con ?view=canvas). Filtri e preferenze arrivano dal localStorage.
function pcOpenStandalone() {
  const w = window.screen.availWidth || window.innerWidth;
  const h = window.screen.availHeight || window.innerHeight;
  const features = `width=${Math.min(w, 1800)},height=${Math.min(h, 1200)},menubar=no,toolbar=no,location=no,status=no`;
  const url = '/planning/full?view=canvas';
  if (!window.open(url, 'mf_timeline_canvas_full', features)) window.open(url, '_blank');
}

// Nella finestra dedicata (body.no-chrome, pagina senza scroll) il canvas
// prende tutta l'altezza rimasta sotto la toolbar, invece del calc fisso.
function _pcFitHeight() {
  const host = document.getElementById('pc-host');
  if (!host || !document.body.classList.contains('no-chrome')) return;
  const legend = document.querySelector('#view-canvas .pc-legend');
  const below = (legend ? legend.offsetHeight + 12 : 0) + 16;
  const h = Math.max(420, Math.floor(window.innerHeight - host.getBoundingClientRect().top - below));
  if (host.style.height !== h + 'px') host.style.height = h + 'px';
}

// Scorciatoie della canvas (diverse da quelle della vista vis: click
// seleziona, doppio click apre, bordi = durata, ...).
const PC_SHORTCUTS = [
  ['Click', 'plan.canvas.sc.click', 'Seleziona la barra'],
  ['Ctrl/⌘ + click', 'plan.canvas.sc.ctrl_click', 'Aggiunge o toglie dalla selezione'],
  ['Shift + click', 'plan.canvas.sc.shift_click', 'Seleziona un intervallo sulla riga'],
  ['Shift + trascina · S', 'plan.canvas.sc.area', 'Selezione ad area'],
  ['Doppio click', 'plan.canvas.sc.dblclick', 'Apre il booking · sul vuoto: nuovo booking'],
  ['Tasto destro', 'plan.canvas.sc.menu', 'Menu della barra o del punto'],
  ['Trascina barra', 'plan.canvas.sc.drag', 'Sposta (tutta la selezione se la barra è selezionata)'],
  ['Trascina bordo', 'plan.canvas.sc.resize', 'Cambia la durata'],
  ['Esc', 'plan.canvas.sc.esc', 'Annulla il trascinamento · azzera la selezione'],
  ['← / →', 'plan.canvas.sc.nudge', 'Sposta la selezione di 15 minuti'],
  ['Ctrl+C · Ctrl+V', 'plan.canvas.sc.copy', 'Copia · incolla il giorno dopo'],
  ['Ctrl+Shift+V', 'plan.canvas.sc.paste_mode', 'Incolla scegliendo dove'],
  ['Ctrl+Z · Ctrl+Y', 'plan.canvas.sc.undo', 'Annulla · ripeti'],
  ['Canc', 'plan.canvas.sc.delete', 'Elimina la selezione'],
  ['Rotella · Ctrl+rotella', 'plan.canvas.sc.wheel', 'Scorre le righe · zoom sul cursore'],
  ['Shift+rotella · trascina il vuoto', 'plan.canvas.sc.pan', 'Scorre nel tempo'],
  ['Click sul nome', 'plan.canvas.sc.name', 'Dettaglio risorsa (o job, per progetto)'],
];

function pcShortcutsToggle(ev) {
  if (ev) ev.stopPropagation();
  const old = document.getElementById('pc-shortcuts-pop');
  if (old) { old.remove(); return; }
  const t = (key, fb) => {
    const s = (typeof mfT === 'function') ? mfT(key) : null;
    return (s && s !== key) ? s : fb;
  };
  const pop = document.createElement('div');
  pop.id = 'pc-shortcuts-pop';
  pop.className = 'pc-shortcuts-pop';
  const title = document.createElement('div');
  title.className = 'pc-shortcuts-title';
  title.textContent = t('plan.canvas.shortcuts_title', 'Scorciatoie tastiera e mouse');
  pop.appendChild(title);
  for (const [keys, key, fb] of PC_SHORTCUTS) {
    const row = document.createElement('div');
    row.className = 'pc-shortcuts-row';
    const k = document.createElement('kbd');
    k.textContent = keys;
    const d = document.createElement('span');
    d.textContent = t(key, fb);
    row.appendChild(k);
    row.appendChild(d);
    pop.appendChild(row);
  }
  document.body.appendChild(pop);
  setTimeout(() => {
    const off = (e) => {
      if (!pop.contains(e.target)) { pop.remove(); document.removeEventListener('mousedown', off); }
    };
    document.addEventListener('mousedown', off);
  }, 50);
}

function pcSetColorBy(mode) {
  window._pcState.colorBy = mode || 'resource';
  try { localStorage.setItem('pc-color-by', window._pcState.colorBy); } catch (_) {}
  _pcInvalidate();
}

// Fase 7 — 👥 Per risorsa / 🎬 Per progetto (preferenza mf_tl_groupby).
function pcSetGroupBy(mode) {
  const st = window._pcState;
  st.groupBy = mode === 'project' ? 'project' : 'resource';
  try { localStorage.setItem('mf_tl_groupby', st.groupBy); } catch (_) {}
  window._tlGroupBy = st.groupBy;
  document.querySelectorAll('#pc-groupby button').forEach(b => {
    b.classList.toggle('active', b.dataset.groupby === st.groupBy);
  });
  _pcSyncGroupByControls();
  st.scrollY = 0;
  _pcSelSet([]);
  _pcInvalidate();
}

// "Nascondi risorse vuote" e "Colore" non valgono per progetto (righe = job
// con almeno una barra, colore = lavorazione): disattivati per non mentire.
function _pcSyncGroupByControls() {
  const proj = window._pcState.groupBy === 'project';
  for (const id of ['pc-hide-empty', 'pc-color-by']) {
    const el = document.getElementById(id);
    if (el) el.disabled = proj;
  }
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
    st.collapsed = new Set(JSON.parse(localStorage.getItem('pc-collapsed') || '[]'));
    st.showMs = localStorage.getItem('pc-show-ms') !== '0';
    st.groupBy = localStorage.getItem('mf_tl_groupby') === 'project' ? 'project' : 'resource';
  } catch (_) { /* localStorage negato: default */ }
  document.querySelectorAll('#pc-groupby button').forEach(b => {
    b.classList.toggle('active', b.dataset.groupby === st.groupBy);
  });
  _pcSyncGroupByControls();
  const msCb = document.getElementById('pc-show-ms');
  if (msCb) msCb.checked = st.showMs;
  st.look = null;   // il tema o le preferenze ⚙ possono essere cambiati altrove
  const ls = document.getElementById('pc-res-label-style');
  if (ls) {
    try { ls.value = localStorage.getItem('mf_tl_res_label_style') || 'auto'; } catch (_) {}
  }
  const cb = document.getElementById('pc-hide-empty');
  if (cb) cb.checked = st.hideEmpty;
  const sel = document.getElementById('pc-color-by');
  if (sel) sel.value = st.colorBy;
  // Stack undo e selezione sono condivisi: allinea la toolbar al rientro.
  if (typeof tlUpdateHistoryButtons === 'function') tlUpdateHistoryButtons();
  if (typeof tlOnSelectionChange === 'function') tlOnSelectionChange();
}
