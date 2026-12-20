/* Claqo — global.js
   Toast, modal helpers, API fetch wrapper, tema, riordino sidebar
*/

// ── Tema (preset CSS variables) ────────────────────────────────
const MF_THEMES = ['indigo', 'claqo', 'claqo-light', 'slate', 'forest', 'sand', 'paper', 'linen', 'sage', 'midnight', 'copper', 'plum', 'teal', 'mono', 'broadcast'];
const MF_FONTS = ['dmsans', 'inter', 'roboto', 'ibmplex', 'source', 'system'];

function applyTheme() {
  const theme = localStorage.getItem('mf_theme') || 'indigo';
  document.documentElement.classList.remove(...MF_THEMES.map(t => 'theme-' + t));
  document.documentElement.classList.add('theme-' + (MF_THEMES.includes(theme) ? theme : 'indigo'));
}
function setTheme(theme) {
  if (!MF_THEMES.includes(theme)) return;
  localStorage.setItem('mf_theme', theme);
  applyTheme();
  // v3.5.0-alpha.66.19: aggiorna popover topbar se montato
  if (typeof window._topbarThemeRender === 'function') window._topbarThemeRender();
}

// v3.5.0-alpha.66.19: topbar theme switcher — cycle + popover
const MF_THEME_META = {
  indigo:    { name:'Indigo',    sw:['#0f1117','#1f2436','#6272f5','#e8ecf5'] },
  claqo:     { name:'Claqo Dark', sw:['#14110f','#2a2320','#D85A30','#FAECE7'] },
  'claqo-light': { name:'Claqo Light', sw:['#FAECE7','#ead0c3','#D85A30','#1A1A1A'] },
  slate:     { name:'Slate',     sw:['#11141a','#232730','#5b8def','#e6e9ef'] },
  forest:    { name:'Forest',    sw:['#0c1410','#1a261f','#4ade80','#e7f0e9'] },
  sand:      { name:'Sand',      sw:['#f5f1e8','#e1dac5','#a0522d','#2b2620'] },
  paper:     { name:'Paper',     sw:['#fafafa','#e7e7ea','#475569','#1d1d1f'] },
  linen:     { name:'Linen',     sw:['#faf6f1','#e7ddd0','#c2410c','#2a221b'] },
  sage:      { name:'Sage',      sw:['#f0f3ee','#d9e0d2','#15803d','#1c2a1c'] },
  midnight:  { name:'Midnight',  sw:['#0a0d1a','#161c39','#818cf8','#e4e9f5'] },
  copper:    { name:'Copper',    sw:['#1a1310','#2d201d','#ea8a5b','#f0e4dc'] },
  plum:      { name:'Plum',      sw:['#14101a','#271f33','#c084fc','#ede5f5'] },
  teal:      { name:'Teal',      sw:['#0a1418','#182b32','#2dd4bf','#e1f0f0'] },
  mono:      { name:'Mono',      sw:['#0d0d0d','#1f1f1f','#d4d4d4','#f0f0f0'] },
  broadcast: { name:'Broadcast', sw:['#1c1c1f','#2a2a30','#00d4ff','#e8eaed'] },
};
function topbarThemeCycle() {
  const current = localStorage.getItem('mf_theme') || 'indigo';
  const idx = MF_THEMES.indexOf(current);
  const next = MF_THEMES[(idx + 1) % MF_THEMES.length];
  setTheme(next);
  if (typeof toast === 'function') toast('Tema: ' + (MF_THEME_META[next]?.name || next), 'success');
}

// v3.5.0-alpha.121 (F4) — Palette tema sticky toggle.
// Pre-fix: popover apriva su hover e si chiudeva su mouseleave (CSS :hover).
// Ora: click apre/chiude esplicitamente; click outside chiude; selezione
// tema da una cella chiude pure (la cella attiva setTheme + close).
function topbarThemeToggleOpen(ev) {
  if (ev) ev.stopPropagation();
  const wrap = document.getElementById('topbar-theme-wrap');
  if (!wrap) return;
  const wasOpen = wrap.classList.contains('is-open');
  // Chiudi altri popover sticky se presenti (estendibile in futuro)
  document.querySelectorAll('.topbar-theme-wrap.is-open').forEach(w => w.classList.remove('is-open'));
  if (!wasOpen) {
    wrap.classList.add('is-open');
    _topbarThemeRender();
    // Click outside chiude (handler one-shot)
    setTimeout(() => {
      const off = (e) => {
        if (!wrap.contains(e.target)) {
          wrap.classList.remove('is-open');
          document.removeEventListener('click', off);
        }
      };
      document.addEventListener('click', off);
    }, 0);
  }
}
window.topbarThemeToggleOpen = topbarThemeToggleOpen;
function _topbarThemeRender() {
  const pop = document.getElementById('topbar-theme-pop');
  if (!pop) return;
  const current = localStorage.getItem('mf_theme') || 'indigo';
  while (pop.firstChild) pop.removeChild(pop.firstChild);
  for (const id of MF_THEMES) {
    const meta = MF_THEME_META[id]; if (!meta) continue;
    const cell = document.createElement('button');
    cell.type = 'button';
    cell.className = 'tt-cell' + (id === current ? ' active' : '');
    cell.title = meta.name;
    cell.setAttribute('data-theme-id', id);
    // v3.5.0-alpha.121 (F4) — selezione tema chiude popover sticky
    cell.addEventListener('click', () => {
      setTheme(id);
      const wrap = document.getElementById('topbar-theme-wrap');
      if (wrap) wrap.classList.remove('is-open');
    });
    const swwrap = document.createElement('div');
    swwrap.className = 'tt-sw';
    for (const c of meta.sw) {
      const s = document.createElement('div');
      s.style.background = c;
      swwrap.appendChild(s);
    }
    const lbl = document.createElement('div');
    lbl.className = 'tt-lbl';
    lbl.textContent = meta.name;
    cell.appendChild(swwrap);
    cell.appendChild(lbl);
    pop.appendChild(cell);
  }
}
window._topbarThemeRender = _topbarThemeRender;
document.addEventListener('DOMContentLoaded', () => {
  _topbarThemeRender();
  // Click outside chiude (gestito da CSS via :focus-within, ma fallback JS)
});

// ── v3.5.0-alpha.172.97 — Font scale (visual zoom) ───────────
// Scala globale UI via body { zoom: var(--font-scale) }. 6 step da 100% a 150%.
// Persistenza in localStorage `mf_font_scale`. Inizializzato al boot.
const MF_FONT_SCALES = [
  { v: 1.0, lbl: '100% (default)' },
  { v: 1.1, lbl: '110%' },
  { v: 1.2, lbl: '120%' },
  { v: 1.3, lbl: '130%' },
  { v: 1.4, lbl: '140%' },
  { v: 1.5, lbl: '150%' },
];

function applyFontScale() {
  const raw = parseFloat(localStorage.getItem('mf_font_scale') || '1');
  const scale = (Number.isFinite(raw) && raw >= 1.0 && raw <= 1.5) ? raw : 1.0;
  document.documentElement.style.setProperty('--font-scale', String(scale));
}
function setFontScale(v) {
  const n = parseFloat(v);
  if (!Number.isFinite(n) || n < 1.0 || n > 1.5) return;
  localStorage.setItem('mf_font_scale', String(n));
  applyFontScale();
  _topbarZoomRender();
  if (typeof toast === 'function') toast('Visualizzazione: ' + Math.round(n * 100) + '%', 'success');
}
// Applica subito (prima del DOMContentLoaded) per evitare FOUC.
applyFontScale();

// α.172.387 — grandezza del menu laterale: md (normale) | lg | xl.
function mfNavSize() {
  const v = localStorage.getItem('mf_nav_size');
  return (v === 'lg' || v === 'xl') ? v : 'md';
}
function setNavSize(v) {
  if (!['md', 'lg', 'xl'].includes(v)) return;
  if (v === 'md') localStorage.removeItem('mf_nav_size'); else localStorage.setItem('mf_nav_size', v);
  document.documentElement.classList.remove('nav-lg', 'nav-xl');
  if (v !== 'md') document.documentElement.classList.add('nav-' + v);
  if (window.mfHideNavFlyout) window.mfHideNavFlyout();
}
window.setNavSize = setNavSize;
window.mfNavSize = mfNavSize;
window.setFontScale = setFontScale;

function topbarZoomToggleOpen(ev) {
  if (ev) ev.stopPropagation();
  const wrap = document.getElementById('topbar-zoom-wrap');
  if (!wrap) return;
  const wasOpen = wrap.classList.contains('is-open');
  document.querySelectorAll('.topbar-zoom-wrap.is-open').forEach(w => w.classList.remove('is-open'));
  if (!wasOpen) {
    wrap.classList.add('is-open');
    _topbarZoomRender();
    setTimeout(() => {
      const off = (e) => {
        if (!wrap.contains(e.target)) {
          wrap.classList.remove('is-open');
          document.removeEventListener('click', off);
        }
      };
      document.addEventListener('click', off);
    }, 0);
  }
}
window.topbarZoomToggleOpen = topbarZoomToggleOpen;

function _topbarZoomRender() {
  const pop = document.getElementById('topbar-zoom-pop');
  if (!pop) return;
  const cur = parseFloat(localStorage.getItem('mf_font_scale') || '1');
  while (pop.firstChild) pop.removeChild(pop.firstChild);
  for (const o of MF_FONT_SCALES) {
    const cell = document.createElement('button');
    cell.type = 'button';
    cell.className = 'tz-cell' + (Math.abs(cur - o.v) < 0.001 ? ' active' : '');
    cell.title = o.lbl;
    cell.setAttribute('data-zoom', String(o.v));
    cell.addEventListener('click', () => {
      setFontScale(o.v);
      const wrap = document.getElementById('topbar-zoom-wrap');
      if (wrap) wrap.classList.remove('is-open');
    });
    const icon = document.createElement('span');
    icon.className = 'tz-icon';
    icon.textContent = o.v === 1.0 ? '🔍' : (o.v <= 1.2 ? 'A' : 'A+');
    const lbl = document.createElement('span');
    lbl.className = 'tz-lbl';
    lbl.textContent = o.lbl;
    cell.appendChild(icon);
    cell.appendChild(lbl);
    pop.appendChild(cell);
  }
  // v3.5.0-alpha.172.316 — interruttore modalità mobile: auto → sempre → mai
  const mob = document.createElement('button');
  mob.type = 'button';
  mob.className = 'tz-cell tz-mobile' + (mfIsMobile() ? ' active' : '');
  const mi = document.createElement('span');
  mi.className = 'tz-icon';
  mi.textContent = '📱';
  const ml = document.createElement('span');
  ml.className = 'tz-lbl';
  const tr = k => (typeof mfT === 'function' ? mfT(k) : k);
  ml.textContent = `${tr('mob.mode')}: ${tr('mob.pref.' + mfMobilePref())}`;
  mob.appendChild(mi);
  mob.appendChild(ml);
  mob.addEventListener('click', (e) => {
    e.stopPropagation();
    const next = { auto: 'on', on: 'off', off: 'auto' }[mfMobilePref()];
    mfSetMobilePref(next);
    toast(`${tr('mob.mode')}: ${tr('mob.pref.' + next)}`, 'info');
    _topbarZoomRender();
  });
  pop.appendChild(mob);
}
window._topbarZoomRender = _topbarZoomRender;

// ── v3.5.0-alpha.172.316 — Modalità mobile (porting Frame MAM, fase 4) ──
// Classe .mf-mob su <html>: automatica sotto 820 px, oppure forzata dal
// popover 🔍 (sempre / mai). Barra in basso, finestre a tutto schermo,
// comandi più grandi (CSS in main.css). Prima del paint la applica lo script
// inline in base.html, qui si gestiscono preferenza e ridimensionamento.
const MF_MOBILE_BREAKPOINT = 820;
function mfMobilePref() {
  try { const v = localStorage.getItem('mf_mobile'); return ['on', 'off'].includes(v) ? v : 'auto'; } catch (_) { return 'auto'; }
}
function mfIsMobile() { return document.documentElement.classList.contains('mf-mob'); }
function mfApplyMobile() {
  const p = mfMobilePref();
  const on = p === 'on' || (p === 'auto' && window.innerWidth <= MF_MOBILE_BREAKPOINT);
  const was = mfIsMobile();
  document.documentElement.classList.toggle('mf-mob', on);
  if (was && !on && typeof mfCloseSidebarMobile === 'function') mfCloseSidebarMobile();
}
function mfSetMobilePref(v) {
  try { if (v === 'auto') localStorage.removeItem('mf_mobile'); else localStorage.setItem('mf_mobile', v); } catch (_) {}
  mfApplyMobile();
}
window.mfIsMobile = mfIsMobile;
window.mfSetMobilePref = mfSetMobilePref;
let _mfMobT = null;
window.addEventListener('resize', () => { clearTimeout(_mfMobT); _mfMobT = setTimeout(mfApplyMobile, 150); });
document.addEventListener('DOMContentLoaded', mfApplyMobile);
document.addEventListener('DOMContentLoaded', () => { _topbarZoomRender(); });

// v3.4.32.1: variante font opzionale (default = dmsans)
function applyFont() {
  const f = localStorage.getItem('mf_font') || 'dmsans';
  document.documentElement.classList.remove(...MF_FONTS.map(x => 'font-' + x));
  document.documentElement.classList.add('font-' + (MF_FONTS.includes(f) ? f : 'dmsans'));
}
function setFont(font) {
  if (!MF_FONTS.includes(font)) return;
  localStorage.setItem('mf_font', font);
  applyFont();
}

// ── Riordino sidebar (drag-drop, salvato in localStorage) ──────
// Due livelli indipendenti, persistiti in chiavi distinte:
//
// - `mf_sidebar_section_order` (v3.5.0-alpha.5): lista ordinata di nomi
//   sezione (es. ["Operativo","Anagrafica","Amministrazione",…]). Riordina
//   i `.nav-section` dentro `.sidebar-nav`. Sezioni nuove non in lista
//   restano in coda nell'ordine sorgente di base.html.
//
// - `mf_sidebar_order` (v3.4.28): mappa {sectionName: [navId, navId, …]}.
//   Riordina le voci DENTRO ciascuna sezione. Il vecchio formato array
//   piatto viene ignorato (utente vede default e può ripersonalizzare).
// Chiave stabile di una sezione: l'attributo data-i18n del titolo (non cambia
// con la lingua); in mancanza, il testo. I salvataggi vecchi usano il testo
// italiano: vengono ancora riconosciuti (vedi _mfNavLookup).
function mfNavSectionKey(sec) {
  const l = sec && sec.querySelector('.nav-section-label');
  if (!l) return null;
  // α.172.386: la chiave sta in data-sec (il testo è in uno span interno)
  return l.dataset.sec || l.dataset.i18n || l.textContent.trim();
}
function _mfNavLookup(map, sec) {
  const l = sec.querySelector('.nav-section-label');
  if (!l || !map) return null;
  return map[l.dataset.sec] || map[l.dataset.i18n] || map[l.textContent.trim()] || null;
}

function applySidebarOrder() {
  const sidebar = document.querySelector('.sidebar-nav');
  if (!sidebar) return;

  // 1) Riordino sezioni
  let secOrder;
  try { secOrder = JSON.parse(localStorage.getItem('mf_sidebar_section_order') || 'null'); }
  catch (e) { secOrder = null; }
  if (Array.isArray(secOrder) && secOrder.length) {
    const sections = [...sidebar.querySelectorAll('.nav-section')];
    const rank = sec => {
      const l = sec.querySelector('.nav-section-label');
      if (!l) return -1;
      let i = secOrder.indexOf(l.dataset.sec || l.dataset.i18n);
      if (i < 0) i = secOrder.indexOf(l.textContent.trim());
      return i;
    };
    // ordinate quelle salvate; le altre (nuove) in coda nell'ordine di base.html
    const known = sections.filter(s => rank(s) >= 0).sort((a, b) => rank(a) - rank(b));
    const rest = sections.filter(s => rank(s) < 0);
    [...known, ...rest].forEach(sec => sidebar.appendChild(sec));
  }

  // 2) Voci: ogni sezione elenca i suoi id. Dalla α.172.366 una voce può
  //    essere spostata in un'altra sezione (trascinamento nella barra).
  let saved;
  try { saved = JSON.parse(localStorage.getItem('mf_sidebar_order') || 'null'); }
  catch (e) { saved = null; }
  if (!saved || Array.isArray(saved) || typeof saved !== 'object') return;

  const allItems = {};
  sidebar.querySelectorAll('.nav-item[data-nav-id]').forEach(it => { allItems[it.dataset.navId] = it; });
  for (const sec of sidebar.querySelectorAll('.nav-section')) {
    const order = _mfNavLookup(saved, sec);
    if (!Array.isArray(order) || !order.length) continue;
    const own = [...sec.querySelectorAll('.nav-item[data-nav-id]')];
    const listed = order.map(id => allItems[id]).filter(Boolean);
    // le voci della sezione non elencate (nuove) restano in coda
    const extra = own.filter(it => !order.includes(it.dataset.navId));
    [...listed, ...extra].forEach(it => sec.appendChild(it));
  }
}

function mfPersistSidebarFromDom() {
  const sidebar = document.querySelector('.sidebar-nav');
  if (!sidebar) return;
  const secs = [...sidebar.querySelectorAll('.nav-section')].filter(s => s.querySelector('.nav-section-label'));
  const map = {};
  secs.forEach(sec => {
    map[mfNavSectionKey(sec)] = [...sec.querySelectorAll('.nav-item[data-nav-id]')].map(it => it.dataset.navId);
  });
  localStorage.setItem('mf_sidebar_order', JSON.stringify(map));
  localStorage.setItem('mf_sidebar_section_order', JSON.stringify(secs.map(mfNavSectionKey)));
}

// v3.5.0-alpha.172.366 — riordino diretto nella barra laterale per
// trascinamento: voci (anche tra sezioni) e sezioni intere (dal titolo).
// Solo mouse/penna; parte dopo 6px di movimento, così un clic resta un clic.
// α.172.367 — l'elemento resta fermo durante il trascinamento: una linea
// colorata indica il punto di inserimento fra due elementi; si sposta al rilascio.
function _mfInitSidebarDrag() {
  const nav = document.querySelector('.sidebar-nav');
  if (!nav) return;
  nav.addEventListener('dragstart', e => { if (e.target.closest && e.target.closest('.nav-item')) e.preventDefault(); });
  let st = null;   // {el, kind, x, y, active, target:{ref, where}}
  let line = null;

  const sectionsNow = () => [...nav.querySelectorAll('.nav-section')].filter(s => s.querySelector('.nav-section-label'));
  const visible = el => el.offsetParent !== null;

  function showLine(y) {
    if (!line) {
      line = document.createElement('div');
      line.className = 'nav-drop-line';
      document.body.appendChild(line);
    }
    const r = nav.getBoundingClientRect();
    line.style.left = (r.left + 8) + 'px';
    line.style.width = (r.width - 16) + 'px';
    line.style.top = (Math.round(y) - 1) + 'px';
    line.style.display = 'block';
  }
  function hideLine() { if (line) line.style.display = 'none'; }

  // Punti di inserimento possibili: {y, ref, where}. Si sceglie il più vicino al puntatore.
  function slots() {
    const out = [];
    if (st.kind === 'section') {
      const secs = sectionsNow().filter(visible);
      secs.forEach(sec => out.push({ y: sec.getBoundingClientRect().top - 2, ref: sec, where: 'before' }));
      const last = secs[secs.length - 1];
      if (last) out.push({ y: last.getBoundingClientRect().bottom + 2, ref: last, where: 'after' });
      return out;
    }
    for (const sec of sectionsNow()) {
      if (!visible(sec) || sec.classList.contains('nav-closed')) continue;
      const items = [...sec.querySelectorAll('.nav-item[data-nav-id]')].filter(visible);
      const label = sec.querySelector('.nav-section-label');
      if (!items.length) {   // sezione vuota: si inserisce sotto il titolo
        out.push({ y: label.getBoundingClientRect().bottom + 2, ref: label, where: 'after' });
        continue;
      }
      items.forEach((it, i) => {
        const b = it.getBoundingClientRect();
        // fra due voci la linea sta a metà dello spazio che le separa
        const prev = i ? items[i - 1].getBoundingClientRect().bottom : b.top;
        out.push({ y: (prev + b.top) / 2, ref: it, where: 'before' });
      });
      const lb = items[items.length - 1];
      out.push({ y: lb.getBoundingClientRect().bottom, ref: lb, where: 'after' });
    }
    return out;
  }

  function isNoop(t) {
    if (!t) return true;
    if (t.ref === st.el) return true;
    if (t.where === 'before' && t.ref.previousElementSibling === st.el) return true;
    if (t.where === 'after' && t.ref.nextElementSibling === st.el) return true;
    return false;
  }

  function onMove(e) {
    if (!st) return;
    if (!st.active) {
      if (Math.abs(e.clientX - st.x) + Math.abs(e.clientY - st.y) < 6) return;
      st.active = true;
      st.el.classList.add('nav-drag-src');
      document.body.classList.add('nav-dragging');
    }
    e.preventDefault();
    const y = e.clientY;
    // scorrimento automatico vicino ai bordi della barra
    const r = nav.getBoundingClientRect();
    if (y < r.top + 30) nav.scrollTop -= 8; else if (y > r.bottom - 30) nav.scrollTop += 8;

    // voce sopra il titolo di una sezione chiusa: la sezione si apre
    if (st.kind === 'item') {
      for (const sec of sectionsNow()) {
        if (!sec.classList.contains('nav-closed')) continue;
        const label = sec.querySelector('.nav-section-label');
        const b = label.getBoundingClientRect();
        if (y >= b.top && y <= b.bottom) { label.click(); break; }
      }
    }
    let best = null;
    for (const s of slots()) if (!best || Math.abs(s.y - y) < Math.abs(best.y - y)) best = s;
    st.target = best;
    if (best && !isNoop(best)) showLine(best.y); else hideLine();
  }

  function onUp() {
    document.removeEventListener('pointermove', onMove);
    document.removeEventListener('pointerup', onUp);
    hideLine();
    if (!st) return;
    const was = st;
    st = null;
    if (!was.active) return;
    was.el.classList.remove('nav-drag-src');
    document.body.classList.remove('nav-dragging');
    // il clic che segue il rilascio non deve aprire la pagina né chiudere la sezione
    const stop = ev => { ev.preventDefault(); ev.stopPropagation(); };
    window.addEventListener('click', stop, { capture: true, once: true });
    setTimeout(() => window.removeEventListener('click', stop, { capture: true }), 0);
    const t = was.target;
    if (!t || t.ref === was.el) return;
    if (t.where === 'before') t.ref.before(was.el); else t.ref.after(was.el);
    mfPersistSidebarFromDom();
  }

  nav.addEventListener('pointerdown', e => {
    if (e.button !== 0 || e.pointerType === 'touch') return;
    const item = e.target.closest('.nav-item[data-nav-id]');
    const label = !item && e.target.closest('.nav-section-label');
    const sec = label && label.closest('.nav-section');
    if (!item && !sec) return;
    st = { el: item || sec, kind: item ? 'item' : 'section', x: e.clientX, y: e.clientY, active: false, target: null };
    document.addEventListener('pointermove', onMove);
    document.addEventListener('pointerup', onUp);
  });
}

// Applica subito (prima del rendering completo) per evitare flash di stile
applyTheme();
applyFont();
document.addEventListener('DOMContentLoaded', applySidebarOrder);

// v3.5.0-alpha.172.359 — la barra laterale mantiene la posizione di scorrimento
// tra una pagina e l'altra (prima ogni clic la riportava in cima). Se la voce
// attiva resta fuori vista, viene portata al centro.
function _mfSaveSidebarScroll() {
  const nav = document.querySelector('.sidebar-nav');
  if (nav) { try { sessionStorage.setItem('mf_sidebar_scroll', String(nav.scrollTop)); } catch (_) {} }
}
function _mfRestoreSidebarScroll() {
  const nav = document.querySelector('.sidebar-nav');
  if (!nav) return;
  let y = null;
  try { y = sessionStorage.getItem('mf_sidebar_scroll'); } catch (_) {}
  if (y !== null) nav.scrollTop = parseInt(y, 10) || 0;
  const act = nav.querySelector('.nav-item.active');
  if (act) {
    const n = nav.getBoundingClientRect(), a = act.getBoundingClientRect();
    if (a.top < n.top || a.bottom > n.bottom) {
      nav.scrollTop += (a.top - n.top) - (nav.clientHeight - a.height) / 2;
    }
  }
  nav.addEventListener('click', e => { if (e.target.closest('a.nav-item')) _mfSaveSidebarScroll(); });
}
window.addEventListener('pagehide', _mfSaveSidebarScroll);

// v3.5.0-alpha.172.360 — sezioni del menu richiudibili.
// α.172.386: ogni sezione si apre e si chiude da sola (non chiude le altre) e
// la barra ricorda quali sono aperte; la sezione della pagina attuale è
// sempre aperta. Con la barra a icone il clic apre il pannello (_mfInitSidebarRail).
function _mfNavOpenSet() {
  try { const v = JSON.parse(localStorage.getItem('mf_nav_open') || '[]'); return new Set(Array.isArray(v) ? v : []); }
  catch (_) { return new Set(); }
}
function _mfInitSidebarSections() {
  const nav = document.querySelector('.sidebar-nav');
  if (!nav) return;
  const sections = [...nav.querySelectorAll('.nav-section')]
    .filter(sec => sec.querySelector('.nav-section-label') && sec.querySelector('.nav-item')
                   && !sec.classList.contains('nav-section--flat'));
  if (!sections.length) { nav.classList.add('nav-ready'); return; }
  const current = sections.find(sec => sec.querySelector('.nav-item.active'));
  const remembered = _mfNavOpenSet();
  const setOpen = (sec, open) => {
    sec.classList.toggle('nav-closed', !open);
    sec.querySelector('.nav-section-label').setAttribute('aria-expanded', open ? 'true' : 'false');
  };
  const persist = () => {
    try {
      localStorage.setItem('mf_nav_open', JSON.stringify(
        sections.filter(s => !s.classList.contains('nav-closed')).map(mfNavSectionKey)));
    } catch (_) {}
  };
  sections.forEach(sec => {
    const label = sec.querySelector('.nav-section-label');
    label.classList.add('nav-toggle');
    label.setAttribute('role', 'button');
    label.tabIndex = 0;
    setOpen(sec, sec === current || remembered.has(mfNavSectionKey(sec)) || (!current && sec === sections[0] && !remembered.size));
    const toggle = () => {
      const sb = document.getElementById('sidebar');
      if (sb && sb.classList.contains('collapsed') && !sb.classList.contains('open')) return;   // a icone: pannello
      setOpen(sec, sec.classList.contains('nav-closed'));
      persist();
    };
    label.addEventListener('click', toggle);
    label.addEventListener('keydown', e => {
      if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); toggle(); }
    });
  });
  nav.classList.add('nav-ready');   // da qui decidono le classi nav-closed (vedi main.css)
}
// dopo il riordino delle voci e prima del ripristino dello scorrimento
document.addEventListener('DOMContentLoaded', _mfInitSidebarSections);

// α.172.386 — barra a icone: un'icona per sezione; passandoci sopra, con un
// clic o con Invio si apre accanto un pannello con le voci della sezione.
function _mfInitSidebarRail() {
  const sb = document.getElementById('sidebar');
  const nav = sb && sb.querySelector('.sidebar-nav');
  if (!nav) return;
  let fly = null, openLabel = null, showT = null, hideT = null;
  const isRail = () => sb.classList.contains('collapsed') && !sb.classList.contains('open');
  function ensure() {
    if (fly) return fly;
    fly = document.createElement('div');
    fly.id = 'mf-nav-flyout';
    fly.setAttribute('role', 'menu');
    fly.addEventListener('mouseenter', () => { clearTimeout(hideT); });
    fly.addEventListener('mouseleave', () => scheduleHide());
    fly.addEventListener('keydown', e => {
      if (e.key === 'Escape') { const l = openLabel; hide(); if (l) l.focus(); }
    });
    document.body.appendChild(fly);
    return fly;
  }
  function hide() {
    clearTimeout(showT); clearTimeout(hideT);
    if (fly) fly.classList.remove('visible');
    if (openLabel) { openLabel.classList.remove('nav-flyout-open'); openLabel.setAttribute('aria-expanded', 'false'); }
    openLabel = null;
  }
  function scheduleHide() { clearTimeout(hideT); hideT = setTimeout(hide, 220); }
  function show(label, focusFirst) {
    const sec = label.closest('.nav-section');
    const items = [...sec.querySelectorAll(':scope > .nav-item')];
    if (!items.length) return;
    const f = ensure();
    const icon = label.querySelector('.nav-section-icon');
    const text = label.querySelector('.nav-section-text');
    f.innerHTML = '';
    const title = document.createElement('div');
    title.className = 'mf-flyout-title';
    if (icon) title.appendChild(icon.cloneNode(true));
    const tt = document.createElement('span');
    tt.textContent = text ? text.textContent.trim() : '';
    title.appendChild(tt);
    f.appendChild(title);
    items.forEach(it => {
      const c = it.cloneNode(true);
      c.setAttribute('role', 'menuitem');
      c.addEventListener('click', () => { try { _mfSaveSidebarScroll(); } catch (_) {} });
      f.appendChild(c);
    });
    if (openLabel && openLabel !== label) { openLabel.classList.remove('nav-flyout-open'); openLabel.setAttribute('aria-expanded', 'false'); }
    openLabel = label;
    label.classList.add('nav-flyout-open');
    label.setAttribute('aria-expanded', 'true');
    f.classList.add('visible');
    const r = label.getBoundingClientRect();
    const sr = sb.getBoundingClientRect();
    const h = f.offsetHeight;
    f.style.left = (sr.right + 6) + 'px';
    f.style.top = Math.max(8, Math.min(r.top - 6, window.innerHeight - h - 8)) + 'px';
    const tip = document.getElementById('mf-sidebar-tip');
    if (tip) tip.classList.remove('visible');
    if (focusFirst) { const a = f.querySelector('.nav-item'); if (a) a.focus(); }
  }
  nav.addEventListener('mouseover', e => {
    if (!isRail()) return;
    const label = e.target.closest('.nav-section-label');
    if (!label || label.closest('.nav-section--flat')) return;
    clearTimeout(hideT); clearTimeout(showT);
    if (openLabel === label) return;
    showT = setTimeout(() => show(label, false), openLabel ? 0 : 140);
  });
  nav.addEventListener('mouseout', e => {
    if (!isRail()) return;
    const label = e.target.closest('.nav-section-label');
    if (!label) return;
    const to = e.relatedTarget;
    if (to && (label.contains(to) || (fly && fly.contains(to)))) return;
    clearTimeout(showT);
    scheduleHide();
  });
  nav.addEventListener('click', e => {
    if (!isRail()) return;
    const label = e.target.closest('.nav-section-label');
    if (!label || label.closest('.nav-section--flat')) return;
    e.preventDefault();
    if (openLabel === label) hide(); else show(label, false);
  });
  nav.addEventListener('keydown', e => {
    if (!isRail()) return;
    const label = e.target.closest('.nav-section-label');
    if (!label) return;
    if (e.key === 'Enter' || e.key === ' ' || e.key === 'ArrowRight') { e.preventDefault(); show(label, true); }
  });
  document.addEventListener('click', e => {
    if (!openLabel) return;
    if (e.target.closest('#mf-nav-flyout') || e.target.closest('.nav-section-label')) return;
    hide();
  });
  document.addEventListener('keydown', e => { if (e.key === 'Escape' && openLabel) hide(); });
  nav.addEventListener('scroll', hide);
  window.addEventListener('resize', hide);
  window.mfHideNavFlyout = hide;
}
document.addEventListener('DOMContentLoaded', _mfInitSidebarRail);
// trascinamento: dopo le sezioni richiudibili (usa i loro clic per aprire)
document.addEventListener('DOMContentLoaded', _mfInitSidebarDrag);
// dopo applySidebarOrder (registrato prima): l'ordine delle voci cambia l'altezza
document.addEventListener('DOMContentLoaded', _mfRestoreSidebarScroll);


// ── Suoni soft (v3.5.0-alpha.29) ──────────────────────────────
// WebAudio-synthesized: niente file MP3, niente CORS, latenza zero.
// Stile macOS (ping discreto). Throttle 1s per evitare spam.
// Toggle salvati in localStorage:
//   mf_sound_notify (default: '1')   — suoni su toast success/error/warning
//   mf_sound_ai     (default: '0')   — suono al completamento AI copilot
const _SOUND_THROTTLE_MS = 800;
let _lastSoundAt = 0;
let _soundCtx = null;

function _soundCtxLazy() {
  if (_soundCtx) return _soundCtx;
  try {
    const AC = window.AudioContext || window.webkitAudioContext;
    if (!AC) return null;
    _soundCtx = new AC();
    return _soundCtx;
  } catch (e) { return null; }
}

function isSoundEnabled(kind) {
  // Default: notify=on, ai=off (meno invasivo)
  const key = kind === 'ai' ? 'mf_sound_ai' : 'mf_sound_notify';
  const def = kind === 'ai' ? '0' : '1';
  return (localStorage.getItem(key) || def) === '1';
}

function setSoundEnabled(kind, on) {
  const key = kind === 'ai' ? 'mf_sound_ai' : 'mf_sound_notify';
  localStorage.setItem(key, on ? '1' : '0');
}

function playSound(name) {
  // name: 'notify' | 'ai_done'
  const kind = name === 'ai_done' ? 'ai' : 'notify';
  if (!isSoundEnabled(kind)) return;
  const now = Date.now();
  if (now - _lastSoundAt < _SOUND_THROTTLE_MS) return;
  _lastSoundAt = now;
  const ctx = _soundCtxLazy();
  if (!ctx) return;
  // Resume se sospeso da policy autoplay browser
  if (ctx.state === 'suspended') { try { ctx.resume(); } catch (e) {} }

  const t = ctx.currentTime;
  if (name === 'notify') {
    // macOS-style "Tink": due note brevi ascendenti, sine, decay rapido
    [880, 1320].forEach((freq, i) => {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = 'sine';
      osc.frequency.value = freq;
      const start = t + i * 0.06;
      gain.gain.setValueAtTime(0, start);
      gain.gain.linearRampToValueAtTime(0.12, start + 0.005);
      gain.gain.exponentialRampToValueAtTime(0.0001, start + 0.18);
      osc.connect(gain).connect(ctx.destination);
      osc.start(start);
      osc.stop(start + 0.2);
    });
  } else if (name === 'ai_done') {
    // Bell soft: fondamentale + 3a armonica + decay più lungo (~600ms)
    [{f: 660, g: 0.08}, {f: 1980, g: 0.025}].forEach(({f, g}) => {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = 'sine';
      osc.frequency.value = f;
      gain.gain.setValueAtTime(0, t);
      gain.gain.linearRampToValueAtTime(g, t + 0.01);
      gain.gain.exponentialRampToValueAtTime(0.0001, t + 0.6);
      osc.connect(gain).connect(ctx.destination);
      osc.start(t);
      osc.stop(t + 0.65);
    });
  }
}

// ── Toast ─────────────────────────────────────────────────────
function toast(msg, type = 'info', duration = 3500) {
  // v3.5.0-alpha.172.76 (Bundle E) — push permanent log entry
  if (typeof window.mfLog === 'function') {
    try { window.mfLog('toast', type, msg); } catch (e) { /* fail-safe */ }
  }
  const container = document.getElementById('toast-container');
  if (!container) return;
  const el = document.createElement('div');
  el.className = `toast ${type}`;
  el.textContent = msg;
  container.appendChild(el);
  // v3.5.0-alpha.29: suono soft per toast non-info (success/error/warning).
  // Skipped per 'info' che è troppo frequente. Throttle 800ms in playSound.
  if (type && type !== 'info') {
    try { playSound('notify'); } catch (e) {}
  }
  setTimeout(() => {
    el.style.opacity = '0';
    el.style.transition = 'opacity 300ms';
    setTimeout(() => el.remove(), 300);
  }, duration);
}

// v3.5.0-alpha.172.48 — Toast "block" per warning HARD-BLOCK 409.
// Caratteristiche vs toast standard:
//  - durata 12s (vs 3.5s) — utente ha tempo di leggere
//  - multi-line + word-wrap (toast standard è 1 riga troncata)
//  - dismissable via click (✕) — l'utente conferma di averlo letto
//  - icona ⛔ e bordo rosso evidente
//  - z-index alto per non essere coperto da modal
// Usato auto da api() su 409, OR manualmente: `toastBlock("messaggio human")`.
function toastBlock(msg, opts = {}) {
  // v3.5.0-alpha.172.76 (Bundle E) — push permanent log entry
  if (typeof window.mfLog === 'function') {
    try { window.mfLog('toastBlock', 'error', msg, opts.detail || null); } catch (e) {}
  }
  const duration = opts.duration || 12000;
  const container = document.getElementById('toast-container');
  if (!container) {
    alert(msg);  // fallback estremo se toast-container manca
    return;
  }
  const el = document.createElement('div');
  el.className = 'toast error toast-block';
  el.style.cssText = (
    'max-width:min(560px, 90vw); white-space:pre-wrap; padding:14px 40px 14px 16px; '
    + 'font-size:14px; line-height:1.45; border:2px solid rgba(239,68,68,0.55); '
    + 'background:rgba(239,68,68,0.18); color:#fef2f2; '
    + 'box-shadow:0 4px 18px rgba(0,0,0,0.4); border-radius:10px; '
    + 'position:relative; z-index:9999;'
  );
  const icon = document.createElement('div');
  icon.textContent = '⛔ ' + (opts.title || 'Operazione bloccata');
  icon.style.cssText = 'font-weight:600; margin-bottom:6px; font-size:13px;';
  const body = document.createElement('div');
  body.textContent = msg;
  const close = document.createElement('button');
  close.textContent = '✕';
  close.setAttribute('aria-label', 'Chiudi avviso');
  close.style.cssText = (
    'position:absolute; top:8px; right:10px; background:transparent; '
    + 'border:0; color:#fef2f2; font-size:18px; cursor:pointer; line-height:1; padding:2px 6px;'
  );
  close.onclick = () => { el.remove(); };
  el.appendChild(icon);
  el.appendChild(body);
  el.appendChild(close);
  container.appendChild(el);
  try { playSound('notify'); } catch (e) {}
  setTimeout(() => {
    if (!el.parentNode) return;
    el.style.opacity = '0';
    el.style.transition = 'opacity 400ms';
    setTimeout(() => el.remove(), 400);
  }, duration);
}

// ── Modal ─────────────────────────────────────────────────────
// v3.5.0-alpha.9: openModal ora rinfresca searchable selects + timepickers
// dentro il modal dopo averlo aperto.
// v3.5.0-alpha.66.14: a11y completa - focus trap, Esc handler, aria-modal,
// restore focus al close, stack di modali aperti (chiudi solo il top sul click
// outside o su Esc), idempotente.
const MF_MODAL_STACK = [];

function _mfFocusableIn(el) {
  if (!el) return [];
  const sel = 'a[href], button:not([disabled]), textarea:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), [tabindex]:not([tabindex="-1"])';
  return Array.from(el.querySelectorAll(sel)).filter(n => n.offsetParent !== null || n === document.activeElement);
}

function _mfModalKeydown(e) {
  if (!MF_MODAL_STACK.length) return;
  const top = MF_MODAL_STACK[MF_MODAL_STACK.length - 1];
  if (e.key === 'Escape') {
    e.preventDefault();
    closeModal(top.id);
    return;
  }
  if (e.key === 'Tab') {
    const focusables = _mfFocusableIn(top.el);
    if (!focusables.length) { e.preventDefault(); return; }
    const first = focusables[0];
    const last = focusables[focusables.length - 1];
    const active = document.activeElement;
    if (e.shiftKey && (active === first || !top.el.contains(active))) {
      e.preventDefault();
      last.focus();
    } else if (!e.shiftKey && (active === last || !top.el.contains(active))) {
      e.preventDefault();
      first.focus();
    }
  }
}

// α.172.390 — Cosa sta guardando l'utente, per il copilot. Le pagine chiamano
// mfSetAIContext quando aprono un oggetto senza cambiare indirizzo (editor,
// finestra di dettaglio); con {modal} il contesto sparisce quando quella
// finestra si chiude. Il copilot legge mfAIContext() a ogni invio.
window.MF_AI_FOCUS = window.MF_AI_FOCUS || [];
function mfSetAIContext(type, id, label, opts) {
  if (!type || id === null || id === undefined || id === '') return;
  opts = opts || {};
  window.MF_AI_FOCUS = window.MF_AI_FOCUS.filter(f => f.type !== type);
  window.MF_AI_FOCUS.push({ type, id: Number(id), label: String(label || '').trim(), modal: opts.modal || null });
  try { window.dispatchEvent(new Event('mf-ai-context')); } catch (e) {}
}
function mfClearAIContext(type) {
  window.MF_AI_FOCUS = (window.MF_AI_FOCUS || []).filter(f => type && f.type !== type);
  try { window.dispatchEvent(new Event('mf-ai-context')); } catch (e) {}
}
function mfAIContext() {
  window.MF_AI_FOCUS = (window.MF_AI_FOCUS || []).filter(f => {
    if (!f.modal) return true;
    const el = document.getElementById(f.modal);
    return !!(el && el.classList.contains('open'));
  });
  const a = window.MF_AI_FOCUS;
  return a.length ? a[a.length - 1] : null;
}
window.mfSetAIContext = mfSetAIContext;
window.mfClearAIContext = mfClearAIContext;
window.mfAIContext = mfAIContext;

function openModal(id) {
  const el = document.getElementById(id);
  if (!el) return;
  // Evita double-push se già aperto
  if (MF_MODAL_STACK.some(m => m.id === id)) {
    el.classList.add('open');
    return;
  }
  const previousFocus = document.activeElement;
  el.classList.add('open');
  // ARIA: il container del modal è il dialog
  el.setAttribute('role', el.getAttribute('role') || 'dialog');
  el.setAttribute('aria-modal', 'true');
  if (!el.hasAttribute('tabindex')) el.setAttribute('tabindex', '-1');
  MF_MODAL_STACK.push({ id, el, previousFocus });
  // Listener globale solo sulla prima apertura
  if (MF_MODAL_STACK.length === 1) {
    document.addEventListener('keydown', _mfModalKeydown, true);
  }
  // L'innerHTML del modal potrebbe essere stato appena popolato: ritarda di
  // un tick così i value impostati nel medesimo turno sincrono sono visibili.
  setTimeout(() => {
    try {
      if (typeof mfApplySearchable === 'function') mfApplySearchable(el);
      if (typeof mfApplyTimePickers === 'function') mfApplyTimePickers(el);
      if (typeof window.mfRenderIcons === 'function') window.mfRenderIcons(el);
      // Sposta focus sul primo focusable dentro il modal (o sul container)
      const focusables = _mfFocusableIn(el);
      if (focusables.length) focusables[0].focus();
      else el.focus();
    } catch (e) { /* fail-safe: non bloccare apertura */ }
  }, 0);
}

function closeModal(id) {
  const el = document.getElementById(id);
  if (!el) return;
  el.classList.remove('open');
  // v3.5.0-alpha.172.280 — Reset posizione trascinata (vedi _mfBindModalDrag):
  // alla riapertura il modal deve ripartire centrato (flex del .modal-overlay),
  // non dov'era stato lasciato l'ultima volta.
  const dragged = el.querySelector('.modal');
  if (dragged) {
    dragged.style.position = '';
    dragged.style.left = '';
    dragged.style.top = '';
    dragged.style.margin = '';
  }
  // α.172.390 — chiusa la finestra, il copilot non la considera più aperta
  if (window.MF_AI_FOCUS) window.MF_AI_FOCUS = window.MF_AI_FOCUS.filter(f => f.modal !== id);
  // Pop dallo stack se presente, restore focus
  const idx = MF_MODAL_STACK.findIndex(m => m.id === id);
  if (idx !== -1) {
    const m = MF_MODAL_STACK.splice(idx, 1)[0];
    el.removeAttribute('aria-modal');
    if (m.previousFocus && typeof m.previousFocus.focus === 'function') {
      try { m.previousFocus.focus(); } catch (e) { /* dom gone */ }
    }
  }
  if (!MF_MODAL_STACK.length) {
    document.removeEventListener('keydown', _mfModalKeydown, true);
  }
}

// v3.5.0-alpha.172.280 — Modal trascinabili (richiesta Matteo: "poter
// spostare le finestre in modo flessibile da un posto all'altro"). Generico
// su TUTTI i modal esistenti: delega un mousedown su .modal-header, esclusi
// bottoni/icone dentro l'header (es. ✕ chiudi). .modal parte centrato via
// flex del .modal-overlay (CSS invariato); al primo drag lo switcho a
// position:fixed con left/top assoluti, così esce dal flusso flex e segue
// il mouse. Reset alla chiusura in closeModal() sopra.
let _mfDragState = null;

function _mfModalDragStart(e) {
  const header = e.target.closest('.modal-header');
  if (!header) return;
  if (e.target.closest('button, a, input, select, textarea')) return;
  const modal = header.closest('.modal');
  if (!modal) return;
  const rect = modal.getBoundingClientRect();
  _mfDragState = {
    modal,
    offsetX: e.clientX - rect.left,
    offsetY: e.clientY - rect.top,
    w: rect.width,
    h: rect.height,
  };
  modal.style.position = 'fixed';
  modal.style.margin = '0';
  modal.style.left = rect.left + 'px';
  modal.style.top = rect.top + 'px';
  document.addEventListener('mousemove', _mfModalDragMove);
  document.addEventListener('mouseup', _mfModalDragEnd);
  e.preventDefault();
}

function _mfModalDragMove(e) {
  if (!_mfDragState) return;
  const { modal, offsetX, offsetY, w, h } = _mfDragState;
  // Clamp: almeno 60px di modal restano visibili sui bordi viewport.
  const minVisible = 60;
  let left = e.clientX - offsetX;
  let top = e.clientY - offsetY;
  left = Math.max(minVisible - w, Math.min(left, window.innerWidth - minVisible));
  top = Math.max(0, Math.min(top, window.innerHeight - minVisible));
  modal.style.left = left + 'px';
  modal.style.top = top + 'px';
}

function _mfModalDragEnd() {
  _mfDragState = null;
  document.removeEventListener('mousemove', _mfModalDragMove);
  document.removeEventListener('mouseup', _mfModalDragEnd);
}

document.addEventListener('mousedown', _mfModalDragStart);

// Click outside: chiudi SOLO il modal in cima allo stack (non tutti).
document.addEventListener('click', (e) => {
  if (!e.target.classList.contains('modal-overlay')) return;
  if (!MF_MODAL_STACK.length) {
    // Fallback legacy: modal aperto via classe ma non tracciato
    e.target.classList.remove('open');
    return;
  }
  const top = MF_MODAL_STACK[MF_MODAL_STACK.length - 1];
  if (e.target === top.el) closeModal(top.id);
});

// ── API helper ────────────────────────────────────────────────
async function api(method, url, body, options) {
  // body: FormData (multipart) | plain object (urlencoded by default,
  //       or JSON if options.json === true) | undefined.
  // v3.5.0-alpha.66.3: gestisce automaticamente SLICE_LOCK_CONFIRM_REQUIRED
  // (booking confirmed in periodo fatturato) → confirm + retry con
  // force_slice_unlock=true. Single retry, no loop. Se l'utente annulla,
  // throw l'errore originale.
  const _doRequest = async (b) => {
    const opts = { method };
    const useJson = options && options.json === true;
    if (b instanceof FormData) {
      opts.body = b;
    } else if (useJson && b && typeof b === 'object') {
      opts.headers = { 'Content-Type': 'application/json' };
      opts.body = JSON.stringify(b);
    } else if (b) {
      opts.headers = { 'Content-Type': 'application/x-www-form-urlencoded' };
      opts.body = new URLSearchParams(b).toString();
    }
    return fetch(url, opts);
  };
  const _parseError = async (resp) => {
    const err = await resp.json().catch(() => ({ detail: resp.statusText }));
    // v3.5.0-alpha.172.318 — sessione chiusa (inattività, scadenza, revoca):
    // torna al login con il motivo invece di mostrare errori a cascata.
    if (resp.status === 401 && err && err.session_end && typeof window.mfGoLogin === 'function') {
      window.mfGoLogin(err.session_end);
    } else if (resp.status === 403 && err && err.mfa_required) {
      location.href = '/auth/mfa-required?next=' + encodeURIComponent(location.pathname + location.search);
    }
    let humanMsg;
    if (typeof err.detail === 'string') {
      humanMsg = err.detail;
    } else if (Array.isArray(err.detail)) {
      // v3.5.0-alpha.92 — Pydantic validation 422: detail è array di
      // {type, loc, msg, input}. Concatena msg leggibili per UI.
      humanMsg = err.detail.map(d => {
        const where = Array.isArray(d.loc) ? d.loc.slice(-2).join('.') : '';
        return `[${where}] ${d.msg || d.type || 'invalid'}`;
      }).join(' · ') || `Validation error (${resp.status})`;
    } else if (err.detail && typeof err.detail === 'object') {
      humanMsg = err.detail.message || err.detail.code || JSON.stringify(err.detail);
    } else if (err.message) {
      humanMsg = String(err.message);
    } else {
      humanMsg = `HTTP ${resp.status} ${resp.statusText || ''}`.trim();
    }
    const e = new Error(humanMsg);
    e.detail = err.detail;
    e.status = resp.status;
    // v3.5.0-alpha.172.199 — Content Lockdown (TPN): qualsiasi endpoint cloud
    // bloccato risponde 403 {error:'content_lockdown', vector, vector_label,
    // reason}. Mostra un popup esplicativo (perché è bloccato + motivazione)
    // invece di un toast d'errore generico. Centralizzato qui → vale per
    // clienti (enrich/cross-check/filmografia) e ogni futura azione cloud.
    if (err && err.error === 'content_lockdown' && typeof window.showLockdownPopup === 'function') {
      try {
        window.showLockdownPopup({
          vector: err.vector,
          vectorLabel: err.vector_label || err.vector,
          reason: err.reason || null,
        });
        e._toastShown = true;
        e._lockdown = true;
      } catch (_) {}
    }
    // v3.5.0-alpha.172.48 — Auto-mostra toastBlock per 409 con messaggio
    // human-readable. Differenzia HARD-BLOCK dai semplici 400 (validation):
    // 409 = conflict / business rule violation = warning critico, l'utente
    // deve leggere + decidere. Skip se chiamante ha già gestito.
    if (resp.status === 409 && humanMsg && typeof toastBlock === 'function') {
      const isSliceLock = err.detail && err.detail.code === 'SLICE_LOCK_CONFIRM_REQUIRED';
      if (!isSliceLock) {  // slice-lock ha handler dedicato sotto
        try { toastBlock(humanMsg); } catch (_) {}
        e._toastShown = true;  // signal a chiamanti per evitare doppio toast
      }
    }
    return e;
  };

  let resp = await _doRequest(body);
  // v3.5.0-alpha.172.76 (Bundle E) — verbose mode: log every API call
  if (typeof window.mfLog === 'function' && typeof window.mfLogVerboseIsOn === 'function' && window.mfLogVerboseIsOn()) {
    try { window.mfLog('api', resp.ok ? 'debug' : 'warning', method + ' ' + url + ' → ' + resp.status); } catch (_) {}
  }
  if (!resp.ok) {
    const e = await _parseError(resp);
    // v3.5.0-alpha.172.76 (Bundle E) — always log API errors (not just verbose)
    if (typeof window.mfLog === 'function') {
      try { window.mfLog('api', 'error', method + ' ' + url + ' → ' + resp.status + ': ' + e.message, e.detail); } catch (_) {}
    }
    // v3.5.0-alpha.66.3: intercetta SLICE_LOCK_CONFIRM_REQUIRED automaticamente.
    // Booking confirmed in periodo fatturato → chiede conferma esplicita
    // all'utente, poi re-invia con force_slice_unlock=true. Pattern globale:
    // tutti i call site beneficiano senza modifiche puntuali.
    const det = e.detail;
    // v3.5.0-alpha.172.88 (Bundle H1) — anomaly booking single-type pairing.
    // 422 SINGLE_TYPE_WARNING: prompt conferma + retry con force_single_type.
    const isSingleType = e.status === 422 && det && typeof det === 'object'
      && det.code === 'SINGLE_TYPE_WARNING';
    if (isSingleType) {
      const msg = det.message || 'Anomalia booking: risorse non bilanciate.';
      const ok = confirm('⚠ Anomalia rilevata\n\n' + msg + '\n\nProcedere comunque?');
      if (!ok) throw e;
      let retryBody = body, retryUrl = url;
      if (body instanceof FormData) {
        const cloned = new FormData();
        for (const [k, v] of body.entries()) cloned.append(k, v);
        cloned.set('force_single_type', 'true');
        retryBody = cloned;
      } else if (body && typeof body === 'object') {
        retryBody = { ...body, force_single_type: 'true' };
      } else {
        retryUrl = url + (url.includes('?') ? '&' : '?') + 'force_single_type=true';
      }
      const retryResp = await (async () => {
        const opts = { method };
        if (retryBody instanceof FormData) {
          opts.body = retryBody;
        } else if (options && options.json && retryBody && typeof retryBody === 'object') {
          opts.headers = { 'Content-Type': 'application/json' };
          opts.body = JSON.stringify(retryBody);
        } else if (retryBody) {
          opts.headers = { 'Content-Type': 'application/x-www-form-urlencoded' };
          opts.body = new URLSearchParams(retryBody).toString();
        }
        return fetch(retryUrl, opts);
      })();
      if (!retryResp.ok) throw await _parseError(retryResp);
      return retryResp.json();
    }
    const isSliceLock = e.status === 409 && det && typeof det === 'object'
      && det.code === 'SLICE_LOCK_CONFIRM_REQUIRED';
    if (isSliceLock) {
      const slc = det.slice || {};
      const inv = slc.invoice_number ? ` (fattura ${slc.invoice_number})` : '';
      const period = (slc.period_start && slc.period_end)
        ? ` ${slc.period_start} → ${slc.period_end}` : '';
      // v3.5.0-alpha.111.23 — Solo admin può sbloccare. Non-admin: messaggio
      // chiaro, nessun confirm fuorviante.
      const isAdmin = typeof window.mfIsAdmin === 'function' ? window.mfIsAdmin() : false;
      if (!isAdmin) {
        const blockE = new Error(
          '🔒 Booking bloccato — periodo fatturato' + period + inv + '.\n\n' +
          'Solo amministratore può sbloccare. Contattare admin per modifica.'
        );
        blockE.detail = det;
        blockE.status = 403;
        throw blockE;
      }
      const ok = confirm(
        '⚠ ADMIN OVERRIDE — Sblocco booking in periodo fatturato' + period + inv + '.\n\n' +
        'Il maturato ricalcolato potrebbe divergere da quello già fatturato.\n' +
        'La fattura emessa resta inalterata, ma il cost-report può cambiare.\n\n' +
        'Confermi sblocco e modifica?'
      );
      if (!ok) throw e;
      // Retry con force_slice_unlock=true. Per FormData clona; per object
      // ricostruisci; per query DELETE aggiungi al URL.
      let retryBody = body, retryUrl = url;
      if (body instanceof FormData) {
        const cloned = new FormData();
        for (const [k, v] of body.entries()) cloned.append(k, v);
        cloned.set('force_slice_unlock', 'true');
        retryBody = cloned;
      } else if (body && typeof body === 'object') {
        retryBody = { ...body, force_slice_unlock: 'true' };
      } else {
        // No body (es. DELETE): aggiungi al query string
        retryUrl = url + (url.includes('?') ? '&' : '?') + 'force_slice_unlock=true';
      }
      // Riusa la pipeline ma evita ricorsione infinita: nuovo fetch diretto.
      const retryResp = await (async () => {
        const opts = { method };
        if (retryBody instanceof FormData) {
          opts.body = retryBody;
        } else if (options && options.json && retryBody && typeof retryBody === 'object') {
          opts.headers = { 'Content-Type': 'application/json' };
          opts.body = JSON.stringify(retryBody);
        } else if (retryBody) {
          opts.headers = { 'Content-Type': 'application/x-www-form-urlencoded' };
          opts.body = new URLSearchParams(retryBody).toString();
        }
        return fetch(retryUrl, opts);
      })();
      if (!retryResp.ok) throw await _parseError(retryResp);
      return retryResp.json();
    }
    throw e;
  }
  return resp.json();
}

// ── Caricamento on-demand librerie pesanti (v3.5.0-alpha.172.290) ──
// FullCalendar e vis-timeline sono servite da /static/vendor (niente più CDN
// su ogni pagina) e caricate solo quando l'utente apre davvero le viste che
// le usano. La promise è memoizzata: chiamate concorrenti condividono lo
// stesso caricamento; in caso di errore la cache si libera (retry possibile).
window._mfScriptCache = window._mfScriptCache || {};
function mfEnsureScript(src) {
  if (window._mfScriptCache[src]) return window._mfScriptCache[src];
  const p = new Promise((resolve, reject) => {
    const s = document.createElement('script');
    s.src = src;
    s.onload = () => resolve(s);
    s.onerror = () => {
      delete window._mfScriptCache[src];
      reject(new Error('Impossibile caricare ' + src));
    };
    document.head.appendChild(s);
  });
  window._mfScriptCache[src] = p;
  return p;
}

// ── HTML escape ───────────────────────────────────────────────
function escapeHtml(s) {
  if (s == null) return '';
  return String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}

// ── Format helpers ────────────────────────────────────────────
function fmtCurrency(n) {
  return new Intl.NumberFormat('it-IT', { style: 'currency', currency: 'EUR' }).format(n || 0);
}

// Conversione/format valuta (mirror app/services/currency.py). amountBase è in
// valuta BASE; rate = fx_rate_to_base (quanti base per 1 valuta cliente).
// Display in valuta cliente = base / rate. v3.5.0-alpha.172.x
window.mfFormatMoney = function(amountBase, ccy, rate) {
  const r = (rate && rate > 0) ? rate : 1.0;
  const v = (Number(amountBase) || 0) / r;
  const s = v.toLocaleString('it-IT', {minimumFractionDigits: 2, maximumFractionDigits: 2});
  const sym = ({EUR: '€', USD: '$', GBP: '£', CHF: 'CHF'})[(ccy || '').toUpperCase()] || (ccy || '').toUpperCase();
  return `${s} ${sym}`;
};

function fmtDate(iso) {
  if (!iso) return '—';
  return new Date(iso).toLocaleDateString('it-IT');
}
function fmtSize(bytes) {
  // v3.5.0-alpha.172.39 (Sprint 4.A) — extended GB+ per fs_scan use case.
  // Soglie decimali (1e3/1e6/1e9) usate in fs_scan: ridotto a unica regola
  // per coerenza. Tutte le pagine usano questa funzione (no shadow locali).
  if (!bytes || bytes < 0) return '0 B';
  if (bytes < 1024) return bytes + ' B';
  if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + ' KB';
  if (bytes < 1024 * 1024 * 1024) return (bytes / (1024 * 1024)).toFixed(1) + ' MB';
  return (bytes / (1024 * 1024 * 1024)).toFixed(2) + ' GB';
}

// ── Status badge ──────────────────────────────────────────────
const STATUS_CLASS = {
  draft: 'badge-draft', active: 'badge-active', on_hold: 'badge-hold',
  completed: 'badge-done', invoiced: 'badge-invoiced', cancelled: 'badge-cancelled',
  tentative: 'badge-draft', confirmed: 'badge-active', paid: 'badge-paid',
  sent: 'badge-done', overdue: 'badge-cancelled',
  approved: 'badge-active',  // α.172.31 — NC stato iniziale pre-invio
};
const STATUS_LABEL = {
  draft: 'Bozza', active: 'Attivo', on_hold: 'In pausa',
  completed: 'Completato', invoiced: 'Fatturato', cancelled: 'Annullato',
  tentative: 'Provvisorio', confirmed: 'Confermato', paid: 'Pagato',
  sent: 'Inviata', overdue: 'Scaduta',
  approved: 'Approvata',  // α.172.31 — NC nasce qui, transizione → sent via UI
};
function statusBadge(status) {
  const cls = STATUS_CLASS[status] || 'badge-draft';
  const lbl = STATUS_LABEL[status] || status;
  return `<span class="badge ${cls}">${lbl}</span>`;
}

// ── Asset type icon ───────────────────────────────────────────
const ASSET_ICONS = {
  video: '🎬', audio: '🎵', image: '🖼️', document: '📄', other: '📦',
};
function assetIcon(type) { return ASSET_ICONS[type] || '📦'; }


// ── v3.4.40 — Searchable select (autocomplete) ────────────────
//
// Trasforma ogni <select> in un combobox cercabile. Il <select> originale
// resta nel DOM (display:none), in modo che form/api lo leggano normalmente.
// Auto-attach su DOMContentLoaded a tutti i <select> NON `multiple` e
// senza attributo `data-no-search`. Per select popolati dinamicamente,
// chiamare `mfApplySearchable(parentEl)` dopo aver settato innerHTML.

const _MF_SS_INSTANCES = new WeakMap();

function mfMakeSearchableSelect(selectEl) {
  if (_MF_SS_INSTANCES.has(selectEl)) return _MF_SS_INSTANCES.get(selectEl);
  if (selectEl.multiple) return null;
  if (selectEl.dataset.noSearch === 'true') return null;

  const wrap = document.createElement('div');
  wrap.className = 'mf-ss';
  if (selectEl.style.width) wrap.style.width = selectEl.style.width;

  const display = document.createElement('button');
  display.type = 'button';
  display.className = 'mf-ss-display form-select';
  display.setAttribute('aria-haspopup', 'listbox');
  display.setAttribute('aria-expanded', 'false');

  const dropdown = document.createElement('div');
  dropdown.className = 'mf-ss-dropdown';
  dropdown.setAttribute('role', 'listbox');

  const search = document.createElement('input');
  search.type = 'text';
  search.className = 'mf-ss-search';
  search.placeholder = 'Cerca…';
  search.setAttribute('autocomplete', 'off');

  const list = document.createElement('div');
  list.className = 'mf-ss-list';

  dropdown.appendChild(search);
  dropdown.appendChild(list);
  wrap.appendChild(display);
  wrap.appendChild(dropdown);

  selectEl.parentNode.insertBefore(wrap, selectEl);
  wrap.insertBefore(selectEl, wrap.firstChild);
  selectEl.classList.add('mf-ss-native');

  let activeIdx = -1;

  function refreshDisplay() {
    const opt = selectEl.options[selectEl.selectedIndex];
    const txt = opt ? (opt.textContent || '').trim() : '';
    if (!txt || (opt && !opt.value && opt.textContent.trim().startsWith('—'))) {
      display.classList.add('mf-ss-placeholder');
      display.textContent = txt || '— seleziona —';
    } else {
      display.classList.remove('mf-ss-placeholder');
      display.textContent = txt;
    }
  }

  function buildList(filter) {
    list.innerHTML = '';
    activeIdx = -1;
    const f = (filter || '').toLowerCase().trim();
    const opts = Array.from(selectEl.options);
    const matches = opts.map((o, i) => ({ o, i })).filter(({ o }) => {
      const t = (o.textContent || '').toLowerCase();
      return !f || t.includes(f);
    });
    if (!matches.length) {
      const empty = document.createElement('div');
      empty.className = 'mf-ss-empty';
      empty.textContent = 'Nessun risultato';
      list.appendChild(empty);
      return;
    }
    matches.forEach(({ o, i }) => {
      const item = document.createElement('div');
      item.className = 'mf-ss-item' + (i === selectEl.selectedIndex ? ' mf-ss-selected' : '');
      item.setAttribute('role', 'option');
      item.dataset.idx = i;
      item.textContent = o.textContent;
      if (o.disabled) item.classList.add('mf-ss-disabled');
      item.addEventListener('mousedown', (ev) => {
        ev.preventDefault();
        if (o.disabled) return;
        pick(i);
      });
      list.appendChild(item);
    });
  }

  function pick(idx) {
    selectEl.selectedIndex = idx;
    selectEl.dispatchEvent(new Event('change', { bubbles: true }));
    refreshDisplay();
    close();
  }

  function open() {
    buildList('');
    wrap.classList.add('open');
    display.setAttribute('aria-expanded', 'true');
    const rect = wrap.getBoundingClientRect();
    const below = window.innerHeight - rect.bottom;
    dropdown.classList.toggle('mf-ss-up', below < 220 && rect.top > 220);
    setTimeout(() => search.focus(), 0);
  }

  function close() {
    wrap.classList.remove('open');
    display.setAttribute('aria-expanded', 'false');
    search.value = '';
  }

  display.addEventListener('click', (e) => {
    e.preventDefault();
    if (selectEl.disabled) return;
    if (wrap.classList.contains('open')) close();
    else open();
  });

  search.addEventListener('input', () => buildList(search.value));
  search.addEventListener('keydown', (e) => {
    const items = list.querySelectorAll('.mf-ss-item:not(.mf-ss-disabled)');
    if (e.key === 'ArrowDown') {
      e.preventDefault();
      activeIdx = Math.min(items.length - 1, activeIdx + 1);
      items.forEach((el, k) => el.classList.toggle('mf-ss-active', k === activeIdx));
      if (items[activeIdx]) items[activeIdx].scrollIntoView({ block: 'nearest' });
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      activeIdx = Math.max(0, activeIdx - 1);
      items.forEach((el, k) => el.classList.toggle('mf-ss-active', k === activeIdx));
      if (items[activeIdx]) items[activeIdx].scrollIntoView({ block: 'nearest' });
    } else if (e.key === 'Enter') {
      e.preventDefault();
      if (activeIdx >= 0 && items[activeIdx]) {
        pick(parseInt(items[activeIdx].dataset.idx, 10));
      } else if (items.length === 1) {
        pick(parseInt(items[0].dataset.idx, 10));
      }
    } else if (e.key === 'Escape') {
      e.preventDefault();
      close(); display.focus();
    }
  });

  document.addEventListener('mousedown', (e) => {
    if (!wrap.contains(e.target) && wrap.classList.contains('open')) close();
  });

  // Sync display quando il select viene ripopolato dinamicamente
  const observer = new MutationObserver(() => refreshDisplay());
  observer.observe(selectEl, { childList: true, attributes: true, attributeFilter: ['value'] });
  selectEl.addEventListener('change', refreshDisplay);
  // API esterna: chi setta `select.value = ...` programmaticamente
  // (senza dispatch change) può chiamare select._mfSsRefresh() per
  // riallineare il display, oppure mfApplySearchable() che lo fa per tutti.
  selectEl._mfSsRefresh = refreshDisplay;

  refreshDisplay();
  _MF_SS_INSTANCES.set(selectEl, wrap);
  return wrap;
}

function mfApplySearchable(root) {
  root = root || document;
  const sels = root.querySelectorAll('select');
  sels.forEach(sel => {
    // v3.5.0-alpha.172.201 — opt-out via data-no-search="true" (es. <select>
    // tenuti nel DOM solo come backing-value invisibile). Senza skip, il
    // wrapper crea comunque il bottone mf-ss-display visibile in toolbar.
    if (sel.dataset && sel.dataset.noSearch === 'true') return;
    if (sel.classList.contains('mf-ss-native')) {
      // già wrappato: rinfrescà il display per riflettere `value=` programmatico
      if (sel._mfSsRefresh) sel._mfSsRefresh();
    } else {
      mfMakeSearchableSelect(sel);
    }
  });
}


// ── v3.5.0-alpha.85 — MFAutocomplete: searchable + chips reusable ────────────
// Helper riusabile per dropdown searchable con UI esplicita (input + chip +
// box suggerimenti). Pattern già in /planning sidebar (FA_CONFIG) ma estratto
// per cashflow/forecast/fatturazione/cost-report dove il typeahead del
// <select> nativo soffre con 100+ opzioni.
//
// Single OR multi mode. Valore in <input type=hidden>. DOM-safe (no innerHTML
// con interpolazione).
//
// Usage:
//   <div class="mf-ac" id="cf-client-ac"></div>
//   <input type="hidden" id="cf-client" name="client_id">
//   MFAutocomplete({
//     host: document.getElementById('cf-client-ac'),
//     hidden: document.getElementById('cf-client'),
//     data: () => CLIENTS,
//     search: (it, q) => (it.name||'').toLowerCase().includes(q),
//     display: it => it.name,
//     placeholder: 'Tutti i clienti',
//     onChange: (ids) => loadCashflow(),
//     multi: false,
//   });

function MFAutocomplete(opts) {
  const host = opts.host;
  const hidden = opts.hidden;
  if (!host || !hidden) {
    console.warn('MFAutocomplete: host + hidden required');
    return null;
  }
  const multi = !!opts.multi;
  const placeholder = opts.placeholder || 'Cerca…';

  host.classList.add('mf-ac');
  host.replaceChildren();
  host.style.position = 'relative';
  const wrap = document.createElement('div');
  wrap.className = 'mf-ac-wrap fa-multi';
  const inp = document.createElement('input');
  inp.type = 'text';
  inp.className = 'mf-ac-input fa-input';
  inp.placeholder = placeholder;
  inp.autocomplete = 'off';
  wrap.appendChild(inp);
  const box = document.createElement('div');
  box.className = 'mf-ac-suggestions fa-suggestions';
  host.appendChild(wrap);
  host.appendChild(box);

  function getIds() {
    const v = (hidden.value || '').trim();
    if (!v) return [];
    return v.split(',').map(s => Number(s.trim())).filter(n => Number.isFinite(n) && n > 0);
  }
  function setIds(ids) {
    const cleaned = (ids || []).filter((v, i, arr) => arr.indexOf(v) === i);
    const prev = hidden.value;
    hidden.value = cleaned.join(',');
    renderChips();
    if (prev !== hidden.value && typeof opts.onChange === 'function') {
      opts.onChange(cleaned);
    }
  }

  function renderChips() {
    wrap.querySelectorAll('.mf-ac-chip, .fa-chip').forEach(c => c.remove());
    const ids = getIds();
    for (const id of ids) {
      const item = (opts.data() || []).find(x => x.id === id);
      if (!item) continue;
      const chip = document.createElement('span');
      chip.className = 'mf-ac-chip fa-chip';
      const lbl = document.createElement('span');
      lbl.textContent = opts.display ? opts.display(item) : (item.name || ('#'+id));
      const x = document.createElement('button');
      x.type = 'button';
      x.className = 'mf-ac-chip-x fa-chip-x';
      x.title = 'Rimuovi';
      x.textContent = '✕';
      x.addEventListener('click', (ev) => {
        ev.preventDefault();
        const next = getIds().filter(v => v !== id);
        setIds(next);
      });
      chip.appendChild(lbl); chip.appendChild(x);
      wrap.insertBefore(chip, inp);
    }
    inp.style.display = (multi || ids.length === 0) ? '' : 'none';
  }

  function search() {
    const q = (inp.value || '').toLowerCase().trim();
    const selected = new Set(getIds());
    let items = (opts.data() || []).filter(it => !selected.has(it.id));
    if (q) {
      const matcher = opts.search || ((it, qq) => (opts.display ? opts.display(it) : (it.name || '')).toLowerCase().includes(qq));
      items = items.filter(it => matcher(it, q));
    }
    items = items.slice(0, 20);
    box.replaceChildren();
    if (!items.length) {
      const empty = document.createElement('div');
      empty.className = 'mf-ac-item fa-item';
      empty.style.color = 'var(--text3, #888)';
      empty.style.cursor = 'default';
      empty.textContent = q ? ('Nessun risultato per "'+q+'"') : 'Nessun elemento';
      box.appendChild(empty);
      box.style.display = 'block';
      return;
    }
    for (const it of items) {
      const el = document.createElement('div');
      el.className = 'mf-ac-item fa-item';
      if (typeof opts.render === 'function') {
        const node = opts.render(it);
        if (node instanceof HTMLElement) {
          el.appendChild(node);
        } else {
          el.textContent = String(node);
        }
      } else {
        el.textContent = opts.display ? opts.display(it) : (it.name || ('#'+it.id));
      }
      el.addEventListener('mousedown', (ev) => {
        ev.preventDefault();
        if (multi) {
          const ids = getIds();
          ids.push(it.id);
          setIds(ids);
          inp.value = '';
          box.style.display = 'none';
        } else {
          setIds([it.id]);
          inp.value = '';
          box.style.display = 'none';
          inp.blur();
        }
      });
      box.appendChild(el);
    }
    box.style.display = 'block';
  }

  inp.addEventListener('input', search);
  inp.addEventListener('focus', search);
  inp.addEventListener('blur', () => setTimeout(() => { box.style.display = 'none'; }, 150));
  inp.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') { box.style.display = 'none'; inp.blur(); }
    if (e.key === 'Backspace' && !inp.value) {
      const ids = getIds();
      if (ids.length) setIds(ids.slice(0, -1));
    }
  });

  const api = {
    refresh: renderChips,
    setIds,
    getIds,
    setValue(id) { setIds(id ? [id] : []); },
    clear() { setIds([]); },
  };
  host._mfAutocomplete = api;
  renderChips();
  return api;
}

window.MFAutocomplete = MFAutocomplete;


// ── v3.5.0-alpha.86 — MFFilterBar: barra filtri componente generico ──────────
// Costruisce una barra filtri orizzontale composta da N filter spec.
// Pattern usato in /finance, /suppliers, /cost-report, /dam, /assets_inout
// per uniformare cliente/progetto/periodo + filtri custom.
//
// Spec filter:
//   { kind: 'autocomplete', id: 'client_id', label: 'Cliente', data, search, display, placeholder, multi }
//   { kind: 'autocomplete', id: 'project_id', label: 'Progetto', data, search, display, placeholder, multi, dependsOn: 'client_id' }
//   { kind: 'date', id: 'from_date', label: 'Dal' }
//   { kind: 'date', id: 'to_date', label: 'Al' }
//   { kind: 'select', id: 'status', label: 'Stato', options: [{value, label}] }
//   { kind: 'text', id: 'q', label: 'Cerca', placeholder: 'codice, titolo...' }
//
// Output: oggetto API con getValues(), setValue(id, v), reset(), values.
// onChange invoked con dict {id: value}.

function MFFilterBar(opts) {
  const host = opts.host;
  if (!host) { console.warn('MFFilterBar: host required'); return null; }
  const specs = opts.filters || [];
  const onChange = opts.onChange || (() => {});

  host.classList.add('mf-filterbar');
  host.replaceChildren();
  host.style.display = 'flex';
  host.style.flexWrap = 'wrap';
  host.style.gap = '10px';
  host.style.alignItems = 'flex-end';
  host.style.marginBottom = '14px';

  const state = {};      // id → value (string for date/select/text, array for autocomplete)
  const widgets = {};    // id → { spec, getValue, setValue, refresh }

  function emit() {
    const vals = {};
    for (const id in widgets) vals[id] = widgets[id].getValue();
    onChange(vals);
  }

  function makeFieldWrap(label, minWidth) {
    const w = document.createElement('div');
    w.className = 'form-group mf-fb-field';
    w.style.cssText = 'display:flex;flex-direction:column;gap:3px;min-width:' + (minWidth||'140px') + ';';
    if (label) {
      const l = document.createElement('label');
      l.className = 'form-label';
      l.style.cssText = 'font-size:11px;color:var(--text2);';
      l.textContent = label;
      w.appendChild(l);
    }
    return w;
  }

  for (const spec of specs) {
    if (spec.kind === 'autocomplete') {
      const wrap = makeFieldWrap(spec.label, spec.minWidth || '180px');
      const ac = document.createElement('div');
      ac.className = 'mf-ac';
      ac.style.width = '100%';
      const hidden = document.createElement('input');
      hidden.type = 'hidden';
      hidden.id = 'mffb-' + spec.id;
      wrap.appendChild(ac);
      wrap.appendChild(hidden);
      host.appendChild(wrap);
      const api = MFAutocomplete({
        host: ac, hidden,
        data: spec.data || (() => []),
        search: spec.search,
        display: spec.display || (it => it.name || ('#'+it.id)),
        render: spec.render,
        placeholder: spec.placeholder || ('Tutti i ' + (spec.label || 'elementi').toLowerCase()),
        multi: !!spec.multi,
        onChange: (ids) => {
          // refresh dependent autocompletes (e.g., project depends on client)
          for (const id in widgets) {
            const w = widgets[id];
            if (w.spec.dependsOn === spec.id && w.refresh) w.refresh();
          }
          emit();
        },
      });
      widgets[spec.id] = {
        spec,
        getValue: () => {
          const v = hidden.value;
          if (!v) return spec.multi ? [] : null;
          const ids = v.split(',').map(Number).filter(Boolean);
          return spec.multi ? ids : (ids[0] || null);
        },
        setValue: (v) => {
          if (Array.isArray(v)) api.setIds(v);
          else api.setValue(v);
        },
        refresh: () => api.refresh && api.refresh(),
      };
    } else if (spec.kind === 'date') {
      const wrap = makeFieldWrap(spec.label, '130px');
      const inp = document.createElement('input');
      inp.type = 'date';
      inp.className = 'form-input';
      inp.id = 'mffb-' + spec.id;
      inp.style.cssText = 'height:32px;font-size:13px;';
      inp.addEventListener('change', emit);
      wrap.appendChild(inp);
      host.appendChild(wrap);
      widgets[spec.id] = {
        spec,
        getValue: () => inp.value || null,
        setValue: (v) => { inp.value = v || ''; },
      };
    } else if (spec.kind === 'select') {
      const wrap = makeFieldWrap(spec.label, spec.minWidth || '140px');
      const sel = document.createElement('select');
      sel.className = 'form-select';
      sel.id = 'mffb-' + spec.id;
      sel.dataset.noSearch = spec.searchable === false ? 'true' : 'false';
      sel.addEventListener('change', emit);
      const opts = spec.options || [];
      for (const o of opts) {
        const opt = document.createElement('option');
        opt.value = o.value;
        opt.textContent = o.label || o.value;
        sel.appendChild(opt);
      }
      wrap.appendChild(sel);
      host.appendChild(wrap);
      widgets[spec.id] = {
        spec,
        getValue: () => sel.value || null,
        setValue: (v) => { sel.value = v || ''; },
      };
    } else if (spec.kind === 'text') {
      const wrap = makeFieldWrap(spec.label, spec.minWidth || '180px');
      const inp = document.createElement('input');
      inp.type = 'text';
      inp.className = 'form-input';
      inp.id = 'mffb-' + spec.id;
      inp.placeholder = spec.placeholder || 'Cerca...';
      inp.style.cssText = 'height:32px;font-size:13px;';
      let timer = null;
      inp.addEventListener('input', () => {
        if (timer) clearTimeout(timer);
        timer = setTimeout(emit, 200);
      });
      wrap.appendChild(inp);
      host.appendChild(wrap);
      widgets[spec.id] = {
        spec,
        getValue: () => inp.value.trim() || null,
        setValue: (v) => { inp.value = v || ''; },
      };
    }
  }

  // Reset button
  if (opts.reset !== false) {
    const btnWrap = makeFieldWrap('', '80px');
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'btn btn-ghost btn-sm';
    btn.textContent = opts.resetLabel || 'Reset';
    btn.addEventListener('click', () => {
      for (const id in widgets) widgets[id].setValue(null);
      emit();
    });
    btnWrap.appendChild(btn);
    host.appendChild(btnWrap);
  }

  const api = {
    getValues() {
      const v = {};
      for (const id in widgets) v[id] = widgets[id].getValue();
      return v;
    },
    setValue(id, v) {
      if (widgets[id]) widgets[id].setValue(v);
    },
    refresh(id) {
      if (id && widgets[id] && widgets[id].refresh) widgets[id].refresh();
      else for (const k in widgets) widgets[k].refresh && widgets[k].refresh();
    },
    reset() {
      for (const id in widgets) widgets[id].setValue(null);
      emit();
    },
    buildQS() {
      const v = this.getValues();
      const parts = [];
      for (const id in v) {
        const val = v[id];
        if (val === null || val === undefined || val === '') continue;
        if (Array.isArray(val)) {
          if (val.length) parts.push(encodeURIComponent(id) + '=' + encodeURIComponent(val.join(',')));
        } else {
          parts.push(encodeURIComponent(id) + '=' + encodeURIComponent(val));
        }
      }
      return parts.join('&');
    },
  };
  host._mfFilterBar = api;
  return api;
}

window.MFFilterBar = MFFilterBar;


// ── v3.5.0-alpha.88 — Generic sortable tables ──────────────────
//
// Aggiungere `mf-sortable` alla <table>: ogni <th> diventa cliccabile e
// ordina la tbody secondo la colonna. Doppio click = ordine inverso.
// Per disabilitare un <th>: `data-no-sort="true"`.
// Per override del valore: `data-sort-value="..."` sulle <td>.
//
// v3.5.0-alpha.90: refactor con event delegation a livello document — risolve
// bug "sort non funziona" in cost_report list (e altre tabelle innerHTML-replaced).
// Era attaccato direttamente alle TH a DOMContentLoaded; dopo render asincrono
// la tabella restava nominalmente "sortable" ma alcune pagine vedevano gli
// handler perdersi (race/ordine init). La delegation evita il problema.
function mfEnableSortableTables(root) {
  (root || document).querySelectorAll('table.mf-sortable').forEach(table => {
    if (table.dataset.mfSortInit) return;
    table.dataset.mfSortInit = '1';
    table.querySelectorAll('thead th').forEach((th, idx) => {
      if (th.dataset.noSort === 'true') return;
      th.style.cursor = 'pointer';
      th.classList.add('mf-th-sortable');
      th.dataset.mfSortIdx = String(idx);
    });
  });
}

// Delegated click handler: 1 solo listener globale, funziona anche per
// tabelle create dinamicamente senza bisogno di re-attach.
if (!window.__mfSortDelegated) {
  window.__mfSortDelegated = true;
  document.addEventListener('click', (ev) => {
    const th = ev.target.closest && ev.target.closest('th.mf-th-sortable');
    if (!th) return;
    const table = th.closest('table.mf-sortable');
    if (!table) return;
    const idx = parseInt(th.dataset.mfSortIdx || '-1', 10);
    if (idx < 0) return;
    ev.preventDefault();
    mfSortTableBy(table, idx, th);
  }, true);
}

function mfSortTableBy(table, idx, th) {
  const tbody = table.querySelector('tbody');
  if (!tbody) return;
  const rows = Array.from(tbody.rows);
  if (!rows.length) return;
  const isAsc = th.dataset.sortDir !== 'asc';
  table.querySelectorAll('thead th').forEach(t => {
    t.dataset.sortDir = '';
    t.classList.remove('sorted-asc', 'sorted-desc');
  });
  th.dataset.sortDir = isAsc ? 'asc' : 'desc';
  th.classList.add(isAsc ? 'sorted-asc' : 'sorted-desc');
  const cellValue = (r) => {
    const c = r.cells[idx];
    if (!c) return '';
    if (c.dataset && c.dataset.sortValue != null) return c.dataset.sortValue;
    return (c.textContent || '').trim();
  };
  const tryNumber = (s) => {
    if (!s || s === '—') return NaN;
    const cleaned = String(s).replace(/[€$\s%h]/g, '').replace(/\.(?=\d{3}(\D|$))/g, '').replace(',', '.');
    const n = Number(cleaned);
    return isNaN(n) ? NaN : n;
  };
  const isoDate = (s) => /^\d{4}-\d{2}-\d{2}$/.test(s) ? s : null;
  const sampleVals = rows.slice(0, Math.min(rows.length, 6)).map(r => cellValue(r));
  const isNumeric = sampleVals.length > 0 && sampleVals.every(v => v === '' || v === '—' || !isNaN(tryNumber(v)));
  const isDate = !isNumeric && sampleVals.length > 0 && sampleVals.every(v => !v || v === '—' || isoDate(v));
  rows.sort((a, b) => {
    const av = cellValue(a), bv = cellValue(b);
    let cmp;
    if (isNumeric) {
      const an = tryNumber(av), bn = tryNumber(bv);
      const A = isNaN(an) ? -Infinity : an;
      const B = isNaN(bn) ? -Infinity : bn;
      cmp = A - B;
    } else if (isDate) {
      cmp = av.localeCompare(bv);
    } else {
      cmp = av.localeCompare(bv, 'it', { numeric: true, sensitivity: 'base' });
    }
    return isAsc ? cmp : -cmp;
  });
  const frag = document.createDocumentFragment();
  rows.forEach(r => frag.appendChild(r));
  tbody.appendChild(frag);
}

window.mfEnableSortableTables = mfEnableSortableTables;

document.addEventListener('DOMContentLoaded', () => mfEnableSortableTables());
// Tabelle riempite via API → riapplica al primo append in body.
(function watchSortable() {
  if (!('MutationObserver' in window)) return;
  let scheduled = false;
  // v3.5.0-alpha.106 fix: requestIdleCallback accetta options object, NON
  // numero come setTimeout. Wrapper unificato per evitare TypeError
  // "not of type IdleRequestOptions" su Chrome con SES/lockdown attivo.
  const schedule = window.requestIdleCallback
    ? (fn) => window.requestIdleCallback(fn, { timeout: 80 })
    : (fn) => setTimeout(fn, 80);
  const obs = new MutationObserver(() => {
    if (scheduled) return;
    scheduled = true;
    schedule(() => {
      scheduled = false;
      mfEnableSortableTables();
    });
  });
  obs.observe(document.body, { childList: true, subtree: true });
})();


// ── Time picker popup — quadrante analogico ibrido ────────────
// v3.5.0-alpha.172.222: rifatto da griglia → orologio analogico stile
// "sala montaggio" (readout digitale monospace = feel timecode) + colonna
// preset rapidi + campi HH/MM digitabili. Si attacca a ogni
// <input type="time"> non `data-no-time-picker` e ai sub-time dei
// datetime-local (mfWrapDateTimeLocal). Tre modi d'inserimento coesistono:
//   1. click sul quadrante (ora → auto-avanza ai minuti, stile MUI 24h)
//   2. click su un preset
//   3. digitazione diretta nei due campi HH:MM
// Step minuti via `data-time-step` (default 5 per il click sul quadrante).
// Il native resta sotto: digitazione manuale sempre possibile.
//
// Preset rapidi (turni standard + serali/notturni), colonna scrollabile.
const _MF_TP_QUICK = [
  '07:00','08:00','08:30','09:00','09:30','10:00','10:30',
  '11:00','12:00','12:30','13:00','13:30','14:00','14:30',
  '15:00','16:00','17:00','17:30','18:00','18:30','19:00',
  '19:30','20:00','21:00','22:00','23:00','00:00',
];
let _mfTpHost = null;

function _mfTpEnsureHost() {
  if (_mfTpHost) return _mfTpHost;
  const el = document.createElement('div');
  el.className = 'mf-tp-popup';
  el.style.display = 'none';
  document.body.appendChild(el);
  _mfTpHost = el;
  document.addEventListener('mousedown', (e) => {
    if (_mfTpHost.style.display === 'none') return;
    if (!_mfTpHost.contains(e.target) && !e.target.matches('input[type="time"]')) {
      _mfTpHost.style.display = 'none';
    }
  });
  return el;
}

// Stato del picker attualmente aperto. `mode` = 'hour' | 'minute'.
const _mfTpState = { input: null, mode: 'hour', h: 9, m: 0, step: 5 };

// Chiude il popup. `delay` ms per lasciar vedere la lancetta atterrare
// dopo un click sul quadrante prima di sparire.
function _mfTpClose(delay) {
  if (!_mfTpHost) return;
  if (delay) {
    setTimeout(() => { if (_mfTpHost) _mfTpHost.style.display = 'none'; }, delay);
  } else {
    _mfTpHost.style.display = 'none';
  }
}

function _mfTpParse(v) {
  const m = String(v || '').match(/^(\d{1,2}):(\d{2})/);
  if (m) {
    const h = Math.min(23, Math.max(0, parseInt(m[1], 10)));
    const min = Math.min(59, Math.max(0, parseInt(m[2], 10)));
    return { h, m: min };
  }
  return null;
}
function _mfTpFmt(h, m) {
  return `${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}`;
}
// Coordinata su un quadrante: 12/0 in alto, senso orario.
function _mfTpPolar(cx, cy, r, deg) {
  const rad = (deg - 90) * Math.PI / 180;
  return { x: cx + r * Math.cos(rad), y: cy + r * Math.sin(rad) };
}

// Scrive il valore corrente nell'input reale + dispatch input/change
// (così gli handler oninput dei template continuano a funzionare).
function _mfTpCommit() {
  const s = _mfTpState;
  if (!s.input) return;
  s.input.value = _mfTpFmt(s.h, s.m);
  s.input.dispatchEvent(new Event('input', { bubbles: true }));
  s.input.dispatchEvent(new Event('change', { bubbles: true }));
}

// Costruisce l'SVG del quadrante per il modo corrente.
const _MF_TP_VB = 240, _MF_TP_C = 120;
function _mfTpDialSvg() {
  const s = _mfTpState;
  const C = _MF_TP_C, Ro = 96, Ri = 60;
  let nums = '';
  if (s.mode === 'hour') {
    // Ring esterno 1–12, ring interno 13–23 + 00 (stile MUI 24h).
    for (let p = 1; p <= 12; p++) {
      const po = _mfTpPolar(C, C, Ro, p * 30);
      const act = (s.h === p) ? ' act' : '';
      nums += `<text class="tp-num${act}" x="${po.x.toFixed(1)}" y="${po.y.toFixed(1)}">${p}</text>`;
      const innerVal = (p === 12) ? 0 : p + 12;
      const pi = _mfTpPolar(C, C, Ri, p * 30);
      const acti = (s.h === innerVal) ? ' act' : '';
      nums += `<text class="tp-num inner${acti}" x="${pi.x.toFixed(1)}" y="${pi.y.toFixed(1)}">${String(innerVal).padStart(2, '0')}</text>`;
    }
  } else {
    for (let p = 0; p < 12; p++) {
      const val = p * 5;
      const po = _mfTpPolar(C, C, Ro, p * 30);
      const act = (Math.round(s.m / 5) * 5 % 60 === val) ? ' act' : '';
      nums += `<text class="tp-num${act}" x="${po.x.toFixed(1)}" y="${po.y.toFixed(1)}">${String(val).padStart(2, '0')}</text>`;
    }
  }
  // Lancetta: per le ore usa il ring giusto (interno per 0 e 13–23).
  let ang, len;
  if (s.mode === 'hour') {
    ang = (s.h % 12) * 30;
    len = (s.h === 0 || s.h >= 13) ? Ri : Ro;
  } else {
    ang = s.m * 6;
    len = Ro;
  }
  const tip = _mfTpPolar(C, C, len, ang);
  return `<svg viewBox="0 0 ${_MF_TP_VB} ${_MF_TP_VB}" class="mf-tp-dial" role="img">
    <circle class="tp-face" cx="${C}" cy="${C}" r="112"/>
    <line class="tp-hand" x1="${C}" y1="${C}" x2="${tip.x.toFixed(1)}" y2="${tip.y.toFixed(1)}"/>
    <circle class="tp-tip" cx="${tip.x.toFixed(1)}" cy="${tip.y.toFixed(1)}" r="17"/>
    <circle class="tp-hub" cx="${C}" cy="${C}" r="4"/>
    ${nums}
  </svg>`;
}

// Ridisegna solo il quadrante + stati attivi (header/preset/tab) senza
// ricostruire il popup → la digitazione nei campi HH/MM non perde il focus.
function _mfTpDrawDial() {
  const host = _mfTpHost;
  if (!host) return;
  const s = _mfTpState;
  const wrap = host.querySelector('.mf-tp-dialwrap');
  if (wrap) {
    wrap.innerHTML = _mfTpDialSvg();
    const svg = wrap.querySelector('svg');
    if (svg) svg.addEventListener('pointerdown', _mfTpDialHit);
  }
  // Campi HH/MM: aggiorna solo quello NON in focus (l'altro lo sta digitando).
  const hh = host.querySelector('.mf-tp-hh'), mm = host.querySelector('.mf-tp-mm');
  if (hh && document.activeElement !== hh) hh.value = String(s.h).padStart(2, '0');
  if (mm && document.activeElement !== mm) mm.value = String(s.m).padStart(2, '0');
  if (hh) hh.classList.toggle('tp-mode', s.mode === 'hour');
  if (mm) mm.classList.toggle('tp-mode', s.mode === 'minute');
  host.querySelectorAll('.mf-tp-tab').forEach(b => b.classList.toggle('active', b.dataset.mode === s.mode));
  const cur = _mfTpFmt(s.h, s.m);
  host.querySelectorAll('.mf-tp-q').forEach(b => b.classList.toggle('active', b.dataset.t === cur));
}

// Click/tap sul quadrante → calcola valore da angolo (+ raggio per le ore).
function _mfTpDialHit(ev) {
  ev.preventDefault();
  const s = _mfTpState;
  const svg = ev.currentTarget;
  const r = svg.getBoundingClientRect();
  const scale = _MF_TP_VB / r.width;
  const x = (ev.clientX - r.left) * scale - _MF_TP_C;
  const y = (ev.clientY - r.top) * scale - _MF_TP_C;
  let deg = Math.atan2(x, -y) * 180 / Math.PI;   // 0 in alto, orario
  if (deg < 0) deg += 360;
  const dist = Math.hypot(x, y);
  if (s.mode === 'hour') {
    let pos = Math.round(deg / 30) % 12;
    if (pos === 0) pos = 12;
    const inner = dist < 80;          // ring interno = 13–23/00
    s.h = inner ? (pos === 12 ? 0 : pos + 12) : pos;
    _mfTpCommit();
    s.mode = 'minute';                // auto-avanza ai minuti (stile MUI)
    _mfTpDrawDial();
  } else {
    const step = s.step;
    let val = Math.round(deg / 6 / step) * step;
    if (val >= 60) val -= 60;
    s.m = val;
    _mfTpCommit();
    _mfTpDrawDial();
    _mfTpClose(260);   // ora+minuti impostati → chiudi (vedi lancetta atterrare)
  }
}

function _mfTpRender(input) {
  const host = _mfTpEnsureHost();
  const s = _mfTpState;
  s.input = input;
  s.step = Math.max(1, parseInt(input.dataset.timeStep || '5', 10));
  const parsed = _mfTpParse(input.value);
  s.h = parsed ? parsed.h : 9;
  s.m = parsed ? parsed.m : 0;
  s.mode = 'hour';

  const lblH = (window.mfT && mfT('tp.hour')) || 'Ore';
  const lblM = (window.mfT && mfT('tp.minute')) || 'Minuti';
  const lblQ = (window.mfT && mfT('tp.quick')) || 'Rapidi';
  const lblNow = (window.mfT && mfT('tp.now')) || 'Adesso';

  let pills = `<div class="mf-tp-presets-h">${lblQ}</div>`;
  _MF_TP_QUICK.forEach(t => {
    pills += `<button type="button" class="mf-tp-q" data-t="${t}">${t}</button>`;
  });

  host.innerHTML = `
    <div class="mf-tp">
      <div class="mf-tp-head">
        <input class="mf-tp-hh" type="text" inputmode="numeric" maxlength="2" aria-label="${lblH}">
        <span class="mf-tp-colon">:</span>
        <input class="mf-tp-mm" type="text" inputmode="numeric" maxlength="2" aria-label="${lblM}">
        <button type="button" class="mf-tp-now">${lblNow}</button>
      </div>
      <div class="mf-tp-body">
        <div class="mf-tp-dialwrap"></div>
        <div class="mf-tp-presets">${pills}</div>
      </div>
      <div class="mf-tp-tabs">
        <button type="button" class="mf-tp-tab" data-mode="hour">${lblH}</button>
        <button type="button" class="mf-tp-tab" data-mode="minute">${lblM}</button>
      </div>
    </div>`;

  // Header: digitazione diretta nei campi HH/MM.
  const hh = host.querySelector('.mf-tp-hh');
  const mm = host.querySelector('.mf-tp-mm');
  hh.addEventListener('focus', () => { s.mode = 'hour'; _mfTpDrawDial(); });
  mm.addEventListener('focus', () => { s.mode = 'minute'; _mfTpDrawDial(); });
  hh.addEventListener('input', () => {
    const n = parseInt(hh.value.replace(/\D/g, ''), 10);
    if (!isNaN(n) && n <= 23) { s.h = n; _mfTpCommit(); _mfTpDrawDial(); }
  });
  mm.addEventListener('input', () => {
    const n = parseInt(mm.value.replace(/\D/g, ''), 10);
    if (!isNaN(n) && n <= 59) { s.m = n; _mfTpCommit(); _mfTpDrawDial(); }
  });

  // Tab Ore/Minuti.
  host.querySelectorAll('.mf-tp-tab').forEach(b => {
    b.addEventListener('mousedown', (e) => {
      e.preventDefault();
      s.mode = b.dataset.mode;
      _mfTpDrawDial();
    });
  });

  // Preset rapidi.
  host.querySelectorAll('.mf-tp-q').forEach(b => {
    b.addEventListener('mousedown', (e) => {
      e.preventDefault();
      const p = _mfTpParse(b.dataset.t);
      if (p) { s.h = p.h; s.m = p.m; _mfTpCommit(); _mfTpDrawDial(); _mfTpClose(140); }
    });
  });

  // "Adesso" → ora corrente (snap allo step minuti).
  host.querySelector('.mf-tp-now').addEventListener('mousedown', (e) => {
    e.preventDefault();
    const now = new Date();
    s.h = now.getHours();
    s.m = Math.round(now.getMinutes() / s.step) * s.step;
    if (s.m >= 60) { s.m = 0; s.h = (s.h + 1) % 24; }
    _mfTpCommit();
    _mfTpDrawDial();
    _mfTpClose(140);
  });

  _mfTpDrawDial();

  // Posizionamento (sopra/sotto l'input a seconda dello spazio).
  const r = input.getBoundingClientRect();
  host.style.display = 'block';
  const ph = host.offsetHeight;
  const below = window.innerHeight - r.bottom;
  host.style.left = `${Math.max(8, Math.min(window.innerWidth - host.offsetWidth - 8, r.left)) + window.scrollX}px`;
  host.style.top = (below < ph + 12 && r.top > ph + 12)
    ? `${r.top - ph - 4 + window.scrollY}px`
    : `${r.bottom + 4 + window.scrollY}px`;
}

function mfAttachTimePicker(input) {
  if (input._mfTpAttached) return;
  if (input.dataset.noTimePicker === 'true') return;
  input._mfTpAttached = true;
  input.addEventListener('focus', () => _mfTpRender(input));
  input.addEventListener('click', () => _mfTpRender(input));
}

function mfApplyTimePickers(root) {
  root = root || document;
  root.querySelectorAll('input[type="time"]').forEach(mfAttachTimePicker);
  root.querySelectorAll('input[type="datetime-local"]').forEach(mfWrapDateTimeLocal);
}


// Wrappa <input type="datetime-local"> in due input affiancati (date + time)
// per permettere al time-picker custom di operare sul time. Mantiene
// l'originale (hidden) come "verità" che riceve i value combinati e dispatcha
// `input`/`change` come prima → handlers oninput="..." continuano a funzionare.
function mfWrapDateTimeLocal(input) {
  if (input._mfDtAttached) {
    // Già wrappato → ri-allinea i sub-input al value corrente del nascosto
    if (input._mfDtReparse) input._mfDtReparse();
    return;
  }
  if (input.dataset.noMfDt === 'true') return;
  input._mfDtAttached = true;

  const wrap = document.createElement('div');
  wrap.className = 'mf-dt';
  const dateInp = document.createElement('input');
  dateInp.type = 'date';
  dateInp.className = 'form-input mf-dt-date';
  const timeInp = document.createElement('input');
  timeInp.type = 'time';
  timeInp.className = 'form-input mf-dt-time';
  timeInp.step = input.step || '900';

  input.parentNode.insertBefore(wrap, input);
  wrap.appendChild(dateInp);
  wrap.appendChild(timeInp);
  wrap.appendChild(input);
  input.style.display = 'none';

  function parseValue() {
    const v = input.value || '';
    // Formato YYYY-MM-DDTHH:MM[:SS]
    const m = v.match(/^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})/);
    // v3.5.0-alpha.13 — bug timbratura "fine cancellata":
    // non sovrascriviamo i sub-input se contengono già un valore digitato
    // dall'utente. Il bug pre-alpha.13: utente apre modal con punch open
    // (no end), digita data nel sub date, syncBack scrive '' in hidden
    // (perché time è ancora vuoto), poi al focus su time → parseValue legge
    // hidden vuoto → cancellava sia date che time. Patch: se hidden ha un
    // valore valido, riempi solo i sub vuoti; se hidden è vuoto, lascia stare.
    if (m) {
      if (!dateInp.value) dateInp.value = m[1];
      if (!timeInp.value) timeInp.value = m[2];
    }
    // Se hidden vuoto e i sub-input contengono qualcosa: non toccare —
    // l'utente sta digitando, syncBack è già consistente.
  }
  function syncBack() {
    if (dateInp.value && timeInp.value) {
      input.value = `${dateInp.value}T${timeInp.value}`;
    } else {
      input.value = '';
    }
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.dispatchEvent(new Event('change', { bubbles: true }));
  }

  input._mfDtReparse = parseValue;
  parseValue();
  dateInp.addEventListener('change', syncBack);
  dateInp.addEventListener('input', syncBack);
  timeInp.addEventListener('change', syncBack);
  timeInp.addEventListener('input', syncBack);
  // Quando il template setta input.value programmaticamente
  const obs = new MutationObserver(parseValue);
  obs.observe(input, { attributes: true, attributeFilter: ['value'] });
  // value setter non triggera attribute change → polling leggero su focus tab
  // alternativo: hook su Object.defineProperty del prototype. Compromesso:
  // re-parse a ogni focus dei sub-input.
  dateInp.addEventListener('focus', parseValue);
  timeInp.addEventListener('focus', parseValue);

  // Attacca il time-picker custom sul time wrapper
  mfAttachTimePicker(timeInp);
}


// ── Sidebar collapse + tooltip (v3.5.0-alpha.43) ─────────────
// Toggle sidebar collassata/espansa via pulsante in topbar.
// Persistenza in localStorage. Quando collassata: hover 1s su un nav-item
// → tooltip flottante con la label completa (testo nascosto via font-size:0,
// ancora leggibile da textContent).
function mfToggleSidebar() {
  const sb = document.getElementById('sidebar');
  if (!sb) return;
  if (mfIsMobile() || (window.matchMedia && window.matchMedia('(max-width:768px)').matches)) {
    // Mobile: off-canvas via classe .open + backdrop
    const open = !sb.classList.contains('open');
    sb.classList.toggle('open', open);
    const bd = document.getElementById('mf-sidebar-backdrop');
    if (bd) bd.classList.toggle('visible', open);
    return;
  }
  const collapsed = !sb.classList.contains('collapsed');
  sb.classList.toggle('collapsed', collapsed);
  document.body.classList.toggle('sidebar-collapsed', collapsed);
  try { localStorage.setItem('mf_sidebar_collapsed', collapsed ? '1' : '0'); } catch (_) {}
  _mfUpdateSidebarToggleIcon(collapsed);
  // Nascondi tooltip eventuale al toggle
  const tip = document.getElementById('mf-sidebar-tip');
  if (tip) tip.classList.remove('visible');
  if (window.mfHideNavFlyout) window.mfHideNavFlyout();   // α.172.386
}
function mfCloseSidebarMobile() {
  const sb = document.getElementById('sidebar');
  if (sb) sb.classList.remove('open');
  const bd = document.getElementById('mf-sidebar-backdrop');
  if (bd) bd.classList.remove('visible');
}
function _mfUpdateSidebarToggleIcon(collapsed) {
  const wrap = document.getElementById('mf-sidebar-toggle');
  if (!wrap) return;
  const newName = collapsed ? 'panel-left-open' : 'panel-left-close';
  wrap.innerHTML = `<i data-lucide="${newName}"></i>`;
  if (window.mfRenderIcons) window.mfRenderIcons(wrap);
}
function _mfInitSidebarTooltip() {
  let timer = null;
  let tipEl = null;
  function ensureTip() {
    if (tipEl) return tipEl;
    tipEl = document.createElement('div');
    tipEl.id = 'mf-sidebar-tip';
    document.body.appendChild(tipEl);
    return tipEl;
  }
  function show(item) {
    const sb = document.getElementById('sidebar');
    if (!sb || !sb.classList.contains('collapsed')) return;
    const label = (item.textContent || '').trim();
    if (!label) return;
    const t = ensureTip();
    t.textContent = label;
    const rect = item.getBoundingClientRect();
    // Posiziona a destra dell'icona, centrato verticalmente sull'item
    t.style.top = (rect.top + rect.height / 2) + 'px';
    t.style.left = (rect.right + 10) + 'px';
    t.classList.add('visible');
  }
  function hide() {
    if (timer) { clearTimeout(timer); timer = null; }
    if (tipEl) tipEl.classList.remove('visible');
  }
  document.addEventListener('mouseover', (e) => {
    const sb = document.getElementById('sidebar');
    if (!sb || !sb.classList.contains('collapsed')) { hide(); return; }
    const target = e.target.closest && e.target.closest('.nav-item, .sidebar-logo');
    if (!target || !sb.contains(target)) { hide(); return; }
    if (timer) clearTimeout(timer);
    timer = setTimeout(() => show(target), 350);   // α.172.386: era 1s
  });
  document.addEventListener('mouseout', (e) => {
    // Se esci dall'item o dalla sidebar, nascondi
    const target = e.target.closest && e.target.closest('.nav-item, .sidebar-logo');
    if (!target) return;
    const related = e.relatedTarget && e.relatedTarget.closest && e.relatedTarget.closest('.nav-item, .sidebar-logo');
    if (related === target) return;  // movimento interno
    hide();
  });
  // Scroll sidebar → invalida tooltip (l'item potrebbe essersi spostato)
  const sb = document.getElementById('sidebar');
  if (sb) sb.addEventListener('scroll', hide);
}
function _mfInitSidebarFromStorage() {
  const sb = document.getElementById('sidebar');
  if (!sb) return;
  let collapsed = false;
  try { collapsed = localStorage.getItem('mf_sidebar_collapsed') === '1'; } catch (_) {}
  if (collapsed) {
    sb.classList.add('collapsed');
    document.body.classList.add('sidebar-collapsed');
    _mfUpdateSidebarToggleIcon(true);
  }
}
// Scorciatoia tastiera: Ctrl+B (Cmd+B su Mac) → toggle sidebar
function _mfBindSidebarShortcut() {
  document.addEventListener('keydown', (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'b' && !e.shiftKey && !e.altKey) {
      // Skip se utente sta scrivendo in un input/textarea/contenteditable
      const t = e.target;
      if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.isContentEditable)) return;
      e.preventDefault();
      mfToggleSidebar();
    }
  });
}

// ── Content Lockdown popup (TPN) v3.5.0-alpha.172.199 ────────
// Mostrato automaticamente da api() quando un endpoint cloud risponde 403
// content_lockdown. Spiega all'utente PERCHÉ l'azione AI è bloccata + la
// motivazione impostata dall'admin. Singola istanza (rimpiazza la precedente).
function showLockdownPopup(info) {
  info = info || {};
  const esc = (window.escapeHtml || ((s)=>String(s==null?'':s).replace(/[&<>"']/g,
    c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))));
  const vlabel = esc(info.vectorLabel || 'funzione cloud');
  const prev = document.getElementById('mf-lockdown-popup');
  if (prev) prev.remove();
  const ov = document.createElement('div');
  ov.id = 'mf-lockdown-popup';
  ov.style.cssText = 'position:fixed; inset:0; z-index:6000; background:rgba(6,8,15,.62);'
    + 'backdrop-filter:blur(3px); display:flex; align-items:center; justify-content:center; padding:20px;';
  const reasonBlock = info.reason
    ? `<div style="margin-top:12px;padding:10px 13px;background:rgba(0,0,0,.28);border-left:3px solid #f59e0b;border-radius:6px;font-style:italic;color:#fde9c8;">📝 ${esc(info.reason)}</div>`
    : '';
  ov.innerHTML =
    `<div role="alertdialog" aria-modal="true" style="max-width:440px;width:100%;background:linear-gradient(180deg,#1a1d2b,#14161f);border:2px solid #f85149;border-radius:14px;padding:22px 24px;box-shadow:0 18px 50px rgba(0,0,0,.6);color:#e8ecf5;">
      <div style="display:flex;gap:12px;align-items:center;margin-bottom:6px;">
        <div style="font-size:30px;line-height:1;">🔒</div>
        <div style="font-weight:800;font-size:17px;color:#fff;">AI bloccata — Content Lockdown</div>
      </div>
      <div style="font-size:13.5px;line-height:1.5;color:#c9cee0;">
        <b>${vlabel.charAt(0).toUpperCase()+vlabel.slice(1)}</b> è disattivata su questo tenant per
        conformità <b>TPN</b> (nessun dato esce verso il cloud). L'azione richiesta non può procedere
        finché il lockdown è attivo.
      </div>
      ${reasonBlock}
      <div style="margin-top:18px;display:flex;gap:8px;justify-content:flex-end;">
        <button type="button" class="btn btn-ghost btn-sm" id="mf-ld-close">Ho capito</button>
        <button type="button" class="btn btn-primary btn-sm" id="mf-ld-goto">Apri Impostazioni → Sicurezza</button>
      </div>
    </div>`;
  document.body.appendChild(ov);
  const close = () => ov.remove();
  ov.addEventListener('click', (e) => { if (e.target === ov) close(); });
  ov.querySelector('#mf-ld-close').addEventListener('click', close);
  ov.querySelector('#mf-ld-goto').addEventListener('click', () => {
    window.location.href = '/settings#security';
  });
  document.addEventListener('keydown', function onEsc(e){
    if (e.key === 'Escape') { close(); document.removeEventListener('keydown', onEsc); }
  });
}
window.showLockdownPopup = showLockdownPopup;

// v3.5.0-alpha.172.275 — Card collassabili generiche (richiesta Matteo:
// "Risorse assegnate" in Cost Report + riuso in altri modal/card).
// Markup atteso: <div class="card card-collapsible" id="X"><div class="card-title"
// onclick="toggleCardCollapse('X')">Titolo</div><div class="card-collapsible-body">...</div></div>
// Stato persistito per id in localStorage (`mf_card_collapsed_<id>`).
function toggleCardCollapse(cardId) {
  const card = document.getElementById(cardId);
  if (!card) return;
  const collapsed = card.classList.toggle('collapsed');
  try { localStorage.setItem(`mf_card_collapsed_${cardId}`, collapsed ? '1' : '0'); } catch (e) {}
}
window.toggleCardCollapse = toggleCardCollapse;

function _mfInitCollapsibleCards(root) {
  (root || document).querySelectorAll('.card-collapsible[id]').forEach(card => {
    let saved = null;
    try { saved = localStorage.getItem(`mf_card_collapsed_${card.id}`); } catch (e) {}
    if (saved === '1') card.classList.add('collapsed');
  });
}
window.mfInitCollapsibleCards = _mfInitCollapsibleCards;

// ── Auto-init ────────────────────────────────────────────────
document.addEventListener('DOMContentLoaded', () => {
  mfApplySearchable(document);
  mfApplyTimePickers(document);
  _mfInitCollapsibleCards(document);
  _mfInitSidebarFromStorage();
  _mfInitSidebarTooltip();
  _mfBindSidebarShortcut();
  // Quando si apre un modal i select interni potrebbero essere stati ri-popolati
  // dopo il DOMContentLoaded; li ricontrolliamo (idempotente).
  document.addEventListener('click', (e) => {
    const t = e.target;
    if (t && t.matches && (t.matches('[onclick*="openModal"]') || t.closest && t.closest('[onclick*="openModal"]'))) {
      setTimeout(() => { mfApplySearchable(document); mfApplyTimePickers(document); }, 80);
    }
  }, true);
});
