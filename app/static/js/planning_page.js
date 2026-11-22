/* Claqo — planning_page.js
   Logica della pagina Pianificazione. Estratta dallo <script> inline di
   planning.html in v3.5.0-alpha.172.290: file cacheabile dal browser
   (planning.html scende da ~544 KB a ~120 KB).
   Ordine di caricamento: costanti/seeds inline (Jinja) → questo file.
*/
let calInstance = null;
let tlInstance = null;
let tlZoom = 'week';

// v3.5.0-alpha.172.290 — librerie pesanti in locale, caricate on-demand
// (mfEnsureScript in global.js) solo aprendo le viste che le usano.
const VENDOR_FC_JS   = '/static/vendor/fullcalendar-6.1.15.min.js';
const VENDOR_VIS_JS  = '/static/vendor/vis-timeline-graph2d-7.7.3.min.js';

// ── Filter autocomplete (v3.4.20.1) ────────────────────────
// Configurazione per ogni filtro autocomplete: data seed + campi search + display
const FA_CONFIG = {
  // v3.5.0-alpha.171.7 (TL-1) — Reparto come fa-multi chip-based
  dept: {
    data: () => DEPARTMENTS_SEED,
    search: (it, q) => (it.name||'').toLowerCase().includes(q),
    display: it => it.name,
    render: it => `<div style="display:flex; align-items:center; gap:6px;"><span style="display:inline-block; width:10px; height:10px; border-radius:3px; background:${it.color||'#6272f5'};"></span>${escapeHtml(it.name)}</div>`,
  },
  client: {
    data: () => CLIENTS_SEED,
    search: (it, q) => (it.name||'').toLowerCase().includes(q),
    display: it => it.name,
    render: it => `<div style="font-weight:500;">${escapeHtml(it.name)}</div>`,
  },
  project: {
    data: () => PROJECTS_SEED,
    search: (it, q) => ((it.code||'').toLowerCase().includes(q) || (it.title||'').toLowerCase().includes(q) || (it.client_name||'').toLowerCase().includes(q)),
    display: it => `${it.code} — ${it.title}`,
    render: it => `<div><span class="mono" style="color:#6272f5;">${escapeHtml(it.code)}</span> — ${escapeHtml(it.title||'')}</div><div class="fa-meta">${escapeHtml(it.client_name||'—')}</div>`,
  },
  job: {
    data: () => JOBS_SEED,
    search: (it, q) => ((it.code||'').toLowerCase().includes(q) || (it.title||'').toLowerCase().includes(q) || (it.client||'').toLowerCase().includes(q) || (it.project_code||'').toLowerCase().includes(q) || (it.project_title||'').toLowerCase().includes(q)),
    display: it => `${it.code} — ${it.title}`,
    render: it => `<div><span class="mono" style="color:#6272f5;">${escapeHtml(it.code)}</span> — ${escapeHtml(it.title||'')}</div><div class="fa-meta">${escapeHtml(it.client||'—')} · ${escapeHtml(it.project_code||'—')}</div>`,
  },
  resource: {
    data: () => RESOURCES_SEED,
    search: (it, q) => (it.name||'').toLowerCase().includes(q),
    display: it => it.name,
    render: it => {
      const dept = DEPARTMENTS_SEED.find(d => d.id === it.dept);
      return `<div style="display:flex; align-items:center; gap:6px;"><span style="display:inline-block; width:8px; height:8px; border-radius:50%; background:${it.color};"></span>${escapeHtml(it.name)}</div>${dept ? '<div class="fa-meta">'+escapeHtml(dept.name)+'</div>' : ''}`;
    },
  },
  // v3.5.0-alpha.171.10 (TL-3) — JCL dropdown async fetch da
  // /planning/api/jcl-search. Filtrato per progetti selezionati se ce ne sono.
  jcl: {
    // No data sync: dataset troppo grande (potenzialmente migliaia JCL).
    // fetchAsync chiamata da _faSearch su ogni input (debounced via 200ms
    // del listener input).
    fetchAsync: async (q) => {
      const params = new URLSearchParams();
      if (q) params.set('q', q);
      // Subfiltro progetto se selezionato in sidebar
      const projIds = _faGetIds('project');
      if (projIds.length) params.set('project_id', projIds.join(','));
      const jobIds = _faGetIds('job');
      if (jobIds.length) params.set('job_id', jobIds.join(','));
      params.set('limit', '20');
      try {
        return await api('GET', '/planning/api/jcl-search?' + params.toString());
      } catch (e) {
        return [];
      }
    },
    display: it => it._placeholder
      ? ('JCL #' + it.id)
      : (it.description || ('JCL #' + it.id)),
    render: it => {
      const desc = escapeHtml(it.description || '?');
      const jobC = escapeHtml(it.job_code || '');
      const projC = escapeHtml(it.project_code || '');
      const quoted = (it.quoted_total != null) ? ('€' + Number(it.quoted_total).toFixed(0)) : '';
      return `<div>${desc}</div><div class="fa-meta">${jobC} · ${projC} · ${quoted}</div>`;
    },
  },
};

// v3.4.47: helpers multi-select. Hidden value = comma-separated ids.
function _faGetIds(faKey) {
  const v = (document.getElementById('f-' + faKey).value || '').trim();
  if (!v) return [];
  return v.split(',').map(s => Number(s.trim())).filter(n => Number.isFinite(n) && n > 0);
}
function _faSetIds(faKey, ids) {
  const cleaned = (ids || []).filter((v, i, arr) => arr.indexOf(v) === i);
  document.getElementById('f-' + faKey).value = cleaned.join(',');
  _faRenderChips(faKey);
}
function _faRenderChips(faKey) {
  const wrap = document.querySelector(`[data-fa-wrap="${faKey}"]`);
  if (!wrap) return;
  const cfg = FA_CONFIG[faKey];
  const ids = _faGetIds(faKey);
  // Rimuovi chips esistenti, mantieni solo l'input
  wrap.querySelectorAll('.fa-chip').forEach(c => c.remove());
  const inp = wrap.querySelector('.fa-input');
  for (const id of ids) {
    // v3.5.0-alpha.171.10 (TL-3) — fallback su async cache per FA entries
    // che non hanno data sync (es. jcl). Se cache miss, mostra chip placeholder
    // con solo l'id (label "JCL #N") come fallback graceful.
    let item = null;
    if (cfg.data) item = cfg.data().find(x => x.id === id);
    if (!item && window._faAsyncCache && window._faAsyncCache[faKey]) {
      item = window._faAsyncCache[faKey][id];
    }
    if (!item) {
      // Fallback minimal chip: id-only display
      item = { id, _placeholder: true };
    }
    const chip = document.createElement('span');
    chip.className = 'fa-chip';
    chip.dataset.id = id;
    chip.innerHTML = `<span>${escapeHtml(cfg.display(item))}</span><button type="button" class="fa-chip-x" title="Rimuovi">✕</button>`;
    chip.querySelector('.fa-chip-x').addEventListener('click', (ev) => {
      ev.preventDefault();
      _faRemoveId(faKey, id);
    });
    wrap.insertBefore(chip, inp);
  }
}
function _faAddId(faKey, id) {
  const ids = _faGetIds(faKey);
  if (ids.includes(id)) return;
  ids.push(id);
  _faSetIds(faKey, ids);
  // Pulisce input ricerca per la prossima selezione
  const inp = document.querySelector(`[data-fa="${faKey}"]`);
  if (inp) inp.value = '';
  onFilterChange();
}
function _faRemoveId(faKey, id) {
  const ids = _faGetIds(faKey).filter(x => x !== id);
  _faSetIds(faKey, ids);
  onFilterChange();
}

// v3.5.0-alpha.171.10 (TL-3) — Cache per FA entries async (es. jcl).
// `_faAsyncCache[faKey][id] = item` riempito on-fetch / on-add; usato da
// _faRenderChips per cercare item di id già selezionati senza re-fetch.
window._faAsyncCache = window._faAsyncCache || {};

async function _faSearch(faKey) {
  const cfg = FA_CONFIG[faKey];
  if (!cfg) return;
  const inp = document.querySelector(`[data-fa="${faKey}"]`);
  const box = document.querySelector(`[data-fa-suggestions="${faKey}"]`);
  const q = (inp.value || '').toLowerCase().trim();
  const selected = new Set(_faGetIds(faKey));
  let items;
  if (cfg.fetchAsync) {
    // v3.5.0-alpha.171.10 — async pattern per JCL (e altri big-data)
    try {
      const fetched = await cfg.fetchAsync(q);
      // Popola cache per uso da _faRenderChips
      const cacheKey = faKey;
      window._faAsyncCache[cacheKey] = window._faAsyncCache[cacheKey] || {};
      for (const it of fetched) window._faAsyncCache[cacheKey][it.id] = it;
      items = fetched.filter(it => !selected.has(it.id));
    } catch (e) {
      box.textContent = 'Errore ricerca: ' + (e.message || '');
      box.style.display = 'block';
      return;
    }
  } else {
    items = cfg.data().filter(it => !selected.has(it.id));
    if (q) items = items.filter(it => cfg.search(it, q));
  }
  items = items.slice(0, 12);
  if (!items.length) {
    box.innerHTML = '<div class="fa-item" style="color:var(--text3); cursor:default;">Nessun risultato</div>';
    box.style.display = 'block';
    return;
  }
  box.innerHTML = items.map(it => `<div class="fa-item" data-fa-id="${it.id}">${cfg.render(it)}</div>`).join('');
  box.style.display = 'block';
  box.querySelectorAll('.fa-item').forEach(el => {
    el.addEventListener('mousedown', (ev) => {
      ev.preventDefault();
      const id = Number(el.dataset.faId);
      _faAddId(faKey, id);
      box.style.display = 'none';
    });
  });
}

// Setup listeners (eseguito una volta al load)
['dept','client','project','job','jcl','resource'].forEach(faKey => {
  const inp = document.querySelector(`[data-fa="${faKey}"]`);
  const box = document.querySelector(`[data-fa-suggestions="${faKey}"]`);
  if (!inp || !box) return;
  inp.addEventListener('input', () => _faSearch(faKey));
  inp.addEventListener('focus', () => _faSearch(faKey));
  inp.addEventListener('blur', () => setTimeout(() => box.style.display = 'none', 150));
  inp.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') { box.style.display = 'none'; inp.blur(); }
    // Backspace su input vuoto rimuove l'ultimo chip
    if (e.key === 'Backspace' && !inp.value) {
      const ids = _faGetIds(faKey);
      if (ids.length) {
        _faRemoveId(faKey, ids[ids.length - 1]);
      }
    }
  });
});

// ── URL state ───────────────────────────────────────────────
// alpha.38: aggiunti `time-from` / `time-to` (filtro client-side fascia oraria).
const FILTER_KEYS = ['q','dept','client','project','job','jcl','resource','status','kind','from','to','time-from','time-to','hide-not-done','dlv-status','dlv-qcsub','lavorazione'];
function readFiltersFromURL() {
  const p = new URLSearchParams(location.search);
  FILTER_KEYS.forEach(k => {
    const el = document.getElementById('f-' + k);
    if (!el) return;
    // v3.5.0-alpha.56: gestione checkbox separata (hide-not-done).
    if (el.type === 'checkbox') { el.checked = (p.get(k) === '1'); return; }
    // v3.5.0-alpha.170 — multi-select reparto: restore selectedOptions da CSV
    if (el.multiple && p.get(k)) {
      const vals = new Set(p.get(k).split(',').filter(Boolean));
      Array.from(el.options).forEach(o => { o.selected = vals.has(o.value); });
      return;
    }
    if (p.get(k)) el.value = p.get(k);
  });
  // v3.4.47: render chips multi per ogni filtro autocomplete
  ['dept','client','project','job','jcl','resource'].forEach(faKey => {
    _faRenderChips(faKey);
  });
}
function writeFiltersToURL(view) {
  const p = new URLSearchParams();
  p.set('view', view);
  FILTER_KEYS.forEach(k => {
    const el = document.getElementById('f-' + k);
    if (!el) return;
    if (el.type === 'checkbox') { if (el.checked) p.set(k, '1'); return; }
    // v3.5.0-alpha.170 — multi-select reparto: CSV se più valori selezionati.
    if (el.multiple) {
      const vals = Array.from(el.selectedOptions).map(o => o.value).filter(Boolean);
      if (vals.length) p.set(k, vals.join(','));
      return;
    }
    if (el.value) p.set(k, el.value);
  });
  history.replaceState(null, '', '/planning/?' + p.toString());
}
function getFilterParams() {
  const p = {};
  // time-from/time-to NON vanno nel QS backend (filtro è client-side); gli
  // altri sì.
  // v3.5.0-alpha.172.93 (Bundle K1) — `status` ora è BookingState (era JobStatus),
  // applicato client-side sui booking. NON viene passato come QS al backend
  // (i.e. `/planning/api/jobs` accetta JobStatus, incompatibile). Stesso per
  // `dlv-status` / `dlv-qcsub` che sono filtri Deliverable HUB.
  const map = {q:'q', dept:'department_id', client:'client_id', project:'project_id', job:'job_id', jcl:'job_cost_line_id', resource:'resource_id', kind:'kind', from:'from_date', to:'to_date'};
  for (const [k, key] of Object.entries(map)) {
    const el = document.getElementById('f-'+k);
    if (!el) continue;
    // v3.5.0-alpha.170 — multi-select reparto: backend accetta CSV su department_id.
    if (el.multiple) {
      const vals = Array.from(el.selectedOptions).map(o => o.value).filter(Boolean);
      if (vals.length) p[key] = vals.join(',');
      continue;
    }
    if (el.value) p[key] = el.value;
  }
  return p;
}
// alpha.38: filtro fascia oraria client-side. Ritorna {fromMin, toMin} in
// minuti dalla mezzanotte, oppure null se nessun filtro attivo.
function getTimeRangeFilter() {
  const a = (document.getElementById('f-time-from') || {}).value || '';
  const b = (document.getElementById('f-time-to') || {}).value || '';
  if (!a && !b) return null;
  const toMin = (s) => {
    const m = /^(\d{2}):(\d{2})$/.exec(s || '');
    if (!m) return null;
    return parseInt(m[1], 10) * 60 + parseInt(m[2], 10);
  };
  const fromMin = a ? (toMin(a) ?? 0) : 0;
  const toMinV = b ? (toMin(b) ?? 24*60) : 24*60;
  return { fromMin, toMin: toMinV };
}
// v3.5.0-alpha.56: filtro "nascondi non fatte" — scarta booking con
// execution_status=not_done. Applicato in tutte le viste lato client.
// Funziona sia per booking nel formato API standard (`extendedProps.execution_status`)
// sia per quelli "raw" del backend (`b.execution_status` direttamente).
function _isHideNotDoneActive() {
  const el = document.getElementById('f-hide-not-done');
  return !!(el && el.checked);
}
function filterBookingsHideNotDone(bookings) {
  if (!_isHideNotDoneActive() || !bookings || !bookings.length) return bookings;
  return bookings.filter(b => {
    const ex = (b && b.extendedProps && b.extendedProps.execution_status)
            || (b && b.execution_status) || '';
    return ex !== 'not_done';
  });
}

// v3.5.0-alpha.172.93 (Bundle K1) — filtro client-side "Stato booking"
// (BookingState canonico α.66.5). Applica `f-status` ai booking. Skip su
// vista deliverables (filtro non applicabile, già nascosto da visibility).
function filterBookingsByState(bookings) {
  const sel = document.getElementById('f-status');
  const v = sel && sel.value ? sel.value : '';
  if (!v || !bookings || !bookings.length) return bookings;
  return bookings.filter(b => {
    const st = (b && b.extendedProps && b.extendedProps.state)
            || (b && b.state)
            || (b && b.extendedProps && b.extendedProps.status)
            || (b && b.status) || '';
    return st === v;
  });
}

// Filtra una lista di booking lasciando solo quelli con almeno un assignment
// che interseca la fascia oraria [fromMin, toMin] (in minuti dal midnight).
function filterBookingsByTimeRange(bookings, range) {
  if (!range || !bookings || !bookings.length) return bookings;
  const { fromMin, toMin } = range;
  return bookings.filter(b => {
    const ass = b.assignments || [];
    if (!ass.length) return false;
    return ass.some(a => {
      const s = new Date(a.start_datetime);
      const e = new Date(a.end_datetime);
      // Minuti dalla mezzanotte LOCALE (per quel giorno)
      const sMin = s.getHours() * 60 + s.getMinutes();
      const eMin = e.getHours() * 60 + e.getMinutes();
      // Se l'assignment finisce il giorno DOPO mezzanotte (overnight),
      // eMin sarà < sMin. In quel caso considera due intervalli:
      // [sMin, 1440] e [0, eMin]. Per non complicare, in caso di overnight
      // accetta l'assignment se attraversa la fascia in un dei due segmenti.
      const overlap = (a0, a1, b0, b1) => a0 < b1 && a1 > b0;
      if (eMin >= sMin) return overlap(sMin, eMin, fromMin, toMin);
      return overlap(sMin, 1440, fromMin, toMin) || overlap(0, eMin, fromMin, toMin);
    });
  });
}
function buildQS(extra={}) {
  const p = {...getFilterParams(), ...extra};
  return new URLSearchParams(p).toString();
}

// ── Tabs ───────────────────────────────────────────────────
function setView(view) {
  // α.172.311 — vista vis-timeline rimossa: link/URL salvati con
  // view=timeline atterrano sulla timeline canvas.
  if (view === 'timeline') view = 'canvas';
  if (!VALID_VIEWS.includes(view)) view = 'jobs';
  document.querySelectorAll('.pl-tab').forEach(t => {
    t.classList.toggle('active', t.dataset.view === view);
  });
  document.querySelectorAll('.pl-view').forEach(v => {
    v.classList.toggle('active', v.id === 'view-' + view);
  });
  // v3.5.0-alpha.172.93 (Bundle K1) — filtri visibility per view
  applyFilterVisibilityForView(view);
  writeFiltersToURL(view);
  // v3.5.0-alpha.84 — Auto-collapse sidebar filtri sulle viste visuali
  // (calendar/timeline) per dare spazio massimo al rendering. Resta aperto
  // su jobs/agenda/todo dove i filtri sono operativi e la table è densa.
  // Se l'utente ha già toggled manualmente (chiave 'pl-filters-collapsed-user-set')
  // rispetta la sua scelta e non overridare.
  try {
    const userSet = localStorage.getItem('pl-filters-collapsed-user-set') === '1';
    if (!userSet) {
      const isVisualView = (view === 'calendar' || view === 'timeline'
                            || view === 'week' || view === 'canvas');
      setFiltersCollapsed(isVisualView, false);
    }
  } catch (_) {}
  renderView(view);
}
document.getElementById('pl-tabs').addEventListener('click', e => {
  const t = e.target.closest('.pl-tab');
  if (t) setView(t.dataset.view);
});
// v3.4.44: dropdown "per progetto" → ricarica su change
const pvSel = document.getElementById('proj-view-select');
if (pvSel) pvSel.addEventListener('change', () => {
  if (document.querySelector('.pl-tab.active')?.dataset.view === 'project') renderProjectView();
});

// v3.5.0-alpha.172.93 (Bundle K1) — Mostra/nasconde filtri sidebar in base
// alla view attiva. Elementi con `data-pl-views="planning"` sono visibili in
// tutte le viste TRANNE 'deliverables'. Elementi con `data-pl-views="deliverables"`
// solo in deliverables. Le label con `data-pl-label` cambiano testo in base
// alla view (es. "Da/A" → "Target da/a" su deliverables).
function applyFilterVisibilityForView(view) {
  const isDelv = (view === 'deliverables');
  document.querySelectorAll('[data-pl-views="planning"]').forEach(el => {
    el.style.display = isDelv ? 'none' : '';
  });
  document.querySelectorAll('[data-pl-views="deliverables"]').forEach(el => {
    el.style.display = isDelv ? '' : 'none';
  });
  document.querySelectorAll('[data-pl-label]').forEach(el => {
    el.textContent = isDelv
      ? (el.dataset.plLabelDeliverables || el.dataset.plLabelDefault || el.textContent)
      : (el.dataset.plLabelDefault || el.textContent);
  });
  // α.172.209 — placeholder #f-q view-specific: nei deliverable il campo
  // supporta multi-termine ';' (AND) + "frasi" tra virgolette.
  const fq = document.getElementById('f-q');
  if (fq) {
    fq.placeholder = isDelv
      ? 'codice, titolo, etichetta…  (; per combinare)'
      : 'codice, titolo…';
    fq.title = isDelv
      ? 'Più termini separati da ";" combinati in AND. Virgolette per frasi esatte. Es: XDCam; Sky'
      : '';
  }
}

function renderActiveFiltersBar() {
  const isDelv = document.querySelector('.pl-tab.active')?.dataset.view === 'deliverables';
  const labels = {
    q: 'Cerca', dept: 'Reparto', client: 'Cliente', project: 'Progetto',
    job: 'Job', jcl: 'Lavorazione', resource: 'Risorsa',
    status: isDelv ? null : 'Stato booking',
    kind: isDelv ? null : 'Tipo',
    'dlv-status': isDelv ? 'Stato delv' : null,
    'dlv-qcsub': isDelv ? 'QC sub' : null,
    from: isDelv ? 'Target da' : 'Dal',
    to: isDelv ? 'Target a' : 'Al',
  };
  const chips = [];
  // v3.5.0-alpha.56: chip "Nascondi non fatte" se attivo
  const hideNd = document.getElementById('f-hide-not-done');
  if (hideNd && hideNd.checked) {
    chips.push('<span class="chip">Nascondi non fatte</span>');
  }
  for (const k of Object.keys(labels)) {
    if (!labels[k]) continue;
    const el = document.getElementById('f-'+k);
    if (!el || !el.value) continue;
    if (FA_CONFIG[k]) {
      // v3.4.47: multi-id (comma-separated) → chip separato per ogni id
      const ids = el.value.split(',').map(s => Number(s.trim())).filter(Boolean);
      const items = ids.map(id => FA_CONFIG[k].data().find(x => x.id === id)).filter(Boolean);
      if (!items.length) continue;
      const display = items.length === 1
        ? FA_CONFIG[k].display(items[0])
        : `${items.length} selezionati`;
      chips.push(`<span class="chip">${labels[k]}: ${escapeHtml(display)}</span>`);
    } else if (el.tagName === 'SELECT') {
      chips.push(`<span class="chip">${labels[k]}: ${escapeHtml(el.options[el.selectedIndex].text)}</span>`);
    } else {
      chips.push(`<span class="chip">${labels[k]}: ${escapeHtml(el.value)}</span>`);
    }
  }
  document.getElementById('active-filters').innerHTML = chips.join('');
}

function onFilterChange() {
  renderActiveFiltersBar();
  // α.172.300 — il selettore "Vista risorse" segue i chip del filtro Risorsa.
  if (typeof rvSync === 'function') rvSync();
  // Re-render vista attiva
  const active = document.querySelector('.pl-tab.active');
  if (active) setView(active.dataset.view);
}

function resetFilters() {
  FILTER_KEYS.forEach(k => {
    const el = document.getElementById('f-'+k);
    if (!el) return;
    if (el.type === 'checkbox') { el.checked = false; return; }
    // v3.5.0-alpha.170 — multi-select: deseleziona tutto
    if (el.multiple) { Array.from(el.options).forEach(o => { o.selected = false; }); return; }
    el.value = '';
  });
  // v3.4.47: pulisce input ricerca + chips multi
  ['dept','client','project','job','jcl','resource'].forEach(faKey => {
    const inp = document.querySelector(`[data-fa="${faKey}"]`);
    if (inp) inp.value = '';
    _faRenderChips(faKey);
  });
  onFilterChange();
}

// ── Renderer per vista ─────────────────────────────────────
async function renderView(view) {
  if (view === 'jobs') return renderJobs();
  if (view === 'calendar') return renderCalendar();
  if (view === 'agenda') return renderAgenda();
  if (view === 'todo') return renderTodo();
  if (view === 'project') return renderProjectView();
  if (view === 'storyboard') return renderStoryboard();
  if (view === 'week') return pwRender();
  if (view === 'timeline') return renderTimeline();
  if (view === 'canvas') { pcInitPrefs(); return pcRender(); }
  if (view === 'deliverables') return renderDeliverableHub();
}

// ── v3.5.0-alpha.172.90 (Bundle J) — Deliverable HUB ──────────
const DH_STATUS_COLS = [
  { key: 'planned',     lbl: '⏸ Pianificato',  fg: '#94a3b8' },
  { key: 'in_progress', lbl: '▶ In lavorazione', fg: '#a7b3f9' },
  { key: 'qc',          lbl: '🔍 QC',          fg: '#fbbf24' },
  { key: 'delivered',   lbl: '📤 Consegnato',  fg: '#22c55e' },
  { key: 'closed',      lbl: '🔒 Chiuso',      fg: '#c084fc' },
];
const DH_BLOCK_DEFS = [
  ['video_specs', 'Video specs'],
  ['audio_specs', 'Audio specs'],
  ['text_specs', 'Text / subs specs'],
  ['head_format', 'Head format'],
  ['textless_format', 'Textless format'],
  ['naming_convention', 'Naming convention'],
  ['archive_specs', 'Archive specs'],
  ['metadata_requirements', 'Metadata requirements'],
];
let _dhItems = [];
let _dhTemplates = [];

function _dhClear(el) { while (el.firstChild) el.removeChild(el.firstChild); }
function _dhMakeEmpty(host, msg, color) {
  _dhClear(host);
  const e = document.createElement('div');
  e.className = 'pl-empty';
  if (color) e.style.color = color;
  e.textContent = msg;
  host.appendChild(e);
}

// α.172.209 — parser ricerca multi-termine per il filtro deliverable.
// Separa la stringa su ';' (fuori dalle virgolette), così "frasi" tra
// virgolette restano un unico termine anche se contengono spazi o ';'.
// Ritorna i termini lowercase non vuoti. Es:
//   'XDCam; Sky'        -> ['xdcam', 'sky']
//   '"XAVC Intra"; HLG' -> ['xavc intra', 'hlg']
function _parseSearchTerms(raw) {
  const terms = [];
  let buf = '', inQuote = false;
  for (let i = 0; i < raw.length; i++) {
    const ch = raw[i];
    if (ch === '"') { inQuote = !inQuote; continue; }
    if (ch === ';' && !inQuote) {
      const t = buf.trim(); if (t) terms.push(t.toLowerCase());
      buf = ''; continue;
    }
    buf += ch;
  }
  const last = buf.trim(); if (last) terms.push(last.toLowerCase());
  return terms;
}

async function renderDeliverableHub() {
  const host = document.getElementById('dh-host');
  const counter = document.getElementById('dh-counter');
  _dhMakeEmpty(host, 'Caricamento…');
  // v3.5.0-alpha.172.93 (Bundle K1) — filtri server-side via querystring
  const params = new URLSearchParams();
  const fStatus = document.getElementById('f-dlv-status')?.value || '';
  const fQc = document.getElementById('f-dlv-qcsub')?.value || '';
  const fProject = document.getElementById('f-project')?.value || '';
  const fJob = document.getElementById('f-job')?.value || '';
  if (fStatus) params.set('status', fStatus);
  if (fQc) params.set('qc_substatus', fQc);
  // multi-id CSV → invio solo PRIMO id (endpoint accetta singolo). Per multi
  // facciamo fallback a filtro client-side sotto.
  const firstId = (csv) => {
    const ids = (csv || '').split(',').map(s => s.trim()).filter(Boolean);
    return ids.length === 1 ? ids[0] : '';
  };
  if (firstId(fProject)) params.set('project_id', firstId(fProject));
  if (firstId(fJob)) params.set('job_id', firstId(fJob));
  const qs = params.toString();
  try {
    const data = await api('GET', '/jobs/api/deliverables/list' + (qs ? '?' + qs : ''));
    let items = data.items || [];
    // Filtri client-side per multi-id (progetto/job/risorsa), date range,
    // ricerca testo. Resource filtra su primary_resource_id.
    const projIds = (fProject || '').split(',').map(s => Number(s.trim())).filter(Boolean);
    const jobIds = (fJob || '').split(',').map(s => Number(s.trim())).filter(Boolean);
    const resIds = ((document.getElementById('f-resource')?.value) || '').split(',').map(s => Number(s.trim())).filter(Boolean);
    // v3.5.0-alpha.172.180 — filtro reparto (multi CSV) sui deliverable. Il
    // department_id arriva ora dal server (JCL→price_item, fallback risorsa).
    const deptIds = ((document.getElementById('f-dept')?.value) || '').split(',').map(s => Number(s.trim())).filter(Boolean);
    const fromD = document.getElementById('f-from')?.value || '';
    const toD = document.getElementById('f-to')?.value || '';
    // α.172.209 — ricerca multi-termine: separa su ';' (rispettando "frasi"
    // tra virgolette), termini combinati in AND. Es. 'XDCam; Sky' = deliverable
    // che contengono ENTRAMBI; '"XAVC Intra"; HLG' = frase esatta + termine.
    const qTerms = _parseSearchTerms((document.getElementById('f-q')?.value) || '');
    if (projIds.length > 1) items = items.filter(d => projIds.includes(d.project_id));
    if (jobIds.length > 1) items = items.filter(d => jobIds.includes(d.job_id));
    if (resIds.length) items = items.filter(d => d.primary_resource_id && resIds.includes(d.primary_resource_id));
    if (deptIds.length) items = items.filter(d => d.department_id && deptIds.includes(d.department_id));
    if (fromD) items = items.filter(d => !d.target_delivery_date || d.target_delivery_date >= fromD);
    if (toD) items = items.filter(d => !d.target_delivery_date || d.target_delivery_date <= toD);
    // α.172.203 (Task 5) — ricerca generica estesa a etichetta (section_label)
    // e broadcaster: digitare "Sky"/"NBCU" in #f-q filtra anche per etichetta.
    // α.172.209 — ogni termine (AND) deve matchare almeno un campo cercabile.
    if (qTerms.length) items = items.filter(d => {
      const hay = [d.name, d.job_code, d.project_code, d.project_title,
                   d.quote_number, d.section_label, d.broadcaster]
        .map(x => (x || '').toLowerCase()).join('  ');
      return qTerms.every(t => hay.includes(t));
    });
    _dhItems = items;
    counter.textContent = `${_dhItems.length} deliverable`;
  } catch (e) {
    _dhMakeEmpty(host, 'Errore: ' + (e.message || ''), 'var(--rose)');
    return;
  }
  if (!_dhTemplates.length) {
    try {
      const res = await api('GET', '/delivery-templates/api/list');
      _dhTemplates = Array.isArray(res) ? res : (res.items || []);
    } catch(_) { _dhTemplates = []; }
  }
  _dhRenderFiltered();
}

// α.172.203 (Task 5) — renderizza _dhItems (già filtrati da #f-q in
// renderDeliverableHub, etichetta inclusa) nella modalità corrente.
function _dhRenderFiltered() {
  const host = document.getElementById('dh-host');
  if (!host) return;
  const items = _dhItems;
  const counter = document.getElementById('dh-counter');
  if (counter) counter.textContent = `${_dhItems.length} deliverable`;
  const mode = document.getElementById('dh-mode').value;
  if (mode === 'list') dhRenderList(host, items);
  else dhRenderKanban(host, items);
}

document.addEventListener('change', e => {
  // α.172.203 — cambio vista (kanban/lista): re-render senza reload.
  if (e.target && e.target.id === 'dh-mode') _dhRenderFiltered();
});

function dhRenderKanban(host, items) {
  const byStatus = {};
  DH_STATUS_COLS.forEach(c => byStatus[c.key] = []);
  items.forEach(d => { if (byStatus[d.status]) byStatus[d.status].push(d); });
  _dhClear(host);
  const board = document.createElement('div');
  board.style.cssText = 'display:grid; grid-template-columns:repeat(5,minmax(220px,1fr)); gap:10px;';
  DH_STATUS_COLS.forEach(col => {
    const colDiv = document.createElement('div');
    colDiv.className = 'dh-col';
    colDiv.dataset.status = col.key;
    colDiv.style.cssText = 'background:var(--bg3); border:1px solid var(--border); border-radius:6px; padding:8px; min-height:340px; display:flex; flex-direction:column; gap:6px;';
    const head = document.createElement('div');
    head.style.cssText = `font-size:11px; text-transform:uppercase; letter-spacing:0.06em; color:${col.fg}; font-weight:600; padding:2px 4px 6px; border-bottom:1px solid var(--border); margin-bottom:4px;`;
    head.textContent = `${col.lbl} (${byStatus[col.key].length})`;
    colDiv.appendChild(head);
    byStatus[col.key].forEach(d => colDiv.appendChild(dhBuildCard(d, col.fg)));
    colDiv.addEventListener('dragover', dhDragOver);
    colDiv.addEventListener('drop', dhDrop);
    board.appendChild(colDiv);
  });
  host.appendChild(board);
}

function dhBuildCard(d, colorFg) {
  const card = document.createElement('div');
  card.className = 'dh-card';
  card.draggable = true;
  card.dataset.deliverableId = d.id;
  card.dataset.status = d.status;
  card.style.cssText = 'background:var(--bg2); border:1px solid var(--border); border-radius:5px; padding:8px 10px; cursor:grab; font-size:12px;';
  const name = document.createElement('div');
  name.style.cssText = 'font-weight:600; margin-bottom:3px;';
  name.textContent = d.name || '';
  card.appendChild(name);
  const sub = document.createElement('div');
  sub.className = 'text-xs text-muted';
  sub.textContent = (d.project_code || d.project_title || (d.job_code || `Job #${d.job_id}`)) + ' · ' + (d.unit || '—');
  card.appendChild(sub);
  // α.172.202 — badge etichetta sezione nella card kanban
  if (d.section_label) {
    const labelBadge = document.createElement('span');
    labelBadge.style.cssText = 'display:inline-block;margin-top:3px;background:rgba(167,139,250,0.15);color:#a78bfa;border:1px solid rgba(167,139,250,0.3);border-radius:8px;font-size:10px;font-weight:600;padding:1px 6px;';
    labelBadge.textContent = '📦 ' + d.section_label;
    card.appendChild(labelBadge);
  }
  // v3.5.0-alpha.172.187 — quotazione sorgente del deliverable
  if (d.quote_number) {
    const qn = document.createElement('div');
    qn.className = 'text-xs mono';
    qn.style.cssText = 'color:#6272f5; margin-top:2px;';
    qn.textContent = '📄 ' + d.quote_number;
    card.appendChild(qn);
  }
  if (d.qc_substatus) {
    const qc = document.createElement('div');
    qc.className = 'text-xs';
    qc.style.cssText = `margin-top:4px; color:${colorFg};`;
    qc.textContent = 'QC: ' + d.qc_substatus;
    card.appendChild(qc);
  }
  if (d.target_delivery_date) {
    const dt = document.createElement('div');
    dt.className = 'text-xs text-muted';
    dt.style.marginTop = '2px';
    dt.textContent = '📅 ' + d.target_delivery_date;
    card.appendChild(dt);
  }
  // v3.5.0-alpha.172.100 — QC modal trigger su ogni card
  const qcBtn = document.createElement('button');
  qcBtn.className = 'btn btn-ghost btn-sm';
  qcBtn.style.cssText = 'color:#fbbf24;font-size:11px;padding:2px 6px;margin-top:5px;';
  qcBtn.textContent = '🔍 QC';
  qcBtn.title = 'QC: storia eventi + nuovo round';
  qcBtn.addEventListener('click', (e) => {
    e.stopPropagation();
    window.qcmOnUpdate = () => renderDeliverableHub();
    openQcModal(d.id, d.name || ('#' + d.id));
  });
  card.appendChild(qcBtn);
  card.addEventListener('click', () => dsmOpen(d.id));
  card.addEventListener('dragstart', dhDragStart);
  card.addEventListener('dragend', dhDragEnd);
  return card;
}

function dhRenderList(host, items) {
  _dhClear(host);
  if (!items.length) { _dhMakeEmpty(host, 'Nessun deliverable'); return; }
  const table = document.createElement('table');
  table.style.width = '100%';
  const thead = document.createElement('thead');
  const trh = document.createElement('tr');
  // α.172.202 — colonna "Etichetta" aggiunta dopo Nome
  ['Nome','Etichetta','Progetto','Job','Quote','Stato','QC sub','Unit','Qty','Target','QC'].forEach(h => {
    const th = document.createElement('th'); th.textContent = h; trh.appendChild(th);
  });
  thead.appendChild(trh); table.appendChild(thead);
  const tbody = document.createElement('tbody');
  items.forEach(d => {
    const tr = document.createElement('tr');
    tr.style.cursor = 'pointer';
    tr.onclick = () => dsmOpen(d.id);
    const tdN = document.createElement('td');
    const b = document.createElement('b'); b.textContent = d.name || ''; tdN.appendChild(b);
    tr.appendChild(tdN);
    // α.172.202 — badge etichetta sezione (section_label)
    const tdLabel = document.createElement('td');
    if (d.section_label) {
      const badge = document.createElement('span');
      badge.style.cssText = 'background:rgba(167,139,250,0.15);color:#a78bfa;border:1px solid rgba(167,139,250,0.3);border-radius:8px;font-size:10px;font-weight:600;padding:2px 7px;white-space:nowrap;';
      badge.textContent = '📦 ' + escapeHtml(d.section_label);
      tdLabel.appendChild(badge);
      if (d.broadcaster || d.template_code) {
        const sub = document.createElement('div');
        sub.style.cssText = 'font-size:10px;color:var(--text3);margin-top:2px;';
        sub.textContent = [d.broadcaster, d.template_code].filter(Boolean).join(' · ');
        tdLabel.appendChild(sub);
      }
    } else {
      tdLabel.textContent = '—';
      tdLabel.className = 'text-muted text-sm';
    }
    tr.appendChild(tdLabel);
    const cols = [
      d.project_code || d.project_title || '—',
      d.job_code || '—',
      d.quote_number || '—',
      d.status,
      d.qc_substatus || '—',
      d.unit || '—',
      `${(d.quantity_delivered||0).toFixed(2)} / ${(d.quantity_planned||0).toFixed(2)}`,
      d.target_delivery_date || '—',
    ];
    cols.forEach((v, idx) => {
      const td = document.createElement('td');
      if (idx === 6) td.className = 'mono text-right';       // Qty
      else if (idx === 2) td.className = 'mono text-sm';     // Quote (numero)
      else td.className = 'text-sm';
      td.textContent = v;
      tr.appendChild(td);
    });
    // v3.5.0-alpha.172.100 — colonna QC trigger
    const tdQc = document.createElement('td');
    tdQc.className = 'text-center';
    const qcBtn = document.createElement('button');
    qcBtn.className = 'btn btn-ghost btn-sm';
    qcBtn.style.cssText = 'color:#fbbf24;font-size:11px;padding:2px 6px;';
    qcBtn.textContent = '🔍 QC';
    qcBtn.title = 'QC: storia eventi + nuovo round';
    qcBtn.addEventListener('click', (e) => {
      e.stopPropagation();
      window.qcmOnUpdate = () => renderDeliverableHub();
      openQcModal(d.id, d.name || ('#' + d.id));
    });
    tdQc.appendChild(qcBtn);
    tr.appendChild(tdQc);
    tbody.appendChild(tr);
  });
  table.appendChild(tbody);
  host.appendChild(table);
}

let _dhDragId = null;
function dhDragStart(e) {
  _dhDragId = parseInt(e.currentTarget.dataset.deliverableId, 10);
  e.currentTarget.style.opacity = '0.4';
  e.dataTransfer.effectAllowed = 'move';
}
function dhDragEnd(e) {
  e.currentTarget.style.opacity = '1';
  _dhDragId = null;
  document.querySelectorAll('.dh-col').forEach(c => c.style.background = 'var(--bg3)');
}
function dhDragOver(e) {
  e.preventDefault();
  e.currentTarget.style.background = 'rgba(98,114,245,0.10)';
}
function dhDrop(e) {
  e.preventDefault();
  e.currentTarget.style.background = 'var(--bg3)';
  if (!_dhDragId) return;
  const newStatus = e.currentTarget.dataset.status;
  const card = document.querySelector(`.dh-card[data-deliverable-id="${_dhDragId}"]`);
  if (!card) return;
  if (card.dataset.status === newStatus) return;
  let qc_sub = '';
  if (newStatus === 'qc') qc_sub = 'in_progress';
  dhUpdateStatus(_dhDragId, newStatus, qc_sub);
}

async function dhUpdateStatus(deliverableId, newStatus, qcSubstatus) {
  if (newStatus === 'closed') {
    if (!confirm('Chiusura formale (irreversibile). Procedere?')) { renderDeliverableHub(); return; }
    try {
      const r = await fetch(`/jobs/api/deliverables/${deliverableId}/close`, {
        method: 'POST', credentials: 'same-origin',
      });
      if (!r.ok) { const err = await r.json().catch(()=>({})); throw new Error(err.detail || 'Errore'); }
      toast('🔒 Chiuso', 'success');
    } catch(e) { toast(e.message || 'Errore', 'error'); }
    renderDeliverableHub();
    return;
  }
  try {
    const fd = new FormData();
    fd.append('status', newStatus);
    if (qcSubstatus) fd.append('qc_substatus', qcSubstatus);
    const r = await fetch(`/jobs/api/deliverables/${deliverableId}`, {
      method: 'PUT', body: fd, credentials: 'same-origin',
    });
    if (!r.ok) { const err = await r.json().catch(()=>({})); throw new Error(err.detail || 'Errore'); }
    toast(`Stato → ${newStatus}${qcSubstatus ? '·' + qcSubstatus : ''}`, 'success', 1500);
  } catch(e) { toast(e.message || 'Errore', 'error'); }
  renderDeliverableHub();
}

// v3.5.0-alpha.172.105 — Mode 'pretty' (human-readable key-value) vs 'raw' (JSON textarea)
let _dsmMode = 'pretty';
let _dsmCurrentSpec = {};

function dsmToggleMode() {
  _dsmMode = (_dsmMode === 'pretty') ? 'raw' : 'pretty';
  // Sync: se passi da raw→pretty, riparsa textarea per non perdere modifiche
  if (_dsmMode === 'pretty') {
    document.querySelectorAll('#dsm-blocks-host textarea').forEach(ta => {
      const k = ta.dataset.block;
      const v = ta.value.trim();
      if (!v) { delete _dsmCurrentSpec[k]; return; }
      try { _dsmCurrentSpec[k] = JSON.parse(v); }
      catch(_) { /* invalid: skip, user vede raw warning */ }
    });
  }
  document.getElementById('dsm-toggle-mode').textContent =
    (_dsmMode === 'pretty') ? '📝 Modifica JSON' : '👁 Vista leggibile';
  dsmRenderBlocks();
}

function dsmRenderBlocks() {
  const host = document.getElementById('dsm-blocks-host');
  _dhClear(host);
  DH_BLOCK_DEFS.forEach(([key, lbl]) => {
    const block = _dsmCurrentSpec[key] || null;
    const card = document.createElement('div');
    card.style.cssText = 'background:var(--bg3); border:1px solid var(--border); border-radius:6px; padding:10px 12px;';
    const lblEl = document.createElement('label');
    lblEl.style.cssText = 'font-size:11px; text-transform:uppercase; letter-spacing:0.06em; color:var(--text3); font-weight:600; display:block; margin-bottom:6px;';
    lblEl.textContent = lbl;
    card.appendChild(lblEl);
    if (_dsmMode === 'raw') {
      const ta = document.createElement('textarea');
      ta.dataset.block = key;
      ta.style.cssText = 'width:100%; min-height:70px; background:var(--bg2); color:var(--text); border:1px solid var(--border); border-radius:4px; padding:6px 8px; font-family:var(--font-mono); font-size:12px; resize:vertical;';
      ta.placeholder = `{ } — JSON libero per ${lbl.toLowerCase()}`;
      if (block != null) ta.value = JSON.stringify(block, null, 2);
      card.appendChild(ta);
    } else {
      // Pretty mode: rendering key-value editable
      const prettyHost = document.createElement('div');
      prettyHost.dataset.block = key;
      prettyHost.className = 'dsm-pretty-block';
      dsmRenderPretty(prettyHost, block, key);
      card.appendChild(prettyHost);
    }
    host.appendChild(card);
  });
}

// Render ricorsivo di un dict in stile chiave-valore editabile
function dsmRenderPretty(host, obj, blockKey, depth = 0) {
  _dhClear(host);
  if (obj == null || (typeof obj === 'object' && Object.keys(obj).length === 0)) {
    const empty = document.createElement('div');
    empty.className = 'text-muted text-sm';
    empty.style.cssText = 'padding:6px 0;font-style:italic;';
    empty.textContent = '— Nessuna specifica. Usa "Pre-fill da template" o "🤖 AI", oppure "📝 Modifica JSON" per inserire a mano.';
    host.appendChild(empty);
    return;
  }
  const table = document.createElement('table');
  table.style.cssText = 'width:100%;border-collapse:collapse;font-size:13px;';
  if (Array.isArray(obj)) {
    obj.forEach((item, idx) => {
      const tr = document.createElement('tr');
      tr.style.borderBottom = '1px solid var(--border)';
      const tdK = document.createElement('td');
      tdK.style.cssText = 'padding:5px 8px;color:var(--text3);font-weight:600;width:80px;font-size:11px;text-transform:uppercase;letter-spacing:0.04em;';
      tdK.textContent = '#' + (idx + 1);
      const tdV = document.createElement('td');
      tdV.style.cssText = 'padding:5px 8px;';
      if (typeof item === 'object' && item !== null) {
        const sub = document.createElement('div');
        sub.style.cssText = 'padding-left:10px;border-left:2px solid var(--border);';
        dsmRenderPretty(sub, item, blockKey + '[' + idx + ']', depth + 1);
        tdV.appendChild(sub);
      } else {
        tdV.textContent = String(item);
      }
      tr.appendChild(tdK); tr.appendChild(tdV);
      table.appendChild(tr);
    });
  } else {
    Object.entries(obj).forEach(([k, v]) => {
      const tr = document.createElement('tr');
      tr.style.borderBottom = '1px solid var(--border)';
      const tdK = document.createElement('td');
      tdK.style.cssText = 'padding:5px 8px;color:var(--indigo2);font-weight:600;width:32%;vertical-align:top;';
      tdK.textContent = dsmHumanizeKey(k);
      const tdV = document.createElement('td');
      tdV.style.cssText = 'padding:5px 8px;color:var(--text);word-break:break-word;';
      if (typeof v === 'object' && v !== null) {
        const sub = document.createElement('div');
        sub.style.cssText = 'padding-left:8px;border-left:2px solid var(--border);';
        dsmRenderPretty(sub, v, blockKey + '.' + k, depth + 1);
        tdV.appendChild(sub);
      } else {
        // Editable inline: input text che aggiorna _dsmCurrentSpec
        const inp = document.createElement('input');
        inp.type = 'text';
        inp.value = String(v == null ? '' : v);
        inp.style.cssText = 'width:100%;background:transparent;border:none;border-bottom:1px dashed transparent;color:inherit;padding:2px 0;font-size:13px;';
        inp.addEventListener('focus', () => { inp.style.borderBottom = '1px dashed var(--indigo2)'; });
        inp.addEventListener('blur', () => { inp.style.borderBottom = '1px dashed transparent'; });
        inp.addEventListener('change', () => {
          // Update _dsmCurrentSpec[blockKey...k] preservando il tipo (number→number, bool→bool)
          dsmUpdatePath(blockKey + '.' + k, inp.value);
        });
        tdV.appendChild(inp);
      }
      tr.appendChild(tdK); tr.appendChild(tdV);
      table.appendChild(tr);
    });
  }
  host.appendChild(table);
}

// Humanize "video_specs" → "Video specs", "framerate" → "Framerate", "fps_drop" → "Fps drop"
function dsmHumanizeKey(k) {
  return String(k).replace(/_/g, ' ').replace(/^./, c => c.toUpperCase());
}

// Aggiorna _dsmCurrentSpec seguendo path "blockKey.subkey.subsubkey"
function dsmUpdatePath(path, val) {
  const parts = path.split('.');
  // primo segmento e' block key (root in _dsmCurrentSpec)
  const root = parts.shift();
  if (!_dsmCurrentSpec[root]) _dsmCurrentSpec[root] = {};
  let cur = _dsmCurrentSpec[root];
  while (parts.length > 1) {
    const seg = parts.shift();
    if (cur[seg] == null || typeof cur[seg] !== 'object') cur[seg] = {};
    cur = cur[seg];
  }
  const leaf = parts[0];
  // Type coercion: number se parse riuscito, boolean se "true"/"false", else string
  if (val === '') { cur[leaf] = ''; return; }
  if (val === 'true' || val === 'false') { cur[leaf] = (val === 'true'); return; }
  const n = Number(val);
  if (!Number.isNaN(n) && val.trim() !== '' && /^-?\d+(\.\d+)?$/.test(val.trim())) {
    cur[leaf] = n;
    return;
  }
  cur[leaf] = val;
}

// v3.5.0-alpha.172.160 (Bug B) — stato modal: se il deliverable è linkato a un
// DeliveryItem di capitolato (delivery_item_id), la modal mostra i SELETTORI
// strutturati (taxonomy) invece dell'editor JSON 8-blocchi — come il menu
// capitolato sui singoli item della quotazione.
let _dsmStructured = false;
let _dsmDeliveryItemId = null;
let _dsmTaxonomy = null;
// v3.5.0-alpha.172.161 — cache template capitolato per il selettore modal.
let _dsmCapTemplates = null;
// α.172.202 — id deliverable correntemente aperto nel modal (thread verso audio section)
let _dsmCurrentDeliverableId = null;
// α.172.202 — preset audio al momento dell'apertura modal (per rilevare cambio al Save)
let _initialDeliverablePreset = '';
// α.172.203 (Task 3) — nome ORIGINALE dell'item capitolato: viene rinviato invariato
// al PUT /delivery-items così le specs si salvano senza rinominare l'item condiviso.
// Il nome editato in #dsm-s-name va invece sulla CONSEGNA (JobDeliverable).
let _dsmOriginalItemName = '';

async function _dsmLoadTaxonomy() {
  if (_dsmTaxonomy) return _dsmTaxonomy;
  try { _dsmTaxonomy = await api('GET', '/delivery-taxonomy/api'); }
  catch(e) { _dsmTaxonomy = {packages:[],containers:[],video_codecs:[],resolutions:[],frame_rates:[]}; }
  return _dsmTaxonomy;
}

// v3.5.0-alpha.172.161 — popola il dropdown capitolato della barra selettore.
async function _dsmLoadCapTemplates() {
  if (_dsmCapTemplates) return _dsmCapTemplates;
  try { _dsmCapTemplates = await api('GET', '/delivery-templates/api/list'); }
  catch(e) { _dsmCapTemplates = []; }
  return _dsmCapTemplates;
}

function _dsmFillCapTemplateSelect(templates, selectedId) {
  const sel = document.getElementById('dsm-cap-template');
  _dhClear(sel);
  const e0 = document.createElement('option');
  e0.value = ''; e0.textContent = '— capitolato —';
  sel.appendChild(e0);
  (templates || []).forEach(t => {
    const o = document.createElement('option');
    o.value = String(t.id);
    const bc = t.broadcaster ? t.broadcaster + ' · ' : '';
    o.textContent = `${bc}${t.name || t.code || ('#'+t.id)}`;
    if (selectedId && Number(selectedId) === t.id) o.selected = true;
    sel.appendChild(o);
  });
}

async function _dsmFillCapItemSelect(templateId, selectedItemId) {
  const sel = document.getElementById('dsm-cap-item');
  _dhClear(sel);
  const e0 = document.createElement('option');
  e0.value = ''; e0.textContent = '— item —';
  sel.appendChild(e0);
  if (!templateId) return;
  let items = [];
  try {
    const r = await api('GET', `/delivery-templates/api/${templateId}/items`);
    items = (r && r.items) || [];
  } catch(e) { items = []; }
  items.forEach(it => {
    const o = document.createElement('option');
    o.value = String(it.id);
    o.textContent = it.name || ('#'+it.id);
    if (selectedItemId && Number(selectedItemId) === it.id) o.selected = true;
    sel.appendChild(o);
  });
}

async function dsmOpen(deliverableId) {
  const d = _dhItems.find(x => x.id === deliverableId);
  if (!d) return;
  openModal('modal-deliverable-specs');
  document.getElementById('dsm-deliverable-id').value = String(d.id);
  document.getElementById('dsm-title').textContent = `Specifiche tecniche — ${d.name}`;
  const prefillBar = document.getElementById('dsm-prefill-bar');
  const host = document.getElementById('dsm-blocks-host');
  _dhClear(host);
  _dsmStructured = false;
  _dsmDeliveryItemId = null;
  // α.172.202 — traccia id deliverable corrente per la sezione audio
  _dsmCurrentDeliverableId = d.id;
  _initialDeliverablePreset = '';
  const loading = document.createElement('div'); loading.className = 'text-muted text-sm';
  loading.textContent = 'Caricamento specifiche…'; host.appendChild(loading);
  // Popola sempre il dropdown capitolati (selettore punto-di-partenza).
  const templates = await _dsmLoadCapTemplates();
  _dsmFillCapTemplateSelect(templates, null);
  await _dsmFillCapItemSelect('', null);  // reset item dropdown (evita stale tra aperture)
  document.getElementById('dsm-cap-unlink').style.display = 'none';
  try {
    const fresh = await api('GET', `/jobs/api/deliverables/${d.id}`);
    if (fresh.delivery_item_id) {
      // Ramo STRUTTURATO: specifiche derivate dal capitolato (già linkato).
      const [item, tax] = await Promise.all([
        api('GET', `/delivery-items/api/${fresh.delivery_item_id}`),
        _dsmLoadTaxonomy(),
      ]);
      _dsmFillCapTemplateSelect(templates, item.delivery_template_id);
      await _dsmFillCapItemSelect(item.delivery_template_id, fresh.delivery_item_id);
      document.getElementById('dsm-cap-unlink').style.display = '';
      _dsmStructured = true;
      _dsmDeliveryItemId = fresh.delivery_item_id;
      if (prefillBar) prefillBar.style.display = 'none';
      // α.172.202 — passa l'intero oggetto fresh (audio_tracks, audio_config_preset_id)
      dsmRenderStructured(item, tax, fresh);
    } else {
      // Nessun link: selettore vuoto + editor JSON legacy disponibile.
      // Suggerisce di scegliere un item capitolato dalla barra in alto.
      if (prefillBar) prefillBar.style.display = '';
      const sel = document.getElementById('dsm-template-select');
      _dhClear(sel);
      const optEmpty = document.createElement('option');
      optEmpty.value = ''; optEmpty.textContent = '— scegli un DeliveryTemplate —';
      sel.appendChild(optEmpty);
      _dhTemplates.forEach(t => {
        const opt = document.createElement('option');
        opt.value = String(t.id);
        opt.textContent = `${t.code} — ${t.name || ''}${t.broadcaster ? ' · ' + t.broadcaster : ''}`;
        sel.appendChild(opt);
      });
      _dsmCurrentSpec = fresh.spec_json || {};
      _dsmMode = 'pretty';
      document.getElementById('dsm-toggle-mode').textContent = '📝 Modifica JSON';
      dsmRenderBlocks();
    }
  } catch(e) {
    _dhClear(host);
    const err = document.createElement('div'); err.style.color = 'var(--rose)';
    err.textContent = 'Errore: ' + (e.message || '');
    host.appendChild(err);
  }
}

// Cambio capitolato nel selettore → ricarica gli item di quel template.
async function dsmCapTemplateChange() {
  const tid = document.getElementById('dsm-cap-template').value;
  await _dsmFillCapItemSelect(tid, null);
}

// Scelta item capitolato → persiste il link sul deliverable e mostra le specs.
async function dsmCapItemChange() {
  const iid = parseInt(document.getElementById('dsm-cap-item').value, 10);
  const did = parseInt(document.getElementById('dsm-deliverable-id').value, 10);
  if (!iid || !did) return;
  try {
    const fd = new FormData();
    fd.append('delivery_item_id', String(iid));
    const r = await fetch(`/jobs/api/deliverables/${did}`, { method: 'PUT', body: fd, credentials: 'same-origin' });
    if (!r.ok) { const e = await r.json().catch(()=>({})); throw new Error(e.detail || 'Errore link'); }
    const [item, tax] = await Promise.all([
      api('GET', `/delivery-items/api/${iid}`),
      _dsmLoadTaxonomy(),
    ]);
    _dsmStructured = true;
    _dsmDeliveryItemId = iid;
    document.getElementById('dsm-prefill-bar').style.display = 'none';
    document.getElementById('dsm-cap-unlink').style.display = '';
    dsmRenderStructured(item, tax);
    toast('🎯 Item capitolato collegato', 'success');
  } catch(e) { toast(e.message || 'Errore', 'error'); }
}

// Scollega l'item capitolato → torna all'editor JSON libero.
async function dsmCapUnlink() {
  const did = parseInt(document.getElementById('dsm-deliverable-id').value, 10);
  if (!did) return;
  if (!confirm('Scollegare l\'item di capitolato? Le specifiche torneranno all\'editor libero.')) return;
  try {
    const fd = new FormData();
    fd.append('delivery_item_id', '0');  // "0" → unlink server-side (NULL)
    const r = await fetch(`/jobs/api/deliverables/${did}`, { method: 'PUT', body: fd, credentials: 'same-origin' });
    if (!r.ok) { const e = await r.json().catch(()=>({})); throw new Error(e.detail || 'Errore'); }
    toast('Item scollegato', 'success');
    dsmOpen(did);  // re-render in modalità legacy
  } catch(e) { toast(e.message || 'Errore', 'error'); }
}

// Costruisce i selettori taxonomy del DeliveryItem (parità col menu capitolato
// in delivery_templates.html / openItemEditor). Edit → PUT /delivery-items/api/{id}.
// α.172.202 — deliverableData opzionale: oggetto deliverable con audio_tracks e preset
function dsmRenderStructured(v, tax, deliverableData) {
  const host = document.getElementById('dsm-blocks-host');
  _dhClear(host);
  // α.172.203 (Task 3) — memorizza il nome originale dell'item capitolato.
  _dsmOriginalItemName = v.name || '';
  const opt = (list, sel, placeholder) => {
    let h = `<option value="">${placeholder || '— nessuno —'}</option>`;
    (list || []).forEach(r => {
      const s = (sel !== null && sel !== undefined && Number(sel) === r.id) ? ' selected' : '';
      h += `<option value="${r.id}"${s}>${escapeHtml(r.name)}</option>`;
    });
    return h;
  };
  const enumOpt = (vals, sel) =>
    `<option value="">—</option>` + vals.map(x =>
      `<option value="${escapeHtml(x)}"${sel===x?' selected':''}>${escapeHtml(x)}</option>`).join('');

  const banner = document.createElement('div');
  banner.style.cssText = 'padding:8px 10px;margin-bottom:12px;border-radius:6px;background:rgba(98,114,245,0.08);font-size:12px;color:var(--text2);';
  banner.innerHTML = '🎯 Specifiche tecniche derivate dal <b>capitolato</b>. '
    + 'Le modifiche aggiornano il DeliveryItem collegato.';
  host.appendChild(banner);

  const form = document.createElement('div');
  form.style.cssText = 'display:grid;grid-template-columns:1fr 1fr;gap:10px;';
  const L = 'font-size:11px;color:var(--text3);text-transform:uppercase;';
  form.innerHTML = `
    <div style="grid-column:1/-1;"><label style="${L}">Nome consegna</label>
      <input class="form-input" id="dsm-s-name" value="${escapeHtml((deliverableData && deliverableData.name) || v.name || '')}">
      <span class="text-xs text-muted" style="font-style:italic;">Etichetta della consegna (sul deliverable). Le specifiche restano dal capitolato.</span></div>
    <div><label style="${L}">Package</label>
      <select class="form-select" id="dsm-s-package">${opt(tax.packages, v.package_id, '— nessuno (single-file) —')}</select></div>
    <div><label style="${L}">Container</label>
      <select class="form-select" id="dsm-s-container">${opt(tax.containers, v.container_id)}</select></div>
    <div><label style="${L}">Video codec</label>
      <select class="form-select" id="dsm-s-vcodec">${opt(tax.video_codecs, v.video_codec_id, '— audio-only —')}</select></div>
    <div data-spec-group="video"><label style="${L}">Resolution</label>
      <select class="form-select" id="dsm-s-res">${opt(tax.resolutions, v.resolution_id)}</select></div>
    <div data-spec-group="video"><label style="${L}">Bit depth</label>
      <select class="form-select" id="dsm-s-bitdepth"><option value="">—</option>
        ${[8,10,12,16].map(b=>`<option value="${b}"${v.video_bit_depth===b?' selected':''}>${b}-bit</option>`).join('')}</select></div>
    <div data-spec-group="video"><label style="${L}">Chroma</label>
      <select class="form-select" id="dsm-s-chroma">${enumOpt(['4:4:4','4:2:2','4:2:0','4:1:1','4:4:4:4'], v.chroma_subsampling)}</select></div>
    <div data-spec-group="video"><label style="${L}">Frame rate</label>
      <select class="form-select" id="dsm-s-fr">${opt(tax.frame_rates, v.frame_rate_id)}</select></div>
    <div data-spec-group="video"><label style="${L}">Aspect ratio</label>
      <select class="form-select" id="dsm-s-aspect">${enumOpt([...new Set(['1.33','1.37','1.66','1.78','1.85','1.90','2.00','2.35','2.39','2.40','16:9','9:16',...(v.aspect_ratio?[v.aspect_ratio]:[])])], v.aspect_ratio)}</select></div>
    <div data-spec-group="video"><label style="${L}">Scan type</label>
      <select class="form-select" id="dsm-s-scan">${enumOpt(['progressive','interlaced','psf'], v.scan_type)}</select></div>
    <div data-spec-group="color"><label style="${L}">HDR format</label>
      <select class="form-select" id="dsm-s-hdr">${enumOpt(['SDR','HDR10','HDR10+','Dolby Vision','HLG'], v.hdr_format)}</select></div>
    <div data-spec-group="color"><label style="${L}">Color space</label>
      <select class="form-select" id="dsm-s-color">${enumOpt([...new Set(['Rec.709','Rec.2020','Rec.2020 PQ','Rec.2020 HLG','DCI-P3','DCI-P3 D65','DCI XYZ','sRGB','Rec.601','Display P3','ACEScg','Linear',...(v.color_space?[v.color_space]:[])])], v.color_space)}</select></div>
    <div data-spec-group="color"><label style="${L}">Color primaries (gamut)</label>
      <select class="form-select" id="dsm-s-cprim">${enumOpt([...new Set(['BT.709','BT.2020','DCI-P3','P3-D65','BT.601 525','BT.601 625','ACES AP0','ACES AP1','XYZ',...(v.color_primaries?[v.color_primaries]:[])])], v.color_primaries)}</select></div>
    <div data-spec-group="subtitle"><label style="${L}">Subtitle format</label>
      <select class="form-select" id="dsm-s-subfmt">${enumOpt(['TTML IMSC 1.1','PNG+XML','Burn-in','PGS','EBU-STL','SRT'], v.subtitle_format)}</select></div>
    <div data-spec-group="subtitle"><label style="${L}">Subtitle lang (ISO comma)</label>
      <input class="form-input" id="dsm-s-sublang" value="${escapeHtml((v.subtitle_languages||[]).join(','))}" placeholder="es. it,en,fr"></div>
    <div style="grid-column:1/-1;"><label style="${L}">Note</label>
      <textarea class="form-input" id="dsm-s-notes" rows="2">${escapeHtml(v.notes||'')}</textarea></div>
  `;
  host.appendChild(form);

  // α.172.183 (SC-T4) — findings container nel banner + field-gating per tipo file.
  const findingsHost = document.createElement('div');
  findingsHost.id = 'dsm-spec-findings';
  findingsHost.style.marginTop = '6px';
  banner.appendChild(findingsHost);

  // Bind hide/show + findings live ai cambi del combo discriminante.
  ['dsm-s-container','dsm-s-vcodec','dsm-s-package'].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.addEventListener('change', () => { _dsmLastChanged = id; dsmApplySpecSchema(); });
  });
  _dsmLastChanged = null;
  dsmApplySpecSchema();

  // α.172.202 — Sezione Audio: preset + tracce per-deliverable
  if (deliverableData) {
    _dsmRenderAudioSection(host, deliverableData, tax);
  }
}

// Traccia l'ultimo combo cambiato (container/vcodec/package) per decidere se
// auto-compilare il container al cambio codec. null all'apertura modal.
let _dsmLastChanged = null;

// α.172.183 (SC-T4) — interroga /delivery-items/api/spec-schema e applica
// hide/show ai gruppi di campi + renderizza i findings di coerenza (live).
async function dsmApplySpecSchema() {
  const cont = document.getElementById('dsm-s-container');
  if (!cont) return;
  const vc = document.getElementById('dsm-s-vcodec');
  const pkg = document.getElementById('dsm-s-package');
  const fd = new FormData();
  if (cont.value) fd.append('container_id', cont.value);
  if (pkg && pkg.value) fd.append('package_id', pkg.value);
  if (vc && vc.value) fd.append('video_codec_id', vc.value);
  let data;
  try {
    const r = await fetch('/delivery-items/api/spec-schema', { method: 'POST', body: fd, credentials: 'same-origin' });
    data = await r.json();
  } catch (e) { return; }
  const groups = data.groups || {};
  document.querySelectorAll('#dsm-blocks-host [data-spec-group]').forEach(el => {
    const grp = el.getAttribute('data-spec-group');
    el.style.display = (groups[grp] === 'hide') ? 'none' : '';
  });
  const fh = document.getElementById('dsm-spec-findings');
  if (fh) {
    fh.innerHTML = '';
    (data.findings || []).forEach(f => {
      const d = document.createElement('div');
      d.style.cssText = 'font-size:11px;margin-top:4px;color:' + (f.severity === 'error' ? 'var(--rose)' : '#d99a00');
      d.textContent = (f.severity === 'error' ? '⛔ ' : '⚠ ') + f.message;
      fh.appendChild(d);
    });
  }
  // v3.5.0-alpha.172.184 — whitelist proattivo: filtra le opzioni del codec
  // video ai soli id ammessi nel container (valid_video_codec_ids). null = tutti.
  const validIds = data.valid_video_codec_ids;  // array | null | undefined
  if (vc && Array.isArray(validIds) && _dsmTaxonomy && Array.isArray(_dsmTaxonomy.video_codecs)) {
    const allowed = new Set(validIds);
    const current = vc.value;
    while (vc.firstChild) vc.removeChild(vc.firstChild);
    const o0 = document.createElement('option'); o0.value = ''; o0.textContent = '— audio-only —';
    vc.appendChild(o0);
    _dsmTaxonomy.video_codecs.forEach(c => {
      if (!allowed.has(c.id)) return;
      const o = document.createElement('option');
      o.value = String(c.id);
      o.textContent = c.name;
      if (String(c.id) === String(current)) o.selected = true;
      vc.appendChild(o);
    });
    if (current && !allowed.has(Number(current))) vc.value = '';
  }
  // v3.5.0 — auto-compila il container quando si sceglie un codec ProRes
  // (Bug 1) o quando il container è vuoto su un item ProRes (Bug 2).
  // Scatta solo se è cambiato il codec OPPURE il container è vuoto: non
  // sovrascrive una scelta deliberata di container fatta dall'utente.
  const pref = data.preferred_container_id;
  if (pref && cont) {
    const codecChanged = (_dsmLastChanged === 'dsm-s-vcodec');
    const contEmpty = !cont.value;
    if ((contEmpty || codecChanged) && String(cont.value) !== String(pref)) {
      cont.value = String(pref);
      // Rilancia lo schema per il nuovo container (filtro opzioni codec).
      // Marca _dsmLastChanged='dsm-s-container' così questo ramo non si ripete.
      _dsmLastChanged = 'dsm-s-container';
      dsmApplySpecSchema();
      return;
    }
  }
}

// α.172.202 — Render sezione audio nella modal tech-specs.
// Mostra: select preset (deferred), lista tracce con edit/delete, bottone add.
async function _dsmRenderAudioSection(host, deliverableData, tax) {
  const did = deliverableData.id;
  const L = 'font-size:11px;color:var(--text3);text-transform:uppercase;letter-spacing:0.04em;font-weight:600;display:block;margin-bottom:4px;';

  const section = document.createElement('div');
  section.id = 'dsm-audio-section';
  section.style.cssText = 'background:var(--bg3);border:1px solid var(--border);border-radius:6px;padding:10px 12px;margin-top:10px;';

  const sHead = document.createElement('label');
  sHead.style.cssText = L + 'font-size:12px;color:var(--text2);margin-bottom:8px;';
  sHead.textContent = '🔊 Audio';
  section.appendChild(sHead);

  // Preset select (deferred — applicato solo al Save)
  const presetRow = document.createElement('div');
  presetRow.style.cssText = 'display:flex;align-items:center;gap:8px;margin-bottom:10px;flex-wrap:wrap;';
  const presetLabel = document.createElement('label');
  presetLabel.style.cssText = L + 'margin:0;white-space:nowrap;';
  presetLabel.textContent = 'Preset config audio';
  const presetSel = document.createElement('select');
  presetSel.id = 'dsm-audio-preset';
  presetSel.className = 'form-select';
  // flex-basis:100% + min-width:0 → il select va a riga piena sotto la label,
  // così il nome preset lungo non viene clippato dal box stretto.
  presetSel.style.cssText = 'height:30px;font-size:12px;flex:1 1 100%;min-width:0;width:100%;';
  const o0 = document.createElement('option');
  o0.value = ''; o0.textContent = '— nessun preset —';
  presetSel.appendChild(o0);
  const presetNote = document.createElement('span');
  presetNote.className = 'text-xs text-muted';
  presetNote.style.cssText = 'font-style:italic;flex-basis:100%;';
  presetNote.textContent = 'Applicato al salvataggio. Sostituisce le tracce audio della consegna.';
  presetRow.appendChild(presetLabel);
  presetRow.appendChild(presetSel);
  presetRow.appendChild(presetNote);
  section.appendChild(presetRow);

  // Carica i preset disponibili per il capitolato di questo deliverable
  let presets = [];
  try {
    const pr = await api('GET', `/jobs/api/deliverables/${did}/audio-presets`);
    presets = Array.isArray(pr) ? pr : [];
  } catch(_) { presets = []; }
  presets.forEach(p => {
    const op = document.createElement('option');
    op.value = String(p.id);
    op.textContent = escapeHtml(p.name || p.code || ('#' + p.id));
    if (deliverableData.audio_config_preset_id && Number(deliverableData.audio_config_preset_id) === p.id) {
      op.selected = true;
    }
    presetSel.appendChild(op);
  });
  // traccia valore iniziale per rilevare cambio al Save
  _initialDeliverablePreset = deliverableData.audio_config_preset_id
    ? String(deliverableData.audio_config_preset_id) : '';
  if (_initialDeliverablePreset) presetSel.value = _initialDeliverablePreset;

  // Area lista tracce
  const tracksHost = document.createElement('div');
  tracksHost.id = 'dsm-audio-tracks-host';
  section.appendChild(tracksHost);
  _dsmRenderTracksList(tracksHost, deliverableData.audio_tracks || [], tax);

  // Riga azioni: aggiungi traccia + salva come preset
  const actionsRow = document.createElement('div');
  actionsRow.style.cssText = 'display:flex;align-items:center;gap:8px;margin-top:8px;flex-wrap:wrap;';

  const addBtn = document.createElement('button');
  addBtn.className = 'btn btn-ghost btn-sm';
  addBtn.style.cssText = 'font-size:11px;color:var(--indigo2);';
  addBtn.textContent = '+ Aggiungi traccia';
  addBtn.addEventListener('click', () => _dsmOpenTrackEditor(did, null, tax));
  actionsRow.appendChild(addBtn);

  // α.172.203 (Task 2) — salva le tracce della consegna come preset (Capitolato
  // Personale, scope server-side='personale'). Abilitato solo con >=1 traccia.
  const hasOwnTracks = (deliverableData.audio_tracks || []).length > 0;
  if (hasOwnTracks) {
    const savePresetBtn = document.createElement('button');
    savePresetBtn.className = 'btn btn-ghost btn-sm';
    savePresetBtn.id = 'dsm-audio-save-preset';
    savePresetBtn.style.cssText = 'font-size:11px;';
    savePresetBtn.textContent = '💾 Salva tracce come preset';
    savePresetBtn.title = 'Salva le tracce audio di questa consegna come preset riutilizzabile';
    savePresetBtn.addEventListener('click', () => _dsmSaveTracksAsPreset(did));
    actionsRow.appendChild(savePresetBtn);
  }

  section.appendChild(actionsRow);

  host.appendChild(section);
}

// α.172.203 (Task 2) — salva le tracce audio della consegna come preset personale,
// poi ricarica il dropdown preset così il nuovo appare subito.
async function _dsmSaveTracksAsPreset(deliverableId) {
  const name = (window.prompt('Nome del preset audio:') || '').trim();
  if (!name) return;
  try {
    const fd = new FormData();
    fd.append('name', name);  // scope='personale' default server-side
    const r = await fetch(`/jobs/api/deliverables/${deliverableId}/save-as-preset`, {
      method: 'POST', body: fd, credentials: 'same-origin',
    });
    if (!r.ok) { const e = await r.json().catch(()=>({})); throw new Error(e.detail || 'Errore'); }
    toast('Preset salvato in Capitolato Personale', 'success');
    await _dsmReloadPresetSelect(deliverableId);
  } catch(e) {
    toast(e.message || 'Errore', 'error');
  }
}

// α.172.203 (Task 2) — ricarica il dropdown preset audio preservando la selezione.
// Opzionalmente raggruppa per source (personale/capitolato) se il campo è presente.
async function _dsmReloadPresetSelect(deliverableId) {
  const sel = document.getElementById('dsm-audio-preset');
  if (!sel) return;
  const current = sel.value;
  let presets = [];
  try {
    const pr = await api('GET', `/jobs/api/deliverables/${deliverableId}/audio-presets`);
    presets = Array.isArray(pr) ? pr : [];
  } catch(_) { presets = []; }
  while (sel.firstChild) sel.removeChild(sel.firstChild);
  const o0 = document.createElement('option');
  o0.value = ''; o0.textContent = '— nessun preset —';
  sel.appendChild(o0);
  // Raggruppa per source se disponibile, altrimenti lista piatta.
  const hasSource = presets.some(p => p.source);
  const addOpt = (p, parent) => {
    const op = document.createElement('option');
    op.value = String(p.id);
    op.textContent = p.name || p.code || ('#' + p.id);
    if (String(p.id) === current) op.selected = true;
    parent.appendChild(op);
  };
  if (hasSource) {
    const groups = { personale: 'Capitolato Personale', capitolato: 'Capitolato' };
    Object.keys(groups).forEach(srcKey => {
      const subset = presets.filter(p => p.source === srcKey);
      if (!subset.length) return;
      const og = document.createElement('optgroup');
      og.label = groups[srcKey];
      subset.forEach(p => addOpt(p, og));
      sel.appendChild(og);
    });
    // Eventuali preset senza source riconosciuto: appesi in coda.
    presets.filter(p => !groups[p.source]).forEach(p => addOpt(p, sel));
  } else {
    presets.forEach(p => addOpt(p, sel));
  }
}

// α.172.202 — render lista tracce audio del deliverable.
function _dsmRenderTracksList(host, tracks, tax) {
  while (host.firstChild) host.removeChild(host.firstChild);
  if (!tracks.length) {
    const empty = document.createElement('div');
    empty.className = 'text-muted text-sm';
    empty.style.cssText = 'padding:6px 0;font-style:italic;';
    empty.textContent = 'Nessuna traccia audio definita per questa consegna.';
    host.appendChild(empty);
    return;
  }
  const tbl = document.createElement('table');
  tbl.style.cssText = 'width:100%;border-collapse:collapse;font-size:12px;margin-bottom:4px;';
  const thead = document.createElement('thead');
  const trh = document.createElement('tr');
  ['Traccia','Canali','Mix type','Standard','Codec','Hz / bit','',''].forEach(h => {
    const th = document.createElement('th');
    th.style.cssText = 'font-size:10px;text-transform:uppercase;color:var(--text3);font-weight:600;padding:3px 6px;text-align:left;';
    th.textContent = h;
    trh.appendChild(th);
  });
  thead.appendChild(trh);
  tbl.appendChild(thead);
  const tbody = document.createElement('tbody');

  // Helper di risoluzione taxonomy per id → nome
  const taxName = (list, id) => {
    if (!id || !list) return '—';
    const found = list.find(x => x.id === Number(id));
    return found ? found.name : '—';
  };

  tracks.forEach(track => {
    const tr = document.createElement('tr');
    tr.style.borderBottom = '1px solid var(--border)';
    const cells = [
      escapeHtml(track.track_label || ('Traccia #' + track.id)),
      taxName(tax.channel_configs, track.channel_config_id),
      taxName(tax.mix_types, track.mix_type_id),
      taxName(tax.mix_standards, track.mix_standard_id),
      taxName(tax.audio_codecs, track.audio_codec_id),
      [track.sample_rate_hz ? track.sample_rate_hz + ' Hz' : null, track.bit_depth ? track.bit_depth + '-bit' : null].filter(Boolean).join(' / ') || '—',
    ];
    cells.forEach((val, idx) => {
      const td = document.createElement('td');
      td.style.cssText = 'padding:4px 6px;color:var(--text);';
      td.textContent = val;
      if (idx === 0) td.style.fontWeight = '600';
      tr.appendChild(td);
    });
    // Badge opzionale
    if (track.is_optional) {
      const optTd = document.createElement('td');
      optTd.style.cssText = 'padding:4px 6px;';
      const badge = document.createElement('span');
      badge.style.cssText = 'font-size:10px;color:var(--text3);border:1px solid var(--border);border-radius:4px;padding:1px 4px;';
      badge.textContent = 'opz.';
      optTd.appendChild(badge);
      tr.appendChild(optTd);
    } else {
      const td = document.createElement('td'); tr.appendChild(td);
    }
    // Bottoni azione
    const actTd = document.createElement('td');
    actTd.style.cssText = 'padding:4px 6px;white-space:nowrap;';
    const editBtn = document.createElement('button');
    editBtn.className = 'btn btn-ghost btn-sm';
    editBtn.style.cssText = 'padding:1px 5px;font-size:11px;';
    editBtn.textContent = '✎';
    editBtn.title = 'Modifica traccia';
    editBtn.dataset.trackId = String(track.id);
    editBtn.addEventListener('click', () => {
      _dsmOpenTrackEditor(_dsmCurrentDeliverableId, track, tax);
    });
    const delBtn = document.createElement('button');
    delBtn.className = 'btn btn-ghost btn-sm';
    delBtn.style.cssText = 'padding:1px 5px;font-size:11px;color:var(--rose);';
    delBtn.textContent = '✕';
    delBtn.title = 'Elimina traccia';
    delBtn.dataset.trackId = String(track.id);
    delBtn.addEventListener('click', () => _dsmDeleteTrack(track.id));
    actTd.appendChild(editBtn);
    actTd.appendChild(delBtn);
    tr.appendChild(actTd);
    tbody.appendChild(tr);
  });
  tbl.appendChild(tbody);
  host.appendChild(tbl);
}

// α.172.202 — apre un inline-popup leggero per add/edit traccia audio.
// track=null → crea, track=oggetto → modifica.
function _dsmOpenTrackEditor(deliverableId, track, tax) {
  const isEdit = !!track;
  // Rimuovi eventuale editor precedente
  const existing = document.getElementById('dsm-track-editor-popup');
  if (existing) existing.remove();

  const L = 'font-size:11px;color:var(--text3);text-transform:uppercase;letter-spacing:0.04em;display:block;margin-bottom:3px;';
  const buildOpt = (list, selId, placeholder) => {
    let h = `<option value="">${placeholder || '— nessuno —'}</option>`;
    (list || []).forEach(r => {
      const s = (selId !== null && selId !== undefined && Number(selId) === r.id) ? ' selected' : '';
      h += `<option value="${r.id}"${s}>${escapeHtml(r.name)}</option>`;
    });
    return h;
  };

  const popup = document.createElement('div');
  popup.id = 'dsm-track-editor-popup';
  popup.style.cssText = 'position:fixed;top:50%;left:50%;transform:translate(-50%,-50%);z-index:9000;background:var(--bg2);border:1px solid var(--border);border-radius:8px;padding:18px 20px;width:420px;max-width:95vw;box-shadow:0 12px 40px rgba(0,0,0,.6);';

  const title = document.createElement('div');
  title.style.cssText = 'font-weight:600;font-size:13px;margin-bottom:12px;display:flex;justify-content:space-between;align-items:center;';
  title.innerHTML = (isEdit ? '✎ Modifica traccia audio' : '+ Aggiungi traccia audio')
    + ' <button id="dsm-track-editor-close" class="btn btn-ghost btn-icon" style="font-size:14px;padding:2px 6px;">✕</button>';
  popup.appendChild(title);

  popup.innerHTML += `
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;">
      <div style="grid-column:1/-1;"><label style="${L}">Etichetta traccia *</label>
        <input class="form-input" id="dte-label" value="${escapeHtml(track ? track.track_label || '' : '')}" placeholder="es. Italiano 5.1, M&E Stereo…"></div>
      <div><label style="${L}">Canali</label>
        <select class="form-select" id="dte-ch">${buildOpt(tax.channel_configs, track ? track.channel_config_id : null)}</select></div>
      <div><label style="${L}">Mix type</label>
        <select class="form-select" id="dte-mt">${buildOpt(tax.mix_types, track ? track.mix_type_id : null)}</select></div>
      <div><label style="${L}">Mix standard</label>
        <select class="form-select" id="dte-ms">${buildOpt(tax.mix_standards, track ? track.mix_standard_id : null)}</select></div>
      <div><label style="${L}">Codec audio</label>
        <select class="form-select" id="dte-ac">${buildOpt(tax.audio_codecs, track ? track.audio_codec_id : null)}</select></div>
      <div><label style="${L}">Sample rate (Hz)</label>
        <input class="form-input" id="dte-sr" type="number" min="0" step="1" value="${track ? (track.sample_rate_hz || '') : ''}" placeholder="es. 48000"></div>
      <div><label style="${L}">Bit depth</label>
        <select class="form-select" id="dte-bd">
          <option value="">—</option>
          ${[16,20,24,32].map(b => `<option value="${b}"${track && track.bit_depth===b?' selected':''}>${b}-bit</option>`).join('')}
        </select></div>
      <div style="grid-column:1/-1;display:flex;align-items:center;gap:8px;">
        <input type="checkbox" id="dte-opt"${track && track.is_optional?' checked':''}>
        <label for="dte-opt" style="font-size:12px;margin:0;">Traccia opzionale</label></div>
      <div style="grid-column:1/-1;"><label style="${L}">Note</label>
        <textarea class="form-input" id="dte-notes" rows="2">${escapeHtml(track ? track.notes || '' : '')}</textarea></div>
    </div>
    <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:12px;">
      <button class="btn btn-ghost" id="dte-cancel">Annulla</button>
      <button class="btn btn-primary" id="dte-save">💾 Salva</button>
    </div>
  `;

  // Overlay di chiusura clic fuori
  const overlay = document.createElement('div');
  overlay.id = 'dsm-track-editor-overlay';
  overlay.style.cssText = 'position:fixed;inset:0;z-index:8999;background:rgba(0,0,0,.35);';
  const closePopup = () => { popup.remove(); overlay.remove(); };
  overlay.addEventListener('click', closePopup);
  document.body.appendChild(overlay);
  document.body.appendChild(popup);

  // Riattacca il pulsante close (innerHTML ha sovrascritto il listener)
  popup.querySelector('#dsm-track-editor-close').addEventListener('click', closePopup);
  popup.querySelector('#dte-cancel').addEventListener('click', closePopup);
  popup.querySelector('#dte-save').addEventListener('click', async () => {
    const label = (popup.querySelector('#dte-label').value || '').trim();
    if (!label) { toast('Etichetta obbligatoria', 'error'); return; }
    const fd = new FormData();
    fd.append('track_label', label);
    const ch = popup.querySelector('#dte-ch').value; if (ch) fd.append('channel_config_id', ch);
    const mt = popup.querySelector('#dte-mt').value; if (mt) fd.append('mix_type_id', mt);
    const ms = popup.querySelector('#dte-ms').value; if (ms) fd.append('mix_standard_id', ms);
    const ac = popup.querySelector('#dte-ac').value; if (ac) fd.append('audio_codec_id', ac);
    const sr = popup.querySelector('#dte-sr').value; if (sr) fd.append('sample_rate_hz', sr);
    const bd = popup.querySelector('#dte-bd').value; if (bd) fd.append('bit_depth', bd);
    fd.append('is_optional', popup.querySelector('#dte-opt').checked ? '1' : '0');
    fd.append('notes', popup.querySelector('#dte-notes').value || '');
    try {
      let r;
      if (isEdit) {
        r = await fetch(`/delivery-audio-tracks/api/${track.id}`, { method: 'PUT', body: fd, credentials: 'same-origin' });
      } else {
        r = await fetch(`/jobs/api/deliverables/${deliverableId}/audio-tracks`, { method: 'POST', body: fd, credentials: 'same-origin' });
      }
      if (!r.ok) { const e = await r.json().catch(()=>({})); throw new Error(e.detail || 'Errore'); }
      toast(isEdit ? '✎ Traccia aggiornata' : '+ Traccia aggiunta', 'success');
      closePopup();
      // Ricarica le tracce aggiornate e re-render lista
      const fresh = await api('GET', `/jobs/api/deliverables/${deliverableId}`);
      const tracksHost = document.getElementById('dsm-audio-tracks-host');
      if (tracksHost) _dsmRenderTracksList(tracksHost, fresh.audio_tracks || [], tax);
    } catch(e) { toast(e.message || 'Errore', 'error'); }
  });
}

// α.172.202 — elimina una traccia audio del deliverable, poi ricarica lista.
async function _dsmDeleteTrack(trackId) {
  if (!confirm('Eliminare questa traccia audio?')) return;
  try {
    const r = await fetch(`/delivery-audio-tracks/api/${trackId}`, { method: 'DELETE', credentials: 'same-origin' });
    if (!r.ok) { const e = await r.json().catch(()=>({})); throw new Error(e.detail || 'Errore'); }
    toast('Traccia eliminata', 'success');
    const fresh = await api('GET', `/jobs/api/deliverables/${_dsmCurrentDeliverableId}`);
    const tax = await _dsmLoadTaxonomy();
    const tracksHost = document.getElementById('dsm-audio-tracks-host');
    if (tracksHost) _dsmRenderTracksList(tracksHost, fresh.audio_tracks || [], tax);
  } catch(e) { toast(e.message || 'Errore', 'error'); }
}

async function dsmSaveStructured() {
  const iid = _dsmDeliveryItemId;
  if (!iid) return;
  const fd = new FormData();
  const _set = (key, id) => {
    const el = document.getElementById(id);
    if (el) fd.append(key, el.value !== '' ? el.value : '');
  };
  const name = (document.getElementById('dsm-s-name').value || '').trim();
  if (!name) { toast('Nome consegna obbligatorio', 'error'); return; }
  // α.172.203 (Task 3) — il PUT sull'item capitolato NON deve rinominare l'item
  // condiviso: rinvia il nome ORIGINALE. Il nome editato (#dsm-s-name) va sulla
  // CONSEGNA (JobDeliverable) più sotto.
  fd.append('name', _dsmOriginalItemName);
  _set('package_id', 'dsm-s-package');
  _set('container_id', 'dsm-s-container');
  _set('video_codec_id', 'dsm-s-vcodec');
  _set('resolution_id', 'dsm-s-res');
  _set('video_bit_depth', 'dsm-s-bitdepth');
  _set('chroma_subsampling', 'dsm-s-chroma');
  _set('frame_rate_id', 'dsm-s-fr');
  _set('aspect_ratio', 'dsm-s-aspect');
  _set('scan_type', 'dsm-s-scan');
  _set('hdr_format', 'dsm-s-hdr');
  _set('color_space', 'dsm-s-color');
  _set('color_primaries', 'dsm-s-cprim');
  _set('subtitle_format', 'dsm-s-subfmt');
  const slang = (document.getElementById('dsm-s-sublang').value || '').trim();
  fd.append('subtitle_languages', slang
    ? JSON.stringify(slang.split(',').map(s => s.trim()).filter(Boolean)) : '');
  fd.append('notes', (document.getElementById('dsm-s-notes').value || '').trim());
  try {
    const r = await fetch(`/delivery-items/api/${iid}`, { method: 'PUT', body: fd, credentials: 'same-origin' });
    // α.172.183 (SC-T4) — 422 di coerenza spec: mostra i findings, NON chiudere.
    if (r.status === 422) {
      const e = await r.json().catch(()=>({}));
      const fnd = (e.detail && e.detail.findings) || [];
      const msg = fnd.length ? fnd.map(x => x.message).join(' · ') : 'Specifiche incoerenti col tipo file';
      toast('⛔ ' + msg, 'error', 6000);
      return;
    }
    if (!r.ok) { const err = await r.json().catch(()=>({})); throw new Error(err.detail || 'Errore'); }

    // α.172.203 (Task 3) — il nome editato va sulla CONSEGNA (JobDeliverable),
    // non sull'item capitolato condiviso. Si calcola anche il cambio preset audio
    // (α.172.202) e si manda tutto in un singolo PUT /jobs/api/deliverables/{id}.
    const presetSel = document.getElementById('dsm-audio-preset');
    const newPreset = presetSel ? (presetSel.value || '') : null;
    const presetChanged = presetSel && (newPreset !== _initialDeliverablePreset);

    if (_dsmCurrentDeliverableId) {
      // Conferma se si applica un preset non vuoto e ci sono già tracce.
      if (presetChanged && newPreset) {
        const tracksHost = document.getElementById('dsm-audio-tracks-host');
        const hasExistingTracks = tracksHost && tracksHost.querySelector('table') !== null;
        if (hasExistingTracks && !confirm('Applicare il preset audio sostituirà le tracce audio esistenti della consegna. Continuare?')) {
          // Salva comunque il nome consegna, ma non il preset.
          try {
            const nfd = new FormData();
            nfd.append('name', name);
            const nr = await fetch(`/jobs/api/deliverables/${_dsmCurrentDeliverableId}`, { method: 'PUT', body: nfd, credentials: 'same-origin' });
            if (!nr.ok) { const ne = await nr.json().catch(()=>({})); throw new Error(ne.detail || 'Errore nome'); }
          } catch(ne) {
            toast('Specifiche salvate, ma nome consegna: ' + (ne.message || 'errore'), 'warning', 4000);
          }
          toast('💾 Specifiche e nome consegna salvati (preset audio non applicato)', 'success');
          closeModal('modal-deliverable-specs');
          renderDeliverableHub();
          return;
        }
      }
      try {
        const dfd = new FormData();
        dfd.append('name', name);
        // α.172.202 — campo vuoto = None server-side (no-op): per PULIRE il preset
        // si manda il sentinel '0' (gestito come clear in update_deliverable).
        if (presetChanged) dfd.append('audio_config_preset_id', newPreset === '' ? '0' : newPreset);
        const dr = await fetch(`/jobs/api/deliverables/${_dsmCurrentDeliverableId}`, { method: 'PUT', body: dfd, credentials: 'same-origin' });
        if (!dr.ok) { const de = await dr.json().catch(()=>({})); throw new Error(de.detail || 'Errore consegna'); }
      } catch(de) {
        toast('Specifiche salvate, ma consegna: ' + (de.message || 'errore'), 'warning', 4000);
        closeModal('modal-deliverable-specs');
        renderDeliverableHub();
        return;
      }
    }

    toast(presetChanged ? '💾 Specifiche, nome e preset audio salvati' : '💾 Specifiche e nome consegna salvati', 'success');
    closeModal('modal-deliverable-specs');
    renderDeliverableHub();
  } catch(e) {
    toast(e.message || 'Errore', 'error');
  }
}

function dsmApplyTemplate() {
  const tid = parseInt(document.getElementById('dsm-template-select').value, 10);
  if (!tid) { toast('Seleziona un template', 'warning'); return; }
  const tpl = _dhTemplates.find(t => t.id === tid);
  if (!tpl) return;
  let filled = 0;
  DH_BLOCK_DEFS.forEach(([key, _lbl]) => {
    const existing = _dsmCurrentSpec[key];
    if (existing && Object.keys(existing).length > 0) return;
    const block = tpl[key];
    if (block && Object.keys(block).length > 0) {
      _dsmCurrentSpec[key] = JSON.parse(JSON.stringify(block));
      filled++;
    }
  });
  dsmRenderBlocks();
  toast(`📋 ${filled} blocchi precompilati da ${tpl.code}`, 'success', 2000);
}

async function dsmAiPropose() {
  const id = parseInt(document.getElementById('dsm-deliverable-id').value, 10);
  const tid = parseInt(document.getElementById('dsm-template-select').value, 10);
  if (!id) return;
  if (!tid) { toast('Seleziona un template come riferimento per l\'AI', 'warning'); return; }
  toast('🤖 AI sta proponendo le specifiche…', 'info', 2500);
  try {
    const fd = new FormData();
    fd.append('template_id', String(tid));
    const r = await fetch(`/ai/api/deliverables/${id}/propose-specs`, {
      method: 'POST', body: fd, credentials: 'same-origin',
    });
    if (!r.ok) { const err = await r.json().catch(()=>({})); throw new Error(err.detail || 'Errore AI'); }
    const data = await r.json();
    const spec = data.spec_json || {};
    let filled = 0;
    DH_BLOCK_DEFS.forEach(([key, _lbl]) => {
      if (spec[key]) {
        _dsmCurrentSpec[key] = JSON.parse(JSON.stringify(spec[key]));
        filled++;
      }
    });
    dsmRenderBlocks();
    toast(`🤖 AI ha proposto ${filled} blocchi · revisiona e Salva`, 'success', 3500);
  } catch(e) {
    toast(e.message || 'Errore', 'error');
  }
}

async function dsmSave() {
  // v3.5.0-alpha.172.160 (Bug B) — ramo strutturato salva il DeliveryItem capitolato.
  if (_dsmStructured) { return dsmSaveStructured(); }
  const id = parseInt(document.getElementById('dsm-deliverable-id').value, 10);
  if (!id) return;
  // Se mode=raw, parsa le textarea aggiornando _dsmCurrentSpec
  let parseErr = null;
  if (_dsmMode === 'raw') {
    document.querySelectorAll('#dsm-blocks-host textarea').forEach(ta => {
      const key = ta.dataset.block;
      const raw = ta.value.trim();
      if (!raw) { delete _dsmCurrentSpec[key]; return; }
      try { _dsmCurrentSpec[key] = JSON.parse(raw); }
      catch(e) { parseErr = `Blocco "${key}" non e' JSON valido: ${e.message}`; }
    });
  }
  if (parseErr) { toast(parseErr, 'error', 5000); return; }
  const spec = _dsmCurrentSpec;
  try {
    const fd = new FormData();
    fd.append('spec_json', JSON.stringify(spec));
    const r = await fetch(`/jobs/api/deliverables/${id}`, {
      method: 'PUT', body: fd, credentials: 'same-origin',
    });
    if (!r.ok) { const err = await r.json().catch(()=>({})); throw new Error(err.detail || 'Errore'); }
    toast('💾 Specifiche salvate', 'success');
    closeModal('modal-deliverable-specs');
    renderDeliverableHub();
  } catch(e) {
    toast(e.message || 'Errore', 'error');
  }
}


// v3.5.0-alpha.13: bottone "+ Booking" globale in topbar (visibile da
// qualsiasi view). Apre il modal di creazione con risorsa di default
// (la prima della lista filtrata) e ora corrente come start.
function openNewBookingFromTopbar() {
  if (typeof tlbOpenWithRange !== 'function') {
    toast('Modal booking non disponibile in questa view — vai sulla timeline', 'warning');
    return;
  }
  // Risorsa default: se ce n'è una sola filtrata via f-resource, usa quella;
  // altrimenti usa la prima del seed.
  let rid = null;
  const fr = (document.getElementById('f-resource')?.value || '').trim();
  if (fr && !fr.includes(',')) rid = parseInt(fr, 10);
  if (!rid && RESOURCES_SEED && RESOURCES_SEED.length) rid = RESOURCES_SEED[0].id;
  if (!rid) { toast('Nessuna risorsa disponibile', 'warning'); return; }
  // Window: ora corrente arrotondata al quarto d'ora + 1h
  const now = new Date();
  now.setSeconds(0, 0);
  now.setMinutes(Math.floor(now.getMinutes() / 15) * 15);
  const end = new Date(now.getTime() + 60 * 60 * 1000);
  tlbOpenWithRange(rid, now, end);
}

// v3.5.0-alpha.13: helper per re-render della view attiva. Usato dagli
// handler di stato/azione (todoSetExec, todoSetPriority, todoExtend, ...)
// per garantire refresh immediato qualunque sia la view corrente.
function _activeView() {
  const t = document.querySelector('.pl-tab.active');
  return t ? t.dataset.view : 'jobs';
}
async function refreshActiveView() {
  const v = _activeView();
  // Per la timeline preserviamo la finestra (non re-zoomare a oggi)
  if (v === 'timeline' && tlInstance) return renderTimeline(true);
  return renderView(v);
}

// v3.4.44: Per progetto (manager+) — riusa renderTodoCard ma con header
// risorsa visibile. Endpoint /planning/api/project-bookings (RBAC backend).
async function renderProjectView() {
  const sel = document.getElementById('proj-view-select');
  const host = document.getElementById('proj-view-host');
  const counter = document.getElementById('proj-view-counter');
  const projectId = sel.value;
  if (!projectId) {
    host.innerHTML = '<div class="pl-empty">Seleziona un progetto per vederne i booking.</div>';
    counter.textContent = '';
    return;
  }
  host.innerHTML = '<div class="pl-empty">Caricamento…</div>';
  try {
    // v3.5.0-alpha.171.7 (TL-4) — passa TUTTI i filtri sidebar al backend
    // (era solo resource_id pre-α.171.7 -> bug "filtri non funzionano" in
    // vista Per progetto). Riusa getFilterParams().
    const fp = getFilterParams();
    delete fp.project_id;
    const params = new URLSearchParams();
    params.set('project_id', projectId);
    for (const k of Object.keys(fp)) {
      const v = fp[k];
      if (v != null && v !== '') params.set(k, v);
    }
    const url = '/planning/api/project-bookings?' + params.toString();
    const items = await api('GET', url);
    counter.textContent = `${items.length} booking`;
    if (!items.length) {
      host.innerHTML = '<div class="pl-empty">Nessun booking per questo progetto.</div>';
      return;
    }
    const today = new Date(); today.setHours(0,0,0,0);
    const tomorrow = new Date(today); tomorrow.setDate(today.getDate()+1);
    // Group by resource_id per leggibilità
    const byRes = {};
    for (const it of items) {
      const k = it.resource_id;
      if (!byRes[k]) byRes[k] = { name: it.resource_name, color: it.resource_color, items: [] };
      byRes[k].items.push(it);
    }
    let html = '';
    for (const rid of Object.keys(byRes)) {
      const g = byRes[rid];
      // v3.5.0-alpha.24: dedupe segments stessa (risorsa, booking) per evitare
      // card duplicate sui booking splittati per pausa pranzo.
      const merged = _dedupeBookingSegments(g.items);
      // v3.5.0-alpha.22: sort priorità desc poi data
      merged.sort(_cmpByPrioThenDate);
      html += `<div style="margin-bottom:18px;">
        <div style="display:flex;align-items:center;gap:8px;font-size:14px;font-weight:600;margin-bottom:6px;color:var(--text);">
          <span style="display:inline-block;width:10px;height:10px;border-radius:50%;background:${escapeHtml(g.color || '#6272f5')};"></span>
          ${escapeHtml(g.name || ('Risorsa #'+rid))}
          <span class="text-sm text-muted" style="font-weight:400;">${merged.length} booking</span>
        </div>`;
      html += merged.map(it => renderTodoCard(it, today, tomorrow)).join('');
      html += '</div>';
    }
    host.innerHTML = html;
  } catch(e) {
    host.innerHTML = `<div class="pl-empty color-rose">${escapeHtml(e.message || 'Errore')}</div>`;
  }
}

// ── Jobs table ─────────────────────────────────────────────
async function renderJobs() {
  const qs = buildQS();
  // v3.4.37: include_progress=true per la barra avanzamento
  const sep = qs ? '&' : '?';
  const jobs = await api('GET', '/planning/api/jobs' + (qs ? '?'+qs+'&include_progress=true' : '?include_progress=true'));
  const tbody = document.getElementById('jobs-table');
  if (!jobs.length) {
    tbody.innerHTML = '<tr><td colspan="9" class="pl-empty">Nessun job</td></tr>';
    return;
  }
  tbody.innerHTML = jobs.map(j => {
    const pct = j.progress_pct != null ? j.progress_pct : 0;
    const totH = j.total_hours || 0;
    const doneH = j.done_hours || 0;
    const barColor = pct >= 100 ? 'var(--green)' :
                     pct >= 50 ? 'var(--indigo)' :
                     pct > 0 ? 'var(--amber)' : 'var(--text3)';
    // v3.4.44: ore (planned) → click apre drilldown bookings del job
    const hoursLink = totH > 0
      ? `<a href="#" onclick='event.stopPropagation();openJobBookingsDrilldown(${j.id});return false;' class="mono" style="color:var(--text3);text-decoration:underline;text-decoration-style:dotted;cursor:pointer;" title="Vedi prenotazioni">${doneH}h / ${totH}h</a>`
      : `<span class="mono" style="color:var(--text3);">${doneH}h / ${totH}h</span>`;
    const progressCell = totH > 0 ? `
      <div style="display:flex;flex-direction:column;gap:3px;">
        <div style="display:flex;justify-content:space-between;font-size:11px;color:var(--text2);">
          <span class="mono">${pct}%</span>
          ${hoursLink}
        </div>
        <div style="height:6px;background:var(--bg3);border-radius:3px;overflow:hidden;">
          <div style="height:100%;width:${Math.min(pct, 100)}%;background:${barColor};transition:width .25s ease;"></div>
        </div>
      </div>` : '<span class="text-xs text-muted">—</span>';
    // v3.5.0-alpha.10: budget cell visibile solo a chi ha view_finance
    const budgetCell = CAN_VIEW_FINANCE
      ? `<td class="mono text-sm">${j.budget ? fmtCurrency(j.budget) : '—'}</td>`
      : '';
    return `
    <tr onclick='showJobDetail(${j.id})' style="cursor:pointer;">
      <td class="mono" style="font-size:12px;color:var(--text2);">${escapeHtml(j.code)}</td>
      <td style="font-weight:500;">${escapeHtml(j.title||'')}</td>
      <td style="color:var(--text2);">${escapeHtml(j.client||'—')}</td>
      <td class="mono text-sm">${escapeHtml(j.project_code||'—')}</td>
      <td class="text-sm text-muted">${fmtDate(j.start_date)} ${j.end_date ? '→ '+fmtDate(j.end_date) : ''}</td>
      ${budgetCell}
      <td>${statusBadge(j.status)}</td>
      <td>${progressCell}</td>
      <td onclick="event.stopPropagation()"><a class="btn btn-ghost btn-sm" href="/jobs/${j.id}">Apri</a></td>
    </tr>`;
  }).join('');
}

// v3.4.46: Preferenze look timeline (per-utente, persisted in localStorage).
const TL_PREFS_KEY = 'mf_tl_prefs';
const TL_PREFS_DEFAULTS = {
  font: '11.5',
  font_family: 'auto',
  text_color: 'auto',
  bg: 'default',
  accent: 'indigo',
  sb_density: 'normal',
  anim: true,
  // v3.5.0-alpha.44: heatmap default OFF. Era ON ma le cells venivano strippate
  // dal sanitizer di vis-timeline (bug fixato in α.41 con HTMLElement). Ora che
  // sono visibili, Matteo ha chiesto default OFF + toggle bottone toolbar
  // (riducono il rumore visivo sotto il nome operatore).
  heatmap: false,
  today_glow: true,
  weekend_bg: true,
  show_punches: true,  // v3.5.0-alpha.23: ombra leggera timbrature
};
function tlPrefsLoad() {
  try {
    const raw = localStorage.getItem(TL_PREFS_KEY);
    return raw ? { ...TL_PREFS_DEFAULTS, ...JSON.parse(raw) } : { ...TL_PREFS_DEFAULTS };
  } catch(_) { return { ...TL_PREFS_DEFAULTS }; }
}
function tlPrefsSave(p) {
  try { localStorage.setItem(TL_PREFS_KEY, JSON.stringify(p)); } catch(_) {}
}
// v3.4.48: utility per derivare un colore "wash" semitrasparente da un hex
function _hexToRgba(hex, alpha) {
  const m = (hex || '#6272f5').replace('#','').match(/.{1,2}/g);
  if (!m || m.length < 3) return `rgba(98,114,245,${alpha})`;
  const r = parseInt(m[0],16), g = parseInt(m[1],16), b = parseInt(m[2],16);
  return `rgba(${r},${g},${b},${alpha})`;
}
function tlPrefsApply(p) {
  const host = document.getElementById('tl-host');
  if (host) {
    host.dataset.anim = p.anim ? 'on' : 'off';
    host.dataset.heatmap = p.heatmap ? 'on' : 'off';
    host.dataset.todayGlow = p.today_glow ? 'on' : 'off';
    host.dataset.weekendBg = p.weekend_bg ? 'on' : 'off';
    host.dataset.accent = p.accent || 'indigo';
    host.dataset.bg = p.bg || 'default';
    host.dataset.textColor = p.text_color || 'auto';
    host.dataset.fontFamily = p.font_family || 'auto';
    host.style.setProperty('--vis-item-font-size', (p.font || '11.5') + 'px');
  }
  const sbHost = document.getElementById('sb-host');
  if (sbHost) sbHost.dataset.density = p.sb_density || 'normal';
  // Font size + dept accent CSS dinamico
  const styleId = 'tl-prefs-dynamic';
  let s = document.getElementById(styleId);
  if (!s) { s = document.createElement('style'); s.id = styleId; document.head.appendChild(s); }
  let css = `#tl-host .vis-item { font-size: ${parseFloat(p.font || '11.5')}px !important; }\n`;
  // v3.4.48: per ogni reparto del seed genera la regola con il colore reale.
  // Le label vis-timeline per group con className `tl-dept-{id}` ricevono lo stile.
  // Funziona solo quando accent="dept" (gating via [data-accent="dept"]).
  if (typeof DEPARTMENTS_SEED !== 'undefined') {
    for (const d of DEPARTMENTS_SEED) {
      const c = d.color || '#6272f5';
      css += `#tl-host[data-accent="dept"] .vis-labelset .vis-label.tl-dept-${d.id}.vis-nesting-group {`
           + ` background: linear-gradient(90deg, ${_hexToRgba(c, .25)} 0%, ${_hexToRgba(c, .05)} 70%, transparent 100%) !important;`
           + ` border-left-color: ${c} !important;`
           + ` color: ${c} !important;`
           + ` filter: brightness(1.25);`
           + ` }\n`;
    }
  }
  s.textContent = css;
  // α.172.296 — la timeline canvas legge le stesse preferenze: ridisegna.
  if (typeof pcLookChanged === 'function') pcLookChanged();
}

// α.172.296 — I popover ⚙ Look e 🏷 Legenda sono condivisi fra la vista vis
// e la canvas: si spostano nella card del bottone che li ha aperti (la card
// dell'altra vista è nascosta, e con lei il popover).
function _tlAnchorPopover(pop, ev) {
  const btn = ev && ev.currentTarget;
  if (!btn || !btn.closest || pop.contains(btn)) return;
  const card = btn.closest('.card');
  if (card && pop.parentNode !== card) card.appendChild(pop);
}
// v3.5.0-alpha.79 — Density preset toggle + Color-by + Shortcuts modal
function tlSetDensity(d) {
  // v3.5.0-alpha.111.12 — Compact + Spacious rimossi. Solo comfortable.
  // Funzione kept come no-op idempotente: legacy chiamanti non rompono.
  d = 'comfortable';
  const host = document.getElementById('tl-host');
  if (host) host.dataset.density = d;
  try { localStorage.setItem('mf_tl_density', d); } catch(e) {}
  const inst = window._tlInstance || window.tl;
  if (inst && typeof inst.setOptions === 'function') {
    try {
      // v3.5.0-alpha.172.39 (Sprint 4.D) — rispetta flag light-mode su
      // dataset grossi (memo feedback_vis_timeline_quirks: stack:true è
      // O(N²) e freeza Chrome/Mac >1500 item). Light mode disabilita
      // stack per scalabilità. Toggle via localStorage `mf_tl_light`.
      let lightMode = false;
      try { lightMode = localStorage.getItem('mf_tl_light') === '1'; } catch(_) {}
      inst.setOptions({
        stack: !lightMode,
        stackSubgroups: !lightMode,
        margin: { item: { horizontal: 0, vertical: 3 }, axis: 6 },
      });
    } catch(e) {}
  }
  // v3.5.0-alpha.99: forza redraw vis-timeline.
  if (inst && typeof inst.redraw === 'function') {
    try { inst.redraw(); } catch(e) {}
  }
}

// v3.5.0-alpha.107 — Scroll verticale timeline via rotella mouse + frecce.
// Vis-timeline ha verticalScroll:true ma rotella default zooma (timeline
// behaviour). Wheel su area label = scroll group. Wheel su foreground +
// shift = scroll groups (lasciamo zoom standard senza shift).
function tlBindKeyboardScroll() {
  const host = document.getElementById('tl-host');
  if (!host || host._tlScrollBound) return;
  host._tlScrollBound = true;
  // v3.5.0-alpha.111.16 — Revert capture phase (rompeva qualcosa α.111.15).
  // Wheel bubble standard.
  host.addEventListener('wheel', (ev) => {
    if (!ev.shiftKey) return;
    const delta = ev.deltaY;
    const panel = host.querySelector('.vis-panel.vis-left .vis-vertical')
               || host.querySelector('.vis-panel.vis-left');
    if (panel) {
      panel.scrollTop = (panel.scrollTop || 0) + delta;
    }
    ev.preventDefault();
  }, { passive: false });
  // Frecce su/giù e PgUp/PgDn quando focus è sul timeline
  document.addEventListener('keydown', (ev) => {
    // Skip se input field attivo
    const tag = (ev.target.tagName || '').toLowerCase();
    if (tag === 'input' || tag === 'textarea' || tag === 'select') return;
    // Solo se vista timeline visibile (no storyboard/agenda)
    const tlVisible = host && host.offsetParent !== null;
    if (!tlVisible) return;
    const panel = host.querySelector('.vis-panel.vis-left .vis-vertical')
               || host.querySelector('.vis-panel.vis-left');
    if (!panel) return;
    const step = 60;     // 1 riga ~50-70px
    const pageStep = panel.clientHeight - 80;
    if (ev.key === 'ArrowUp') {
      panel.scrollTop -= step; ev.preventDefault();
    } else if (ev.key === 'ArrowDown') {
      panel.scrollTop += step; ev.preventDefault();
    } else if (ev.key === 'PageUp') {
      panel.scrollTop -= pageStep; ev.preventDefault();
    } else if (ev.key === 'PageDown') {
      panel.scrollTop += pageStep; ev.preventDefault();
    } else if (ev.key === 'Home' && !ev.ctrlKey && !ev.metaKey) {
      panel.scrollTop = 0; ev.preventDefault();
    } else if (ev.key === 'End' && !ev.ctrlKey && !ev.metaKey) {
      panel.scrollTop = panel.scrollHeight; ev.preventDefault();
    }
  });
}
function tlInitDensity() {
  // v3.5.0-alpha.111.12 — Density buttons rimossi, applicare comfortable.
  tlSetDensity('comfortable');
  tlBindKeyboardScroll();
}

// Color by — applica classe sull'host che CSS gestisce.
// L'item visivo viene già colorato in renderItem da classi tl-status-*.
// Per color-by client/project/department servono classi aggiuntive
// applicate al momento del create item. Per ora salviamo preferenza,
// CSS dinamico generato + future hook in itemBuild.
const TL_COLORBY_PALETTE = [
  '#6272f5','#22c55e','#fb923c','#a78bfa','#f472b6','#fbbf24',
  '#3b82f6','#ef4444','#14b8a6','#eab308','#8b5cf6','#10b981',
];
function tlSetColorBy(mode) {
  try { localStorage.setItem('mf_tl_colorby', mode); } catch(e) {}
  const host = document.getElementById('tl-host');
  if (host) host.dataset.colorby = mode;
  // v3.5.0-alpha.82 — Re-apply color a items esistenti senza reload backend.
  try {
    if (typeof itemsDS !== 'undefined' && typeof bookings !== 'undefined' && itemsDS && bookings) {
      const updates = bookings.map(b => {
        const c = tlResolveItemColor(b);
        return { id: b.id, style: `background-color:${c}; border-color:${c};` };
      });
      itemsDS.update(updates);
    }
  } catch(e) { /* silent */ }
}
function tlInitColorBy() {
  const saved = (() => { try { return localStorage.getItem('mf_tl_colorby') || 'status'; } catch(e) { return 'status'; } })();
  const sel = document.getElementById('tl-colorby');
  if (sel) { sel.value = saved; tlSetColorBy(saved); }
}

function tlShortcutsToggle(ev) {
  if (ev) ev.preventDefault();
  let pop = document.getElementById('tl-shortcuts-pop');
  if (!pop) {
    pop = document.createElement('div');
    pop.id = 'tl-shortcuts-pop';
    pop.style.cssText = 'position:fixed;right:30px;top:120px;z-index:2000;background:var(--bg2);border:1px solid var(--border);border-radius:8px;padding:16px 18px;width:380px;box-shadow:0 12px 32px rgba(0,0,0,.5);font-size:12px;';
    const title = document.createElement('div');
    title.style.cssText = 'font-weight:700;font-size:13px;margin-bottom:10px;color:var(--text);';
    title.textContent = 'Scorciatoie tastiera';
    pop.appendChild(title);
    const shortcuts = [
      ['Shift+click', 'Multi-selezione item'],
      ['Ctrl/Cmd+click', 'Aggiungi/rimuovi da selezione'],
      ['Ctrl+Z / Ctrl+Y', 'Undo / Redo'],
      ['S', 'Modalità Area (ROI selection)'],
      ['ESC', 'Esci da modalità Area / chiudi popover'],
      ['Doppio click slot vuoto', 'Crea nuovo booking'],
      ['Doppio click item', 'Apri dettaglio booking'],
      ['Drag item', 'Sposta nel tempo o tra risorse'],
      ['Drag bordo item', 'Resize durata'],
      ['Shift+drag', 'Drag atomico (no snap)'],
    ];
    shortcuts.forEach(([k, d]) => {
      const row = document.createElement('div');
      row.style.cssText = 'display:flex;justify-content:space-between;padding:5px 0;border-bottom:1px solid var(--border);';
      const kb = document.createElement('kbd');
      kb.style.cssText = 'background:var(--bg3);padding:2px 8px;border-radius:4px;font-family:var(--font-mono);font-size:11px;color:var(--indigo2);';
      kb.textContent = k;
      const ds = document.createElement('span');
      ds.style.cssText = 'color:var(--text2);';
      ds.textContent = d;
      row.appendChild(kb); row.appendChild(ds);
      pop.appendChild(row);
    });
    const close = document.createElement('div');
    close.style.cssText = 'margin-top:10px;text-align:center;';
    const btn = document.createElement('button');
    btn.className = 'btn btn-secondary btn-sm';
    btn.textContent = 'Chiudi';
    btn.onclick = () => pop.remove();
    close.appendChild(btn); pop.appendChild(close);
    document.body.appendChild(pop);
    setTimeout(() => {
      const off = e => { if (!pop.contains(e.target) && !e.target.closest('[onclick*="tlShortcutsToggle"]')) { pop.remove(); document.removeEventListener('mousedown', off); } };
      document.addEventListener('mousedown', off);
    }, 50);
  } else {
    pop.remove();
  }
}

function tlInitResLabelStyle() {
  let saved = 'auto';
  try { saved = localStorage.getItem('mf_tl_res_label_style') || 'auto'; } catch(e) {}
  const sel = document.getElementById('tl-res-label-style');
  if (sel) sel.value = saved;
  // _tlInjectResourceTints già letto da localStorage al primo render
}

// Auto-init quando timeline è pronta
document.addEventListener('DOMContentLoaded', () => {
  setTimeout(() => { tlInitDensity(); tlInitColorBy(); tlInitResLabelStyle(); }, 200);
});

function tlPrefsToggle(ev) {
  const pop = document.getElementById('tl-prefs-pop');
  if (!pop) return;
  _tlAnchorPopover(pop, ev);
  if (pop.style.display === 'none' || !pop.style.display) {
    pop.style.display = 'block';
    // Posiziona vicino al bottone (top:topbar height)
    pop.style.top = '40px';
    // Sync UI con prefs correnti
    const p = tlPrefsLoad();
    document.getElementById('tlp-font').value = String(p.font);
    document.getElementById('tlp-font-family').value = p.font_family || 'auto';
    document.getElementById('tlp-text-color').value = p.text_color || 'auto';
    document.getElementById('tlp-bg').value = p.bg || 'default';
    document.getElementById('tlp-accent').value = p.accent;
    document.getElementById('tlp-sb-density').value = p.sb_density;
    document.getElementById('tlp-anim').checked = !!p.anim;
    document.getElementById('tlp-heatmap').checked = !!p.heatmap;
    document.getElementById('tlp-today-glow').checked = !!p.today_glow;
    document.getElementById('tlp-weekend-bg').checked = !!p.weekend_bg;
    const tpShow = document.getElementById('tlp-show-punches');
    if (tpShow) tpShow.checked = (p.show_punches !== false);
    if (typeof mfApplySearchable === 'function') mfApplySearchable(pop);
    setTimeout(() => {
      const off = e => { if (!pop.contains(e.target) && !e.target.closest('[onclick*="tlPrefsToggle"]')) {
        pop.style.display = 'none'; document.removeEventListener('mousedown', off);
      }};
      document.addEventListener('mousedown', off);
    }, 50);
  } else {
    pop.style.display = 'none';
  }
  if (ev) ev.stopPropagation();
}

// v3.5.0-alpha.66: toggle popover legenda stati booking. Stesso pattern
// di tlPrefsToggle (popover ancorato a destra, click fuori chiude).
function tlLegendToggle(ev) {
  const pop = document.getElementById('tl-legend-pop');
  if (!pop) return;
  _tlAnchorPopover(pop, ev);
  if (pop.style.display === 'none' || !pop.style.display) {
    pop.style.display = 'block';
    pop.style.top = '40px';
    setTimeout(() => {
      const off = e => {
        if (!pop.contains(e.target) && !e.target.closest('[onclick*="tlLegendToggle"]')) {
          pop.style.display = 'none';
          document.removeEventListener('mousedown', off);
        }
      };
      document.addEventListener('mousedown', off);
    }, 50);
  } else {
    pop.style.display = 'none';
  }
  if (ev) ev.stopPropagation();
}

// v3.5.0-alpha.22: setter dedicato per la densità storyboard (chiamato dal
// dropdown inline nella vista). Sincronizza prefs e UI.
function storyboardSetDensity(value) {
  const v = (value === 'compact') ? 'compact' : 'normal';
  const p = tlPrefsLoad();
  p.sb_density = v;
  tlPrefsSave(p);
  tlPrefsApply(p);
  // Sync hidden input + inline select
  const inline = document.getElementById('sb-density-inline');
  if (inline) inline.value = v;
  const hidden = document.getElementById('tlp-sb-density');
  if (hidden) hidden.value = v;
}

function tlPrefsBindHandlers() {
  // v3.5.0-alpha.23: aggiunto 'show-punches' alla lista watched.
  const ids = ['font','font-family','text-color','bg','accent','sb-density','anim','heatmap','today-glow','weekend-bg','show-punches'];
  for (const id of ids) {
    const el = document.getElementById('tlp-' + id);
    if (!el || el._mfBound) continue;
    el._mfBound = true;
    el.addEventListener('change', () => {
      const p = tlPrefsLoad();
      p.font = document.getElementById('tlp-font').value;
      p.font_family = document.getElementById('tlp-font-family').value;
      p.text_color = document.getElementById('tlp-text-color').value;
      p.bg = document.getElementById('tlp-bg').value;
      p.accent = document.getElementById('tlp-accent').value;
      p.sb_density = document.getElementById('tlp-sb-density').value;
      p.anim = document.getElementById('tlp-anim').checked;
      p.heatmap = document.getElementById('tlp-heatmap').checked;
      p.today_glow = document.getElementById('tlp-today-glow').checked;
      p.weekend_bg = document.getElementById('tlp-weekend-bg').checked;
      const tp = document.getElementById('tlp-show-punches');
      p.show_punches = tp ? !!tp.checked : true;
      tlPrefsSave(p);
      tlPrefsApply(p);
      // v3.5.0-alpha.23: il toggle timbrature richiede re-fetch del dataset
      // (i punch non sono nel render iniziale se disattivati). Re-render full.
      if (id === 'show-punches' && typeof renderTimeline === 'function') {
        renderTimeline(true);
      }
    });
  }
}
function tlPrefsReset() {
  tlPrefsSave({ ...TL_PREFS_DEFAULTS });
  tlPrefsApply({ ...TL_PREFS_DEFAULTS });
  // Refresh popover values
  tlPrefsToggle();
  tlPrefsToggle();
}

// v3.5.0-alpha.46.2: modalità leggera timeline. Risolve freeze Chrome con
// 30+ booking + zoom mese. Diagnosi performance trace 7/5/2026:
// `requestAnimationFrame` di vis-timeline blocca singoli frame fino a 225ms
// per ricalcolo overlap O(N²) (stack:true) + background items (ferie/festa/
// punch moltiplicati × risorse). Light mode disabilita queste 3 cose.
// v3.5.0-alpha.66.14.1: auto-on alla prima apertura sopra soglia (items > 80
// OR groups > 15) per non bruciare il browser di nuovi utenti con dataset
// reali. La scelta viene marcata user_set solo dopo toggle manuale: chi ha
// detto "voglio off" non se la vede più riattivata.
const TL_LIGHT_KEY = 'mf_tl_light_mode';
const TL_LIGHT_USER_SET_KEY = 'mf_tl_light_mode_user_set';
const TL_LIGHT_AUTO_ITEMS = 80;
const TL_LIGHT_AUTO_GROUPS = 15;
function tlIsLightMode() {
  try { return localStorage.getItem(TL_LIGHT_KEY) === '1'; } catch (_) { return false; }
}
function tlMaybeAutoEnableLight(itemsCount, groupsCount) {
  // Skip se l'utente ha già fatto una scelta esplicita
  let userSet = false;
  try { userSet = localStorage.getItem(TL_LIGHT_USER_SET_KEY) === '1'; } catch (_) {}
  if (userSet) return false;
  if (tlIsLightMode()) return false; // già on
  if (itemsCount <= TL_LIGHT_AUTO_ITEMS && groupsCount <= TL_LIGHT_AUTO_GROUPS) return false;
  try { localStorage.setItem(TL_LIGHT_KEY, '1'); } catch (_) {}
  _tlSyncLightBtn(true);
  toast(
    `🪶 Modalità leggera attiva (${itemsCount} booking · ${groupsCount} risorse): stack/background OFF per evitare freeze. ` +
    `Tasto "🪶 Light" nella toolbar per riattivare i background.`,
    'info', 6000
  );
  return true;
}
function tlToggleLight() {
  const cur = tlIsLightMode();
  const next = !cur;
  try {
    localStorage.setItem(TL_LIGHT_KEY, next ? '1' : '0');
    localStorage.setItem(TL_LIGHT_USER_SET_KEY, '1');
  } catch (_) {}
  _tlSyncLightBtn(next);
  // v3.5.0-alpha.167 — Reset toast auto-filter flag così re-toggle ON
  // ri-mostra messaggio se utente cambia idea.
  window._tlAutoFilterToastShown = false;
  // Ri-render timeline con nuove options (stack/bg/punch sono baked in vis options)
  if (typeof renderTimeline === 'function') renderTimeline(true);
  toast(next
    ? '🪶 Modalità leggera attiva: stack/background/animazioni OFF'
    : 'Modalità leggera disattivata',
    'info', 3000);
}
function _tlSyncLightBtn(on) {
  const btn = document.getElementById('tl-light-toggle');
  if (!btn) return;
  btn.style.background = on ? 'rgba(98,114,245,0.18)' : '';
  btn.style.color = on ? 'var(--indigo2,#7e8ef7)' : '';
  // Marca anche il host con data-light per CSS conditional (anim glow)
  const host = document.getElementById('tl-host');
  if (host) host.dataset.light = on ? 'on' : 'off';
}

// v3.5.0-alpha.44: toggle veloce heatmap dalla toolbar (parallel al popover ⚙).
// Modifica TL_PREFS, riapplica, aggiorna lo stato visivo del bottone.
function tlToggleHeatmap() {
  const p = tlPrefsLoad();
  p.heatmap = !p.heatmap;
  tlPrefsSave(p);
  tlPrefsApply(p);
  // Sync popover checkbox + bottone
  const cb = document.getElementById('tlp-heatmap');
  if (cb) cb.checked = p.heatmap;
  _tlSyncHeatmapBtn(p.heatmap);
  // v3.5.0-alpha.111.10 — Riapplica al dataset (heatmap = background items).
  // Senza renderTimeline il toggle non aveva effetto visibile dal α.99.
  if (typeof renderTimeline === 'function') {
    try { renderTimeline(true); } catch(_) {}
  }
}
function _tlSyncHeatmapBtn(on) {
  const btn = document.getElementById('tl-heatmap-toggle');
  if (!btn) return;
  btn.classList.toggle('active', !!on);
  btn.style.background = on ? 'rgba(98,114,245,0.18)' : '';
  btn.style.color = on ? 'var(--indigo2,#7e8ef7)' : '';
}

// v3.5.0-alpha.44: apre la timeline in finestra dedicata full-screen
// (no sidebar, no topbar, solo card timeline + filtri). Utile su monitor
// grandi e per workflow planning intensivo. La nuova finestra è una
// pagina separata /planning/full che eredita lo stato auth via cookie.
function tlOpenStandalone() {
  const w = window.screen.availWidth || window.innerWidth;
  const h = window.screen.availHeight || window.innerHeight;
  // Se possibile, popup dedicato; fallback tab nuova
  const features = `width=${Math.min(w, 1800)},height=${Math.min(h, 1200)},menubar=no,toolbar=no,location=no,status=no`;
  const popup = window.open('/planning/full', 'mf_timeline_full', features);
  if (!popup) {
    // popup bloccato → fallback tab
    window.open('/planning/full', '_blank');
  }
}

// v3.5.0-alpha.44: altezza dinamica timeline. Calcola viewport disponibile
// dal top del host element fino al bottom della finestra meno padding.
// Re-bind on window resize (debounce 150ms). Default min 400px.
function tlComputeHeight(host) {
  if (!host) return 600;
  const rect = host.getBoundingClientRect();
  // viewport - top dell'host - margin/padding bottom (~24px)
  const avail = window.innerHeight - rect.top - 24;
  return Math.max(400, Math.floor(avail));
}

// v3.5.0-alpha.111.4 — Diagnostica allineamento label↔group timeline.
// Uso console: tlDebugAlign()  → console.table(rows) + ritorna array.
window.tlDebugAlign = function() {
  const host = document.getElementById('tl-host');
  if (!host) { console.error('no #tl-host'); return; }
  const labels = [...host.querySelectorAll('.vis-labelset .vis-label')];
  const groups = [...host.querySelectorAll('.vis-foreground .vis-group')];
  const hostTop = host.getBoundingClientRect().top;
  const rows = [];
  for (let i = 0; i < Math.max(labels.length, groups.length); i++) {
    const l = labels[i] ? labels[i].getBoundingClientRect() : null;
    const g = groups[i] ? groups[i].getBoundingClientRect() : null;
    rows.push({
      i: i,
      txt: labels[i] ? (labels[i].innerText || '').slice(0, 30) : '-',
      labelCls: labels[i] ? labels[i].className.slice(0, 40) : '-',
      groupCls: groups[i] ? groups[i].className.slice(0, 40) : '-',
      labelH: l ? l.height.toFixed(1) : '-',
      groupH: g ? g.height.toFixed(1) : '-',
      diff: (l && g) ? (l.top - g.top).toFixed(1) : '-',
    });
  }
  console.log('labels:', labels.length, 'groups:', groups.length);
  console.table(rows);
  return rows;
};

// v3.5.0-alpha.111.5 — Diagnostica items: dump posizione DOM + group dataset.
// Uso console: tlDebugItems() → console.table.
window.tlDebugItems = function() {
  const host = document.getElementById('tl-host');
  if (!host) { console.error('no #tl-host'); return; }
  const inst = window._tlInstance;
  if (!inst) { console.error('no _tlInstance'); return; }
  const groupEls = [...host.querySelectorAll('.vis-foreground .vis-group')];
  const groupRanges = groupEls.map(g => {
    const r = g.getBoundingClientRect();
    return { visGroup: g.getAttribute('data-id') || g.className || '?', top: r.top, bottom: r.bottom };
  });
  const dsItems = inst.itemsData ? inst.itemsData.get() : [];
  const dsGroups = inst.groupsData ? inst.groupsData.get() : [];
  const groupNameById = {};
  for (const g of dsGroups) {
    let n = '';
    if (typeof g.content === 'string') n = g.content.replace(/<[^>]+>/g, '').slice(0, 25);
    else if (g.content && g.content.textContent) n = g.content.textContent.slice(0, 25);
    groupNameById[g.id] = n;
  }
  const itemsDom = [...host.querySelectorAll('.vis-foreground .vis-item')];
  const out = [];
  for (const el of itemsDom) {
    const r = el.getBoundingClientRect();
    const cy = (r.top + r.bottom) / 2;
    const inGroup = groupRanges.find(gr => cy >= gr.top && cy <= gr.bottom);
    const itemId = el.getAttribute('data-id') || (el.dataset ? el.dataset.id : null);
    const dsRec = dsItems.find(x => String(x.id) === String(itemId));
    out.push({
      itemId: itemId || '?',
      label: (el.innerText || '').slice(0, 25),
      domY: r.top.toFixed(1),
      visualGrp: inGroup ? inGroup.visGroup : '???',
      dsGrp: dsRec ? dsRec.group : '???',
      dsGrpName: dsRec ? (groupNameById[dsRec.group] || '?') : '?',
    });
  }
  console.log('items DOM:', itemsDom.length, 'DS items:', dsItems.length, 'groups:', dsGroups.length);
  console.table(out);
  console.log('Group names by ID:', groupNameById);
  return out;
};

let _tlResizeTimer = null;
function _tlBindResize() {
  if (window._tlResizeBound) return;
  window._tlResizeBound = true;
  window.addEventListener('resize', () => {
    if (_tlResizeTimer) clearTimeout(_tlResizeTimer);
    _tlResizeTimer = setTimeout(() => {
      const inst = window._tlInstance;
      const host = document.getElementById('tl-host');
      if (!inst || !host) return;
      // v3.5.0-alpha.44.1 — anti-loop: skip se delta height insignificante.
      // setOptions({height}) può triggerare un nuovo resize event in alcuni
      // browser quando la timeline interna ricalcola layout → loop infinito.
      // v3.5.0-alpha.171.10 — Strategia natural-growth + sticky axis CSS.
      // Aggiorno solo minHeight (= viewport) per garantire la timeline non
      // collassi sotto il viewport quando ci sono poche risorse. Niente
      // maxHeight: la timeline cresce per contenere tutti i gruppi e la
      // pagina scrolla (axis sticky via CSS).
      const newH = tlComputeHeight(host);
      const lastH = window._tlLastHeight || 0;
      if (Math.abs(newH - lastH) < 8) return;  // < 8px = jitter, ignora
      window._tlLastHeight = newH;
      try { inst.setOptions({ minHeight: newH }); } catch (_) {}
    }, 250);  // era 150ms, alzato per maggiore stabilità
  });
}
// Auto-apply on load + bind handlers (eseguito una volta)
(function() {
  const p = tlPrefsLoad();
  // Defer: il #tl-host esiste ma renderTimeline non è ancora chiamato, OK
  setTimeout(() => {
    tlPrefsApply(p);
    tlPrefsBindHandlers();
    // v3.5.0-alpha.44: bind resize listener una volta + sync stato bottone heatmap toolbar
    if (typeof _tlBindResize === 'function') _tlBindResize();
    if (typeof _tlSyncHeatmapBtn === 'function') _tlSyncHeatmapBtn(!!p.heatmap);
    // v3.5.0-alpha.46.2: sync stato bottone Light mode + applica data-light al boot
    if (typeof _tlSyncLightBtn === 'function') _tlSyncLightBtn(tlIsLightMode());
  }, 100);
})();


// v3.4.45: Storyboard view — vista settimanale a 7 colonne giorno con cards.
window._sbWeekStart = null; // monday della settimana visualizzata

function _sbStartOfWeek(d) {
  const x = new Date(d); x.setHours(0,0,0,0);
  const dow = x.getDay(); // 0=dom...6=sab
  const diff = dow === 0 ? -6 : 1 - dow; // ISO: lunedi
  x.setDate(x.getDate() + diff);
  return x;
}

function storyboardWeek(deltaDays) {
  if (deltaDays === 0 || !window._sbWeekStart) {
    window._sbWeekStart = _sbStartOfWeek(new Date());
  } else {
    const w = new Date(window._sbWeekStart);
    w.setDate(w.getDate() + deltaDays);
    window._sbWeekStart = _sbStartOfWeek(w);
  }
  renderStoryboard();
}

async function renderStoryboard() {
  if (!window._sbWeekStart) window._sbWeekStart = _sbStartOfWeek(new Date());
  // v3.5.0-alpha.22: sync inline density select coi prefs ad ogni render
  const _p = tlPrefsLoad();
  const _inline = document.getElementById('sb-density-inline');
  if (_inline) _inline.value = (_p.sb_density === 'compact') ? 'compact' : 'normal';
  const start = new Date(window._sbWeekStart);
  const end = new Date(start); end.setDate(end.getDate() + 7);
  const fmtD = d => d.toISOString().substring(0,10);
  // Label header
  const fmtLong = d => d.toLocaleDateString('it-IT', {day:'numeric', month:'long', year:'numeric'});
  const lblStart = new Date(start);
  const lblEnd = new Date(start); lblEnd.setDate(lblEnd.getDate() + 6);
  document.getElementById('sb-week-label').textContent =
    `Settimana del ${fmtLong(lblStart)} → ${fmtLong(lblEnd)}`;

  const host = document.getElementById('sb-host');
  host.innerHTML = '<div class="pl-empty">Caricamento…</div>';

  const fp = getFilterParams();
  fp.from = fmtD(start);
  fp.to = fmtD(end);
  const qs = new URLSearchParams(fp).toString();

  let bookings;
  try {
    bookings = await api('GET', '/planning/api/bookings?' + qs);
  } catch(e) {
    host.innerHTML = `<div class="pl-empty color-rose">${escapeHtml(e.message || 'Errore')}</div>`;
    return;
  }
  // v3.5.0-alpha.56: filtro client-side "nascondi non fatte"
  bookings = filterBookingsHideNotDone(bookings);
  bookings = filterBookingsByState(bookings);

  // Group per giorno (chiave YYYY-MM-DD locale)
  const days = [];
  for (let i = 0; i < 7; i++) {
    const d = new Date(start); d.setDate(d.getDate() + i);
    days.push({ date: d, key: fmtD(d), items: [], totalH: 0 });
  }
  const today = fmtD(new Date());
  let weekTotalH = 0;

  for (const b of (bookings || [])) {
    const s = new Date(b.start);
    const e = new Date(b.end);
    const k = fmtD(s);
    const day = days.find(d => d.key === k);
    if (!day) continue; // booking fuori finestra (capita per booking multi-giorno)
    const durH = (e - s) / 3600000;
    day.items.push({ b, s, e, durH });
    day.totalH += durH;
    weekTotalH += durH;
  }

  document.getElementById('sb-week-totals').textContent =
    `${weekTotalH.toFixed(1)}h totali · ${(bookings||[]).length} booking`;

  const dayNames = ['Lun','Mar','Mer','Gio','Ven','Sab','Dom'];
  const html = ['<div class="sb-grid">'];
  for (let i = 0; i < 7; i++) {
    const d = days[i];
    const isToday = d.key === today;
    const isWeekend = i >= 5;
    const colCls = ['sb-col'];
    if (isToday) colCls.push('is-today');
    if (isWeekend) colCls.push('is-weekend');
    html.push(`<div class="${colCls.join(' ')}">`);
    html.push(`<div class="sb-col-head">
      <div><span class="sb-col-day">${dayNames[i]}</span><span class="sb-col-date">${d.date.getDate()}</span></div>
      <div class="sb-col-hours">${d.totalH > 0 ? d.totalH.toFixed(1)+'h' : ''}</div>
    </div>`);
    if (!d.items.length) {
      html.push('<div class="sb-empty">—</div>');
    } else {
      d.items.sort((a,b) => a.s - b.s);
      for (const it of d.items) {
        const p = it.b.extendedProps || {};
        const exec = p.execution_status || 'planned';
        const tStart = it.s.toLocaleTimeString('it-IT',{hour:'2-digit',minute:'2-digit'});
        const tEnd = it.e.toLocaleTimeString('it-IT',{hour:'2-digit',minute:'2-digit'});
        const meta = p.cost_line_description || '';
        // Trova nome+colore risorsa nel seed
        const r = RESOURCES_SEED.find(x => x.id === p.resource_id);
        const rName = r ? r.name : ('Risorsa #' + p.resource_id);
        const rColor = r ? r.color : '#6272f5';
        html.push(`<div class="sb-card exec-${exec}" style="--res-color:${escapeHtml(rColor)};" onclick="todoOpenDetail(${p.booking_id || it.b.booking_id})" title="Apri dettaglio">
          <div class="sb-card-time">${tStart}–${tEnd} · ${it.durH.toFixed(1)}h</div>
          <div class="sb-card-title">${escapeHtml(it.b.title || '')}</div>
          ${meta ? '<div class="sb-card-meta">'+escapeHtml(meta)+'</div>' : ''}
          <div class="sb-card-resource">${escapeHtml(rName)}</div>
        </div>`);
      }
    }
    html.push('</div>');
  }
  html.push('</div>');
  host.innerHTML = html.join('');
}


// v3.4.44: drilldown booking di un job. Riusa modal-todo-detail come container,
// ma con HTML lista. Coerente con altri modal del file.
async function openJobBookingsDrilldown(jobId) {
  openModal('modal-todo-detail');
  const body = document.getElementById('todo-detail-body');
  const jobLink = document.getElementById('todo-detail-job-link');
  // v3.5.0-alpha.88: nascondi bottone Modifica nel drilldown (è una lista)
  const editBtn = document.getElementById('todo-detail-edit-btn');
  if (editBtn) editBtn.style.display = 'none';
  body.innerHTML = '<div class="text-muted text-sm">Caricamento booking…</div>';
  jobLink.href = '/jobs/' + jobId; jobLink.style.display = '';
  try {
    const items = await api('GET', `/planning/api/bookings?job=${jobId}`);
    if (!items || !items.length) {
      body.innerHTML = '<div class="text-muted text-sm">Nessuna prenotazione per questo job.</div>';
      return;
    }
    // Modifica titolo modal (niente assignee, vista flat ordinata per data)
    document.querySelector('#modal-todo-detail .modal-title').textContent = `📅 Prenotazioni job (${items.length})`;
    items.sort((a,b) => new Date(a.start) - new Date(b.start));
    let totH = 0, doneH = 0;
    const rows = items.map(it => {
      const p = it.extendedProps || {};
      const s = new Date(it.start), e = new Date(it.end);
      const dur = (e - s) / 3600000;
      totH += dur;
      const exec = p.execution_status || 'planned';
      if (exec === 'done') doneH += dur;
      const fmt = dt => dt.toLocaleString('it-IT', {dateStyle:'short', timeStyle:'short'});
      const execLbl = {planned:'Pianif.', in_progress:'In corso', done:'Fatto', not_done:'Non fatto'}[exec] || exec;
      return `<tr>
        <td class="text-xs mono">${escapeHtml(fmt(s))}</td>
        <td class="text-xs mono">${dur.toFixed(1)}h</td>
        <td class="text-xs">${escapeHtml(it.title||'')}</td>
        <td><span class="badge-exec ${exec}" style="font-size:10px;padding:1px 6px;">${execLbl}</span></td>
        <td><a class="btn btn-ghost btn-sm" href="#" onclick="event.preventDefault();closeModal('modal-todo-detail');todoOpenDetail(${p.booking_id || it.booking_id});">›</a></td>
      </tr>`;
    }).join('');
    body.innerHTML = `
      <div class="text-sm mb-2">${doneH.toFixed(1)}h fatte / ${totH.toFixed(1)}h pianificate (${items.length} prenotazioni)</div>
      <div style="max-height:50vh;overflow-y:auto;">
        <table style="width:100%;font-size:12px;">
          <thead><tr><th style="text-align:left;">Quando</th><th style="text-align:left;">Durata</th><th style="text-align:left;">Voce</th><th style="text-align:left;">Stato</th><th></th></tr></thead>
          <tbody>${rows}</tbody>
        </table>
      </div>`;
  } catch(e) {
    body.innerHTML = `<div class="color-rose">${escapeHtml(e.message || 'Errore')}</div>`;
  }
}

// ── Calendar (week/month) ──────────────────────────────────
async function renderCalendar() {
  const host = document.getElementById('cal-host');
  // v3.5.0-alpha.172.290 — FullCalendar servita da /static/vendor: caricata
  // al primo ingresso nella vista (prima era globale, su ogni pagina).
  if (typeof FullCalendar === 'undefined') {
    host.innerHTML = '<div style="padding:32px;text-align:center;">⏳ Caricamento calendario…</div>';
    try { await mfEnsureScript(VENDOR_FC_JS); }
    catch (e) {
      host.innerHTML = '<div class="color-rose" style="padding:32px;text-align:center;">⚠️ Impossibile caricare la libreria del calendario. Ricarica la pagina.</div>';
      return;
    }
  }
  if (calInstance) { calInstance.destroy(); calInstance = null; }
  host.innerHTML = '';
  const qs = buildQS();
  calInstance = new FullCalendar.Calendar(host, {
    locale: 'it',
    initialView: 'timeGridWeek',
    headerToolbar: { left: 'prev,next today', center: 'title', right: 'dayGridMonth,timeGridWeek,timeGridDay' },
    height: 720, slotMinTime: '07:00', slotMaxTime: '22:00',
    allDaySlot: false, nowIndicator: true,
    // v3.5.0-alpha.84 — overflow handling: max 5 eventi/giorno visibili + "+N altri"
    dayMaxEvents: 5,
    slotEventOverlap: false,
    eventSources: [
      // v3.5.0-alpha.56: source come funzione per applicare filtro client-side
      // "nascondi non fatte" (FullCalendar non offre filtri post-fetch nativi
      // sui sources URL).
      // v3.5.0-alpha.84: passa visible range (info.startStr/endStr) come
      // from_date/to_date al server → fetch limitato alla finestra mostrata,
      // non più all'intero DB (su 8k+ booking causava freeze + card 4px illeggibili).
      { id:'bookings', events: async function(info, success, failure) {
          try {
            const rangeQs = 'from_date=' + encodeURIComponent(info.startStr)
                          + '&to_date=' + encodeURIComponent(info.endStr);
            const fullQs = qs ? (qs + '&' + rangeQs) : rangeQs;
            const d = await api('GET', '/planning/api/bookings?' + fullQs);
            success(filterBookingsHideNotDone(d));
          } catch(e) { failure(e); }
        }
      },
      { id:'punches', url:'/hr/api/punches?format=fullcalendar&'+qs, method:'GET' },
    ],
    eventClick: (info) => {
      // v3.5.0-alpha.13: click → modal dettaglio booking (riusa openBookingDetail)
      const p = info.event.extendedProps || {};
      const eid = String(info.event.id || '');
      // Booking ids vengono in formato 'a{assignment_id}' o numerico booking_id
      let bookingId = p.booking_id;
      if (!bookingId && eid.startsWith('a')) {
        // fallback: cerca dal _tlBookings cached
        const m = (window._tlBookings || []).find(b => b.id === eid);
        if (m) bookingId = m.booking_id;
      }
      if (bookingId && typeof todoOpenDetail === 'function') {
        todoOpenDetail(bookingId);
      } else {
        const start = info.event.start ? info.event.start.toLocaleString('it-IT') : '';
        const end = info.event.end ? info.event.end.toLocaleString('it-IT') : '';
        toast(`${info.event.title} | ${start}${end?' – '+end:''}`, 'info', 5000);
      }
    },
  });
  calInstance.render();
}

// ── Agenda list ────────────────────────────────────────────
// v3.5.0-alpha.84 — Performance fix: default range oggi → +30gg se filtri vuoti.
// Su 8k+ booking caricava tutto + sort all + 1 mega innerHTML = browser bloccato.
// Lazy chunks 50 booking via IntersectionObserver per giorni successivi.
async function renderAgenda() {
  const qs = buildQS();
  // Se utente non ha specificato from/to nel filtro sidebar → default oggi+30gg
  const fFrom = (document.getElementById('f-from')?.value || '').trim();
  const fTo = (document.getElementById('f-to')?.value || '').trim();
  let rangeQs = '';
  if (!fFrom && !fTo) {
    const today = new Date(); today.setHours(0,0,0,0);
    const in30 = new Date(today.getTime() + 30*24*3600*1000);
    rangeQs = 'from_date=' + today.toISOString().substring(0,10)
            + '&to_date=' + in30.toISOString().substring(0,10);
  }
  const fullQs = [qs, rangeQs].filter(Boolean).join('&');
  let [bookings, punches] = await Promise.all([
    api('GET', '/planning/api/bookings'+(fullQs?'?'+fullQs:'')),
    api('GET', '/hr/api/punches?format=fullcalendar'+(fullQs?'&'+fullQs:'')),
  ]);
  // v3.5.0-alpha.56: filtro client-side "nascondi non fatte"
  bookings = filterBookingsHideNotDone(bookings);
  bookings = filterBookingsByState(bookings);
  const all = [...bookings, ...punches].filter(e => e.start);
  all.sort((a,b) => new Date(a.start) - new Date(b.start));
  const host = document.getElementById('ag-host');
  host.replaceChildren();
  if (!all.length) {
    const empty = document.createElement('div');
    empty.className = 'pl-empty';
    const msg = (!fFrom && !fTo)
      ? 'Nessun evento nei prossimi 30 giorni. Estendi il range con i filtri "Da"/"A".'
      : 'Nessun evento nel periodo';
    empty.textContent = msg;
    host.appendChild(empty);
    return;
  }

  // Raggruppa per giorno
  const byDay = {};
  for (const e of all) {
    const d = new Date(e.start);
    const key = d.toISOString().substring(0,10);
    if (!byDay[key]) byDay[key] = [];
    byDay[key].push(e);
  }
  const dayKeys = Object.keys(byDay).sort();
  // Header banner se default range applicato
  if (!fFrom && !fTo) {
    const banner = document.createElement('div');
    banner.className = 'pl-empty';
    banner.style.cssText = 'background:rgba(98,114,245,0.08); padding:8px 12px; margin-bottom:10px; font-size:12px;';
    banner.textContent = `Mostro i prossimi 30 giorni · ${all.length} eventi · ${dayKeys.length} giornate. Estendi con "Da"/"A" per altri intervalli.`;
    host.appendChild(banner);
  }
  // Render lazy: primi 7 giorni subito, restanti via IntersectionObserver
  const renderDay = (day) => {
    const dt = new Date(day+'T00:00:00');
    const head = dt.toLocaleDateString('it-IT', {weekday:'long', day:'numeric', month:'long', year:'numeric'});
    const dayWrap = document.createElement('div');
    dayWrap.className = 'agenda-day';
    const dayHeader = document.createElement('div');
    dayHeader.className = 'agenda-day-header';
    dayHeader.textContent = head;
    dayWrap.appendChild(dayHeader);
    for (const e of byDay[day]) {
      const s = new Date(e.start);
      const e_ = e.end ? new Date(e.end) : null;
      const time = s.toLocaleTimeString('it-IT',{hour:'2-digit',minute:'2-digit'}) + (e_ ? ' – '+e_.toLocaleTimeString('it-IT',{hour:'2-digit',minute:'2-digit'}) : '');
      const src = (e.extendedProps && e.extendedProps.source) || (e.id && String(e.id).startsWith('punch-') ? 'punch' : 'booking');
      const srcLbl = src === 'punch' ? 'Timbratura' : 'Booking';
      const bookingId = (e.extendedProps && e.extendedProps.booking_id) || null;
      const item = document.createElement('div');
      item.className = 'agenda-evt';
      if (bookingId) {
        item.style.cursor = 'pointer';
        item.addEventListener('click', () => todoOpenDetail(bookingId));
      }
      const timeEl = document.createElement('div');
      timeEl.className = 'time'; timeEl.textContent = time;
      const titleEl = document.createElement('div');
      titleEl.className = 'title'; titleEl.textContent = e.title || '';
      const badgeWrap = document.createElement('div');
      const badge = document.createElement('span');
      badge.className = 'badge-src ' + src; badge.textContent = srcLbl;
      badgeWrap.appendChild(badge);
      item.appendChild(timeEl); item.appendChild(titleEl); item.appendChild(badgeWrap);
      dayWrap.appendChild(item);
    }
    return dayWrap;
  };
  // First 7 days subito
  const eagerN = Math.min(7, dayKeys.length);
  for (let i = 0; i < eagerN; i++) {
    host.appendChild(renderDay(dayKeys[i]));
  }
  // Restanti via IntersectionObserver — placeholder che si auto-render entrando in viewport
  if (dayKeys.length > eagerN) {
    const remaining = dayKeys.slice(eagerN);
    const placeholders = remaining.map(day => {
      const ph = document.createElement('div');
      ph.className = 'agenda-day-placeholder';
      ph.style.cssText = 'min-height:60px; display:flex; align-items:center; justify-content:center; opacity:0.5; font-size:11px;';
      ph.textContent = '…';
      ph.dataset.day = day;
      return ph;
    });
    placeholders.forEach(ph => host.appendChild(ph));
    const io = new IntersectionObserver((entries) => {
      for (const ent of entries) {
        if (ent.isIntersecting) {
          const ph = ent.target;
          const day = ph.dataset.day;
          if (day && byDay[day]) {
            const dayEl = renderDay(day);
            ph.replaceWith(dayEl);
          }
          io.unobserve(ent.target);
        }
      }
    }, { rootMargin: '300px' });
    placeholders.forEach(ph => io.observe(ph));
  }
}

// ── Todo "Le mie" (booking esecutivo, v3.4.32) ─────────────
// Card interattiva per i propri booking: priorità (bordo colorato),
// stato esecuzione (planned/in_progress/done/not_done), drag handle ±
// durata con cascade adattivo, badge overtime pending.
const PRIO_LABEL = { low: 'Bassa', normal: 'Normale', high: 'Alta' };
const EXEC_LABEL = { planned: 'Pianificato', in_progress: 'In corso', done: 'Fatto', not_done: 'Non fatto' };

function tdFmtDuration(min) {
  if (min < 60) return `${min}m`;
  const h = Math.floor(min / 60), m = min % 60;
  return m === 0 ? `${h}h` : `${h}h ${m}m`;
}

function tdTimeLabel(startIso, endIso) {
  const s = new Date(startIso), e = new Date(endIso);
  const t = (d) => d.toLocaleTimeString('it-IT', {hour:'2-digit', minute:'2-digit'});
  return `${t(s)}–${t(e)}`;
}

async function renderTodo() {
  const host = document.getElementById('todo-host');
  if (!CURRENT_RESOURCE_ID) {
    host.innerHTML = '<div class="pl-empty">Nessuna risorsa associata al tuo utente. Chiedi a un admin di collegare un Resource al tuo utente in <code>/admin/users</code>.</div>';
    return;
  }
  // Endpoint dedicato: arricchito con priority/execution_status/overtime_status.
  const fp = getFilterParams();
  // Filtri date eventuali, ma mostriamo di default tutto il range (passato+futuro)
  const qs = new URLSearchParams(fp).toString();
  let items = await api('GET', '/planning/api/my-bookings' + (qs ? '?'+qs : ''));
  // v3.5.0-alpha.56: filtro client-side "nascondi non fatte". my-bookings
  // espone execution_status al top-level (non in extendedProps).
  if (_isHideNotDoneActive() && items) {
    items = items.filter(it => (it.execution_status || '') !== 'not_done');
  }
  if (!items || !items.length) {
    host.innerHTML = '<div class="pl-empty">Nessun booking per te. Per richieste ferie/malattia → <a href="/hr/">Le mie ore</a>.</div>';
    return;
  }
  const today = new Date(); today.setHours(0,0,0,0);
  const tomorrow = new Date(today); tomorrow.setDate(today.getDate()+1);

  // v3.5.0-alpha.24: dedupe segments stessa risorsa + stesso booking (split
  // pause): Matteo "sui booking vedo le risorse duplicate". Aggreghiamo i
  // segments → 1 card per (booking_id, resource) con N segmenti dentro.
  const merged = _dedupeBookingSegments(items);
  // v3.5.0-alpha.22: sort default = priorità (high→low) poi data start asc.
  merged.sort(_cmpByPrioThenDate);

  host.innerHTML = '<div style="padding:8px 12px; background:rgba(98,114,245,0.06); border-radius:6px; margin-bottom:10px; font-size:12px; color:var(--text2);">💡 Per richieste ferie/malattia e riepilogo ore → <a href="/hr/">Le mie ore</a></div>' +
    merged.map(it => renderTodoCard(it, today, tomorrow)).join('');
}

// v3.5.0-alpha.24: dedupe per (booking_id, resource_id). Per booking
// splittato (es. pausa pranzo) il backend restituisce 1 record per
// assignment → 2 card uguali. Aggreghiamo: l'envelope è min(start)/max(end)
// dei segmenti, mentre `segments` contiene le sotto-fasce per chi vuole
// dettaglio (mostrato nella card come "+N segmenti" se >1).
function _dedupeBookingSegments(items) {
  const byKey = new Map();
  for (const it of (items || [])) {
    const rid = (it.resource_id != null) ? it.resource_id : (it.assignment_id || it.booking_id);
    const k = `${it.booking_id}::${rid}`;
    const cur = byKey.get(k);
    const seg = { start: it.start, end: it.end, assignment_id: it.assignment_id };
    if (!cur) {
      byKey.set(k, { ...it, _segments: [seg] });
    } else {
      cur._segments.push(seg);
      const ns = new Date(it.start), ne = new Date(it.end);
      if (ns < new Date(cur.start)) cur.start = it.start;
      if (ne > new Date(cur.end))   cur.end   = it.end;
      // Somma durata netta dei segmenti (per non perdere la pausa)
      cur.duration_minutes = (cur.duration_minutes || 0) + (it.duration_minutes || 0);
    }
  }
  return [...byKey.values()];
}

// v3.5.0-alpha.22: priority "semaforo" — 3 dot colorati clickabili.
// Sostituisce il select dropdown nelle card todo / project view.
// v3.5.0-alpha.24: ingranditi e distanziati (Matteo: "distanziare ed
// ingrandire leggermente in modalità per progetto e le mie").
const _PRIO_DOTS = [
  { v: 'low',    color: '#22c55e', title: 'Priorità bassa' },
  { v: 'normal', color: '#fbbf24', title: 'Priorità normale' },
  { v: 'high',   color: '#ef4444', title: 'Priorità alta' },
];
function _renderPrioTraffic(bookingId, currentPrio) {
  const cur = currentPrio || 'normal';
  const buttons = _PRIO_DOTS.map(d => {
    const active = d.v === cur;
    const sz = active ? 18 : 13;
    const bg = active ? d.color : 'rgba(120,120,120,0.25)';
    const ring = active ? `0 0 0 3px rgba(255,255,255,0.22)` : 'none';
    return `<button type="button" onclick="event.stopPropagation();todoSetPriority(${bookingId}, '${d.v}')"
      title="${d.title}" aria-label="${d.title}"
      style="border:0; padding:0; cursor:pointer; background:${bg}; width:${sz}px; height:${sz}px; border-radius:50%; box-shadow:${ring}; transition:all .14s ease;"></button>`;
  }).join('');
  return `<span style="display:inline-flex; align-items:center; gap:8px;">${buttons}</span>`;
}

// v3.5.0-alpha.22: helper sort priorità desc + data start asc.
// v3.5.0-alpha.45: i booking conclusi (done/not_done) vanno SEMPRE in fondo,
// indipendentemente dalla priorità. Matteo: "Le mie" e "Per progetto" devono
// mostrare prima i task ancora attivi, poi quelli chiusi come riferimento.
const _PRIO_RANK = { high: 0, normal: 1, low: 2 };
const _STATUS_TERMINAL = new Set(['done', 'not_done']);
function _cmpByPrioThenDate(a, b) {
  const aTerm = _STATUS_TERMINAL.has(a.execution_status || '');
  const bTerm = _STATUS_TERMINAL.has(b.execution_status || '');
  if (aTerm !== bTerm) return aTerm ? 1 : -1;  // terminale → in fondo
  const ap = _PRIO_RANK[(a.priority || 'normal')] ?? 1;
  const bp = _PRIO_RANK[(b.priority || 'normal')] ?? 1;
  if (ap !== bp) return ap - bp;
  const ad = new Date(a.start || a.start_datetime || 0).getTime();
  const bd = new Date(b.start || b.start_datetime || 0).getTime();
  return ad - bd;
}

function renderTodoCard(it, today, tomorrow) {
  const s = new Date(it.start);
  let whenCls = '', when = s.toLocaleDateString('it-IT',{weekday:'short', day:'numeric', month:'short'});
  if (s < today) { whenCls = 'late'; when = 'In ritardo · ' + when; }
  else if (s < tomorrow) { whenCls = 'today'; when = 'Oggi · ' + tdTimeLabel(it.start, it.end); }
  else { when = when + ' · ' + tdTimeLabel(it.start, it.end); }
  // v3.5.0-alpha.24: badge segmenti per booking splittati (pausa pranzo)
  const segCount = (it._segments && it._segments.length > 1) ? it._segments.length : 0;
  const segBadge = segCount
    ? ` <span title="Booking splittato in ${segCount} segmenti" style="margin-left:6px; padding:1px 6px; background:rgba(98,114,245,0.10); border-radius:3px; font-size:10px; color:var(--text2);">${segCount} segmenti</span>`
    : '';

  const prio = it.priority || 'normal';
  const exec = it.execution_status || 'planned';
  const ot = it.overtime_status || 'none';
  const cls = ['todo-card', `prio-${prio}`, `exec-${exec}`];
  if (ot === 'pending') cls.push('ot-pending');

  const dur = it.duration_minutes;
  const otBadge = ot === 'pending'
    ? '<span class="badge-ot" title="Straordinario in attesa di approvazione">⚠ Straordinario in attesa</span>'
    : (ot === 'approved'
      ? '<span class="badge-ot approved">✓ Straordinario approvato</span>'
      : (ot === 'rejected'
        ? '<span class="badge-ot rejected">Straordinario rifiutato</span>'
        : ''));

  const meta = it.cost_line_description || it.job_code || '';
  const editable = (exec !== 'done' && exec !== 'not_done');

  // v3.4.42: notes inline + click area opens detail modal
  const notesBlock = it.notes ? `<div class="todo-notes" title="Note booking">📝 ${escapeHtml(it.notes)}</div>` : '';
  return `<div class="todo-card ${cls.join(' ')}" data-bid="${it.booking_id}">
    <div class="when ${whenCls}">${escapeHtml(when)}${segBadge}</div>
    <div class="what" style="cursor:pointer;" onclick="todoOpenDetail(${it.booking_id})" title="Vedi dettagli">${escapeHtml(it.title || '')} <span style="font-size:11px;color:var(--text3);">›</span></div>
    ${meta ? '<div class="meta" style="cursor:pointer;" onclick="todoOpenDetail('+it.booking_id+')">'+escapeHtml(meta)+'</div>' : ''}
    ${notesBlock}
    <div class="badges">
      <span class="badge-prio ${prio}">⚑ ${PRIO_LABEL[prio]}</span>
      <span class="badge-exec ${exec}">${EXEC_LABEL[exec]}</span>
      ${otBadge}
    </div>
    ${exec === 'not_done' && it.not_done_reason ? '<div class="not-done-reason">📝 '+escapeHtml(it.not_done_reason)+'</div>' : ''}
    <div class="duration-strip">
      <span class="dur-label">Durata</span>
      <span class="dur-value">${tdFmtDuration(dur)}</span>
      ${editable ? `
        <button class="dur-handle" onclick="todoExtend(${it.booking_id}, -30)" title="Accorcia 30 min">−30</button>
        <button class="dur-handle" onclick="todoExtend(${it.booking_id}, -15)" title="Accorcia 15 min">−15</button>
        <button class="dur-handle" onclick="todoExtend(${it.booking_id}, +15)" title="Estendi 15 min">+15</button>
        <button class="dur-handle" onclick="todoExtend(${it.booking_id}, +30)" title="Estendi 30 min">+30</button>
      ` : ''}
      <span class="prio-traffic" style="margin-left:auto; display:inline-flex; align-items:center; gap:4px; font-size:11px; color:var(--text3);" title="Priorità (semaforo)">
        ${_renderPrioTraffic(it.booking_id, prio)}
      </span>
    </div>
    <div class="actions">
      ${exec !== 'in_progress' && editable ? `<button class="act-btn primary" onclick="todoSetExec(${it.booking_id}, 'in_progress')">▶ Inizia</button>` : ''}
      ${exec === 'in_progress' ? `<button class="act-btn" disabled>● In corso</button>` : ''}
      ${editable ? `<button class="act-btn success" onclick="todoSetExec(${it.booking_id}, 'done')">✓ Fatto</button>` : ''}
      ${editable ? `<button class="act-btn danger" onclick="todoNotDoneModal(${it.booking_id})">✗ Non fatto</button>` : ''}
      ${(exec === 'done' || exec === 'not_done') ? `<button class="act-btn" onclick="todoSetExec(${it.booking_id}, 'planned')">↺ Riapri</button>` : ''}
    </div>
  </div>`;
}

// v3.4.42: Modal dettaglio booking dalla card "Le mie" (e riusabile da
// dashboard "I miei booking di oggi" + da link drilldown timeline planning).
async function todoOpenDetail(bookingId) {
  openModal('modal-todo-detail');
  // v3.4.44: reset title (drilldown lo cambia in "Prenotazioni job (N)")
  const titleEl = document.querySelector('#modal-todo-detail .modal-title');
  if (titleEl) titleEl.textContent = '📋 Dettaglio booking';
  const body = document.getElementById('todo-detail-body');
  const jobLink = document.getElementById('todo-detail-job-link');
  const editBtn = document.getElementById('todo-detail-edit-btn');
  // v3.5.0-alpha.88: bottone Modifica visibile + memorizza l'id booking
  if (editBtn) {
    editBtn.dataset.bookingId = String(bookingId);
    editBtn.style.display = '';
  }
  body.innerHTML = '<div class="text-muted text-sm">Caricamento…</div>';
  jobLink.style.display = 'none';
  try {
    const d = await api('GET', `/planning/api/bookings/${bookingId}/detail`);
    const start = new Date(d.start_datetime);
    const end = new Date(d.end_datetime);
    const fmt = dt => dt.toLocaleString('it-IT', {dateStyle:'medium', timeStyle:'short'});
    const prio = d.priority || 'normal';
    const exec = d.execution_status || 'planned';
    const ot = d.overtime_status || 'none';
    const otBadge = ot === 'pending' ? '<span class="badge-ot">⚠ Straordinario in attesa</span>'
      : ot === 'approved' ? '<span class="badge-ot approved">✓ Straordinario approvato</span>'
      : ot === 'rejected' ? '<span class="badge-ot rejected">Straordinario rifiutato</span>' : '';
    let html = `
      <div style="display:grid;grid-template-columns:max-content 1fr;gap:6px 12px;align-items:start;">
        <div class="text-muted text-sm">Quando</div>
        <div>${escapeHtml(fmt(start))} → ${escapeHtml(fmt(end))} <span class="text-muted text-sm">(${d.duration_hours}h)</span></div>`;
    // v3.5.0-alpha.22: cliente esposto in dettaglio.
    if (d.client) {
      html += `
        <div class="text-muted text-sm">Cliente</div>
        <div><b>${escapeHtml(d.client.name)}</b></div>`;
    }
    if (d.job) {
      html += `
        <div class="text-muted text-sm">Progetto</div>
        <div><b>${escapeHtml(d.job.project_code || '—')}</b> ${d.job.project_title ? ' — '+escapeHtml(d.job.project_title) : ''}</div>
        <div class="text-muted text-sm">Job</div>
        <div><span class="mono">${escapeHtml(d.job.code)}</span> — ${escapeHtml(d.job.title || '')}</div>`;
      jobLink.href = '/jobs/' + d.job.id;
      jobLink.style.display = '';
    }
    if (d.cost_line) {
      const u = escapeHtml(d.cost_line.unit || '');
      const totH = d.cost_line.total_planned_hours_all_bookings;
      const doneH = d.cost_line.done_hours_all_bookings;
      const progressLine = (totH != null && doneH != null)
        ? `<div class="text-muted" style="font-size:11px; margin-top:3px;">📊 Avanzamento lavorazione: <b>${doneH.toFixed(1)}h</b> fatte / <b>${totH.toFixed(1)}h</b> pianificate (su tutti i booking)</div>`
        : '';
      html += `
        <div class="text-muted text-sm">Lavorazione</div>
        <div>${escapeHtml(d.cost_line.description || '—')} <span class="text-muted text-sm">(${d.cost_line.quantity_actual || 0}/${d.cost_line.quantity_quoted || 0} ${u})</span>${progressLine}</div>`;
    }
    html += `
        <div class="text-muted text-sm">Stato</div>
        <div style="display:flex;gap:6px;flex-wrap:wrap;">
          <span class="badge-prio ${prio}">⚑ ${PRIO_LABEL[prio] || prio}</span>
          <span class="badge-exec ${exec}">${EXEC_LABEL[exec] || exec}</span>
          ${otBadge}
        </div>`;
    if (d.assignments && d.assignments.length) {
      // v3.5.0-alpha.22: lista esplicita risorse anche per booking singolo,
      // con dipartimento e durata per-risorsa.
      // v3.5.0-alpha.24: dedupe per resource_id — i booking splittati per
      // pausa pranzo hanno N assignments stessa risorsa → 1 riga aggregata
      // con somma durata e badge "N segmenti" per chiarezza.
      // v3.5.0-alpha.63: avviso esplicito + bottone "Rimuovi duplicati" per
      // assignment in overlap sulla stessa risorsa (dato sporco pre-α.63).
      if (d.has_duplicate_overlaps) {
        html += `
          <div class="text-muted text-sm">⚠ Anomalia</div>
          <div style="background:rgba(245,158,11,0.10); border:1px solid rgba(245,158,11,0.4); border-radius:6px; padding:8px 10px; font-size:12px;">
            Trovati assignment <b>duplicati con orari sovrapposti</b> sulla stessa risorsa
            (residuo pre-α.63: ora bloccato in salvataggio).
            <button class="btn btn-warning btn-sm" style="margin-left:8px;" onclick="todoFixDuplicateOverlaps(${d.id})">🧹 Rimuovi duplicati</button>
          </div>`;
      }
      const byRes = new Map();
      const _fmtT = (iso) => new Date(iso).toLocaleTimeString('it-IT', {hour:'2-digit', minute:'2-digit'});
      for (const a of d.assignments) {
        const k = a.resource_id;
        const segLabel = `${_fmtT(a.start_datetime)}–${_fmtT(a.end_datetime)}`;
        const cur = byRes.get(k);
        if (!cur) {
          byRes.set(k, {
            resource_id: k,
            resource_name: a.resource_name,
            resource_role: a.resource_role,
            department_name: a.department_name,
            total_h: a.duration_hours || 0,
            segments: [segLabel],
          });
        } else {
          cur.total_h += (a.duration_hours || 0);
          cur.segments.push(segLabel);
        }
      }
      const rowsHtml = [...byRes.values()].map(r => {
        const dept = r.department_name ? ' <span class="text-muted text-sm">· '+escapeHtml(r.department_name)+'</span>' : '';
        const role = r.resource_role ? ' <span class="text-muted text-sm">· '+escapeHtml(r.resource_role)+'</span>' : '';
        const totH = r.total_h.toFixed(2).replace(/\.?0+$/, '');
        const segBadge = r.segments.length > 1
          ? ` <span class="text-muted text-sm" title="${r.segments.join(' + ')}" style="margin-left:6px; padding:1px 6px; background:rgba(98,114,245,0.10); border-radius:3px; font-size:10px;">${r.segments.length} segmenti</span>`
          : '';
        return `<div style="padding:3px 0; border-bottom:1px dashed rgba(255,255,255,0.05);">
          <b>${escapeHtml(r.resource_name || ('#'+r.resource_id))}</b>${role}${dept}
          <span class="text-muted text-sm" style="margin-left:6px;">${totH}h</span>${segBadge}
        </div>`;
      }).join('');
      html += `
        <div class="text-muted text-sm">Risorse</div>
        <div>${rowsHtml}</div>`;
    }
    if (d.notes) {
      html += `
        <div class="text-muted text-sm">Note</div>
        <div style="white-space:pre-wrap;background:rgba(98,114,245,.05);padding:6px 10px;border-left:2px solid #6272f5;border-radius:3px;">${escapeHtml(d.notes)}</div>`;
    }
    if (d.not_done_reason) {
      html += `
        <div class="text-muted text-sm">Motivazione &laquo;non fatto&raquo;</div>
        <div style="white-space:pre-wrap;color:#fca5a5;background:rgba(239,68,68,.06);padding:6px 10px;border-left:2px solid #ef4444;border-radius:3px;">${escapeHtml(d.not_done_reason)}</div>`;
    }
    // v3.5.0-alpha.22: timestamps tracciamento
    if (d.created_at || d.last_change_at) {
      const fmtTs = (t) => t ? new Date(t).toLocaleString('it-IT', {dateStyle:'medium', timeStyle:'short'}) : '—';
      html += `
        <div class="text-muted text-sm">Tracciamento</div>
        <div class="text-muted text-sm">
          Creato: ${fmtTs(d.created_at)}${d.last_change_at ? ' · Ultima modifica: '+fmtTs(d.last_change_at) : ''}
          ${d.audit_count ? ' · '+d.audit_count+' modifiche tracciate' : ''}
        </div>`;
    }
    html += '</div>';
    body.innerHTML = html;
  } catch(e) {
    body.innerHTML = `<div class="color-rose">${escapeHtml(e.message || 'Errore caricamento dettaglio')}</div>`;
  }
}

// v3.5.0-alpha.88 — apre modifica booking dal popup detail (Storyboard /
// "Per progetto" / "Le mie"). Sintetizza `window._tlBookings` se vuoto
// fetchando il dettaglio via API e mappando assignments → items shape che
// `tlbOpenEdit` si aspetta.
async function todoEditBooking() {
  const editBtn = document.getElementById('todo-detail-edit-btn');
  const bookingId = parseInt(editBtn?.dataset.bookingId || '0', 10);
  if (!bookingId) { toast('Booking non identificato', 'error'); return; }
  // Se siamo in timeline e _tlBookings è popolato, va già.
  const alreadyInTl = (window._tlBookings || []).some(b => b.booking_id === bookingId);
  if (!alreadyInTl) {
    // Fetch detail per costruire items sintetici
    let d;
    try { d = await api('GET', `/planning/api/bookings/${bookingId}/detail`); }
    catch(e) { toast(e.message || 'Errore caricamento dettaglio', 'error'); return; }
    if (!window._tlBookings) window._tlBookings = [];
    const props = {
      kind: d.kind,
      job_id: d.job ? d.job.id : null,
      job_cost_line_id: d.cost_line ? d.cost_line.id : null,
      notes: d.notes || '',
      priority: d.priority || 'normal',
      execution_status: d.execution_status || 'planned',
      status: d.status || 'tentative',
      state: null,
      not_done_reason: d.not_done_reason || '',
    };
    (d.assignments || []).forEach(a => {
      window._tlBookings.push({
        booking_id: bookingId,
        start: a.start_datetime,
        end: a.end_datetime,
        extendedProps: { ...props, resource_id: a.resource_id },
      });
    });
  }
  closeModal('modal-todo-detail');
  // Piccolo defer per garantire chiusura prima dell'apertura del modal edit
  setTimeout(() => {
    if (typeof tlbOpenEdit === 'function') tlbOpenEdit(bookingId);
    else toast('Modal edit non disponibile in questa view', 'warning');
  }, 80);
}

// v3.5.0-alpha.63: rimuove assignment duplicati con overlap sulla stessa
// risorsa (residuo pre-α.63). Confermato con prompt esplicito perché irreversibile.
async function todoFixDuplicateOverlaps(bookingId) {
  if (!confirm('Rimuovere gli assignment duplicati con orari sovrapposti su questo booking?\n\nVengono cancellati i record extra; il primo per orario di inizio viene mantenuto. Operazione irreversibile.')) {
    return;
  }
  try {
    const r = await api('POST', `/planning/api/bookings/${bookingId}/cleanup-duplicate-overlaps`, new FormData());
    if (r.removed > 0) {
      toast(`✓ Rimossi ${r.removed} assignment duplicati`, 'success');
    } else {
      toast('Nessun duplicato trovato', 'info');
    }
    // Ricarica il dettaglio (mostra l'avviso scomparso) + timeline
    todoOpenDetail(bookingId);
    renderTimeline(true);
  } catch(e) {
    toast(e.message || 'Errore cleanup', 'error');
  }
}

// v3.5.0-alpha.66.5.1: migrato a PATCH /state. Accetta valori BookingState
// canonici (tentative/confirmed/in_progress/done/not_done). 'planned' legacy
// mappato a 'confirmed' per back-compat con il bottone "↺ Riapri".
async function todoSetExec(bookingId, newStatus, reason) {
  try {
    const newState = (newStatus === 'planned') ? 'confirmed' : newStatus;
    const fd = new FormData();
    fd.append('state', newState);
    if (reason) fd.append('not_done_reason', reason);
    await api('PATCH', `/planning/api/bookings/${bookingId}/state`, fd);
    toast(newState === 'done' ? 'Booking completato (tutte le risorse del booking)' :
          newState === 'not_done' ? 'Booking marcato come non fatto' :
          newState === 'in_progress' ? 'Iniziato' : 'Riportato a pianificato', 'success');
    // v3.5.0-alpha.13: refresh la view attiva (jobs/timeline/agenda/project/...)
    // così l'utente vede subito il nuovo stato qualunque sia la pagina.
    // renderTodo è chiamato da refreshActiveView se siamo nella tab Le mie.
    refreshActiveView();
  } catch(e) {
    toast(e.message || 'Errore aggiornamento stato', 'error');
  }
}

async function todoExtend(bookingId, deltaMin) {
  try {
    const fd = new FormData();
    fd.append('delta_minutes', String(deltaMin));
    const res = await api('PATCH', `/planning/api/bookings/${bookingId}/extend`, fd);
    let msg = `Durata aggiornata (${deltaMin > 0 ? '+' : ''}${deltaMin}m)`;
    const auto = (res.overtime_auto_approved_ids||[]).length;
    const pending = (res.overtime_pending_booking_ids||[]).filter(id => !(res.overtime_auto_approved_ids||[]).includes(id)).length;
    const notified = res.overtime_notified_count || 0;
    if (auto) msg += ` — straordinario auto-approvato (sei abilitato)`;
    if (pending && notified) msg += ` — ${notified} approvatore/i notificati`;
    else if (pending && !notified) msg += ` — straordinario in attesa (nessun altro approvatore)`;
    toast(msg, 'success');
    refreshActiveView();
  } catch(e) {
    toast(e.message || 'Estensione rifiutata', 'error');
  }
}

async function todoSetPriority(bookingId, prio) {
  try {
    const fd = new FormData();
    fd.append('priority', prio);
    await api('PATCH', `/planning/api/bookings/${bookingId}/priority`, fd);
    refreshActiveView();
  } catch(e) {
    toast(e.message || 'Errore priorità', 'error');
  }
}

function todoNotDoneModal(bookingId) {
  const overlay = document.createElement('div');
  overlay.className = 'modal-overlay';
  overlay.style.display = 'flex';
  overlay.innerHTML = `
    <div class="modal" style="max-width:480px;">
      <div class="modal-header">
        <span class="modal-title">Booking non fatto — motivazione</span>
        <button class="btn btn-ghost btn-icon" onclick="this.closest('.modal-overlay').remove()">✕</button>
      </div>
      <div class="modal-body">
        <p style="font-size:12px; color:var(--text2); margin-bottom:10px;">Producer/manager riceveranno una notifica con la motivazione. Sii sintetico.</p>
        <textarea id="ndr-text" class="form-input" rows="4" placeholder="Es: cliente ha cancellato la sessione, attrezzatura guasta, ..." style="width:100%;"></textarea>
      </div>
      <div class="modal-footer">
        <button class="btn btn-secondary" onclick="this.closest('.modal-overlay').remove()">Annulla</button>
        <button class="btn btn-danger" onclick="todoNotDoneConfirm(${bookingId}, this)">Conferma "Non fatto"</button>
      </div>
    </div>`;
  document.body.appendChild(overlay);
  setTimeout(() => overlay.querySelector('#ndr-text').focus(), 50);
}

async function todoNotDoneConfirm(bookingId, btn) {
  const overlay = btn.closest('.modal-overlay');
  const reason = overlay.querySelector('#ndr-text').value.trim();
  if (!reason) { toast('Motivazione richiesta', 'error'); return; }
  await todoSetExec(bookingId, 'not_done', reason);
  overlay.remove();
}

// ── Resource Timeline (vis-timeline) ───────────────────────
// Capacity heatmap: ore prenotate per giorno per risorsa nel range visibile
function tlComputeHeatmap(resourceId, bookings, rangeStart, rangeEnd) {
  const days = [];
  const start = new Date(rangeStart); start.setHours(0,0,0,0);
  const end = new Date(rangeEnd); end.setHours(0,0,0,0);
  const dayMs = 24*60*60*1000;
  for (let t = start.getTime(); t <= end.getTime(); t += dayMs) {
    const dayStart = t, dayEnd = t + dayMs;
    let hours = 0;
    for (const b of bookings) {
      const rid = (b.extendedProps && b.extendedProps.resource_id);
      if (rid !== resourceId) continue;
      const bs = new Date(b.start).getTime();
      const be = new Date(b.end).getTime();
      const ovStart = Math.max(bs, dayStart);
      const ovEnd = Math.min(be, dayEnd);
      if (ovEnd > ovStart) hours += (ovEnd - ovStart) / 3600000;
    }
    days.push({date: new Date(t), hours});
  }
  return days;
}

// alpha.41: tornato HTMLElement (era stringa HTML). Vis-timeline 7.7.3
// strippa class+style dagli HTML annidati passati come content stringa →
// le label perdevano il bold/font/colore. Element passato direttamente
// viene `appendChild`ato senza sanitization. Vedi anche tlBuildResourceGroups.
function tlHeatmapElement(days) {
  // 8h = piena giornata. Soglie: 0=trasparente, 0-50%=verde chiaro, 50-100%=verde, 100-150%=arancio, 150%+=rosso
  if (!days || days.length > 100) return null;
  const wrap = document.createElement('div');
  wrap.className = 'tl-heat';
  wrap.style.cssText = 'display:flex; gap:1px; margin-top:4px; height:5px;';
  for (const d of days) {
    const ratio = d.hours / 8;
    // v3.5.0-alpha.82 — Cell vuota usa color-mix neutro (era rgba(255,255,255,..)
    // invisibile su tema chiaro).
    let bg = 'color-mix(in srgb, currentColor 8%, transparent)';
    if (ratio > 0 && ratio <= 0.5) bg = 'rgba(34,197,94,0.45)';
    else if (ratio > 0.5 && ratio <= 1) bg = 'rgba(34,197,94,0.85)';
    else if (ratio > 1 && ratio <= 1.5) bg = 'rgba(251,146,60,0.9)';
    else if (ratio > 1.5) bg = 'rgba(220,38,38,0.95)';
    const cell = document.createElement('div');
    cell.className = 'tl-heat-cell';
    cell.style.cssText = `flex:1; min-width:2px; background:${bg}; border-radius:1px;`;
    cell.title = `${d.date.toLocaleDateString('it-IT',{weekday:'short',day:'numeric',month:'short'})} · ${d.hours.toFixed(1)}h`;
    wrap.appendChild(cell);
  }
  return wrap;
}

// alpha.38: tint colore-risorsa molto soft sullo sfondo (sidebar + foreground).
// Iniezione una tantum di un <style id="tl-res-tints"> con regole per ogni
// resource. Idempotente: rimuove il vecchio <style> se esiste prima di
// reiniettare. Da chiamare in renderTimeline (prima dell'istanza vis).
function _hexToRgba(hex, alpha) {
  const m = /^#?([a-f\d]{2})([a-f\d]{2})([a-f\d]{2})$/i.exec(hex || '');
  if (!m) return `rgba(98,114,245,${alpha})`;
  return `rgba(${parseInt(m[1],16)},${parseInt(m[2],16)},${parseInt(m[3],16)},${alpha})`;
}
// v3.5.0-alpha.81 — Preset stile colore label risorse.
// Default 'auto': tint subtle (era hardcoded prima). Altri preset:
//   text:    font color = resource.color (vivace, alto contrasto su dark)
//   solid:   bg pieno color + testo bianco/nero contrast auto
//   outline: border-left 5px spesso + bg trasparente + testo color
//   plain:   nessun colore (no bordo, no bg)
function _tlContrastTextOn(hex) {
  // Calcola luminosity WCAG-like; ritorna #fff o #111 per contrasto
  if (!hex || hex.length < 7) return '#fff';
  const r = parseInt(hex.slice(1,3), 16);
  const g = parseInt(hex.slice(3,5), 16);
  const b = parseInt(hex.slice(5,7), 16);
  const yiq = (r*299 + g*587 + b*114) / 1000;
  return yiq >= 140 ? '#111827' : '#ffffff';
}

function _tlInjectResourceTints() {
  const old = document.getElementById('tl-res-tints');
  if (old) old.remove();
  if (typeof RESOURCES_SEED === 'undefined' || !RESOURCES_SEED.length) return;
  let preset = 'auto';
  try { preset = localStorage.getItem('mf_tl_res_label_style') || 'auto'; } catch(e) {}
  const rules = RESOURCES_SEED.map(r => {
    const cls = 'tl-res-' + r.id;
    const c = r.color || '#6272f5';
    if (preset === 'plain') {
      return `.vis-labelset .vis-label.${cls}:not(.vis-nesting-group) {}\n`;
    }
    if (preset === 'text') {
      // Solo font color, no bg
      return `
        .vis-labelset .vis-label.${cls}:not(.vis-nesting-group) {
          color: ${c} !important;
          font-weight: 600 !important;
          border-left: 2px solid ${c};
        }
        .vis-labelset .vis-label.${cls}:not(.vis-nesting-group) .vis-inner {
          color: ${c} !important;
        }
      `;
    }
    if (preset === 'solid') {
      const fg = _tlContrastTextOn(c);
      return `
        .vis-labelset .vis-label.${cls}:not(.vis-nesting-group) {
          background: ${c} !important;
          color: ${fg} !important;
          font-weight: 600 !important;
          border-left: 3px solid ${c};
        }
        .vis-labelset .vis-label.${cls}:not(.vis-nesting-group) .vis-inner {
          color: ${fg} !important;
        }
        .vis-foreground .vis-group.${cls} { background: ${_hexToRgba(c, 0.045)} !important; }
      `;
    }
    if (preset === 'outline') {
      return `
        .vis-labelset .vis-label.${cls}:not(.vis-nesting-group) {
          background: transparent !important;
          color: ${c} !important;
          font-weight: 700 !important;
          border-left: 5px solid ${c};
        }
        .vis-labelset .vis-label.${cls}:not(.vis-nesting-group) .vis-inner {
          color: ${c} !important;
        }
        .vis-foreground .vis-group.${cls} { background: ${_hexToRgba(c, 0.03)} !important; }
      `;
    }
    // auto (default): subtle tint
    const labelBg = _hexToRgba(c, 0.07);
    const fgBg = _hexToRgba(c, 0.045);
    const borderL = _hexToRgba(c, 0.55);
    return `
      .vis-labelset .vis-label.${cls}:not(.vis-nesting-group) {
        background: ${labelBg} !important;
        border-left: 3px solid ${borderL};
      }
      .vis-foreground .vis-group.${cls} { background: ${fgBg} !important; }
    `;
  }).join('\n');
  const style = document.createElement('style');
  style.id = 'tl-res-tints';
  style.textContent = rules;
  document.head.appendChild(style);
}

// v3.5.0-alpha.83 — Custom tooltip booking hover (HTML rich).
function _tlEnsureTooltipEl() {
  let el = document.getElementById('tl-tooltip');
  if (!el) {
    el = document.createElement('div');
    el.id = 'tl-tooltip';
    document.body.appendChild(el);
  }
  return el;
}

function tlTooltipShow(itemId, evt) {
  if (!itemId) return;
  // Skip background items (vacanze/timbrature/heatmap)
  if (typeof itemId === 'string' && (itemId.startsWith('u-') || itemId.startsWith('tp-') || itemId.startsWith('hm-'))) return;
  // v3.5.0-alpha.111.10: usa window._tlBookings (esposto da tlRender).
  // `bookings` plain era `let` locale di tlRender → typeof undef → early
  // return silenzioso → tooltip mai mostrato. Bug introdotto α.83-α.??.
  const _bks = window._tlBookings || [];
  const b = _bks.find(x => String(x.id) === String(itemId));
  if (!b) return;
  const p = b.extendedProps || {};
  const tt = _tlEnsureTooltipEl();
  while (tt.firstChild) tt.removeChild(tt.firstChild);
  // Title
  const titleEl = document.createElement('div'); titleEl.className = 'ttip-title';
  const STATE_ICON = {
    tentative: '◌', confirmed: '✓', in_progress: '▶', done: '✓',
    not_done: '✕', cancelled: '⊘',
  };
  let state = p.state;
  if (!state) {
    if (p.status === 'cancelled') state = 'cancelled';
    else if (p.status === 'tentative') state = 'tentative';
    else if (p.execution_status === 'in_progress') state = 'in_progress';
    else if (p.execution_status === 'done') state = 'done';
    else if (p.execution_status === 'not_done') state = 'not_done';
    else state = 'confirmed';
  }
  const icon = document.createElement('span'); icon.textContent = STATE_ICON[state] || '•';
  icon.style.color = b.color || '#7e8ef7';
  titleEl.appendChild(icon);
  const titleText = document.createElement('span');
  titleText.textContent = b.title || '(senza titolo)';
  titleEl.appendChild(titleText);
  tt.appendChild(titleEl);
  // Rows helper
  const addRow = (lbl, val, opts) => {
    if (val == null || val === '') return;
    const row = document.createElement('div'); row.className = 'ttip-row';
    const l = document.createElement('span'); l.className = 'ttip-lbl'; l.textContent = lbl;
    const v = document.createElement('span'); v.className = 'ttip-val';
    if (opts && opts.html instanceof Node) v.appendChild(opts.html);
    else v.textContent = String(val);
    row.appendChild(l); row.appendChild(v); tt.appendChild(row);
  };
  // Periodo
  const _fmt = (iso) => new Date(iso).toLocaleString('it-IT', {weekday:'short', day:'numeric', month:'short', hour:'2-digit', minute:'2-digit'});
  addRow('Inizio', b.start ? _fmt(b.start) : null);
  addRow('Fine', b.end ? _fmt(b.end) : null);
  // Durata
  if (b.start && b.end) {
    const ms = new Date(b.end) - new Date(b.start);
    const h = ms > 0 ? ms / 3600000 : 0;
    const lbl = h >= 24 ? `${Math.floor(h/24)}g ${(h%24).toFixed(1)}h` : `${h.toFixed(1)}h`;
    addRow('Durata', lbl);
  }
  // Stato (badge colorato)
  const STATE_LABEL = {
    tentative: 'Tentative', confirmed: 'Confermato', in_progress: 'In lavorazione',
    done: 'Fatto', not_done: 'Non fatto', cancelled: 'Annullato',
  };
  const badge = document.createElement('span');
  badge.className = 'ttip-badge badge-' + state;
  badge.textContent = STATE_LABEL[state] || state;
  addRow('Stato', state, {html: badge});
  // Priority
  if (p.priority && p.priority !== 'normal') {
    const PRI_ICON = {high: '🔴 Alta', normal: '🟡 Normale', low: '🟢 Bassa'};
    addRow('Priorità', PRI_ICON[p.priority] || p.priority);
  }
  // Risorsa (utile in project mode)
  try {
    if (typeof RESOURCES_SEED !== 'undefined' && p.resource_id) {
      const r = RESOURCES_SEED.find(x => x.id === p.resource_id);
      if (r) addRow('Risorsa', r.name);
    }
  } catch(e) {}
  // Job / progetto / cost line
  if (p.job_code) addRow('Job', `${p.job_code} · ${p.job_title || ''}`);
  if (p.project_code || p.project_title) {
    addRow('Progetto', p.project_code ? `${p.project_code} · ${p.project_title || ''}` : p.project_title);
  }
  if (p.cost_line_description) addRow('Lavorazione', p.cost_line_description);
  // Job total/done hours
  if (p.job_total_hours != null) {
    const done = p.job_done_hours != null ? `${p.job_done_hours}h fatte / ` : '';
    addRow('Ore lavoraz.', `${done}${p.job_total_hours}h pianificate`);
  }
  // Cross dept warning
  if (p.cross_department) {
    const w = document.createElement('div'); w.className = 'ttip-warn';
    w.textContent = '⚠ Cross-reparto: la risorsa appartiene a un reparto diverso dal task';
    tt.appendChild(w);
  }
  // Slice lock (fatturato)
  if (p.slice_lock) {
    const inv = p.slice_lock.invoice_number ? ` (fattura ${p.slice_lock.invoice_number})` : '';
    const w = document.createElement('div'); w.className = 'ttip-warn';
    w.style.background = 'rgba(34,197,94,0.10)'; w.style.color = '#22c55e';
    w.textContent = `🔒 Fatturato in periodo ${p.slice_lock.period_start} → ${p.slice_lock.period_end}${inv}`;
    tt.appendChild(w);
  }
  // Notes booking (highlight)
  if (p.notes && p.notes.trim()) {
    const lbl2 = document.createElement('div'); lbl2.className = 'ttip-lbl';
    lbl2.style.marginTop = '8px'; lbl2.textContent = 'Nota booking';
    tt.appendChild(lbl2);
    const n = document.createElement('div'); n.className = 'ttip-notes';
    n.textContent = String(p.notes).slice(0, 500) + (p.notes.length > 500 ? '…' : '');
    tt.appendChild(n);
  }
  // Not-done reason
  if (state === 'not_done' && p.not_done_reason) {
    const lbl3 = document.createElement('div'); lbl3.className = 'ttip-lbl';
    lbl3.style.marginTop = '8px'; lbl3.textContent = 'Motivo non fatto';
    tt.appendChild(lbl3);
    const n = document.createElement('div'); n.className = 'ttip-notes';
    n.style.borderLeftColor = '#f87171'; n.style.color = '#fda4af';
    n.textContent = p.not_done_reason;
    tt.appendChild(n);
  }
  // Position + show
  tlTooltipMove(evt);
  tt.classList.add('is-visible');
}

function tlTooltipMove(evt) {
  const tt = document.getElementById('tl-tooltip');
  if (!tt) return;
  let x = (evt && evt.clientX) || 0;
  let y = (evt && evt.clientY) || 0;
  const W = tt.offsetWidth || 300;
  const H = tt.offsetHeight || 100;
  const vw = window.innerWidth, vh = window.innerHeight;
  // Position bottom-right del cursore con flip se overflow
  let left = x + 14, top = y + 14;
  if (left + W + 12 > vw) left = x - W - 14;
  if (top + H + 12 > vh) top = y - H - 14;
  if (left < 6) left = 6;
  if (top < 6) top = 6;
  tt.style.left = left + 'px';
  tt.style.top = top + 'px';
}

function tlTooltipHide() {
  const tt = document.getElementById('tl-tooltip');
  if (tt) tt.classList.remove('is-visible');
}

// v3.5.0-alpha.82 — Dettaglio risorsa (doppio click label area).
function tlShowResourceDetail(resourceId) {
  const r = (typeof RESOURCES_SEED !== 'undefined') ? RESOURCES_SEED.find(x => x.id === resourceId) : null;
  if (!r) return;
  const dept = (typeof DEPARTMENTS_SEED !== 'undefined') ? DEPARTMENTS_SEED.find(d => d.id === r.dept) : null;
  // Conta booking attivi per la risorsa (lookup nei bookings caricati)
  let activeCount = 0;
  try {
    if (typeof bookings !== 'undefined' && Array.isArray(bookings)) {
      activeCount = bookings.filter(b => {
        const p = b.extendedProps || {};
        return p.resource_id === resourceId;
      }).length;
    }
    // α.172.301 — dalla canvas i booking di vis non sono caricati: conta le
    // barre della canvas.
    const pv = window.PlanningView && PlanningView.active();
    if (pv && pv.id === 'canvas' && window._pcState) {
      activeCount = (window._pcState.byRow.get(resourceId) || []).length;
    }
  } catch(e) {}
  // Popover semplice + link a edit risorsa
  const old = document.getElementById('tl-res-detail-pop');
  if (old) old.remove();
  const pop = document.createElement('div');
  pop.id = 'tl-res-detail-pop';
  pop.style.cssText = 'position:fixed;left:50%;top:30%;transform:translate(-50%,-50%);z-index:2100;background:var(--bg2);border:1px solid var(--border);border-radius:10px;padding:18px 22px;width:340px;box-shadow:0 18px 48px rgba(0,0,0,.55);font-size:13px;';
  const close = () => pop.remove();
  // Header
  const h = document.createElement('div');
  h.style.cssText = 'display:flex;align-items:center;gap:10px;margin-bottom:12px;';
  const sw = document.createElement('span');
  sw.style.cssText = `width:14px;height:14px;border-radius:4px;background:${r.color || '#6272f5'};flex-shrink:0;`;
  h.appendChild(sw);
  const ht = document.createElement('div'); ht.style.cssText = 'flex:1;font-weight:700;font-size:14px;';
  ht.textContent = r.name; h.appendChild(ht);
  const xb = document.createElement('button'); xb.className = 'btn btn-ghost btn-icon btn-sm';
  xb.textContent = '×'; xb.onclick = close; h.appendChild(xb);
  pop.appendChild(h);
  // Rows
  const addRow = (lbl, val) => {
    const row = document.createElement('div');
    row.style.cssText = 'display:flex;justify-content:space-between;padding:6px 0;border-bottom:1px solid var(--border);';
    const l = document.createElement('span'); l.style.cssText = 'color:var(--text3);font-size:11px;text-transform:uppercase;letter-spacing:.04em;';
    l.textContent = lbl;
    const v = document.createElement('span'); v.style.color = 'var(--text)'; v.textContent = val || '—';
    row.appendChild(l); row.appendChild(v); pop.appendChild(row);
  };
  addRow('ID', r.id);
  // v3.5.0-alpha.170 — Dettagli estesi: tipo (interno/freelance/studio/...),
  // ruolo, reparto, cost type, contatti. Risolve gap segnalato da Matteo
  // (click su risorsa → "non vedo freelancer/interna, contatti, ecc.").
  const TYPE_LABEL = {
    person_internal: '👤 Interno',
    person_freelance: '🎒 Freelance',
    person: '👤 Persona',
    studio: '🏛 Studio/Sala',
    equipment: '🎬 Attrezzatura',
    software: '💻 Software',
    vehicle: '🚗 Veicolo',
  };
  if (r.type) addRow('Tipo', TYPE_LABEL[r.type] || r.type);
  if (r.role) addRow('Ruolo', r.role);
  if (dept) addRow('Reparto', dept.name);
  const COST_LABEL = { employee: 'Dipendente', freelance: 'Freelance', studio: 'Sala/struttura' };
  if (r.cost_type) addRow('Cost type', COST_LABEL[r.cost_type] || r.cost_type);
  if (r.email) addRow('Email', r.email);
  if (r.phone) addRow('Telefono', r.phone);
  if (r.internal_phone) addRow('Interno', r.internal_phone);
  addRow('Booking attivi', String(activeCount));
  // Actions
  const acts = document.createElement('div');
  acts.style.cssText = 'margin-top:14px;display:flex;gap:6px;justify-content:flex-end;';
  const editBtn = document.createElement('a');
  editBtn.className = 'btn btn-secondary btn-sm';
  editBtn.textContent = 'Apri in /resources';
  editBtn.href = `/resources?focus=${r.id}`; editBtn.target = '_blank';
  acts.appendChild(editBtn);
  const okBtn = document.createElement('button'); okBtn.className = 'btn btn-primary btn-sm';
  okBtn.textContent = 'Chiudi'; okBtn.onclick = close;
  acts.appendChild(okBtn);
  pop.appendChild(acts);
  document.body.appendChild(pop);
  // Click outside chiude
  setTimeout(() => {
    const off = e => { if (!pop.contains(e.target)) { close(); document.removeEventListener('mousedown', off); } };
    document.addEventListener('mousedown', off);
  }, 50);
}

// v3.5.0-alpha.82 — Hash deterministic da stringa → indice palette
function _tlHashColor(key) {
  if (!key) return '#9aa0b8';
  const PALETTE = ['#6272f5','#22c55e','#fb923c','#a78bfa','#f472b6','#fbbf24',
                   '#3b82f6','#ef4444','#14b8a6','#eab308','#8b5cf6','#10b981'];
  let h = 0;
  for (let i = 0; i < key.length; i++) {
    h = ((h << 5) - h + key.charCodeAt(i)) | 0;
  }
  return PALETTE[Math.abs(h) % PALETTE.length];
}

// v3.5.0-alpha.82 — Risolve colore item secondo mode tlColorBy
function tlResolveItemColor(b) {
  let mode = 'status';
  try { mode = localStorage.getItem('mf_tl_colorby') || 'status'; } catch(e) {}
  const p = b.extendedProps || {};
  if (mode === 'status') return b.color || '#6272f5';  // = resource color (default)
  if (mode === 'department') {
    const r = (typeof RESOURCES_SEED !== 'undefined') ? RESOURCES_SEED.find(x => x.id === p.resource_id) : null;
    const d = (r && typeof DEPARTMENTS_SEED !== 'undefined') ? DEPARTMENTS_SEED.find(dx => dx.id === r.dept) : null;
    return (d && d.color) || '#6272f5';
  }
  if (mode === 'client') {
    // Lookup project → client_name
    const proj = (typeof PROJECTS_SEED !== 'undefined') ? PROJECTS_SEED.find(x => x.id === p.project_id) : null;
    const clientKey = (proj && proj.client_name) || ('c' + (p.project_id || 'X'));
    return _tlHashColor(clientKey);
  }
  if (mode === 'project') {
    const proj = (typeof PROJECTS_SEED !== 'undefined') ? PROJECTS_SEED.find(x => x.id === p.project_id) : null;
    const key = (proj && proj.code) || ('p' + (p.project_id || 'X'));
    return _tlHashColor(key);
  }
  return b.color || '#6272f5';
}

function tlSetResourceLabelStyle(preset) {
  try { localStorage.setItem('mf_tl_res_label_style', preset); } catch(e) {}
  _tlInjectResourceTints();
  // v3.5.0-alpha.82 — Anche project tints rispondono allo stesso preset
  if (window._tlGroupBy === 'project') {
    const pids = (typeof bookings !== 'undefined' && Array.isArray(bookings))
      ? Array.from(new Set(bookings.map(b => (b.extendedProps || {}).project_id).filter(Boolean)))
      : [];
    _tlInjectProjectTints(pids);
  }
  // Aggiorna selector UI (vista vis e canvas condividono la scelta)
  for (const id of ['tl-res-label-style', 'pc-res-label-style']) {
    const sel = document.getElementById(id);
    if (sel) sel.value = preset;
  }
  if (typeof pcLookChanged === 'function') pcLookChanged();
}

// v3.5.0-alpha.172.276 — Item aggregati per la vista "capacità" (heatmap
// risorsa×settimana), usata da _doRenderTimeline quando la finestra è troppo
// densa per il rendering a item individuali. Colore da verde (libero) a rosso
// (saturo) su un'assunzione di capacità 8h/giorno per risorsa — euristica
// visiva, non un vincolo contrattuale (CCNL/overtime restano calcolati altrove).
function tlBuildHeatmapItems(rows, bucketDays) {
  const capacityHours = bucketDays * 8;
  // v3.5.0-alpha.172.292 — UNA barra vis per cella risorsa×bucket. Prima ogni
  // progetto nella cella diventava un item separato (α.172.280): su una vista
  // Trimestre erano 517 item invece di 279, cioè ~2x DOM e rebuild. I progetti
  // restano distinguibili come segmenti affiancati, ma dentro un unico item
  // reso con `linear-gradient` (colore stabile da _tlHashColor, larghezza
  // proporzionale alle ore). Il dettaglio progetto/ore resta nel tooltip.
  const cells = new Map();
  for (const r of (rows || [])) {
    const key = r.resource_id + '|' + r.bucket_start;
    let c = cells.get(key);
    if (!c) {
      c = { resource_id: r.resource_id, bucket_start: r.bucket_start, hours: 0, count: 0, byProject: [] };
      cells.set(key, c);
    }
    c.hours += r.hours;
    c.count += r.count;
    c.byProject.push({ label: r.project_label, hours: r.hours });
  }
  const items = [];
  const bucketSpanMs = bucketDays * 86400000;
  const MIN_SEG_FRACTION = 0.06; // segmento minimo leggibile anche se poche ore
  for (const c of cells.values()) {
    c.byProject.sort((a, b) => b.hours - a.hours);
    const n = c.byProject.length;
    // Normalizza i pesi (min 6% ciascuno) a 100%: evita overflow del gradiente
    // quando ci sono molti progetti con poche ore.
    const weights = c.byProject.map(p => Math.max(c.hours > 0 ? p.hours / c.hours : 1 / n, MIN_SEG_FRACTION));
    const totalWeight = weights.reduce((a, b) => a + b, 0) || 1;
    let acc = 0;
    const stops = c.byProject.map((proj, i) => {
      const from = (acc / totalWeight) * 100;
      acc += weights[i];
      const to = (acc / totalWeight) * 100;
      const bg = (typeof _tlHashColor === 'function') ? _tlHashColor(proj.label) : '#6272f5';
      return `${bg} ${from.toFixed(2)}% ${to.toFixed(2)}%`;
    });
    const bucketStartMs = new Date(c.bucket_start + 'T00:00:00').getTime();
    const breakdown = c.byProject.map(p => `${escapeHtml(p.label)}: ${Math.round(p.hours)}h`).join('\n');
    const projPct = Math.max(0, Math.min(1, c.hours / capacityHours));
    const singleLabel = n === 1
      ? `<div style="font-size:8.5px; opacity:.9; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;">${escapeHtml(c.byProject[0].label)}</div>`
      : '';
    items.push({
      id: 'hm-' + c.resource_id + '-' + c.bucket_start,
      group: c.resource_id,
      start: new Date(bucketStartMs).toISOString(),
      end: new Date(bucketStartMs + bucketSpanMs).toISOString(),
      type: 'range',
      className: 'tl-heat-cell',
      content: `<div style="line-height:1.1;"><b>${Math.round(c.hours)}h</b>${singleLabel}</div>`,
      title: `${breakdown}\nTotale risorsa ${Math.round(c.hours)}h (${Math.round(projPct * 100)}% capacità ${bucketDays}gg)\nPeriodo dal ${c.bucket_start} (${bucketDays}gg)\nClicca per il dettaglio`,
      style: `background:linear-gradient(90deg, ${stops.join(', ')}); opacity:0.88; border:1px solid rgba(255,255,255,0.25); color:#fff; font-weight:700; text-align:center; border-radius:3px;`,
      _heat: { resource_id: c.resource_id, bucket_start: c.bucket_start, bucket_days: bucketDays },
    });
  }
  return items;
}

// v3.5.0-alpha.172.275 — Ordine risorse timeline (richiesta Matteo: alfabetico
// di default, o categoria [tipo risorsa], o manuale via drag nel modal
// #modal-tl-res-order). Stato persistito in localStorage, non lato server:
// preferenza personale di visualizzazione, non dato di business.
const TL_RES_ORDER_MODE_KEY = 'mf_tl_res_order_mode';
const TL_RES_ORDER_MANUAL_KEY = 'mf_tl_res_order_manual';

function tlGetResOrderMode() {
  try { return localStorage.getItem(TL_RES_ORDER_MODE_KEY) || 'alpha'; } catch (e) { return 'alpha'; }
}

function _tlApplyResourceOrder(resources) {
  const mode = tlGetResOrderMode();
  const arr = resources.slice();
  if (mode === 'category') {
    // v3.5.0-alpha.172.277 — Categoria = `role` (Color/Conforming/Finishing/...),
    // NON `type` (person_internal/studio/...): il type è quasi sempre lo stesso
    // per tutte le persone e non produceva raggruppamenti utili (bug segnalato
    // da Matteo). role è già combinato con alfabetico come secondo criterio
    // (dentro lo stesso ruolo, ordina per nome) — la combinazione richiesta.
    arr.sort((a, b) => {
      const ta = a.role || a.type || '', tb = b.role || b.type || '';
      if (ta !== tb) return ta.localeCompare(tb, 'it', { sensitivity: 'base' });
      return (a.name || '').localeCompare(b.name || '', 'it', { sensitivity: 'base' });
    });
  } else if (mode === 'manual') {
    let order = [];
    try { order = JSON.parse(localStorage.getItem(TL_RES_ORDER_MANUAL_KEY) || '[]'); } catch (e) {}
    const pos = new Map(order.map((id, i) => [id, i]));
    arr.sort((a, b) => {
      const pa = pos.has(a.id) ? pos.get(a.id) : Infinity;
      const pb = pos.has(b.id) ? pos.get(b.id) : Infinity;
      if (pa !== pb) return pa - pb;
      return (a.name || '').localeCompare(b.name || '', 'it', { sensitivity: 'base' });
    });
  } else {
    // alpha (default)
    arr.sort((a, b) => (a.name || '').localeCompare(b.name || '', 'it', { sensitivity: 'base' }));
  }
  return arr;
}

function tlOpenResOrderModal() {
  const mode = tlGetResOrderMode();
  document.querySelectorAll('#tl-res-order-mode [data-mode]').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.mode === mode);
  });
  document.getElementById('tl-res-order-manual-hint').style.display = (mode === 'manual') ? '' : 'none';
  _tlRenderResOrderList(mode);
  openModal('modal-tl-res-order');
}

function tlResOrderSetMode(mode) {
  document.querySelectorAll('#tl-res-order-mode [data-mode]').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.mode === mode);
  });
  document.getElementById('tl-res-order-manual-hint').style.display = (mode === 'manual') ? '' : 'none';
  _tlRenderResOrderList(mode);
}

let _tlResOrderDragId = null;

// v3.5.0-alpha.172.276 — Fix drag non affidabile (Matteo: "non riesco a
// mettere in ordine conforming 1 insieme al resto"): mancava
// dataTransfer.setData → alcuni browser (Firefox, e Chrome in certi contesti)
// non avviano affatto il drag senza. Aggiunto anche drop "sopra/sotto" in
// base a metà altezza della riga target (prima si poteva SOLO inserire PRIMA
// del target, mai spostare un item in fondo alla lista).
function _tlRenderResOrderList(mode) {
  const list = document.getElementById('tl-res-order-list');
  if (!list) return;
  const resources = _tlApplyResourceOrder((typeof RESOURCES_SEED !== 'undefined' ? RESOURCES_SEED : []).slice());
  // Anteprima ordinata secondo il mode selezionato NEL MODAL (non ancora salvato)
  const preview = resources.slice();
  if (mode === 'alpha') {
    preview.sort((a, b) => (a.name || '').localeCompare(b.name || '', 'it', { sensitivity: 'base' }));
  } else if (mode === 'category') {
    preview.sort((a, b) => {
      const ta = a.role || a.type || '', tb = b.role || b.type || '';
      if (ta !== tb) return ta.localeCompare(tb, 'it', { sensitivity: 'base' });
      return (a.name || '').localeCompare(b.name || '', 'it', { sensitivity: 'base' });
    });
  } // manual: usa l'ordine già persistito/corrente (resources sopra)

  // v3.5.0-alpha.172.278 — Swatch bulk-color per categoria (Matteo: "cambiare
  // i colori nel modal per categoria"). Un colore per ruolo, applicato a
  // tutte le risorse di quel ruolo con un solo click invece che una a una.
  const catColorsBox = document.getElementById('tl-res-order-category-colors');
  if (catColorsBox) {
    if (mode === 'category') {
      const byRole = new Map();
      preview.forEach(r => {
        const role = r.role || r.type || '—';
        if (!byRole.has(role)) byRole.set(role, r.color || '#6272f5');
      });
      catColorsBox.innerHTML = '';
      catColorsBox.style.display = '';
      const title = document.createElement('div');
      title.className = 'text-xs text-muted';
      title.style.marginBottom = '6px';
      title.textContent = 'Colore per categoria (applica a tutte le risorse del ruolo):';
      catColorsBox.appendChild(title);
      const row = document.createElement('div');
      row.style.cssText = 'display:flex; flex-wrap:wrap; gap:10px;';
      byRole.forEach((color, role) => {
        const item = document.createElement('label');
        item.style.cssText = 'display:flex; align-items:center; gap:6px; cursor:pointer;';
        const input = document.createElement('input');
        input.type = 'color';
        input.value = color;
        input.style.cssText = 'width:26px; height:22px; padding:0; border:none; background:none; cursor:pointer;';
        input.addEventListener('change', async () => {
          const targets = preview.filter(r => (r.role || r.type || '—') === role);
          try {
            await Promise.all(targets.map(r => api('PUT', '/resources/api/' + r.id, { color: input.value })));
            targets.forEach(r => { r.color = input.value; });
            _tlRenderResOrderList(mode);
            if (typeof _tlInjectResourceTints === 'function') _tlInjectResourceTints();
            if (typeof toast === 'function') toast(`Colore "${role}" aggiornato su ${targets.length} risorse`, 'success', 2200);
          } catch (e) {
            if (typeof toast === 'function') toast('Errore salvataggio colore categoria', 'error');
          }
        });
        const label = document.createElement('span');
        label.className = 'text-xs';
        label.textContent = role;
        item.appendChild(input);
        item.appendChild(label);
        row.appendChild(item);
      });
      catColorsBox.appendChild(row);
    } else {
      catColorsBox.style.display = 'none';
      catColorsBox.innerHTML = '';
    }
  }

  list.innerHTML = '';
  preview.forEach(r => {
    const li = document.createElement('li');
    li.draggable = (mode === 'manual');
    li.dataset.resId = r.id;
    li.style.cssText = 'display:flex; align-items:center; gap:8px; padding:7px 10px; border:1px solid var(--border); border-radius:6px; margin-bottom:4px; background:var(--bg2);'
      + (mode === 'manual' ? ' cursor:grab;' : ' opacity:0.75;');
    li.innerHTML = (mode === 'manual' ? '<span style="opacity:.5;">⠿</span> ' : '')
      + `<span style="font-weight:600;">${escapeHtml(r.name || '')}</span>`
      + `<span class="text-xs text-muted" style="margin-right:6px;">${escapeHtml(r.role || r.type || '')}</span>`;
    // v3.5.0-alpha.172.276 — Colore per-risorsa inline (Matteo: "vorrei
    // visualizzare le risorse per diversi colori"). Il campo esiste già
    // (Resource.color, usato da _tlInjectResourceTints) ma finora si
    // cambiava solo da /resources; qui è a portata di mano mentre si riordina.
    const colorInput = document.createElement('input');
    colorInput.type = 'color';
    colorInput.value = r.color || '#6272f5';
    colorInput.title = 'Colore risorsa in timeline';
    colorInput.style.cssText = 'width:28px; height:24px; padding:0; border:none; background:none; cursor:pointer; margin-left:auto;';
    colorInput.addEventListener('input', () => { r.color = colorInput.value; });
    colorInput.addEventListener('change', async () => {
      try {
        await api('PUT', '/resources/api/' + r.id, { color: colorInput.value });
        if (typeof _tlInjectResourceTints === 'function') _tlInjectResourceTints();
        if (typeof toast === 'function') toast('Colore risorsa aggiornato', 'success', 1800);
      } catch (e) {
        if (typeof toast === 'function') toast('Errore salvataggio colore', 'error');
      }
    });
    li.appendChild(colorInput);
    if (mode === 'manual') {
      li.addEventListener('dragstart', (e) => {
        _tlResOrderDragId = r.id;
        li.style.opacity = '0.4';
        try {
          e.dataTransfer.effectAllowed = 'move';
          e.dataTransfer.setData('text/plain', String(r.id));
        } catch (_) {}
      });
      li.addEventListener('dragend', () => { li.style.opacity = ''; _tlResOrderDragId = null; });
      li.addEventListener('dragover', (e) => { e.preventDefault(); try { e.dataTransfer.dropEffect = 'move'; } catch(_) {} });
      li.addEventListener('drop', (e) => {
        e.preventDefault();
        if (_tlResOrderDragId == null || _tlResOrderDragId === r.id) return;
        const items = [...list.children];
        const fromEl = items.find(el => Number(el.dataset.resId) === Number(_tlResOrderDragId));
        if (!fromEl) return;
        const rect = li.getBoundingClientRect();
        const dropAfter = (e.clientY - rect.top) > (rect.height / 2);
        if (dropAfter) {
          list.insertBefore(fromEl, li.nextSibling);
        } else {
          list.insertBefore(fromEl, li);
        }
      });
    }
    list.appendChild(li);
  });
}

function tlResOrderSave() {
  const mode = document.querySelector('#tl-res-order-mode [data-mode].active');
  const modeVal = mode ? mode.dataset.mode : 'alpha';
  try { localStorage.setItem(TL_RES_ORDER_MODE_KEY, modeVal); } catch (e) {}
  if (modeVal === 'manual') {
    const ids = [...document.querySelectorAll('#tl-res-order-list [data-res-id]')].map(el => Number(el.dataset.resId));
    try { localStorage.setItem(TL_RES_ORDER_MANUAL_KEY, JSON.stringify(ids)); } catch (e) {}
  }
  closeModal('modal-tl-res-order');
  if (typeof renderTimeline === 'function') renderTimeline(true);
}
window.tlOpenResOrderModal = tlOpenResOrderModal;
window.tlResOrderSetMode = tlResOrderSetMode;
window.tlResOrderSave = tlResOrderSave;

function tlBuildGroups(bookings, rangeStart, rangeEnd) {
  // v3.5.0-alpha.21: dispatch su modalità raggruppamento (Risorsa | Progetto).
  if (window._tlGroupBy === 'project') {
    // v3.5.0-alpha.82 — Inject project tints (analogo a resource tints)
    const pids = Array.from(new Set((bookings || []).map(b => (b.extendedProps || {}).project_id).filter(Boolean)));
    _tlInjectProjectTints(pids);
    return tlBuildProjectGroups(bookings);
  }
  return tlBuildResourceGroups(bookings, rangeStart, rangeEnd);
}

function tlBuildResourceGroups(bookings, rangeStart, rangeEnd) {
  // Filtri: dept e resource limitano cosa mostriamo
  const fp = getFilterParams();
  // v3.5.0-alpha.170 fix — department_id ora può essere CSV (multi-select).
  // Pre-fix Number("1,2,3") = NaN → filtro saltava e mostrava tutto.
  const deptIds = fp.department_id
    ? String(fp.department_id).split(',').map(s => Number(s.trim())).filter(Boolean)
    : [];
  // α.172.300 — il filtro Risorsa è multi (CSV): con Number("3,5") = NaN
  // spariva ogni riga appena si sceglievano due risorse o una vista risorse.
  const resFilter = fp.resource_id
    ? String(fp.resource_id).split(',').map(s => Number(s.trim())).filter(Boolean)
    : [];
  let resources = RESOURCES_SEED.slice();
  if (deptIds.length) resources = resources.filter(r => deptIds.includes(r.dept));
  if (resFilter.length) resources = resources.filter(r => resFilter.includes(r.id));
  // v3.5.0-alpha.84 — Performance: con >100 risorse senza filtro dept/risorsa,
  // auto-filtra solo le risorse con almeno 1 booking nel range visibile (era
  // sempre tutte = 500 row labels = scroll rotto).
  // v3.5.0-alpha.167: limite legato al Light Mode (🪶 toggle in toolbar).
  // Light ON = limite attivo (perf safety). Light OFF = mostra tutte le risorse.
  // Coerente con auto-enable Light al superare TL_LIGHT_AUTO_GROUPS (15).
  const _lightOn = (typeof tlIsLightMode === 'function') ? tlIsLightMode() : false;
  if (!deptIds.length && !resFilter.length && _lightOn && resources.length > 100 && bookings && bookings.length) {
    const bookedIds = new Set();
    for (const b of bookings) {
      const rid = b.extendedProps && b.extendedProps.resource_id;
      if (rid) bookedIds.add(rid);
    }
    const before = resources.length;
    resources = resources.filter(r => bookedIds.has(r.id));
    if (resources.length < before && typeof toast === 'function' && !window._tlAutoFilterToastShown) {
      window._tlAutoFilterToastShown = true;
      toast(
        `🪶 Modalità leggera: mostro solo ${resources.length}/${before} risorse con booking nel periodo. ` +
        `Disattiva Light mode (🪶 in toolbar) per vederle tutte.`,
        'info', 6000
      );
    }
  }

  // v3.5.0-alpha.172.275 — Ordine risorse (alfabetico/categoria/manuale, scelto
  // dal modal 🔀 Ordina risorse). Applicato PRIMA dello split per reparto: dato
  // che `filter` preserva l'ordine relativo, l'ordinamento qui si riflette
  // dentro ciascun bucket reparto sottostante.
  resources = _tlApplyResourceOrder(resources);

  // Raggruppa per dept usato dalle risorse filtrate
  const usedDepts = new Set(resources.map(r => r.dept));
  const groups = [];
  // v3.5.0-alpha.172.277 — Contatore sequenziale usato come `order` per
  // groupOrder:'order' (vedi fix sopra): ogni group (reparto o risorsa)
  // riceve un valore crescente nell'esatto ordine in cui viene pushato qui,
  // che riflette l'ordine scelto (alfabetico/categoria/manuale).
  let _ord = 0;
  // Reparti — v3.4.48: className `tl-dept-{id}` per supportare accent "Per reparto"
  for (const d of DEPARTMENTS_SEED) {
    if (!usedDepts.has(d.id)) continue;
    const children = resources.filter(r => r.dept === d.id).map(r => r.id);
    if (!children.length) continue;
    groups.push({
      id: 'd'+d.id,
      order: _ord++,
      content: '<span style="font-size:17px; font-weight:800; color:#d4daff; letter-spacing:0.3px;">'+escapeHtml(d.name)+'</span>',
      nestedGroups: children,
      treeLevel: 1,
      className: 'tl-dept-' + d.id,
    });
  }
  // Reparto "Senza" per dept=0
  if (usedDepts.has(0)) {
    const children = resources.filter(r => r.dept === 0).map(r => r.id);
    if (children.length) groups.push({id: 'd0', order: _ord++, content: '<i>Senza reparto</i>', nestedGroups: children, treeLevel: 1});
  }
  // Risorse foglia con heatmap se range fornito
  // alpha.35: render `role` sotto il nome (font-size 10.5, muted, italic).
  // Wrap in flex-column per non collidere con vis-inner (flex row+center).
  for (const r of resources) {
    // alpha.41: content come HTMLElement detached, NON stringa HTML. Vis-timeline
    // 7.7.3 strippa class+style dagli HTML annidati passati come stringa
    // (header reparto sopravvive perché è un singolo <span> root). Element
    // detached viene `appendChild`ato as-is, niente sanitization. Diagnosi
    // confermata da DOM dump Matteo: `<div><div>Luca</div><div>Online Editor</div>...`
    // — tutte le class+style sparite. Inline styles + CSS !important non
    // bastavano perché erano spariti prima ancora di applicarsi.
    const cell = document.createElement('div');
    cell.className = 'tl-res-cell';
    cell.style.cssText = 'display:flex; flex-direction:column; align-items:flex-start; width:100%;';

    const nameEl = document.createElement('div');
    nameEl.className = 'tl-res-name';
    // v3.5.0-alpha.98: rimosso color:#ffffff hardcoded inline → eredita
    // .tl-res-name CSS che ora usa var(--text) theme-aware.
    nameEl.style.cssText = 'font-weight:800; font-size:14px; line-height:1.15; letter-spacing:0.2px;';
    nameEl.textContent = r.name;
    cell.appendChild(nameEl);

    // v3.5.0-alpha.172.200 — Sempre 2 righe nella label risorsa. vis-timeline
    // calcola l'altezza del group (incluso il layer BACKGROUND) dal contenuto
    // della label: una label a 1 riga (risorse senza ruolo, es. sale/
    // attrezzature) produce un bg-group più basso → barre festività/ferie più
    // basse di quelle delle persone (2 righe nome+ruolo). Soluzione: subtitle
    // costante — il tipo risorsa quando manca il ruolo, altrimenti uno spazio
    // unificatore. Altezza riga uniforme su tutte le risorse.
    const _SUBT = { studio: 'Sala/struttura', equipment: 'Attrezzatura',
                    software: 'Software', vehicle: 'Veicolo' };
    const roleEl = document.createElement('div');
    roleEl.className = 'tl-res-role';
    // v3.5.0-alpha.98: font 9px era illeggibile → eredita .tl-res-role (11px).
    roleEl.textContent = r.role || _SUBT[r.type] || ' ';
    cell.appendChild(roleEl);

    // v3.5.0-alpha.111.13 — Heatmap COMPLETAMENTE rimossa (Matteo: "togli
    // completamente per ora"). Overlay si sovrapponeva al testo label.
    // alpha.38: className `tl-res-{id}` per applicare il tint colore-risorsa
    // sia su sidebar (label) sia su foreground (riga). CSS iniettato in
    // `<style id="tl-res-tints">` da _tlInjectResourceTints().
    groups.push({id: r.id, order: _ord++, content: cell, treeLevel: 2, className: 'tl-res-' + r.id});
  }
  // v3.5.0-alpha.168 — Badge diagnostico in toolbar (Bug 1: "33/40")
  try {
    const counter = document.getElementById('tl-res-counter');
    if (counter) {
      const total = (RESOURCES_SEED || []).length;
      const shown = resources.length;
      if (shown === total) {
        counter.textContent = `${total} risorse`;
        counter.style.background = 'var(--bg3)';
      } else {
        counter.textContent = `${shown}/${total} risorse (filtrate)`;
        counter.style.background = 'rgba(98, 114, 245, 0.15)';
      }
    }
  } catch(_) {}
  return groups;
}

// v3.5.0-alpha.21: vista alternativa "Per progetto" (groups=Project, leaves=Job).
// Costruita dai bookings caricati (project_id + job_id in extendedProps).
// v3.5.0-alpha.172.279 — Chiave lavorazione condivisa tra tlBuildProjectGroups
// e tlRemapItemsForProjectMode: DEVE restare identica nei due punti, altrimenti
// gli item puntano a un group id che non esiste (item invisibili, silenzioso).
// Preferisce la JCL (Color/Conforming/QC...) quando il booking è agganciato;
// altrimenti usa l'Evt_Label originale (Booking.notes) come pseudo-lavorazione
// così anche le attività non linkate a una JCL restano raggruppate per tipo
// invece di finire tutte mischiate.
function _tlNotesLabel(p) {
  // v3.5.0-alpha.172.279 — Booking.notes = "LABEL\n{remark libero}" (fix
  // scripts/fix_booking_notes_label.py): la prima riga è l'attività pulita
  // (Color/Conforming/QC/DCP/...), il resto è testo libero da NON usare per
  // raggruppare (altrimenti un remark-email diverso per ogni booking esplode
  // in decine di gruppi quasi-unici — bug segnalato da Matteo).
  return (p.notes || '').split('\n')[0].trim();
}
function _tlLavorazioneKey(p) {
  if (p.job_cost_line_id) return 'jcl' + p.job_cost_line_id;
  const lbl = _tlNotesLabel(p);
  return 'lbl:' + (lbl || 'none');
}
function _tlLavorazioneLabel(p) {
  if (p.job_cost_line_id) return p.cost_line_description || 'Lavorazione';
  return _tlNotesLabel(p) || 'Senza lavorazione';
}

// v3.5.0-alpha.172.281 — Filtro client-side per tipo lavorazione (Color/
// Conforming/QC/...). Match per substring sulla label normalizzata
// (JCL description se agganciata, altrimenti prima riga di Booking.notes —
// vedi _tlLavorazioneLabel). Nessun round-trip server: i dati sono già
// scaricati, il "tipo" non è una tabella DB ma testo derivato.
function tlFilterItemsByLavorazione(items, bookings) {
  const selected = tlSelectedLavorazioni();
  if (!selected.length) return items;
  const aToLabel = new Map();
  for (const b of bookings) {
    const p = b.extendedProps || {};
    if (b.assignment_id) aToLabel.set(b.assignment_id, _tlLavorazioneLabel(p));
  }
  return items.filter(it => {
    if (!it.assignment_id) return true; // milestone/altri item non-booking sempre visibili
    return tlLavorazioneMatches(aToLabel.get(it.assignment_id) || '', selected);
  });
}

// α.172.299 — Categorie del filtro "Tipo lavorazione". Prima il match era la
// sottostringa del valore dell'<option>: sulla copia del DB reale il 14%
// delle assegnazioni (332/2361) non entrava in nessuna categoria — "QC" non
// contiene "quality check", "dnx"/"H264"/"IMF" sono export, "Download" non
// contiene "upload", "KDM" va col DCP. Ora ogni categoria ha i suoi termini,
// cercati a inizio parola (così "qc" non scatta dentro un'altra parola e
// "conform" prende "Conforming"), e "altro" raccoglie quello che resta.
const TL_LAVORAZIONE_TERMS = {
  'color':           ['color', 'grading', 'trimpass'],
  'conform':         ['conform'],
  'finishing':       ['finishing'],
  'quality check':   ['quality check', 'qc'],
  'data management': ['data management'],
  'dcp':             ['dcp', 'kdm', 'dkdm'],
  'vfx':             ['vfx'],
  'export':          ['export', 'dnx', 'h264', 'h.264', 'mp4', 'prores', 'imf', 'mxf'],
  'upload':          ['upload', 'download', 'mediashuttle', 'aspera', 'wetransfer'],
  'proiezione':      ['proiezion'],
  'editing':         ['editing', 'avid', 'montaggio'],
  'mix':             ['mix', 'sound', 'audio'],
  'dailies':         ['dailies'],
  'delivery':        ['delivery', 'consegna'],
};

function tlSelectedLavorazioni() {
  const sel = document.getElementById('f-lavorazione');
  return sel ? Array.from(sel.selectedOptions).map(o => o.value.toLowerCase()) : [];
}

function _tlLavTermHit(lbl, term) {
  let i = lbl.indexOf(term);
  while (i >= 0) {
    if (i === 0 || !/[a-z0-9]/.test(lbl[i - 1])) return true;
    i = lbl.indexOf(term, i + 1);
  }
  return false;
}

function tlLavorazioneCategories(label) {
  const lbl = String(label || '').toLowerCase();
  return Object.keys(TL_LAVORAZIONE_TERMS)
    .filter(cat => TL_LAVORAZIONE_TERMS[cat].some(t => _tlLavTermHit(lbl, t)));
}

function tlLavorazioneMatches(label, selected) {
  if (!selected || !selected.length) return true;
  const cats = tlLavorazioneCategories(label);
  if (!cats.length) return selected.includes('altro');
  return selected.some(s => cats.includes(s));
}

function tlBuildProjectGroups(bookings) {
  if (!bookings || !bookings.length) return [];
  // Mappa project_id → {title, code}; job_id → {project_id, code, title}
  const projects = new Map();
  const jobs = new Map();
  for (const b of bookings) {
    const p = b.extendedProps || {};
    const pid = p.project_id;
    const jid = p.job_id;
    if (!pid || !jid) continue;
    if (!projects.has(pid)) {
      projects.set(pid, {title: p.project_title || `Progetto #${pid}`, code: p.project_code});
    }
    if (!jobs.has(jid)) {
      jobs.set(jid, {project_id: pid, code: p.job_code, title: p.job_title || `Job #${jid}`});
    }
  }
  if (!projects.size) return [];
  // v3.5.0-alpha.172.280 — REVERT del nesting Job→Lavorazione (α.172.279):
  // Matteo l'ha provato e le sotto-righe si sovrapponevano visivamente,
  // troppo dispersivo con molte lavorazioni per job. Torna FLAT (1 riga per
  // job, pattern α.172.84), la lavorazione ora si distingue per COLORE della
  // barra booking (vedi tlRemapItemsForProjectMode) invece che per riga.
  const groups = [];
  // v3.5.0-alpha.172.277 — `order` esplicito richiesto da groupOrder:'order'
  // (vedi fix resource mode sopra): senza, vis-timeline tratterebbe tutti i
  // group come equal-order = ordine instabile.
  let _ord = 0;
  for (const [jid, info] of jobs) {
    const proj = projects.get(info.project_id);
    const projHeader = proj
      ? `<b>${escapeHtml(proj.title)}</b>${proj.code ? ` <span style="opacity:.55; font-size:10px;">[${escapeHtml(proj.code)}]</span>` : ''} <span style="opacity:.5;">·</span> `
      : '';
    groups.push({
      id: 'j' + jid,
      order: _ord++,
      content: `${projHeader}${info.code ? `<span class="mono text-xs text-muted">${escapeHtml(info.code)}</span> ` : ''}${escapeHtml(info.title)}`,
      className: 'tl-project-' + info.project_id,
    });
  }
  return groups;
}

// v3.5.0-alpha.82 — Tints per project mode (analogo a _tlInjectResourceTints).
// Color deterministic da project code/id via _tlHashColor.
function _tlInjectProjectTints(projectIds) {
  const old = document.getElementById('tl-proj-tints');
  if (old) old.remove();
  if (!projectIds || !projectIds.length) return;
  let preset = 'auto';
  try { preset = localStorage.getItem('mf_tl_res_label_style') || 'auto'; } catch(e) {}
  const PROJECTS = (typeof PROJECTS_SEED !== 'undefined') ? PROJECTS_SEED : [];
  const rules = projectIds.map(pid => {
    const proj = PROJECTS.find(x => x.id === pid);
    const key = (proj && proj.code) || ('p' + pid);
    const c = _tlHashColor(key);
    const cls = 'tl-project-' + pid;
    if (preset === 'plain') return '';
    if (preset === 'text') return `
      .vis-labelset .vis-label.${cls} { color: ${c} !important; font-weight: 600 !important; border-left: 2px solid ${c}; }
      .vis-labelset .vis-label.${cls} .vis-inner { color: ${c} !important; }`;
    if (preset === 'solid') {
      const fg = _tlContrastTextOn(c);
      return `
      .vis-labelset .vis-label.${cls} { background: ${c} !important; color: ${fg} !important; font-weight: 600 !important; border-left: 3px solid ${c}; }
      .vis-labelset .vis-label.${cls} .vis-inner { color: ${fg} !important; }
      .vis-foreground .vis-group.${cls} { background: ${_hexToRgba(c, 0.045)} !important; }`;
    }
    if (preset === 'outline') return `
      .vis-labelset .vis-label.${cls} { background: transparent !important; color: ${c} !important; font-weight: 700 !important; border-left: 5px solid ${c}; }
      .vis-labelset .vis-label.${cls} .vis-inner { color: ${c} !important; }
      .vis-foreground .vis-group.${cls} { background: ${_hexToRgba(c, 0.03)} !important; }`;
    // auto: tint sottile
    return `
      .vis-labelset .vis-label.${cls}:not(.vis-nesting-group) {
        background: ${_hexToRgba(c, 0.07)} !important;
        border-left: 3px solid ${_hexToRgba(c, 0.55)};
      }
      .vis-foreground .vis-group.${cls} { background: ${_hexToRgba(c, 0.045)} !important; }`;
  }).join('\n');
  const style = document.createElement('style');
  style.id = 'tl-proj-tints';
  style.textContent = rules;
  document.head.appendChild(style);
}

// v3.5.0-alpha.21: re-mappa group degli items per la modalità progetto.
// Va chiamata DOPO tlBookingToItem (che assegna group=resource_id).
function tlRemapItemsForProjectMode(items, bookings) {
  // v3.5.0-alpha.172.280 — Flat (1 riga per job, vedi revert in
  // tlBuildProjectGroups): la lavorazione ora si distingue per COLORE della
  // barra + etichetta nel content, non per sotto-riga separata (era troppo
  // dispersivo con molte lavorazioni — feedback Matteo).
  const aToInfo = new Map();
  for (const b of bookings) {
    const p = b.extendedProps || {};
    if (b.assignment_id && p.job_id) {
      aToInfo.set(b.assignment_id, { jid: p.job_id, lavLabel: _tlLavorazioneLabel(p) });
    }
  }
  return items.map(it => {
    if (!it.assignment_id) return it;
    const info = aToInfo.get(it.assignment_id);
    if (!info) return null;  // booking senza job → escluso dalla vista progetto
    // v3.5.0-alpha.172.280 — il colore item è nello `style` inline (baked in
    // tlBookingToItem come 'background-color:X; border-color:X;'), non in
    // `.color` (campo non usato dal rendering vis-timeline): va sovrascritto
    // qui, non solo settato come proprietà, altrimenti resta il colore
    // originale (per stato/risorsa) e la lavorazione non si vede.
    const color = (typeof _tlHashColor === 'function') ? _tlHashColor(info.lavLabel) : '#6272f5';
    const lavTag = `<span style="opacity:.8; font-size:9.5px; margin-right:3px;">[${escapeHtml(info.lavLabel)}]</span>`;
    return {
      ...it, group: 'j' + info.jid,
      style: 'background-color:' + color + '; border-color:' + color + ';',
      content: lavTag + (it.content || ''),
    };
  }).filter(Boolean);
}

function tlBookingToItem(b) {
  // Multi-resource v3.4.16: backend ritorna 1 item per assignment.
  // b.id = 'a{assignment_id}', b.assignment_id e b.booking_id presenti.
  const p = b.extendedProps || {};
  const isInternal = p.kind && p.kind.startsWith('internal_');
  // v3.5.0-alpha.82 — Color by mode (status/client/project/department)
  const color = (typeof tlResolveItemColor === 'function')
    ? tlResolveItemColor(b)
    : (b.color || '#6272f5');
  const groupSize = p.group_size || 1;
  const groupBadge = groupSize > 1 ? ` <span style="background:rgba(0,0,0,.35); padding:0 4px; border-radius:3px; font-size:10px;">${p.group_position}/${groupSize}</span>` : '';
  // v3.5.0-alpha.66.5: stato unificato `state` (5 valori esclusivi + cancelled).
  // Sostituisce le 2 icone separate (status + execution_status) di α.66.4.
  // Fonte canonica: extendedProps.state. Fallback derivazione legacy se assente.
  let state = p.state;
  if (!state) {
    if (p.status === 'cancelled') state = 'cancelled';
    else if (p.status === 'tentative') state = 'tentative';
    else if (p.execution_status === 'in_progress') state = 'in_progress';
    else if (p.execution_status === 'done') state = 'done';
    else if (p.execution_status === 'not_done') state = 'not_done';
    else state = 'confirmed';
  }
  const isTentative = (state === 'tentative');  // back-compat tooltip
  // 1 icona inline (all'inizio del content per evitare clipping su item stretti)
  const STATE_ICON = {
    tentative:   '<span class="tl-state-icon tl-state-tentative" title="Tentative — da confermare">⏳</span> ',
    confirmed:   '<span class="tl-state-icon tl-state-confirmed" title="Confermato">✓</span> ',
    in_progress: '<span class="tl-state-icon tl-state-in_progress" title="In lavorazione">▶</span> ',
    done:        '<span class="tl-state-icon tl-state-done" title="Fatto">✅</span> ',
    not_done:    '<span class="tl-state-icon tl-state-not_done" title="Non fatto">✗</span> ',
    cancelled:   '',  // cancelled non dovrebbe finire qui (filtro list_bookings)
  };
  const stateIcon = STATE_ICON[state] || '';
  // Classi CSS: riusa quelle esistenti. tentative → tl-tentative; in_progress
  // /done/not_done → tl-exec-* esistenti (CSS inv ariato). state diventa
  // l'unica fonte ma le classi CSS restano le stesse per minimizzare diff.
  let classes = '';
  if (state === 'in_progress') classes += 'tl-exec-in_progress ';
  else if (state === 'done')    classes += 'tl-exec-done ';
  else if (state === 'not_done') classes += 'tl-exec-not_done ';
  else                          classes += 'tl-exec-planned ';  // include tentative+confirmed
  if (isInternal) classes += 'kind-internal ';
  if (isTentative) classes += 'tl-tentative ';
  // v3.5.0-alpha.32: badge persistente cross-department. Backend espone
  // `cross_department: true` quando il reparto del task (price_item) e quello
  // della risorsa sono entrambi noti e diversi. Mostra bordo amber + ⚠ così
  // il mismatch è visibile anche post-drop, non solo al momento del move.
  if (p.cross_department) classes += 'tl-cross-dept ';
  // v3.5.0-alpha.59: lock visivo se l'assignment ricade in periodo già fatturato.
  // Backend espone `slice_lock: { period_start, period_end, invoice_number }`
  // su /planning/api/bookings. Bordo viola + 🔒 nel content.
  if (p.slice_lock) classes += 'tl-slice-locked ';
  // v3.5.0-alpha.22: tooltip esteso con durata booking + ore lavorazione totali.
  // v3.5.0-alpha.24: aggiunti orari di inizio/fine espliciti (Matteo).
  const _ms = new Date(b.end) - new Date(b.start);
  const _h = _ms > 0 ? _ms / 3600000 : 0;
  const _hLab = _h >= 24 ? `${Math.floor(_h/24)}g ${(_h%24).toFixed(1)}h` : `${_h.toFixed(1)}h`;
  const _fmtDt = (iso) => new Date(iso).toLocaleString('it-IT', {weekday:'short', day:'numeric', month:'short', hour:'2-digit', minute:'2-digit'});
  const _sLab = _fmtDt(b.start);
  const _eLab = _fmtDt(b.end);
  const jobTotalH = (p.job_total_hours != null) ? p.job_total_hours : null;
  const jobDoneH  = (p.job_done_hours  != null) ? p.job_done_hours  : null;
  let jobDurLine = '';
  if (jobTotalH != null) {
    const doneStr = jobDoneH != null ? `${jobDoneH}h fatte / ` : '';
    jobDurLine = `\n📊 Lavorazione: ${doneStr}${jobTotalH}h pianificate`;
  }
  const prioIcon = {high:'🔴', normal:'🟡', low:'🟢'}[p.priority] || '';
  const prioLab = prioIcon ? ` · ${prioIcon} ${p.priority}` : '';
  // v3.5.0-alpha.32: tooltip include il mismatch reparto, se presente.
  let crossDeptLine = '';
  if (p.cross_department) {
    const taskDept = (DEPARTMENTS_SEED || []).find(d => d.id === p.cost_line_department_id);
    const taskDeptName = taskDept ? taskDept.name : '?';
    const res = (RESOURCES_SEED || []).find(r => r.id === p.resource_id);
    const resDept = res ? (DEPARTMENTS_SEED || []).find(d => d.id === res.dept) : null;
    const resDeptName = resDept ? resDept.name : '?';
    crossDeptLine = `\n⚠ Reparto risorsa (${resDeptName}) ≠ reparto task (${taskDeptName})`;
  }
  // v3.5.0-alpha.59: tooltip e icona lock se in periodo fatturato.
  let sliceLockLine = '';
  let sliceLockIcon = '';
  if (p.slice_lock) {
    const inv = p.slice_lock.invoice_number ? ` (fattura ${p.slice_lock.invoice_number})` : '';
    sliceLockLine = `\n🔒 Fatturato in periodo ${p.slice_lock.period_start} → ${p.slice_lock.period_end}${inv}`;
    sliceLockIcon = ' <span class="tl-slice-icon" title="Fatturato">🔒</span>';
  }
  // v3.5.0-alpha.83 — Tooltip custom HTML (vedi tlTooltipShow), no title native.
  return {
    id: b.id,
    assignment_id: b.assignment_id,
    booking_id: b.booking_id,
    group: p.resource_id,
    content: stateIcon + escapeHtml(b.title || '') + groupBadge + sliceLockIcon,
    start: b.start,
    end: b.end,
    style: 'background-color:'+color+'; border-color:'+color+';',
    className: classes.trim(),
  };
}

// v3.5.0-alpha.172.21 — Helper refresh incrementale timeline.
// Pre-α.172.21 ogni mutator chiamava `renderTimeline(true)` → destroy/recreate
// vis-timeline + reload completo bookings + background items + heatmap. Costo
// 200-800ms con 100+ booking. Sostituito con patch granulari su `itemsDS`.
//
// Refresh totale resta usato per: cambio filtri sidebar, zoom, modalità.
//
// Limite: gli helper toccano SOLO itemsDS (vis DataSet). Background items
// (ferie/festivi/timbrature) NON sono aggiornati — restano validi finché
// filtri/zoom non cambiano (re-render manuale lo aggiorna).

// Refresh 1 o N booking: re-fetch dal server e patch in itemsDS.
// v3.5.0-alpha.172.78 (Bundle A4) — usa window._tlItemsDS invece di itemsDS
// (closure local di renderTimeline). Pre-fix: ReferenceError quando chiamato
// fuori scope (modal edit, drawer AI applied hook).
async function tlIncrementalRefresh(bookingIds) {
  const itemsDS = window._tlItemsDS;
  if (!itemsDS || !window._tlInstance) return false;
  const ids = (Array.isArray(bookingIds) ? bookingIds : [bookingIds])
              .filter(x => x != null).map(x => parseInt(x, 10));
  if (!ids.length) return true;
  let flats = [];
  try {
    flats = await api('GET', `/planning/api/bookings?booking_id=${ids.join(',')}`);
  } catch(e) {
    console.warn('tlIncrementalRefresh fetch failed:', e);
    return false;
  }
  if (!Array.isArray(flats)) return false;
  const newItems = flats.map(b => tlBookingToItem(b)).filter(Boolean);
  // Re-map per modalità progetto se attiva
  const groupBy = (typeof tlGroupBy === 'string') ? tlGroupBy : (window._tlGroupBy || 'resource');
  let toInsert = newItems;
  if (groupBy === 'project' && typeof tlRemapItemsForProjectMode === 'function') {
    toInsert = tlRemapItemsForProjectMode(newItems, flats);
  }
  const idsSet = new Set(ids);
  const existing = itemsDS.get({filter: it => it.booking_id && idsSet.has(it.booking_id)});
  const newIdSet = new Set(toInsert.map(it => it.id));
  const toRemove = existing.filter(it => !newIdSet.has(it.id)).map(it => it.id);
  if (toRemove.length) itemsDS.remove(toRemove);
  if (toInsert.length) itemsDS.update(toInsert);  // DataSet.update inserts if missing
  // Aggiorna cache window._tlBookings (usata da tlbOpenEdit)
  if (Array.isArray(window._tlBookings)) {
    const wb = window._tlBookings;
    const flatIds = new Set(flats.map(f => f.id));
    const filtered = wb.filter(b => !idsSet.has(b.booking_id) || flatIds.has(b.id));
    for (const f of flats) {
      const idx = filtered.findIndex(b => b.id === f.id);
      if (idx >= 0) filtered[idx] = f;
      else filtered.push(f);
    }
    window._tlBookings = filtered;
  }
  return true;
}

// Remove tutti gli items per N booking_id (cascade visivo).
function tlIncrementalRemove(bookingIds) {
  const itemsDS = window._tlItemsDS;
  if (!itemsDS) return false;
  const ids = Array.isArray(bookingIds) ? bookingIds : [bookingIds];
  const idsSet = new Set(ids.filter(x => x != null).map(x => parseInt(x, 10)));
  if (!idsSet.size) return true;
  const toRemove = itemsDS.get({filter: it => it.booking_id && idsSet.has(it.booking_id)});
  if (toRemove.length) itemsDS.remove(toRemove.map(it => it.id));
  if (Array.isArray(window._tlBookings)) {
    window._tlBookings = window._tlBookings.filter(b => !idsSet.has(b.booking_id));
  }
  return true;
}

// Remove specifici assignment (granulare).
function tlIncrementalRemoveAssignments(assignmentIds) {
  const itemsDS = window._tlItemsDS;
  if (!itemsDS) return false;
  const ids = Array.isArray(assignmentIds) ? assignmentIds : [assignmentIds];
  const idsSet = new Set(ids.filter(x => x != null).map(x => parseInt(x, 10)));
  if (!idsSet.size) return true;
  const toRemove = itemsDS.get({filter: it => it.assignment_id && idsSet.has(it.assignment_id)});
  if (toRemove.length) itemsDS.remove(toRemove.map(it => it.id));
  if (Array.isArray(window._tlBookings)) {
    window._tlBookings = window._tlBookings.filter(b => !idsSet.has(b.assignment_id));
  }
  return true;
}

// v3.5.0-alpha.172.79 (Bundle C1) — Auto-refresh timeline dopo Apply AI.
// Listener globale per evento `mf:ai-action-applied` (dispatchato da
// copilot.js dopo Apply). Mappa l'action_type al refresh granulare giusto:
// patch (refresh booking_id) vs remove (incremental remove) vs full rebuild.
// Senza questo, l'utente vedeva il toast "Azione applicata" ma la timeline
// restava ferma allo stato pre-applicazione → confusione + dover ricaricare
// pagina a mano.
(function () {
  function _collectBookingIds(action_type, result) {
    if (!result) return { refresh: [], remove: [] };
    const refresh = []; const remove = [];
    // Singoli
    if (typeof result.booking_id === 'number') {
      if (action_type === 'propose_delete_booking') remove.push(result.booking_id);
      else refresh.push(result.booking_id);
    }
    // Ricorrenti: result.created[] = [{booking_id, ...}]
    if (Array.isArray(result.created)) {
      result.created.forEach(c => { if (c && typeof c.booking_id === 'number') refresh.push(c.booking_id); });
    }
    // Bulk status change: result.changed[] = [{booking_id, ...}]
    if (Array.isArray(result.changed)) {
      result.changed.forEach(c => { if (c && typeof c.booking_id === 'number') refresh.push(c.booking_id); });
    }
    // Bulk move: result.moved[] = [{booking_id, ...}]
    if (Array.isArray(result.moved)) {
      result.moved.forEach(c => { if (c && typeof c.booking_id === 'number') refresh.push(c.booking_id); });
    }
    // Bulk split: result.split[] = [{booking_id, ...}]
    if (Array.isArray(result.split)) {
      result.split.forEach(c => { if (c && typeof c.booking_id === 'number') refresh.push(c.booking_id); });
    }
    // Bulk delete: result.cancelled[] = [{booking_id, ...}]
    if (Array.isArray(result.cancelled)) {
      result.cancelled.forEach(c => { if (c && typeof c.booking_id === 'number') remove.push(c.booking_id); });
    }
    return { refresh, remove };
  }

  document.addEventListener('mf:ai-action-applied', async (ev) => {
    try {
      // v3.5.0-alpha.172.140 — Pagina con refresh in-place (timeline
      // incrementale): reclama la responsabilità così copilot.js NON fa il
      // reload globale (drawer resta aperto). Sincrono, prima di await.
      if (ev.detail) ev.detail.handled = true;
      // Solo se siamo sulla pagina planning (host esiste + timeline montata).
      if (!document.getElementById('tl-host') || !window._tlInstance) return;
      const detail = ev && ev.detail || {};
      const at = detail.actionType || '';
      // Skip action_type non legati a planning (evita refresh inutili)
      const isPlanning = /^propose_(booking|recurring_bookings|move_booking|resize_booking|split_booking|delete_booking|bulk_move|bulk_split_booking|bulk_delete_booking|bulk_booking_status_change)$/.test(at);
      if (!isPlanning) return;
      const { refresh, remove } = _collectBookingIds(at, detail.result);
      if (remove.length && typeof tlIncrementalRemove === 'function') {
        tlIncrementalRemove(remove);
      }
      if (refresh.length && typeof tlIncrementalRefresh === 'function') {
        await tlIncrementalRefresh(refresh);
      }
      // Fallback: nessun id estratto + azione plausibile → rebuild totale
      if (!refresh.length && !remove.length && typeof renderTimeline === 'function') {
        try { await renderTimeline(); } catch(_) {}
      }
    } catch (e) {
      console.warn('Auto-refresh AI applied failed:', e);
    }
  });
})();

// Finestra parte SEMPRE dall'anchor (oggi di default) e si estende in avanti.
function tlWindowFor(zoom, anchor) {
  const a = anchor ? new Date(anchor) : new Date();
  a.setHours(0,0,0,0);
  const days = {day:1, week:7, month:30, quarter:90}[zoom] || 7;
  const start = new Date(a);
  const end = new Date(a); end.setDate(end.getDate() + days);
  return {start, end};
}

function isoWeekNum(d) {
  const x = new Date(Date.UTC(d.getFullYear(), d.getMonth(), d.getDate()));
  const dayNum = x.getUTCDay() || 7;
  x.setUTCDate(x.getUTCDate() + 4 - dayNum);
  const yearStart = new Date(Date.UTC(x.getUTCFullYear(), 0, 1));
  return Math.ceil(((x - yearStart) / 86400000 + 1) / 7);
}

function tlUpdateRangeLabel() {
  if (!tlInstance) return;
  const win = tlInstance.getWindow();
  const start = new Date(win.start), end = new Date(win.end);
  const fmt = d => d.toLocaleDateString('it-IT', {day:'numeric', month:'short', year:'numeric'});
  { const _rng = fmt(start) + ' → ' + fmt(end); const _el = document.getElementById('tl-range'); _el.textContent = _rng; _el.title = _rng; }
  // Label settimana/mese sopra
  const mid = new Date((start.getTime() + end.getTime()) / 2);
  const weekN = isoWeekNum(mid);
  const monthY = mid.toLocaleDateString('it-IT', {month:'long', year:'numeric'});
  document.getElementById('tl-week-label').textContent = `Settimana ${weekN} — ${monthY.charAt(0).toUpperCase() + monthY.slice(1)}`;
}

function tlMove(dir) {
  if (!tlInstance) return;
  if (dir === 0) {
    const w = tlWindowFor(tlZoom, new Date());
    tlInstance.setWindow(w.start, w.end);
  } else {
    const win = tlInstance.getWindow();
    const span = new Date(win.end) - new Date(win.start);
    const ns = new Date(new Date(win.start).getTime() + dir * span);
    const ne = new Date(new Date(win.end).getTime() + dir * span);
    tlInstance.setWindow(ns, ne);
  }
  tlUpdateRangeLabel();
}

function tlGoTo() {
  if (!tlInstance) return;
  const v = document.getElementById('tl-goto-date').value;
  if (!v) return;
  const w = tlWindowFor(tlZoom, new Date(v + 'T00:00:00'));
  tlInstance.setWindow(w.start, w.end);
  tlUpdateRangeLabel();
}

// Track Alt key globalmente per drag = copy
window._tlAltDown = false;
window.addEventListener('keydown', e => { if (e.key === 'Alt') window._tlAltDown = true; });
window.addEventListener('keyup', e => { if (e.key === 'Alt') window._tlAltDown = false; });
window.addEventListener('blur', () => { window._tlAltDown = false; });

// (Shift+drag rimosso in v3.4.15.6 per instabilità. Use right-click "Nuovo qui" o doppio-click su vuoto.)

// E4 v3.4.18: clipboard interno per bulk copy/paste
window._tlClipboard = []; // array di booking duplicabili (snapshot di items + bookings refs)

// E4 v3.4.18: keyboard shortcuts su timeline (attivi solo se vista timeline è la attiva)
// v3.5.0-alpha.172.81 (Bundle F5): capture phase per intercettare PRIMA di
// vis-timeline 7.x (alcuni canvas stoppavano propagation di Ctrl+Z/V).
// v3.5.0-alpha.172.295 — attivo su qualunque vista registrata in PlanningView
// (vis e canvas): selezione e dati passano dall'adattatore.
window.addEventListener('keydown', async (e) => {
  const pv = PlanningView.active();
  if (!pv) return;
  if (pv.id === 'timeline' && !window._tlInstance) return;
  // Ignora se focus è su un input/textarea/select
  const ae = document.activeElement;
  if (ae && /^(INPUT|TEXTAREA|SELECT)$/.test(ae.tagName)) return;
  // Con un modal aperto le scorciatoie appartengono al modal.
  if (document.querySelector('.modal-overlay.open')) return;
  // Menu contestuale aperto: Esc chiude il menu, non deve azzerare la selezione.
  if (document.querySelector('.tl-ctx-menu')) return;
  const selAids = pv.getSelection();
  // Forma 'aN' per i rami storici della vista vis.
  const selBookings = selAids.map(id => 'a' + id);

  // Ctrl+Z = undo, Ctrl+Shift+Z / Ctrl+Y = redo
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'z' && !e.shiftKey) {
    e.preventDefault();
    tlPerformUndo();
    return;
  }
  if ((e.ctrlKey || e.metaKey) && (
      (e.key.toLowerCase() === 'z' && e.shiftKey) ||
      e.key.toLowerCase() === 'y'
  )) {
    e.preventDefault();
    tlPerformRedo();
    return;
  }
  // Ctrl+C = copia selezione
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'c' && selBookings.length) {
    e.preventDefault();
    // Record pieni (forma /api/bookings): la canvas li chiede al server solo
    // qui, la vista vis li ha già in cache. Ordine per start: il primo è
    // l'ancora del paste-mode.
    const full = await pv.getFullBookings(selAids);
    full.sort((a, b) => new Date(a.start) - new Date(b.start));
    window._tlClipboard = full;
    toast(`Copiati ${window._tlClipboard.length} booking. Ctrl+V per incollare.`, 'info', 3000);
    return;
  }
  // Ctrl+V = incolla immediato al giorno successivo (v3.5.0-alpha.66).
  // Ctrl+Shift+V = paste-mode interattivo (comportamento legacy: click sulla
  // timeline per scegliere il punto di atterraggio).
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'v' && (window._tlClipboard||[]).length) {
    e.preventDefault();
    if (e.shiftKey) {
      await tlBulkPaste();
    } else {
      await tlInstantPaste(window._tlClipboard, /*dayOffset=*/1);
    }
    return;
  }
  // Delete = bulk delete
  if (e.key === 'Delete' && selBookings.length) {
    e.preventDefault();
    // Canvas: una sola call atomica (stesso percorso del bottone 🗑).
    if (pv.id === 'canvas') { await tlBulkDeleteSelection(); return; }
    if (!confirm(`Eliminare ${selBookings.length} assegnazion${selBookings.length === 1 ? 'e' : 'i'}?`)) return;
    let ok = 0, fail = 0;
    for (const id of selBookings) {
      const aid = id.startsWith('a') ? id.substring(1) : id;
      try {
        await api('DELETE', `/planning/api/booking-assignments/${aid}`);
        ok++;
      } catch(_) { fail++; }
    }
    toast(`${ok} eliminat${ok === 1 ? 'a' : 'e'}${fail ? `, ${fail} errori` : ''}`, fail ? 'warning' : 'success');
    pv.setSelection([]);
    PlanningView.refresh();
    return;
  }
  // Canvas: nudge ±15min su TUTTA la selezione, una sola multi-move atomica.
  if (pv.id === 'canvas' && selAids.length && (e.key === 'ArrowLeft' || e.key === 'ArrowRight')) {
    e.preventDefault();
    if (typeof pcNudgeSelection === 'function') await pcNudgeSelection(e.key === 'ArrowRight' ? 15 : -15);
    return;
  }
  // Frecce: nudge ±15min su selezione (solo su 1 item per ora — multi-nudge complesso)
  if (pv.id === 'timeline' && selBookings.length === 1 && (e.key === 'ArrowLeft' || e.key === 'ArrowRight')) {
    e.preventDefault();
    const id = selBookings[0];
    const aid = id.startsWith('a') ? id.substring(1) : id;
    const bookings = window._tlBookings || [];
    const b = bookings.find(x => x.id === id);
    if (!b) return;
    const delta = (e.key === 'ArrowRight' ? 15 : -15) * 60000;
    const ns = new Date(new Date(b.start).getTime() + delta);
    const ne = new Date(new Date(b.end).getTime() + delta);
    const fd = new FormData();
    fd.append('start_datetime', _toLocalDtInput(ns));
    fd.append('end_datetime', _toLocalDtInput(ne));
    try {
      await api('PUT', `/planning/api/booking-assignments/${aid}`, fd);
      tlPushUndo({type:'update_assignment', assignment_id: aid,
        prev:{start:b.start, end:b.end, resource_id:b.extendedProps.resource_id}}, 'Nudge ±15min');
      renderTimeline(true);
    } catch(err) { toast(err.message || 'Errore', 'error'); }
    return;
  }
  // Esc = cancel selezione
  if (e.key === 'Escape') {
    if (selBookings.length && !window._tlPasteMode) {
      pv.setSelection([]);
      e.preventDefault();
    }
  }
}, true);  // capture phase per intercettare prima di vis-timeline canvas

// v3.4.32.2: Ctrl+Shift+V → entra in "paste mode": prossimo click su area
// vuota della timeline incolla il clipboard a quella posizione (primo
// elemento al click, gli altri shiftati di pari offset). Esc esce dalla mode.
async function tlBulkPaste() {
  if (!(window._tlClipboard || []).length) return;
  tlEnterPasteMode();
}

// v3.5.0-alpha.66 — Incolla immediato (Ctrl+V default): replica i booking
// del clipboard sulla stessa risorsa, stesso orario, +`dayOffset` giorni.
// Se conflict orario sul +1, prova +2..+7. Se tutti i giorni nel range hanno
// conflict, fallisce per quel booking (skip). Best-effort: scopo è "replica
// turno giorno dopo" senza dover scegliere il punto. Per scelte fini → Ctrl+Shift+V.
async function tlInstantPaste(items, dayOffset) {
  items = items || window._tlClipboard || [];
  if (!items.length) return;
  if (dayOffset == null) dayOffset = 1;

  let ok = 0, fail = 0, blocked = 0, shifted = 0;
  const createdIds = [];
  const MAX_RETRY_DAYS = 7;

  for (const it of items) {
    const p = it.extendedProps || {};
    let placed = false;
    for (let off = dayOffset; off <= dayOffset + MAX_RETRY_DAYS - 1; off++) {
      const newStart = new Date(new Date(it.start).getTime() + off * 86400000);
      const newEnd   = new Date(new Date(it.end).getTime()   + off * 86400000);
      // Hard block ferie/malattia
      if (tlIsResourceBlockedHard(p.resource_id, newStart.getTime(), newEnd.getTime())) {
        if (off === dayOffset) blocked++;
        continue;
      }
      const fd = new FormData();
      fd.append('assignments', JSON.stringify([{
        resource_id: p.resource_id,
        start_datetime: _toLocalDtInput(newStart),
        end_datetime: _toLocalDtInput(newEnd),
      }]));
      fd.append('kind', p.kind || 'project');
      if (p.job_id) fd.append('job_id', p.job_id);
      if (p.job_cost_line_id) fd.append('job_cost_line_id', p.job_cost_line_id);
      if (p.notes) fd.append('notes', p.notes);
      try {
        const r = await api('POST', '/planning/api/bookings', fd);
        ok++;
        if (off > dayOffset) shifted++;
        if (r && r.id) createdIds.push(r.id);
        placed = true;
        break;
      } catch(err) {
        // Conflict orario → provo giorno successivo. Altri errori → stop.
        const msg = (err && err.message) ? err.message : '';
        const isConflict = /conflit|409|overlap|sovrapp/i.test(msg);
        if (!isConflict) { fail++; placed = true; break; }
      }
    }
    if (!placed) fail++;
  }
  let msg = `${ok} incollat${ok === 1 ? 'o' : 'i'} +${dayOffset}gg`;
  if (shifted) msg += ` (${shifted} spostat${shifted === 1 ? 'o' : 'i'} per conflitto)`;
  if (blocked) msg += `, ${blocked} bloccat${blocked === 1 ? 'o' : 'i'} (ferie/malattia)`;
  if (fail) msg += `, ${fail} non incollat${fail === 1 ? 'o' : 'i'}`;
  if (createdIds.length) {
    tlPushUndo(
      { type: 'paste_batch', ids: createdIds },
      `${msg} · annullabile`
    );
  } else {
    toast(msg || 'Nessun booking incollato', (blocked || fail) ? 'warning' : 'info', 4500);
  }
  PlanningView.refresh();
}

function tlEnterPasteMode() {
  if (window._tlPasteMode) return;
  window._tlPasteMode = true;
  const _pv = PlanningView.active();
  const host = _pv && _pv.hostEl ? _pv.hostEl() : document.getElementById('tl-host');
  if (host) host.classList.add('tl-paste-mode');
  if (_pv && _pv.onPasteMode) _pv.onPasteMode(true);
  // Bar persistente con istruzioni + bottone Annulla
  let bar = document.getElementById('tl-paste-bar');
  if (!bar) {
    bar = document.createElement('div');
    bar.id = 'tl-paste-bar';
    bar.style.cssText = 'position:fixed; bottom:20px; left:50%; transform:translateX(-50%); background:#fb923c; color:#1a1d29; border-radius:8px; padding:10px 16px; font-size:13px; box-shadow:0 4px 16px rgba(251,146,60,.5); z-index:10000; display:flex; gap:12px; align-items:center; font-weight:500;';
    document.body.appendChild(bar);
  }
  const n = window._tlClipboard.length;
  bar.innerHTML = `<span>📋 Modalità incolla — Click sulla timeline per incollare ${n} booking</span>
    <button id="tl-paste-cancel" style="background:rgba(0,0,0,.15); border:none; color:#1a1d29; padding:4px 10px; border-radius:4px; cursor:pointer; font-weight:600;">Esc · Annulla</button>`;
  bar.style.display = 'flex';
  document.getElementById('tl-paste-cancel').onclick = tlExitPasteMode;
  // Esc handler
  window._tlPasteEscHandler = (e) => {
    if (e.key === 'Escape') tlExitPasteMode();
  };
  document.addEventListener('keydown', window._tlPasteEscHandler);
}

function tlExitPasteMode() {
  window._tlPasteMode = false;
  const _pv = PlanningView.active();
  const host = _pv && _pv.hostEl ? _pv.hostEl() : document.getElementById('tl-host');
  if (host) host.classList.remove('tl-paste-mode');
  if (_pv && _pv.onPasteMode) _pv.onPasteMode(false);
  const bar = document.getElementById('tl-paste-bar');
  if (bar) bar.style.display = 'none';
  if (window._tlPasteEscHandler) {
    document.removeEventListener('keydown', window._tlPasteEscHandler);
    window._tlPasteEscHandler = null;
  }
}

// v3.4.41: hard block paste su ferie/malattia della risorsa target.
// Usa _tlUnavailabilities popolato in renderTimeline. Coerente con drag block.
function tlIsResourceBlockedHard(resourceId, startMs, endMs) {
  const pv = PlanningView.active();
  if (pv && typeof pv.isBlockedHard === 'function') return pv.isBlockedHard(resourceId, startMs, endMs);
  const unavs = window._tlUnavailabilities || [];
  return unavs.some(u => {
    if (!['vacation','sick'].includes(u.kind)) return false;
    if (u.resource_id !== resourceId) return false;
    const us = new Date(u.start_date + 'T00:00:00').getTime();
    const ue = new Date(u.end_date + 'T23:59:59').getTime();
    return startMs < ue && endMs > us;
  });
}

// Incolla il clipboard al `targetTime` (primo elemento atterra qui, gli altri
// shiftati di pari offset preservando spaziature originali). Se `targetGroup`
// è valorizzato, primo elemento va su quella risorsa; gli altri restano sulla
// loro risorsa originale.
async function tlPasteAt(targetTime, targetGroup) {
  const items = window._tlClipboard || [];
  if (!items.length) return;
  const baseStart = new Date(items[0].start);
  const target = new Date(targetTime);
  // Snap al minuto della modalità zoom corrente (lo decide la vista attiva)
  const _pvSnap = PlanningView.active();
  const stepMin = (_pvSnap && _pvSnap.snapMinutes) ? _pvSnap.snapMinutes() : ({day:15, week:30, month:60, quarter:60}[tlZoom] || 30);
  const ms = stepMin * 60 * 1000;
  target.setTime(Math.round(target.getTime() / ms) * ms);
  const offsetMs = target - baseStart;
  let ok = 0, fail = 0, blocked = 0;
  const createdIds = []; // v3.4.42: accumulati per undo batch
  for (let i = 0; i < items.length; i++) {
    const it = items[i];
    const p = it.extendedProps || {};
    const newStart = new Date(new Date(it.start).getTime() + offsetMs);
    const newEnd = new Date(new Date(it.end).getTime() + offsetMs);
    const ridForFirst = (i === 0 && typeof targetGroup === 'number') ? targetGroup : p.resource_id;
    // v3.4.41: hard block se la risorsa è in ferie/malattia nel range target.
    if (tlIsResourceBlockedHard(ridForFirst, newStart.getTime(), newEnd.getTime())) {
      blocked++;
      continue;
    }
    const fd = new FormData();
    fd.append('assignments', JSON.stringify([{
      resource_id: ridForFirst,
      start_datetime: _toLocalDtInput(newStart),
      end_datetime: _toLocalDtInput(newEnd),
    }]));
    fd.append('kind', p.kind || 'project');
    if (p.job_id) fd.append('job_id', p.job_id);
    if (p.job_cost_line_id) fd.append('job_cost_line_id', p.job_cost_line_id);
    if (p.notes) fd.append('notes', p.notes);
    try {
      const r = await api('POST', '/planning/api/bookings', fd);
      ok++;
      // v3.4.42: id del booking principale appena creato per undo batch
      if (r && r.id) createdIds.push(r.id);
    } catch(_) { fail++; }
  }
  let msg = `${ok} incollat${ok === 1 ? 'o' : 'i'}`;
  if (blocked) msg += `, ${blocked} bloccat${blocked === 1 ? 'o' : 'i'} (ferie/malattia)`;
  if (fail) msg += `, ${fail} errori (conflitti?)`;
  // v3.4.42: push undo batch se almeno un booking è stato creato
  if (createdIds.length) {
    tlPushUndo(
      { type: 'paste_batch', ids: createdIds },
      `${msg} · annullabile`
    );
  } else {
    toast(msg, (blocked || fail) ? 'warning' : 'success', 4500);
  }
  PlanningView.refresh();
}

// Snap adattivo allo zoom (15min day, 30min week, 60min month/quarter)
function tlSnap(date, scale, step) {
  const stepMin = {day:15, week:30, month:60, quarter:60}[tlZoom] || 30;
  const ms = stepMin * 60 * 1000;
  return new Date(Math.round(date.getTime() / ms) * ms);
}

// ── Undo / Redo stack (v3.5.0-alpha.18) ──────────────────────
// Stack di azioni reversibili. Ogni mutazione (create/update/remove/duplicate
// /paste) chiama tlPushUndo(action, label). Ctrl+Z invoca tlPerformUndo() che
// applica l'inverso e push l'azione opposta su _tlRedoStack. Ctrl+Y/Ctrl+Shift+Z
// fa il reverso. Nuova azione utente svuota il redo (stack lineare standard).
window._tlUndoStack = [];
window._tlRedoStack = [];
function tlPushUndo(action, label, opts) {
  opts = opts || {};
  window._tlUndoStack.push({ ...action, _label: label });
  if (window._tlUndoStack.length > 50) window._tlUndoStack.shift();
  // Nuova azione utente → svuota redo (a meno che opts.preserveRedo)
  if (!opts.preserveRedo) window._tlRedoStack = [];
  tlShowUndoToast(label);
  tlUpdateHistoryButtons();
}

function tlPushRedo(action, label) {
  window._tlRedoStack.push({ ...action, _label: label });
  if (window._tlRedoStack.length > 50) window._tlRedoStack.shift();
  tlUpdateHistoryButtons();
}

function tlUpdateHistoryButtons() {
  // Stack condiviso fra vista vis e canvas: aggiorna entrambe le toolbar.
  _tlUpdateHistoryPair(document.getElementById('tl-undo-btn-toolbar'), document.getElementById('tl-redo-btn-toolbar'));
  _tlUpdateHistoryPair(document.getElementById('pc-undo-btn'), document.getElementById('pc-redo-btn'));
}
function _tlUpdateHistoryPair(u, r) {
  if (u) {
    const can = (window._tlUndoStack || []).length > 0;
    u.disabled = !can;
    u.style.opacity = can ? '1' : '0.4';
    const last = (window._tlUndoStack || []).slice(-1)[0];
    u.title = can ? `Annulla: ${last && last._label || ''}` : 'Niente da annullare';
  }
  if (r) {
    const can = (window._tlRedoStack || []).length > 0;
    r.disabled = !can;
    r.style.opacity = can ? '1' : '0.4';
    const last = (window._tlRedoStack || []).slice(-1)[0];
    r.title = can ? `Ripeti: ${last && last._label || ''}` : 'Niente da ripetere';
  }
}
function tlShowUndoToast(label) {
  // Custom toast con bottone Annulla. Riusa elemento esistente o crea.
  let host = document.getElementById('tl-undo-toast');
  if (!host) {
    host = document.createElement('div');
    host.id = 'tl-undo-toast';
    host.style.cssText = 'position:fixed; bottom:20px; left:50%; transform:translateX(-50%); background:#1f2937; color:#fff; border:1px solid #374151; border-radius:8px; padding:10px 16px; font-size:13px; box-shadow:0 4px 12px rgba(0,0,0,.4); z-index:9999; display:flex; gap:12px; align-items:center;';
    document.body.appendChild(host);
  }
  host.innerHTML = `<span>${escapeHtml(label)}</span>
    <button class="btn btn-ghost btn-sm" id="tl-undo-btn" style="color:#fb923c;">Annulla</button>
    <span id="tl-undo-count" style="color:var(--text3); font-size:11px;">5s</span>`;
  host.style.display = 'flex';
  let countdown = 5;
  if (window._tlUndoTimer) clearInterval(window._tlUndoTimer);
  window._tlUndoTimer = setInterval(() => {
    countdown--;
    const el = document.getElementById('tl-undo-count');
    if (el) el.textContent = countdown + 's';
    if (countdown <= 0) tlDismissUndoToast();
  }, 1000);
  document.getElementById('tl-undo-btn').onclick = () => tlPerformUndo();
}
function tlDismissUndoToast() {
  if (window._tlUndoTimer) clearInterval(window._tlUndoTimer);
  const host = document.getElementById('tl-undo-toast');
  if (host) host.style.display = 'none';
}
async function tlPerformUndo() {
  const action = window._tlUndoStack.pop();
  tlDismissUndoToast();
  tlUpdateHistoryButtons();
  if (!action) return;
  try {
    if (action.type === 'update_assignment') {
      // Salva lo stato CORRENTE per il redo prima di rollback
      const _pvU = PlanningView.active();
      const cur = _pvU ? _pvU.snapshot(parseInt(action.assignment_id)) : null;
      const fd = new FormData();
      fd.append('start_datetime', _toLocalDtInput(new Date(action.prev.start)));
      fd.append('end_datetime', _toLocalDtInput(new Date(action.prev.end)));
      fd.append('resource_id', action.prev.resource_id);
      await api('PUT', `/planning/api/booking-assignments/${action.assignment_id}`, fd);
      if (cur) {
        tlPushRedo({type:'update_assignment', assignment_id: action.assignment_id,
          prev:{start: cur.start, end: cur.end, resource_id: cur.resource_id}}, action._label || 'Modifica');
      }
    } else if (action.type === 'remove_assignment') {
      // v3.5.0-alpha.18: ricreiamo l'assignment via POST /api/bookings/{bid}/assignments
      if (!action.snapshot) {
        toast('Undo cancellazione: snapshot mancante', 'warning');
        return;
      }
      const s = action.snapshot;
      const fd = new FormData();
      fd.append('resource_id', s.resource_id);
      fd.append('start_datetime', _toLocalDtInput(new Date(s.start)));
      fd.append('end_datetime', _toLocalDtInput(new Date(s.end)));
      if (s.role) fd.append('role', s.role);
      const created = await api('POST', `/planning/api/bookings/${s.booking_id}/assignments`, fd);
      tlPushRedo({type:'remove_assignment_redo', assignment_id: created.id}, action._label || 'Cancellazione');
    } else if (action.type === 'remove') {
      await api('POST', `/planning/api/bookings/${action.id}/restore`);
      tlPushRedo({type:'remove', id: action.id}, action._label || 'Cancellazione booking');
    } else if (action.type === 'create') {
      await api('DELETE', `/planning/api/bookings/${action.id}`);
      tlPushRedo({type:'create_redo', restoreId: action.id}, action._label || 'Creazione');
    } else if (action.type === 'paste_batch') {
      let undone = 0, errs = 0;
      for (const id of action.ids || []) {
        try { await api('DELETE', `/planning/api/bookings/${id}`); undone++; }
        catch(_) { errs++; }
      }
      tlPushRedo({type:'paste_batch_redo', ids: action.ids}, action._label || 'Paste');
      toast(`Paste annullato: ${undone} cancellat${undone === 1 ? 'o' : 'i'}${errs ? `, ${errs} err.` : ''}`,
            errs ? 'warning' : 'success');
      PlanningView.refresh();
      return;
    } else if (action.type === 'multi_move') {
      // v3.5.0-alpha.42: undo multi-move atomico via lo stesso endpoint
      // /multi-move (con i pre snapshots come moves). Robusto: il check
      // conflict scattaperebbe solo se nel frattempo lo spazio originale
      // è stato occupato da un nuovo booking (caso raro).
      const restoreMoves = (action.pre || []).map(p => ({
        assignment_id: p.assignment_id,
        new_start: _toLocalDtInput(new Date(p.start)),
        new_end: _toLocalDtInput(new Date(p.end)),
        new_resource_id: p.resource_id,
      }));
      if (!restoreMoves.length) {
        toast('Undo multi-move: snapshot vuoto', 'warning');
        return;
      }
      const fd = new FormData();
      fd.append('moves', JSON.stringify(restoreMoves));
      const res = await api('POST', '/planning/api/multi-move', fd);
      if (!res.success) {
        toast(`Undo multi-move fallito: ${res.message || 'conflitto'}`, 'error', 6000);
        window._tlUndoStack.push(action);  // ripristina sullo stack
        tlUpdateHistoryButtons();
        return;
      }
      toast(`Annullato: ${restoreMoves.length} ripristinat${restoreMoves.length === 1 ? 'o' : 'i'}`, 'success');
      PlanningView.refresh();
      return;
    } else if (action.type === 'bulk_edit') {
      // v3.5.0-alpha.18: undo bulk-edit applica lo stato precedente per ogni booking
      // v3.5.0-alpha.63: ripristina anche job_cost_line_id se cambiato (via bulk-edit)
      let ok = 0, errs = 0;
      // Raggruppa per cost_line da ripristinare → 1 chiamata bulk per gruppo (efficienza)
      const restoreCl = new Map(); // cost_line_id → [booking_ids]
      for (const snap of (action.snapshots || [])) {
        try {
          // Ripristina assignments + execution_status
          for (const a of (snap.assignments || [])) {
            const fd = new FormData();
            fd.append('start_datetime', _toLocalDtInput(new Date(a.start)));
            fd.append('end_datetime', _toLocalDtInput(new Date(a.end)));
            fd.append('resource_id', a.resource_id);
            await api('PUT', `/planning/api/booking-assignments/${a.id}`, fd);
          }
          if (snap.execution_status) {
            const fd = new FormData();
            fd.append('execution_status', snap.execution_status);
            await api('PATCH', `/planning/api/bookings/${snap.booking_id}/execution`, fd);
          }
          if (snap.job_cost_line_id) {
            const k = snap.job_cost_line_id;
            if (!restoreCl.has(k)) restoreCl.set(k, []);
            restoreCl.get(k).push(snap.booking_id);
          }
          ok++;
        } catch(_) { errs++; }
      }
      // Ripristino cost-line per gruppi (1 chiamata bulk-edit per gruppo)
      for (const [clId, bids] of restoreCl.entries()) {
        try {
          const fd = new FormData();
          fd.append('booking_ids', bids.join(','));
          fd.append('job_cost_line_id', String(clId));
          await api('PUT', `/planning/api/bookings/${bids[0]}/bulk-edit`, fd);
        } catch(_) { errs++; }
      }
      toast(`Bulk-edit annullato: ${ok}${errs ? ` · ${errs} err.` : ''}`, errs ? 'warning' : 'success');
      PlanningView.refresh();
      return;
    }
    toast('Operazione annullata', 'success');
    PlanningView.refresh();
  } catch(e) {
    toast(e.message || 'Errore undo', 'error');
    // Riposiziona l'azione sullo stack se l'undo ha fallito
    window._tlUndoStack.push(action);
    tlUpdateHistoryButtons();
  }
}

async function tlPerformRedo() {
  const action = window._tlRedoStack.pop();
  tlUpdateHistoryButtons();
  if (!action) return;
  try {
    if (action.type === 'update_assignment') {
      const fd = new FormData();
      fd.append('start_datetime', _toLocalDtInput(new Date(action.prev.start)));
      fd.append('end_datetime', _toLocalDtInput(new Date(action.prev.end)));
      fd.append('resource_id', action.prev.resource_id);
      await api('PUT', `/planning/api/booking-assignments/${action.assignment_id}`, fd);
      tlPushUndo({type:'update_assignment', assignment_id: action.assignment_id,
        prev: action.prev}, action._label || 'Modifica', { preserveRedo: true });
    } else if (action.type === 'remove_assignment_redo') {
      await api('DELETE', `/planning/api/booking-assignments/${action.assignment_id}`);
      // Re-aggiungiamo all'undo come ritorno (pero il restore non avrebbe il snapshot — semplifichiamo)
      tlPushUndo({type:'noop', _label: 'Re-cancellazione'}, action._label || 'Cancellazione', { preserveRedo: true });
    } else if (action.type === 'remove') {
      await api('DELETE', `/planning/api/bookings/${action.id}`);
      tlPushUndo({type:'remove', id: action.id}, action._label || 'Cancellazione booking', { preserveRedo: true });
    } else if (action.type === 'create_redo') {
      await api('POST', `/planning/api/bookings/${action.restoreId}/restore`);
      tlPushUndo({type:'create', id: action.restoreId}, action._label || 'Creazione', { preserveRedo: true });
    } else if (action.type === 'paste_batch_redo') {
      // Restore di tutti gli id
      let ok = 0, errs = 0;
      for (const id of action.ids || []) {
        try { await api('POST', `/planning/api/bookings/${id}/restore`); ok++; }
        catch(_) { errs++; }
      }
      tlPushUndo({type:'paste_batch', ids: action.ids}, action._label || 'Paste', { preserveRedo: true });
      toast(`Paste ripristinato: ${ok}${errs ? ` · ${errs} err.` : ''}`, errs ? 'warning' : 'success');
      PlanningView.refresh();
      return;
    }
    toast('Operazione ripetuta', 'success');
    PlanningView.refresh();
  } catch(e) {
    toast(e.message || 'Errore redo', 'error');
    window._tlRedoStack.push(action);
    tlUpdateHistoryButtons();
  }
}

// ── Context menu fluttuante (posizionato dal mouse) ────────
window._tlLastMouse = {x: 200, y: 200};
// v3.5.0-alpha.66.4: tlContextMenu supporta submenu nativi.
// Pattern: scelta con `c.submenu = [{...}]` mostra "▸" e apre submenu
// adiacente on hover/click MANTENENDO il menu padre visibile. La promise
// si risolve quando l'utente clicca una voce foglia (senza submenu) o
// click-fuori/Esc (resolve null).
function tlContextMenu(x, y, choices) {
  return new Promise(resolve => {
    // Rimuovi menu precedenti
    document.querySelectorAll('.tl-ctx-menu, .tl-ctx-submenu').forEach(el => el.remove());
    let _resolved = false;
    let _activeSub = null;  // riferimento al submenu attualmente aperto
    let _activeSubBtn = null;  // bottone parent del submenu attivo

    function _doResolve(value) {
      if (_resolved) return;
      _resolved = true;
      cleanup();
      resolve(value);
    }

    function _renderMenu(host, items, isSub, parentMenu) {
      items.forEach(c => {
        const b = document.createElement('button');
        const hasSub = Array.isArray(c.submenu) && c.submenu.length > 0;
        // Mostra "▸" se ha submenu; rimuove eventuale " ▸" già nel label per evitare doppione
        const labelClean = (c.label || '').replace(/\s*▸\s*$/, '');
        b.textContent = labelClean + (hasSub ? '   ▸' : '');
        b.style.cssText = `text-align:left; padding:8px 12px; border-radius:4px; background:transparent; border:none; color:var(--text,#eee); font-size:13px; cursor:pointer; font-family:inherit; display:flex; justify-content:space-between; gap:8px;`;
        b.onmouseenter = () => {
          b.style.background = 'rgba(98,114,245,0.15)';
          // v3.5.0-alpha.66.4.1: bug fix — _closeSub deve scattare SOLO sulle
          // voci del menu PADRE (per chiudere un sub aperto su altra voce
          // padre). Le voci DENTRO il submenu NON devono chiudere il proprio
          // contenitore (era il bug "sub sparisce appena ci passi sopra").
          if (hasSub) _openSub(b, c.submenu);
          else if (!isSub) _closeSub();
        };
        b.onmouseleave = () => {
          b.style.background = 'transparent';
        };
        b.onclick = (ev) => {
          ev.stopPropagation();
          if (hasSub) {
            _openSub(b, c.submenu);  // click anche apre il submenu (touch-friendly)
            return;
          }
          _doResolve(c.value);
        };
        host.appendChild(b);
      });
    }

    function _openSub(btn, items) {
      if (_activeSubBtn === btn && _activeSub) return;  // già aperto su questa voce
      _closeSub();
      _activeSubBtn = btn;
      const sub = document.createElement('div');
      sub.className = 'tl-ctx-submenu';
      const r = btn.getBoundingClientRect();
      sub.style.cssText = `position:fixed; left:${r.right + 2}px; top:${r.top}px; background:var(--bg-elev,#1a1d29); border:1px solid var(--border,#2a2e3d); border-radius:8px; padding:4px; box-shadow:0 8px 24px rgba(0,0,0,.5); z-index:100000; display:flex; flex-direction:column; gap:2px; min-width:200px;`;
      _renderMenu(sub, items, true, m);
      document.body.appendChild(sub);
      // Reposiziona se sfora viewport (apri a sinistra invece)
      const sr = sub.getBoundingClientRect();
      if (sr.right > window.innerWidth) {
        sub.style.left = Math.max(8, r.left - sr.width - 2) + 'px';
      }
      if (sr.bottom > window.innerHeight) {
        sub.style.top = Math.max(8, window.innerHeight - sr.height - 8) + 'px';
      }
      _activeSub = sub;
    }

    function _closeSub() {
      if (_activeSub) {
        _activeSub.remove();
        _activeSub = null;
        _activeSubBtn = null;
      }
    }

    const m = document.createElement('div');
    m.className = 'tl-ctx-menu';
    m.style.cssText = `position:fixed; left:${x}px; top:${y}px; background:var(--bg-elev,#1a1d29); border:1px solid var(--border,#2a2e3d); border-radius:8px; padding:4px; box-shadow:0 8px 24px rgba(0,0,0,.5); z-index:99999; display:flex; flex-direction:column; gap:2px; min-width:200px;`;
    _renderMenu(m, choices, false, null);

    function cleanup() {
      _closeSub();
      m.remove();
      document.removeEventListener('mousedown', onOutside, true);
      document.removeEventListener('keydown', onEsc, true);
    }
    function onOutside(e) {
      // Tollera click sul submenu — non chiudere
      if (m.contains(e.target)) return;
      if (_activeSub && _activeSub.contains(e.target)) return;
      _doResolve(null);
    }
    function onEsc(e) {
      if (e.key === 'Escape') {
        if (_activeSub) { _closeSub(); }
        else { _doResolve(null); }
      }
    }
    document.body.appendChild(m);
    // Reposiziona se sfora viewport
    const rect = m.getBoundingClientRect();
    if (rect.right > window.innerWidth) m.style.left = (window.innerWidth - rect.width - 10) + 'px';
    if (rect.bottom > window.innerHeight) m.style.top = (window.innerHeight - rect.height - 10) + 'px';
    setTimeout(() => {
      document.addEventListener('mousedown', onOutside, true);
      document.addEventListener('keydown', onEsc, true);
    }, 50);
  });
}

// v3.5.0-alpha.42: multi-move ATOMICO via endpoint /planning/api/multi-move.
// Sostituisce 3 funzioni separate (pre-α.42): _tlDoMove + _tlApplySplitPauseShift +
// _tlApplyMoveToOthersInSelection.
//
// Risolve i sintomi diagnosticati su test 7/5/2026 (split risorsa multipla):
//   - "booking spariscono dopo move" → render parziale post-azione (bulk-edit
//     fallito → renderTimeline NON chiamato → A1 visivamente mosso, A2 sibling
//     mosso sul server e fermo visivamente)
//   - 14 undo per ripristinare → push frammentato (1 update_assignment per A1,
//     0 per sibling split, 1 bulk_edit per altri della selezione; cumulativo
//     su iterazioni di test); ora 1 push atomico
//   - Conflitti "fantasma" → _check_assignment_conflict server-side vedeva
//     stato intermedio (A2 già shiftato, B in shift overlap con A2 nuovo);
//     ora il check escludeTUTTI gli aids della transazione
//
// Raccoglie:
//   1. movedItem (anchor) — può essere cross-resource
//   2. sibling split di movedItem (stesso booking_id + stessa risorsa origine)
//   3. altri della selezione (esclusi gli stessi del movedItem)
//   4. sibling split di ognuno degli altri della selezione
//
// All-or-nothing: se UN solo move va in conflitto, server fa rollback completo
// e ritorna {success:false, conflict:{...}}; toast con dettaglio + render
// per tornare allo stato server-of-truth.
async function _tlApplyMultiMove(movedItem, origItem, origBooking) {
  if (!origItem) return false;

  const dtMs = new Date(movedItem.start).getTime() - new Date(origItem.start).getTime();
  const dtEndMs = new Date(movedItem.end).getTime() - new Date(origItem.end).getTime();
  const crossResource = movedItem.group !== origItem.group;
  // v3.5.0-alpha.111.14: anche resize-end (dtMs=0 ma dtEndMs!=0) deve passare.
  // Pre-α.111.14 il guard guardava SOLO dtMs → resize-end veniva scartato
  // silentemente (Matteo: "drag su bordo produce resize ma non modifica
  // l'orario del booking").
  const sigShift = Math.abs(dtMs) >= 30000 || Math.abs(dtEndMs) >= 30000;
  if (!sigShift && !crossResource) return false;

  const allBookings = window._tlBookings || [];
  const movedAidStr = String(movedItem.id);
  const movedAid = movedAidStr.startsWith('a')
    ? parseInt(movedAidStr.substring(1))
    : parseInt(movedAidStr);
  const movedBookingId = movedItem.booking_id || (origBooking && origBooking.booking_id);

  // Set di aids già aggiunti al vettore moves (dedup automatico)
  const usedAids = new Set();
  const moves = [];

  // 1. Anchor (movedItem) — può cross-resource
  moves.push({
    assignment_id: movedAid,
    new_start: _toLocalDtInput(new Date(movedItem.start)),
    new_end: _toLocalDtInput(new Date(movedItem.end)),
    new_resource_id: movedItem.group,
  });
  usedAids.add(movedAid);

  // 2. Sibling split di movedItem — restano sulla risorsa originaria, shift dt
  if (movedBookingId) {
    const movedSibs = allBookings.filter(b =>
      b.booking_id === movedBookingId &&
      b.assignment_id !== movedAid &&
      b.extendedProps && b.extendedProps.resource_id === origItem.group
    );
    for (const sib of movedSibs) {
      if (usedAids.has(sib.assignment_id)) continue;
      const ns = new Date(new Date(sib.start).getTime() + dtMs);
      const ne = new Date(new Date(sib.end).getTime() + dtMs);
      moves.push({
        assignment_id: sib.assignment_id,
        new_start: _toLocalDtInput(ns),
        new_end: _toLocalDtInput(ne),
        new_resource_id: sib.extendedProps.resource_id,
      });
      usedAids.add(sib.assignment_id);
    }
  }

  // 3. Altri della selezione + 4. loro sibling split (stessa risorsa, stesso booking)
  const sel = window._tlInstance ? (window._tlInstance.getSelection() || []) : [];
  for (const id of sel) {
    if (typeof id !== 'string' || !id.startsWith('a')) continue;
    const aid = parseInt(id.substring(1));
    if (usedAids.has(aid)) continue;
    const b = allBookings.find(x => x.assignment_id === aid);
    if (!b || !b.extendedProps) continue;
    const ns = new Date(new Date(b.start).getTime() + dtMs);
    const ne = new Date(new Date(b.end).getTime() + dtMs);
    moves.push({
      assignment_id: aid,
      new_start: _toLocalDtInput(ns),
      new_end: _toLocalDtInput(ne),
      new_resource_id: b.extendedProps.resource_id,
    });
    usedAids.add(aid);
    // Sibling split del selezionato
    const sibs = allBookings.filter(x =>
      x.booking_id === b.booking_id &&
      x.assignment_id !== aid &&
      x.extendedProps && x.extendedProps.resource_id === b.extendedProps.resource_id
    );
    for (const s of sibs) {
      if (usedAids.has(s.assignment_id)) continue;
      const sns = new Date(new Date(s.start).getTime() + dtMs);
      const sne = new Date(new Date(s.end).getTime() + dtMs);
      moves.push({
        assignment_id: s.assignment_id,
        new_start: _toLocalDtInput(sns),
        new_end: _toLocalDtInput(sne),
        new_resource_id: s.extendedProps.resource_id,
      });
      usedAids.add(s.assignment_id);
    }
  }

  // Snapshot pre per undo (mappa per ID, sorgente: cache _tlBookings + origItem
  // come fallback per l'anchor se non in cache per qualche motivo)
  const preSnaps = [];
  for (const m of moves) {
    const b = allBookings.find(x => x.assignment_id === m.assignment_id);
    if (b && b.extendedProps) {
      preSnaps.push({
        assignment_id: m.assignment_id,
        start: b.start,
        end: b.end,
        resource_id: b.extendedProps.resource_id,
      });
    } else if (m.assignment_id === movedAid) {
      preSnaps.push({
        assignment_id: movedAid,
        start: origItem.start,
        end: origItem.end,
        resource_id: origItem.group,
      });
    }
  }

  const fd = new FormData();
  fd.append('moves', JSON.stringify(moves));

  try {
    const res = await api('POST', '/planning/api/multi-move', fd);
    if (!res.success) {
      // Conflitto rilevato server-side (rollback già fatto). Mostra dettaglio.
      const msg = res.message || 'Conflitto rilevato';
      toast(`Multi-move annullato: ${msg}`, 'error', 6000);
      renderTimeline(true);  // riallinea visivamente all'unchanged DB
      return false;
    }
    // Successo: 1 push undo atomico
    tlPushUndo({
      type: 'multi_move',
      pre: preSnaps,
    }, `Multi-move: ${res.moved} assignment${res.moved > 1 ? 's' : ''}, shift ${(dtMs/3600000).toFixed(2)}h`);
    toast(`✓ ${res.moved} spostat${res.moved === 1 ? 'o' : 'i'} (shift ${(dtMs/3600000).toFixed(2)}h). Ctrl+Z per annullare.`, 'success', 4000);
    // v3.5.0-alpha.88 — Optimistic incremental update invece di renderTimeline(true).
    // Riduce lag drag/drop da 5-6s (full reload backend + DOM rebuild) a <100ms.
    // Mantiene cache coerente; heatmap/badges si ricalcolano al prossimo rangechanged.
    let optimisticOk = false;
    try {
      if (typeof itemsDS !== 'undefined' && itemsDS) {
        const updates = moves.map(m => ({
          id: 'a' + m.assignment_id,
          start: new Date(m.new_start),
          end: new Date(m.new_end),
          group: m.new_resource_id,
        }));
        itemsDS.update(updates);
        if (window._tlBookings) {
          moves.forEach(m => {
            const b = window._tlBookings.find(x => x.assignment_id === m.assignment_id);
            if (b) {
              b.start = m.new_start;
              b.end = m.new_end;
              if (b.extendedProps) b.extendedProps.resource_id = m.new_resource_id;
            }
          });
        }
        optimisticOk = true;
      }
    } catch(_) { /* fallback hard reload sotto */ }
    if (!optimisticOk) renderTimeline(true);
    return true;
  } catch(e) {
    toast(e.message || 'Errore multi-move', 'error');
    renderTimeline(true);  // ripristina vista coerente al server
    return false;
  }
}

// ── Helpers azioni assignment (multi-resource v3.4.16) ─────
async function _tlDoMove(item, orig, assignmentId) {
  // Sposta UN singolo assignment (drag/resize/reassign del singolo item timeline)
  const fd = new FormData();
  fd.append('start_datetime', _toLocalDtInput(new Date(item.start)));
  fd.append('end_datetime', _toLocalDtInput(new Date(item.end)));
  fd.append('resource_id', item.group);
  const res = await api('PUT', `/planning/api/booking-assignments/${assignmentId}`, fd);
  tlPushUndo({
    type:'update_assignment', assignment_id: assignmentId,
    prev:{start:orig.start, end:orig.end, resource_id:orig.group}
  }, 'Assegnazione spostata');
  // v3.5.0-alpha.23: aggiorno la cache `_tlBookings` coerentemente col DB.
  // Senza questo, drag successivi usavano `orig.group` da un items stale →
  // sintomo riportato da Matteo "spostamento non aggiorna risorsa".
  try {
    if (window._tlBookings) {
      const b = window._tlBookings.find(x => x.id === item.id);
      if (b) {
        if (res && res.start_datetime) b.start = res.start_datetime;
        if (res && res.end_datetime)   b.end   = res.end_datetime;
        if (b.extendedProps && res && res.resource_id != null) {
          b.extendedProps.resource_id = res.resource_id;
        }
      }
    }
  } catch(_) {}
  return res;
}

async function _tlDoDuplicate(item, origBooking, siblings) {
  // v3.5.0-alpha.11: duplica replica TUTTE le risorse del booking sorgente
  // (era 1 sola = solo l'item cliccato). Il booking è un'unità operativa
  // multi-risorsa; clonarne solo una significava perdere il contesto.
  // Calcoliamo l'offset tra la new start (item.start) e l'original start
  // dell'item cliccato, e shiftiamo TUTTI gli assignment della sorgente
  // dello stesso delta (preserva la struttura interna).
  const p = origBooking.extendedProps || {};
  const sourceBookingId = origBooking.booking_id;
  // `siblings`: assegnazioni del booking già risolte dalla vista (la canvas
  // non ha la cache _tlBookings e le chiede al server).
  const allItems = (siblings || window._tlBookings || []).filter(b => b.booking_id === sourceBookingId);
  if (!allItems.length) {
    // Fallback: niente nel cache → solo l'item corrente
    allItems.push(origBooking);
  }
  // Offset = (nuova start) − (start originale della risorsa cliccata)
  const newStart = new Date(item.start).getTime();
  const origStart = new Date(origBooking.start).getTime();
  const deltaMs = newStart - origStart;

  // Verifica conflitti per ogni risorsa shiftata: se uno qualsiasi va in
  // conflict, abbandona (non è cestino la copia parziale)
  const proposed = allItems.map(b => {
    const s = new Date(new Date(b.start).getTime() + deltaMs);
    const e = new Date(new Date(b.end).getTime() + deltaMs);
    return {
      resource_id: b.extendedProps?.resource_id || b.group,
      start_datetime: _toLocalDtInput(s),
      end_datetime: _toLocalDtInput(e),
    };
  });

  const fd = new FormData();
  fd.append('assignments', JSON.stringify(proposed));
  fd.append('kind', p.kind || 'project');
  if (p.job_id) fd.append('job_id', p.job_id);
  if (p.job_cost_line_id) fd.append('job_cost_line_id', p.job_cost_line_id);
  if (p.notes) fd.append('notes', p.notes);
  const r = await api('POST', '/planning/api/bookings', fd);
  const n = proposed.length;
  tlPushUndo({type:'create', id: r.id}, n > 1 ? `Booking duplicato (${n} risorse)` : 'Booking duplicato');
  return r;
}

// ── Drag overlay (v3.5.0-alpha.11) ────────────────────────
// Mostra un riquadro flottante vicino al cursore durante drag/resize con
// l'orario corrente, durata e (opzionale) warning per conflict/festivo.
// Si nasconde su `onMove` (drop) o `mouseup`/`Escape` come safety net.
function _tlEnsureDragOverlay() {
  let el = document.getElementById('tl-drag-overlay');
  if (el) return el;
  el = document.createElement('div');
  el.id = 'tl-drag-overlay';
  document.body.appendChild(el);
  // Aggiorna posizione su mousemove globale (più reattivo dei singoli event handler)
  if (!window._tlDragOverlayBound) {
    window._tlDragOverlayBound = true;
    document.addEventListener('mousemove', (e) => {
      if (el.style.display !== 'block') return;
      // Offset cursore +14/+18 per non coprire la mano. Clamp ai bordi viewport.
      const x = Math.min(window.innerWidth  - el.offsetWidth  - 8, e.clientX + 14);
      const y = Math.min(window.innerHeight - el.offsetHeight - 8, e.clientY + 18);
      el.style.left = x + 'px';
      el.style.top  = y + 'px';
    });
    document.addEventListener('mouseup',   () => { el.style.display = 'none'; });
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') el.style.display = 'none';
    });
  }
  return el;
}
function tlShowDragOverlay(startLabel, endLabel, durLabel, hardBlock, softBlock) {
  const el = _tlEnsureDragOverlay();
  let warn = '';
  if (hardBlock) warn = '<div class="tl-do-warn">⛔ Risorsa non disponibile (ferie/malattia)</div>';
  else if (softBlock) warn = '<div class="tl-do-warn">⚠ Cade su festivo — overtime richiesto</div>';
  el.innerHTML = `
    <div><span class="tl-do-time">${startLabel}</span> → <span class="tl-do-time">${endLabel}</span></div>
    <div>⏱ <span class="tl-do-dur">${durLabel}</span></div>
    ${warn}
  `;
  el.style.display = 'block';
}
function tlHideDragOverlay() {
  const el = document.getElementById('tl-drag-overlay');
  if (el) el.style.display = 'none';
}


// ── Conflict check client-side (live durante drag) ─────────
function tlHasConflict(item, allItems) {
  if (typeof item.group !== 'number') return false;
  const start = new Date(item.start).getTime();
  const end = new Date(item.end).getTime();
  return allItems.some(x => {
    if (x.id === item.id) return false;
    if (x.group !== item.group) return false;
    const xs = new Date(x.start).getTime();
    const xe = new Date(x.end).getTime();
    return xs < end && xe > start;
  });
}

// alpha.39: serializzazione di renderTimeline per evitare il bug "timeline
// doppia (sopra e sotto, sparisce dopo refresh)" causato da race condition
// quando renderTimeline viene chiamato in parallelo (es. dopo multi-move,
// undo, filtro, drag finalize). Wrapper coda l'esecuzione: se uno è in volo,
// il chiamante successivo aspetta. Più chiamate stacked si risolvono in
// FIFO ordinato.
// v3.5.0-alpha.172.291 — Coalescing render (sostituisce _tlRenderQueue).
// Stato: 1 rebuild in corso (_tlRendering) + al più 1 richiesta in coda che
// fonde tutte quelle arrivate nel frattempo (_tlPendingRerender).
let _tlRendering = false;
let _tlPendingRerender = null; // { preserve: bool, resolvers: [] }
// v3.5.0-alpha.172.69 — Modal milestone CRUD. Helpers `tlMilestoneNew/Edit/NewFromPicker`
// pre-popolano i campi e aprono modal-milestone. Save → POST/PUT, Delete → DELETE.
async function _msLoadProjectsSelect(selectedId) {
  const sel = document.getElementById('ms-project');
  if (!sel) return;
  if (sel.dataset.loaded !== '1') {
    try {
      const projects = await api('GET', '/projects/api');
      sel.replaceChildren(Object.assign(document.createElement('option'), { value: '', textContent: '— seleziona progetto —' }));
      (projects || []).forEach(p => {
        const o = document.createElement('option');
        o.value = String(p.id);
        o.textContent = `${p.code} · ${p.title || ''}`;
        sel.appendChild(o);
      });
      sel.dataset.loaded = '1';
    } catch (e) { toast(e.message || 'Errore lista progetti', 'error'); }
  }
  if (selectedId) sel.value = String(selectedId);
}

async function tlMilestoneNewFromPicker(atTime) {
  await _msLoadProjectsSelect();
  document.getElementById('ms-id').value = '';
  document.getElementById('ms-modal-title').textContent = '⭐ Nuova milestone';
  const sel = document.getElementById('ms-project');
  sel.disabled = false;
  document.getElementById('ms-title').value = '';
  const isoDate = (atTime instanceof Date ? atTime : new Date(atTime)).toISOString().substring(0, 10);
  document.getElementById('ms-date').value = isoDate;
  document.getElementById('ms-color').value = '#D85A30';
  document.getElementById('ms-completed').checked = false;
  document.getElementById('ms-description').value = '';
  document.getElementById('ms-delete-btn').style.display = 'none';
  openModal('modal-milestone');
}

async function tlMilestoneNew(projectId, projectCode, atTime) {
  await _msLoadProjectsSelect(projectId);
  document.getElementById('ms-id').value = '';
  document.getElementById('ms-modal-title').textContent = `⭐ Nuova milestone · ${projectCode}`;
  document.getElementById('ms-project').disabled = true;
  document.getElementById('ms-title').value = '';
  const isoDate = (atTime instanceof Date ? atTime : new Date(atTime)).toISOString().substring(0, 10);
  document.getElementById('ms-date').value = isoDate;
  document.getElementById('ms-color').value = '#D85A30';
  document.getElementById('ms-completed').checked = false;
  document.getElementById('ms-description').value = '';
  document.getElementById('ms-delete-btn').style.display = 'none';
  openModal('modal-milestone');
}

async function tlMilestoneEdit(m) {
  if (!m || !m.id) return;
  await _msLoadProjectsSelect(m.project_id);
  document.getElementById('ms-id').value = String(m.id);
  document.getElementById('ms-modal-title').textContent = `✏ Modifica milestone · ${m.project_code || '#' + m.project_id}`;
  document.getElementById('ms-project').disabled = true; // progetto immutabile post-create
  document.getElementById('ms-title').value = m.title || '';
  document.getElementById('ms-date').value = m.target_date || '';
  const c = (m.color || '').toString().trim();
  document.getElementById('ms-color').value = c.startsWith('#') ? c : (c ? '#' + c : '#D85A30');
  document.getElementById('ms-completed').checked = !!m.is_completed;
  document.getElementById('ms-description').value = m.description || '';
  document.getElementById('ms-delete-btn').style.display = '';
  openModal('modal-milestone');
}

async function msModalSave() {
  const id = document.getElementById('ms-id').value.trim();
  const projectId = parseInt(document.getElementById('ms-project').value, 10);
  const title = document.getElementById('ms-title').value.trim();
  const date = document.getElementById('ms-date').value;
  const color = document.getElementById('ms-color').value.replace(/^#/, '').toUpperCase();
  const completed = document.getElementById('ms-completed').checked;
  const description = document.getElementById('ms-description').value.trim();
  if (!projectId) { toast('Seleziona un progetto', 'warning'); return; }
  if (!title) { toast('Titolo obbligatorio', 'warning'); return; }
  if (!date) { toast('Data obbligatoria', 'warning'); return; }
  const fd = new FormData();
  fd.append('title', title);
  fd.append('target_date', date);
  if (color) fd.append('color', '#' + color);
  if (description) fd.append('description', description);
  fd.append('is_completed', completed ? 'true' : 'false');
  try {
    if (id) {
      await api('PUT', `/projects/api/${projectId}/milestones/${id}`, fd);
      toast('Milestone aggiornata', 'success');
    } else {
      await api('POST', `/projects/api/${projectId}/milestones`, fd);
      toast('⭐ Milestone creata', 'success');
    }
    closeModal('modal-milestone');
    // α.172.298 — refresh della vista attiva (anche la canvas mostra le milestone)
    if (window.PlanningView) PlanningView.refresh();
    else if (typeof renderTimeline === 'function') renderTimeline(true);
  } catch (e) { toast(e.message || 'Errore salvataggio milestone', 'error'); }
}

async function msModalDelete() {
  const id = document.getElementById('ms-id').value.trim();
  const projectId = parseInt(document.getElementById('ms-project').value, 10);
  const title = document.getElementById('ms-title').value;
  if (!id || !projectId) return;
  if (!confirm(`Eliminare milestone "${title}"?`)) return;
  try {
    await api('DELETE', `/projects/api/${projectId}/milestones/${id}`);
    toast('Milestone eliminata', 'success');
    closeModal('modal-milestone');
    // α.172.298 — refresh della vista attiva (anche la canvas mostra le milestone)
    if (window.PlanningView) PlanningView.refresh();
    else if (typeof renderTimeline === 'function') renderTimeline(true);
  } catch (e) { toast(e.message || 'Errore eliminazione', 'error'); }
}

// v3.5.0-alpha.172.291 — Handler one-shot a livello modulo: prima erano
// arrow function create dentro _doRenderTimeline e, per come V8 assegna i
// contesti alle closure, trattenevano per sempre l'intero scope della PRIMA
// generazione (bookings, items, groupsDS → DOM etichette risorse). Misurato
// con heap snapshot: una generazione intera mai rilasciata per sessione.
// Definirli fuori dallo scope elimina la retention a costo zero.
function _tlHostTrackMouse(e) { window._tlLastMouse = {x: e.clientX, y: e.clientY}; }
function _tlTooltipHoverMove(e) {
  const tt = document.getElementById('tl-tooltip');
  if (tt && tt.classList.contains('is-visible')) tlTooltipMove(e);
}

// v3.5.0-alpha.172.292 — Timeline multi-mese: aggregazione adattiva e refresh
// in-place. Misure su copia DB reale (Chromium, vista Trimestre lug-ott 2026):
// heatmap settimanale = 364 item visibili, rebuild 650-823 ms; "Per progetto"
// = 1.119 item nel DOM, rebuild 1,9-2,4 s; filtro data manuale = 2.357 item
// caricati, 1.119 nel DOM, render 4,2 s. Su Firefox debole questi numeri
// diventano blocchi di secondi + churn DOM ad ogni pan/zoom (memoria saturata).
// Contromisure: bucket più larghi sulle viste ampie (meno celle), una sola
// barra per cella (progetti resi come gradiente CSS, non item separati),
// densità valutata anche con filtro data manuale, aggregazione "Per progetto",
// e aggiornamento del DataSet senza destroy/ricrea di vis-timeline.
const TL_HEATMAP_THRESHOLD = 250;
const TL_DETAIL_LOAD_BUDGET = 600;

// Larghezza bucket heatmap: 7gg fino a 45gg di vista, 14gg fino a 120gg,
// 28gg (4 settimane) oltre. Tiene il numero di celle visibili ~<=8-9 per
// risorsa: con 28 risorse attive significa ~200-250 celle invece delle 364
// settimanali. 28 (e non 30) perché la griglia backend è ancorata al lunedì
// 2020-01-06: 7/14/28 sono multipli esatti di settimana, quindi i bucket
// restano stabili su qualunque finestra (id stabili → refresh incrementale).
function tlHeatmapBucketDays(spanDays) {
  const d = Math.max(1, Math.round(Number(spanDays) || 1));
  if (d <= 45) return 7;
  if (d <= 120) return 14;
  return 28;
}

// Pad di prefetch proporzionale (~75% della vista, floor 45gg = vista
// settimana, tetto 60gg). Estratto per riusarlo nel refresh in-place.
function tlTimelinePadDays(_spanDays) {
  return Math.min(60, Math.max(45, Math.round(_spanDays * 0.75)));
}

// Limiti data impostati a mano nella sidebar (input date `f-from`/`f-to`).
// Devono valere come limite ESTERNO della finestra fetch, non come unica
// finestra: prima il ramo `_userSetDate` caricava tutto il periodo in
// dettaglio saltando del tutto il controllo densità/heatmap.
function _tlDateBoundsFromFilters() {
  const fp = getFilterParams();
  const parse = (v, endOfDay) => {
    if (!v) return null;
    const s = String(v);
    const iso = s.length === 10 ? s + (endOfDay ? 'T23:59:59' : 'T00:00:00') : s;
    const d = new Date(iso);
    return isNaN(d.getTime()) ? null : d;
  };
  return { from: parse(fp.from_date, false), to: parse(fp.to_date, true) };
}

// Intersezione [start,end] ∩ filtri data. Ritorna null se non c'è overlap
// (in quel caso il chiamante evita il fetch e mostra la vista vuota).
function _tlClampWindow(start, end, bounds) {
  const b = bounds || _tlDateBoundsFromFilters();
  let s = new Date(start), e = new Date(end);
  if (b.from && s.getTime() < b.from.getTime()) s = new Date(b.from);
  if (b.to && e.getTime() > b.to.getTime()) e = new Date(b.to);
  if (!(e.getTime() > s.getTime())) return null;
  return { start: s, end: e };
}

// Sceglie il pad di dettaglio con la stessa logica a tier decrescenti del
// render iniziale (pad proporzionale -> 10gg -> 3gg), fermandosi al primo che
// resta sotto il budget. Usato sia dal render sia dal refresh in-place, così il
// pan non ricarica mai una finestra più densa del previsto.
// v3.5.0-alpha.172.292 — Budget PROPORZIONALE alla vista (15 item/giorno,
// minimo 250, tetto 600): una vista da 2 settimane non deve caricare 100gg di
// dati (567 item misurati) solo perché sotto il vecchio tetto fisso 600. Così
// resta in dettaglio leggero (pad 10 → ~91 item) e su Firefox non rianima
// centinaia di item per un pan di pochi giorni.
async function tlPickDetailWindow(baseWin, bounds, padTiers) {
  const tiers = (padTiers && padTiers.length) ? padTiers : [10, 3];
  const spanDays = Math.max(1, Math.round((new Date(baseWin.end) - new Date(baseWin.start)) / 86400000));
  const budget = Math.min(TL_DETAIL_LOAD_BUDGET, Math.max(250, Math.round(spanDays * 15)));
  for (let i = 0; i < tiers.length; i++) {
    const pad = tiers[i];
    const w = _tlClampWindow(
      new Date(new Date(baseWin.start).getTime() - pad * 86400000),
      new Date(new Date(baseWin.end).getTime() + pad * 86400000),
      bounds
    );
    if (!w) return null;
    const isLast = i === tiers.length - 1;
    let count = null;
    try {
      const qs = buildQS({ from_date: w.start.toISOString(), to_date: w.end.toISOString() });
      const c = await api('GET', '/planning/api/bookings/count' + (qs ? '?' + qs : ''));
      count = (c && c.count) || 0;
    } catch (_) {
      // Conteggio non disponibile: usa questo tier ma senza count affidabile.
      // Il chiamante resterà in dettaglio (comportamento storico).
      return { start: w.start, end: w.end, pad, count: null };
    }
    // v3.5.0-alpha.172.293 — Anche l'ultimo tier espone il count: serve al
    // render per decidere heatmap sul carico REALE (vista+pad), non sui soli
    // item visibili. Prima l'ultimo tier usciva senza conteggio e una vista
    // mese da 248 visibili caricava 373 booking in dettaglio (Firefox:
    // working set fino a ~4,6 GB prima del GC).
    if (isLast || count <= budget) {
      return { start: w.start, end: w.end, pad, count };
    }
  }
  return null;
}

// v3.5.0-alpha.172.292 — Heatmap "Per progetto": una riga per progetto (le
// righe API sono già aggregate per progetto × bucket, senza job_id) e una
// barra per bucket. Prima la vista "Per progetto" non era eleggibile alla
// heatmap e caricava 1.519 item di dettaglio su 210gg (1.119 nel DOM).
// Il drill-down su una cella forza il dettaglio sul singolo bucket, dove
// tornano le righe job della vista Per progetto.
function tlBuildProjectHeatmap(rows, bucketDays) {
  const bucketSpanMs = bucketDays * 86400000;
  const cells = new Map();
  for (const r of (rows || [])) {
    const label = r.project_label || 'Interno';
    const key = label + '|' + r.bucket_start;
    let c = cells.get(key);
    if (!c) { c = { label, bucket_start: r.bucket_start, hours: 0, count: 0 }; cells.set(key, c); }
    c.hours += r.hours || 0;
    c.count += r.count || 0;
  }
  const labels = Array.from(new Set(Array.from(cells.values()).map(c => c.label)))
    .sort((a, b) => a.localeCompare(b, 'it', { sensitivity: 'base' }));
  // v3.5.0-alpha.172.292 — Group id STABILE per etichetta progetto (non più
  // indice progressivo): così su pan il set di group resta invariato e gli
  // item sovrapposti mantengono lo stesso id → aggiornamento incrementale.
  const groupIdOf = (label) => 'ph-' + encodeURIComponent(label);
  const groups = labels.map((label, i) => ({
    id: groupIdOf(label),
    order: i,
    content: `<b>${escapeHtml(label)}</b>`,
    className: 'tl-heat-project',
  }));
  const items = [];
  for (const c of cells.values()) {
    const startMs = new Date(c.bucket_start + 'T00:00:00').getTime();
    items.push({
      id: 'hm-' + groupIdOf(c.label) + '-' + c.bucket_start,
      group: groupIdOf(c.label),
      start: new Date(startMs).toISOString(),
      end: new Date(startMs + bucketSpanMs).toISOString(),
      type: 'range',
      className: 'tl-heat-cell',
      content: `<div style="line-height:1.1;text-align:center;"><b>${Math.round(c.hours)}h</b></div>`,
      title: `${escapeHtml(c.label)}: ${Math.round(c.hours)}h (${c.count} lavorazioni)\nPeriodo dal ${c.bucket_start} (${bucketDays}gg)\nClicca per il dettaglio`,
      style: `background:${_tlHashColor(c.label)}; opacity:0.88; border:1px solid rgba(255,255,255,0.25); color:#fff; font-weight:700; border-radius:3px;`,
      _heat: { project_label: c.label, bucket_start: c.bucket_start, bucket_days: bucketDays },
    });
  }
  return { items, groups };
}

// Refresh heatmap in-place: nessun tlInstance.destroy(), nessuna nuova istanza
// vis/Hammer. Sostituisce solo gli item 'hm-' con quelli della nuova finestra
// (i background/milestone restano), aggiorna i group solo in modalità
// Per progetto (dove possono comparire/scomparire progetti).
async function _tlRefreshHeatmapInPlace() {
  if (!window._tlHeatmapMode || !tlInstance || !window._tlItemsDS) return false;
  const inst = tlInstance;
  const win = inst.getWindow();
  const spanDays = Math.max(1, Math.round((new Date(win.end) - new Date(win.start)) / 86400000));
  const padDays = tlTimelinePadDays(spanDays);
  const bucketDays = tlHeatmapBucketDays(spanDays);
  const bucketChanged = window._tlHeatmapBucketDays !== bucketDays;
  const w = _tlClampWindow(
    new Date(new Date(win.start).getTime() - padDays * 86400000),
    new Date(new Date(win.end).getTime() + padDays * 86400000),
    _tlDateBoundsFromFilters()
  );
  if (!w) return false;
  // v3.5.0-alpha.172.292 — Se la finestra calcolata è la stessa già caricata
  // non serve rifetchare (evita refresh inutili da micro-rangechanged).
  if (window._tlLoadedFrom && window._tlLoadedTo && window._tlHeatmapBucketDays === bucketDays) {
    const dFrom = Math.abs(w.start.getTime() - new Date(window._tlLoadedFrom).getTime());
    const dTo = Math.abs(w.end.getTime() - new Date(window._tlLoadedTo).getTime());
    if (dFrom < 3600000 && dTo < 3600000) return true;
  }
  const qs = buildQS({ from_date: w.start.toISOString(), to_date: w.end.toISOString(), bucket_days: bucketDays });
  const rows = await api('GET', '/planning/api/bookings/heatmap?' + qs);
  if (tlInstance !== inst || !window._tlItemsDS) return false;
  let newItems = [];
  let newGroups = null;
  if (window._tlGroupBy === 'project') {
    const built = tlBuildProjectHeatmap(rows, bucketDays);
    newItems = built.items;
    newGroups = built.groups;
  } else {
    newItems = tlBuildHeatmapItems(rows, bucketDays);
  }
  const ds = window._tlItemsDS;
  const oldHeat = ds.get().filter(it => it && typeof it.id === 'string' && it.id.startsWith('hm-'));
  const oldById = new Map(oldHeat.map(it => [it.id, it]));
  const newById = new Map(newItems.map(it => [it.id, it]));
  let groupsChanged = false;
  if (newGroups) {
    const gds = window._tlGroupsDS;
    if (gds) {
      const next = window._tlMilestoneGroup ? [window._tlMilestoneGroup, ...newGroups] : newGroups;
      const oldIds = gds.getIds().slice().sort().join('|');
      const newIds = next.map(g => g.id).slice().sort().join('|');
      if (oldIds !== newIds) { gds.clear(); gds.add(next); groupsChanged = true; }
    }
    window._tlHeatmapGroups = newGroups;
  }
  if (bucketChanged || groupsChanged) {
    // Granularità (zoom) o set di progetti cambiato: sostituzione completa.
    // Evento raro e comunque limitato a poche decine/centinaia di celle.
    if (oldHeat.length) ds.remove(oldHeat.map(it => it.id));
    if (newItems.length) ds.add(newItems);
  } else {
    // v3.5.0-alpha.172.292 — Aggiornamento INCREMENTALE: il pan aggiunge/
    // rimuove solo le celle entrate/uscite dalla finestra. Prima clear+add
    // ricreava tutti i ~200 item (443 ms misurati); così il costo scende al
    // delta (~50-70 celle). `toUpdate` copre i bucket di bordo le cui ore
    // cambiano perché la finestra fetch li taglia in modo diverso.
    const toRemove = oldHeat.filter(it => !newById.has(it.id)).map(it => it.id);
    const toAdd = newItems.filter(it => !oldById.has(it.id));
    const toUpdate = newItems.filter(it => {
      const old = oldById.get(it.id);
      if (!old) return false;
      return old.start !== it.start || old.end !== it.end ||
             old.content !== it.content || old.title !== it.title || old.group !== it.group;
    });
    if (toRemove.length) ds.remove(toRemove);
    if (toAdd.length) ds.add(toAdd);
    if (toUpdate.length) ds.update(toUpdate);
  }
  window._tlHeatmapRows = rows;
  window._tlHeatmapBucketDays = bucketDays;
  window._tlLoadedFrom = w.start;
  window._tlLoadedTo = w.end;
  window._tlLoadedPad = padDays;
  return true;
}

// Refresh dettaglio in-place (solo vista Risorsa: in Per progetto i group
// dipendono dai job caricati, quindi si passa dal render completo). Mantiene
// background/timbrature/milestone già presenti e sostituisce solo gli item
// booking ('aN'). Evita il destroy/ricrea di vis su ogni pan.
async function _tlRefreshDetailInPlace() {
  if (window._tlHeatmapMode || window._tlGroupBy === 'project' || !tlInstance || !window._tlItemsDS) return false;
  const inst = tlInstance;
  const win = inst.getWindow();
  const spanDays = Math.max(1, Math.round((new Date(win.end) - new Date(win.start)) / 86400000));
  const bounds = _tlDateBoundsFromFilters();
  // v3.5.0-alpha.172.292 — Se nel frattempo la vista è tornata densa (es.
  // zoom-out dopo un drill-down da heatmap), non restare in dettaglio: il
  // render completo rivaluta la soglia e passa all'aggregazione.
  const visW = _tlClampWindow(win.start, win.end, bounds);
  if (visW) {
    try {
      const vQs = buildQS({ from_date: visW.start.toISOString(), to_date: visW.end.toISOString() });
      const vRes = await api('GET', '/planning/api/bookings/count' + (vQs ? '?' + vQs : ''));
      if (((vRes && vRes.count) || 0) > TL_HEATMAP_THRESHOLD) return false;
    } catch (_) {}
  }
  const picked = await tlPickDetailWindow(win, bounds, [tlTimelinePadDays(spanDays), 10, 3]);
  if (!picked) return false;
  // Stessa finestra già caricata → niente da rifetchare.
  if (window._tlLoadedFrom && window._tlLoadedTo) {
    const dFrom = Math.abs(picked.start.getTime() - new Date(window._tlLoadedFrom).getTime());
    const dTo = Math.abs(picked.end.getTime() - new Date(window._tlLoadedTo).getTime());
    if (dFrom < 3600000 && dTo < 3600000) return true;
  }
  const qs = buildQS({ from_date: picked.start.toISOString(), to_date: picked.end.toISOString() });
  let fetched = await api('GET', '/planning/api/bookings' + (qs ? '?' + qs : ''));
  if (tlInstance !== inst || !window._tlItemsDS) return false;
  fetched = filterBookingsByTimeRange(fetched, getTimeRangeFilter());
  fetched = filterBookingsHideNotDone(fetched);
  fetched = filterBookingsByState(fetched);
  let newItems = fetched.map(tlBookingToItem).filter(i => i.group);
  newItems = tlFilterItemsByLavorazione(newItems, fetched);
  const bArr = window._tlBookingsArr;
  if (bArr) { bArr.length = 0; bArr.push(...fetched); }
  window._tlBookings = bArr || fetched;
  const iArr = window._tlItemsArr;
  if (iArr) { iArr.length = 0; iArr.push(...newItems); }
  // v3.5.0-alpha.172.292 — Incrementale anche nel dettaglio: gli assignment
  // sovrapposti mantengono lo stesso id ('aN'), quindi si rimuovono solo quelli
  // usciti e si aggiungono solo quelli entrati. Background/timbrature/
  // milestone restano intatti.
  const ds = window._tlItemsDS;
  const oldBook = ds.get().filter(it => it && (it.booking_id || (typeof it.id === 'string' && it.id.startsWith('a'))));
  const oldById = new Map(oldBook.map(it => [it.id, it]));
  const newById = new Map(newItems.map(it => [it.id, it]));
  const toRemove = oldBook.filter(it => !newById.has(it.id)).map(it => it.id);
  const toAdd = newItems.filter(it => !oldById.has(it.id));
  const toUpdate = newItems.filter(it => {
    const old = oldById.get(it.id);
    if (!old) return false;
    return old.start !== it.start || old.end !== it.end ||
           old.content !== it.content || old.title !== it.title || old.group !== it.group;
  });
  if (toRemove.length) ds.remove(toRemove);
  if (toAdd.length) ds.add(toAdd);
  if (toUpdate.length) ds.update(toUpdate);
  window._tlLoadedFrom = picked.start;
  window._tlLoadedTo = picked.end;
  window._tlLoadedPad = picked.pad;
  return true;
}

async function tlRefreshInPlace() {
  if (typeof _tlRendering !== 'undefined' && _tlRendering) return false;
  if (window._tlInPlaceBusy) { window._tlInPlacePending = true; return true; }
  window._tlInPlaceBusy = true;
  try {
    return window._tlHeatmapMode ? await _tlRefreshHeatmapInPlace() : await _tlRefreshDetailInPlace();
  } finally {
    window._tlInPlaceBusy = false;
    // Se durante il fetch è arrivato un altro rangechanged, riesegui sul
    // window aggiornato: altrimenti l'ultima vista potrebbe restare senza
    // dati al bordo (il timer successivo è già stato consumato).
    if (window._tlInPlacePending) {
      window._tlInPlacePending = false;
      try { await tlRefreshInPlace(); } catch (_) { renderTimeline(true); }
    }
  }
}

async function renderTimeline(preserveWindow=false) {
  // v3.5.0-alpha.172.290 — vis-timeline servita da /static/vendor: scaricata
  // solo al primo ingresso reale nella vista (prima: <script> CDN su ogni
  // apertura di /planning). Se la vista non è aperta (refresh da mutazione
  // in background) non forziamo il download: non c'è nulla da mostrare.
  if (typeof vis === 'undefined') {
    const tabActive = document.querySelector('.pl-tab.active')?.dataset.view === 'timeline';
    if (!tabActive) return;
    const host = document.getElementById('tl-host');
    if (host) host.innerHTML = '<div style="padding:32px;text-align:center;">⏳ Caricamento timeline…</div>';
    try { await mfEnsureScript(VENDOR_VIS_JS); }
    catch (e) {
      if (host) host.innerHTML = '<div class="color-rose" style="padding:32px;text-align:center;">⚠️ Impossibile caricare la libreria della timeline. Ricarica la pagina.</div>';
      return;
    }
  }
  // v3.5.0-alpha.172.291 — Coalescing: max 1 rebuild in corso + 1 in coda.
  // Prima ogni chiamata si incatenava su _tlRenderQueue senza limite: durante
  // pan/zoom veloci (e su Firefox, dove un rebuild dura secondi) la coda
  // cresceva e ogni voce rifaceva fetch+destroy+ricrea DOM completo → picchi
  // di memoria/CPU che si accumulavano fino a saturare il browser. Ora le
  // richieste che arrivano durante un rebuild confluiscono in UNA sola
  // (l'ultima vince) e vengono servite subito dopo, sul range corrente.
  if (_tlRendering) {
    const p = _tlPendingRerender || (_tlPendingRerender = { preserve: false, resolvers: [] });
    if (preserveWindow) p.preserve = true;
    return new Promise(res => p.resolvers.push(res));
  }
  _tlRendering = true;
  return (async () => {
    let preserve = preserveWindow;
    let settleAfterNext = null; // resolver della coda, risolti DOPO il rebuild che li serve
    try {
      for (;;) {
        try { await _doRenderTimeline(preserve); } catch (_) {}
        if (settleAfterNext) { settleAfterNext(); settleAfterNext = null; }
        const pend = _tlPendingRerender;
        if (!pend) break;
        _tlPendingRerender = null;
        preserve = preserve || pend.preserve;
        settleAfterNext = () => pend.resolvers.forEach(r => r());
      }
    } finally {
      _tlRendering = false;
      if (settleAfterNext) settleAfterNext();
    }
  })();
}

async function _doRenderTimeline(preserveWindow=false) {
  const host = document.getElementById('tl-host');
  const savedWin = (preserveWindow && tlInstance) ? tlInstance.getWindow() : null;
  // v3.5.0-alpha.14: cleanup aggressivo per evitare l'effetto "timeline
  // duplicata sopra/sotto" segnalato post bulk-delete. La sequenza è:
  // 1) destroy istanza vis (rilascia eventi + DOM children gestiti)
  // 2) reset window._tlInstance (era residuo lasciato dal vecchio render)
  // 3) svuota innerHTML del host
  // 4) rimuovi anche qualsiasi `.vis-timeline` orfano nel parent (race da
  //    renderTimeline chiamata in parallelo)
  if (tlInstance) {
    try { tlInstance.destroy(); } catch(_) {}
    tlInstance = null;
  }
  if (window._tlInstance) {
    try { window._tlInstance.destroy(); } catch(_) {}
    window._tlInstance = null;
  }
  // v3.5.0-alpha.42: reset sticky-selection cache (la nuova istanza vis-timeline
  // ha selezione vuota; qualunque prev rimasta sarebbe stale e indurrebbe
  // setSelection su id non più validi al primo click).
  window._tlPrevSelection = [];
  window._tlSuppressSelect = false;
  // v3.5.0-alpha.44.1: reset cache rangechanged dedup (nuova istanza)
  window._tlLastRangeSig = null;
  if (window._tlHeatTimer) { clearTimeout(window._tlHeatTimer); window._tlHeatTimer = null; }
  host.innerHTML = '';
  // Rimuovi container vis orfani che potrebbero essere stati lasciati da
  // un destroy parziale (vis-timeline 7.7 talvolta lascia .vis-timeline
  // siblings se il host è stato detached/reattached).
  const stale = host.parentElement && host.parentElement.querySelectorAll('.vis-timeline');
  if (stale && stale.length) {
    stale.forEach(el => { if (!host.contains(el)) el.remove(); });
  }
  // Track mouse per posizionare context menu
  // v3.5.0-alpha.172.281 — HOTFIX memory/listener leak: questo listener veniva
  // ri-aggiunto ad OGNI render (renderTimeline gira ad ogni zoom/pan/filtro)
  // senza mai rimuovere i precedenti, perché `host` (id="tl-host") è lo
  // stesso nodo DOM riusato in continuazione (solo innerHTML viene svuotato,
  // non l'elemento stesso) — gli ascoltatori si accumulavano illimitatamente
  // per tutta la sessione (16 aggiunti in 8 render misurato in test), sempre
  // più lento e meno reattivo più a lungo si usa il planning. Guardia
  // idempotente one-shot, stesso pattern già usato da tlBindKeyboardScroll
  // qualche riga sopra per lo stesso identico problema sul listener 'wheel'.
  if (!host._tlMousemoveBound) {
    host._tlMousemoveBound = true;
    // α.172.291: handler module-level (vedi _tlHostTrackMouse) per non
    // trattenere lo scope di questa generazione (era l'anchor del leak).
    host.addEventListener('mousemove', _tlHostTrackMouse);
  }

  // Cleanup listener Shift+drag precedente (versioni passate)
  if (window._tlCreateHandler) {
    document.removeEventListener('mousedown', window._tlCreateHandler, true);
    window._tlCreateHandler = null;
  }
  // v3.5.0-alpha.172.275 — Scoping temporale del fetch booking sulla vista
  // resource-timeline. Prima di questo fix la query non aveva MAI un limite
  // data di default (solo se l'utente impostava manualmente il filtro
  // sidebar #f-from/#f-to): con lo storico reale (centinaia/migliaia di
  // booking) il fetch caricava TUTTO lo storico ad ogni render, e
  // vis-timeline doveva fare layout (stacking) su tutti gli item anche
  // fuori dalla finestra visibile → freeze/scroll pesante crescente col
  // volume dati (vedi memoria feedback_vis_timeline_quirks). Fix: se
  // l'utente non ha già un filtro data esplicito, deriviamo from/to dalla
  // finestra visibile + padding (stesso pattern già usato per
  // ferie/timbrature qui sotto) e la ri-deriviamo su pan/zoom quando ci si
  // avvicina al bordo caricato (vedi tlMaybeRefetchWindow in rangechanged).
  const _tlBaseWin = savedWin || tlWindowFor(tlZoom, new Date());
  // v3.5.0-alpha.172.276 — Drill-down da cella heatmap: forza dettaglio ma
  // con padding minimo (era 45gg fissi anche qui → la vista dettaglio
  // ripartiva su una finestra larga ~3 mesi, densa quanto quella aggregata
  // di partenza, vanificando lo scopo del drill-down). Padding normale solo
  // per la navigazione libera (permette pan/zoom senza rifetch ad ogni scroll).
  // v3.5.0-alpha.172.277 — HOTFIX: la soglia heatmap veniva calcolata sulla
  // finestra PADDATA (±45gg), non su quella visibile. Risultato: zoom
  // settimana con padding esteso finiva comunque sopra soglia → si perdeva
  // il dettaglio anche a zoom stretto (bug segnalato da Matteo). Ora la
  // densità si valuta SOLO sulla finestra realmente visibile (_tlBaseWin);
  // il padding per il prefetch è poi scelto a tier decrescenti (45→10→3gg)
  // fermandosi al primo tier che non fa esplodere il conteggio, così il
  // buffer di pan non trascina dentro mesi densi non richiesti.
  // v3.5.0-alpha.172.292 — Il controllo densità ora si applica SEMPRE, anche
  // con filtro data manuale: prima `_userSetDate` lo saltava del tutto e
  // caricava l'intero periodo in dettaglio (misurato: 2.357 item, 1.119 nel
  // DOM, 4,2 s di render). Le date manuali sono un limite ESTERNO della
  // finestra: fetch = vista±pad ∩ filtro.
  const _spanDays = Math.max(1, Math.round((_tlBaseWin.end - _tlBaseWin.start) / 86400000));
  const _padWide = tlTimelinePadDays(_spanDays);
  const _bucketDays = tlHeatmapBucketDays(_spanDays);
  const _padTiers = [_padWide, 10, 3];
  const _dateBounds = _tlDateBoundsFromFilters();
  window._tlHeatmapMode = false;
  window._tlHeatmapGroups = null;
  window._tlHeatmapRows = [];
  let bookings = [];
  let items = [];
  let _tlLoadedFrom = null, _tlLoadedTo = null;
  let _tlLoadedPad = null; // v3.5.0-alpha.172.278 — pad EFFETTIVO usato per il fetch,
  // serve al margine anti-loop in rangechanged (vedi fix sotto: il margine
  // fisso 10gg era più largo del pad minimo 3gg → ogni render si credeva
  // "al bordo" e rifetchava all'infinito, timeline mai renderizzata).
  let qs = null;

  const _visWin = _tlClampWindow(_tlBaseWin.start, _tlBaseWin.end, _dateBounds);

  // v3.5.0-alpha.172.293 — Helper unico per la vista aggregata. Prima il
  // blocco heatmap esisteva solo nel ramo "visibile denso"; ora serve anche
  // quando è denso il CARICO con padding (mese: 248 visibili → 373 booking
  // caricati). Tenerlo in un solo punto evita divergenze tra i due trigger.
  const loadHeatmapView = async (densityCount) => {
    const w = _tlClampWindow(
      new Date(new Date(_tlBaseWin.start).getTime() - _padWide * 86400000),
      new Date(new Date(_tlBaseWin.end).getTime() + _padWide * 86400000),
      _dateBounds
    );
    if (!w) return false;
    // v3.5.0-alpha.172.292 — Heatmap anche in vista "Per progetto", dove
    // prima era disabilitata per design: una vista multi-mese Per progetto
    // caricava 1.519 item di dettaglio (1.119 nel DOM, render 2 s). Ora le
    // righe aggregate per progetto diventano una riga per progetto e una
    // barra per bucket; il drill-down su una cella riporta al dettaglio job.
    window._tlHeatmapMode = true;
    window._tlHeatmapBucketDays = _bucketDays;
    _tlLoadedFrom = w.start; _tlLoadedTo = w.end; _tlLoadedPad = _padWide;
    const hmQs = buildQS({
      from_date: w.start.toISOString(), to_date: w.end.toISOString(),
      bucket_days: _bucketDays,
    });
    let hmRows = [];
    try { hmRows = await api('GET', '/planning/api/bookings/heatmap?' + hmQs); } catch (_) {}
    window._tlHeatmapRows = hmRows;
    window._tlBookings = [];
    if (window._tlGroupBy === 'project') {
      const built = tlBuildProjectHeatmap(hmRows, _bucketDays);
      items = built.items;
      window._tlHeatmapGroups = built.groups;
    } else {
      items = tlBuildHeatmapItems(hmRows, _bucketDays);
    }
    if (!window._tlHeatmapToastShown) {
      window._tlHeatmapToastShown = true;
      if (typeof toast === 'function') {
        const _modeLbl = window._tlGroupBy === 'project' ? 'per progetto ' : '';
        toast(`📊 Periodo denso (${densityCount || 0} lavorazioni): vista aggregata ${_modeLbl}a ${_bucketDays} giorni. Clicca una cella per il dettaglio.`, 'info', 7000);
      }
    }
    return true;
  };

  if (window._tlForceDetail) {
    window._tlForceDetail = false; // one-shot: consumato, torna auto-detect al prossimo render
    const w = _tlClampWindow(
      new Date(new Date(_tlBaseWin.start).getTime() - 3 * 86400000),
      new Date(new Date(_tlBaseWin.end).getTime() + 3 * 86400000),
      _dateBounds
    );
    if (w) {
      _tlLoadedFrom = w.start; _tlLoadedTo = w.end; _tlLoadedPad = 3;
      qs = buildQS({from_date: w.start.toISOString(), to_date: w.end.toISOString()});
    }
  } else {
    // Densità valutata sulla finestra VISIBILE per il fast-path: una settimana
    // densa deve comunque aggregare subito, senza prima scegliere il padding.
    let _estCount = 0;
    if (_visWin) {
      try {
        const cQs = buildQS({from_date: _visWin.start.toISOString(), to_date: _visWin.end.toISOString()});
        const cRes = await api('GET', '/planning/api/bookings/count' + (cQs ? '?'+cQs : ''));
        _estCount = (cRes && cRes.count) || 0;
      } catch (_) {}
    }

    let _heatmapLoaded = false;
    if (_visWin && _estCount > TL_HEATMAP_THRESHOLD) {
      _heatmapLoaded = await loadHeatmapView(_estCount);
    }
    if (!_heatmapLoaded) {
      // Sotto soglia sulla vista, ma il buffer di pan (padding) potrebbe
      // comunque essere denso: tier decrescenti finché il fetch resta leggero.
      // α.172.291: tier proporzionali (_padWide/10/3) e budget più alto per il
      // DETTAGLIO caricato (600 vs 250): il buffer di pan resta largo e la
      // maggior parte di zoom-out non scatena rebuild.
      const picked = await tlPickDetailWindow(_tlBaseWin, _dateBounds, _padTiers);
      if (picked) {
        // v3.5.0-alpha.172.293 — La soglia va valutata anche sul CARICO
        // REALE, non solo sui visibili: marzo 2026 ha 248 assegnazioni
        // visibili ma il pad 10 ne carica 373; su Firefox il dettaglio
        // portava il working set a ~4,6 GB prima del GC, con UI lenta.
        // Se il carico supera la soglia si aggrega subito; il drill-down
        // su una cella resta disponibile per il dettaglio puntuale.
        if (picked.count != null && picked.count > TL_HEATMAP_THRESHOLD) {
          _heatmapLoaded = await loadHeatmapView(picked.count);
        }
        if (!_heatmapLoaded) {
          _tlLoadedFrom = picked.start; _tlLoadedTo = picked.end; _tlLoadedPad = picked.pad;
          qs = buildQS({from_date: _tlLoadedFrom.toISOString(), to_date: _tlLoadedTo.toISOString()});
        }
      }
    }
  }
  window._tlLoadedFrom = _tlLoadedFrom;
  window._tlLoadedTo = _tlLoadedTo;
  window._tlLoadedPad = _tlLoadedPad;

  if (!window._tlHeatmapMode) {
    bookings = qs
      ? await api('GET', '/planning/api/bookings' + (qs ? '?' + qs : ''))
      : [];
    // alpha.38: filtro fascia oraria client-side (non gestito dal backend per
    // evitare strftime SQL platform-specific)
    bookings = filterBookingsByTimeRange(bookings, getTimeRangeFilter());
    // v3.5.0-alpha.56: filtro client-side "nascondi non fatte"
    bookings = filterBookingsHideNotDone(bookings);
    bookings = filterBookingsByState(bookings);
    window._tlBookings = bookings; // espongo per tlbOpenEdit (multi-row precarica)
    items = bookings.map(tlBookingToItem).filter(i => i.group);
    // v3.5.0-alpha.21: vista "Per progetto" → re-mappa group da resource_id a 'j'+job_id
    if (window._tlGroupBy === 'project') {
      items = tlRemapItemsForProjectMode(items, bookings);
    }
    // v3.5.0-alpha.172.281 — Filtro tipo-lavorazione (sidebar "Tipo lavorazione")
    items = tlFilterItemsByLavorazione(items, bookings);
  }

  // E3 v3.4.17: fetch ferie/festività/weekend come background items
  const _winForUnav = savedWin || tlWindowFor(tlZoom, new Date());
  const winFrom = new Date(_winForUnav.start); winFrom.setDate(winFrom.getDate() - 30);
  const winTo = new Date(_winForUnav.end); winTo.setDate(winTo.getDate() + 60);
  const fmtD = d => d.toISOString().substring(0,10);
  let unavParams = `from_date=${fmtD(winFrom)}&to_date=${fmtD(winTo)}&include_holidays=true&include_weekends=false`;
  const fp = getFilterParams();
  // α.172.300 — l'endpoint accetta UNA risorsa: con un elenco rispondeva 422 e
  // ferie/festività sparivano. Con più risorse si scarica tutto e filtrano le righe.
  if (fp.resource_id && !String(fp.resource_id).includes(',')) unavParams += `&resource_id=${fp.resource_id}`;
  let unavailabilities = [];
  try { unavailabilities = await api('GET', '/planning/api/unavailabilities?'+unavParams); } catch(_) {}
  window._tlUnavailabilities = unavailabilities;
  // v3.5.0-alpha.24: tooltip arricchito su ferie/malattia/festività con
  // periodo, durata in giorni, risorsa (se applicabile) e motivo.
  const _kindLbl = {vacation:'Ferie', sick:'Malattia', holiday:'Festività', weekend:'Weekend', other:'Non disponibile'};
  const _kindIcon = {vacation:'🏖', sick:'🏥', holiday:'🎉', weekend:'🛌', other:'⏸'};
  const _fmtDay = (iso) => new Date(iso+'T12:00:00').toLocaleDateString('it-IT', {weekday:'short', day:'numeric', month:'short', year:'numeric'});
  const _resourceName = (rid) => {
    if (!rid) return '';
    const r = (RESOURCES_SEED || []).find(x => x.id === rid);
    return r ? r.name : '#'+rid;
  };
  const bgItems = unavailabilities.map(u => {
    const lbl = _kindLbl[u.kind] || u.kind;
    const icon = _kindIcon[u.kind] || '';
    const sd = new Date(u.start_date + 'T00:00:00');
    const ed = new Date(u.end_date + 'T00:00:00');
    const days = Math.round((ed - sd) / 86400000) + 1;
    const range = (u.start_date === u.end_date)
      ? _fmtDay(u.start_date)
      : `${_fmtDay(u.start_date)} → ${_fmtDay(u.end_date)} (${days} giorni)`;
    const resLine = (u.kind !== 'holiday' && u.resource_id)
      ? `\n👤 ${_resourceName(u.resource_id)}` : '';
    const reason = u.reason ? `\n📝 ${u.reason}` : '';
    const status = u.status === 'pending' ? '\n⏳ In attesa di approvazione' : '';
    return {
      id: 'u-' + u.id,
      group: u.resource_id,
      start: u.start_date + 'T00:00:00',
      end: u.end_date + 'T23:59:59',
      type: 'background',
      className: 'tl-bg-' + u.kind,
      title: `${icon} ${lbl}\n${range}${resLine}${reason}${status}`,
      _kind: u.kind,
    };
  });
  // v3.4.32.1: distinzione tra hard block (ferie/malattia operatore = persona
  // non disponibile) e soft block festività (giorno festivo nazionale = lavoro
  // possibile ma con maggiorazione → workflow overtime + approvazione).
  // Weekend resta soft (passa direttamente con maggiorazione).
  bgItems.forEach(b => {
    b._blocking_hard = ['vacation','sick'].includes(b._kind);
    b._blocking_soft = (b._kind === 'holiday');
    // Manteniamo _blocking per back-compat con codice esistente che lo legge
    b._blocking = b._blocking_hard;
  });

  // v3.5.0-alpha.111.12 — Heatmap reintrodotta come overlay sulla label
  // risorsa (abs-positioned bottom strip), NON background items.
  // Vedi tlBuildResourceGroups injection inside cell.

  // v3.4.22 cantiere C: overlay timbrature TimePunch sopra le righe risorsa.
  // Visibile in modo sottile per non disturbare i booking pianificati.
  // v3.5.0-alpha.23: toggle per visualizzazione (default ON, ombra leggera).
  let punchItems = [];
  const _prefsP = (typeof tlPrefsLoad === 'function') ? tlPrefsLoad() : { show_punches: true };
  if (_prefsP.show_punches !== false) {
    try {
      const pParams = `from_date=${fmtD(winFrom)}&to_date=${fmtD(winTo)}`;
      const punches = await api('GET', '/hr/api/punches?' + pParams);
      punchItems = (punches || []).filter(p => p.end_datetime).map(p => {
        const kind = p.kind || 'shift';
        const colorMap = {shift:'#10b981', overtime:'#fb923c', break:'#fbbf24', sick:'#f87171', leave:'#c084fc', idle:'#9ca3af'};
        const color = colorMap[kind] || '#10b981';
        return {
          id: 'tp-' + p.id,
          group: p.resource_id,
          start: p.start_datetime,
          end: p.end_datetime,
          type: 'background',
          className: 'tl-bg-punch tl-bg-punch-' + kind,
          title: `Timbratura · ${p.kind_label || kind}\n${new Date(p.start_datetime).toLocaleString('it-IT', {dateStyle:'short', timeStyle:'short'})} → ${new Date(p.end_datetime).toLocaleString('it-IT', {dateStyle:'short', timeStyle:'short'})}\n⏱ ${p.duration_h}h`,
          // v3.5.0-alpha.23: "solo un'ombra leggera" — opacità ridotta
          // (10% sfondo, 20% bordo) per non distrarre dalla pianificazione.
          style: `background:linear-gradient(180deg, ${color}10 0%, ${color}1a 100%); border-bottom:1px dotted ${color}50;`,
        };
      });
    } catch(_) {}
  }

  const win = savedWin || tlWindowFor(tlZoom, new Date());
  // v3.5.0-alpha.172.292 — In heatmap "Per progetto" i group arrivano dalle
  // righe aggregate (una riga per progetto), non dai booking: in questa
  // modalità `bookings` è vuoto (nessun fetch di dettaglio).
  let groups;
  if (window._tlHeatmapMode && window._tlGroupBy === 'project') {
    groups = (window._tlHeatmapGroups || []).slice();
  } else {
    groups = tlBuildGroups(bookings, win.start, win.end);
  }
  if (!groups.length) {
    host.innerHTML = '<div class="pl-empty">Nessuna risorsa con i filtri attuali</div>';
    return;
  }
  // v3.5.0-alpha.66.14.1: auto-on light mode prima del rendering quando
  // dataset supera la soglia di sicurezza (items > 80 OR groups > 15). Una
  // sola volta per nuovo utente; se ha già toccato il toggle manualmente,
  // rispetta la sua scelta.
  tlMaybeAutoEnableLight(items.length, groups.length);
  // v3.5.0-alpha.21: in vista "Per progetto" gli items background (ferie /
  // festività / timbrature) sono legati a resource_id e non hanno senso
  // raggruppati per job → li nascondiamo. Restano solo i booking items.
  // v3.5.0-alpha.46.2: in modalità leggera (tlIsLightMode) skip TUTTI i
  // background items + punch items per performance. Trace mostra che
  // questi sono moltiplicati × risorse × giorni → con 20+ risorse + zoom
  // mese diventano 600+ items extra che vis-timeline deve layoutare.
  // v3.5.0-alpha.172.292 — In heatmap aggregata (multi-mese) niente background:
  // ferie/timbrature moltiplicate × risorse × giorni aggiungono centinaia di
  // item e DOM churn proprio nella vista che deve restare leggera. Restano
  // visibili nel dettaglio (drill-down su una cella).
  const _hideBg = (window._tlGroupBy === 'project') || tlIsLightMode() || window._tlHeatmapMode;
  // v3.5.0-alpha.172.69 — Milestone progetto: range che occupa il giorno intero
  // (start 00:00 → end 23:59:59 stesso giorno). Color custom dal modal milestone.
  // Toggle visibilità via checkbox toolbar (tl-show-milestones).
  let milestoneItems = [];
  let milestoneGroup = null;
  const _msShowToggle = document.getElementById('tl-show-milestones');
  const _msVisible = !_msShowToggle || _msShowToggle.checked;
  if (_msVisible) try {
    const fromD = (savedWin ? new Date(savedWin.start) : winFrom).toISOString().substring(0, 10);
    const toD = (savedWin ? new Date(savedWin.end) : winTo).toISOString().substring(0, 10);
    const ms = await api('GET', `/projects/api/milestones-all?from_date=${fromD}&to_date=${toD}`);
    if (ms && ms.length > 0) {
      (ms || []).forEach(m => {
        const lbl = `${m.project_code || '#' + m.project_id} · ${m.title}`;
        // Color: usa custom se settato (es. "ff8800" o "#ff8800"), altrimenti default per status
        const cleanColor = (m.color || '').toString().trim().replace(/^#/, '');
        const customColor = /^[0-9a-fA-F]{6}$/.test(cleanColor) ? '#' + cleanColor : null;
        const styleAttr = customColor
          ? `background:${customColor}26;border-left:4px solid ${customColor};color:var(--text);`
          : '';
        milestoneItems.push({
          id: 'ms-' + m.id,
          group: '__milestones__',
          start: m.target_date + 'T00:00:00',
          end: m.target_date + 'T23:59:59',
          type: 'range',
          className: 'tl-milestone tl-ms-' + m.status,
          content: `<span title="${escapeHtml(lbl)} · ${m.target_date} · ${m.status}">⭐ ${escapeHtml(lbl)}</span>`,
          style: styleAttr,
          _milestone_id: m.id,
          _ms_data: m,
        });
      });
      // v3.5.0-alpha.172.81 (Bundle F) — className: applicato da vis-timeline
      // 7.x SIA al label sinistro SIA al group foreground, così il CSS può
      // forzare height consistente tra le due parti (pre-fix la label era
      // 30px, il foreground variabile → misalignment + click su milestone
      // collassava gruppo successivo).
      milestoneGroup = { id: '__milestones__', content: '⭐ Milestones', order: -9999,
                         className: 'tl-milestone-group' };
    }
  } catch (e) {
    console.warn('milestones fetch fail', e);
  }
  // v3.5.0-alpha.172.292 — Riferimenti canonici per il refresh in-place.
  // Gli handler (onMoving, tooltip, rangechanged) chiudono su questi array:
  // mutandoli in place il refresh non lascia closure con dati vecchi.
  window._tlBookingsArr = bookings;
  window._tlItemsArr = items;
  window._tlMilestoneGroup = milestoneGroup;
  const itemsDS = new vis.DataSet(_hideBg ? [...items, ...milestoneItems] : [...items, ...bgItems, ...punchItems, ...milestoneItems]);
  // v3.5.0-alpha.172.78 (Bundle A4) — Esponi itemsDS globalmente. Pre-fix:
  // i tre helper tlIncrementalRefresh/Remove/RemoveAssignments accedevano
  // direttamente a `itemsDS` (closure local di questa funzione) → ReferenceError
  // "itemsDS is not defined" quando chiamati da modal smart_split a posteriori
  // o da hook drawer AI. Ora `window._tlItemsDS` è il riferimento canonico.
  window._tlItemsDS = itemsDS;
  if (milestoneGroup) {
    // Insert milestone group at top of groups array (vis-timeline rispetta order:)
    groups.unshift(milestoneGroup);
  }

  const groupsDS = new vis.DataSet(groups);
  window._tlGroupsDS = groupsDS;
  // v3.5.0-alpha.46.2: light mode disable stack (O(N²) → freeze Chrome 30+ items zoom mese)
  const _lightMode = tlIsLightMode();
  tlInstance = window._tlInstance = new vis.Timeline(host, itemsDS, groupsDS, {
    locale: 'it',
    stack: !_lightMode,
    showCurrentTime: true,
    zoomable: true,
    // v3.5.0-alpha.172.291 — Tetto allo zoom-out (6 mesi). Prima il limite
    // era quello di vis-timeline (10.000 anni!): uscendo con la rotella la
    // finestra visibile arrivava a 2-3 ANNI → fetch di tutto lo storico +
    // DOM/heatmap in crescita a ogni rebuild (su Firefox: saturazione
    // memoria). 6 mesi coprono l'uso reale; il fetch resta limitato per
    // costruzione (vista ≤180gg + padding ≤60gg per lato).
    zoomMax: 180 * 86400000,
    // v3.5.0-alpha.162 — Fix conflitto zoom+scroll su wheel rotella.
    // Pre-α.162: wheel default = zoom, ma horizontalScroll:true reagiva pure
    // → simultaneo zoom + scroll. Ora zoom richiede Ctrl, wheel solo = scroll naturale.
    zoomKey: 'ctrlKey',
    moveable: true, // drag pan abilitato (preferenza Matteo). Create via Shift+drag.
    horizontalScroll: true,
    multiselect: true, // E4: Ctrl+click per multi-select
    multiselectPerGroup: false, // permette selezionare item in gruppi diversi
    // v3.5.0-alpha.111.3: item:'top' esplicito. Default vis-timeline 7.x è
    // item:'bottom' → con poche risorse + panel alto le righe si ammucchiano
    // in fondo lasciando spazio vuoto sopra (visibile su db lean post-purge).
    orientation: {axis: 'top', item: 'top'},
    // v3.4.32.1: stack offset più contenuto (overlap leggero invece che totale),
    // margin axis ridotto. Min height groups uniforme per evitare "barre alte"
    // sparse e il salto in testa.
    margin: {item: {horizontal: 0, vertical: 3}, axis: 6},
    stackSubgroups: !_lightMode,
    // v3.5.0-alpha.170 — 'fixed' equalizzava tutti i gruppi al massimo
    // (con 1 overlap su 1 risorsa, TUTTE le righe diventavano 74px e non
    // tornavano più a 39px dopo zoom-out). 'auto' = ogni gruppo prende
    // l'altezza minima necessaria ai propri item visibili.
    groupHeightMode: 'auto',
    // v3.5.0-alpha.170 — min/max scroll espliciti (5 anni passato / 5 futuro).
    // Bug Matteo: scroll orizzontale si interrompeva e non scorreva oltre;
    // senza min/max vis-timeline 7.x può imporre un range implicito dai dati
    // → out of items = stop. Esplicitare risolve la dipendenza dal dataset.
    min: new Date(new Date().getFullYear() - 5, 0, 1),
    max: new Date(new Date().getFullYear() + 5, 11, 31),
    // v3.5.0-alpha.171.10 (TL-2 + TL-6) — Strategia "natural growth + sticky
    // axis via CSS". Pre-α.171.10 maxHeight=viewport limitava scroll interno
    // → con N>visibili risorse, l'utente vedeva solo le prime e non scopriva
    // come scrollare dentro il widget. Ora:
    //   - height NON cap, minHeight = viewport (timeline cresce naturale)
    //   - pagina scrolla per coprire tutta la timeline
    //   - CSS `position: sticky` su `.vis-time-axis` mantiene axis visibile
    //     mentre l'user scrolla la pagina (fix α.169 sticky preservato).
    minHeight: (window._tlLastHeight = tlComputeHeight(host)),
    verticalScroll: false,  // page-scroll prende il posto del widget-scroll
    start: win.start,
    end: win.end,
    // v3.5.0-alpha.172.277 — HOTFIX: era 'id' → vis-timeline riordinava SEMPRE
    // i group per id numerico/alfabetico, ignorando l'ordine con cui li
    // pushiamo nell'array (bug segnalato da Matteo: "Conforming 1 [id=5,
    // basso] resta sempre in cima qualsiasi ordine scelga nel modal"). Ogni
    // group (reparto + risorsa foglia) porta ora un campo `order` numerico
    // che riflette l'ordine deciso da tlBuildResourceGroups (alfabetico/
    // categoria/manuale) — groupOrder lo usa invece dell'id.
    groupOrder: 'order',
    tooltip: {followMouse: true, overflowMethod: 'flip'},
    editable: {updateTime: true, updateGroup: true, remove: true, add: false, overrideItems: true},
    snap: tlSnap,
    // v3.5.0-alpha.111.14 — Duplicate `multiselect`+`multiselectPerGroup`
    // rimossi (oggetto letterale: ultimo wins). multiselectPerGroup:true
    // qui sotto limitava cross-resource. Già definiti sopra: multiselect:true,
    // multiselectPerGroup:false (cross-group OK). Tasto Delete su selezione
    // multipla → bulk delete con conferma (gestito a parte sotto).
    // onMoving live: durante drag/resize, valida conflict client-side e applica style
    onMoving: function(item, callback) {
      // Blocca drop su gruppi reparto (id stringa 'dN'). Solo risorse foglia (id numerico) consentite.
      if (typeof item.group !== 'number') {
        const orig = items.find(x => x.id === item.id);
        if (orig) item.group = orig.group;
      }
      // Skip background items (ferie/festa/timbrature/heatmap) — non si possono trascinare
      if (typeof item.id === 'string' && (item.id.startsWith('u-') || item.id.startsWith('tp-') || item.id.startsWith('hm-'))) {
        callback(null);
        return;
      }
      // v3.4.32.1: distinguo hard block (ferie/malattia) da soft block (festivo)
      const overlap = (b) => {
        if (b.group !== item.group) return false;
        const bs = new Date(b.start).getTime();
        const be = new Date(b.end).getTime();
        const is = new Date(item.start).getTime();
        const ie = new Date(item.end).getTime();
        return bs < ie && be > is;
      };
      const hardBlock = bgItems.some(b => b._blocking_hard && overlap(b));
      const softBlockHoliday = !hardBlock && bgItems.some(b => b._blocking_soft && overlap(b));
      let cls = (item.className || '').replace(/\s*tl-conflict(-hard|-overtime)?/g, '');
      // v3.5.0-alpha.32: rimuovo tl-cross-dept ad ogni frame, riapplico se
      // ancora valido. Senza il replace, una volta entrato nello stato non
      // ne usciva più anche tornando sulla risorsa originale.
      cls = cls.replace(/\s*tl-cross-dept/g, '');
      const all = itemsDS.get();
      if (hardBlock) cls += ' tl-conflict-hard';
      else if (softBlockHoliday) cls += ' tl-conflict-overtime';
      else if (tlHasConflict(item, all.filter(x => !String(x.id).startsWith('u-')))) cls += ' tl-conflict';
      // v3.5.0-alpha.32: preview live cross-department durante drag — se la
      // risorsa target ha dept diverso dal task, anticipa il badge ⚠ così
      // l'utente lo vede già prima del drop. Lookup in RESOURCES_SEED + il
      // booking originale (per cost_line_department_id).
      const _ob = bookings.find(b => b.id === item.id);
      const _ldid = _ob && _ob.extendedProps ? _ob.extendedProps.cost_line_department_id : null;
      if (_ldid) {
        const _newRes = (RESOURCES_SEED || []).find(r => r.id === item.group);
        if (_newRes && _newRes.dept && _newRes.dept !== _ldid) {
          cls += ' tl-cross-dept';
        }
      }
      item.className = cls.trim();
      item._hardBlock = hardBlock;
      item._softBlockHoliday = softBlockHoliday;
      // v3.4.22: popup ore durante drag/resize
      const dms = new Date(item.end) - new Date(item.start);
      const hh = dms / 3600000;
      const dd = Math.floor(hh / 24);
      const remH = hh - dd * 24;
      const durLabel = dd > 0 ? (dd + 'g' + (remH > 0 ? ' ' + remH.toFixed(1) + 'h' : '')) : (hh.toFixed(1) + 'h');
      const sLab = new Date(item.start).toLocaleString('it-IT', {day:'2-digit', month:'2-digit', hour:'2-digit', minute:'2-digit'});
      const eLab = new Date(item.end).toLocaleString('it-IT', {day:'2-digit', month:'2-digit', hour:'2-digit', minute:'2-digit'});
      item.title = `${sLab} → ${eLab}\n⏱ ${durLabel}`;
      // v3.5.0-alpha.11: overlay flottante con orario in tempo reale durante drag.
      tlShowDragOverlay(sLab, eLab, durLabel, hardBlock, softBlockHoliday);
      callback(item);
    },
    onMove: async function(item, callback) {
      // v3.5.0-alpha.11: nascondi l'overlay drag (drop avvenuto)
      tlHideDragOverlay();
      // Guard: rifiuta drop su gruppi reparto
      if (typeof item.group !== 'number') {
        toast('Sposta su una risorsa, non su un reparto', 'warning');
        callback(null);
        return;
      }
      // v3.4.32.1: hard block solo su ferie/malattia (operatore non disponibile)
      if (item._hardBlock) {
        toast('Risorsa non disponibile in questo periodo (ferie/malattia)', 'error');
        callback(null);
        return;
      }
      // item.id = 'a{assignment_id}' (multi-resource v3.4.16)
      const assignmentId = String(item.id).startsWith('a') ? String(item.id).substring(1) : item.id;
      const orig = items.find(x => x.id === item.id);
      const origBooking = bookings.find(b => b.id === item.id);
      // v3.5.0-alpha.32: confirm dialog cross-department.
      // Pre-α.32: il check viveva in un try/catch(_) che SILENZIAVA un
      // ReferenceError TDZ (origBooking usato prima della dichiarazione, era
      // 28 righe sotto). Effetto: il warning non scattava mai dall'alpha.23 al
      // 6/5/2026. Ora le dichiarazioni di orig/origBooking sono sopra il check
      // e il try/catch swallowing è rimosso (eventuali errori vanno in console).
      // Logica: se la risorsa target ha un dept noto E il task ha un dept noto
      // (via price_item.department_id) E sono diversi → conferma esplicita.
      // Bypassabile (utente "dispone"). Trigger: SOLO su cambio risorsa
      // (item.group !== orig.group) — non riconfermo a ogni resize sulla
      // stessa risorsa già fuori reparto.
      if (orig && origBooking && origBooking.extendedProps && item.group !== orig.group) {
        const lineDeptId = origBooking.extendedProps.cost_line_department_id;
        if (lineDeptId) {
          const newRes = (RESOURCES_SEED || []).find(r => r.id === item.group);
          if (newRes && newRes.dept && newRes.dept !== lineDeptId) {
            const lineDeptName = (DEPARTMENTS_SEED || []).find(d => d.id === lineDeptId);
            const newDeptName  = (DEPARTMENTS_SEED || []).find(d => d.id === newRes.dept);
            const lblA = lineDeptName ? lineDeptName.name : ('reparto #'+lineDeptId);
            const lblB = newDeptName  ? newDeptName.name  : ('reparto #'+newRes.dept);
            const ok = confirm(
              `Risorsa di reparto diverso dal task.\n\n` +
              `Task (lavorazione) → ${lblA}\n` +
              `Risorsa target → ${lblB} (${newRes.name || ''})\n\n` +
              `Procedere comunque? Il booking resterà visibile con badge ⚠.`
            );
            if (!ok) { callback(null); return; }
          }
        }
      }
      // Soft block festività: chiede conferma + workflow overtime
      if (item._softBlockHoliday) {
        const ok = confirm('Questo periodo cade in un giorno festivo.\nIl booking richiederà approvazione straordinario e sarà conteggiato con maggiorazione festiva.\n\nProcedere?');
        if (!ok) { callback(null); return; }
      }
      const altDup = window._tlAltDown;
      const crossResource = orig && item.group !== orig.group;
      let action;
      if (altDup) action = 'duplicate';
      else if (crossResource) {
        const pos = window._tlLastMouse;
        action = await tlContextMenu(pos.x, pos.y, [
          {label: '↪  Sposta su altra risorsa', value: 'move'},
          {label: '⊕  Duplica su altra risorsa', value: 'duplicate'},
          {label: '✕  Annulla', value: null},
        ]);
      } else {
        action = 'move';
      }
      try {
        if (action === 'duplicate') {
          if (!origBooking) throw new Error('Originale non trovato');
          await _tlDoDuplicate(item, origBooking);
          callback(null);
          renderTimeline(true);
        } else if (action === 'move') {
          // v3.5.0-alpha.42: tutto via _tlApplyMultiMove (atomic).
          // Anchor + sibling split (auto-rilevati) + altri della selezione +
          // loro sibling split, tutto in una transazione server. Conflict
          // check escludendo TUTTI gli aids della transazione (no spurii).
          // All-or-nothing: rollback completo se anche solo 1 conflict.
          // Push 1 undo atomico, 1 renderTimeline finale (truth from server).
          item.className = (item.className || '').replace(/\s*tl-conflict/g, '');
          callback(item);  // commit visivo dell'anchor; render finale allinea il resto
          await _tlApplyMultiMove(item, orig, origBooking);
        } else {
          callback(null);
        }
      } catch(e) {
        toast(e.message || 'Errore aggiornamento', 'error');
        callback(null);
      }
    },
    onRemove: async function(item, callback) {
      // Cancella il singolo assignment. Backend cancella il booking se ultimo.
      const assignmentId = String(item.id).startsWith('a') ? String(item.id).substring(1) : item.id;
      try {
        const r = await api('DELETE', `/planning/api/booking-assignments/${assignmentId}`);
        callback(item);
        tlPushUndo({type: 'remove_assignment', assignment_id: assignmentId}, 'Assegnazione eliminata');
      } catch(e) {
        toast(e.message || 'Errore eliminazione', 'error');
        callback(null);
      }
    },
  });
  tlInstance.on('select', (props) => {
    // v3.5.0-alpha.42: STICKY MULTI-SELECTION. Vis-timeline default rompe
    // la multi quando l'utente clicca un item incluso (lascia solo lui),
    // costringendo Matteo a Ctrl+click per riselezionare prima di trascinare.
    // Comportamento desiderato (allineato Figma/Excel range): se la selezione
    // precedente era multi (≥2) e il click cade su un item GIÀ INCLUSO
    // → preserva la multi. Click fuori (item non incluso) o area vuota →
    // rompe la multi (default). Drag su item della multi → multi-drag OK.
    if (window._tlSuppressSelect) return;
    // v3.5.0-alpha.172.276 — Drill-down da cella heatmap aggregata: forza
    // dettaglio e ricentra la finestra sulla settimana cliccata invece di
    // aprire il modal booking (una cella heatmap non è un booking singolo).
    if (window._tlHeatmapMode && props.items && props.items.length === 1 &&
        String(props.items[0]).indexOf('hm-') === 0) {
      const cell = itemsDS.get(props.items[0]);
      if (cell && cell._heat) {
        window._tlForceDetail = true;
        const wkStart = new Date(cell._heat.bucket_start + 'T00:00:00');
        const wkEnd = new Date(wkStart); wkEnd.setDate(wkEnd.getDate() + cell._heat.bucket_days);
        tlInstance.setSelection([]);
        tlInstance.setWindow(wkStart, wkEnd, {animation: false}); // v3.5.0-alpha.172.278: vedi fix zoom-button
        renderTimeline(true);
      }
      return;
    }
    const newSel = (props.items || []).slice();
    const prev = window._tlPrevSelection || [];
    if (prev.length >= 2 && newSel.length === 1 && prev.indexOf(newSel[0]) >= 0) {
      window._tlSuppressSelect = true;
      try { tlInstance.setSelection(prev); } finally {
        window._tlSuppressSelect = false;
      }
      // Manteniamo prev (era già multi). Niente highlight/toast: la
      // selezione effettiva non è cambiata dal punto di vista utente.
      return;
    }
    window._tlPrevSelection = newSel;

    // v3.5.0-alpha.11: highlight cross-resource — items con stesso booking_id
    // ricevono className 'tl-link-highlight' per evidenziare visivamente che
    // appartengono allo stesso booking multi-risorsa.
    // v3.5.0-alpha.13: in più, se selezione singola → apre modal dettaglio
    // booking (uniformità con altre viste). Multi-select via Shift+click resta
    // a multi-id (gestito separato sotto per delete bulk).
    const allItems = itemsDS.get();
    // Reset highlight precedenti
    allItems.forEach(it => {
      if (it.className && it.className.indexOf('tl-link-highlight') >= 0) {
        const cleaned = it.className.replace(/\btl-link-highlight\b/g, '').replace(/\s+/g, ' ').trim();
        try { itemsDS.update({ id: it.id, className: cleaned }); } catch(_) {}
      }
    });
    // v3.5.0-alpha.172.68 — Anche su deselect totale aggiorna bottoni bulk/delete
    if (!props.items.length) {
      tlOnSelectionChange();
      return;
    }
    const selId = props.items[0];
    const sel = items.find(x => x.id === selId) || allItems.find(x => x.id === selId);
    if (!sel) { tlOnSelectionChange(); return; }
    const bid = sel.booking_id;
    if (bid) {
      // Match su booking_id (riga 2145: tlBookingToItem espone b.booking_id)
      const sibs = allItems.filter(x => x.booking_id === bid && x.id !== selId);
      sibs.forEach(x => {
        const newCls = (x.className ? x.className + ' ' : '') + 'tl-link-highlight';
        try { itemsDS.update({ id: x.id, className: newCls }); } catch(_) {}
      });
    }
    const fmt = d => new Date(d).toLocaleString('it-IT', {day:'numeric', month:'short', hour:'2-digit', minute:'2-digit'});
    const linkHint = (sel && allItems.filter(x => x.booking_id === sel.booking_id).length > 1)
      ? ` · ${allItems.filter(x => x.booking_id === sel.booking_id).length} risorse linkate` : '';
    toast(`${sel.content} | ${fmt(sel.start)} – ${fmt(sel.end)}${linkHint}`, 'info', 3000);
    // v3.5.0-alpha.14: REVERTITO auto-open detail su select=1. Era v3.5.0-alpha.13
    // ma confliggeva con la selezione singola dell'utente (non si poteva più
    // selezionare un job senza che si aprisse il modal). Per il dettaglio:
    // doppio click oppure right-click → "Modifica" → vista dettaglio.
    // v3.5.0-alpha.18: aggiorna visibilità del bottone Bulk in toolbar.
    tlOnSelectionChange();
  });
  // Doppio click:
  // - su area vuota → modal nuovo booking
  // - su item → apre il modal edit booking (v3.5.0-alpha.22: prima apriva
  //   solo la toast "popup" sul select, non utile a Matteo).
  // v3.5.0-alpha.66.2 — vis-timeline 7.x QUIRK: l'evento `doubleClick` viene
  // emesso DUE VOLTE per ogni gesto: una dal recognizer Hammer.js interno
  // (`e.recognize`/`emit`), una dal native DOM `ondblclick` (vedi stack
  // trace della diagnostica). Risultato: tlbOpenEdit invocato 2x e
  // `tlbAddAssignmentRow` chiamato 2x → modal con 2 righe per 1 assignment.
  // Fix: dedup con timestamp window 350ms (più del normale gap dblclick ~250ms).
  // v3.5.0-alpha.83 — Custom tooltip hover (HTML rich, no title native)
  tlInstance.on('itemover', (props) => { tlTooltipShow(props.item, props.event); });
  tlInstance.on('itemout', () => { tlTooltipHide(); });
  // Aggiorna posizione tooltip su mousemove dentro la timeline.
  // v3.5.0-alpha.172.281 — HOTFIX secondo leak gemello di quello sopra
  // (host._tlMousemoveBound): questi due listener fanno lavoro REALE ad ogni
  // movimento del mouse (lettura DOM + riposizionamento tooltip), quindi con
  // N copie accumulate ogni pixel di movimento rifà il lavoro N volte — è
  // la causa più probabile della lentezza "che peggiora nel tempo" segnalata
  // da Matteo (più render nella sessione, più mousemove diventa pesante).
  const _tlHostEl = document.getElementById('tl-host');
  if (_tlHostEl && !_tlHostEl._tlTooltipHoverBound) {
    _tlHostEl._tlTooltipHoverBound = true;
    // α.172.291: handler module-level (vedi _tlTooltipHoverMove) per non
    // trattenere lo scope di questa generazione.
    _tlHostEl.addEventListener('mousemove', _tlTooltipHoverMove);
    _tlHostEl.addEventListener('mouseleave', tlTooltipHide);
  }

  // v3.5.0-alpha.170 — Single click su label risorsa apre popover dettaglio.
  // Pre-α.170 era richiesto doppio click + il popover mancava di tipo (interno/
  // freelance/studio/...) e contatti (email/phone). Click singolo è più
  // scopribile; il doppio click resta funzionante (handler dedicato sotto).
  tlInstance.on('click', (props) => {
    if (props.what === 'group-label' && typeof props.group === 'number') {
      tlShowResourceDetail(props.group);
    }
  });

  let __tlLastDblClick = 0;
  tlInstance.on('doubleClick', async (props) => {
    const now = Date.now();
    if (now - __tlLastDblClick < 350) {
      // Secondo fire dello stesso gesto: ignora.
      return;
    }
    __tlLastDblClick = now;
    if (props.item) {
      const it = items.find(x => x.id === props.item) || (itemsDS.get(props.item));
      if (!it) return;
      // Background items (ferie/festa/timbrature/heatmap) non hanno booking_id
      if (typeof props.item === 'string' && (props.item.startsWith('u-') || props.item.startsWith('tp-') || props.item.startsWith('hm-'))) return;
      // v3.5.0-alpha.172.67 — Doppio click su milestone → modal edit milestone
      if (typeof props.item === 'string' && props.item.startsWith('ms-')) {
        try { tlMilestoneEdit(it._ms_data); }
        catch(e) { toast(e.message || 'Errore apertura milestone', 'error'); }
        return;
      }
      const bid = it.booking_id || (bookings.find(b => b.id === props.item) || {}).booking_id;
      if (bid) {
        try { await tlbOpenEdit(bid); }
        catch(e) { toast(e.message || 'Errore apertura dettaglio booking', 'error'); }
      }
      return;
    }
    // v3.5.0-alpha.172.68 — Doppio click su gruppo "__milestones__" o gruppo progetto → crea milestone
    if (props.group === '__milestones__' && props.time) {
      tlMilestoneNewFromPicker(props.time);
      return;
    }
    if (window._tlGroupBy === 'project' && props.group && typeof props.group === 'string' && props.group.startsWith('j') && props.time) {
      const jobId = parseInt(props.group.substring(1), 10);
      const b = (window._tlBookings || []).find(x => x.job_id === jobId);
      if (b && b.project_id) {
        tlMilestoneNew(b.project_id, b.project_code || '#'+b.project_id, props.time);
        return;
      }
    }
    if (!props.group || typeof props.group !== 'number') return;
    // v3.5.0-alpha.82 — Doppio click su area label risorsa → mostra dettaglio
    // risorsa invece che creare booking. props.what === 'group-label'
    // identifica click sulla colonna sinistra (label set).
    if (props.what === 'group-label') {
      tlShowResourceDetail(props.group);
      return;
    }
    if (!props.time) return;
    tlbOpen(props.group, props.time);
  });
  // ── Right-click context menu su item / area vuota ────────
  tlInstance.on('contextmenu', async (props) => {
    props.event.preventDefault();
    const x = props.event.clientX;
    const y = props.event.clientY;
    if (props.item) {
      // Click destro su un assignment (id = 'a{N}')
      const assignmentId = String(props.item).startsWith('a') ? String(props.item).substring(1) : props.item;
      const it = items.find(x => x.id === props.item);
      const origBooking = bookings.find(b => b.id === props.item);
      // v3.5.0-alpha.66.5: 1 solo submenu "Stato lavorazione" con 5 voci esclusive.
      // Sostituisce i 2 submenu separati (BookingStatus + execution_status) di α.66.4.
      // Resolve "state_<value>" con value uno di tentative/confirmed/in_progress/
      // done/not_done. Esclude lo stato corrente.
      const ext = (origBooking && origBooking.extendedProps) || {};
      let curState = ext.state;
      if (!curState) {
        // Fallback derivazione legacy
        if (ext.status === 'cancelled') curState = 'cancelled';
        else if (ext.status === 'tentative') curState = 'tentative';
        else if (ext.execution_status === 'in_progress') curState = 'in_progress';
        else if (ext.execution_status === 'done') curState = 'done';
        else if (ext.execution_status === 'not_done') curState = 'not_done';
        else curState = 'confirmed';
      }
      const STATE_LABELS = {
        tentative:   '⏳ Tentative',
        confirmed:   '✓ Confermato',
        in_progress: '▶ In lavorazione',
        done:        '✅ Fatto',
        not_done:    '✗ Non fatto',
      };
      const stateSubmenu = [];
      ['tentative','confirmed','in_progress','done','not_done'].forEach(s => {
        if (s === curState) return;  // skip stato corrente
        stateSubmenu.push({label: '   ' + STATE_LABELS[s], value: 'state_' + s});
      });

      const choice = await tlContextMenu(x, y, [
        {label: '✎  Modifica…', value: 'edit'},
        {label: '🏷  Stato: ' + STATE_LABELS[curState].slice(2).trim(), submenu: stateSubmenu},
        {label: '⊕  Duplica qui', value: 'duplicate'},
        {label: '📅  Duplica giorno dopo', value: 'duplicate_day'},
        {label: '📅  Duplica settimana dopo', value: 'duplicate_week'},
        {label: '↪  Sposta su altra risorsa…', value: 'reassign'},
        {label: '🗑  Elimina assegnazione', value: 'delete'},
        {label: '✕  Annulla', value: null},
      ]);
      if (!choice) return;
      try {
        if (choice === 'edit') {
          const bid = origBooking ? origBooking.booking_id : null;
          if (bid) await tlbOpenEdit(bid);
          else if (it) tlbOpenWithRange(it.group, new Date(it.start), new Date(it.end));
        } else if (choice && choice.toString().startsWith('state_')) {
          // v3.5.0-alpha.66.5: cambio stato unificato via PATCH /state.
          // Sostituisce i vecchi branch confirm/tentative/exec_* di α.66.4.
          const newState = choice.replace(/^state_/, '');
          const bid = origBooking ? origBooking.booking_id : null;
          if (!bid) throw new Error('Booking non trovato');
          let reason = '';
          if (newState === 'not_done') {
            reason = prompt('Motivo "Non fatto" (richiesto):', '') || '';
            if (!reason.trim()) { toast('Motivo obbligatorio per "Non fatto"', 'warning'); return; }
          }
          const fd = new FormData();
          fd.append('state', newState);
          if (reason) fd.append('not_done_reason', reason);
          await api('PATCH', `/planning/api/bookings/${bid}/state`, fd);
          const STATE_LBL = {
            tentative:'reso tentative', confirmed:'confermato',
            in_progress:'avviato', done:'marcato fatto', not_done:'marcato non fatto',
          };
          toast(`Booking ${STATE_LBL[newState] || newState}`, 'success');
          // v3.5.0-alpha.172.21 — Refresh incrementale solo booking touched
          const refreshed = await tlIncrementalRefresh(bid);
          if (!refreshed) renderTimeline(true);
        } else if (choice === 'duplicate') {
          const itemCopy = {
            id: props.item,
            group: it.group,
            start: new Date(new Date(it.end).getTime() + 60*60*1000),
            end: new Date(new Date(it.end).getTime() + 2*60*60*1000),
          };
          const dup = await _tlDoDuplicate(itemCopy, origBooking);
          // v3.5.0-alpha.172.21 — refresh solo nuovo booking
          const refreshed = dup && dup.id && await tlIncrementalRefresh(dup.id);
          if (!refreshed) renderTimeline(true);
        } else if (choice === 'duplicate_day' || choice === 'duplicate_week') {
          // v3.5.0-alpha.66: replica rapida senza paste-mode, riusa
          // tlInstantPaste con dayOffset=1 o 7 e clipboard locale (1 booking).
          const days = choice === 'duplicate_week' ? 7 : 1;
          await tlInstantPaste([origBooking], days);
        } else if (choice === 'reassign') {
          const choices = RESOURCES_SEED.map(r => ({label: r.name, value: r.id}));
          const newRes = await tlContextMenu(x, y, choices);
          if (newRes && newRes !== it.group) {
            const fakeItem = {id: props.item, group: newRes, start: it.start, end: it.end};
            await _tlDoMove(fakeItem, it, assignmentId);
            // v3.5.0-alpha.172.21 — refresh solo booking touched
            const bid = origBooking ? origBooking.booking_id : null;
            const refreshed = bid && await tlIncrementalRefresh(bid);
            if (!refreshed) renderTimeline(true);
          }
        } else if (choice === 'delete') {
          const _delRes = await api('DELETE', `/planning/api/booking-assignments/${assignmentId}`);
          tlPushUndo({type:'remove_assignment', assignment_id: assignmentId}, 'Assegnazione eliminata');
          // v3.5.0-alpha.172.21 — Refresh incrementale invece di full rebuild.
          tlIncrementalRemoveAssignments([assignmentId]);
          // Se booking ha altri assignments → refresh per env aggiornato
          const bookingId = _delRes && _delRes.booking_id;
          if (bookingId && _delRes.booking_cancelled === false) {
            await tlIncrementalRefresh(bookingId);
          }
        }
      } catch(e) { toast(e.message || 'Errore', 'error'); }
    } else if (typeof props.group === 'number' && props.time) {
      // Click destro su area vuota
      const hasClipboard = (window._tlClipboard || []).length > 0;
      const menu = [
        {label: '+ Nuovo booking qui…', value: 'new'},
      ];
      if (hasClipboard) {
        menu.push({label: `📋  Incolla qui (${window._tlClipboard.length})`, value: 'paste'});
      }
      menu.push({label: '✕ Annulla', value: null});
      const choice = await tlContextMenu(x, y, menu);
      if (choice === 'new') {
        const start = new Date(props.time); start.setMinutes(0,0,0);
        const end = new Date(start.getTime() + 60*60*1000);
        tlbOpenWithRange(props.group, start, end);
      } else if (choice === 'paste') {
        await tlPasteAt(props.time, props.group);
      }
    }
  });

  // v3.4.32.2: click-to-paste mode. Quando attiva, il prossimo click su area
  // vuota della timeline incolla il clipboard a quella posizione.
  tlInstance.on('click', async (props) => {
    if (!window._tlPasteMode) return;
    if (props.item) return; // ignora click su item
    if (typeof props.group !== 'number' || !props.time) return;
    await tlPasteAt(props.time, props.group);
    tlExitPasteMode();
  });
  tlInstance.on('rangechanged', (props) => {
    tlUpdateRangeLabel();
    // v3.5.0-alpha.172.275 — Se il fetch è auto-scoped (niente filtro data
    // manuale) e il pan/zoom si avvicina al bordo della finestra caricata
    // (padding TL_FETCH_PAD_DAYS attorno alla vista iniziale), ri-fetcha con
    // finestra ricentrata invece di lasciare la timeline vuota oltre il
    // bordo. Debounce 400ms per non rifetchare ad ogni micro-movimento di
    // un drag continuo.
    if (window._tlLoadedFrom && window._tlLoadedTo) {
      const winNow2 = props.start && props.end ? props : tlInstance.getWindow();
      const visStart = new Date(winNow2.start), visEnd = new Date(winNow2.end);
      // v3.5.0-alpha.172.278 — HOTFIX loop infinito: il margine era un fisso
      // 10gg, ma il pad realmente caricato può essere anche solo 3gg (dataset
      // denso → tier più piccolo). Con margine > pad, la vista appena
      // renderizzata (che sta esattamente a `pad` giorni dai bordi) risultava
      // SEMPRE "vicina al bordo" → rifetch immediato → nuovo render → stesso
      // esito → loop infinito, timeline mai visibile (bug segnalato Matteo).
      // Margine ora è una frazione del pad effettivo, sempre < pad.
      const _pad = window._tlLoadedPad || 45;
      const marginMs = Math.min(10, Math.max(1, _pad * 0.4)) * 86400000;
      // v3.5.0-alpha.172.292 — Con filtro data manuale la finestra caricata è
      // clampata al filtro: se la vista è già arrivata al limite del filtro non
      // c'è nulla da caricare oltre. Senza questo controllo il margine
      // risulterebbe sempre superato → refresh in loop (stessa classe del bug
      // α.172.278). Il refresh si arma solo dal lato ancora estendibile.
      const _nb = _tlDateBoundsFromFilters();
      const _canLeft = !_nb.from || visStart.getTime() > _nb.from.getTime();
      const _canRight = !_nb.to || visEnd.getTime() < _nb.to.getTime();
      const nearEdge = (_canLeft && (visStart.getTime() - marginMs < window._tlLoadedFrom.getTime()))
                     || (_canRight && (visEnd.getTime() + marginMs > window._tlLoadedTo.getTime()));
      const spanDaysNow = Math.max(1, Math.round(Math.abs(visEnd - visStart) / 86400000));
      // v3.5.0-alpha.172.292 — Lo zoom può restare DENTRO il buffer caricato
      // (quindi nearEdge=false) ma richiedere comunque un cambio di
      // granularità (14→28gg) o il ritorno a heatmap dopo un drill-down.
      // In quei casi il refresh in-place è a no-op se nulla cambia, quindi
      // possiamo armarlo senza rischio di loop.
      const bucketNeeded = window._tlHeatmapMode &&
        tlHeatmapBucketDays(spanDaysNow) !== window._tlHeatmapBucketDays;
      const modeCheck = !window._tlHeatmapMode && spanDaysNow > 45;
      if (nearEdge || bucketNeeded || modeCheck) {
        clearTimeout(window._tlRefetchTimer);
        // v3.5.0-alpha.172.292 — Niente destroy/ricrea di vis-timeline ad ogni
        // schermata di pan: aggiorna solo il DataSet (heatmap adattiva oppure
        // dettaglio risorsa). Il render completo resta come fallback per i casi
        // non coperti (es. Per progetto in dettaglio, dove i group dipendono
        // dai job caricati). Il refresh preserva la vista corrente.
        window._tlRefetchTimer = setTimeout(async () => {
          try {
            const ok = await tlRefreshInPlace();
            if (!ok) renderTimeline(true);
          } catch (_) {
            renderTimeline(true);
          }
        }, 400);
      }
    }
    // v3.5.0-alpha.44.1 — HOTFIX freeze Chrome con 30+ booking + zoom mese:
    // l'unico contenuto dinamico nei groups è la heatmap (ricalcolata sul
    // range visibile). Se l'utente l'ha disabilitata (default α.44), salta
    // completamente il rebuild → nessun DOM thrash su rangechanged.
    // Inoltre: dedup range (vis-timeline emette rangechanged anche per
    // movimenti minimi durante pan continuo) + throttle 500ms (era 150).
    const prefs = (typeof tlPrefsLoad === 'function') ? tlPrefsLoad() : { heatmap: false };
    if (!prefs.heatmap) return;
    // v3.5.0-alpha.172.292 — In modalità aggregata (heatmap multi-mese) i group
    // sono già quelli giusti (risorse o progetti) e `bookings` è vuoto: non
    // ricostruire i group risorsa, altrimenti in "Per progetto" si perdono le
    // righe progetto.
    if (window._tlHeatmapMode) return;
    const winNow = tlInstance.getWindow();
    const sIso = (props.start || winNow.start).toISOString();
    const eIso = (props.end || winNow.end).toISOString();
    const sig = sIso + '|' + eIso;
    if (window._tlLastRangeSig === sig) return;
    window._tlLastRangeSig = sig;
    clearTimeout(window._tlHeatTimer);
    window._tlHeatTimer = setTimeout(() => {
      const win = tlInstance.getWindow();
      const start = props.start || win.start;
      const end = props.end || win.end;
      const newGroups = tlBuildGroups(bookings, start, end);
      // Update SOLO foglie risorsa (id numerico) per non rompere nestedGroups dei parent dept
      const leafGroups = newGroups.filter(g => typeof g.id === 'number');
      // Batch single update (vis-timeline DataSet supporta array): una sola
      // re-render invece di N. Riduce DOM thrash da O(N) chiamate a O(1).
      if (leafGroups.length) {
        try { groupsDS.update(leafGroups); } catch(_) {}
      }
    }, 500);
  });

  // v3.5.0-alpha.13: Delete/Backspace key → bulk delete dei booking
  // selezionati (Shift/Ctrl-click multi-select via vis-timeline).
  // Cleanup precedente listener (renderTimeline può essere chiamata più volte)
  if (window._tlDeleteHandler) {
    document.removeEventListener('keydown', window._tlDeleteHandler, true);
    window._tlDeleteHandler = null;
  }
  window._tlDeleteHandler = async function(e) {
    if (e.key !== 'Delete' && e.key !== 'Backspace') return;
    // Ignora se l'utente sta scrivendo in un input/textarea/contenteditable
    const t = e.target;
    if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.isContentEditable)) return;
    if (!tlInstance) return;
    const sel = tlInstance.getSelection() || [];
    // Filtra solo gli id assignment ('aN'), escludi background (u-/tp-)
    const selectedAssignmentIds = sel.filter(id => typeof id === 'string' && id.startsWith('a'))
                                     .map(id => parseInt(id.substring(1), 10));
    if (selectedAssignmentIds.length < 2) return;  // Single → context menu o select già gestiti
    e.preventDefault();
    // v3.5.0-alpha.14: cascade delete — espandiamo la selezione a TUTTI gli
    // assignments dei booking selezionati (non solo le righe cliccate).
    // Bug pre-alpha.14: utente selezionava 2 row di Davide ma "Studio A"
    // (stesso booking, altra risorsa) restava attiva → booking orfano.
    const allItems = itemsDS.get();
    const bookingIds = new Set();
    for (const aid of selectedAssignmentIds) {
      const item = allItems.find(x => x.id === 'a' + aid || x.assignment_id === aid);
      if (item && item.booking_id) bookingIds.add(item.booking_id);
    }
    // Tutti gli assignment dei booking selezionati
    const aIds = new Set(selectedAssignmentIds);
    for (const it of allItems) {
      if (it.booking_id && bookingIds.has(it.booking_id) && it.assignment_id) {
        aIds.add(it.assignment_id);
      }
    }
    const aIdList = [...aIds];
    const cascade = aIdList.length > selectedAssignmentIds.length;
    const msg = cascade
      ? `Eliminare ${aIdList.length} assegnazioni (cascade su ${bookingIds.size} booking — incluse le risorse linkate non selezionate)?`
      : `Eliminare ${aIdList.length} assegnazioni selezionate?`;
    if (!confirm(msg)) return;
    // v3.5.0-alpha.172.20 — sostituito loop sequenziale con 1 call atomica
    // server-side. Cascade booking, slice-lock guard + audit lato server.
    // v3.5.0-alpha.172.21 — Refresh incrementale: remove direct invece di
    // rebuild timeline. Per i booking cancellati (cascade) chiama
    // tlIncrementalRemove sui booking_ids; per assignment singoli sopravvissuti
    // chiama tlIncrementalRemoveAssignments.
    try {
      const fd = new FormData();
      fd.append('assignment_ids', aIdList.join(','));
      const res = await api('POST', '/planning/api/booking-assignments/bulk-delete', fd);
      let label = `${res.deleted_assignments} eliminate`;
      if (res.cancelled_bookings) label += ` · ${res.cancelled_bookings} booking cancellati`;
      if (res.skipped_billed) label += ` · ${res.skipped_billed} skip (slice fatturate)`;
      toast(label, res.skipped_billed ? 'warning' : 'success');
      // Patch granulare: rimuovi assignment locali; cascade dei booking
      // cancellati avviene automaticamente perché remove(items) toglie tutte
      // le righe linked al booking (assignment_id sono univoci globali).
      tlIncrementalRemoveAssignments(aIdList);
      // Refresh dei booking sopravvissuti (cambio man-hours envelope)
      const survivedBookings = [...bookingIds].filter(bid => {
        const stillThere = itemsDS && itemsDS.get({filter: it => it.booking_id === bid}).length > 0;
        return stillThere;
      });
      if (survivedBookings.length) {
        await tlIncrementalRefresh(survivedBookings);
      }
    } catch(err) {
      toast('Bulk delete fallito: ' + (err && err.message ? err.message : 'errore'), 'error');
      console.error(err);
      renderTimeline(true);
    }
  };
  document.addEventListener('keydown', window._tlDeleteHandler, true);

  // v3.5.0-alpha.36: ROI riscritto con approccio overlay-div (vedi
  // tlRoiEnable/tlRoiDisable più giù). I tentativi pre-α.36 di intercettare
  // mousedown sull'host sono stati abbandonati: vis-timeline usa
  // Hammer.js + Pointer Events; capture-phase + stopPropagation non bastano
  // perché Hammer agisce su un canale di eventi diverso (pointerdown).
  // L'unico approccio robusto è sovrapporre un div trasparente che intercetta
  // TUTTI gli eventi mouse → vis-timeline non li vede mai. Cleanup eredità.
  if (window._tlRoiHandler) {
    try { host.removeEventListener('mousedown', window._tlRoiHandler, true); } catch(_) {}
    window._tlRoiHandler = null;
  }

  // v3.5.0-alpha.23: click+drag su area vuota → modal nuovo booking
  // pre-compilato con start/end dell'intervallo trascinato e risorsa target.
  // Trigger: shift+drag su zona vuota di una risorsa-foglia (id numerico).
  // Disabilita pan/zoom durante il drag come fa la vecchia ROI per evitare
  // conflitto Hammer.js. UX: l'utente vede un overlay rettangolo, al mouseup
  // si apre il modal con le date pre-impostate.
  // v3.5.0-alpha.111.16 — Revert α.111.15 pointerdown (rompeva multi-select).
  // Torna a mousedown. Shift+drag rimane da rinvestigare via overlay approach.
  if (window._tlCreateDragHandler) {
    host.removeEventListener('pointerdown', window._tlCreateDragHandler, true);
    host.removeEventListener('mousedown', window._tlCreateDragHandler, true);
    window._tlCreateDragHandler = null;
  }
  window._tlCreateDragHandler = function(e) {
    if (!e.shiftKey) return;  // gesture: Shift+drag
    if (e.button !== 0) return;
    // alpha.35/36: in modalità area lo Shift+drag non deve creare booking
    // (l'overlay ROI cattura comunque i mousedown, ma guard per coerenza).
    if (window._tlRoiActive === true || window._tlRoiPersistMode === true) return;
    if (e.target.closest && e.target.closest('.vis-item')) return;
    if (e.target.closest && e.target.closest('.vis-labelset, .vis-time-axis')) return;
    if (!tlInstance) return;
    const startProps = tlInstance.getEventProperties(e);
    if (!startProps || !startProps.time) return;
    if (typeof startProps.group !== 'number') return;  // solo risorsa foglia
    e.preventDefault(); e.stopPropagation();
    const prevOpts = {
      moveable: tlInstance.options.moveable !== false,
      zoomable: tlInstance.options.zoomable !== false,
    };
    tlInstance.setOptions({ moveable: false, zoomable: false });
    const startX = e.clientX, startY = e.clientY;
    const overlay = document.createElement('div');
    overlay.id = 'tl-create-rect';
    overlay.style.cssText =
      'position:fixed; border:2px dashed #22c55e; background:rgba(34,197,94,0.12);' +
      ' pointer-events:none; z-index:9998; left:0; top:0; width:0; height:0;' +
      ' display:flex; align-items:center; justify-content:center; color:#22c55e;' +
      ' font-size:11px; font-weight:600;';
    document.body.appendChild(overlay);
    document.body.style.cursor = 'crosshair';
    let endTime = startProps.time;
    const onMove = (ev) => {
      const x1 = Math.min(startX, ev.clientX), x2 = Math.max(startX, ev.clientX);
      const y1 = Math.min(startY, ev.clientY), y2 = Math.max(startY, ev.clientY);
      overlay.style.left = x1 + 'px';
      overlay.style.top = y1 + 'px';
      overlay.style.width = (x2 - x1) + 'px';
      overlay.style.height = (y2 - y1) + 'px';
      const ep = tlInstance.getEventProperties(ev);
      if (ep && ep.time) endTime = ep.time;
      const t0 = Math.min(startProps.time.getTime(), endTime.getTime());
      const t1 = Math.max(startProps.time.getTime(), endTime.getTime());
      const h = (t1 - t0) / 3600000;
      overlay.textContent = `+ Booking · ${h.toFixed(1)}h`;
    };
    const finalize = (ev) => {
      document.removeEventListener('mousemove', onMove, true);
      document.removeEventListener('mouseup', finalize, true);
      document.removeEventListener('keydown', onEsc, true);
      overlay.remove();
      document.body.style.cursor = '';
      tlInstance.setOptions({ moveable: prevOpts.moveable, zoomable: prevOpts.zoomable });
      if (ev.type === 'keydown') return;
      const ep = tlInstance.getEventProperties(ev);
      if (ep && ep.time) endTime = ep.time;
      let s = new Date(Math.min(startProps.time.getTime(), endTime.getTime()));
      let en = new Date(Math.max(startProps.time.getTime(), endTime.getTime()));
      // Se l'utente ha cliccato senza trascinare (delta < 1 min), fallback 1h.
      if ((en - s) < 60000) {
        s = new Date(startProps.time);
        s.setMinutes(0, 0, 0);
        en = new Date(s.getTime() + 60 * 60 * 1000);
      } else {
        // Snap a 5 min per leggibilità
        const snap = (d) => { const m = d.getMinutes(); d.setMinutes(Math.round(m/5)*5, 0, 0); return d; };
        s = snap(s); en = snap(en);
      }
      tlbOpenWithRange(startProps.group, s, en);
    };
    const onEsc = (ev) => {
      if (ev.key !== 'Escape') return;
      document.removeEventListener('mousemove', onMove, true);
      document.removeEventListener('mouseup', finalize, true);
      document.removeEventListener('keydown', onEsc, true);
      overlay.remove();
      document.body.style.cursor = '';
      tlInstance.setOptions({ moveable: prevOpts.moveable, zoomable: prevOpts.zoomable });
    };
    document.addEventListener('mousemove', onMove, true);
    document.addEventListener('mouseup', finalize, true);
    document.addEventListener('keydown', onEsc, true);
  };
  host.addEventListener('mousedown', window._tlCreateDragHandler, true);

  tlUpdateRangeLabel();
}

// ── ROI selezione area (v3.5.0-alpha.36) ──────────────────────
// Approccio: overlay-div trasparente posizionato sopra l'host timeline.
// L'overlay cattura mousedown/move/up — vis-timeline (e Hammer.js) non li
// vedono mai → zero interferenza con pan/zoom. Coordinate clientX/Y →
// time via window range manuale + group via scansione .vis-label rect.
//
// Trigger:
//   - Click sul bottone "📦 Area" in toolbar
//   - Tasto "S" da tastiera (no modifier, fuori da input)
// Uscita: ESC, oppure trigger-toggle di nuovo.

function tlRoiEnable() {
  if (window._tlRoiActive) return;
  const host = document.getElementById('tl-host');
  if (!host || !window._tlInstance) {
    toast('Timeline non attiva (passa alla vista Timeline)', 'warning', 2500);
    return;
  }
  const overlay = document.createElement('div');
  overlay.id = 'tl-roi-overlay';
  const updatePos = () => {
    const r = host.getBoundingClientRect();
    overlay.style.left = r.left + 'px';
    overlay.style.top = r.top + 'px';
    overlay.style.width = r.width + 'px';
    overlay.style.height = r.height + 'px';
  };
  overlay.style.cssText = 'position:fixed; z-index:50; cursor:crosshair;'
    + ' background:rgba(98,114,245,0.04); user-select:none; touch-action:none;';
  updatePos();
  document.body.appendChild(overlay);
  overlay._updatePos = updatePos;
  window.addEventListener('scroll', updatePos, true);
  window.addEventListener('resize', updatePos);
  overlay.addEventListener('mousedown', _tlRoiMousedown);

  window._tlRoiActive = true;
  const btn = document.getElementById('tl-roi-toggle');
  if (btn) {
    btn.classList.add('btn-primary');
    btn.classList.remove('btn-ghost');
  }
  // ESC globale per uscire (skippato se focus su input)
  window._tlRoiEscHandler = (ev) => {
    if (ev.key !== 'Escape' || !window._tlRoiActive) return;
    const ae = document.activeElement;
    if (ae && (ae.tagName === 'INPUT' || ae.tagName === 'TEXTAREA'
               || ae.tagName === 'SELECT' || ae.isContentEditable)) return;
    tlRoiDisable();
  };
  document.addEventListener('keydown', window._tlRoiEscHandler, true);
  toast('📦 Modalità area ON: trascina sulla griglia per selezionare. ESC o S per uscire.',
        'info', 3500);
}

function tlRoiDisable() {
  if (!window._tlRoiActive) return;
  const overlay = document.getElementById('tl-roi-overlay');
  if (overlay) {
    if (overlay._updatePos) {
      window.removeEventListener('scroll', overlay._updatePos, true);
      window.removeEventListener('resize', overlay._updatePos);
    }
    overlay.remove();
  }
  if (window._tlRoiEscHandler) {
    document.removeEventListener('keydown', window._tlRoiEscHandler, true);
    window._tlRoiEscHandler = null;
  }
  window._tlRoiActive = false;
  // Sync flag legacy per evitare regressioni in altri check
  window._tlRoiPersistMode = false;
  const btn = document.getElementById('tl-roi-toggle');
  if (btn) {
    btn.classList.remove('btn-primary');
    btn.classList.add('btn-ghost');
  }
  toast('Modalità area OFF', 'info', 1500);
}

function tlRoiTogglePersist() {
  if (window._tlRoiActive) tlRoiDisable(); else tlRoiEnable();
}

function _tlRoiMousedown(e) {
  if (e.button !== 0) return;
  const tlInstance = window._tlInstance;
  const host = document.getElementById('tl-host');
  if (!tlInstance || !host) return;
  e.preventDefault();
  e.stopPropagation();

  const startX = e.clientX, startY = e.clientY;
  const rect = document.createElement('div');
  rect.id = 'tl-roi-rect';
  rect.style.cssText = 'position:fixed; border:1.5px dashed #6272f5;'
    + ' background:rgba(98,114,245,0.14); pointer-events:none; z-index:9999;'
    + ' left:0; top:0; width:0; height:0; border-radius:3px;'
    + ' box-shadow:0 0 0 1px rgba(98,114,245,0.25), 0 0 12px rgba(98,114,245,0.35);';
  document.body.appendChild(rect);

  const onMove = (ev) => {
    const x1 = Math.min(startX, ev.clientX), x2 = Math.max(startX, ev.clientX);
    const y1 = Math.min(startY, ev.clientY), y2 = Math.max(startY, ev.clientY);
    rect.style.left = x1 + 'px';
    rect.style.top = y1 + 'px';
    rect.style.width = (x2 - x1) + 'px';
    rect.style.height = (y2 - y1) + 'px';
  };

  const finalize = (ev) => {
    document.removeEventListener('mousemove', onMove, true);
    document.removeEventListener('mouseup', finalize, true);
    rect.remove();

    // Calcolo time-range da clientX (relative al center panel della timeline)
    let t0 = null, t1 = null;
    try {
      const centerPanel = host.querySelector('.vis-panel.vis-center');
      if (centerPanel) {
        const cR = centerPanel.getBoundingClientRect();
        const win = tlInstance.getWindow();
        const winSpan = win.end.getTime() - win.start.getTime();
        const ratX = (x) => Math.max(0, Math.min(1, (x - cR.left) / cR.width));
        const xMin = Math.min(startX, ev.clientX);
        const xMax = Math.max(startX, ev.clientX);
        t0 = win.start.getTime() + winSpan * ratX(xMin);
        t1 = win.start.getTime() + winSpan * ratX(xMax);
      }
    } catch(err) { console.warn('ROI time calc failed', err); }
    if (t0 == null) {
      toast('Errore calcolo intervallo ROI', 'error');
      return;
    }

    // alpha.37: la mappatura `.vis-label` index → groupsData numeric era
    // bacata. `.vis-label` include sia gli header reparto (`.vis-nesting-group`)
    // sia le foglie risorsa, mentre groupsData filtrato a numerici dà SOLO
    // le foglie → indici sfasati → groupSet conteneva risorse sbagliate
    // → selezionati anche task in righe sottostanti l'area trascinata.
    //
    // Approccio nuovo: per ogni item che passa il filtro time, leggi la
    // posizione DOM REALE (tlInstance.itemSet.items[id].dom.box) e check
    // y-overlap con il rettangolo. Funziona indipendentemente dalla
    // gerarchia gruppi, dallo stacking, e dal numero di header reparto.
    const yMin = Math.min(startY, ev.clientY);
    const yMax = Math.max(startY, ev.clientY);
    const itemsDS = tlInstance.itemsData;
    const itemSet = tlInstance.itemSet;
    if (!itemsDS || !itemSet || !itemSet.items) {
      toast('Items API non disponibile (vis-timeline)', 'error');
      return;
    }
    const inRange = [];
    for (const it of itemsDS.get()) {
      if (typeof it.id !== 'string' || !it.id.startsWith('a')) continue;
      const its = new Date(it.start).getTime();
      const ite = new Date(it.end).getTime();
      if (its > t1 || ite < t0) continue;
      // Posizione DOM reale dell'item (skip se non renderizzato — fuori
      // viewport, gruppo collassato, ecc.: non si può "rubber-band" qualcosa
      // di non visibile, comportamento corretto)
      const itemObj = itemSet.items[it.id];
      const box = itemObj && itemObj.dom && itemObj.dom.box;
      if (!box) continue;
      const r = box.getBoundingClientRect();
      // Overlap verticale: basta che il rettangolo del rect intersechi
      // l'item, non solo che lo contenga (più tollerante sui bordi)
      if (r.bottom < yMin || r.top > yMax) continue;
      inRange.push(it.id);
    }
    // alpha.38: in modalità area ogni drag SOMMA alla selezione corrente
    // (Matteo: "possiamo aggiungere ulteriore funzione per sommare/aggiungere
    // selezioni rimanendo in modalità Area"). Permette di "pennellare" zone
    // diverse della timeline per costruire una selezione composita.
    // Per azzerare: ESC esce dalla modalità (ma la selezione resta — basta
    // cliccare un item singolo o l'area vuota fuori modalità per sostituirla).
    const current = (tlInstance.getSelection() || [])
      .filter(id => typeof id === 'string' && id.startsWith('a'));
    const before = current.length;
    const merged = Array.from(new Set([...current, ...inRange]));
    const added = merged.length - before;
    if (inRange.length) {
      _tlSetSel(merged);  // v3.5.0-alpha.47.1: wrapper notifica UI (button Bulk + counter)
      const msg = added > 0
        ? `📦 +${added} aggiunti (totale ${merged.length}). Delete per eliminare in blocco.`
        : `📦 ${inRange.length} già in selezione (totale ${merged.length}).`;
      toast(msg, 'info', 4500);
    } else {
      toast('Nessun booking nell\'area', 'info', 1800);
    }
  };

  document.addEventListener('mousemove', onMove, true);
  document.addEventListener('mouseup', finalize, true);
}

// Scorciatoia tastiera "S" (no modifier, fuori da input) per toggle ROI
// — richiesta esplicita Matteo (alpha.36): "modalità senza mouseclick ma
// con combinazione tasti".
// alpha.37: rimossa la guardia su ACTIVE_VIEW (è una const settata al boot
// dal Jinja con il valore della query string, NON aggiornata da setView →
// se l'utente entrava su /planning con view=jobs e poi passava alla tab
// Timeline, ACTIVE_VIEW restava "jobs" e la S era silenziata). Ora si
// controlla la presenza visibile del view-timeline (classe `active`).
(function _tlRoiInitKbd() {
  if (window._tlRoiKbdInit) return;
  window._tlRoiKbdInit = true;
  document.addEventListener('keydown', (ev) => {
    if (ev.key !== 's' && ev.key !== 'S') return;
    if (ev.ctrlKey || ev.metaKey || ev.altKey || ev.shiftKey) return;
    const ae = document.activeElement;
    if (ae && (ae.tagName === 'INPUT' || ae.tagName === 'TEXTAREA'
               || ae.tagName === 'SELECT' || ae.isContentEditable)) return;
    // Solo se la vista timeline è attiva (la const ACTIVE_VIEW non si
    // aggiorna al cambio tab — controlla la classe `active` sul DOM).
    const tlView = document.getElementById('view-timeline');
    if (!tlView || !tlView.classList.contains('active')) return;
    ev.preventDefault();
    tlRoiTogglePersist();
  }, true);
})();

// ── Bulk-edit modal (v3.5.0-alpha.18) ──────────────────────────
// Apre il modal con le opzioni applicabili alla selezione corrente. Usa
// PUT /planning/api/bookings/{primary_id}/bulk-edit (vedi planning.py).
function tlOpenBulkModal() {
  const pv = PlanningView.active();
  if (!pv) return;
  const selA = pv.getSelection();
  if (selA.length < 1) {
    toast('Seleziona almeno un booking (Ctrl/Shift+click, oppure tasto S per modalità area).', 'info', 3000);
    return;
  }
  // v3.5.0-alpha.21: bug fix bulk-edit "impossibile risalire". Pre-fix
  // cercavo b.extendedProps.booking_id ma il backend espone booking_id AL TOP
  // (vedi planning.py riga 694). assignment_id stesso pattern.
  const bookingIds = pv.bookingIdsOf(selA);
  if (!bookingIds.length) {
    toast('Impossibile risalire ai booking selezionati', 'error');
    return;
  }
  document.getElementById('bulk-summary').innerHTML =
    `<b>${bookingIds.length}</b> booking selezionati (${selA.length} righe assignment).
     <span class="text-muted text-sm">Le modifiche saranno applicate in blocco.</span>`;
  // alpha.38: reset di tutti i campi (inclusi nuovi: data assoluta + orari assoluti)
  document.getElementById('bulk-shift-min').value = '';
  // v3.5.0-alpha.66.5.1: rinominato bulk-status → bulk-state
  const bulkStateEl = document.getElementById('bulk-state');
  if (bulkStateEl) bulkStateEl.value = '';
  document.getElementById('bulk-new-start-date').value = '';
  document.getElementById('bulk-abs-start').value = '';
  document.getElementById('bulk-abs-end').value = '';
  // v3.5.0-alpha.63: reset cambio lavorazione + pannello esiti
  const clSel = document.getElementById('bulk-cost-line');
  clSel.innerHTML = '<option value="">— caricamento candidati… —</option>';
  clSel.disabled = true;
  document.getElementById('bulk-cost-line-help').innerHTML = 'Caricamento lavorazioni candidate…';
  const resultBox = document.getElementById('bulk-result-detail');
  resultBox.style.display = 'none';
  resultBox.innerHTML = '';
  document.getElementById('modal-bulk-edit').dataset.bookingIds = bookingIds.join(',');
  openModal('modal-bulk-edit');
  // v3.5.0-alpha.63 — fetch lavorazioni candidate (stesso progetto)
  tlBulkLoadEligibleCostLines(bookingIds);
}

// v3.5.0-alpha.63 — popola la dropdown "Cambia lavorazione" interrogando il
// backend per le JCL candidate (tutte le righe attive del progetto comune).
async function tlBulkLoadEligibleCostLines(bookingIds) {
  const sel = document.getElementById('bulk-cost-line');
  const help = document.getElementById('bulk-cost-line-help');
  try {
    const r = await api('GET', `/planning/api/bookings/bulk-edit/eligible-cost-lines?ids=${bookingIds.join(',')}`);
    if (!r.same_project) {
      sel.innerHTML = '<option value="">— progetti diversi: non disponibile —</option>';
      sel.disabled = true;
      help.innerHTML = `<span style="color:#fbbf24;">⚠ I booking selezionati appartengono a progetti diversi (o non hanno job). Per cambiare lavorazione seleziona booking dello <b>stesso progetto</b>.</span>`;
      return;
    }
    if (!r.lines || !r.lines.length) {
      sel.innerHTML = '<option value="">— nessuna lavorazione disponibile —</option>';
      sel.disabled = true;
      help.innerHTML = 'Il progetto non ha lavorazioni attive su cui spostare i booking.';
      return;
    }
    const opts = ['<option value="">— non cambiare —</option>'];
    for (const cl of r.lines) {
      const qActLab = (cl.quantity_actual != null && cl.quantity_quoted != null)
        ? ` (${cl.quantity_actual}/${cl.quantity_quoted} ${cl.unit || ''})` : '';
      const lbl = `${cl.job_code} · ${cl.description || '—'}${qActLab}`;
      opts.push(`<option value="${cl.id}">${lbl.replace(/</g,'&lt;')}</option>`);
    }
    sel.innerHTML = opts.join('');
    sel.disabled = false;
    help.innerHTML = `Sposta i booking su una diversa lavorazione/job del progetto. ${r.lines.length} candidati. Risorse aggiunte al nuovo job in automatico.`;
  } catch(e) {
    sel.innerHTML = '<option value="">— errore caricamento —</option>';
    sel.disabled = true;
    help.innerHTML = `<span style="color:#fca5a5;">Errore: ${escapeHtml(e.message || '')}</span>`;
  }
}

async function tlSubmitBulkEdit() {
  const modal = document.getElementById('modal-bulk-edit');
  const bookingIds = (modal.dataset.bookingIds || '').split(',').filter(Boolean);
  if (!bookingIds.length) { closeModal('modal-bulk-edit'); return; }
  const shiftMin = (document.getElementById('bulk-shift-min').value || '').trim();
  // v3.5.0-alpha.66.5.1: bulk usa BookingState 5 valori esclusivi.
  const newState = document.getElementById('bulk-state').value;
  // alpha.38: nuovi campi
  const newStartDate = document.getElementById('bulk-new-start-date').value;
  const absStart = document.getElementById('bulk-abs-start').value;
  const absEnd = document.getElementById('bulk-abs-end').value;
  // v3.5.0-alpha.63: cambio lavorazione (e job)
  const newCostLineId = (document.getElementById('bulk-cost-line').value || '').trim();
  if (!shiftMin && !newState && !newStartDate && !absStart && !absEnd && !newCostLineId) {
    toast('Seleziona almeno un\'azione (shift, data, orario assoluto, stato, lavorazione).', 'warning');
    return;
  }
  // not_done richiede motivazione (chiesta inline via prompt)
  let bulkNotDoneReason = '';
  if (newState === 'not_done') {
    bulkNotDoneReason = prompt('Motivo "Non fatto" (richiesto, applicato a TUTTI i booking selezionati):', '') || '';
    if (!bulkNotDoneReason.trim()) {
      toast('Motivazione obbligatoria per "Non fatto"', 'warning');
      return;
    }
  }
  // Snapshot per undo: salva start/end/resource per ogni assignment + execution_status.
  // v3.5.0-alpha.21: booking_id e assignment_id sono al top, execution_status e
  // resource_id dentro extendedProps (cf. planning.py serializer).
  // v3.5.0-alpha.63: salva anche job_cost_line_id e job_id (per undo cambio lavorazione)
  const snaps = [];
  const pv = PlanningView.active();
  let pool = window._tlBookings || [];
  if (pv) {
    try { pool = await pv.getFullBookingsOf(bookingIds.map(Number)); }
    catch (_) { /* senza snapshot l'undo del bulk resta parziale, non blocca */ }
  }
  for (const bid of bookingIds) {
    const items = pool.filter(b => b.booking_id === parseInt(bid));
    if (!items.length) continue;
    const ep = items[0].extendedProps || {};
    snaps.push({
      booking_id: parseInt(bid),
      execution_status: ep.execution_status,
      job_cost_line_id: ep.job_cost_line_id || null,
      job_id: ep.job_id || null,
      assignments: items.map(it => ({
        id: it.assignment_id,
        start: it.start, end: it.end,
        resource_id: it.extendedProps && it.extendedProps.resource_id,
      })),
    });
  }
  const fd = new FormData();
  fd.append('booking_ids', bookingIds.join(','));
  if (shiftMin) fd.append('shift_minutes', String(parseInt(shiftMin, 10) || 0));
  // v3.5.0-alpha.66.5.1: usa nuovo Form param 'state' (BookingState).
  if (newState) {
    fd.append('state', newState);
    if (bulkNotDoneReason) fd.append('not_done_reason', bulkNotDoneReason);
  }
  if (newStartDate) fd.append('new_start_date', newStartDate);
  if (absStart) fd.append('absolute_start_time', absStart);
  if (absEnd) fd.append('absolute_end_time', absEnd);
  if (newCostLineId) fd.append('job_cost_line_id', newCostLineId);
  try {
    const res = await api('PUT', `/planning/api/bookings/${bookingIds[0]}/bulk-edit`, fd);
    const failed = res.failed || [];
    const skipped = res.skipped_locked_count || 0;
    // v3.5.0-alpha.63 — pannello esiti dettagliato (resta nel modal se ci sono fail)
    if (failed.length || skipped) {
      tlBulkRenderResultDetail(res);
    } else {
      closeModal('modal-bulk-edit');
    }
    const totParts = [`✓ ${res.ok} aggiornat${res.ok === 1 ? 'o' : 'i'}`];
    if (failed.length) totParts.push(`⚠ ${failed.length} falliti`);
    if (skipped) totParts.push(`🔒 ${skipped} bloccati (fatturati)`);
    toast(totParts.join(' · '), (failed.length || skipped) ? 'warning' : 'success');
    if (res.ok > 0) {
      const parts = [];
      if (newStartDate) parts.push(`→ ${newStartDate}`);
      if (shiftMin) parts.push(`Shift ${shiftMin}min`);
      if (absStart || absEnd) parts.push(`Orario ${absStart || '–'}/${absEnd || '–'}`);
      if (status) parts.push(`Stato → ${status}`);
      if (newCostLineId) parts.push(`Lavorazione → #${newCostLineId}`);
      tlPushUndo({type:'bulk_edit', snapshots: snaps}, `Bulk: ${parts.join(' + ')}`);
    }
    PlanningView.refresh();
  } catch(e) {
    toast(e.message || 'Errore bulk-edit', 'error');
  }
}

// v3.5.0-alpha.63: render dettagliato dei booking saltati per conflitto/lock.
// Mostrato dentro il modal stesso (resta aperto se fail>0) per dare contesto
// chiaro su CHI è fallito e PERCHÉ.
function tlBulkRenderResultDetail(res) {
  const box = document.getElementById('bulk-result-detail');
  if (!box) return;
  const failed = res.failed || [];
  const skippedN = res.skipped_locked_count || 0;
  let html = `<div style="font-weight:600; margin-bottom:6px;">⚠ Esito dettagliato</div>`;
  if (skippedN) {
    html += `<div style="margin-bottom:6px;">🔒 <b>${skippedN}</b> booking <b>non modificati</b> perché in periodo già fatturato (slice lock). Servono nota credito o cancellazione fattura per sbloccarli.</div>`;
  }
  if (failed.length) {
    html += `<div style="margin-top:6px;">⚠ <b>${failed.length}</b> booking falliti:</div>`;
    html += `<ul style="margin:6px 0 0 18px; padding:0; max-height:160px; overflow:auto;">`;
    for (const f of failed) {
      const reason = f.reason || f.error || 'errore';
      const idLab = f.id ? `#${f.id}` : (f.booking_id ? `#${f.booking_id}` : '?');
      html += `<li style="margin-bottom:2px;"><span class="mono">${idLab}</span> — <span style="color:#fbbf24;">${escapeHtml(String(reason))}</span></li>`;
    }
    html += `</ul>`;
  }
  if ((res.ok || 0) > 0) {
    html += `<div style="margin-top:8px; color:#86efac;">✓ ${res.ok} booking applicati con successo. Chiudi il modal per tornare alla timeline.</div>`;
  }
  box.innerHTML = html;
  box.style.display = '';
}

// v3.5.0-alpha.47.1: helper wrapper per setSelection programmatico.
// Vis-timeline 7.x emette il `select` event SOLO per click utente, non
// quando `setSelection()` è chiamato dal codice (es. ROI/area, select-by-job,
// invert, ecc.). Senza questo wrapper il bottone Bulk e gli indicatori
// counter non si aggiornano dopo selezioni programmatiche → Matteo "Bulk
// non funziona quando bookings multiselected".
// v3.5.0-alpha.172.295 — Adattatore delle viste timeline (PIANO_TIMELINE_CANVAS
// fase 0). Il codice condiviso (bulk, undo/redo, copia/incolla, menu) parlava
// direttamente con vis (`_tlInstance`, `_tlBookings`, `renderTimeline`): ora
// passa da qui, e la vista canvas è la seconda implementazione. Gli id sono
// sempre assignment_id NUMERICI (non 'aN').
//
// Contratto di una vista registrata:
//   id, getSelection(), setSelection(ids), refresh(),
//   bookingIdsOf(aids)          -> [booking_id]
//   assignmentsOfBookings(bids) -> [assignment_id]  (preview cascade delete)
//   snapshot(aid)               -> {start, end, resource_id} | null
//   getFullBookings(aids)       -> Promise<[item /api/bookings]>
//   getFullBookingsOf(bids)     -> Promise<[item /api/bookings]>
//   isBlockedHard(rid, s, e)    -> bool  (ferie/malattia)
//   snapMinutes()               -> passo di snap per paste-mode
//   hostEl()                    -> elemento host (classe paste-mode)
window.PlanningView = {
  _views: {},
  register(view) { this._views[view.id] = view; },
  active() {
    const tab = document.querySelector('.pl-tab.active');
    const id = tab && tab.dataset.view;
    return (id && this._views[id]) || null;
  },
  refresh() {
    const v = this.active();
    return v ? v.refresh() : renderTimeline(true);
  },
};

function _tlItemsByAssignment(aids) {
  const want = new Set((aids || []).map(Number));
  return (window._tlBookings || []).filter(b => want.has(Number(b.assignment_id)));
}

PlanningView.register({
  id: 'timeline',
  getSelection() {
    if (!window._tlInstance) return [];
    return (window._tlInstance.getSelection() || [])
      .filter(id => typeof id === 'string' && id.startsWith('a'))
      .map(id => parseInt(id.substring(1), 10));
  },
  setSelection(ids) { _tlSetSel((ids || []).map(id => 'a' + id)); },
  refresh() { return renderTimeline(true); },
  bookingIdsOf(aids) {
    return [...new Set(_tlItemsByAssignment(aids).map(b => b.booking_id).filter(Boolean))];
  },
  assignmentsOfBookings(bids) {
    const want = new Set((bids || []).map(Number));
    const all = (typeof itemsDS !== 'undefined' && itemsDS) ? itemsDS.get() : (window._tlBookings || []);
    return all.filter(it => it.booking_id && want.has(Number(it.booking_id)) && it.assignment_id)
              .map(it => Number(it.assignment_id));
  },
  snapshot(aid) {
    const b = _tlItemsByAssignment([aid])[0];
    return b ? { start: b.start, end: b.end, resource_id: b.extendedProps && b.extendedProps.resource_id } : null;
  },
  async getFullBookings(aids) { return _tlItemsByAssignment(aids); },
  async getFullBookingsOf(bids) {
    const want = new Set((bids || []).map(Number));
    return (window._tlBookings || []).filter(b => want.has(Number(b.booking_id)));
  },
  isBlockedHard: null,   // usa _tlUnavailabilities (default di tlIsResourceBlockedHard)
  snapMinutes() { return {day:15, week:30, month:60, quarter:60}[tlZoom] || 30; },
  hostEl() { return document.getElementById('tl-host'); },
});

function _tlSetSel(ids) {
  if (!window._tlInstance) return;
  try { window._tlInstance.setSelection(ids); } catch(_) {}
  // Aggiorna anche cache sticky (α.42) per coerenza
  window._tlPrevSelection = Array.isArray(ids) ? ids.slice() : [];
  // Sincronizza UI (bottone Bulk + counter pannello)
  if (typeof tlOnSelectionChange === 'function') tlOnSelectionChange();
}

// Mostra/nasconde il bottone Bulk e Selezione area in base alla selezione corrente.
// v3.5.0-alpha.45: bottone sempre visibile, disabled se no selezione (era
// display:none → Matteo "sparito"). Counter inline nel title per chiarezza.
function tlOnSelectionChange() {
  const pv = PlanningView.active();
  const selA = pv ? pv.getSelection() : [];
  for (const btn of [document.getElementById('tl-bulk-btn-toolbar'),
                     document.getElementById('pc-bulk-btn')]) {
    if (!btn) continue;
    const has = selA.length >= 1;
    btn.disabled = !has;
    btn.style.opacity = has ? '1' : '0.4';
    btn.style.background = has ? 'rgba(98,114,245,0.18)' : '';
    btn.style.color = has ? 'var(--indigo2,#7e8ef7)' : '';
    btn.title = has
      ? `Modifica in blocco i ${selA.length} booking selezionat${selA.length === 1 ? 'o' : 'i'}`
      : 'Modifica in blocco i booking selezionati (richiede selezione attiva)';
    btn.textContent = has ? `✏ Bulk (${selA.length})` : '✏ Bulk';
  }
  // v3.5.0-alpha.172.20 — bottone bulk delete
  for (const delBtn of [document.getElementById('tl-bulk-delete-btn-toolbar'),
                        document.getElementById('pc-bulk-delete-btn')]) {
    if (!delBtn) continue;
    const has = selA.length >= 1;
    delBtn.disabled = !has;
    delBtn.style.opacity = has ? '1' : '0.4';
    delBtn.style.background = has ? 'rgba(244,63,94,0.18)' : '';
    delBtn.style.color = has ? '#fb7185' : '';
    delBtn.title = has
      ? `Elimina in blocco ${selA.length} assignment selezionat${selA.length === 1 ? 'a' : 'e'} (cascade booking se ultima)`
      : 'Elimina in blocco le assignment selezionate (richiede selezione attiva)';
    delBtn.textContent = has ? `🗑 Elimina (${selA.length})` : '🗑 Elimina';
  }
  // v3.5.0-alpha.24: aggiorna anche il counter del pannello selezione
  if (typeof tlSelectPanelUpdateCounter === 'function') tlSelectPanelUpdateCounter();
}

// v3.5.0-alpha.172.20 — Bulk delete: 1 call atomica server-side invece di
// loop sequenziale (path Delete key pre-α.172.20 era N call HTTP serial).
// Cascade server: espande assignment_ids → tutti gli assignment dei booking
// selezionati. Se booking perde l'ultima → status=cancelled.
async function tlBulkDeleteSelection() {
  const pv = PlanningView.active();
  if (!pv) return;
  const aIds = pv.getSelection();
  if (aIds.length === 0) {
    toast('Nessun assignment selezionato', 'warning');
    return;
  }
  // Espandi selezione client-side per messaggio chiaro (cascade preview)
  const bookingIds = new Set(pv.bookingIdsOf(aIds));
  const cascadeA = new Set(aIds);
  for (const aid of pv.assignmentsOfBookings([...bookingIds])) cascadeA.add(aid);
  const cascade = cascadeA.size > aIds.length;
  const msg = cascade
    ? `Eliminare ${cascadeA.size} assegnazioni? (cascade su ${bookingIds.size} booking — incluse risorse linkate non selezionate)`
    : `Eliminare ${cascadeA.size} assegnazioni selezionate?`;
  if (!confirm(msg)) return;
  try {
    const fd = new FormData();
    fd.append('assignment_ids', [...cascadeA].join(','));
    const res = await api('POST', '/planning/api/booking-assignments/bulk-delete', fd);
    let label = `${res.deleted_assignments} eliminate`;
    if (res.cancelled_bookings) label += ` · ${res.cancelled_bookings} booking cancellati`;
    if (res.skipped_billed) label += ` · ${res.skipped_billed} skip (slice fatturate)`;
    toast(label, res.skipped_billed ? 'warning' : 'success');
    if (pv.id !== 'timeline') {
      pv.setSelection([]);
      return pv.refresh();
    }
    // v3.5.0-alpha.172.21 — Patch granulare via DataSet (no full rebuild)
    tlIncrementalRemoveAssignments([...cascadeA]);
    const survivedBookings = [...bookingIds].filter(bid => {
      return itemsDS && itemsDS.get({filter: it => it.booking_id === bid}).length > 0;
    });
    if (survivedBookings.length) await tlIncrementalRefresh(survivedBookings);
  } catch (e) {
    toast('Bulk delete fallito: ' + (e && e.message ? e.message : 'errore'), 'error');
    console.error(e);
    PlanningView.refresh();
  }
}

// ── v3.5.0-alpha.21: selezione multipla via menu (alternativa affidabile a ROI shift+drag) ──
function tlSelectMenuToggle(ev) {
  ev.stopPropagation();
  const m = document.getElementById('tl-select-menu');
  if (!m) return;
  const isOpen = m.style.display !== 'none';
  m.style.display = isOpen ? 'none' : 'block';
  if (!isOpen) {
    const closer = (e) => {
      if (!m.contains(e.target)) {
        m.style.display = 'none';
        document.removeEventListener('mousedown', closer, true);
      }
    };
    setTimeout(() => document.addEventListener('mousedown', closer, true), 50);
  }
}

function _tlAllAssignmentItems() {
  // Tutti gli items visibili nel range corrente della timeline che sono booking
  // assignments (id 'aN'). Ignoriamo background unavailability e separatori.
  if (!window._tlInstance) return [];
  const ds = window._tlInstance.itemsData;
  if (!ds) return [];
  const all = ds.get();
  return all.filter(it => typeof it.id === 'string' && it.id.startsWith('a'));
}

function tlSelectAllVisible() {
  const items = _tlAllAssignmentItems();
  if (!items.length) { toast('Nessun booking nel range visibile', 'info'); return; }
  // Filtra al range visibile (timeline.window)
  const win = window._tlInstance.getWindow();
  const ws = win.start.getTime(), we = win.end.getTime();
  const ids = items.filter(it => {
    const its = new Date(it.start).getTime();
    const ite = new Date(it.end).getTime();
    return its < we && ite > ws;
  }).map(it => it.id);
  // v3.5.0-alpha.172.39 (Sprint 4.C) — _tlSetSel wrapper invece di
  // setSelection diretto: garantisce fire select event per Bulk button + counter
  _tlSetSel(ids);
  toast(`${ids.length} booking selezionati`, 'success');
  document.getElementById('tl-select-menu').style.display = 'none';
  tlOnSelectionChange();
}

function tlSelectByJob() {
  document.getElementById('tl-select-menu').style.display = 'none';
  const bookings = window._tlBookings || [];
  if (!bookings.length) { toast('Nessun booking caricato', 'info'); return; }
  // Costruisci elenco {job_id: title} unico
  const jobsMap = new Map();
  for (const b of bookings) {
    const jid = b.extendedProps && b.extendedProps.job_id;
    if (!jid) continue;
    if (!jobsMap.has(jid)) {
      // Estrai titolo dal title del booking (formato "JOBCODE — Title")
      jobsMap.set(jid, b.title || `Job #${jid}`);
    }
  }
  if (!jobsMap.size) { toast('Nessun job trovato nei booking', 'info'); return; }
  const choices = [...jobsMap.entries()].map(([id, title]) => `${id} · ${title}`).join('\n');
  const picked = prompt(`Inserisci ID job da selezionare (lista disponibile):\n\n${choices}\n\nID:`, '');
  if (!picked) return;
  const jid = parseInt(picked.trim(), 10);
  if (!jid) return;
  const ids = bookings
    .filter(b => b.extendedProps && b.extendedProps.job_id === jid)
    .map(b => b.id);
  if (!ids.length) { toast('Nessun booking per quel job', 'info'); return; }
  _tlSetSel(ids);  // v3.5.0-alpha.172.39 Sprint 4.C
  toast(`${ids.length} booking del job ${jid} selezionati`, 'success');
  tlOnSelectionChange();
}

function tlSelectByResource() {
  document.getElementById('tl-select-menu').style.display = 'none';
  const bookings = window._tlBookings || [];
  if (!bookings.length) { toast('Nessun booking caricato', 'info'); return; }
  const resMap = new Map();
  for (const b of bookings) {
    const rid = b.extendedProps && b.extendedProps.resource_id;
    if (!rid) continue;
    if (!resMap.has(rid)) {
      // Estrai resource name da title (parte prima del separatore)
      resMap.set(rid, b.title?.split('—')[0]?.trim() || `Risorsa #${rid}`);
    }
  }
  if (!resMap.size) { toast('Nessuna risorsa trovata', 'info'); return; }
  const choices = [...resMap.entries()].map(([id, name]) => `${id} · ${name}`).join('\n');
  const picked = prompt(`Inserisci ID risorsa da selezionare:\n\n${choices}\n\nID:`, '');
  if (!picked) return;
  const rid = parseInt(picked.trim(), 10);
  if (!rid) return;
  const ids = bookings
    .filter(b => b.extendedProps && b.extendedProps.resource_id === rid)
    .map(b => b.id);
  if (!ids.length) { toast('Nessun booking per quella risorsa', 'info'); return; }
  _tlSetSel(ids);  // v3.5.0-alpha.172.39 Sprint 4.C
  toast(`${ids.length} booking della risorsa ${rid} selezionati`, 'success');
  tlOnSelectionChange();
}

function tlSelectByDate() {
  document.getElementById('tl-select-menu').style.display = 'none';
  const from = prompt('Data inizio (YYYY-MM-DD):', new Date().toISOString().slice(0, 10));
  if (!from) return;
  const to = prompt('Data fine (YYYY-MM-DD):', from);
  if (!to) return;
  const fs = new Date(from + 'T00:00:00').getTime();
  const fe = new Date(to + 'T23:59:59').getTime();
  if (isNaN(fs) || isNaN(fe)) { toast('Date non valide', 'error'); return; }
  const items = _tlAllAssignmentItems();
  const ids = items.filter(it => {
    const its = new Date(it.start).getTime();
    const ite = new Date(it.end).getTime();
    return its < fe && ite > fs;
  }).map(it => it.id);
  if (!ids.length) { toast('Nessun booking nel range', 'info'); return; }
  _tlSetSel(ids);  // v3.5.0-alpha.172.39 Sprint 4.C
  toast(`${ids.length} booking selezionati`, 'success');
  tlOnSelectionChange();
}

function tlClearSelection() {
  document.getElementById('tl-select-menu').style.display = 'none';
  _tlSetSel([]);  // v3.5.0-alpha.172.39 Sprint 4.C
  tlOnSelectionChange();
  // v3.5.0-alpha.24: aggiorna counter pannello
  if (typeof tlSelectPanelUpdateCounter === 'function') tlSelectPanelUpdateCounter();
}

// ── v3.5.0-alpha.24: pannello selezione "stile filtri" ──────────
// Toggle che apre un pannello orizzontale sopra la timeline con dropdown
// Job/Risorsa/Stato/Priorità + bottoni Applica/Inverti/Pulisci. Quando il
// pannello è aperto la classe `tl-select-panel-open` sul body attiva il
// glow pulsante sui selezionati. Il dropdown legacy ▾ resta come scorciatoia.
function tlSelectPanelToggle() {
  const panel = document.getElementById('tl-select-panel');
  if (!panel) return;
  const open = panel.style.display !== 'none';
  if (open) {
    panel.style.display = 'none';
    document.body.classList.remove('tl-select-panel-open');
    return;
  }
  // Popolazione dropdown a partire dai bookings caricati nel range visibile.
  _tlSelectPanelPopulateFilters();
  panel.style.display = '';
  document.body.classList.add('tl-select-panel-open');
  tlSelectPanelUpdateCounter();
  if (typeof mfApplySearchable === 'function') mfApplySearchable(panel);
}

function _tlSelectPanelPopulateFilters() {
  const bookings = window._tlBookings || [];
  const jobs = new Map();
  const resources = new Map();
  for (const b of bookings) {
    const p = b.extendedProps || {};
    if (p.job_id && !jobs.has(p.job_id)) {
      jobs.set(p.job_id, `${p.job_code || ''} ${p.job_title || ''}`.trim() || ('Job #'+p.job_id));
    }
    if (p.resource_id && !resources.has(p.resource_id)) {
      const r = (RESOURCES_SEED || []).find(x => x.id === p.resource_id);
      resources.set(p.resource_id, r ? r.name : ('Risorsa #'+p.resource_id));
    }
  }
  const _setOptions = (selId, map, placeholder) => {
    const el = document.getElementById(selId);
    if (!el) return;
    const cur = el.value;
    el.innerHTML = `<option value="">${placeholder}</option>` +
      [...map.entries()].sort((a,b) => String(a[1]).localeCompare(b[1]))
        .map(([id, name]) => `<option value="${id}">${escapeHtml(name)}</option>`).join('');
    if (cur && map.has(parseInt(cur, 10))) el.value = cur;
  };
  _setOptions('tlsp-job', jobs, '— Job —');
  _setOptions('tlsp-resource', resources, '— Risorsa —');
}

function tlSelectPanelApply() {
  if (!window._tlInstance) return;
  const ds = window._tlInstance.itemsData;
  if (!ds) return;
  const fJob  = document.getElementById('tlsp-job').value;
  const fRes  = document.getElementById('tlsp-resource').value;
  const fStat = document.getElementById('tlsp-status').value;
  const fPrio = document.getElementById('tlsp-priority').value;
  const bookings = window._tlBookings || [];
  const ids = [];
  for (const it of ds.get()) {
    if (typeof it.id !== 'string' || !it.id.startsWith('a')) continue;
    const b = bookings.find(x => x.id === it.id);
    const p = (b && b.extendedProps) || {};
    if (fJob  && String(p.job_id) !== fJob) continue;
    if (fRes  && String(p.resource_id) !== fRes) continue;
    // v3.5.0-alpha.66.5.1: filtra su state canonico (5 valori). Fallback
    // derivazione legacy se backend non lo espone ancora.
    if (fStat) {
      let bookingState = p.state;
      if (!bookingState) {
        if (p.status === 'cancelled') bookingState = 'cancelled';
        else if (p.status === 'tentative') bookingState = 'tentative';
        else if (p.execution_status === 'in_progress') bookingState = 'in_progress';
        else if (p.execution_status === 'done') bookingState = 'done';
        else if (p.execution_status === 'not_done') bookingState = 'not_done';
        else bookingState = 'confirmed';
      }
      if (bookingState !== fStat) continue;
    }
    if (fPrio && String(p.priority || 'normal') !== fPrio) continue;
    ids.push(it.id);
  }
  _tlSetSel(ids);  // v3.5.0-alpha.172.39 Sprint 4.C
  tlOnSelectionChange();
  tlSelectPanelUpdateCounter();
  if (!ids.length) toast('Nessun booking soddisfa i filtri', 'info', 1800);
  else toast(`${ids.length} booking selezionati`, 'success', 1800);
}

function tlSelectPanelInvert() {
  if (!window._tlInstance) return;
  const ds = window._tlInstance.itemsData;
  if (!ds) return;
  const cur = new Set(window._tlInstance.getSelection() || []);
  const all = ds.get().filter(it => typeof it.id === 'string' && it.id.startsWith('a')).map(it => it.id);
  const inv = all.filter(id => !cur.has(id));
  _tlSetSel(inv);  // v3.5.0-alpha.172.39 Sprint 4.C
  tlOnSelectionChange();
  tlSelectPanelUpdateCounter();
  toast(`Inversione: ${inv.length} ora selezionati`, 'info', 1500);
}

function tlSelectPanelUpdateCounter() {
  const el = document.getElementById('tlsp-counter');
  if (!el) return;
  const sel = window._tlInstance ? (window._tlInstance.getSelection() || []) : [];
  const n = sel.filter(id => typeof id === 'string' && id.startsWith('a')).length;
  el.textContent = `${n} selezionati`;
  const bulkBtn = document.getElementById('tlsp-bulk');
  if (bulkBtn) bulkBtn.style.display = n >= 1 ? '' : 'none';
}

// ── Modal "Nuovo/Edit booking" — multi-row assignments (v3.4.16.1) ─
function _toLocalDtInput(d) {
  const pad = n => String(n).padStart(2,'0');
  return d.getFullYear()+'-'+pad(d.getMonth()+1)+'-'+pad(d.getDate())+'T'+pad(d.getHours())+':'+pad(d.getMinutes());
}
function _splitDate(d) {
  const pad = n => String(n).padStart(2,'0');
  return {
    date: d.getFullYear()+'-'+pad(d.getMonth()+1)+'-'+pad(d.getDate()),
    time: pad(d.getHours())+':'+pad(d.getMinutes()),
  };
}
function _combineDt(dateStr, timeStr) {
  if (!dateStr || !timeStr) return null;
  return new Date(dateStr + 'T' + timeStr);
}

// ── Time picker custom ─────────────────────────────────────
function _initTimePicker() {
  const hours = document.getElementById('tlb-tp-hours');
  const mins = document.getElementById('tlb-tp-mins');
  if (!hours || !mins || hours.children.length) return; // già fatto
  const pad = n => String(n).padStart(2,'0');
  for (let h = 0; h < 24; h++) {
    const c = document.createElement('div');
    c.className = 'tp-cell';
    c.dataset.h = h;
    c.textContent = pad(h);
    c.addEventListener('click', () => tlbSetTimePart('h', h));
    hours.appendChild(c);
  }
  for (const m of [0, 15, 30, 45]) {
    const c = document.createElement('div');
    c.className = 'tp-cell';
    c.dataset.m = m;
    c.textContent = pad(m);
    c.addEventListener('click', () => tlbSetTimePart('m', m));
    mins.appendChild(c);
  }
}

function tlbOpenTimePicker(targetId) {
  _initTimePicker();
  const trigger = document.querySelector(`[data-tp="${targetId}"]`);
  const popup = document.getElementById('tlb-tp-popup');
  if (!trigger || !popup) return;
  popup.dataset.target = targetId;
  const rect = trigger.getBoundingClientRect();
  popup.style.left = rect.left + 'px';
  popup.style.top = (rect.bottom + 4) + 'px';
  popup.style.display = 'block';
  // Riposiziona se sfora
  const pr = popup.getBoundingClientRect();
  if (pr.right > window.innerWidth) popup.style.left = (window.innerWidth - pr.width - 10) + 'px';
  if (pr.bottom > window.innerHeight) popup.style.top = (rect.top - pr.height - 4) + 'px';
  // Highlight selezione corrente + scrollIntoView
  const cur = document.getElementById(targetId).value || '00:00';
  const [hStr, mStr] = cur.split(':');
  const h = Number(hStr), m = Number(mStr);
  document.querySelectorAll('#tlb-tp-hours .tp-cell').forEach(c => {
    const sel = Number(c.dataset.h) === h;
    c.classList.toggle('selected', sel);
    if (sel) c.scrollIntoView({block: 'center'});
  });
  document.querySelectorAll('#tlb-tp-mins .tp-cell').forEach(c => {
    const sel = Number(c.dataset.m) === m;
    c.classList.toggle('selected', sel);
    if (sel) c.scrollIntoView({block: 'center'});
  });
  // Click outside chiude
  setTimeout(() => {
    document.addEventListener('mousedown', _tlbTpOutside, true);
  }, 50);
}
function _tlbTpOutside(e) {
  const popup = document.getElementById('tlb-tp-popup');
  if (popup.contains(e.target)) return;
  if (e.target.matches('[data-tp]')) return; // click su altro trigger
  popup.style.display = 'none';
  document.removeEventListener('mousedown', _tlbTpOutside, true);
}
function tlbSetTimePart(part, value) {
  const popup = document.getElementById('tlb-tp-popup');
  const target = popup.dataset.target;
  if (!target) return;
  const inp = document.getElementById(target);
  const pad = n => String(n).padStart(2,'0');
  let [h, m] = (inp.value || '00:00').split(':');
  if (part === 'h') h = pad(value);
  if (part === 'm') m = pad(value);
  const newVal = `${h}:${m}`;
  inp.value = newVal;
  const trigger = document.querySelector(`[data-tp="${target}"]`);
  if (trigger) trigger.textContent = newVal;
  // Highlight
  document.querySelectorAll('#tlb-tp-hours .tp-cell').forEach(c => c.classList.toggle('selected', Number(c.dataset.h) === Number(h)));
  document.querySelectorAll('#tlb-tp-mins .tp-cell').forEach(c => c.classList.toggle('selected', Number(c.dataset.m) === Number(m)));
  // Sync hidden combinato e duration display
  if (target === 'tlb-start-time') tlbSyncStart();
  else if (target === 'tlb-end-time') tlbSyncEnd();
  tlbUpdateDurationDisplay();
}

function _tlbReset() {
  document.getElementById('tlb-editing-booking-id').value = '';
  // v3.5.0-alpha.10: editor (non can_create_booking) vede modale come "Richiesta"
  if (CAN_CREATE_BOOKING) {
    document.getElementById('tlb-modal-title').textContent = 'Nuovo booking';
    document.getElementById('tlb-submit').textContent = 'Crea booking';
  } else {
    document.getElementById('tlb-modal-title').textContent = '📩 Richiedi booking';
    document.getElementById('tlb-submit').textContent = 'Invia richiesta';
  }
  document.getElementById('tlb-kind').value = 'project';
  document.getElementById('tlb-job-search').value = '';
  document.getElementById('tlb-job-search').placeholder = 'scegli prima il progetto…';
  document.getElementById('tlb-job-id').value = '';
  document.getElementById('tlb-job-suggestions').style.display = 'none';
  // v3.4.54 — project picker
  const ps = document.getElementById('tlb-project-search'); if (ps) ps.value = '';
  const pi = document.getElementById('tlb-project-id'); if (pi) pi.value = '';
  const psg = document.getElementById('tlb-project-suggestions'); if (psg) psg.style.display = 'none';
  // v3.4.53 — pulizia campi nuovi
  const qs = document.getElementById('tlb-quote-status'); if (qs) qs.value = '';
  const lk = document.getElementById('tlb-line-kind'); if (lk) lk.value = '';
  const lm = document.getElementById('tlb-line-meta'); if (lm) lm.textContent = '';
  document.getElementById('tlb-line').innerHTML = '<option value="">— scegli quotazione prima —</option>';
  document.getElementById('tlb-line-group').style.display = 'none';
  document.getElementById('tlb-notes').value = '';
  // v3.5.0-alpha.22: priority semaforo
  tlbSetPriorityUI('normal');
  // v3.5.0-alpha.66.5: reset state a tentative (default per create)
  const stEl = document.getElementById('tlb-state');
  if (stEl) stEl.value = 'tentative';
  const ndr = document.getElementById('tlb-not-done-reason');
  if (ndr) ndr.value = '';
  const ndrRow = document.getElementById('tlb-not-done-reason-row');
  if (ndrRow) ndrRow.style.display = 'none';
  document.getElementById('tlb-assignments').innerHTML = '';
  // v3.5.0-alpha.66.1: nascondi warning duplicate-overlap residuo
  const dw = document.getElementById('tlb-duplicate-warning');
  if (dw) dw.style.display = 'none';
  const ss = document.getElementById('tlb-smart-split');
  if (ss) ss.checked = false;
  // α.172.179: reset blocco ore fatturabili (default mode=max, nascosto)
  const bkBlock = document.getElementById('bk-billable-block');
  if (bkBlock) bkBlock.style.display = 'none';
  const bkMax = document.querySelector('input[name=bk-billable-mode][value=max]');
  if (bkMax) bkMax.checked = true;
  const bkTot = document.getElementById('bk-billable-total');
  if (bkTot) bkTot.textContent = '—';
  const bkMan = document.getElementById('bk-billable-manual');
  if (bkMan) { bkMan.value = ''; bkMan.disabled = true; }
  const bkRes = document.getElementById('bk-billable-res');
  if (bkRes) { bkRes.disabled = true; bkRes.removeAttribute('data-ids'); }
  const re = document.getElementById('tlb-recur-enabled');
  if (re) { re.checked = false; document.getElementById('tlb-recur-fields').style.display = 'none'; }
  const ru = document.getElementById('tlb-recur-until');
  if (ru) ru.value = '';
  // v3.5.0-alpha.63 — ripristina label ricorrenza per modalità "nuovo"
  // (in tlbOpenEdit la label cambia in "Estendi come serie")
  const rLabReset = document.getElementById('tlb-recur-label');
  const rHintReset = document.getElementById('tlb-recur-hint');
  if (rLabReset) rLabReset.textContent = 'Ricorri';
  if (rHintReset) rHintReset.textContent = '— crea N booking distinti su giorni ricorrenti (es. ogni martedì)';
  const tpp = document.getElementById('tlb-tp-popup');
  if (tpp) tpp.style.display = 'none';
  // v3.4.50: ripristina preferenza sync orario + aggiorna lista preset
  const syncCb = document.getElementById('tlb-sync-times');
  if (syncCb) {
    try { syncCb.checked = localStorage.getItem('mf_tlb_sync_times') === '1'; } catch(_) {}
  }
  // Carica preset in background (non bloccante)
  if (typeof tlbLoadPresets === 'function') tlbLoadPresets();
}

// ── Multi-row assignments ──────────────────────────────────
function _resourceOptionsHTML(selectedId) {
  // Raggruppate per reparto
  const byDept = {};
  for (const r of RESOURCES_SEED) {
    const k = r.dept || 0;
    (byDept[k] = byDept[k] || []).push(r);
  }
  let html = '<option value="">— scegli risorsa —</option>';
  for (const d of DEPARTMENTS_SEED) {
    if (!byDept[d.id]) continue;
    html += `<optgroup label="${escapeHtml(d.name)}">`;
    for (const r of byDept[d.id]) {
      const sel = r.id === selectedId ? ' selected' : '';
      html += `<option value="${r.id}"${sel}>${escapeHtml(r.name)}</option>`;
    }
    html += '</optgroup>';
  }
  if (byDept[0]) {
    html += '<optgroup label="Senza reparto">';
    for (const r of byDept[0]) {
      const sel = r.id === selectedId ? ' selected' : '';
      html += `<option value="${r.id}"${sel}>${escapeHtml(r.name)}</option>`;
    }
    html += '</optgroup>';
  }
  return html;
}

// v3.4.22: nuova riga eredita data/orari dalla prima (UX fix)
function tlbAddAssignmentRowFromFirst() {
  const firstRow = document.querySelector('#tlb-assignments .tlb-ass-row');
  if (!firstRow) {
    tlbAddAssignmentRow();
    return;
  }
  const sd = firstRow.querySelector('.tlb-ass-start-date').value;
  const st = firstRow.querySelector('.tlb-ass-start-time').value;
  const ed = firstRow.querySelector('.tlb-ass-end-date').value;
  const et = firstRow.querySelector('.tlb-ass-end-time').value;
  // Costruiamo ISO solo se entrambi i campi data+ora ci sono
  let startIso = null, endIso = null;
  if (sd && st) startIso = new Date(sd + 'T' + st).toISOString();
  if (ed && et) endIso = new Date(ed + 'T' + et).toISOString();
  tlbAddAssignmentRow({start: startIso, end: endIso});
}

function tlbAddAssignmentRow(preset) {
  // preset: {resource_id, start, end} opzionali
  const row = document.createElement('div');
  row.className = 'tlb-ass-row';
  const sd = preset && preset.start ? _splitDate(new Date(preset.start)) : {date:'', time:'09:00'};
  const ed = preset && preset.end ? _splitDate(new Date(preset.end)) : {date:'', time:'18:00'};
  const resId = preset ? preset.resource_id : null;
  row.innerHTML = `
    <span class="ass-num">Risorsa #?</span>
    <div style="display:flex; gap:8px; align-items:center; margin-bottom:8px;">
      <select class="tlb-ass-resource form-select" style="flex:1;" onchange="tlbAssOnChange(this)">${_resourceOptionsHTML(resId)}</select>
      <button type="button" class="btn btn-ghost btn-sm tlb-ass-remove" title="Rimuovi" onclick="tlbRemoveAssignmentRow(this)">✕</button>
    </div>
    <div class="ass-labels">
      <div>Inizio · Data</div>
      <div>Ora</div>
      <div>Fine · Data</div>
      <div>Ora</div>
    </div>
    <div class="ass-grid">
      <input type="date" class="tlb-ass-start-date form-input" value="${sd.date}" oninput="tlbAssOnChange(this)">
      <input type="time" class="tlb-ass-start-time form-input" step="900" value="${sd.time}" oninput="tlbAssOnChange(this)">
      <input type="date" class="tlb-ass-end-date form-input" value="${ed.date}" oninput="tlbAssOnChange(this)">
      <input type="time" class="tlb-ass-end-time form-input" step="900" value="${ed.time}" oninput="tlbAssOnChange(this)">
    </div>
    <div class="ass-footer">
      <span class="duration">Durata: <b class="tlb-ass-duration">—</b></span>
      <span class="presets">
        <button type="button" class="btn btn-ghost btn-sm" onclick="tlbAssSetDur(this,1)">1h</button>
        <button type="button" class="btn btn-ghost btn-sm" onclick="tlbAssSetDur(this,2)">2h</button>
        <button type="button" class="btn btn-ghost btn-sm" onclick="tlbAssSetDur(this,4)">4h</button>
        <button type="button" class="btn btn-ghost btn-sm" onclick="tlbAssSetDur(this,8)">8h</button>
        <button type="button" class="btn btn-ghost btn-sm" onclick="tlbAssSetDurDays(this,2)">2gg</button>
        <button type="button" class="btn btn-ghost btn-sm" onclick="tlbAssSetDurDays(this,5)">1sett</button>
      </span>
    </div>
  `;
  document.getElementById('tlb-assignments').appendChild(row);
  tlbAssUpdateDuration(row);
  _tlbUpdateRemoveButtons();
}

function tlbRemoveAssignmentRow(btn) {
  const rows = document.querySelectorAll('#tlb-assignments .tlb-ass-row');
  if (rows.length <= 1) {
    toast('Almeno 1 risorsa richiesta', 'warning');
    return;
  }
  const row = btn.closest('.tlb-ass-row');
  if (row) row.remove();
  _tlbUpdateRemoveButtons();
  // v3.5.0-alpha.66.1: dopo remove rilegge l'eventuale duplicate-overlap
  // (l'utente potrebbe aver risolto l'anomalia rimuovendo una delle righe).
  if (typeof _tlbCheckDuplicateOverlaps === 'function') _tlbCheckDuplicateOverlaps();
}

function _tlbUpdateRemoveButtons() {
  const rows = document.querySelectorAll('#tlb-assignments .tlb-ass-row');
  rows.forEach((r, idx) => {
    const btn = r.querySelector('.tlb-ass-remove');
    if (btn) btn.disabled = rows.length <= 1;
    const num = r.querySelector('.ass-num');
    if (num) num.textContent = `Risorsa #${idx + 1}`;
  });
  // Aggiorna counter nella label
  const counter = document.getElementById('tlb-ass-counter');
  if (counter) counter.textContent = `(${rows.length})`;
  // α.172.179: ricalcola visibilità + total blocco ore fatturabili al cliente
  if (typeof bkRefreshBillable === 'function') bkRefreshBillable();
}

function tlbAssOnChange(el) {
  const row = el.closest('.tlb-ass-row');
  if (row) tlbAssUpdateDuration(row);
  // v3.5.0-alpha.66.1: live re-check duplicate-overlap ad ogni cambio
  // (cambio risorsa o orario). Throttle leggero per evitare flickering.
  clearTimeout(window._tlbDupCheckTimer);
  window._tlbDupCheckTimer = setTimeout(_tlbCheckDuplicateOverlaps, 80);
  // v3.4.50: sync orario tra risorse se la spunta è ON e la riga toccata
  // è la prima. Propaga start/end (date+time) a tutte le altre.
  const syncOn = document.getElementById('tlb-sync-times')?.checked;
  if (syncOn && row) {
    const rows = document.querySelectorAll('#tlb-assignments .tlb-ass-row');
    if (rows[0] === row) {
      const sd = row.querySelector('.tlb-ass-start-date').value;
      const st = row.querySelector('.tlb-ass-start-time').value;
      const ed = row.querySelector('.tlb-ass-end-date').value;
      const et = row.querySelector('.tlb-ass-end-time').value;
      for (let i = 1; i < rows.length; i++) {
        rows[i].querySelector('.tlb-ass-start-date').value = sd;
        rows[i].querySelector('.tlb-ass-start-time').value = st;
        rows[i].querySelector('.tlb-ass-end-date').value = ed;
        rows[i].querySelector('.tlb-ass-end-time').value = et;
        tlbAssUpdateDuration(rows[i]);
      }
    }
  }
  // v3.4.53: cambio risorsa → ricalcola dipartimenti → ricarica lavorazioni
  // (se una quote è già selezionata)
  if (el.classList && el.classList.contains('tlb-ass-resource')) {
    tlbReloadLinesIfQuoteSelected();
  }
  // α.172.179: aggiorna blocco "Ore fatturabili al cliente" (visibile >=2 human)
  bkRefreshBillable();
}

// ── α.172.179: Ore fatturabili al cliente (blocco inline modal booking) ──
// Visibile SOLO con >=2 risorse HUMAN. Total live via preview-billable.
function bkHumanResourceIds(assignments) {
  var humanTypes = ['person_internal', 'person_freelance', 'person'];
  var ids = {};
  (assignments || []).forEach(function (a) {
    var r = (RESOURCES_SEED || []).find(function (x) { return x.id === a.resource_id; });
    if (r && humanTypes.indexOf(r.type) !== -1) ids[r.id] = r.name;
  });
  return ids;
}
var _bkPreviewTimer = null;
function bkRefreshBillable() {
  var block = document.getElementById('bk-billable-block');
  if (!block) return;
  // assignments correnti senza throw (riusa _readRow per riga valida)
  var assignments = [];
  document.querySelectorAll('#tlb-assignments .tlb-ass-row').forEach(function (row) {
    var r = _readRow(row);
    if (r.resource_id && r.start && r.end && r.end > r.start) {
      assignments.push({
        resource_id: r.resource_id,
        start_datetime: _toLocalDtInput(r.start),
        end_datetime: _toLocalDtInput(r.end),
      });
    }
  });
  var humans = bkHumanResourceIds(assignments);
  var humanIds = Object.keys(humans);
  if (humanIds.length < 2) { block.style.display = 'none'; return; }
  block.style.display = '';
  var sel = document.getElementById('bk-billable-res');
  // Ricostruisci dropdown "specific" se cambia il set di risorse human
  var want = humanIds.join(',');
  if (sel.getAttribute('data-ids') !== want) {
    sel.replaceChildren();
    humanIds.forEach(function (id) {
      var o = document.createElement('option');
      o.value = id;
      o.textContent = humans[id];   // textContent: mai innerHTML con nomi
      sel.appendChild(o);
    });
    sel.setAttribute('data-ids', want);
  }
  var mode = (document.querySelector('input[name=bk-billable-mode]:checked') || {}).value || 'max';
  document.getElementById('bk-billable-res').disabled = (mode !== 'specific');
  document.getElementById('bk-billable-manual').disabled = (mode !== 'manual');
  clearTimeout(_bkPreviewTimer);
  _bkPreviewTimer = setTimeout(async function () {
    var fd = new FormData();
    fd.append('assignments', JSON.stringify(assignments));
    fd.append('billable_hours_mode', mode);
    if (mode === 'specific') fd.append('billable_hours_resource_id', sel.value);
    if (mode === 'manual') fd.append('billable_hours_manual', document.getElementById('bk-billable-manual').value || '0');
    try {
      var r = await fetch('/planning/api/bookings/preview-billable', { method: 'POST', body: fd, credentials: 'same-origin' });
      var d = await r.json();
      document.getElementById('bk-billable-total').textContent = (d.billable_hours != null ? d.billable_hours + ' h' : '—');
    } catch (e) { document.getElementById('bk-billable-total').textContent = '—'; }
  }, 200);
}
// Listener su mode/specific/manual (binding una sola volta al load script)
document.querySelectorAll('input[name=bk-billable-mode]').forEach(function (el) { el.addEventListener('change', bkRefreshBillable); });
(function () {
  var _bkRes = document.getElementById('bk-billable-res');
  if (_bkRes) _bkRes.addEventListener('change', bkRefreshBillable);
  var _bkMan = document.getElementById('bk-billable-manual');
  if (_bkMan) _bkMan.addEventListener('input', bkRefreshBillable);
})();

// v3.4.53: helper department detection ──────────────────────────
function tlbCurrentDeptIds() {
  const dept_ids = new Set();
  const sel = document.querySelectorAll('#tlb-assignments .tlb-ass-resource');
  sel.forEach(s => {
    const rid = Number(s.value);
    if (!rid) return;
    const r = RESOURCES_SEED.find(x => x.id === rid);
    if (r && r.dept) dept_ids.add(r.dept);
  });
  return Array.from(dept_ids);
}

async function tlbReloadLinesIfQuoteSelected() {
  const qid = document.getElementById('tlb-job-id').value;
  if (!qid) return;
  await tlbLoadBookingLines(qid);
}

async function tlbLoadBookingLines(quoteId) {
  const lineSel = document.getElementById('tlb-line');
  const lineGrp = document.getElementById('tlb-line-group');
  const lineMeta = document.getElementById('tlb-line-meta');
  const lineKind = document.getElementById('tlb-line-kind');
  lineSel.innerHTML = '<option value="">— caricamento… —</option>';
  lineGrp.style.display = '';
  lineMeta.textContent = '';
  lineKind.value = '';
  const dept_ids = tlbCurrentDeptIds();
  const qs = dept_ids.length ? `?dept_ids=${dept_ids.join(',')}` : '';
  try {
    const data = await api('GET', `/quotes/api/${quoteId}/booking-lines${qs}`);
    window._tlbCurrentBookingLines = data;
    // v3.5.0-alpha.172.6 (Sprint 4 T3) — Carica Deliverable del job per multi-select.
    // Se quote ha già job approved (data.job_id), mostra blocco anche in create mode.
    if (data.job_id) {
      const editingId = document.getElementById('tlb-editing-booking-id')?.value;
      tlbLoadDeliverables(data.job_id, editingId || null).catch(() => {});
    }
    if (!data.lines.length) {
      const msg = dept_ids.length
        ? `⚠ Nessuna lavorazione di questa quote per ${dept_ids.length === 1 ? 'il reparto' : 'i reparti'} delle risorse selezionate. Cambia risorsa o aggiungi una voce listino del reparto giusto in /quotes.`
        : '⚠ Nessuna lavorazione in questa quote. Aggiungi prima una linea in /quotes.';
      lineSel.innerHTML = '<option value="">— nessuna disponibile —</option>';
      lineMeta.textContent = msg;
      lineMeta.style.color = '#f59e0b';
      return;
    }
    const isPending = data.quote_status === 'draft' || data.quote_status === 'sent';
    const opts = ['<option value="">— scegli lavorazione —</option>'];
    data.lines.forEach(ln => {
      const dept = ln.department_name ? ` · ${ln.department_name}` : '';
      const extra = ln.is_extra ? ' [extra]' : '';
      opts.push(`<option value="${ln.id}" data-kind="${ln.kind}">${escapeHtml(ln.description)}${dept}${extra}</option>`);
    });
    lineSel.innerHTML = opts.join('');
    if (isPending) {
      lineMeta.innerHTML = `⚠ Quote in stato <b>${data.quote_status}</b>: salvando il booking, la quote verrà <b>approvata implicitamente</b> e gli account manager riceveranno una notifica.`;
      lineMeta.style.color = '#f59e0b';
    } else {
      lineMeta.textContent = `${data.lines.length} lavorazion${data.lines.length===1?'e':'i'} disponibil${data.lines.length===1?'e':'i'} (filtrate per reparto risorse).`;
      lineMeta.style.color = 'var(--text3)';
    }
    // Aggiorna lineKind quando l'utente seleziona
    lineSel.onchange = function() {
      const opt = this.options[this.selectedIndex];
      lineKind.value = opt ? (opt.dataset.kind || '') : '';
    };
  } catch(e) {
    lineSel.innerHTML = '<option value="">— errore —</option>';
    lineMeta.textContent = 'Errore caricamento lavorazioni: ' + e.message;
    lineMeta.style.color = '#ef4444';
  }
}

// v3.4.50: sync orario — quando si attiva, allinea subito le righe
// dalla prima. Preferenza salvata in localStorage.
function tlbToggleSyncTimes() {
  const cb = document.getElementById('tlb-sync-times');
  try { localStorage.setItem('mf_tlb_sync_times', cb.checked ? '1' : '0'); } catch(_) {}
  if (cb.checked) {
    const rows = document.querySelectorAll('#tlb-assignments .tlb-ass-row');
    if (rows.length < 2) return;
    const first = rows[0];
    const sd = first.querySelector('.tlb-ass-start-date').value;
    const st = first.querySelector('.tlb-ass-start-time').value;
    const ed = first.querySelector('.tlb-ass-end-date').value;
    const et = first.querySelector('.tlb-ass-end-time').value;
    for (let i = 1; i < rows.length; i++) {
      rows[i].querySelector('.tlb-ass-start-date').value = sd;
      rows[i].querySelector('.tlb-ass-start-time').value = st;
      rows[i].querySelector('.tlb-ass-end-date').value = ed;
      rows[i].querySelector('.tlb-ass-end-time').value = et;
      tlbAssUpdateDuration(rows[i]);
    }
    toast('Orari allineati alla prima riga', 'info', 2000);
  }
}

// v3.4.50: Resource presets ──────────────────────────────────
window._tlbPresets = [];
async function tlbLoadPresets() {
  try {
    window._tlbPresets = await api('GET', '/planning/api/resource-presets');
  } catch(_) { window._tlbPresets = []; }
  const sel = document.getElementById('tlb-preset-load');
  if (!sel) return;
  if (!window._tlbPresets.length) {
    sel.innerHTML = '<option value="">📁 Nessun preset salvato</option>';
  } else {
    sel.innerHTML = '<option value="">📁 Carica preset…</option>'
      + window._tlbPresets.map(p =>
          `<option value="${p.id}">${escapeHtml(p.name)} (${p.resource_count}${p.valid_count < p.resource_count ? ' — ⚠ '+(p.resource_count-p.valid_count)+' risorse non più attive' : ''})</option>`
        ).join('');
  }
  if (typeof mfApplySearchable === 'function') mfApplySearchable(sel.parentElement);
}

function tlbApplyPreset(presetId) {
  if (!presetId) return;
  const p = (window._tlbPresets || []).find(x => String(x.id) === String(presetId));
  if (!p) return;
  const ids = (p.resource_ids || []).filter(Boolean);
  if (!ids.length) return;
  // Pesca start/end dalla prima riga esistente, replicandoli per le nuove righe
  const first = document.querySelector('#tlb-assignments .tlb-ass-row');
  let firstStart = null, firstEnd = null;
  if (first) {
    const sd = first.querySelector('.tlb-ass-start-date').value;
    const st = first.querySelector('.tlb-ass-start-time').value;
    const ed = first.querySelector('.tlb-ass-end-date').value;
    const et = first.querySelector('.tlb-ass-end-time').value;
    if (sd && st) firstStart = new Date(sd + 'T' + st).toISOString();
    if (ed && et) firstEnd = new Date(ed + 'T' + et).toISOString();
  }
  // Risorse già selezionate (per evitare duplicati)
  const existing = new Set(
    Array.from(document.querySelectorAll('#tlb-assignments .tlb-ass-resource'))
      .map(s => Number(s.value)).filter(Boolean)
  );
  let added = 0, skipped = 0;
  for (const rid of ids) {
    if (existing.has(rid)) { skipped++; continue; }
    // Se la prima riga è "vuota" (no risorsa selezionata), usala come slot iniziale
    const empties = Array.from(document.querySelectorAll('#tlb-assignments .tlb-ass-resource'))
      .map(s => s.closest('.tlb-ass-row')).filter(r => !r.querySelector('.tlb-ass-resource').value);
    if (empties.length) {
      empties[0].querySelector('.tlb-ass-resource').value = String(rid);
      added++;
    } else {
      tlbAddAssignmentRow({ resource_id: rid, start: firstStart, end: firstEnd });
      added++;
    }
    existing.add(rid);
  }
  // Reset dropdown a placeholder
  document.getElementById('tlb-preset-load').value = '';
  if (typeof document.getElementById('tlb-preset-load')._mfSsRefresh === 'function') {
    document.getElementById('tlb-preset-load')._mfSsRefresh();
  }
  let msg = `Preset "${p.name}" applicato: ${added} risors${added===1?'a':'e'} aggiunt${added===1?'a':'e'}`;
  if (skipped) msg += `, ${skipped} già present${skipped===1?'e':'i'}`;
  toast(msg, 'success', 3000);
}

async function tlbSavePreset() {
  // Raccogli risorse selezionate
  const ids = Array.from(document.querySelectorAll('#tlb-assignments .tlb-ass-resource'))
    .map(s => Number(s.value)).filter(Boolean);
  if (!ids.length) {
    toast('Seleziona almeno una risorsa prima di salvare un preset', 'warning');
    return;
  }
  // Dedupa preservando ordine
  const seen = new Set(); const uniqIds = [];
  for (const id of ids) { if (!seen.has(id)) { seen.add(id); uniqIds.push(id); } }
  const name = (prompt(`Nome del preset (${uniqIds.length} risorse):`, '') || '').trim();
  if (!name) return;
  const fd = new FormData();
  fd.append('name', name);
  fd.append('resource_ids', uniqIds.join(','));
  try {
    await api('POST', '/planning/api/resource-presets', fd);
    toast(`Preset "${name}" salvato`, 'success');
    await tlbLoadPresets();
  } catch(e) { toast(e.message || 'Errore salvataggio preset', 'error'); }
}

function _readRow(row) {
  const sd = row.querySelector('.tlb-ass-start-date').value;
  const st = row.querySelector('.tlb-ass-start-time').value;
  const ed = row.querySelector('.tlb-ass-end-date').value;
  const et = row.querySelector('.tlb-ass-end-time').value;
  const rid = row.querySelector('.tlb-ass-resource').value;
  return {
    resource_id: rid ? Number(rid) : null,
    start: _combineDt(sd, st),
    end: _combineDt(ed, et),
  };
}

function _setRow(row, r) {
  if (r.resource_id) row.querySelector('.tlb-ass-resource').value = r.resource_id;
  if (r.start) {
    const s = _splitDate(r.start);
    row.querySelector('.tlb-ass-start-date').value = s.date;
    row.querySelector('.tlb-ass-start-time').value = s.time;
  }
  if (r.end) {
    const e = _splitDate(r.end);
    row.querySelector('.tlb-ass-end-date').value = e.date;
    row.querySelector('.tlb-ass-end-time').value = e.time;
  }
  tlbAssUpdateDuration(row);
}

function tlbAssUpdateDuration(row) {
  const r = _readRow(row);
  const out = row.querySelector('.tlb-ass-duration');
  if (!r.start || !r.end) { out.textContent = '—'; out.style.color = ''; return; }
  const ms = r.end - r.start;
  if (ms <= 0) { out.textContent = 'fine ≤ inizio'; out.style.color = '#ef4444'; return; }
  out.style.color = '#6272f5';
  const h = ms / 3600000;
  if (h < 24) out.textContent = h.toFixed(1) + 'h';
  else {
    const days = Math.floor(h / 24);
    const remH = h - days * 24;
    out.textContent = days + 'g' + (remH > 0 ? ' ' + remH.toFixed(0) + 'h' : '');
  }
}

function tlbAssSetDur(btn, hours) {
  const row = btn.closest('.tlb-ass-row');
  const r = _readRow(row);
  if (!r.start) { toast('Imposta prima inizio', 'warning'); return; }
  _setRow(row, {end: new Date(r.start.getTime() + hours * 3600000)});
}

function tlbAssSetDurDays(btn, days) {
  const row = btn.closest('.tlb-ass-row');
  const r = _readRow(row);
  if (!r.start) { toast('Imposta prima inizio', 'warning'); return; }
  const end = new Date(r.start);
  end.setDate(end.getDate() + days);
  _setRow(row, {end});
}

// v3.5.0-alpha.66: quick-pick fasce orarie (Mattina/Pomeriggio/Tutto il giorno).
// Applica gli orari della WorkingHoursPolicy default a TUTTE le righe del modal,
// preservando la data corrente di ciascuna riga (default oggi). Carica le policy
// lazy alla prima invocazione e cacha in window._tlPolicies. Fallback se la
// policy non è raggiungibile: 09:00-13:00 / 14:00-18:00 / 09:00-18:00.
async function _tlbLoadPoliciesOnce() {
  if (window._tlPolicies) return window._tlPolicies;
  try {
    const data = await api('GET', '/settings/api/working-hours');
    const def = (data || []).find(p => p.is_default) || (data || [])[0] || null;
    window._tlPolicies = { all: data || [], default: def };
  } catch(_) {
    window._tlPolicies = { all: [], default: null };
  }
  return window._tlPolicies;
}

// v3.5.0-alpha.66.1: detection client-side dei duplicate-overlap nel modal.
// Stesso resource_id su 2+ righe + intervalli che si sovrappongono =
// dato sporco pre-α.63. Marca le righe in rosso + mostra warning + bottone
// "Rimuovi duplicati" che chiama l'endpoint cleanup esistente.
function _tlbCheckDuplicateOverlaps() {
  const warn = document.getElementById('tlb-duplicate-warning');
  const det  = document.getElementById('tlb-duplicate-detail');
  if (!warn) return;
  const rows = Array.from(document.querySelectorAll('#tlb-assignments .tlb-ass-row'));
  // Reset evidenza precedente (lascia altre classi has-conflict gestite altrove)
  rows.forEach(r => r.classList.remove('tl-row-duplicate-overlap'));
  if (rows.length < 2) { warn.style.display = 'none'; return; }
  // Raggruppa per resource_id
  const byRes = new Map();
  for (const r of rows) {
    const ridSel = r.querySelector('.tlb-ass-resource');
    const rid = ridSel && ridSel.value ? Number(ridSel.value) : null;
    if (!rid) continue;
    const sd = r.querySelector('.tlb-ass-start-date')?.value;
    const st = r.querySelector('.tlb-ass-start-time')?.value;
    const ed = r.querySelector('.tlb-ass-end-date')?.value;
    const et = r.querySelector('.tlb-ass-end-time')?.value;
    if (!sd || !st || !ed || !et) continue;
    const start = new Date(`${sd}T${st}:00`).getTime();
    const end   = new Date(`${ed}T${et}:00`).getTime();
    if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start) continue;
    if (!byRes.has(rid)) byRes.set(rid, []);
    byRes.get(rid).push({ row: r, rid, start, end });
  }
  const dupRowsByRes = new Map(); // rid -> Set(row)
  for (const [rid, arr] of byRes) {
    if (arr.length < 2) continue;
    // pairwise overlap (segmenti contigui non contano: end == start altra)
    for (let i = 0; i < arr.length; i++) {
      for (let j = i + 1; j < arr.length; j++) {
        const a = arr[i], b = arr[j];
        if (a.start < b.end && b.start < a.end) {
          if (!dupRowsByRes.has(rid)) dupRowsByRes.set(rid, new Set());
          dupRowsByRes.get(rid).add(a.row);
          dupRowsByRes.get(rid).add(b.row);
        }
      }
    }
  }
  if (!dupRowsByRes.size) { warn.style.display = 'none'; return; }
  // Marca righe + popola dettaglio
  const names = [];
  for (const [rid, rowSet] of dupRowsByRes) {
    const first = rowSet.values().next().value;
    const sel = first?.querySelector('.tlb-ass-resource');
    const name = sel?.options?.[sel.selectedIndex]?.textContent?.trim() || `risorsa #${rid}`;
    names.push(name);
    rowSet.forEach(r => r.classList.add('tl-row-duplicate-overlap'));
  }
  if (det) det.textContent = names.join(', ');
  warn.style.display = '';
}

async function tlbFixDuplicateOverlapsHere() {
  const bid = document.getElementById('tlb-editing-booking-id')?.value;
  if (!bid) { toast('Apri il modal in modalità modifica', 'warning'); return; }
  if (!confirm('Rimuovere gli assignment duplicati con orari sovrapposti?\n\nVengono cancellati i record extra; il primo per orario di inizio viene mantenuto. Operazione irreversibile.')) return;
  try {
    const r = await api('POST', `/planning/api/bookings/${bid}/cleanup-duplicate-overlaps`, new FormData());
    toast(r.removed > 0 ? `✓ Rimossi ${r.removed} assignment duplicati` : 'Nessun duplicato trovato', r.removed > 0 ? 'success' : 'info');
    // Ricarica il modal con i dati puliti + timeline
    await renderTimeline(true);
    closeModal('modal-tl-booking');
    setTimeout(() => tlbOpenEdit(Number(bid)), 200);
  } catch(e) {
    toast(e.message || 'Errore cleanup', 'error');
  }
}

async function tlbApplyTimePreset(slot) {
  const pols = await _tlbLoadPoliciesOnce();
  const p = pols.default;
  // Defaults se policy assente (italiana standard 09-13 / 14-18)
  let mS = '09:00', mE = '13:00', aS = '14:00', aE = '18:00';
  if (p) {
    mS = p.morning_start || mS;
    mE = p.morning_end || mE;
    aS = p.afternoon_start || aS;
    aE = p.afternoon_end || aE;
  }
  let startTime, endTime, label;
  if (slot === 'morning')        { startTime = mS; endTime = mE; label = 'Mattina'; }
  else if (slot === 'afternoon') { startTime = aS; endTime = aE; label = 'Pomeriggio'; }
  else /* full_day */            { startTime = mS; endTime = aE; label = 'Tutto il giorno'; }

  const todayIso = new Date().toISOString().slice(0,10);
  const rows = document.querySelectorAll('#tlb-assignments .tlb-ass-row');
  if (!rows.length) {
    toast('Nessuna riga risorsa da impostare', 'warning');
    return;
  }
  rows.forEach(row => {
    const sd = row.querySelector('.tlb-ass-start-date');
    const st = row.querySelector('.tlb-ass-start-time');
    const ed = row.querySelector('.tlb-ass-end-date');
    const et = row.querySelector('.tlb-ass-end-time');
    if (!sd || !st || !ed || !et) return;
    if (!sd.value) sd.value = todayIso;
    if (!ed.value) ed.value = sd.value;
    st.value = startTime;
    et.value = endTime;
    tlbAssUpdateDuration(row);
  });
  const hint = document.getElementById('tlb-time-preset-hint');
  if (hint) {
    hint.textContent = `${label}: ${startTime}–${endTime}`;
    setTimeout(() => { if (hint.textContent.includes(label)) hint.textContent = ''; }, 4000);
  }
  toast(`✓ Applicato "${label}" a ${rows.length} ris${rows.length===1?'orsa':'orse'} (${startTime}–${endTime})`, 'success', 2500);
}

function _tlbCollectAssignments() {
  const rows = document.querySelectorAll('#tlb-assignments .tlb-ass-row');
  const out = [];
  for (const row of rows) {
    const r = _readRow(row);
    if (!r.resource_id) throw new Error('Manca la risorsa in una riga');
    if (!r.start || !r.end) throw new Error('Manca data/ora in una riga');
    if (r.end <= r.start) throw new Error('Fine deve essere > inizio in una riga');
    out.push({
      resource_id: r.resource_id,
      start_datetime: _toLocalDtInput(r.start),
      end_datetime: _toLocalDtInput(r.end),
    });
  }
  return out;
}

// ── Apertura modal ────────────────────────────────────────
function tlbOpenWithRange(resourceId, startDate, endDate) {
  _tlbReset();
  tlbAddAssignmentRow({resource_id: resourceId, start: startDate, end: endDate});
  tlbOnKindChange();
  openModal('modal-tl-booking');
}

function tlbOpen(resourceId, timeClicked) {
  _tlbReset();
  const start = new Date(timeClicked);
  start.setMinutes(0, 0, 0);
  const end = new Date(start.getTime() + 60*60*1000);
  tlbAddAssignmentRow({resource_id: resourceId, start, end});
  tlbOnKindChange();
  openModal('modal-tl-booking');
}

// v3.5.0-alpha.172.6 (Sprint 4 T3) — Helper Deliverable multi-select.
// Carica TUTTI i deliverable del job, marca check su quelli già linkati.
// Stato corrente memorizzato in window._tlbLinkedDeliverableIds (Set di id)
// = baseline al load; al submit calcoliamo add/remove dal contenuto checkbox.
window._tlbLinkedDeliverableIds = new Set();
async function tlbLoadDeliverables(jobId, bookingId) {
  const group = document.getElementById('tlb-deliverables-group');
  const list = document.getElementById('tlb-deliverables-list');
  if (!group || !list) return;
  window._tlbLinkedDeliverableIds = new Set();
  if (!jobId) { group.style.display = 'none'; return; }
  try {
    const dlvs = await api('GET', `/jobs/api/${jobId}/deliverables`);
    if (!Array.isArray(dlvs) || dlvs.length === 0) {
      group.style.display = 'none';
      return;
    }
    // Linked correnti (solo edit)
    let linked = [];
    if (bookingId) {
      try {
        linked = await api('GET', `/planning/api/bookings/${bookingId}/deliverables`);
      } catch(_) { linked = []; }
    }
    const linkedIds = new Set((linked || []).map(l => l.deliverable_id));
    window._tlbLinkedDeliverableIds = new Set(linkedIds);
    // Render checkbox list
    // v3.5.0-alpha.172.17 — data-search per filtro client-side case-insensitive
    // su nome + unità + status. Reset campo search a ogni load.
    const rows = dlvs.map(d => {
      const checked = linkedIds.has(d.id) ? 'checked' : '';
      const pct = (d.quantity_planned || 0) > 0
        ? Math.round(((d.quantity_delivered || 0) / d.quantity_planned) * 100)
        : 0;
      const statLbl = d.status || 'planned';
      const nameSafe = escapeHtml(d.name || '');
      const unitSafe = escapeHtml(d.unit || '—');
      // F3.2 — tipo file (package|container) + nome item capitolato dallo snapshot
      // spec_json (decisione 7). Badge mostrato accanto al nome nel booking modal.
      const sj = d.spec_json || {};
      const fileType = sj.package || sj.container || '';
      const ftBadge = fileType
        ? `<span class="text-xs" style="background:rgba(98,114,245,0.18); color:var(--indigo,#6272f5); border-radius:4px; padding:1px 6px; margin-left:4px; white-space:nowrap;">${escapeHtml(fileType)}</span>`
        : '';
      const searchKey = `${(d.name || '').toLowerCase()} ${(d.unit || '').toLowerCase()} ${statLbl.toLowerCase()} ${fileType.toLowerCase()}`;
      return `<label class="tlb-dlv-row" data-search="${escapeHtml(searchKey)}" style="display:flex; align-items:center; gap:8px; padding:4px 0; cursor:pointer; border-bottom:1px dashed rgba(255,255,255,0.05);">
        <input type="checkbox" class="tlb-dlv-chk" data-deliverable-id="${d.id}" ${checked}>
        <span style="flex:1; font-size:13px;">${nameSafe}${ftBadge} <span class="text-muted text-xs">${unitSafe} · ${pct}% · ${statLbl}</span></span>
      </label>`;
    }).join('');
    list.replaceChildren();
    list.insertAdjacentHTML('beforeend', rows);
    const search = document.getElementById('tlb-deliverables-search');
    if (search) { search.value = ''; }
    const empty = document.getElementById('tlb-deliverables-empty');
    if (empty) { empty.style.display = 'none'; }
    group.style.display = '';
  } catch(e) {
    group.style.display = 'none';
    console.warn('tlbLoadDeliverables failed:', e);
  }
}

// v3.5.0-alpha.172.17 — Search filter client-side per consegne nel modal booking.
// Match case-insensitive su nome + unit + status (data-search precomputato).
// Le righe già checked restano sempre visibili anche se non matchano (così
// l'utente non perde la selezione corrente filtrando).
function tlbFilterDeliverables(query) {
  const q = (query || '').trim().toLowerCase();
  const rows = document.querySelectorAll('#tlb-deliverables-list .tlb-dlv-row');
  let visible = 0;
  rows.forEach(row => {
    const isChecked = !!row.querySelector('input.tlb-dlv-chk:checked');
    const hay = row.getAttribute('data-search') || '';
    const match = !q || hay.indexOf(q) !== -1 || isChecked;
    // v3.5.0-alpha.172.26 — restore 'flex' invece di '' altrimenti il label
    // torna a inline default e le row si dispongono in fila orizzontale.
    row.style.display = match ? 'flex' : 'none';
    if (match) visible++;
  });
  const empty = document.getElementById('tlb-deliverables-empty');
  if (empty) empty.style.display = (visible === 0 && rows.length > 0) ? 'block' : 'none';
}

async function tlbSyncDeliverables(bookingId) {
  // Calcola delta tra checkbox state e baseline → POST add, DELETE remove.
  // Fail-soft: errori loggati ma non bloccano il flow save booking.
  if (!bookingId) return;
  const baseline = window._tlbLinkedDeliverableIds || new Set();
  const checkedIds = new Set(
    Array.from(document.querySelectorAll('#tlb-deliverables-list .tlb-dlv-chk'))
      .filter(cb => cb.checked)
      .map(cb => parseInt(cb.dataset.deliverableId, 10))
  );
  const toAdd = [...checkedIds].filter(id => !baseline.has(id));
  const toRemove = [...baseline].filter(id => !checkedIds.has(id));
  for (const id of toAdd) {
    try {
      const fd = new FormData();
      fd.append('job_deliverable_id', String(id));
      await api('POST', `/planning/api/bookings/${bookingId}/deliverables`, fd);
    } catch(e) { console.warn('link deliverable failed:', id, e); }
  }
  for (const id of toRemove) {
    try {
      await api('DELETE', `/planning/api/bookings/${bookingId}/deliverables/${id}`);
    } catch(e) { console.warn('unlink deliverable failed:', id, e); }
  }
  return { added: toAdd.length, removed: toRemove.length };
}

async function tlbOpenEdit(bookingId) {
  // Precarica TUTTI gli assignments del booking selezionato
  _tlbReset();
  document.getElementById('tlb-editing-booking-id').value = bookingId;
  document.getElementById('tlb-modal-title').textContent = `Modifica booking #${bookingId}`;
  document.getElementById('tlb-submit').textContent = 'Aggiorna';
  // v3.5.0-alpha.63 — in edit mode la sezione ricorrenza diventa "Estendi come
  // serie": se compili rule+until, viene chiamato /extend-as-series che CREA
  // nuovi booking nelle date generate (lascia il pattern intatto).
  // Pre-fix: l'utente compilava i campi in edit, vedeva "Aggiornato" ma i nuovi
  // booking non comparivano (PUT ignorava recurrence_rule/recurrence_until).
  const rLab = document.getElementById('tlb-recur-label');
  const rHint = document.getElementById('tlb-recur-hint');
  if (rLab) rLab.textContent = 'Estendi come serie';
  if (rHint) rHint.textContent = '— crea booking aggiuntivi nelle date generate (questo booking resta come pattern)';
  // Raccolgo assignments dagli items correnti che hanno stesso booking_id
  const items = (window._tlBookings || []).filter(b => b.booking_id === bookingId);
  if (!items.length) { toast('Booking non trovato', 'error'); return; }
  // Metadata dal primo item
  const first = items[0];
  const p = first.extendedProps || {};
  document.getElementById('tlb-kind').value = p.kind || 'project';
  if (p.notes) document.getElementById('tlb-notes').value = p.notes;
  // v3.5.0-alpha.22: pre-fill priority in edit
  tlbSetPriorityUI(p.priority || 'normal');
  // v3.5.0-alpha.66.5: pre-fill state in edit. Fallback su status legacy se
  // backend non espone ancora state (compat).
  const stEl2 = document.getElementById('tlb-state');
  if (stEl2) {
    let stateVal = p.state;
    if (!stateVal) {
      // Fallback derivazione legacy
      if (p.status === 'cancelled') stateVal = 'cancelled';
      else if (p.status === 'tentative') stateVal = 'tentative';
      else if (p.execution_status === 'in_progress') stateVal = 'in_progress';
      else if (p.execution_status === 'done') stateVal = 'done';
      else if (p.execution_status === 'not_done') stateVal = 'not_done';
      else stateVal = 'confirmed';
    }
    stEl2.value = stateVal;
    // Pre-fill motivazione non-done se presente
    const ndr2 = document.getElementById('tlb-not-done-reason');
    if (ndr2) ndr2.value = p.not_done_reason || '';
    tlbOnStateChange();  // mostra/nascondi reason row
  }
  if (p.job_id) {
    // v3.5.0-alpha.172.6 (Sprint 4 T3) — Multi-select Deliverable linkati al booking
    tlbLoadDeliverables(p.job_id, bookingId).catch(() => {});
    // v3.4.53: dal Job risaliamo alla Quote (job_id resta come puntatore interno)
    try {
      const jdata = await api('GET', `/jobs/api/${p.job_id}`);
      // v3.4.54: pre-popola anche progetto (utile per cambio quote successivo)
      if (jdata.project) {
        document.getElementById('tlb-project-id').value = jdata.project.id;
        document.getElementById('tlb-project-search').value = `${jdata.project.code} — ${jdata.project.title || ''}`;
      }
      if (jdata.quote && jdata.quote.id) {
        document.getElementById('tlb-job-id').value = jdata.quote.id;  // ora è quote_id
        document.getElementById('tlb-job-search').value = `${jdata.quote.number} — ${jdata.title || ''}`;
        document.getElementById('tlb-job-search').placeholder = 'es. Q-2026-001…';
        document.getElementById('tlb-quote-status').value = 'approved';
        // Carica lavorazioni filtrate per dept (ma le risorse non sono ancora popolate
        // a questo punto: faccio fetch SENZA filtro reparto per ora, poi lo riapplica
        // tlbReloadLinesIfQuoteSelected al primo cambio risorsa)
        await tlbLoadBookingLines(jdata.quote.id);
        // Pre-seleziona la lavorazione del booking
        if (p.job_cost_line_id) {
          const lineSel = document.getElementById('tlb-line');
          lineSel.value = String(p.job_cost_line_id);
          if (lineSel.value) {
            const opt = lineSel.options[lineSel.selectedIndex];
            document.getElementById('tlb-line-kind').value = opt ? (opt.dataset.kind || 'cost_line') : 'cost_line';
          }
        }
      } else {
        // Job senza quote (legacy floating job): non più supportato in v3.4.52+
        document.getElementById('tlb-line-group').style.display = 'none';
      }
    } catch(_) {}
  }
  // Aggiungo 1 riga per ogni assignment
  for (const it of items) {
    tlbAddAssignmentRow({
      resource_id: p.resource_id ? p.resource_id : (it.extendedProps && it.extendedProps.resource_id),
      start: new Date(it.start),
      end: new Date(it.end),
    });
    // Sovrascrivi resource_id corretto per ogni item (può differire tra items dello stesso booking)
    const lastRow = document.querySelector('#tlb-assignments .tlb-ass-row:last-child');
    if (lastRow && it.extendedProps) {
      lastRow.querySelector('.tlb-ass-resource').value = it.extendedProps.resource_id;
    }
  }
  tlbOnKindChange();
  // v3.5.0-alpha.66.1: rileva duplicate-overlap subito all'apertura del modal
  // edit (dato sporco pre-α.63). Mostra warning + bordo rosso sulle righe.
  _tlbCheckDuplicateOverlaps();
  // α.172.179: precompila il blocco "Ore fatturabili" dalla modalità salvata
  // sul booking (il serializer ora espone billable_hours_mode/_resource_id/_manual
  // in extendedProps). Senza questo, l'edit forzava 'max' (default _tlbReset) e al
  // salvataggio sovrascriveva silenziosamente sum/specific/manual con 'max'.
  // Ordine robusto: radio + manual PRIMA di bkRefreshBillable (che ricostruisce il
  // dropdown specific dalle risorse correnti), poi — se mode=specific — imposto il
  // valore del dropdown e richiamo bkRefreshBillable per riflettere disabled+preview.
  const bkMode = p.billable_hours_mode || 'max';
  const bkModeRadio = document.querySelector(`input[name=bk-billable-mode][value=${bkMode}]`);
  if (bkModeRadio) bkModeRadio.checked = true;
  if (bkMode === 'manual' && p.billable_hours_manual != null) {
    document.getElementById('bk-billable-manual').value = p.billable_hours_manual;
  }
  bkRefreshBillable();
  if (bkMode === 'specific' && p.billable_hours_resource_id != null) {
    const bkResSel = document.getElementById('bk-billable-res');
    bkResSel.value = String(p.billable_hours_resource_id);
    bkRefreshBillable();
  }
  openModal('modal-tl-booking');
}

// v3.5.0-alpha.66.5: handler per il select stato unificato.
// Mostra il campo motivazione SOLO quando state=not_done (richiesto dal backend).
function tlbOnStateChange() {
  const st = (document.getElementById('tlb-state') || {}).value || 'tentative';
  const row = document.getElementById('tlb-not-done-reason-row');
  if (row) row.style.display = (st === 'not_done') ? '' : 'none';
}

// v3.5.0-alpha.22: semaforo priorità nel modal create/edit booking.
function tlbSetPriorityUI(value) {
  const v = (value === 'low' || value === 'normal' || value === 'high') ? value : 'normal';
  const hidden = document.getElementById('tlb-priority');
  if (hidden) hidden.value = v;
  const host = document.getElementById('tlb-priority-traffic');
  if (!host) return;
  const dots = [
    { v: 'low',    color: '#22c55e', title: 'Bassa' },
    { v: 'normal', color: '#fbbf24', title: 'Normale' },
    { v: 'high',   color: '#ef4444', title: 'Alta' },
  ];
  host.innerHTML = dots.map(d => {
    const active = d.v === v;
    const sz = active ? 18 : 14;
    const bg = active ? d.color : 'rgba(120,120,120,0.3)';
    const ring = active ? '0 0 0 3px rgba(255,255,255,0.18)' : 'none';
    return `<button type="button" onclick="tlbSetPriorityUI('${d.v}')"
      title="${d.title}" aria-label="Priorità ${d.title}"
      style="border:0; padding:0; cursor:pointer; background:${bg}; width:${sz}px; height:${sz}px; border-radius:50%; box-shadow:${ring}; transition:all .12s ease;"></button>`;
  }).join('') + ` <span class="text-muted" style="font-size:11px; margin-left:4px;">${dots.find(x=>x.v===v).title}</span>`;
}

function tlbOnKindChange() {
  const kind = document.getElementById('tlb-kind').value;
  const jobGrp = document.getElementById('tlb-job-group');
  const lineGrp = document.getElementById('tlb-line-group');
  if (kind === 'project') {
    jobGrp.style.display = '';
  } else {
    jobGrp.style.display = 'none';
    lineGrp.style.display = 'none';
    document.getElementById('tlb-job-id').value = '';
    document.getElementById('tlb-job-search').value = '';
  }
}

// ── Project autocomplete (v3.4.54: a monte della quote per restringere ambito) ──
function tlbProjectSearch() {
  const q = (document.getElementById('tlb-project-search').value || '').toLowerCase().trim();
  const box = document.getElementById('tlb-project-suggestions');
  let candidates = PROJECTS_SEED;
  if (q) {
    candidates = PROJECTS_SEED.filter(p =>
      (p.code||'').toLowerCase().includes(q) ||
      (p.title||'').toLowerCase().includes(q) ||
      (p.client_name||'').toLowerCase().includes(q)
    );
  }
  candidates = candidates.slice(0, 12);
  if (!candidates.length) {
    box.innerHTML = '<div style="padding:10px; color:var(--text3); font-size:12px;">Nessun progetto trovato</div>';
    box.style.display = '';
    return;
  }
  box.innerHTML = candidates.map(p =>
    `<div onmousedown="tlbSelectProject(${p.id})" style="padding:8px 10px; cursor:pointer; border-bottom:1px solid var(--border,#2a2e3d); font-size:12px;">
      <div style="font-weight:500; color:var(--text,#eee);">
        <span class="mono" style="color:#6272f5;">${escapeHtml(p.code)}</span> — ${escapeHtml(p.title||'')}
      </div>
      <div style="color:var(--text3,#888); font-size:11px; margin-top:2px;">${escapeHtml(p.client_name||'—')}</div>
    </div>`
  ).join('');
  box.style.display = '';
}

function tlbSelectProject(projectId) {
  const p = PROJECTS_SEED.find(x => x.id === projectId);
  if (!p) return;
  const prevPid = document.getElementById('tlb-project-id').value;
  document.getElementById('tlb-project-id').value = p.id;
  document.getElementById('tlb-project-search').value = `${p.code} — ${p.title || ''}`;
  document.getElementById('tlb-project-suggestions').style.display = 'none';
  // Cambio progetto → reset quote+lavorazione (se la quote scelta non appartiene a questo progetto)
  if (String(prevPid) !== String(projectId)) {
    const qsel = document.getElementById('tlb-job-id').value;
    if (qsel) {
      const curQuote = QUOTES_SEED.find(qt => qt.id === Number(qsel));
      if (!curQuote || curQuote.project_id !== projectId) {
        document.getElementById('tlb-job-id').value = '';
        document.getElementById('tlb-job-search').value = '';
        document.getElementById('tlb-quote-status').value = '';
        const lineSel = document.getElementById('tlb-line');
        lineSel.innerHTML = '<option value="">— scegli quotazione prima —</option>';
        document.getElementById('tlb-line-meta').textContent = '';
        document.getElementById('tlb-line-kind').value = '';
      }
    }
  }
  // Suggerisci subito le quote del progetto
  document.getElementById('tlb-job-search').placeholder = 'es. Q-2026-001…';
  document.getElementById('tlb-job-search').focus();
}

// ── Quote search autocomplete (v3.4.53, sostituisce job autocomplete) ─
function tlbJobSearch() {
  const q = (document.getElementById('tlb-job-search').value || '').toLowerCase().trim();
  const box = document.getElementById('tlb-job-suggestions');
  const projectId = Number(document.getElementById('tlb-project-id').value || 0);
  // v3.4.54: ambito ristretto al progetto selezionato (eliminazione ambiguità nomi)
  let candidates = projectId ? QUOTES_SEED.filter(qt => qt.project_id === projectId) : [];
  if (!projectId) {
    box.innerHTML = '<div style="padding:10px; color:#f59e0b; font-size:12px;">⚠ Scegli prima un progetto</div>' +
      `<div onmousedown="rvqOpen()" style="padding:9px 10px; cursor:pointer; font-size:12px; background:rgba(245,158,11,0.06); border-top:1px solid var(--border,#2a2e3d); color:#f59e0b; font-weight:500;">
        + Genera <b>Quotazione a Consuntivo</b> da questo booking…
      </div>`;
    box.style.display = '';
    return;
  }
  if (q) {
    candidates = candidates.filter(qt =>
      (qt.number||'').toLowerCase().includes(q) ||
      (qt.title||'').toLowerCase().includes(q) ||
      (qt.client||'').toLowerCase().includes(q)
    );
  }
  candidates = candidates.slice(0, 12);
  const extraCTA = `<div onmousedown="rvqOpen()" style="padding:9px 10px; cursor:pointer; font-size:12px; background:rgba(245,158,11,0.06); border-top:1px solid var(--border,#2a2e3d); color:#f59e0b; font-weight:500;">
    + Genera <b>Quotazione a Consuntivo</b> da questo booking (progetto senza quote)…
  </div>`;
  if (!candidates.length) {
    box.innerHTML = '<div style="padding:10px; color:var(--text3); font-size:12px;">Nessuna quotazione trovata</div>' + extraCTA;
    box.style.display = '';
    return;
  }
  box.innerHTML = candidates.map(qt => {
    const proj = qt.project_code ? `${qt.project_code}${qt.project_title ? ' · '+qt.project_title : ''}` : '—';
    const statusColor = qt.status === 'approved' ? '#22c55e'
      : qt.status === 'sent' ? '#f59e0b'
      : qt.status === 'draft' ? '#6272f5' : 'var(--text3)';
    const phantomBadge = qt.is_phantom ? ' <span style="background:rgba(98,114,245,0.15); color:#6272f5; padding:1px 5px; border-radius:3px; font-size:10px;" title="Quotazione a Consuntivo — in standby">📌 CONSUNTIVO</span>' : '';
    return `<div class="tlb-job-item" onmousedown="tlbSelectJob(${qt.id})" style="padding:8px 10px; cursor:pointer; border-bottom:1px solid var(--border,#2a2e3d); font-size:12px;">
      <div style="font-weight:500; color:var(--text,#eee);">
        <span class="mono" style="color:#6272f5;">${escapeHtml(qt.number)}</span> — ${escapeHtml(qt.title)}
        <span style="color:${statusColor}; font-size:10px; margin-left:6px; text-transform:uppercase;">${qt.status}</span>${phantomBadge}
      </div>
      <div style="color:var(--text3,#888); font-size:11px; margin-top:2px;">
        ${escapeHtml(qt.client||'—')} · ${escapeHtml(proj)}
      </div>
    </div>`;
  }).join('') + extraCTA;
  box.style.display = '';
}

// ── Reverse-quote flow: booking → quote line + job auto (v3.4.52) ─────
function rvqReadBookingHours() {
  // Somma ore-persona da tutte le righe assignment del modal booking principale
  const rows = document.querySelectorAll('#tlb-assignments .tlb-ass-row');
  let total = 0;
  rows.forEach(r => {
    const sd = r.querySelector('.tlb-ass-start-date')?.value;
    const st = r.querySelector('.tlb-ass-start-time')?.value;
    const ed = r.querySelector('.tlb-ass-end-date')?.value;
    const et = r.querySelector('.tlb-ass-end-time')?.value;
    if (sd && st && ed && et) {
      const a = new Date(sd + 'T' + st);
      const b = new Date(ed + 'T' + et);
      const h = (b - a) / 3600000;
      if (h > 0) total += h;
    }
  });
  return Math.round(total * 100) / 100;
}

function rvqComputeQty(hours, unit) {
  const u = (unit || 'day').toLowerCase();
  if (u === 'hour' || u === 'hours' || u === 'h' || u === 'ora' || u === 'ore') return Math.round(hours * 100) / 100;
  if (u === 'day' || u === 'days' || u === 'd' || u === 'giorno' || u === 'giorni') return Math.round((hours / 8) * 100) / 100;
  return 1.0;
}

async function rvqOpen() {
  document.getElementById('tlb-job-suggestions').style.display = 'none';
  const sel = document.getElementById('rvq-project');
  sel.innerHTML = '<option value="">— scegli progetto —</option>' +
    PROJECTS_SEED.map(p =>
      `<option value="${p.id}">${escapeHtml(p.code)} — ${escapeHtml(p.title||'')}${p.client_name?' · '+escapeHtml(p.client_name):''}</option>`
    ).join('');
  document.getElementById('rvq-project-meta').innerHTML = '';
  document.getElementById('rvq-mode-group').style.display = 'none';
  document.getElementById('rvq-attach-group').style.display = 'none';
  document.getElementById('rvq-phantom-group').style.display = 'none';
  document.getElementById('rvq-phantom-title').value = '';
  document.getElementById('rvq-target-quote').innerHTML = '<option value="">— scegli quote —</option>';
  document.getElementById('rvq-pi-search').value = '';
  document.getElementById('rvq-pi-id').value = '';
  document.getElementById('rvq-preview-line').textContent = 'Scegli una voce listino per vedere l\'anteprima';
  // Lazy-load listino
  if (!window._rvqPriceItems) {
    try {
      window._rvqPriceItems = await api('GET', '/pricelist/api/items?active_only=true');
    } catch(e) { window._rvqPriceItems = []; }
  }
  openModal('modal-tlb-reverse-quote');
}

function rvqOnModeChange() {
  const mode = document.querySelector('input[name="rvq-mode"]:checked')?.value || '';
  document.getElementById('rvq-attach-group').style.display = mode === 'attach_existing' ? '' : 'none';
  document.getElementById('rvq-phantom-group').style.display = mode === 'create_phantom' ? '' : 'none';
}

async function rvqOnProjectChange() {
  const pid = document.getElementById('rvq-project').value;
  const meta = document.getElementById('rvq-project-meta');
  const targetSel = document.getElementById('rvq-target-quote');
  if (!pid) {
    meta.innerHTML = '';
    document.getElementById('rvq-mode-group').style.display = 'none';
    document.getElementById('rvq-attach-group').style.display = 'none';
    document.getElementById('rvq-phantom-group').style.display = 'none';
    return;
  }
  try {
    const ctx = await api('GET', `/projects/api/${pid}/job-context`);
    window._rvqContext = ctx;
    let bits = [];
    if (ctx.is_internal) bits.push('<span style="color:#22c55e;">✓ Progetto interno</span>');
    // v3.5.0-alpha.171.11 — Phantom redesign α.170+: Quotazione a Consuntivo
    // permessa SEMPRE, anche con quote approvate (memory project_phantom_quote_redesign).
    // Pre-fix: messaggio rosso ⚠ disorientava utente → pensava il flusso fosse bloccato.
    // Ora: info neutre per ogni stato; phantom è sempre disponibile (1-per-progetto in standby).
    if (ctx.approved_quotes.length) bits.push(`<span style="color:#22c55e;">✅ ${ctx.approved_quotes.length} quote approvate sul progetto. Quotazione a Consuntivo (standby) raccoglie lavorazioni emerse FUORI quote — sarà promote/merge nelle approvate.</span>`);
    if (ctx.pending_quotes.length) bits.push(`<span style="color:#f59e0b;">${ctx.pending_quotes.length} quote pending (draft/sent) — attaccabili</span>`);
    if (ctx.phantom_quotes.length) bits.push(`<span style="color:#6272f5;">📌 ${ctx.phantom_quotes.length} Quotazione a Consuntivo esistente${ctx.phantom_quotes.length > 1 ? 'i' : ''}</span>`);
    if (!bits.length) bits.push('<span>Nessuna quote — verrà creata Quotazione a Consuntivo</span>');
    meta.innerHTML = bits.join(' · ');
    document.getElementById('rvq-mode-group').style.display = '';
    // Disabilita "attach" se non ci sono pending
    const attachRadio = document.querySelector('input[name="rvq-mode"][value="attach_existing"]');
    const attachLabel = document.getElementById('rvq-mode-attach-label');
    if (ctx.pending_quotes.length) {
      attachRadio.disabled = false;
      attachLabel.style.opacity = '1';
      targetSel.innerHTML = '<option value="">— scegli quote —</option>' + ctx.pending_quotes.map(q =>
        `<option value="${q.id}">${escapeHtml(q.number)} — ${escapeHtml(q.title)} (${q.status})</option>`
      ).join('');
    } else {
      attachRadio.disabled = true;
      attachRadio.checked = false;
      attachLabel.style.opacity = '.45';
      targetSel.innerHTML = '<option value="">— nessuna quote pending —</option>';
    }
    // Default: pending se disponibile, altrimenti phantom
    if (ctx.pending_quotes.length) {
      attachRadio.checked = true;
    } else {
      document.querySelector('input[name="rvq-mode"][value="create_phantom"]').checked = true;
    }
    rvqOnModeChange();
    rvqUpdatePreview();
  } catch(e) {
    meta.textContent = 'Errore caricamento contesto: ' + e.message;
    meta.style.color = '#ef4444';
  }
}

function rvqPISearch() {
  const q = (document.getElementById('rvq-pi-search').value || '').toLowerCase().trim();
  const box = document.getElementById('rvq-pi-suggestions');
  const items = window._rvqPriceItems || [];
  let candidates = items;
  if (q) {
    candidates = items.filter(it =>
      (it.name||'').toLowerCase().includes(q) ||
      (it.category||'').toLowerCase().includes(q) ||
      (it.description||'').toLowerCase().includes(q) ||
      (it.keywords||[]).some(k => (k||'').toLowerCase().includes(q))
    );
  }
  candidates = candidates.slice(0, 12);
  if (!candidates.length) {
    box.innerHTML = '<div style="padding:10px; color:var(--text3); font-size:12px;">Nessuna voce trovata</div>';
    box.style.display = '';
    return;
  }
  box.innerHTML = candidates.map(it =>
    `<div onmousedown="rvqSelectPI(${it.id})" style="padding:8px 10px; cursor:pointer; border-bottom:1px solid var(--border,#2a2e3d); font-size:12px;">
      <div style="font-weight:500; color:var(--text,#eee);">${escapeHtml(it.name)}</div>
      <div style="color:var(--text3,#888); font-size:11px; margin-top:2px;">
        ${escapeHtml(it.category||'—')} · ${(it.price_list||0).toFixed(2)} €/${escapeHtml(it.unit||'day')}
      </div>
    </div>`
  ).join('');
  box.style.display = '';
}

function rvqSelectPI(itemId) {
  const it = (window._rvqPriceItems || []).find(x => x.id === itemId);
  if (!it) return;
  document.getElementById('rvq-pi-id').value = it.id;
  document.getElementById('rvq-pi-search').value = it.name;
  document.getElementById('rvq-pi-suggestions').style.display = 'none';
  rvqUpdatePreview();
}

function rvqUpdatePreview() {
  const piId = document.getElementById('rvq-pi-id').value;
  const it = piId ? (window._rvqPriceItems || []).find(x => x.id === Number(piId)) : null;
  const out = document.getElementById('rvq-preview-line');
  if (!it) {
    out.textContent = 'Scegli una voce listino per vedere l\'anteprima';
    return;
  }
  const hours = rvqReadBookingHours();
  const qty = rvqComputeQty(hours, it.unit);
  const total = qty * (it.price_list || 0);
  out.innerHTML = `<b>${escapeHtml(it.name)}</b> — ${qty} ${escapeHtml(it.unit||'day')} × € ${(it.price_list||0).toFixed(2)} = <b style="color:#22c55e;">€ ${total.toFixed(2)}</b><br><span style="color:var(--text3); font-size:11px;">Da ${hours.toFixed(1)} ore-persona del booking corrente</span>`;
}

async function rvqSave() {
  const pid = document.getElementById('rvq-project').value;
  if (!pid) { toast('Scegli un progetto', 'error'); return; }
  const mode = document.querySelector('input[name="rvq-mode"]:checked')?.value;
  if (!mode) { toast('Scegli una modalità', 'error'); return; }
  const piId = document.getElementById('rvq-pi-id').value;
  if (!piId) { toast('Scegli una voce di listino', 'error'); return; }

  const fd = new FormData();
  fd.append('project_id', pid);
  fd.append('mode', mode);
  fd.append('price_item_id', piId);
  fd.append('booking_hours', String(rvqReadBookingHours()));
  if (mode === 'attach_existing') {
    const tq = document.getElementById('rvq-target-quote').value;
    if (!tq) { toast('Scegli la quote pending da approvare', 'error'); return; }
    fd.append('target_quote_id', tq);
  } else if (mode === 'create_phantom') {
    const t = document.getElementById('rvq-phantom-title').value.trim();
    if (t) fd.append('phantom_title', t);
  }

  const btn = document.getElementById('rvq-save');
  btn.disabled = true; const orig = btn.textContent;
  btn.textContent = 'Generazione…';
  try {
    const r = await api('POST', '/quotes/api/reverse-attach', fd);
    const msg = r.was_implicit_approval
      ? `Quote ${r.quote_number} approvata implicitamente`
      : `Quotazione a Consuntivo ${r.quote_number} creata`;
    toast(msg, 'success', 4000);
    // v3.4.53: push nuova quote in QUOTES_SEED (autocomplete) — il job è interno
    if (!QUOTES_SEED.find(q => q.id === r.quote_id)) {
      QUOTES_SEED.push({
        id: r.quote_id, number: r.quote_number,
        title: r.cost_line_description || '',
        status: r.quote_status || 'approved',
        project_id: 0, project_code: r.project_code || '', project_title: r.project_title || '',
        client: r.client_name || '', has_job: true, is_phantom: r.is_phantom,
      });
    }
    closeModal('modal-tlb-reverse-quote');
    // v3.4.54: pre-popola anche il progetto picker (coerenza UI)
    document.getElementById('tlb-project-id').value = pid;
    const proj = PROJECTS_SEED.find(x => x.id === Number(pid));
    if (proj) document.getElementById('tlb-project-search').value = `${proj.code} — ${proj.title || ''}`;
    // Auto-seleziona quote + lavorazione nel modal booking principale
    document.getElementById('tlb-job-id').value = r.quote_id;  // semantica v3.4.53: quote_id
    document.getElementById('tlb-job-search').value = `${r.quote_number} — ${r.cost_line_description}`;
    document.getElementById('tlb-job-search').placeholder = 'es. Q-2026-001…';
    document.getElementById('tlb-quote-status').value = r.quote_status || 'approved';
    // Carica le booking-lines della nuova quote (filtrate per dept) + auto-seleziona la nuova
    await tlbLoadBookingLines(r.quote_id);
    const lineSel = document.getElementById('tlb-line');
    if (lineSel) {
      lineSel.value = String(r.cost_line_id);
      const opt = lineSel.options[lineSel.selectedIndex];
      document.getElementById('tlb-line-kind').value = opt ? (opt.dataset.kind || 'cost_line') : 'cost_line';
    }
  } catch(e) {
    toast(e.message, 'error');
    btn.disabled = false; btn.textContent = orig;
  }
}

async function tlbSelectJob(quoteId) {
  // v3.4.53: il parametro è il quote_id (Job nascosto). tlb-job-id ora contiene quote_id.
  const qt = QUOTES_SEED.find(x => x.id === quoteId);
  if (!qt) return;
  document.getElementById('tlb-job-id').value = qt.id;
  document.getElementById('tlb-job-search').value = `${qt.number} — ${qt.title}`;
  document.getElementById('tlb-quote-status').value = qt.status;
  document.getElementById('tlb-job-suggestions').style.display = 'none';
  // Carica lavorazioni filtrate per reparto delle risorse correntemente selezionate
  await tlbLoadBookingLines(quoteId);
}

// Click outside chiude il dropdown suggerimenti
document.addEventListener('click', (e) => {
  const box = document.getElementById('tlb-job-suggestions');
  const inp = document.getElementById('tlb-job-search');
  if (!box || !inp) return;
  if (box.contains(e.target) || inp.contains(e.target)) return;
  box.style.display = 'none';
});

async function tlbSubmit() {
  // Multi-row v3.4.16.1: raccoglie tutti gli assignments dalle row.
  // v3.4.53: il flusso parla quote+lavorazione (job nascosto). tlb-job-id
  // contiene quote_id; se la lavorazione scelta è una QuoteLine (kind=quote_line)
  // prima della POST booking facciamo promote-line → cost_line (approva
  // implicitamente la quote draft|sent + crea Job + JobCostLine).
  // POST se nuovo, PUT se editing.
  const editingId = document.getElementById('tlb-editing-booking-id').value;
  let assignments;
  try { assignments = _tlbCollectAssignments(); }
  catch(e) { toast(e.message || 'Dati non validi', 'warning'); return; }
  if (!assignments.length) { toast('Aggiungi almeno 1 risorsa', 'warning'); return; }
  const btn = document.getElementById('tlb-submit');
  const kind = document.getElementById('tlb-kind').value;
  const quoteId = document.getElementById('tlb-job-id').value;  // semantica v3.4.53
  const lineId = document.getElementById('tlb-line').value;
  const lineKind = document.getElementById('tlb-line-kind').value;

  // Validazione: per kind=project la lavorazione è obbligatoria (v3.4.53)
  if (kind === 'project') {
    if (!quoteId) {
      toast('Scegli una quotazione (o usa "+ Genera Quotazione a Consuntivo" per progetti senza quote)', 'warning');
      return;
    }
    if (!lineId) {
      toast('Scegli una lavorazione', 'warning');
      return;
    }
  }

  // Resolve job_id e job_cost_line_id (logica v3.4.53)
  let jobIdResolved = null;
  let costLineIdResolved = null;
  if (lineId && quoteId) {
    btn.disabled = true; btn.textContent = 'Risoluzione lavorazione…';
    try {
      if (lineKind === 'quote_line') {
        // QuoteLine selezionata → promote (approva implicitamente quote draft|sent)
        const promoteFd = new FormData();
        promoteFd.append('quote_line_id', lineId);
        const r = await api('POST', `/quotes/api/${quoteId}/promote-line-to-cost-line`, promoteFd);
        jobIdResolved = r.job_id;
        costLineIdResolved = r.cost_line_id;
        if (r.was_implicit_approval) {
          toast(`Quote ${r.quote_number} approvata implicitamente (era ${r.previous_status})`, 'info', 3000);
        }
      } else {
        // cost_line: già materializzata → leggo il job_id dal context cached
        const ctx = window._tlbCurrentBookingLines;
        if (ctx && ctx.job_id) {
          jobIdResolved = ctx.job_id;
          costLineIdResolved = parseInt(lineId, 10);
        } else {
          // Fallback: ricarica context
          const fresh = await api('GET', `/quotes/api/${quoteId}/booking-lines`);
          jobIdResolved = fresh.job_id;
          costLineIdResolved = parseInt(lineId, 10);
        }
      }
    } catch(e) {
      toast(e.message || 'Errore risoluzione quote→job', 'error');
      btn.disabled = false; btn.textContent = editingId ? 'Aggiorna' : 'Crea booking';
      return;
    }

    // v3.4.56 — pre-save check: avvisa l'utente se l'auto-assignment sta per
    // aggiungere risorse non ancora coperte sul progetto. Conferma richiesta.
    if (jobIdResolved && !editingId) {
      const rids = assignments.map(a => a.resource_id).join(',');
      try {
        const cov = await api('GET', `/planning/api/jobs/${jobIdResolved}/resource-coverage?resource_ids=${rids}`);
        if (cov.missing && cov.missing.length) {
          const names = cov.missing.map(r => `• ${r.name}${r.role?' ('+r.role+')':''}${r.department_name?' — '+r.department_name:''}`).join('\n');
          const msg = `Le seguenti risorse NON sono ancora assegnate al progetto e verranno aggiunte automaticamente:\n\n${names}\n\nConfermi?`;
          if (!confirm(msg)) {
            btn.disabled = false; btn.textContent = editingId ? 'Aggiorna' : 'Crea booking';
            return;
          }
        }
      } catch(e) {
        // Non bloccante: se il check fallisce, procedi col save (l'hook server-side gestisce comunque)
        console.warn('resource-coverage check failed:', e);
      }
    }
  }

  const fd = new FormData();
  fd.append('assignments', JSON.stringify(assignments));
  fd.append('kind', kind);
  if (jobIdResolved) fd.append('job_id', jobIdResolved);
  if (costLineIdResolved) fd.append('job_cost_line_id', costLineIdResolved);
  const notes = document.getElementById('tlb-notes').value;
  if (notes) fd.append('notes', notes);
  // v3.5.0-alpha.22: priorità (default normal). Se editing, send sempre per
  // permettere al backend di aggiornare anche al downgrade.
  const prio = (document.getElementById('tlb-priority') || {}).value || 'normal';
  fd.append('priority', prio);
  // v3.5.0-alpha.66.5: stato unificato (5 valori esclusivi). Backend POST/PUT
  // accettano `status` legacy + sincronizzano state via mapping. Per state
  // in_progress/done/not_done facciamo PATCH /state DOPO il save (vedi sotto).
  const stateValue = (document.getElementById('tlb-state') || {}).value || 'tentative';
  // Validazione client motivazione non-done
  let notDoneReason = '';
  if (stateValue === 'not_done') {
    notDoneReason = (document.getElementById('tlb-not-done-reason') || {}).value || '';
    if (!notDoneReason.trim()) {
      toast('Motivazione obbligatoria per "Non fatto"', 'warning');
      return;
    }
  }
  // Mappo state → status legacy per il POST/PUT (back-compat)
  const _stateToStatus = {
    tentative: 'tentative', confirmed: 'confirmed',
    in_progress: 'confirmed', done: 'confirmed', not_done: 'confirmed',
    cancelled: 'cancelled',
  };
  fd.append('status', _stateToStatus[stateValue] || 'tentative');
  // E3 v3.4.17 + v3.5.0-alpha.172.81 (Bundle F): smart_split server-side.
  // Pre α.172.75: solo su CREATE (`!editingId`). Da α.172.75 anche PUT /api/
  // bookings/{id} accetta smart_split, ma il flag UI non veniva mandato →
  // checkbox "spezza" su edit appariva senza effetto. Ora si manda sempre.
  const smartSplit = document.getElementById('tlb-smart-split');
  if (smartSplit && smartSplit.checked) fd.append('smart_split', 'true');
  // E5 v3.4.19: ricorrenza (solo per CREATE — espande il booking originale).
  // v3.5.0-alpha.63: in edit mode (editingId) la ricorrenza diventa "estendi
  // come serie" → chiamata SEPARATA a /extend-as-series dopo il PUT, perché
  // il PUT non supporta recurrence_rule/recurrence_until (era ignorato).
  const recurEnabled = document.getElementById('tlb-recur-enabled');
  let extendAsSeriesArgs = null;
  if (recurEnabled && recurEnabled.checked) {
    const rule = document.getElementById('tlb-recur-rule').value;
    const until = document.getElementById('tlb-recur-until').value;
    if (!until) { toast('Imposta data fine ricorrenza', 'warning'); return; }
    if (!editingId) {
      // CREATE: usa ricorrenza inline (back-compat α.19)
      fd.append('recurrence_rule', rule);
      fd.append('recurrence_until', until);
    } else {
      // EDIT: chiamata separata dopo il PUT
      extendAsSeriesArgs = {rule, until};
    }
  }
  // α.172.179: ore fatturabili al cliente — invia mode (+ specific/manual) solo
  // se il blocco è visibile (>=2 risorse human). Backend POST/PUT accettano i 3
  // campi (default max). Niente append se nascosto = backend usa default.
  const _bkBlock = document.getElementById('bk-billable-block');
  if (_bkBlock && _bkBlock.style.display !== 'none') {
    const bmode = (document.querySelector('input[name=bk-billable-mode]:checked') || {}).value || 'max';
    fd.append('billable_hours_mode', bmode);
    if (bmode === 'specific') fd.append('billable_hours_resource_id', document.getElementById('bk-billable-res').value);
    if (bmode === 'manual') fd.append('billable_hours_manual', document.getElementById('bk-billable-manual').value || '0');
  }
  btn.disabled = true; btn.textContent = 'Salvataggio…';
  try {
    if (editingId) {
      await api('PUT', `/planning/api/bookings/${editingId}`, fd);
      // v3.5.0-alpha.66.5: dopo PUT, se state è in_progress/done/not_done
      // chiamo PATCH /state per allineare execution_status (PUT accetta solo
      // status legacy → tentative/confirmed/cancelled, non stati esecutivi).
      if (['in_progress','done','not_done'].includes(stateValue)) {
        const stateFd = new FormData();
        stateFd.append('state', stateValue);
        if (notDoneReason) stateFd.append('not_done_reason', notDoneReason);
        try {
          await api('PATCH', `/planning/api/bookings/${editingId}/state`, stateFd);
        } catch(stErr) {
          toast('Stato esecuzione non aggiornato: ' + (stErr.message||''), 'warning', 4500);
        }
      }
      // v3.5.0-alpha.172.6 (Sprint 4 T3) — Sync Deliverable linkati (fail-soft)
      try { await tlbSyncDeliverables(editingId); } catch(_) {}
      toast('Booking aggiornato', 'success');
      // v3.5.0-alpha.63: se era richiesta estensione serie, fai la chiamata ora
      if (extendAsSeriesArgs) {
        try {
          const exFd = new FormData();
          exFd.append('recurrence_rule', extendAsSeriesArgs.rule);
          exFd.append('recurrence_until', extendAsSeriesArgs.until);
          const exRes = await api('POST', `/planning/api/bookings/${editingId}/extend-as-series`, exFd);
          const okN = exRes.ok || 0;
          const failedN = (exRes.failed || []).length;
          if (okN > 0) {
            toast(`✓ Serie estesa: ${okN} booking aggiunti${failedN ? ` · ⚠ ${failedN} saltati per conflitto` : ''}`,
                  failedN ? 'warning' : 'success', 4500);
          } else if (failedN > 0) {
            // Mostra dettaglio se tutti falliti
            const lines = (exRes.failed || []).slice(0, 8).map(f => `• ${f.date}: ${f.error}`).join('\n');
            const more = (exRes.failed.length > 8) ? `\n…e altri ${exRes.failed.length - 8}` : '';
            alert(`Estensione serie: 0 booking aggiunti.\nConflitti:\n${lines}${more}`);
          } else {
            toast('Nessuna occorrenza nel range (oltre la data di questo booking)', 'info', 4000);
          }
        } catch(e2) {
          toast(`Estensione serie fallita: ${e2.message || 'errore'}`, 'error', 5000);
        }
      }
      closeModal('modal-tl-booking');
      // v3.5.0-alpha.172.21 — Refresh incrementale invece di full rebuild.
      // extend-as-series può creare booking nuovi → fallback hard render se
      // exRes.ok > 0 (id nuovi sconosciuti al client).
      const exCreatedNew = extendAsSeriesArgs && extendAsSeriesArgs._ok > 0;
      const refreshed = !exCreatedNew && await tlIncrementalRefresh(editingId);
      if (!refreshed) renderTimeline(true);
    } else if (!CAN_CREATE_BOOKING) {
      // v3.5.0-alpha.10 — editor: invia richiesta al producer invece di creare booking
      const first = assignments[0];
      const reqFd = new FormData();
      reqFd.append('proposed_start', first.start_datetime);
      reqFd.append('proposed_end', first.end_datetime);
      reqFd.append('resource_id', String(first.resource_id));
      if (quoteId) reqFd.append('quote_id', quoteId);
      if (costLineIdResolved) reqFd.append('job_cost_line_id', String(costLineIdResolved));
      const reqNotes = (notes && notes.trim()) || '(senza motivazione)';
      reqFd.append('notes', reqNotes);
      const r = await api('POST', '/planning/api/booking-requests', reqFd);
      toast(`📩 Richiesta inviata (${r.notified_count} approvatori notificati)`, 'success', 4000);
      closeModal('modal-tl-booking');
    } else {
      const created = await api('POST', '/planning/api/bookings', fd);
      // v3.5.0-alpha.66.5: dopo POST, se state è in_progress/done/not_done
      // allinea via PATCH /state (POST accetta solo status legacy).
      if (created && created.id && ['in_progress','done','not_done'].includes(stateValue)) {
        const stateFd = new FormData();
        stateFd.append('state', stateValue);
        if (notDoneReason) stateFd.append('not_done_reason', notDoneReason);
        try {
          await api('PATCH', `/planning/api/bookings/${created.id}/state`, stateFd);
        } catch(stErr) { /* non blocca: booking creato col status legacy */ }
      }
      // v3.5.0-alpha.172.6 (Sprint 4 T3) — Sync Deliverable linkati al nuovo booking
      if (created && created.id) {
        try { await tlbSyncDeliverables(created.id); } catch(_) {}
      }
      toast('Booking creato', 'success');
      closeModal('modal-tl-booking');
      // v3.5.0-alpha.172.21 — Refresh incrementale. recurrence_rule sul POST
      // crea N booking (1 per occorrenza); created.id = primario, gli altri
      // sono sconosciuti → fallback hard render. Senza recurrence → patch.
      const recurUsed = !!fd.get('recurrence_rule');
      let refreshed = false;
      if (created && created.id && !recurUsed) {
        refreshed = await tlIncrementalRefresh(created.id);
      }
      if (!refreshed) renderTimeline(true);
    }
  } catch(e) {
    toast(e.message || 'Errore', 'error');
  } finally {
    const lblCreate = CAN_CREATE_BOOKING ? 'Crea booking' : 'Invia richiesta';
    btn.disabled = false; btn.textContent = editingId ? 'Aggiorna' : lblCreate;
  }
}

document.querySelectorAll('#tl-zoom button').forEach(b => {
  b.addEventListener('click', () => {
    tlZoom = b.dataset.zoom;
    document.querySelectorAll('#tl-zoom button').forEach(x => x.classList.toggle('active', x === b));
    if (tlInstance) {
      const w = tlWindowFor(tlZoom, tlInstance.getWindow().start);
      // v3.5.0-alpha.172.278 — animation:false: setWindow di default anima la
      // transizione, quindi una getWindow() sincrona subito dopo (fatta da
      // renderTimeline→savedWin qui sotto) leggeva ancora il range VECCHIO
      // (pre-transizione) invece del nuovo zoom target → il render successivo
      // rivalutava densità/heatmap sulla finestra sbagliata (bug: cliccando
      // "Trimestre" la finestra restava quella di Settimana).
      tlInstance.setWindow(w.start, w.end, {animation: false});
      tlUpdateRangeLabel();
      // v3.5.0-alpha.172.278 — Cambio zoom esplicito (bottone Giorno/Settimana/
      // Mese/Trimestre) deve SEMPRE ri-valutare dettaglio vs heatmap: il
      // rangechanged/nearEdge scatta solo avvicinandosi al bordo caricato, ma
      // stringere lo zoom dentro una finestra già caricata in modalità heatmap
      // non tocca i bordi → restava aggregato anche tornando a Settimana
      // (bug segnalato Matteo). Un render esplicito forza la ri-valutazione
      // sulla nuova finestra visibile.
      window._tlForceDetail = false;
      renderTimeline(true);
    }
  });
});

// v3.5.0-alpha.21: toggle Risorsa | Progetto.
// v3.5.0-alpha.172.83: oltre a window._tlGroupBy, propaga su #tl-host
// data-group-by="..." per consentire CSS scoped per project mode (vedi
// regole `.vis-nesting-group` in <style>).
window._tlGroupBy = 'resource';
function _tlApplyGroupByAttr(v) {
  const host = document.getElementById('tl-host');
  if (host) host.setAttribute('data-group-by', v);
}
document.querySelectorAll('#tl-groupby button').forEach(b => {
  b.addEventListener('click', () => {
    const v = b.dataset.groupby;
    if (window._tlGroupBy === v) return;
    window._tlGroupBy = v;
    _tlApplyGroupByAttr(v);
    document.querySelectorAll('#tl-groupby button').forEach(x => x.classList.toggle('active', x === b));
    try { localStorage.setItem('mf_tl_groupby', v); } catch(_) {}
    renderTimeline(true);
  });
});
try {
  const saved = localStorage.getItem('mf_tl_groupby');
  if (saved === 'project') {
    window._tlGroupBy = 'project';
    document.querySelectorAll('#tl-groupby button').forEach(x => x.classList.toggle('active', x.dataset.groupby === 'project'));
  }
} catch(_) {}
_tlApplyGroupByAttr(window._tlGroupBy);

// ── Job detail modal ───────────────────────────────────────
async function showJobDetail(jobId) {
  try {
    // v3.5.0-alpha.10: il finance report è chiamato solo se l'utente può vederlo.
    // Editor (no view_finance) vede solo info job + ore (no budget/costi/margine).
    const calls = [api('GET', `/planning/api/jobs/${jobId}`)];
    if (CAN_VIEW_FINANCE) {
      calls.push(api('GET', `/finance/api/report/job/${jobId}`));
    }
    const results = await Promise.all(calls);
    const job = results[0];
    const report = results[1] || null;
    document.getElementById('detail-title').textContent = `${job.code} — ${job.title}`;
    let financeBlock = '';
    if (CAN_VIEW_FINANCE && report) {
      financeBlock = `
      <div class="flex gap-3 mb-4" style="flex-wrap:wrap;">
        <div class="stat-card" style="flex:1;min-width:120px;background:var(--bg3);">
          <div class="stat-label">Budget</div>
          <div class="stat-value mono" style="font-size:18px;">${fmtCurrency(report.budget)}</div>
        </div>
        <div class="stat-card" style="flex:1;min-width:120px;background:var(--bg3);">
          <div class="stat-label">Costi</div>
          <div class="stat-value color-rose mono" style="font-size:18px;">${fmtCurrency(report.total_costs)}</div>
        </div>
        <div class="stat-card" style="flex:1;min-width:120px;background:var(--bg3);">
          <div class="stat-label">Margine</div>
          <div class="stat-value mono" style="font-size:18px;color:${report.margin>=0?'var(--green)':'var(--rose)'};">
            ${fmtCurrency(report.margin)} (${report.margin_pct}%)
          </div>
        </div>
        <div class="stat-card" style="flex:1;min-width:120px;background:var(--bg3);">
          <div class="stat-label">Ore</div>
          <div class="stat-value color-indigo mono" style="font-size:18px;">${report.total_hours}h</div>
        </div>
      </div>`;
    }
    document.getElementById('detail-body').innerHTML = `
      ${financeBlock}
      <div class="form-group">
        <label class="form-label">Cambia stato</label>
        <div class="flex gap-2" style="flex-wrap:wrap;">
          ${['draft','active','on_hold','completed','invoiced'].map(s =>
            `<button class="btn btn-secondary btn-sm" onclick="changeStatus(${jobId},'${s}')">${STATUS_LABEL[s]}</button>`
          ).join('')}
        </div>
      </div>
      <div class="form-group" style="margin-top:14px;">
        <a href="/jobs/${jobId}" class="btn btn-primary btn-sm">→ Vai al dettaglio job (lavorazioni e ore)</a>
      </div>`;
    openModal('modal-job-detail');
  } catch(e) { toast(e.message, 'error'); }
}

async function changeStatus(jobId, status) {
  try {
    const fd = new FormData(); fd.append('status', status);
    await api('PUT', `/planning/api/jobs/${jobId}/status`, fd);
    toast('Stato aggiornato', 'success');
    closeModal('modal-job-detail');
    onFilterChange();
  } catch(e) { toast(e.message, 'error'); }
}

// ── Toggle filtri ──────────────────────────────────────────
const FILTERS_LS_KEY = 'pl-filters-collapsed';
function setFiltersCollapsed(collapsed, persist=true) {
  const shell = document.getElementById('pl-shell');
  shell.classList.toggle('filters-collapsed', collapsed);
  document.getElementById('pl-toggle-arrow').textContent = collapsed ? '▶' : '◀';
  document.getElementById('pl-toggle-label').textContent = collapsed ? 'Mostra filtri' : 'Nascondi filtri';
  if (persist) localStorage.setItem(FILTERS_LS_KEY, collapsed ? '1' : '0');
  // Refresh timeline se attiva (cambio largo richiede redisegno)
  // v3.5.0-alpha.172.292 — Guard dentro il timeout: il render può distruggere
  // e ricreare l'istanza nei 200ms successivi; il riferimento globale può
  // essere null quando il timer scatta (TypeError su .redraw, visto in smoke).
  if (tlInstance) setTimeout(() => { if (tlInstance) tlInstance.redraw(); }, 200);
  if (calInstance) setTimeout(() => { if (calInstance) calInstance.updateSize(); }, 200);
}
document.getElementById('pl-toggle-filters').addEventListener('click', () => {
  const collapsed = !document.getElementById('pl-shell').classList.contains('filters-collapsed');
  setFiltersCollapsed(collapsed);
  // v3.5.0-alpha.84 — Marker "user-set" per disabilitare auto-collapse per-view
  // di setView(). Una volta che l'utente preme il toggle, vince la sua scelta.
  try { localStorage.setItem('pl-filters-collapsed-user-set', '1'); } catch (_) {}
});
function updateActiveFiltersBadge() {
  const n = ['q','dept','client','project','job','jcl','resource','status','kind','from','to']
    .filter(k => document.getElementById('f-'+k).value).length;
  const badge = document.getElementById('pl-toggle-badge');
  if (n > 0) { badge.textContent = n; badge.style.display = ''; }
  else { badge.style.display = 'none'; }
}
const _origRenderBar = renderActiveFiltersBar;
renderActiveFiltersBar = function() { _origRenderBar(); updateActiveFiltersBadge(); };

// ── Init ───────────────────────────────────────────────────
readFiltersFromURL();
setFiltersCollapsed(localStorage.getItem(FILTERS_LS_KEY) === '1', false);
renderActiveFiltersBar();
// alpha.38: tints colore-risorsa iniettati una volta al boot
_tlInjectResourceTints();
setView(ACTIVE_VIEW);
