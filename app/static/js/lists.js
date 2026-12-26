/* Elenchi leggibili (α.172.411), uguali in tutte le pagine.
   <table data-tidy>           nasconde le colonne vuote in tutte le righe
   <table data-limit="60">     mostra le prime righe e un pulsante per le altre
   <table data-group="2">      raggruppa le righe per il testo della colonna 2 (da 0),
                               gruppi richiudibili; con data-group-open="1" partono aperti,
                               con data-group-sort="name" in ordine alfabetico
   Lavora su tabelle già disegnate: chi le disegna non deve saperne nulla. */
(function () {
  'use strict';
  const EMPTY = new Set(['', '—', '-', '–']);
  const T = (k, n) => (typeof mfT === 'function' ? mfT(k) : k).replace('{n}', n);
  const hasControl = c => c.querySelector('button, input, select, a, img, svg, i[data-lucide]');
  const dataRows = t => [...t.tBodies].flatMap(b => [...b.rows]).filter(r => !r.dataset.mfGroup && !r.querySelector(':scope > td[colspan]'));

  function tidy(t, rows) {
    const heads = t.tHead && t.tHead.rows[0] ? [...t.tHead.rows[0].cells] : [];
    if (rows.length < 2 || heads.some(h => h.colSpan > 1)) return;
    heads.forEach((h, i) => {
      const empty = !!h.textContent.trim() && rows.every(r => !r.cells[i] || (EMPTY.has(r.cells[i].textContent.trim()) && !hasControl(r.cells[i])));
      [h, ...rows.map(r => r.cells[i])].forEach(c => c && c.classList.toggle('mf-col-empty', empty));
    });
  }

  function group(t, rows) {
    const col = +t.dataset.group, body = t.tBodies[0], map = new Map();
    t.querySelectorAll('tr[data-mf-group]').forEach(r => r.remove());
    rows.forEach(r => {
      const k = (r.cells[col] ? (r.cells[col].dataset.groupLabel || r.cells[col].textContent) : '').replace(/\s+/g, ' ').trim() || '—';
      map.set(k, [...(map.get(k) || []), r]);
    });
    t._mfOpen = t._mfOpen || new Set();
    const auto = t.dataset.groupOpen === '1' || map.size < 2 || rows.length <= 12;
    const shown = r => r.style.display !== 'none', filtered = !rows.every(shown);
    const width = t.tHead ? t.tHead.rows[0].cells.length : 1;
    // senza indicazioni vale l'ordine delle righe (per il listino è quello delle categorie)
    const keys = [...map.keys()];
    if (t.dataset.groupSort === 'name') keys.sort((a, b) => a.localeCompare(b, undefined, { sensitivity: 'base', numeric: true }));
    keys.forEach(k => {
      const list = map.get(k);
      const head = document.createElement('tr'), open = filtered || (auto ? !t._mfOpen.has(k) : t._mfOpen.has(k)), seen = list.filter(shown).length;
      head.dataset.mfGroup = k;
      const td = document.createElement('td'), b = document.createElement('button'), n = document.createElement('span');
      td.colSpan = width; b.type = 'button'; b.textContent = k; n.textContent = seen; head.hidden = !seen;
      b.setAttribute('aria-expanded', open); b.append(n); td.append(b); head.append(td);
      body.append(head, ...list);
      list.forEach(r => r.classList.toggle('mf-row-off', !open));
      b.onclick = () => {
        const now = b.getAttribute('aria-expanded') !== 'true';
        b.setAttribute('aria-expanded', now);
        t._mfOpen[now === auto ? 'delete' : 'add'](k);
        list.forEach(r => r.classList.toggle('mf-row-off', !now));
      };
    });
  }

  function limit(t, rows) {
    const max = +t.dataset.limit, all = t._mfAll;
    let b = t._mfMore;
    const over = !all && rows.length > max;
    rows.forEach((r, i) => r.classList.toggle('mf-row-off', over && i >= max));
    if (!over) { if (b) b.hidden = true; return; }
    if (!b) {
      b = t._mfMore = document.createElement('button');
      b.type = 'button'; b.className = 'btn btn-secondary btn-sm mf-show-all';
      b.onclick = () => { t._mfAll = true; run(t); };
      (t.closest('.table-wrap') || t).after(b);
    }
    b.hidden = false; b.textContent = T('list.show_all', rows.length);
  }

  function run(t) {
    const rows = dataRows(t);
    if ('tidy' in t.dataset) tidy(t, rows);
    if (t.dataset.group) group(t, rows); else if (t.dataset.limit) limit(t, rows);
    t._mfSeen = sign(t);
  }

  // cosa c'è nella tabella: se non cambia non la si ridisegna
  function sign(t) {
    const rows = dataRows(t), at = i => (rows[i] ? rows[i].textContent : '');
    return [rows.length, at(0), at(rows.length >> 1), at(rows.length - 1)].join('|');
  }

  const SEL = 'table[data-tidy], table[data-group], table[data-limit]';
  let pending = false;
  function scan(force) {
    pending = false;
    document.querySelectorAll(SEL).forEach(t => {
      if (force === true || sign(t) !== t._mfSeen) run(t);
    });
  }
  new MutationObserver(list => {
    if (pending || !list.some(m => m.addedNodes.length)) return;
    pending = true; requestAnimationFrame(() => scan());
  }).observe(document.documentElement, { childList: true, subtree: true });
  document.addEventListener('DOMContentLoaded', () => scan());
  window.mfTidyLists = () => scan(true);      // dopo un filtro che nasconde le righe
  window.mfShowAllRows = t => { t._mfAll = true; run(t); };
})();
