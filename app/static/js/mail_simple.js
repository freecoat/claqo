// app/static/js/mail_simple.js — EMAIL SIMPLE: vista Semplice di /mail
// (v3.5.0-alpha.172.354, fase 2). Mostra l'analisi AI dei thread
// (/mail/api/triage): "Rispondi per primo" + argomenti raggruppati per
// progetto. Tutto il testo che arriva dalle email o dall'AI passa da
// escapeHtml: mai HTML grezzo.
(function () {
  'use strict';

  const POLL_MS = 5 * 60 * 1000;      // rilettura della vista (l'analisi la fa il server)
  const LS_COLLAPSED = 'mf_ms_collapsed';

  let _view = null;                   // ultima risposta di /mail/api/triage
  let _active = false;
  let _busy = false;
  let _showHandled = false;
  let _pollTimer = null;
  let _editingProject = null;         // thread_id con il selettore progetto aperto
  let _collapsed = new Set();
  try { _collapsed = new Set(JSON.parse(localStorage.getItem(LS_COLLAPSED) || '[]')); } catch (e) { /* vuoto */ }

  const esc = function (s) { return window.escapeHtml ? escapeHtml(s == null ? '' : String(s)) : String(s == null ? '' : s); };
  const t = function (k, vars) {
    let s = mfT(k);
    Object.keys(vars || {}).forEach(function (v) { s = s.split('{' + v + '}').join(vars[v]); });
    return s;
  };
  const toastMsg = function (m, kind) { if (window.toast) toast(m, kind || 'info'); };
  const lang = function () { return (window.mfCurrentLang && mfCurrentLang()) || 'it'; };

  function fmtDay(iso) {
    if (!iso) return '';
    const d = new Date(iso.length <= 10 ? iso + 'T12:00:00' : iso);
    return d.toLocaleDateString(lang(), {day: 'numeric', month: 'short'});
  }
  function fmtWhen(iso) {
    if (!iso) return '';
    const d = new Date(iso);
    return d.toLocaleDateString(lang(), {day: 'numeric', month: 'short'}) + ', ' +
      d.toLocaleTimeString(lang(), {hour: '2-digit', minute: '2-digit'});
  }
  function plural(n, one, many) { return n === 1 ? t(one) : t(many, {n: n}); }
  function todayIso() {
    const d = new Date();
    return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0');
  }

  function allItems() {
    const out = {};
    ((_view && _view.groups) || []).forEach(function (g) {
      g.items.forEach(function (it) { out[it.thread_id] = {it: it, g: g}; });
    });
    return out;
  }
  function projectById(id) {
    return ((_view && _view.projects) || []).find(function (p) { return p.id === id; }) || null;
  }

  // ── modalità ───────────────────────────────────────────────────────────
  function setMode(mode, save) {
    const layout = document.querySelector('.mail-layout');
    if (!layout) return;
    _active = mode === 'simple';
    layout.classList.toggle('ms-on', _active);
    document.querySelectorAll('[data-ms-mode]').forEach(function (b) {
      b.classList.toggle('ms-mode-active', b.getAttribute('data-ms-mode') === mode);
    });
    if (save) {
      const fd = new FormData();
      fd.append('view_mode', mode);
      fetch('/mail/api/prefs', {method: 'POST', body: fd}).catch(function () { /* best-effort */ });
    }
    clearInterval(_pollTimer);
    if (_active) {
      load();
      _pollTimer = setInterval(function () { if (!document.hidden && !_busy) load(); }, POLL_MS);
    } else if (save && window.mfMailLoadThreads) {
      mfMailLoadThreads(true);
    }
  }

  async function load() {
    try {
      const r = await fetch('/mail/api/triage');
      if (!r.ok) throw new Error(r.status);
      _view = await r.json();
    } catch (e) {
      _view = _view || {groups: [], first: [], projects: [], last_run: null};
    }
    render();
  }

  async function refresh(force) {
    if (_busy) return;
    _busy = true;
    renderHeader();
    const fd = new FormData();
    if (force) fd.append('force', '1');
    try {
      const r = await (await fetch('/mail/api/triage/refresh', {method: 'POST', body: fd})).json();
      if (r.view) _view = r.view;
      if (r.ok) {
        toastMsg(t('ms.doneN', {n: r.analyzed || 0}) + (r.errors ? ' · ' + t('ms.errorsN', {n: r.errors}) : ''),
                 r.errors ? 'warning' : 'success');
      } else if (r.error === 'no_provider') {
        toastMsg(mfT('mail.aiNoProvider'), 'error');
      } else if (r.error === 'running') {
        toastMsg(mfT('ms.running'), 'info');
      } else if (r.error === 'gmail_failed') {
        toastMsg(mfT('ms.gmailError'), 'error');
      } else if (r.error === 'not_connected') {
        toastMsg(mfT('mail.notConnected'), 'error');
      } else {
        toastMsg(r.message || mfT('mail.aiError'), 'error');
      }
    } catch (e) {
      toastMsg(mfT('mail.aiError'), 'error');
    } finally {
      _busy = false;
      render();
    }
  }

  // ── rendering ──────────────────────────────────────────────────────────
  function renderHeader() {
    const h = document.getElementById('ms-head');
    if (!h) return;
    const lr = _view && _view.last_run;
    const n = Object.keys(allItems()).length;
    const when = lr && lr.at ? t('ms.updated', {when: fmtWhen(lr.at + 'Z')}) : mfT('ms.never');
    h.innerHTML =
      '<div class="ms-head-info"><b>' + esc(when) + '</b>' +
      (n ? '<span> · ' + esc(plural(n, 'ms.topic1', 'ms.topics')) + '</span>' : '') + '</div>' +
      '<label class="ms-head-opt"><input type="checkbox" data-ms-act="toggle-handled"' +
      (_showHandled ? ' checked' : '') + '> ' + esc(mfT('ms.showHandled')) + '</label>' +
      '<button class="btn btn-sm btn-secondary" data-ms-act="refresh"' + (_busy ? ' disabled' : '') + '>' +
      (_busy ? esc(mfT('ms.analyzing')) : '↻ ' + esc(mfT('ms.refresh'))) + '</button>';
  }

  function badges(it) {
    const out = [];
    out.push('<span class="ms-badge ms-st-' + esc(it.status) + '">' + esc(mfT('ms.st.' + it.status)) + '</span>');
    if (it.priority && it.priority !== 'normale') {
      out.push('<span class="ms-badge ms-pr-' + esc(it.priority) + '">' + esc(mfT('ms.pr.' + it.priority)) + '</span>');
    }
    if (it.due_date) {
      const late = it.due_date < todayIso();
      out.push('<span class="ms-badge ' + (late ? 'ms-due-late' : 'ms-due') + '">' +
        esc(t(late ? 'ms.overdue' : 'ms.dueBy', {d: fmtDay(it.due_date)})) + '</span>');
    }
    if (it.unread) out.push('<span class="ms-badge ms-unread">' + esc(mfT('ms.unread')) + '</span>');
    return out.join('');
  }

  function projectLine(it) {
    const tid = esc(it.thread_id);
    if (_editingProject === it.thread_id) {
      const opts = ((_view && _view.projects) || []).map(function (p) {
        return '<option value="' + p.id + '"' + (p.id === it.project_id ? ' selected' : '') + '>' +
          esc((p.code ? p.code + ' · ' : '') + p.title + (p.client ? ' — ' + p.client : '')) + '</option>';
      }).join('');
      return '<div class="ms-proj ms-proj-edit">' +
        '<select class="form-input" id="ms-proj-sel-' + tid + '"><option value="">' + esc(mfT('ms.noProject')) + '</option>' + opts + '</select>' +
        '<button class="btn btn-sm btn-primary" data-ms-act="proj-save" data-tid="' + tid + '">' + esc(mfT('ms.confirm')) + '</button>' +
        '<button class="btn btn-sm" data-ms-act="proj-cancel">' + esc(mfT('mail.cancel')) + '</button></div>';
    }
    if (it.project_id && !it.project_confirmed) {
      const p = projectById(it.project_id);
      return '<div class="ms-proj"><span class="ms-proj-label">' + esc(mfT('ms.suggested')) + '</span> <b>' +
        esc(p ? ((p.code ? p.code + ' · ' : '') + p.title) : '#' + it.project_id) + '</b>' +
        '<button class="btn btn-sm btn-primary" data-ms-act="proj-confirm" data-tid="' + tid + '" data-pid="' + it.project_id + '">' + esc(mfT('ms.confirm')) + '</button>' +
        '<button class="btn btn-sm" data-ms-act="proj-edit" data-tid="' + tid + '">' + esc(mfT('ms.change')) + '</button></div>';
    }
    return '';
  }

  function card(it) {
    const tid = esc(it.thread_id);
    const nreq = (it.requests || []).length;
    const reqs = nreq ? '<ul class="ms-reqs">' + it.requests.map(function (r) { return '<li>' + esc(r) + '</li>'; }).join('') + '</ul>' : '';
    const people = it.participants || it.last_from || '';
    const link = (!it.project_id || it.project_confirmed) && _editingProject !== it.thread_id
      ? '<button class="btn btn-sm ms-link" data-ms-act="proj-edit" data-tid="' + tid + '">' +
        esc(mfT(it.project_id ? 'ms.change' : 'ms.linkProject')) + '</button>' : '';
    return '<article class="ms-card' + (it.handled ? ' ms-handled' : '') +
      (window.mfMailOpenThreadId && mfMailOpenThreadId() === it.thread_id ? ' ms-card-active' : '') +
      '" data-ms-open="' + tid + '" id="ms-card-' + tid + '">' +
      '<div class="ms-card-top"><span class="ms-title">' + esc(it.title) + '</span>' +
      '<span class="ms-date">' + esc(fmtWhen(it.last_message_at)) + '</span></div>' +
      '<div class="ms-meta">' + esc(people) + (nreq ? ' · <b>' + esc(plural(nreq, 'ms.request1', 'ms.requests')) + '</b>' : '') + '</div>' +
      '<div class="ms-badges">' + badges(it) + '</div>' +
      (it.summary ? '<p class="ms-summary">' + esc(it.summary) + '</p>' : '') +
      (it.error && !it.summary ? '<p class="ms-error">' + esc(mfT('ms.analysisError')) + '</p>' : '') +
      reqs + projectLine(it) +
      '<div class="ms-actions">' +
      '<button class="btn btn-sm btn-primary" data-ms-act="reply" data-tid="' + tid + '">' + esc(mfT('ms.reply')) + '</button>' +
      '<button class="btn btn-sm mail-ai-btn" data-ms-act="ai-draft" data-tid="' + tid + '">✨ ' + esc(mfT('ms.aiDraft')) + '</button>' +
      '<button class="btn btn-sm" data-ms-act="handled" data-tid="' + tid + '" data-val="' + (it.handled ? '0' : '1') + '">' +
      (it.handled ? '↺ ' + esc(mfT('ms.reopen')) : '✓ ' + esc(mfT('ms.handled'))) + '</button>' + link +
      '</div></article>';
  }

  function visible(it) { return _showHandled || !it.handled; }

  function groupCounts(g) {
    const c = g.counts || {};
    const parts = [plural(c.topics || 0, 'ms.topic1', 'ms.topics')];
    if (c.requests) parts.push(plural(c.requests, 'ms.request1', 'ms.requests'));
    if (c.urgent) parts.push(plural(c.urgent, 'ms.urgent1', 'ms.urgentN'));
    if (c.unread) parts.push(plural(c.unread, 'ms.unread1', 'ms.unreadN'));
    if (c.open) parts.push(plural(c.open, 'ms.open1', 'ms.openN'));
    return parts.join(' · ');
  }

  function render() {
    const box = document.getElementById('ms-body');
    if (!box) return;
    renderHeader();
    const groups = (_view && _view.groups) || [];
    const idx = allItems();
    if (!groups.length) {
      box.innerHTML = (_view && _view.last_run)
        ? '<div class="ms-empty">' + esc(mfT('ms.emptyNone')) + '</div>'
        : '<div class="ms-empty"><p>' + esc(mfT('ms.emptyNever')) + '</p>' +
          '<button class="btn btn-primary" data-ms-act="refresh"' + (_busy ? ' disabled' : '') + '>' +
          esc(_busy ? mfT('ms.analyzing') : mfT('ms.analyzeNow')) + '</button></div>';
      renderIndex();
      return;
    }
    const first = ((_view && _view.first) || []).filter(function (id) { return idx[id]; });
    let html = '';
    if (first.length) {
      html += '<section class="ms-first"><h3>' + esc(mfT('ms.first')) + '</h3><ol>' +
        first.map(function (id) {
          const it = idx[id].it, g = idx[id].g;
          return '<li data-ms-jump="' + esc(id) + '"><span class="ms-first-title"><b>' + esc(g.label) + '</b> — ' +
            esc(it.title) + '</span><span class="ms-first-badges">' + badges(it) + '</span></li>';
        }).join('') + '</ol></section>';
    }
    groups.forEach(function (g) {
      const items = g.items.filter(visible);
      if (!items.length) return;
      const closed = _collapsed.has(g.key);
      html += '<section class="ms-group' + (closed ? ' ms-closed' : '') + '" id="ms-g-' + esc(g.key) + '">' +
        '<header class="ms-group-head" data-ms-act="collapse" data-key="' + esc(g.key) + '">' +
        '<span class="ms-caret">' + (closed ? '▸' : '▾') + '</span>' +
        '<div><h3>' + esc(g.label) + (g.code ? ' <span class="ms-code">' + esc(g.code) + '</span>' : '') +
        (g.client ? ' <span class="ms-client">' + esc(g.client) + '</span>' : '') + '</h3>' +
        '<div class="ms-counts">' + esc(groupCounts(g)) + '</div></div></header>' +
        (closed ? '' : '<div class="ms-cards">' + items.map(card).join('') + '</div>') + '</section>';
    });
    box.innerHTML = html || '<div class="ms-empty">' + esc(mfT('ms.emptyNone')) + '</div>';
    renderIndex();
  }

  function renderIndex() {
    const nav = document.getElementById('ms-index');
    if (!nav) return;
    const groups = ((_view && _view.groups) || []).filter(function (g) { return g.items.some(visible); });
    const seen = {};
    groups.forEach(function (g) { seen[g.label] = (seen[g.label] || 0) + 1; });
    nav.innerHTML = groups.length ? '<div class="mail-lb-head">' + esc(mfT('ms.index')) + '</div>' +
      groups.map(function (g) {
        const open = (g.counts && g.counts.open) || 0;
        // stesso titolo per due progetti: aggiungi il codice per distinguerli
        const label = g.label + (seen[g.label] > 1 && g.code ? ' · ' + g.code : '');
        return '<a class="mail-label ms-index-row" href="#" data-ms-goto="' + esc(g.key) + '"' +
          ' title="' + esc([g.code, g.client].filter(Boolean).join(' — ')) + '">' +
          '<span class="mail-lb-name">' + esc(label) + '</span>' +
          (open ? '<span class="mail-label-count">' + open + '</span>' : '') + '</a>';
      }).join('') : '';
  }

  // ── azioni ─────────────────────────────────────────────────────────────
  async function post(url, data) {
    const fd = new FormData();
    Object.keys(data || {}).forEach(function (k) { fd.append(k, data[k]); });
    const r = await fetch(url, {method: 'POST', body: fd});
    if (!r.ok) throw new Error(r.status);
    return r.json();
  }

  async function setHandled(tid, val) {
    try {
      await post('/mail/api/triage/' + encodeURIComponent(tid) + '/handled', {handled: val});
      await load();
    } catch (e) { toastMsg(mfT('mail.sendError'), 'error'); }
  }

  async function setProject(tid, pid) {
    try {
      await post('/mail/api/triage/' + encodeURIComponent(tid) + '/project', {project_id: pid || ''});
      _editingProject = null;
      toastMsg(mfT(pid ? 'ms.projectSaved' : 'ms.unlinked'), 'success');
      await load();
    } catch (e) { toastMsg(mfT('mail.sendError'), 'error'); }
  }

  async function openThread(tid) {
    if (!window.mfMailOpenThread) return;
    await mfMailOpenThread(tid);
    document.querySelectorAll('.ms-card-active').forEach(function (c) { c.classList.remove('ms-card-active'); });
    const c = document.getElementById('ms-card-' + tid);
    if (c) c.classList.add('ms-card-active');
  }

  async function reply(tid) {
    await openThread(tid);
    const btn = document.querySelector('#mail-reading [data-mail-reply]');
    if (btn) btn.click();
  }

  function jumpTo(tid) {
    const c = document.getElementById('ms-card-' + tid);
    if (!c) {   // gruppo chiuso: aprilo e riprova
      const it = allItems()[tid];
      if (it && _collapsed.has(it.g.key)) { toggleGroup(it.g.key); return jumpTo(tid); }
      return;
    }
    c.scrollIntoView({behavior: 'smooth', block: 'start'});
    openThread(tid);
  }

  function toggleGroup(key) {
    if (_collapsed.has(key)) _collapsed.delete(key); else _collapsed.add(key);
    try { localStorage.setItem(LS_COLLAPSED, JSON.stringify(Array.from(_collapsed))); } catch (e) { /* pieno */ }
    render();
  }

  function onClick(ev) {
    const el = ev.target.closest('[data-ms-act],[data-ms-jump],[data-ms-goto],[data-ms-open],[data-ms-mode]');
    if (!el) return;
    if (el.hasAttribute('data-ms-mode')) { setMode(el.getAttribute('data-ms-mode'), true); return; }
    if (el.hasAttribute('data-ms-goto')) {
      ev.preventDefault();
      const s = document.getElementById('ms-g-' + el.getAttribute('data-ms-goto'));
      if (s) s.scrollIntoView({behavior: 'smooth', block: 'start'});
      return;
    }
    if (el.hasAttribute('data-ms-jump')) { jumpTo(el.getAttribute('data-ms-jump')); return; }
    const act = el.getAttribute('data-ms-act');
    const tid = el.getAttribute('data-tid');
    if (!act) {
      // click sulla scheda (non su un controllo) = apri la conversazione
      if (ev.target.closest('button,select,input,a,label')) return;
      openThread(el.getAttribute('data-ms-open'));
      return;
    }
    if (act === 'toggle-handled') { return; }   // gestito da onChange
    ev.stopPropagation();
    if (act === 'refresh') refresh(ev.shiftKey);
    else if (act === 'collapse') toggleGroup(el.getAttribute('data-key'));
    else if (act === 'reply') reply(tid);
    else if (act === 'ai-draft') { if (window.mfMailAiReply) mfMailAiReply(tid); }
    else if (act === 'handled') setHandled(tid, el.getAttribute('data-val'));
    else if (act === 'proj-confirm') setProject(tid, el.getAttribute('data-pid'));
    else if (act === 'proj-edit') { _editingProject = tid; render(); }
    else if (act === 'proj-cancel') { _editingProject = null; render(); }
    else if (act === 'proj-save') {
      const sel = document.getElementById('ms-proj-sel-' + tid);
      setProject(tid, sel ? sel.value : '');
    }
  }

  function onChange(ev) {
    const el = ev.target.closest('[data-ms-act="toggle-handled"]');
    if (!el) return;
    _showHandled = !!el.checked;
    render();
  }

  // ── avvio ──────────────────────────────────────────────────────────────
  function init(prefs) {
    document.addEventListener('click', onClick);
    document.addEventListener('change', onChange);
    setMode((prefs && prefs.view_mode) === 'simple' ? 'simple' : 'full', false);
  }

  window.mfMsInit = init;
  window.mfMsSetMode = setMode;
  window.mfMsRefresh = refresh;
  window.mfMsIsActive = function () { return _active; };
})();
