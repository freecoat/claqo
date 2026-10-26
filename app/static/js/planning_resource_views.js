/* α.172.300 — Viste risorse salvate — planning_resource_views.js
 *
 * Richiesta di Matteo: "salvare una configurazione di visualizzazione delle
 * risorse (solo conforming, solo color, solo finishing)". Decisioni (26 ott):
 * viste personali con opzione "condividi col team"; una vista ricorda solo
 * le risorse.
 *
 * Una vista NON è un filtro nuovo: sceglierla imposta il filtro Risorsa
 * (multi) della sidebar. Così vale per tutte le viste di /planning (tabella,
 * calendario, settimana, timeline vis e canvas), i chip mostrano quali
 * risorse sono attive e il server filtra già per elenco di risorse.
 *
 * Voci del selettore (#f-res-view):
 *   ''          tutte le risorse (filtro Risorsa vuoto)
 *   'role:X'    automatiche, una per ruolo (dal seed risorse, alfabetiche)
 *   'v:<id>'    salvate: le mie, poi quelle condivise dal team
 * Se i chip cambiano a mano il selettore si riallinea da solo: mostra la
 * vista che corrisponde esattamente, altrimenti "tutte".
 *
 * Riusa da planning_page.js: api, toast, openModal/closeModal, _faGetIds,
 * _faSetIds, onFilterChange, RESOURCES_SEED.
 */

window._rvViews = [];   // dalla /planning/api/resource-views

function _rvT(key, fallback) {
  // mfT restituisce la chiave stessa quando manca la traduzione.
  const t = (typeof mfT === 'function') ? mfT(key) : null;
  return (t && t !== key) ? t : fallback;
}

function _rvSeed() {
  return (typeof RESOURCES_SEED !== 'undefined' && RESOURCES_SEED) ? RESOURCES_SEED : [];
}

function _rvCmp(a, b) {
  return String(a || '').localeCompare(String(b || ''), 'it', { sensitivity: 'base' });
}

// Ruoli presenti fra le risorse, in ordine alfabetico.
function _rvRoles() {
  const roles = new Set(_rvSeed().map(r => (r.role || '').trim()).filter(Boolean));
  return [...roles].sort(_rvCmp);
}

// Risorse di una voce del selettore (solo id ancora presenti nel seed).
function _rvIdsOf(value) {
  const seed = _rvSeed();
  const known = new Set(seed.map(r => r.id));
  if (!value) return [];
  if (value.startsWith('role:')) {
    const role = value.slice(5);
    return seed.filter(r => (r.role || '').trim() === role).map(r => r.id);
  }
  if (value.startsWith('v:')) {
    const v = window._rvViews.find(x => 'v:' + x.id === value);
    return v ? v.resource_ids.filter(id => known.has(id)) : [];
  }
  return [];
}

function _rvSameSet(a, b) {
  if (a.length !== b.length) return false;
  const s = new Set(a);
  return b.every(x => s.has(x));
}

function rvRender() {
  const sel = document.getElementById('f-res-view');
  if (!sel) return;
  const keep = sel.value;
  sel.innerHTML = '';
  const add = (parent, value, label) => {
    const o = document.createElement('option');
    o.value = value;
    o.textContent = label;
    parent.appendChild(o);
    return o;
  };
  add(sel, '', _rvT('plan.rv.all', '— Tutte le risorse —'));
  const roles = _rvRoles();
  if (roles.length) {
    const g = document.createElement('optgroup');
    g.label = _rvT('plan.rv.by_role', 'Per ruolo');
    for (const r of roles) add(g, 'role:' + r, r);
    sel.appendChild(g);
  }
  const mine = window._rvViews.filter(v => v.mine);
  const shared = window._rvViews.filter(v => !v.mine);
  if (mine.length) {
    const g = document.createElement('optgroup');
    g.label = _rvT('plan.rv.mine', 'Le mie viste');
    for (const v of mine) add(g, 'v:' + v.id, v.name + (v.is_shared ? ' 👥' : ''));
    sel.appendChild(g);
  }
  if (shared.length) {
    const g = document.createElement('optgroup');
    g.label = _rvT('plan.rv.shared', 'Condivise dal team');
    for (const v of shared) add(g, 'v:' + v.id, v.name + (v.owner_name ? ' · ' + v.owner_name : ''));
    sel.appendChild(g);
  }
  sel.value = [...sel.options].some(o => o.value === keep) ? keep : '';
  rvSync();
}

// Allinea il selettore ai chip del filtro Risorsa: se le risorse attive sono
// esattamente quelle di una vista la mostra, altrimenti "tutte". La vista
// scelta resta preferita a un'altra identica (es. il ruolo e una salvata).
function rvSync() {
  const sel = document.getElementById('f-res-view');
  if (!sel || typeof _faGetIds !== 'function') return;
  const ids = _faGetIds('resource');
  if (!ids.length) {
    sel.value = '';
  } else if (!(sel.value && _rvSameSet(_rvIdsOf(sel.value), ids))) {
    const match = [...sel.options].find(o => o.value && _rvSameSet(_rvIdsOf(o.value), ids));
    sel.value = match ? match.value : '';
  }
  const v = _rvSelectedView();
  const del = document.getElementById('rv-del-btn');
  if (del) {
    del.disabled = !(v && v.can_edit);
    del.style.opacity = del.disabled ? '0.4' : '';
  }
}

function _rvSelectedView() {
  const sel = document.getElementById('f-res-view');
  const val = sel ? sel.value : '';
  return val.startsWith('v:') ? window._rvViews.find(x => 'v:' + x.id === val) : null;
}

function rvApply(value) {
  if (typeof _faSetIds !== 'function') return;
  _faSetIds('resource', _rvIdsOf(value));
  if (typeof onFilterChange === 'function') onFilterChange();
}

async function rvLoad() {
  try {
    const r = await api('GET', '/planning/api/resource-views');
    window._rvViews = (r && Array.isArray(r.views)) ? r.views : [];
  } catch (_) {
    window._rvViews = [];   // senza viste salvate restano quelle per ruolo
  }
  rvRender();
}

function rvOpenSave() {
  const ids = (typeof _faGetIds === 'function') ? _faGetIds('resource') : [];
  if (!ids.length) {
    toast(_rvT('plan.rv.need_resources',
      'Scegli prima le risorse nel filtro Risorsa (o parti da una vista per ruolo).'), 'info');
    return;
  }
  const cur = _rvSelectedView();
  document.getElementById('rv-count').textContent =
    _rvT('plan.rv.count', 'Risorse selezionate:') + ' ' + ids.length;
  document.getElementById('rv-name').value = cur && cur.can_edit ? cur.name : '';
  document.getElementById('rv-shared').checked = !!(cur && cur.can_edit && cur.is_shared);
  const upd = document.getElementById('rv-update-btn');
  if (cur && cur.can_edit) {
    upd.style.display = '';
    upd.textContent = _rvT('plan.rv.update', 'Aggiorna') + ' «' + cur.name + '»';
  } else {
    upd.style.display = 'none';
  }
  openModal('modal-res-view');
  setTimeout(() => { const n = document.getElementById('rv-name'); if (n) n.focus(); }, 50);
}

async function rvSave(update) {
  const ids = _faGetIds('resource');
  const name = document.getElementById('rv-name').value.trim();
  if (!name) { toast(_rvT('plan.rv.need_name', 'Dai un nome alla vista.'), 'error'); return; }
  const fd = new FormData();
  fd.append('name', name);
  fd.append('resource_ids', ids.join(','));
  fd.append('is_shared', document.getElementById('rv-shared').checked ? '1' : '0');
  const cur = _rvSelectedView();
  try {
    const v = (update && cur)
      ? await api('PUT', '/planning/api/resource-views/' + cur.id, fd)
      : await api('POST', '/planning/api/resource-views', fd);
    closeModal('modal-res-view');
    await rvLoad();
    const sel = document.getElementById('f-res-view');
    if (sel && v && v.id) { sel.value = 'v:' + v.id; rvSync(); }
    toast(_rvT('plan.rv.saved', 'Vista salvata') + ': ' + name, 'success');
  } catch (e) {
    if (!(e && e._toastShown)) toast((e && e.message) || 'Errore salvataggio vista', 'error');
  }
}

async function rvDelete() {
  const v = _rvSelectedView();
  if (!v || !v.can_edit) return;
  if (!confirm(_rvT('plan.rv.confirm_delete', 'Eliminare la vista') + ' «' + v.name + '»?')) return;
  try {
    await api('DELETE', '/planning/api/resource-views/' + v.id);
    await rvLoad();
    toast(_rvT('plan.rv.deleted', 'Vista eliminata'), 'success');
  } catch (e) {
    if (!(e && e._toastShown)) toast((e && e.message) || 'Errore eliminazione vista', 'error');
  }
}

document.addEventListener('DOMContentLoaded', () => { rvLoad(); });
