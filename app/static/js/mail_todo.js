// app/static/js/mail_todo.js — EMAIL SIMPLE F4: to-do della posta
// (v3.5.0-alpha.172.370). Pannello nella vista Semplice di /mail: fisso di
// lato sugli schermi larghi (preferenza todo_side), altrimenti si apre col
// pulsante "☑ To-do". Tutto il testo passa da escapeHtml.
(function () {
  'use strict';

  const POLL_MS = 5 * 60 * 1000;
  const WIDE = window.matchMedia ? window.matchMedia('(min-width: 1600px)') : null;

  let _on = false;            // vista Semplice attiva
  let _open = false;          // pannello aperto (schermi stretti / lato spento)
  let _side = true;           // preferenza "sempre di lato"
  let _prefsLoaded = false;
  let _data = {open: [], done: [], counts: {open: 0, overdue: 0, today: 0}};
  let _editing = null;        // id della to-do con il testo in modifica
  let _dating = null;         // id della to-do con la data in modifica
  let _showDone = false;
  let _poll = null;

  const esc = function (s) { return window.escapeHtml ? escapeHtml(s == null ? '' : String(s)) : String(s == null ? '' : s); };
  const T = function (k, vars) {
    let s = mfT(k);
    Object.keys(vars || {}).forEach(function (v) { s = s.split('{' + v + '}').join(vars[v]); });
    return s;
  };
  const toastMsg = function (m, kind) { if (window.toast) toast(m, kind || 'info'); };
  const lang = function () { return (window.mfCurrentLang && mfCurrentLang()) || 'it'; };
  const box = function () { return document.getElementById('ms-todo'); };

  function todayIso() {
    const d = new Date();
    return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0');
  }
  function fmtDay(iso) {
    const d = new Date(iso + 'T12:00:00');
    return d.toLocaleDateString(lang(), {weekday: 'short', day: 'numeric', month: 'short'});
  }

  // ── layout ─────────────────────────────────────────────────────────────
  function applyLayout() {
    const layout = document.querySelector('.mail-layout');
    if (!layout) return;
    const side = _on && _side && (!WIDE || WIDE.matches);
    layout.classList.toggle('ms-todo-side', side);
    layout.classList.toggle('ms-todo-open', _on && !side && _open);
  }
  function isSide() {
    const layout = document.querySelector('.mail-layout');
    return !!(layout && layout.classList.contains('ms-todo-side'));
  }

  async function loadPrefs() {
    if (_prefsLoaded) return;
    try {
      const p = (await (await fetch('/mail/api/triage/prefs')).json()).prefs || {};
      _side = p.todo_side !== false;
      _prefsLoaded = true;
    } catch (e) { /* resta il valore predefinito */ }
  }

  // ── dati ───────────────────────────────────────────────────────────────
  async function load() {
    try {
      const r = await fetch('/mail/api/todos');
      if (!r.ok) throw new Error(r.status);
      _data = await r.json();
    } catch (e) { /* tengo l'ultimo elenco */ }
    render();
    if (window.mfMsRender) mfMsRender();             // contatore e "✓ To-do" sulle richieste
  }

  async function post(url, data, method) {
    const fd = new FormData();
    Object.keys(data || {}).forEach(function (k) { if (data[k] != null) fd.append(k, data[k]); });
    const r = await fetch(url, {method: method || 'POST', body: method === 'DELETE' ? undefined : fd});
    if (!r.ok) throw new Error(r.status);
    return r.json();
  }

  async function add(item) {
    const text = String(item.text || '').trim();
    if (!text) return false;
    try {
      await post('/mail/api/todos', {text: text, due_date: item.due_date || '', thread_id: item.thread_id || '',
                                     project_id: item.project_id || ''});
      toastMsg(mfT('ms.todo.added'), 'success');
      await load();
      return true;
    } catch (e) {
      toastMsg(mfT('ms.todo.error'), 'error');
      return false;
    }
  }

  async function update(id, data) {
    try { await post('/mail/api/todos/' + id, data); }
    catch (e) { toastMsg(mfT('ms.todo.error'), 'error'); }
    await load();
  }

  async function remove(id) {
    try { await post('/mail/api/todos/' + id, null, 'DELETE'); }
    catch (e) { toastMsg(mfT('ms.todo.error'), 'error'); }
    await load();
  }

  // ── rendering ──────────────────────────────────────────────────────────
  function item(t) {
    const today = todayIso();
    let text;
    if (_editing === t.id) {
      text = '<input class="form-input ms-todo-edit" data-todo-edit="' + t.id + '" value="' + esc(t.text) + '" maxlength="300">';
    } else {
      text = '<span class="ms-todo-text" data-todo-act="edit" data-id="' + t.id + '" title="' + esc(mfT('ms.todo.editHint')) + '">' +
        esc(t.text) + '</span>';
    }
    const meta = [];
    if (_dating === t.id) {
      meta.push('<input type="date" class="form-input ms-todo-date" data-todo-date="' + t.id + '" value="' + esc(t.due_date || '') + '">');
    } else if (t.due_date) {
      const cls = t.done ? '' : (t.due_date < today ? ' late' : (t.due_date === today ? ' today' : ''));
      meta.push('<button class="ms-todo-chip' + cls + '" data-todo-act="date" data-id="' + t.id + '">📅 ' + esc(fmtDay(t.due_date)) + '</button>');
    } else if (!t.done) {
      meta.push('<button class="ms-todo-chip" data-todo-act="date" data-id="' + t.id + '">+ ' + esc(mfT('ms.todo.date')) + '</button>');
    }
    if (t.project) meta.push('<span class="ms-todo-chip">' + esc(t.project) + '</span>');
    if (t.thread_id) {
      meta.push('<button class="ms-todo-chip" data-todo-act="thread" data-tid="' + esc(t.thread_id) + '" title="' +
        esc(t.thread_subject || mfT('ms.todo.openMail')) + '">✉ ' + esc((t.thread_subject || mfT('ms.todo.openMail')).slice(0, 40)) + '</button>');
    }
    if (t.source === 'sent') meta.push('<span class="ms-todo-chip" title="' + esc(mfT('ms.todo.fromSentHint')) + '">↗ ' + esc(mfT('ms.todo.fromSent')) + '</span>');
    return '<li class="ms-todo-item' + (t.done ? ' done' : '') + '">' +
      '<input type="checkbox" data-todo-done="' + t.id + '"' + (t.done ? ' checked' : '') + ' aria-label="' + esc(mfT('ms.todo.markDone')) + '">' +
      '<div>' + text + (meta.length ? '<div class="ms-todo-meta">' + meta.join('') + '</div>' : '') + '</div>' +
      '<button class="ms-todo-del" data-todo-act="del" data-id="' + t.id + '" title="' + esc(mfT('ms.todo.delete')) + '">✕</button></li>';
  }

  function section(key, list, cls) {
    if (!list.length) return '';
    return '<h4 class="ms-todo-sec' + (cls ? ' ' + cls : '') + '">' + esc(mfT('ms.todo.sec.' + key)) + ' · ' + list.length + '</h4>' +
      '<ul class="ms-todo-list">' + list.map(item).join('') + '</ul>';
  }

  function render() {
    const el = box();
    if (!el) return;
    const today = todayIso();
    const open = _data.open || [];
    const late = open.filter(function (t) { return t.due_date && t.due_date < today; });
    const now = open.filter(function (t) { return t.due_date === today; });
    const next = open.filter(function (t) { return t.due_date && t.due_date > today; });
    const nodate = open.filter(function (t) { return !t.due_date; });
    const done = _data.done || [];
    let html = '<div class="ms-todo-head"><h3>' + esc(mfT('ms.todo.title')) + '</h3>' +
      (isSide() ? '' : '<button class="ms-todo-close" data-todo-act="close" title="' + esc(mfT('mail.close')) + '">✕</button>') + '</div>' +
      '<form class="ms-todo-add" data-todo-form="1">' +
      '<input type="text" class="form-input" id="ms-todo-new" maxlength="300" placeholder="' + esc(mfT('ms.todo.placeholder')) + '">' +
      '<input type="date" class="form-input" id="ms-todo-new-date" title="' + esc(mfT('ms.todo.date')) + '">' +
      '<button class="btn btn-sm btn-primary" type="submit">+</button></form>';
    if (!open.length) html += '<div class="ms-todo-empty">' + esc(mfT('ms.todo.empty')) + '</div>';
    html += section('late', late, 'late') + section('today', now) + section('next', next) + section('nodate', nodate);
    if (done.length) {
      html += '<button class="ms-todo-chip" data-todo-act="show-done" style="align-self:flex-start;margin-top:8px">' +
        (_showDone ? '▾ ' : '▸ ') + esc(T('ms.todo.doneN', {n: done.length})) + '</button>';
      if (_showDone) html += '<ul class="ms-todo-list">' + done.map(item).join('') + '</ul>';
    }
    const focus = document.activeElement && document.activeElement.id === 'ms-todo-new';
    const draft = focus ? document.getElementById('ms-todo-new').value : '';
    el.innerHTML = html;
    if (focus) { const i = document.getElementById('ms-todo-new'); i.value = draft; i.focus(); }
    const ed = el.querySelector('[data-todo-edit]');
    if (ed) { ed.focus(); ed.select(); }
    const dt = el.querySelector('[data-todo-date]');
    if (dt) dt.focus();
  }

  // ── eventi ─────────────────────────────────────────────────────────────
  function find(id) {
    return (_data.open || []).concat(_data.done || []).find(function (t) { return t.id === id; });
  }

  function onClick(ev) {
    const el = ev.target.closest && ev.target.closest('#ms-todo [data-todo-act]');
    if (!el) return;
    const act = el.getAttribute('data-todo-act');
    const id = +el.getAttribute('data-id');
    if (act === 'close') { _open = false; applyLayout(); }
    else if (act === 'edit') { _editing = id; _dating = null; render(); }
    else if (act === 'date') { _dating = id; _editing = null; render(); }
    else if (act === 'del') remove(id);
    else if (act === 'show-done') { _showDone = !_showDone; render(); }
    else if (act === 'thread') { if (window.mfMsOpenThread) mfMsOpenThread(el.getAttribute('data-tid')); }
  }

  function onChange(ev) {
    const el = ev.target;
    if (!el.closest || !el.closest('#ms-todo')) return;
    if (el.hasAttribute('data-todo-done')) {
      update(+el.getAttribute('data-todo-done'), {done: el.checked ? '1' : '0'});
    } else if (el.hasAttribute('data-todo-date')) {
      const id = +el.getAttribute('data-todo-date');
      _dating = null;
      update(id, el.value ? {due_date: el.value} : {clear: 'due_date'});
    }
  }

  function onSubmit(ev) {
    const f = ev.target.closest && ev.target.closest('#ms-todo [data-todo-form]');
    if (!f) return;
    ev.preventDefault();
    const i = document.getElementById('ms-todo-new');
    const d = document.getElementById('ms-todo-new-date');
    const text = i.value;
    i.value = '';
    add({text: text, due_date: d && d.value}).then(function () {
      const n = document.getElementById('ms-todo-new');
      if (n) n.focus();
    });
  }

  function saveEdit(input) {
    const id = +input.getAttribute('data-todo-edit');
    const t = find(id);
    _editing = null;
    const v = input.value.trim();
    if (!t || !v || v === t.text) { render(); return; }
    update(id, {text: v});
  }

  function onKey(ev) {
    const el = ev.target;
    if (el.hasAttribute && el.hasAttribute('data-todo-edit')) {
      if (ev.key === 'Enter') { ev.preventDefault(); saveEdit(el); }
      else if (ev.key === 'Escape') { ev.stopPropagation(); _editing = null; render(); }
      return;
    }
    if (el.hasAttribute && el.hasAttribute('data-todo-date') && ev.key === 'Escape') {
      ev.stopPropagation(); _dating = null; render(); return;
    }
    if (ev.key === 'Escape' && _open && !isSide() && el.closest && el.closest('#ms-todo')) {
      _open = false; applyLayout();
    }
  }

  function onBlur(ev) {
    const el = ev.target;
    if (el.hasAttribute && el.hasAttribute('data-todo-edit') && _editing === +el.getAttribute('data-todo-edit')) saveEdit(el);
    if (el.hasAttribute && el.hasAttribute('data-todo-date') && _dating === +el.getAttribute('data-todo-date')) {
      // chiusura senza scelta: richiudi dopo che un eventuale change è passato
      setTimeout(function () { if (_dating === +el.getAttribute('data-todo-date')) { _dating = null; render(); } }, 150);
    }
  }

  // ── API per mail_simple.js ─────────────────────────────────────────────
  window.mfTodoActivate = async function (on) {
    _on = !!on;
    clearInterval(_poll);
    if (_on) {
      await loadPrefs();
      applyLayout();
      load();
      _poll = setInterval(function () { if (!document.hidden && _editing == null && _dating == null) load(); }, POLL_MS);
    } else {
      applyLayout();
    }
  };
  window.mfTodoToggle = function () {
    if (isSide()) {
      const i = document.getElementById('ms-todo-new');
      if (i) i.focus();
      return;
    }
    _open = !_open;
    applyLayout();
    if (_open) { load(); setTimeout(function () { const i = document.getElementById('ms-todo-new'); if (i) i.focus(); }, 50); }
  };
  window.mfTodoSetSide = function (v) { _side = !!v; _prefsLoaded = true; applyLayout(); render(); };
  window.mfTodoAdd = add;
  window.mfTodoHas = function (threadId, text) {
    const k = String(text || '').trim().toLowerCase();
    return (_data.open || []).concat(_data.done || []).some(function (x) {
      return x.thread_id === threadId && x.text.toLowerCase() === k;
    });
  };
  window.mfTodoCount = function () { return (_data.counts && _data.counts.open) || 0; };

  document.addEventListener('click', onClick);
  document.addEventListener('change', onChange);
  document.addEventListener('submit', onSubmit);
  document.addEventListener('keydown', onKey, true);
  document.addEventListener('focusout', onBlur);
  if (WIDE && WIDE.addEventListener) WIDE.addEventListener('change', function () { applyLayout(); render(); });
})();
