/* Claqo — physical_archive.js
   v3.5.0-alpha.172.313 — Archivio supporti (porting Frame MAM, fase 1).
   Condiviso fra /physical-assets (scheda supporto) e /physical-assets/board:
   location interne, "Sposta", riassegnazione progetto, storico, foto.
   Dipende da global.js (api, openModal, closeModal, toast, escapeHtml) e
   i18n.js (mfT). Le modal vengono create una volta sola nel <body>. */
(function () {
  'use strict';
  const T = (k) => (typeof mfT === 'function' ? mfT(k) : k);
  // Escape per testo E attributi (codifica anche " e '); escapeHtml di global.js fa lo stesso.
  const esc = (s) => (typeof escapeHtml === 'function' ? escapeHtml(s)
    : String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])));
  const safeCol = (c) => (/^#[0-9a-fA-F]{3,8}$/.test(c || '') ? c : '#64748b');

  const ARCHIVE_STATUSES = ['in_archive', 'to_return', 'in_use', 'out'];
  const STATUS_COLOR = { in_archive: '#22c55e', to_return: '#f59e0b', in_use: '#3b82f6', out: '#9ca3af' };
  const LOCATION_KINDS = ['reception', 'workroom', 'archive', 'technical', 'other'];
  const PALETTE = ['#2563eb', '#0891b2', '#7c3aed', '#059669', '#d97706', '#dc2626', '#db2777', '#4b5563', '#0d9488', '#9333ea'];

  const statusLabel = (s) => T('pa.arch.st.' + (s || 'in_archive'));
  const kindLabel = (k) => T('pa.arch.lk.' + (k || 'other'));
  const byName = (a, b) => (a.name || '').localeCompare(b.name || '', undefined, { sensitivity: 'base' });

  function statusBadge(s) {
    const st = s || 'in_archive';
    return `<span style="display:inline-block;padding:1px 7px;border-radius:3px;background:${STATUS_COLOR[st] || '#9ca3af'}22;`
      + `color:${STATUS_COLOR[st] || '#9ca3af'};font-size:10.5px;font-weight:600;">${esc(statusLabel(st))}</span>`;
  }
  function locationBadge(name, color) {
    if (!name) return `<span class="text-xs text-muted">📍 ${esc(T('pa.arch.unassigned'))}</span>`;
    return `<span style="display:inline-flex;align-items:center;gap:5px;font-size:12px;">`
      + `<i style="width:9px;height:9px;border-radius:2px;background:${safeCol(color)};display:inline-block;"></i>${esc(name)}</span>`;
  }

  // ── Location (cache per pagina) ─────────────────────────────
  let _locs = null;
  async function loadLocations(force, includeInactive) {
    if (_locs && !force && !includeInactive) return _locs;
    const list = await api('GET', '/physical-assets/archive/api/locations' + (includeInactive ? '?include_inactive=true' : ''));
    if (!includeInactive) _locs = list;
    return list;
  }
  function locationOptions(list, selected, withUnassigned) {
    let h = withUnassigned ? `<option value="">${esc(T('pa.arch.unassigned'))}</option>` : '';
    for (const l of list) h += `<option value="${l.id}" ${String(l.id) === String(selected ?? '') ? 'selected' : ''}>${esc(l.name)}</option>`;
    return h;
  }

  // ── Modal helper ────────────────────────────────────────────
  function ensureModal(id, maxWidth) {
    let el = document.getElementById(id);
    if (el) return el;
    el = document.createElement('div');
    el.className = 'modal-overlay';
    el.id = id;
    el.innerHTML = `<div class="modal" style="max-width:${maxWidth || 560}px;"><div class="modal-header">`
      + `<span class="modal-title"></span><button class="btn btn-ghost btn-icon" data-x>✕</button></div>`
      + `<div class="modal-body"></div><div class="modal-footer"></div></div>`;
    el.querySelector('[data-x]').onclick = () => closeModal(id);
    document.body.appendChild(el);
    return el;
  }

  // ── Sposta (uno o più supporti) ─────────────────────────────
  async function openMoveDialog(ids, opts) {
    opts = opts || {};
    const locs = await loadLocations(true);
    const m = ensureModal('modal-pa-move', 560);
    let dest = opts.preset ?? null;
    m.querySelector('.modal-title').textContent = `${T('pa.arch.move')} · ${ids.length} ${T('pa.arch.items')}`;
    m.querySelector('.modal-body').innerHTML = `
      <label class="form-label">${esc(T('pa.arch.move_to'))}</label>
      <div id="pa-mv-grid" style="display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:6px;">
        ${[{ id: '', name: T('pa.arch.unassigned'), color: '#94a3b8' }, ...locs].map(l => `
          <button type="button" class="btn btn-secondary btn-sm" data-l="${l.id}"
            style="justify-content:flex-start;border-left:4px solid ${safeCol(l.color)};">${esc(l.name)}</button>`).join('')}
      </div>
      <div class="form-group" style="margin-top:12px;"><label class="form-label">${esc(T('pa.arch.note_optional'))}</label>
        <input class="form-input" id="pa-mv-note" placeholder="${esc(T('pa.arch.note_ph'))}"></div>
      <div class="text-xs text-muted">${esc(T('pa.arch.move_hint'))}</div>`;
    m.querySelector('.modal-footer').innerHTML = `
      <button class="btn btn-secondary" data-c>${esc(T('pa.arch.cancel'))}</button>
      <button class="btn btn-primary" data-go disabled>${esc(T('pa.arch.move'))}</button>`;
    const go = m.querySelector('[data-go]');
    const sel = () => {
      m.querySelectorAll('#pa-mv-grid [data-l]').forEach(b => {
        const on = dest !== null && b.dataset.l === String(dest);
        b.classList.toggle('btn-primary', on); b.classList.toggle('btn-secondary', !on);
      });
      go.disabled = dest === null;
    };
    m.querySelectorAll('#pa-mv-grid [data-l]').forEach(b => b.onclick = () => { dest = b.dataset.l; sel(); });
    m.querySelector('[data-c]').onclick = () => closeModal('modal-pa-move');
    go.onclick = async () => {
      go.disabled = true;
      try {
        const r = await moveAssets(ids, dest, m.querySelector('#pa-mv-note').value.trim(), opts.via || 'manual');
        closeModal('modal-pa-move');
        if (opts.onDone) opts.onDone(r);
      } catch (e) { toast(e.message || 'Errore', 'error'); go.disabled = false; }
    };
    sel();
    openModal('modal-pa-move');
  }

  async function moveAssets(ids, locationId, note, via) {
    const fd = new FormData();
    fd.append('asset_ids', ids.join(','));
    if (locationId) fd.append('location_id', locationId);
    if (note) fd.append('note', note);
    fd.append('via', via || 'manual');
    const r = await api('POST', '/physical-assets/archive/api/move', fd);
    let msg = r.moved ? `${r.moved} ${T('pa.arch.moved_n')}` : T('pa.arch.nothing_to_move');
    if (r.skipped_out && r.skipped_out.length) msg += ` · ${r.skipped_out.length} ${T('pa.arch.skipped_out')}`;
    toast(msg, r.moved ? 'success' : 'info');
    return r;
  }

  // ── Gestione location ───────────────────────────────────────
  async function openLocationsManager(onChange) {
    const m = ensureModal('modal-pa-locations', 760);
    m.querySelector('.modal-title').textContent = T('pa.arch.manage_locations');
    m.querySelector('.modal-footer').innerHTML = `<button class="btn btn-secondary" data-c>${esc(T('pa.arch.close'))}</button>`;
    m.querySelector('[data-c]').onclick = () => closeModal('modal-pa-locations');
    const draw = async () => {
      const list = await loadLocations(true, true);
      const kindOpts = (sel) => LOCATION_KINDS.map(k => `<option value="${k}" ${k === sel ? 'selected' : ''}>${esc(kindLabel(k))}</option>`).join('');
      m.querySelector('.modal-body').innerHTML = `
        <p class="text-sm text-muted" style="margin-top:0;">${esc(T('pa.arch.loc_lead'))}</p>
        <div class="table-wrap"><table style="font-size:12.5px;">
          <thead><tr><th>${esc(T('pa.arch.loc_name'))}</th><th>${esc(T('pa.arch.loc_kind'))}</th>
            <th>${esc(T('pa.arch.color'))}</th><th style="width:70px;">${esc(T('pa.arch.order'))}</th>
            <th class="text-right">${esc(T('pa.arch.items'))}</th><th></th></tr></thead>
          <tbody>${list.map(l => `
            <tr data-id="${l.id}" style="${l.is_active ? '' : 'opacity:.5;'}">
              <td><input class="form-input" data-f="name" value="${esc(l.name)}" style="height:30px;">
                <div class="text-xs text-muted mono">${esc(l.code || '')}</div></td>
              <td><select class="form-select" data-f="kind" style="height:30px;">${kindOpts(l.kind)}</select></td>
              <td><input type="color" data-f="color" value="${safeCol(l.color)}" style="width:40px;height:30px;border:none;background:none;"></td>
              <td><input class="form-input" type="number" data-f="sort_order" value="${l.sort_order}" style="height:30px;"></td>
              <td class="text-right">${l.asset_count ?? 0}</td>
              <td style="white-space:nowrap;">
                <button class="btn btn-ghost btn-sm" data-save>${esc(T('pa.arch.save'))}</button>
                <button class="btn btn-ghost btn-sm" data-toggle>${esc(T(l.is_active ? 'pa.arch.deactivate' : 'pa.arch.reactivate'))}</button>
                <a class="btn btn-ghost btn-sm" target="_blank" rel="noopener" title="${esc(T('scan.loc_label_hint'))}"
                   href="/physical-assets/archive/api/locations/${Number(l.id)}/label.png">🏷 QR</a>
              </td>
            </tr>`).join('')}</tbody></table></div>
        <div style="display:flex;gap:8px;align-items:flex-end;margin-top:12px;flex-wrap:wrap;">
          <div class="form-group" style="flex:2;margin:0;"><label class="form-label">${esc(T('pa.arch.new_location'))}</label>
            <input class="form-input" id="pa-loc-new-name" placeholder="${esc(T('pa.arch.loc_name'))}"></div>
          <div class="form-group" style="flex:1;margin:0;"><label class="form-label">${esc(T('pa.arch.loc_kind'))}</label>
            <select class="form-select" id="pa-loc-new-kind">${kindOpts('workroom')}</select></div>
          <input type="color" id="pa-loc-new-color" value="${PALETTE[list.length % PALETTE.length]}" style="width:40px;height:34px;border:none;background:none;">
          <button class="btn btn-primary btn-sm" id="pa-loc-add">${esc(T('pa.arch.add'))}</button>
        </div>`;
      m.querySelectorAll('tr[data-id]').forEach(tr => {
        const id = tr.dataset.id;
        const loc = list.find(l => String(l.id) === id);
        tr.querySelector('[data-save]').onclick = async () => {
          const fd = new FormData();
          tr.querySelectorAll('[data-f]').forEach(i => fd.append(i.dataset.f, i.value));
          try { await api('PUT', `/physical-assets/archive/api/locations/${id}`, fd); toast(T('pa.arch.saved'), 'success'); await draw(); onChange && onChange(); }
          catch (e) { toast(e.message || 'Errore', 'error'); }
        };
        tr.querySelector('[data-toggle]').onclick = async () => {
          try {
            if (loc.is_active) await api('DELETE', `/physical-assets/archive/api/locations/${id}`);
            else { const fd = new FormData(); fd.append('is_active', 'true'); await api('PUT', `/physical-assets/archive/api/locations/${id}`, fd); }
            await draw(); onChange && onChange();
          } catch (e) { toast(e.message || 'Errore', 'error'); }
        };
      });
      m.querySelector('#pa-loc-add').onclick = async () => {
        const name = m.querySelector('#pa-loc-new-name').value.trim();
        if (!name) { m.querySelector('#pa-loc-new-name').focus(); return; }
        const fd = new FormData();
        fd.append('name', name);
        fd.append('kind', m.querySelector('#pa-loc-new-kind').value);
        fd.append('color', m.querySelector('#pa-loc-new-color').value);
        try { await api('POST', '/physical-assets/archive/api/locations', fd); await draw(); onChange && onChange(); }
        catch (e) { toast(e.message || 'Errore', 'error'); }
      };
    };
    await draw();
    openModal('modal-pa-locations');
  }

  // ── Riassegna progetto ──────────────────────────────────────
  async function openReassignDialog(assetId, currentProjectId, projects, onDone) {
    const m = ensureModal('modal-pa-reassign', 520);
    const sorted = [...(projects || [])].sort((a, b) => (a.code || '').localeCompare(b.code || '', undefined, { sensitivity: 'base' }));
    m.querySelector('.modal-title').textContent = T('pa.arch.reassign');
    m.querySelector('.modal-body').innerHTML = `
      <div class="form-group"><label class="form-label">${esc(T('pa.arch.project'))}</label>
        <select class="form-select" id="pa-ra-project">
          <option value="0">${esc(T('pa.arch.no_project'))}</option>
          ${sorted.map(p => `<option value="${p.id}" ${p.id === currentProjectId ? 'selected' : ''}>${esc(p.code)} — ${esc(p.title || '')}</option>`).join('')}
        </select></div>
      <div class="form-group"><label class="form-label">${esc(T('pa.arch.reason'))} *</label>
        <input class="form-input" id="pa-ra-reason" placeholder="${esc(T('pa.arch.reason_ph'))}"></div>
      <div class="text-xs text-muted">${esc(T('pa.arch.reassign_hint'))}</div>`;
    m.querySelector('.modal-footer').innerHTML = `
      <button class="btn btn-secondary" data-c>${esc(T('pa.arch.cancel'))}</button>
      <button class="btn btn-primary" data-go>${esc(T('pa.arch.reassign'))}</button>`;
    m.querySelector('[data-c]').onclick = () => closeModal('modal-pa-reassign');
    m.querySelector('[data-go]').onclick = async () => {
      const reason = m.querySelector('#pa-ra-reason').value.trim();
      if (!reason) { toast(T('pa.arch.reason_required'), 'error'); m.querySelector('#pa-ra-reason').focus(); return; }
      const fd = new FormData();
      fd.append('project_id', m.querySelector('#pa-ra-project').value);
      fd.append('reason', reason);
      try {
        const r = await api('POST', `/physical-assets/archive/api/${assetId}/reassign-project`, fd);
        closeModal('modal-pa-reassign');
        toast(T('pa.arch.saved'), 'success');
        onDone && onDone(r);
      } catch (e) { toast(e.message || 'Errore', 'error'); }
    };
    openModal('modal-pa-reassign');
  }

  // ── Storico ─────────────────────────────────────────────────
  const EV_ICON = { location: '⇄', project: 'P', movement: '⇅', photo: '📷', verify: '✓', created: '＋', copy: '⧉', contents: '▤' };
  async function renderHistory(host, assetId, filterSel) {
    host.textContent = '…';
    let ev = [];
    try { ev = await api('GET', `/physical-assets/archive/api/${assetId}/history`); }
    catch (e) { host.innerHTML = `<span style="color:var(--rose);">${esc(e.message)}</span>`; return; }
    const draw = () => {
      const f = filterSel ? filterSel.value : '';
      const rows = ev.filter(e => !f || e.kind === f).slice(0, 120);
      host.innerHTML = rows.length ? `<ul style="list-style:none;margin:0;padding:0;">${rows.map(e => `
        <li style="display:flex;gap:10px;padding:6px 0;border-bottom:1px solid var(--border);">
          <span style="width:22px;height:22px;flex-shrink:0;border-radius:50%;background:var(--bg3);display:inline-flex;align-items:center;justify-content:center;font-size:11px;">${EV_ICON[e.kind] || '•'}</span>
          <div style="min-width:0;"><div>${e.delivery_note_id
              ? `<a href="/physical-assets/delivery-notes/${Number(e.delivery_note_id)}" style="color:var(--indigo2);">${esc(e.title)}</a>`
              : e.copy_id
                ? `<a href="/physical-assets/copies/?copy=${Number(e.copy_id)}" style="color:var(--indigo2);">${esc(e.title)}</a>`
                : esc(e.title)}</div>
            <div class="text-xs text-muted">${e.ts ? new Date(e.ts).toLocaleString() : ''}${e.detail ? ' · ' + esc(e.detail) : ''}</div></div>
        </li>`).join('')}</ul>` : `<span class="text-muted">${esc(T('pa.arch.no_events'))}</span>`;
    };
    if (filterSel) filterSel.onchange = draw;
    draw();
  }

  // ── Foto ────────────────────────────────────────────────────
  async function renderPhotos(host, assetId, onCount) {
    host.textContent = '…';
    let list = [];
    try { list = await api('GET', `/physical-assets/archive/api/${assetId}/photos`); }
    catch (e) { host.innerHTML = `<span style="color:var(--rose);">${esc(e.message)}</span>`; return; }
    if (onCount) onCount(list.length);
    host.innerHTML = list.length ? `<div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(110px,1fr));gap:8px;">${list.map(p => `
      <div style="position:relative;">
        <a href="${p.url}" target="_blank" rel="noopener"><img src="${p.url}" alt="" loading="lazy"
          style="width:100%;height:90px;object-fit:cover;border-radius:6px;border:1px solid var(--border);"></a>
        <button class="btn btn-ghost btn-icon btn-sm" data-del="${p.id}" title="✕"
          style="position:absolute;top:2px;right:2px;background:rgba(0,0,0,.55);color:#fff;">✕</button>
        <div class="text-xs text-muted" style="margin-top:2px;">${p.taken_at ? new Date(p.taken_at).toLocaleDateString() : ''}${p.author_name ? ' · ' + esc(p.author_name) : ''}</div>
      </div>`).join('')}</div>` : `<span class="text-muted">${esc(T('pa.arch.no_photos'))}</span>`;
    host.querySelectorAll('[data-del]').forEach(b => b.onclick = async () => {
      if (!confirm(T('pa.arch.delete_photo_confirm'))) return;
      try { await api('DELETE', `/physical-assets/archive/api/photos/${b.dataset.del}`); renderPhotos(host, assetId, onCount); }
      catch (e) { toast(e.message || 'Errore', 'error'); }
    });
  }
  async function uploadPhotos(assetId, fileList) {
    if (!fileList || !fileList.length) return;
    const fd = new FormData();
    for (const f of fileList) fd.append('files', f);
    await api('POST', `/physical-assets/archive/api/${assetId}/photos`, fd);
  }

  window.PaArchive = {
    ARCHIVE_STATUSES, STATUS_COLOR, LOCATION_KINDS, safeCol, byName,
    statusLabel, statusBadge, locationBadge, kindLabel,
    loadLocations, locationOptions, openMoveDialog, moveAssets, openLocationsManager,
    openReassignDialog, renderHistory, renderPhotos, uploadPhotos,
  };
})();
