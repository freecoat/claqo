/* Claqo — shell.js (α.172.396)
   Guscio dell'interfaccia: ordine del menu, menu utente (aspetto, lingua,
   account), barra in alto che non va mai a capo. La mappa delle pagine arriva
   dal server (app/services/navigation.py) in window.MF_NAV. */
(function () {
  'use strict';
  const T = k => (typeof mfT === 'function' ? mfT(k) : k);
  const store = {
    get(k) { try { return JSON.parse(localStorage.getItem(k) || 'null'); } catch (_) { return null; } },
    set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch (_) {} },
  };

  // ── Menu laterale: ordine scelto dall'utente (si trascina una voce) ──
  const ORDER_KEY = 'mf_nav_areas';
  function applyNavOrder() {
    const nav = document.querySelector('.sidebar-nav');
    const order = store.get(ORDER_KEY);
    if (!nav || !Array.isArray(order)) return;
    const rank = el => { const i = order.indexOf(el.dataset.area); return i < 0 ? order.length : i; };
    nav.querySelectorAll('.nav-group').forEach(g => {
      [...g.querySelectorAll('[data-area]')].map((el, i) => ({ el, i }))
        .sort((a, b) => rank(a.el) - rank(b.el) || a.i - b.i).forEach(x => g.appendChild(x.el));
    });
  }
  function initNavDrag() {
    const nav = document.querySelector('.sidebar-nav');
    if (!nav) return;
    let src = null;
    const clear = () => nav.querySelectorAll('.drop-before,.drop-after').forEach(e => e.classList.remove('drop-before', 'drop-after'));
    const spot = e => {
      const over = e.target.closest('[data-area]');
      if (!over || !src || over === src || over.parentNode !== src.parentNode) return null;   // solo nella sua categoria
      const r = over.getBoundingClientRect();
      return { over, after: e.clientY > r.top + r.height / 2 };
    };
    nav.addEventListener('dragstart', e => {
      src = e.target.closest('[data-area]');
      if (!src) return;
      e.dataTransfer.effectAllowed = 'move';
      src.classList.add('nav-drag-src');
    });
    nav.addEventListener('dragover', e => {
      if (!src) return;
      e.preventDefault();
      clear();
      const s = spot(e);
      if (s) s.over.classList.add(s.after ? 'drop-after' : 'drop-before');
    });
    nav.addEventListener('drop', e => {
      if (!src) return;
      e.preventDefault();
      const s = spot(e);
      if (!s) return;
      s.over[s.after ? 'after' : 'before'](src);
      store.set(ORDER_KEY, [...nav.querySelectorAll('[data-area]')].map(x => x.dataset.area));
    });
    nav.addEventListener('dragend', () => { clear(); if (src) src.classList.remove('nav-drag-src'); src = null; });
  }
  window.mfResetNavOrder = function () { localStorage.removeItem(ORDER_KEY); location.reload(); };

  // ── Indice delle impostazioni: filtro per nome o sinonimo ──
  function initSettingsIndex() {
    const box = document.querySelector('.set-index'), input = document.getElementById('set-find');
    if (!box || !input) return;
    if (mfIsMobile()) {      // su telefono l'indice si apre a richiesta e si chiude dopo la scelta
      box.open = false;
      box.addEventListener('click', e => { if (e.target.closest('.set-link')) box.open = false; });
    }
    const links = [...box.querySelectorAll('.set-link')];
    const norm = s => s.normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
    input.addEventListener('input', () => {
      const words = norm(input.value).split(/\s+/).filter(Boolean);
      links.forEach(a => { a.hidden = !words.every(w => norm(a.textContent + ' ' + a.dataset.words).includes(w)); });
      box.querySelectorAll('.set-group').forEach(g => { g.hidden = !g.querySelector('.set-link:not([hidden])'); if (words.length) g.open = true; });
      box.querySelector('.set-none').hidden = links.some(a => !a.hidden);
    });
    input.addEventListener('keydown', e => {
      if (e.key === 'Enter') { const a = links.find(x => !x.hidden); if (a && input.value.trim()) a.click(); }
      if (e.key === 'Escape') { input.value = ''; input.dispatchEvent(new Event('input')); }
    });
    const on = box.querySelector('.set-link.active');
    if (on && !mfIsMobile()) box.scrollTop = Math.max(0, on.offsetTop - box.clientHeight / 2);
  }

  // ── Popover generico: un clic apre, fuori o Esc chiude ──
  function popover(btn, pop, onOpen) {
    if (!btn || !pop) return;
    const set = open => { pop.hidden = !open; btn.setAttribute('aria-expanded', String(open)); };
    btn.addEventListener('click', e => {
      e.stopPropagation();
      const open = pop.hidden;
      document.dispatchEvent(new CustomEvent('mf:close-popovers'));
      if (open && onOpen) onOpen();
      set(open);
    });
    document.addEventListener('mf:close-popovers', () => set(false));
    document.addEventListener('click', e => { if (!pop.hidden && !pop.contains(e.target)) set(false); });
    document.addEventListener('keydown', e => {
      if (e.key === 'Escape' && !pop.hidden) { set(false); btn.focus(); }
    });
  }

  // ── Menu utente ──
  function chip(label, active, onClick, title) {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'um-chip' + (active ? ' active' : '');
    b.setAttribute('aria-pressed', String(!!active));
    b.textContent = label;
    if (title) b.title = title;
    b.addEventListener('click', e => { e.stopPropagation(); onClick(); renderUserMenu(); });
    return b;
  }
  function renderUserMenu() {
    const themes = document.getElementById('um-themes');
    if (!themes) return;
    const cur = localStorage.getItem('mf_theme') || 'indigo';
    themes.replaceChildren(...MF_THEMES.map(id => {
      const m = MF_THEME_META[id];
      const b = chip('', id === cur, () => setTheme(id), m.name);
      b.className = 'um-swatch' + (id === cur ? ' active' : '');
      b.setAttribute('aria-label', m.name);
      b.style.background = `linear-gradient(135deg, ${m.sw[0]} 50%, ${m.sw[2]} 50%)`;
      return b;
    }));
    const scale = parseFloat(localStorage.getItem('mf_font_scale') || '1');
    document.getElementById('um-zoom').replaceChildren(
      ...MF_FONT_SCALES.map(s => chip(Math.round(s * 100) + '%', Math.abs(scale - s) < 0.001, () => setFontScale(s))));
    document.getElementById('um-langs').replaceChildren(
      ...MF_LANGS.map(l => chip(l.toUpperCase(), l === mfCurrentLang(), () => mfSetLang(l), MF_LANG_META[l].name)));
    document.getElementById('um-mobile').replaceChildren(
      ...['auto', 'on', 'off'].map(p => chip(T('mob.pref.' + p), p === mfMobilePref(), () => mfSetMobilePref(p))));
  }

  // ── Barra in alto: le azioni che non entrano vanno nel menu "Altro" ──
  // I pulsanti vengono spostati, non copiati: id e gestori restano validi.
  function initTopbarFit() {
    const bar = document.querySelector('.topbar');
    const box = document.getElementById('page-actions');
    const more = document.getElementById('page-actions-more');
    if (!bar || !box || !more) return;
    const btn = more.querySelector('button'), pop = more.querySelector('.mf-pop');
    popover(btn, pop);
    pop.addEventListener('click', e => {
      if (e.target.closest('button, a')) document.dispatchEvent(new CustomEvent('mf:close-popovers'));
    });
    const marks = new Map();    // elemento → segnaposto nella barra
    const overflowing = () => box.scrollWidth > box.clientWidth + 1;
    function fit() {
      marks.forEach((mark, el) => mark.replaceWith(el));
      marks.clear();
      more.hidden = true;
      if (mfIsMobile() || !overflowing()) return;
      more.hidden = false;
      // prima le azioni secondarie, dall'ultima; quella principale resta
      const list = [...box.children].filter(el => el.matches('.btn') && el.offsetParent !== null);
      const queue = [...list.filter(el => !el.matches('.btn-primary')).reverse(),
                     ...list.filter(el => el.matches('.btn-primary')).reverse().slice(0, -1)];
      for (const el of queue) {
        if (!overflowing()) break;
        const mark = document.createComment('azione');
        el.replaceWith(mark);
        marks.set(el, mark);
        pop.prepend(el);
      }
      if (!marks.size) more.hidden = true;
    }
    let t = null;
    const later = () => { cancelAnimationFrame(t); t = requestAnimationFrame(fit); };
    new ResizeObserver(later).observe(bar);
    // pulsanti mostrati o nascosti dalla pagina dopo il caricamento
    let busy = false;
    new MutationObserver(() => {
      if (busy) return;
      busy = true;
      requestAnimationFrame(() => { fit(); requestAnimationFrame(() => { busy = false; }); });
    }).observe(box, { childList: true, subtree: true, attributes: true, attributeFilter: ['style', 'hidden'] });
    if (document.fonts && document.fonts.ready) document.fonts.ready.then(later);
    fit();
  }

  // ── Pagine aperte di recente (mostrate da Ctrl+K a casella vuota) ──
  const RECENT_KEY = 'mf_recent';
  function trackRecent() {
    if (!/^\/(projects|jobs|clients|physical-assets)\/\d+/.test(location.pathname)) return;
    const title = document.title.replace(/\s*[—·]\s*Claqo\s*$/, '').trim();
    const list = (store.get(RECENT_KEY) || []).filter(r => r.url !== location.pathname);
    store.set(RECENT_KEY, [{ title, url: location.pathname }, ...list].slice(0, 5));
  }
  window.mfRecentPages = () => store.get(RECENT_KEY) || [];

  /** Pagine del menu che corrispondono al testo (nome, area o sinonimi). */
  window.mfFindPages = function (q) {
    const norm = s => (s || '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
    const words = norm(q).split(/\s+/).filter(Boolean);
    if (!words.length) return [];
    const out = [];
    for (const a of (window.MF_NAV || [])) {
      const area = T(a.key);
      for (const p of a.pages) {
        const title = T(p.key), name = norm(title), all = `${name} ${norm(p.label)} ${norm(area)} ${norm(p.words)}`;
        if (!words.every(w => all.includes(w))) continue;
        out.push({ title, sub: a.pages.length > 1 ? area : '', url: p.href, icon: p.icon,
                   score: name.startsWith(words[0]) ? 0 : name.includes(words[0]) ? 1 : 2 });
      }
    }
    return out.sort((x, y) => x.score - y.score).slice(0, 6);
  };

  // all'uscita: alcune pagine scrivono il titolo dopo aver caricato i dati
  window.addEventListener('pagehide', trackRecent);
  applyNavOrder();
  document.addEventListener('DOMContentLoaded', () => {
    initNavDrag();
    popover(document.getElementById('user-menu-btn'), document.getElementById('user-menu'), renderUserMenu);
    initTopbarFit();
    initSettingsIndex();
    const tab = document.querySelector('.area-tabs .active');
    if (tab) tab.scrollIntoView({ block: 'nearest', inline: 'center' });
  });
})();

/* menu di comandi secondari (.mf-menu): si chiude scegliendo, cliccando fuori o con Esc */
document.addEventListener('click', e => {
  document.querySelectorAll('.mf-menu[open]').forEach(m => {
    if (!m.contains(e.target) || e.target.closest('.mf-menu > div > :is(a, button)')) m.open = false;
  });
});
document.addEventListener('keydown', e => {
  if (e.key !== 'Escape') return;
  document.querySelectorAll('.mf-menu[open]').forEach(m => { m.open = false; m.querySelector('summary').focus(); });
});

/* menu dentro una tabella: la tabella taglierebbe il riquadro, quindi si posiziona sulla finestra */
document.addEventListener('toggle', e => {
  const m = e.target;
  if (!m.matches || !m.matches('.mf-menu.is-row[open]')) return;
  const box = m.querySelector(':scope > div'), at = m.getBoundingClientRect();
  Object.assign(box.style, { position: 'fixed', left: 'auto', bottom: 'auto', right: `${document.documentElement.clientWidth - at.right}px`, top: `${at.bottom + 4}px` });
  if (box.getBoundingClientRect().left < 8) Object.assign(box.style, { left: '8px', right: 'auto' });
  const h = box.getBoundingClientRect().height;
  if (at.bottom + 4 + h > window.innerHeight) box.style.top = `${Math.max(8, at.top - h - 4)}px`;
}, true);
document.addEventListener('scroll', () => document.querySelectorAll('.mf-menu.is-row[open]').forEach(m => { m.open = false; }), true);

/* «Altri filtri» chiuso dice quanti filtri ha attivi */
function mfMoreCount() {
  document.querySelectorAll('.mf-more').forEach(d => {
    const n = [...d.querySelectorAll('input[type=hidden], input[type=date], input[type=time], input[type=text]:not(.fa-input):not(.mf-ac-input), select, input[type=checkbox]')]
      .filter(i => i.type === 'checkbox' ? i.checked : i.id && i.value).length;
    const s = d.querySelector('summary');
    if (n) s.dataset.n = n; else delete s.dataset.n;
  });
}
if (document.querySelector('.mf-more')) {
  document.addEventListener('change', () => setTimeout(mfMoreCount, 0));
  document.addEventListener('click', () => setTimeout(mfMoreCount, 0));
  window.addEventListener('load', () => setTimeout(mfMoreCount, 800));
}
