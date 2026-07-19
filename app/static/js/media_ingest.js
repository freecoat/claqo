/**
 * Media Library — Fase 4a: ingest via browsing (associa a consegna ESISTENTE).
 * Vanilla JS, stessi helper globali di media_library.js: api(), openModal(),
 * closeModal(), escapeHtml(), mfT(), toast().
 *
 * Path filesystem possono contenere backslash/apici (Windows): non si
 * interpolano MAI dentro un onclick="..." — solo data-* + delegation.
 */

let _mediaIngestCurrentPath = '';   // '' = roots
let _mediaIngestCurrentVolRoot = ''; // path del volume selezionato (per "Su" che non deve uscire dal volume)
let _mediaIngestSelected = new Map(); // path -> {name, path}
let _mediaIngestSearchDebounce = null;

async function mfMediaIngestOpen() {
  _mediaIngestSelected.clear();
  document.getElementById('media-ingest-checksum').checked = false;
  document.getElementById('media-ingest-project').innerHTML = '<option value=""></option>';
  document.getElementById('media-ingest-search').value = '';
  document.getElementById('media-ingest-deliverable').innerHTML = '<option value=""></option>';
  _mediaIngestRenderSelectedCount();
  openModal('media-ingest-modal');

  try {
    const opt = await api('GET', '/media/api/filters');
    const projSel = document.getElementById('media-ingest-project');
    projSel.innerHTML = '<option value=""></option>' + (opt.projects || []).map(p =>
      `<option value="${p.id}">${escapeHtml((p.code ? p.code + ' — ' : '') + (p.title || ''))}</option>`).join('');
  } catch (e) { console.error('ingest filters', e); }

  try {
    const data = await api('GET', '/media/api/browse?path=');
    const rootSel = document.getElementById('media-ingest-root');
    const roots = data.roots || [];
    rootSel.innerHTML = roots.length
      ? '<option value=""></option>' + roots.map(r =>
          `<option value="${escapeHtml(r.mount_path)}">${escapeHtml(r.name)}</option>`).join('')
      : `<option value="">${escapeHtml(mfT('media.ingest.noVolumes'))}</option>`;
  } catch (e) {
    console.error('ingest roots', e);
    toast(mfT('media.ingest.browseError'), 'error');
  }

  document.getElementById('media-ingest-breadcrumb').textContent = '';
  document.getElementById('media-ingest-up').style.display = 'none';
  document.getElementById('media-ingest-list').innerHTML = '';
  mfMediaIngestLoadDeliv();
}

function mfMediaIngestSelectRoot() {
  const path = document.getElementById('media-ingest-root').value;
  if (!path) return;
  _mediaIngestCurrentVolRoot = path;
  mfMediaIngestBrowse(path);
}

async function mfMediaIngestBrowse(path) {
  let data;
  try {
    data = await api('GET', '/media/api/browse?path=' + encodeURIComponent(path));
  } catch (e) {
    console.error('ingest browse', e);
    toast(mfT('media.ingest.browseError'), 'error');
    return;
  }
  _mediaIngestCurrentPath = data.path;
  document.getElementById('media-ingest-breadcrumb').textContent = data.path;
  const upBtn = document.getElementById('media-ingest-up');
  const canGoUp = data.parent != null && data.path !== _mediaIngestCurrentVolRoot;
  upBtn.style.display = canGoUp ? '' : 'none';
  upBtn.dataset.parent = data.parent || '';
  mfMediaIngestRenderList(data.folders || [], data.files || []);
}

function mfMediaIngestUp() {
  const parent = document.getElementById('media-ingest-up').dataset.parent;
  if (parent) mfMediaIngestBrowse(parent);
}

function mfMediaIngestRenderList(folders, files) {
  const el = document.getElementById('media-ingest-list');
  if (!folders.length && !files.length) {
    el.innerHTML = `<div class="text-sm text-muted" style="padding:14px;">${escapeHtml(mfT('media.ingest.emptyFolder'))}</div>`;
    return;
  }
  const folderRows = folders.map(f => `
    <div class="media-ingest-folder-row" data-path="${escapeHtml(f.path)}"
         style="padding:6px 10px;cursor:pointer;display:flex;align-items:center;gap:8px;" role="button">
      <span>📁</span><span>${escapeHtml(f.name)}</span>
    </div>`).join('');
  const fileRows = files.map(f => {
    const checked = _mediaIngestSelected.has(f.path) ? 'checked' : '';
    return `
    <div class="media-ingest-file-row" style="padding:6px 10px;display:flex;align-items:center;gap:8px;">
      <input type="checkbox" class="media-ingest-file-check" data-path="${escapeHtml(f.path)}"
             data-name="${escapeHtml(f.name)}" ${checked}>
      <span>🎞️</span><span style="flex:1;">${escapeHtml(f.name)}</span>
      <span class="text-muted text-sm">${_mediaIngestFmtSize(f.size)}</span>
    </div>`;
  }).join('');
  el.innerHTML = folderRows + fileRows;

  // Event delegation: niente onclick con path grezzi (backslash/apici Windows).
  el.querySelectorAll('.media-ingest-folder-row').forEach(row => {
    row.addEventListener('click', () => mfMediaIngestBrowse(row.dataset.path));
  });
  el.querySelectorAll('.media-ingest-file-check').forEach(cb => {
    cb.addEventListener('change', () => {
      const path = cb.dataset.path;
      if (cb.checked) _mediaIngestSelected.set(path, {name: cb.dataset.name, path});
      else _mediaIngestSelected.delete(path);
      _mediaIngestRenderSelectedCount();
    });
  });
}

function _mediaIngestFmtSize(bytes) {
  if (!bytes && bytes !== 0) return '';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let v = bytes, i = 0;
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
  return v.toFixed(i === 0 ? 0 : 1) + ' ' + units[i];
}

function _mediaIngestRenderSelectedCount() {
  document.getElementById('media-ingest-selected-count').textContent =
    _mediaIngestSelected.size
      ? mfT('media.ingest.selectedCount').replace('{n}', _mediaIngestSelected.size)
      : '';
}

function mfMediaIngestSearchDebounced() {
  clearTimeout(_mediaIngestSearchDebounce);
  _mediaIngestSearchDebounce = setTimeout(mfMediaIngestLoadDeliv, 300);
}

async function mfMediaIngestLoadDeliv() {
  const pid = document.getElementById('media-ingest-project').value;
  const q = document.getElementById('media-ingest-search').value.trim();
  const params = new URLSearchParams();
  if (pid) params.set('project_id', pid);
  if (q) params.set('q', q);
  let list = [];
  try { list = await api('GET', '/media/api/deliverables?' + params.toString()); }
  catch (e) { console.error('ingest deliv', e); }
  const sel = document.getElementById('media-ingest-deliverable');
  sel.innerHTML = '<option value=""></option>' + list.map(d =>
    `<option value="${d.id}">${escapeHtml((d.project ? d.project.code + ' · ' : '') + d.name + ' [' + d.status + ']')}</option>`).join('');
}

async function mfMediaIngestConfirm() {
  const did = document.getElementById('media-ingest-deliverable').value;
  if (!did) { toast(mfT('media.ingest.pickDeliverable'), 'error'); return; }
  if (!_mediaIngestSelected.size) { toast(mfT('media.ingest.selectFileFirst'), 'error'); return; }

  const fd = new FormData();
  fd.append('deliverable_id', did);
  fd.append('files', JSON.stringify(Array.from(_mediaIngestSelected.values()).map(f => ({path: f.path}))));
  fd.append('compute_checksum', document.getElementById('media-ingest-checksum').checked ? 'true' : 'false');

  try {
    const out = await api('POST', '/media/api/ingest', fd);
    toast(mfT('media.ingest.done')
      .replace('{c}', out.created).replace('{s}', out.skipped_duplicates).replace('{l}', out.linked),
      'success');
    closeModal('media-ingest-modal');
    if (typeof mfMediaLoad === 'function') mfMediaLoad(true);
  } catch (e) {
    console.error('ingest confirm', e);
    toast(mfT('media.ingest.error'), 'error');
  }
}
