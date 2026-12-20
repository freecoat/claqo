/* v3.5.0-alpha.172.361 — logica delle finestre del supporto, condivisa da
   elenco supporti (/physical-assets/) e scheda supporto (/physical-assets/{id}).
   La pagina che la include definisce loadAssets() (ricarica dopo un salvataggio). */
const KIND_LABEL = {lto:'LTO', hdd:'HDD', cru:'CRU', bluray:'Blu-Ray', dvd:'DVD', case:'Case', other:'Altro',
                    raid:'RAID', ssd:'SSD', card:mfT('pa.kind.card'), equipment:mfT('pa.kind.equipment')};
const KIND_COLOR = {lto:'#0ea5e9', hdd:'#22c55e', cru:'#f59e0b', bluray:'#a855f7', dvd:'#6366f1', case:'#9ca3af', other:'#6b7280',
                    raid:'#ef4444', ssd:'#14b8a6', card:'#eab308', equipment:'#64748b'};
const COND_LABEL = {unknown:'Sconosciuto', verified:'Verificato', suspect:'Sospetto', degraded:'Degradato', failed:'Fallito'};
const COND_COLOR = {unknown:'#9ca3af', verified:'#3b82f6', suspect:'#f59e0b', degraded:'#f97316', failed:'#ef4444'};

// ── v3.5.0-alpha.172.313 — Archivio supporti (porting Frame MAM, fase 1) ──
const PA_ARCH_TEXT = {           // id input → campo API
  'pa-volume': 'volume', 'pa-master': 'master', 'pa-color': 'color',
  'pa-library': 'library', 'pa-shelf': 'shelf', 'pa-box': 'box', 'pa-custodian-name': 'custodian_name',
  'pa-deposited-by': 'deposited_by', 'pa-deposited-at': 'deposited_at',
  'pa-withdrawn-by': 'withdrawn_by', 'pa-withdrawn-at': 'withdrawn_at',
};
// Allineato a _CLEARABLE_FIELDS in app/routers/physical_assets.py
const PA_CLEARABLE = new Set(['description', 'serial_number', 'manufacturer', 'barcode', 'capacity_gb',
  'used_gb', 'unit_cost', 'notes', 'delivered_at', 'delivered_to', 'courier', 'tracking_number',
  'checksum_md5', 'checksum_xxhash', 'last_verified_at', 'next_verification_due', 'volume', 'library',
  'shelf', 'box', 'master', 'color', 'deposited_by', 'deposited_at', 'withdrawn_by', 'withdrawn_at',
  'custodian_name']);
let _paOrig = {};
let _paLocations = [];

function _paFillProjectSelect(selected) {
  const list = [...(typeof _paProjects !== 'undefined' ? _paProjects : [])]
    .sort((a, b) => (a.code || '').localeCompare(b.code || '', undefined, { sensitivity: 'base' }));
  document.getElementById('pa-project').innerHTML =
    `<option value="0">${escapeHtml(mfT('pa.arch.no_project'))}</option>`
    + list.map(p => `<option value="${p.id}" ${p.id === selected ? 'selected' : ''}>${escapeHtml(p.code)} — ${escapeHtml(p.title || '')}</option>`).join('');
}

async function _paReloadLocations() {
  try { _paLocations = await PaArchive.loadLocations(true); } catch (e) { _paLocations = []; }
  // la pagina può aggiornare i propri filtri (elenco supporti)
  if (typeof window.paOnLocations === 'function') window.paOnLocations(_paLocations);
}

function openReassignFromEdit() {
  const id = parseInt(document.getElementById('pa-id').value);
  if (!id) return;
  PaArchive.openReassignDialog(id, _paOrig.project_id || null, _paProjects, async () => {
    await openEditPhysicalAsset(id);
    loadAssets();
  });
}

async function uploadPaPhotos(input) {
  const id = parseInt(document.getElementById('pa-id').value);
  if (!id || !input.files.length) return;
  try {
    await PaArchive.uploadPhotos(id, input.files);
    input.value = '';
    PaArchive.renderPhotos(document.getElementById('pa-photos-host'), id,
      n => { document.getElementById('pa-photos-count').textContent = n ? `(${n})` : ''; });
    PaArchive.renderHistory(document.getElementById('pa-history-host'), id, document.getElementById('pa-history-filter'));
  } catch (e) { toast(e.message || 'Errore', 'error'); }
}

function openVerifyFromEdit() {
  const id = document.getElementById('pa-id').value;
  if (!id) return;
  openVerifyModal(parseInt(id));
}

function resetPaForm() {
  document.getElementById('pa-id').value = '';
  document.getElementById('pa-modal-title').textContent = 'Nuovo asset fisico';
  document.getElementById('pa-delete-btn').style.display = 'none';
  document.getElementById('pa-verify-btn').style.display = 'none';
  // v3.5.0-alpha.92 — contenuti hidden in new mode (richiede id)
  const cw = document.getElementById('pa-contents-wrap');
  if (cw) cw.style.display = 'none';
  const dw = document.getElementById('pa-deliverables-wrap');
  if (dw) dw.style.display = 'none';
  const fw = document.getElementById('pa-files-wrap');
  if (fw) fw.style.display = 'none';
  ['pa-label','pa-description','pa-serial','pa-manufacturer','pa-barcode',
   'pa-capacity','pa-used','pa-cost','pa-location','pa-delivered-to',
   'pa-delivered-at','pa-courier','pa-tracking','pa-md5','pa-xxhash',
   'pa-last-verified','pa-next-verify','pa-notes',
   'pa-volume','pa-master','pa-color','pa-library','pa-shelf','pa-box','pa-custodian-name',
   'pa-deposited-by','pa-deposited-at','pa-withdrawn-by','pa-withdrawn-at'].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.value = '';
  });
  // v3.5.0-alpha.172.313 — archivio supporti
  _paOrig = {};
  _paFillProjectSelect(null);
  const pSel = document.getElementById('pa-project');
  pSel.disabled = false;
  document.getElementById('pa-reassign-btn').style.display = 'none';
  document.getElementById('pa-location-id').innerHTML = PaArchive.locationOptions(_paLocations, '', true);
  document.getElementById('pa-archive-status').value = 'in_archive';
  ['pa-photos-wrap', 'pa-history-wrap', 'pa-note-btn', 'pa-follow-btn'].forEach(id => { document.getElementById(id).style.display = 'none'; });
  document.getElementById('pa-condition').value = '';
  document.getElementById('pa-kind').value = 'lto';
  document.getElementById('pa-internal').checked = true;
  document.getElementById('pa-delivered').checked = false;
  togglePaDelivery();
}

function togglePaDelivery() {
  document.getElementById('pa-delivery-fields').style.display =
    document.getElementById('pa-delivered').checked ? '' : 'none';
}

function openNewPhysicalAsset() {
  resetPaForm();
  openModal('modal-physical-asset');
}

async function openEditPhysicalAsset(id) {
  if (id && typeof mfSetAIContext === 'function') mfSetAIContext('physical_asset', id, `supporto #${id}`, { modal: 'modal-physical-asset' });   // α.172.390
  resetPaForm();
  try {
    const a = await api('GET', `/physical-assets/api/${id}`);
    document.getElementById('pa-id').value = a.id;
    document.getElementById('pa-modal-title').textContent = 'Modifica asset fisico';
    document.getElementById('pa-delete-btn').style.display = '';
    document.getElementById('pa-verify-btn').style.display = '';
    document.getElementById('pa-kind').value = a.kind || 'lto';
    document.getElementById('pa-label').value = a.label || '';
    document.getElementById('pa-description').value = a.description || '';
    document.getElementById('pa-serial').value = a.serial_number || '';
    document.getElementById('pa-manufacturer').value = a.manufacturer || '';
    document.getElementById('pa-barcode').value = a.barcode || '';
    document.getElementById('pa-capacity').value = a.capacity_gb ?? '';
    document.getElementById('pa-used').value = a.used_gb ?? '';
    document.getElementById('pa-cost').value = a.unit_cost ?? '';
    document.getElementById('pa-condition').value = a.condition || '';
    document.getElementById('pa-location').value = a.location || '';
    document.getElementById('pa-internal').checked = !!a.is_internal_archive;
    document.getElementById('pa-delivered').checked = !!a.is_delivered_external;
    document.getElementById('pa-delivered-to').value = a.delivered_to || '';
    document.getElementById('pa-delivered-at').value = a.delivered_at ? a.delivered_at.substring(0,10) : '';
    document.getElementById('pa-courier').value = a.courier || '';
    document.getElementById('pa-tracking').value = a.tracking_number || '';
    document.getElementById('pa-md5').value = a.checksum_md5 || '';
    document.getElementById('pa-xxhash').value = a.checksum_xxhash || '';
    document.getElementById('pa-last-verified').value = a.last_verified_at ? a.last_verified_at.substring(0,10) : '';
    document.getElementById('pa-next-verify').value = a.next_verification_due || '';
    document.getElementById('pa-notes').value = a.notes || '';
    // v3.5.0-alpha.172.313 — archivio supporti
    for (const [dom, f] of Object.entries(PA_ARCH_TEXT)) document.getElementById(dom).value = a[f] || '';
    document.getElementById('pa-archive-status').value = a.archive_status || 'in_archive';
    document.getElementById('pa-location-id').innerHTML = PaArchive.locationOptions(_paLocations, a.location_id, true);
    _paFillProjectSelect(a.project_id);
    // In modifica il progetto cambia solo con "Riassegna" (motivo obbligatorio, resta nello storico).
    document.getElementById('pa-project').disabled = true;
    document.getElementById('pa-reassign-btn').style.display = '';
    _paOrig = { ...a };
    // v3.5.0-alpha.172.314 — bolla dal supporto: uscita se in sede, entrata se è fuori
    // v3.5.0-alpha.172.317 — "☆ Segui" il supporto
    const fb = document.getElementById('pa-follow-btn');
    fb.style.display = '';
    if (window.MfFollow) MfFollow.mount(fb, 'asset', a.id);
    const nb = document.getElementById('pa-note-btn');
    const dir = a.archive_status === 'out' ? 'in' : 'out';
    nb.href = `/physical-assets/delivery-notes/new?direction=${dir}&asset=${a.id}`;
    nb.textContent = (dir === 'out' ? '⬆ ' : '⬇ ') + mfT(dir === 'out' ? 'dn.new_out' : 'dn.new_in');
    nb.style.display = '';
    document.getElementById('pa-photos-wrap').style.display = '';
    document.getElementById('pa-history-wrap').style.display = '';
    document.getElementById('pa-history-filter').value = '';
    PaArchive.renderPhotos(document.getElementById('pa-photos-host'), a.id,
      n => { document.getElementById('pa-photos-count').textContent = n ? `(${n})` : ''; });
    PaArchive.renderHistory(document.getElementById('pa-history-host'), a.id, document.getElementById('pa-history-filter'));
    togglePaDelivery();
    // v3.5.0-alpha.92 — mostra sezione contenuti solo in edit (richiede asset_id)
    document.getElementById('pa-contents-wrap').style.display = '';
    document.getElementById('pa-contents-history').checked = false;
    document.getElementById('pa-contents-host').textContent = 'Caricamento…';
    document.getElementById('pa-contents-count').textContent = '';
    // audit B: consegne servite da questo asset fisico
    document.getElementById('pa-deliverables-wrap').style.display = '';
    document.getElementById('pa-deliverables-host').textContent = 'Caricamento…';
    document.getElementById('pa-deliverables-count').textContent = '';
    // F4: file sul supporto (membership attive)
    document.getElementById('pa-files-wrap').style.display = '';
    document.getElementById('pa-files-host').textContent = 'Caricamento…';
    document.getElementById('pa-files-count').textContent = '';
    document.getElementById('pa-catalog-file').value = '';
    openModal('modal-physical-asset');
    reloadPaContents();
    reloadPaDeliverables();
    reloadPaFiles();
  } catch(e) { toast(e.message || 'Errore', 'error'); }
}

async function reloadPaContents() {
  const id = document.getElementById('pa-id').value;
  if (!id) return;
  const host = document.getElementById('pa-contents-host');
  const countEl = document.getElementById('pa-contents-count');
  const showHist = document.getElementById('pa-contents-history').checked ? 1 : 0;
  while (host.firstChild) host.removeChild(host.firstChild);
  const loading = document.createElement('div');
  loading.className = 'text-muted'; loading.textContent = 'Caricamento…';
  host.appendChild(loading);
  let rows;
  try {
    rows = await api('GET', `/physical-assets/api/${id}/contents?include_removed=${showHist}`);
  } catch(e) {
    host.removeChild(loading);
    const err = document.createElement('div');
    err.className = 'color-rose'; err.textContent = 'Errore: ' + (e.message || 'sconosciuto');
    host.appendChild(err);
    return;
  }
  host.removeChild(loading);
  const present = rows.filter(r => r.is_present).length;
  const removed = rows.length - present;
  countEl.textContent = `· ${present} presenti${removed ? ` · ${removed} rimossi` : ''}`;
  if (!rows.length) {
    const empty = document.createElement('div');
    empty.className = 'text-muted';
    empty.style.cssText = 'padding:8px 0;text-align:center;font-style:italic;';
    empty.textContent = showHist
      ? 'Nessun materiale mai registrato su questo supporto.'
      : 'Nessun materiale attualmente presente. Spunta "Mostra anche storico rimosso" per vedere i passati.';
    host.appendChild(empty);
    return;
  }
  // Tabella compatta — built via DOM (no innerHTML per XSS-safe)
  const table = document.createElement('table');
  table.className = 'mf-sortable';
  table.style.cssText = 'width:100%;border-collapse:collapse;';
  const thead = document.createElement('thead');
  const trh = document.createElement('tr');
  trh.style.background = 'var(--bg3)';
  ['File','Path','Dim.','Aggiunto','Rimosso'].forEach((t, i) => {
    const th = document.createElement('th');
    th.style.cssText = 'padding:6px 8px;text-align:' + (i === 2 ? 'right' : 'left') + ';';
    th.textContent = t;
    trh.appendChild(th);
  });
  thead.appendChild(trh);
  table.appendChild(thead);
  const tbody = document.createElement('tbody');
  rows.forEach(r => {
    const tr = document.createElement('tr');
    tr.style.cssText = 'border-bottom:1px solid var(--border);' + (r.is_present ? '' : 'opacity:.5;');
    const mkTd = (txt, css) => { const td = document.createElement('td'); td.style.cssText = 'padding:5px 8px;' + (css||''); td.textContent = txt; return td; };
    tr.appendChild(mkTd(r.asset_name || `Asset #${r.asset_id}`, 'font-weight:500;'));
    tr.appendChild(mkTd(r.path_on_media || '—', 'font-family:var(--font-mono);font-size:11px;color:var(--text2);'));
    const size = r.file_size ? (r.file_size > 1e9 ? (r.file_size/1e9).toFixed(1)+' GB' : (r.file_size/1e6).toFixed(1)+' MB') : '—';
    tr.appendChild(mkTd(size, 'font-family:var(--font-mono);font-size:11px;text-align:right;'));
    tr.appendChild(mkTd((r.added_at||'').slice(0,16).replace('T', ' ') || '—', 'font-size:11px;'));
    tr.appendChild(mkTd(r.removed_at ? (r.removed_at).slice(0,16).replace('T', ' ') : (r.is_present ? '—' : '?'),
      'font-size:11px;color:' + (r.removed_at ? 'var(--rose)' : 'var(--text3)') + ';'));
    tbody.appendChild(tr);
  });
  table.appendChild(tbody);
  host.appendChild(table);
}

// audit B — quali deliverable questo asset fisico serve (diretto o via file)
async function reloadPaDeliverables() {
  const id = document.getElementById('pa-id').value;
  if (!id) return;
  const host = document.getElementById('pa-deliverables-host');
  const countEl = document.getElementById('pa-deliverables-count');
  while (host.firstChild) host.removeChild(host.firstChild);
  const loading = document.createElement('div');
  loading.className = 'text-muted'; loading.textContent = 'Caricamento…';
  host.appendChild(loading);
  let rows;
  try {
    rows = await api('GET', `/physical-assets/api/${id}/deliverables`);
  } catch(e) {
    host.removeChild(loading);
    const err = document.createElement('div');
    err.style.color = 'var(--rose)';
    err.textContent = 'Errore: ' + (e.message || 'sconosciuto');
    host.appendChild(err);
    return;
  }
  host.removeChild(loading);
  countEl.textContent = rows.length ? `· ${rows.length}` : '';
  if (!rows.length) {
    const empty = document.createElement('div');
    empty.className = 'text-muted';
    empty.style.cssText = 'padding:8px 0;text-align:center;font-style:italic;';
    empty.textContent = 'Nessuna consegna collegata.';
    host.appendChild(empty);
    return;
  }
  const DLV_STATUS_COLOR_PA = {
    planned: '#94a3b8', in_progress: '#a7b3f9', qc: '#fbbf24',
    delivered: '#22c55e', closed: '#c084fc',
  };
  const DLV_STATUS_LABEL_PA = {
    planned: 'Pianificato', in_progress: 'In lavorazione',
    qc: 'QC', delivered: 'Consegnato', closed: 'Chiuso',
  };
  rows.forEach(r => {
    const row = document.createElement('div');
    row.style.cssText = 'display:flex;align-items:center;gap:8px;padding:6px 0;border-bottom:1px solid var(--border);flex-wrap:wrap;';

    const nameEl = document.createElement('span');
    nameEl.style.cssText = 'flex:1;font-weight:500;min-width:140px;';
    nameEl.textContent = r.name || ('#' + r.deliverable_id);

    const statusBadge = document.createElement('span');
    const sc = DLV_STATUS_COLOR_PA[r.status] || '#6b7280';
    statusBadge.style.cssText = `display:inline-block;padding:1px 7px;border-radius:3px;background:${sc}33;color:${sc};font-size:10px;font-weight:600;`;
    statusBadge.textContent = DLV_STATUS_LABEL_PA[r.status] || r.status;

    const jobEl = document.createElement('span');
    jobEl.className = 'text-xs text-muted';
    jobEl.textContent = r.job_id ? `Job #${r.job_id}` : '';

    const badges = document.createElement('span');
    badges.style.cssText = 'display:inline-flex;gap:4px;';
    (r.link_types || []).forEach(lt => {
      const b = document.createElement('span');
      b.style.cssText = lt === 'diretto'
        ? 'display:inline-block;padding:1px 6px;border-radius:3px;background:rgba(168,85,247,0.18);color:#c084fc;font-size:10px;font-weight:600;'
        : 'display:inline-block;padding:1px 6px;border-radius:3px;background:rgba(107,114,128,0.18);color:#9ca3af;font-size:10px;';
      b.textContent = lt;
      badges.appendChild(b);
    });

    row.appendChild(nameEl);
    row.appendChild(statusBadge);
    row.appendChild(jobEl);
    row.appendChild(badges);
    host.appendChild(row);
  });
}

// F4 — File sul supporto (AssetMembership attive) + restore + catalogo CSV
async function reloadPaFiles() {
  const id = document.getElementById('pa-id').value;
  if (!id) return;
  const host = document.getElementById('pa-files-host');
  const countEl = document.getElementById('pa-files-count');
  while (host.firstChild) host.removeChild(host.firstChild);
  const loading = document.createElement('div');
  loading.className = 'text-muted'; loading.textContent = 'Caricamento…';
  host.appendChild(loading);
  let rows;
  try {
    rows = await api('GET', `/physical-assets/api/${id}/memberships`);
  } catch(e) {
    host.removeChild(loading);
    const err = document.createElement('div');
    err.style.color = 'var(--rose)';
    err.textContent = 'Errore: ' + (e.message || 'sconosciuto');
    host.appendChild(err);
    return;
  }
  host.removeChild(loading);
  countEl.textContent = rows.length ? `· ${rows.length} file` : '';
  if (!rows.length) {
    const empty = document.createElement('div');
    empty.className = 'text-muted';
    empty.style.cssText = 'padding:8px 0;text-align:center;font-style:italic;';
    empty.textContent = 'Nessun file registrato su questo supporto. Carica un catalogo CSV per popolarlo.';
    host.appendChild(empty);
    return;
  }
  rows.forEach(r => {
    const row = document.createElement('div');
    row.style.cssText = 'display:flex;align-items:center;gap:8px;padding:5px 0;border-bottom:1px solid var(--border);';

    const main = document.createElement('div');
    main.style.cssText = 'flex:1;min-width:0;';
    const nameEl = document.createElement('div');
    nameEl.style.cssText = 'font-weight:500;word-break:break-all;';
    nameEl.textContent = r.filename || '(non collegato)';
    if (!r.filename) nameEl.style.color = 'var(--text3)';
    main.appendChild(nameEl);
    if (r.path_on_media) {
      const pathEl = document.createElement('div');
      pathEl.className = 'text-muted';
      pathEl.style.cssText = 'font-family:var(--font-mono);font-size:11px;word-break:break-all;';
      pathEl.textContent = r.path_on_media;
      main.appendChild(pathEl);
    }
    row.appendChild(main);

    const sizeEl = document.createElement('span');
    sizeEl.className = 'text-muted';
    sizeEl.style.cssText = 'font-family:var(--font-mono);font-size:11px;white-space:nowrap;';
    sizeEl.textContent = r.file_size
      ? (r.file_size > 1e9 ? (r.file_size/1e9).toFixed(1)+' GB' : (r.file_size/1e6).toFixed(1)+' MB')
      : '—';
    row.appendChild(sizeEl);

    const dateEl = document.createElement('span');
    dateEl.className = 'text-muted';
    dateEl.style.cssText = 'font-size:11px;white-space:nowrap;';
    dateEl.textContent = r.added_at ? (r.added_at).slice(0,10) : '—';
    row.appendChild(dateEl);

    if (r.asset_id) {
      const btn = document.createElement('button');
      btn.className = 'btn btn-ghost btn-sm';
      btn.title = 'Richiedi restore';
      btn.textContent = '♻️';
      btn.dataset.assetId = r.asset_id;
      btn.onclick = function() { requestRestoreTicket(this.dataset.assetId); };
      row.appendChild(btn);
    }
    host.appendChild(row);
  });
}

async function requestRestoreTicket(assetId) {
  if (!confirm('Creare un ticket di restore per questo file?')) return;
  const fd = new FormData();
  fd.append('kind', 'restore');
  fd.append('asset_id', assetId);
  try {
    await api('POST', '/storage/api/tickets', fd);
    toast('Ticket restore creato', 'success');
  } catch(e) { toast(e.message || 'Errore', 'error'); }
}

async function uploadCatalogCsv(input) {
  const id = document.getElementById('pa-id').value;
  if (!id || !input.files || !input.files.length) return;
  const fd = new FormData();
  fd.append('file', input.files[0]);
  try {
    const res = await api('POST', `/physical-assets/api/${id}/catalog-csv`, fd);
    toast(`Catalogo: ${res.matched} collegati, ${res.orphan} orfani, ${res.skipped} già presenti`, 'success');
    reloadPaFiles();
  } catch(e) {
    toast(e.message || 'Errore caricamento catalogo', 'error');
  } finally {
    input.value = '';
  }
}

async function savePhysicalAsset() {
  const id = document.getElementById('pa-id').value;
  const label = document.getElementById('pa-label').value.trim();
  if (!label) { toast('Etichetta obbligatoria', 'error'); return; }
  const fd = new FormData();
  fd.append('kind', document.getElementById('pa-kind').value);
  fd.append('label', label);
  const fields = {
    description: 'pa-description', serial_number: 'pa-serial',
    manufacturer: 'pa-manufacturer', barcode: 'pa-barcode',
    capacity_gb: 'pa-capacity', used_gb: 'pa-used',
    unit_cost: 'pa-cost', condition: 'pa-condition',
    location: 'pa-location', delivered_to: 'pa-delivered-to',
    courier: 'pa-courier', tracking_number: 'pa-tracking',
    checksum_md5: 'pa-md5', checksum_xxhash: 'pa-xxhash',
    next_verification_due: 'pa-next-verify',
    notes: 'pa-notes',
  };
  // v3.5.0-alpha.172.313 — campi d'archivio (porting Frame MAM)
  for (const [dom_id, api_field] of Object.entries(PA_ARCH_TEXT)) fields[api_field] = dom_id;
  // Un campo vuoto non arriva al server (FastAPI lo legge come "non inviato"):
  // quelli svuotati rispetto all'apertura vanno in clear_fields.
  const clear = [];
  const wasSet = (f) => id && _paOrig[f] !== null && _paOrig[f] !== undefined && _paOrig[f] !== '';
  for (const [api_field, dom_id] of Object.entries(fields)) {
    const v = document.getElementById(dom_id).value.trim();
    if (v !== '') fd.append(api_field, v);
    else if (PA_CLEARABLE.has(api_field) && wasSet(api_field)) clear.push(api_field);
  }
  fd.append('is_internal_archive', document.getElementById('pa-internal').checked ? 'true' : 'false');
  fd.append('is_delivered_external', document.getElementById('pa-delivered').checked ? 'true' : 'false');
  // Date → datetime ISO (yyyy-mm-ddT00:00)
  const dDel = document.getElementById('pa-delivered-at').value;
  if (dDel) fd.append('delivered_at', dDel + 'T00:00');
  else if (wasSet('delivered_at')) clear.push('delivered_at');
  const dLast = document.getElementById('pa-last-verified').value;
  if (dLast) fd.append('last_verified_at', dLast + 'T00:00');
  else if (wasSet('last_verified_at')) clear.push('last_verified_at');
  if (clear.length) fd.append('clear_fields', clear.join(','));
  fd.append('archive_status', document.getElementById('pa-archive-status').value);
  // location: 0 = da assegnare (lo storico registra lo spostamento)
  fd.append('location_id', document.getElementById('pa-location-id').value || '0');
  // progetto: solo in creazione; in modifica passa da "Riassegna"
  if (!id) {
    const pid = document.getElementById('pa-project').value;
    if (pid && pid !== '0') fd.append('project_id', pid);
  }

  try {
    const url = id ? `/physical-assets/api/${id}` : '/physical-assets/api';
    const method = id ? 'PUT' : 'POST';
    const saved = await api(method, url, fd);
    closeModal('modal-physical-asset');
    toast(id ? mfT('arc.it.saved') : mfT('arc.it.created'), 'success');
    // v3.5.0-alpha.172.361 — un supporto nuovo si apre subito nella sua scheda
    if (!id && saved && saved.id) { location.href = `/physical-assets/${saved.id}`; return; }
    loadAssets();
  } catch(e) { toast(e.message || 'Errore salvataggio', 'error'); }
}

async function deletePhysicalAsset() {
  const id = document.getElementById('pa-id').value;
  if (!id) return;
  if (!confirm('Spostare l\'asset nel cestino?')) return;
  try {
    await api('DELETE', `/physical-assets/api/${id}`);
    closeModal('modal-physical-asset');
    toast('Asset spostato nel cestino', 'success');
    loadAssets();
  } catch(e) { toast(e.message || 'Errore', 'error'); }
}

async function restorePhysicalAsset(id) {
  try {
    await api('POST', `/physical-assets/api/${id}/restore`);
    toast('Asset ripristinato', 'success');
    loadAssets();
  } catch(e) { toast(e.message || 'Errore', 'error'); }
}


function openVerifyModal(id) {
  document.getElementById('vfy-asset-id').value = id;
  document.getElementById('vfy-condition').value = 'verified';
  document.getElementById('vfy-interval').value = '12';
  document.getElementById('vfy-notes').value = '';
  openModal('modal-verify');
}

async function submitVerify() {
  const id = document.getElementById('vfy-asset-id').value;
  if (!id) return;
  const fd = new FormData();
  fd.append('condition', document.getElementById('vfy-condition').value);
  fd.append('interval_months', document.getElementById('vfy-interval').value);
  const notes = document.getElementById('vfy-notes').value.trim();
  if (notes) fd.append('notes', notes);
  try {
    await api('POST', `/physical-assets/api/${id}/verify`, fd);
    closeModal('modal-verify');
    toast('Verifica registrata', 'success');
    loadAssets();
    // aggiorna anche il modal di edit se aperto per lo stesso asset
    const editId = document.getElementById('pa-id').value;
    if (editId && parseInt(editId) === parseInt(id)) {
      const a = await api('GET', `/physical-assets/api/${id}`);
      document.getElementById('pa-condition').value = a.condition || '';
      document.getElementById('pa-last-verified').value = a.last_verified_at ? a.last_verified_at.substring(0,10) : '';
      document.getElementById('pa-next-verify').value = a.next_verification_due || '';
    }
  } catch(e) { toast(e.message || 'Errore verifica', 'error'); }
}

// v3.5.0-alpha.72.1 — Batch import + numerazione
function openBatchImportModal() {
  document.getElementById('bt-kind').value = 'lto';
  document.getElementById('bt-count').value = '10';
  ['bt-manuf','bt-cap','bt-loc','bt-cost','bt-desc'].forEach(id => document.getElementById(id).value = '');
  btPreview();
  openModal('modal-batch');
}

async function btPreview() {
  const kind = document.getElementById('bt-kind').value;
  const count = parseInt(document.getElementById('bt-count').value) || 0;
  const host = document.getElementById('bt-preview');
  try {
    const first = await api('GET', `/physical-assets/api/numbering/peek?kind=${kind}&offset=0`);
    const last = await api('GET', `/physical-assets/api/numbering/peek?kind=${kind}&offset=${count-1}`);
    host.textContent = `${first.next_label || '?'} → ${last.next_label || '?'} (${count} asset)`;
  } catch(e) {
    host.textContent = 'Errore anteprima: ' + (e.message || '');
  }
}

async function btSubmit() {
  const fd = new FormData();
  fd.append('kind', document.getElementById('bt-kind').value);
  fd.append('count', document.getElementById('bt-count').value);
  ['bt-manuf','bt-cap','bt-loc','bt-cost','bt-desc'].forEach(id => {
    const v = document.getElementById(id).value.trim();
    if (v) {
      const key = ({'bt-manuf':'manufacturer','bt-cap':'capacity_gb','bt-loc':'location','bt-cost':'unit_cost','bt-desc':'description'})[id];
      fd.append(key, v);
    }
  });
  try {
    const r = await fetch('/physical-assets/api/batch-import', {
      method:'POST', body: fd, credentials:'same-origin',
    });
    if (!r.ok) throw new Error((await r.json()).detail || 'Errore');
    const res = await r.json();
    closeModal('modal-batch');
    toast(`✓ ${res.count} asset creati (${res.assets[0]?.label} → ${res.assets[res.count-1]?.label})`, 'success');
    loadAssets();
  } catch(e) { toast(e.message || 'Errore', 'error'); }
}

let _numConfig = {};
async function openNumberingSettings() {
  try {
    _numConfig = await api('GET', '/physical-assets/api/numbering/config');
  } catch(e) { toast(e.message || 'Errore', 'error'); return; }
  const tbody = document.getElementById('num-tbody');
  while (tbody.firstChild) tbody.removeChild(tbody.firstChild);
  Object.entries(_numConfig).forEach(([kind, cfg]) => {
    const tr = document.createElement('tr');
    const td = (html, isInput) => { const e = document.createElement('td'); e.style.padding = '6px'; if (isInput) e.appendChild(html); else e.textContent = html; tr.appendChild(e); };
    td(kind);
    const pIn = document.createElement('input'); pIn.className = 'form-input';
    pIn.value = cfg.prefix || ''; pIn.dataset.kind = kind; pIn.dataset.field = 'prefix';
    pIn.style.cssText = 'width:120px;font-family:var(--font-mono);';
    td(pIn, true);
    const cIn = document.createElement('input'); cIn.className = 'form-input'; cIn.type = 'number';
    cIn.value = cfg.counter || 1; cIn.dataset.kind = kind; cIn.dataset.field = 'counter';
    cIn.style.cssText = 'width:80px;';
    td(cIn, true);
    const padIn = document.createElement('input'); padIn.className = 'form-input'; padIn.type = 'number';
    padIn.value = cfg.pad || 3; padIn.dataset.kind = kind; padIn.dataset.field = 'pad';
    padIn.min = 0; padIn.max = 8; padIn.style.cssText = 'width:60px;';
    td(padIn, true);
    const preview = (cfg.prefix||'') + String(cfg.counter||1).padStart(cfg.pad||3, '0');
    td(preview);
    tbody.appendChild(tr);
  });
  openModal('modal-numbering');
}

async function numSubmit() {
  const newCfg = {};
  document.querySelectorAll('#num-tbody input').forEach(el => {
    const kind = el.dataset.kind;
    const field = el.dataset.field;
    if (!newCfg[kind]) newCfg[kind] = {};
    newCfg[kind][field] = field === 'prefix' ? el.value : parseInt(el.value) || 0;
  });
  const fd = new FormData();
  fd.append('config', JSON.stringify(newCfg));
  try {
    const r = await fetch('/physical-assets/api/numbering/config', {
      method:'PUT', body: fd, credentials:'same-origin',
    });
    if (!r.ok) throw new Error((await r.json()).detail || 'Errore');
    closeModal('modal-numbering');
    toast('Config numerazione salvata', 'success');
  } catch(e) { toast(e.message || 'Errore', 'error'); }
}

// v3.5.0-alpha.72 — Movimenti / DDT
let _mvCurrentAssetId = null;
const MOV_TYPE_LBL = {
  ingest: '📥 Ingresso',
  outgest: '📤 Uscita',
  transfer: '🔄 Trasferimento',
  return_to_client: '↩️ Restituz. cliente',
  return_from_client: '↪️ Ritorno da cliente',
};

async function openMovementsModal(assetId, assetLabel) {
  _mvCurrentAssetId = assetId;
  document.getElementById('mv-title').textContent = '🚚 Movimenti — ' + assetLabel;
  document.getElementById('mv-form-host').style.display = 'none';
  await mvLoadList();
  openModal('modal-movements');
}

async function mvLoadList() {
  const host = document.getElementById('mv-list-host');
  while (host.firstChild) host.removeChild(host.firstChild);
  const loading = document.createElement('div'); loading.className = 'text-muted'; loading.textContent = 'Caricamento...';
  host.appendChild(loading);
  try {
    const rows = await api('GET', `/physical-assets/api/${_mvCurrentAssetId}/movements`);
    while (host.firstChild) host.removeChild(host.firstChild);
    if (!rows.length) {
      const e = document.createElement('div'); e.className = 'text-muted text-sm';
      e.style.cssText = 'padding:20px;text-align:center;background:var(--bg2);border-radius:6px;';
      e.textContent = 'Nessun movimento registrato.';
      host.appendChild(e); return;
    }
    const tbl = document.createElement('table');
    tbl.style.cssText = 'width:100%;font-size:12px;';
    const thead = document.createElement('thead');
    const trh = document.createElement('tr'); trh.style.color = 'var(--text3)';
    ['DDT','Tipo','Data','Da → A','Colli','Tracking','Stato',''].forEach(h => {
      const th = document.createElement('th'); th.style.padding = '6px';
      th.style.textAlign = (h==='Colli'||h==='Stato'||h==='') ? 'center' : 'left';
      th.textContent = h; trh.appendChild(th);
    });
    thead.appendChild(trh); tbl.appendChild(thead);
    const tbody = document.createElement('tbody');
    rows.forEach(m => {
      const tr = document.createElement('tr'); tr.style.cssText = 'border-bottom:1px solid var(--border);';
      const td = (txt, css) => { const e = document.createElement('td'); e.style.padding = '6px'; if (css) e.style.cssText += ';' + css; e.textContent = txt; tr.appendChild(e); return e; };
      td(m.delivery_note_number || '—', 'font-family:var(--font-mono);');
      td(MOV_TYPE_LBL[m.movement_type] || m.movement_type);
      td((m.movement_date || '').slice(0, 16).replace('T', ' '));
      td((m.from_party || '—') + ' → ' + (m.to_party || '—'));
      td(String(m.package_count || 1), 'text-align:center;');
      td(m.tracking_number || '—');
      const tdState = document.createElement('td'); tdState.style.cssText = 'padding:6px;text-align:center;';
      const sp = document.createElement('span');
      if (m.confirmed_at) { sp.style.color = 'var(--green)'; sp.textContent = '✓ Conf.'; }
      else { sp.style.color = '#fbbf24'; sp.textContent = '⏳ Attesa'; }
      tdState.appendChild(sp); tr.appendChild(tdState);
      const tdAct = document.createElement('td'); tdAct.style.cssText = 'padding:6px;text-align:right;white-space:nowrap;';
      const a1 = document.createElement('a');
      a1.href = `/physical-assets/api/movements/${m.id}/ddt.pdf`;
      a1.target = '_blank'; a1.className = 'btn btn-ghost btn-sm';
      a1.style.fontSize = '11px'; a1.textContent = '📄 PDF';
      tdAct.appendChild(a1);
      if (!m.confirmed_at) {
        const b2 = document.createElement('button');
        b2.className = 'btn btn-ghost btn-sm';
        b2.style.cssText = 'font-size:11px;color:var(--green);margin-left:4px;';
        b2.textContent = '✓ Conferma';
        b2.onclick = () => mvConfirm(m.id);
        tdAct.appendChild(b2);
      }
      tr.appendChild(tdAct);
      tbody.appendChild(tr);
    });
    tbl.appendChild(tbody); host.appendChild(tbl);
  } catch(e) {
    while (host.firstChild) host.removeChild(host.firstChild);
    const err = document.createElement('div'); err.style.color = 'var(--rose)';
    err.textContent = 'Errore: ' + (e.message || '');
    host.appendChild(err);
  }
}

function openNewMovementForm() {
  document.getElementById('mv-form-host').style.display = '';
  document.getElementById('nm-date').value = new Date().toISOString().slice(0, 16);
  document.getElementById('nm-type').value = 'ingest';
  ['nm-ddt','nm-from-party','nm-from-addr','nm-to-party','nm-to-addr',
   'nm-weight','nm-dims','nm-contents','nm-carrier','nm-tracking','nm-notes'].forEach(id => {
    const el = document.getElementById(id); if (el) el.value = '';
  });
  document.getElementById('nm-pkg').value = 1;
}

async function mvSave() {
  const fd = new FormData();
  fd.append('movement_type', document.getElementById('nm-type').value);
  const ddt = document.getElementById('nm-ddt').value.trim();
  if (ddt) fd.append('delivery_note_number', ddt);
  const dt = document.getElementById('nm-date').value;
  if (dt) fd.append('movement_date', dt);
  const fields = [
    ['from_party','nm-from-party'], ['from_address','nm-from-addr'],
    ['to_party','nm-to-party'], ['to_address','nm-to-addr'],
    ['package_count','nm-pkg'], ['total_weight_kg','nm-weight'],
    ['dimensions_lwh_cm','nm-dims'], ['contents_description','nm-contents'],
    ['carrier','nm-carrier'], ['tracking_number','nm-tracking'],
    ['notes','nm-notes'],
  ];
  fields.forEach(([k, id]) => {
    const v = document.getElementById(id).value.trim();
    if (v) fd.append(k, v);
  });
  try {
    const r = await fetch(`/physical-assets/api/${_mvCurrentAssetId}/movements`, {
      method:'POST', body: fd, credentials:'same-origin',
    });
    if (!r.ok) throw new Error((await r.json()).detail || 'Errore');
    const res = await r.json();
    toast('Movimento creato: ' + res.delivery_note_number, 'success');
    document.getElementById('mv-form-host').style.display = 'none';
    await mvLoadList();
    window.open(`/physical-assets/api/movements/${res.id}/ddt.pdf`, '_blank');
  } catch(e) { toast(e.message || 'Errore', 'error'); }
}

async function mvConfirm(mid) {
  const name = prompt('Nome di chi ha firmato la conferma (opzionale):') || '';
  const fd = new FormData();
  if (name.trim()) fd.append('confirmed_by_name', name.trim());
  try {
    const r = await fetch(`/physical-assets/api/movements/${mid}/confirm`, {
      method:'POST', body: fd, credentials:'same-origin',
    });
    if (!r.ok) throw new Error((await r.json()).detail || 'Errore');
    toast('Movimento confermato', 'success');
    await mvLoadList();
    await loadAssets();
  } catch(e) { toast(e.message || 'Errore', 'error'); }
}

// Progetti per le finestre (select progetto, riassegnazione)
let _paClients = [], _paProjects = [];
async function paLoadProjects() {
  try {
    [_paClients, _paProjects] = await Promise.all([
      api('GET', '/planning/api/clients').catch(() => []),
      api('GET', '/projects/api').catch(() => []),
    ]);
  } catch (e) { /* select vuote: le finestre funzionano comunque */ }
}
