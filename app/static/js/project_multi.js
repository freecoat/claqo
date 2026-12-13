/* v3.5.0-alpha.172.363 — scelta di uno o più progetti (facoltativa).
 * Uso: const pm = ProjectMulti(hostEl); pm.get() -> [id, ...]; pm.set([...]); pm.clear()
 * Progetti da /projects/api, ordinati per codice/titolo (localeCompare).
 */
(function () {
  let CACHE = null;
  async function loadProjects() {
    if (!CACHE) {
      CACHE = api('GET', '/projects/api').then(rows => (rows || [])
        .map(p => ({ id: p.id, code: p.code || '', title: p.title || p.name || '' }))
        .sort((a, b) => (a.code + ' ' + a.title).localeCompare(b.code + ' ' + b.title, undefined, { sensitivity: 'base' })))
        .catch(() => []);
    }
    return CACHE;
  }

  window.ProjectMulti = function (host, opts) {
    opts = opts || {};
    let ALL = [], SEL = [];
    host.classList.add('pm');
    host.innerHTML = `<div class="pm-box"><span class="pm-chips"></span>
      <input type="search" class="pm-q" autocomplete="off"></div><ul class="pm-list" hidden></ul>`;
    const chips = host.querySelector('.pm-chips'), q = host.querySelector('.pm-q'), list = host.querySelector('.pm-list');
    q.placeholder = mfT('pm.ph');
    const label = p => (p.code ? p.code + ' · ' : '') + p.title;
    const changed = () => { if (opts.onChange) opts.onChange(SEL.slice()); };

    function drawChips() {
      chips.innerHTML = SEL.map(id => {
        const p = ALL.find(x => x.id === id);
        return p ? `<span class="pm-chip" data-id="${id}">${escapeHtml(label(p))}<button type="button" aria-label="×">×</button></span>` : '';
      }).join('');
    }
    function drawList() {
      const s = q.value.trim().toLowerCase();
      const rows = ALL.filter(p => !SEL.includes(p.id) && (!s || label(p).toLowerCase().includes(s))).slice(0, 60);
      list.innerHTML = rows.length
        ? rows.map(p => `<li data-id="${p.id}">${escapeHtml(label(p))}</li>`).join('')
        : `<li class="pm-none">${escapeHtml(mfT('pm.none'))}</li>`;
      list.hidden = false;
    }
    chips.addEventListener('click', e => {
      const b = e.target.closest('button'); if (!b) return;
      const id = +b.parentElement.dataset.id;
      SEL = SEL.filter(x => x !== id); drawChips(); changed();
    });
    q.addEventListener('focus', drawList);
    q.addEventListener('input', drawList);
    list.addEventListener('mousedown', e => {
      const li = e.target.closest('li[data-id]'); if (!li) return;
      e.preventDefault();
      SEL.push(+li.dataset.id); q.value = ''; drawChips(); drawList(); changed();
    });
    q.addEventListener('blur', () => setTimeout(() => { list.hidden = true; }, 120));
    q.addEventListener('keydown', e => {
      if (e.key === 'Backspace' && !q.value && SEL.length) { SEL.pop(); drawChips(); changed(); }
      if (e.key === 'Enter') { e.preventDefault(); const li = list.querySelector('li[data-id]'); if (li) { SEL.push(+li.dataset.id); q.value = ''; drawChips(); drawList(); changed(); } }
    });
    loadProjects().then(rows => { ALL = rows; drawChips(); if (!list.hidden || document.activeElement === q) drawList(); });
    return {
      get: () => SEL.slice(),
      set: ids => { SEL = (ids || []).map(Number); drawChips(); },
      clear: () => { SEL = []; drawChips(); },
    };
  };
})();
