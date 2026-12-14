/* v3.5.0-alpha.172.371 — Media: caricamento file.
 *
 * Era nell'Asset Library (/dam), confluita nella pagina Media (Matteo 14/12:
 * "tutti i file vanno da una parte, tutti i supporti da un'altra"). Usa lo
 * stesso endpoint di prima, /dam/api/assets/upload (permesso edit_planning_all).
 */
(function () {
  const T = k => mfT(k);
  const E = s => escapeHtml(s == null ? '' : String(s));
  let FILES = [];
  let jobsLoaded = false;

  const fmt = b => (typeof _mediaFmtSize === 'function' ? _mediaFmtSize(b) : String(b));

  function draw() {
    const list = document.getElementById('media-up-list');
    list.innerHTML = FILES.map(f => `<div style="display:flex;gap:8px;padding:2px 0;">
      <span style="flex:1;min-width:0;overflow-wrap:anywhere;">${E(f.name)}</span>
      <span class="text-muted">${E(fmt(f.size))}</span></div>`).join('');
  }

  async function loadJobs() {
    if (jobsLoaded) return;
    try {
      const jobs = await api('GET', '/planning/api/jobs');
      const sel = document.getElementById('media-up-job');
      const first = sel.querySelector('option').outerHTML;
      jobs.sort((a, b) => String(a.code || '').localeCompare(String(b.code || ''), undefined, { sensitivity: 'base' }));
      sel.innerHTML = first + jobs.map(j => `<option value="${E(j.id)}">${E((j.code ? j.code + ' — ' : '') + (j.title || ''))}</option>`).join('');
      jobsLoaded = true;
    } catch (e) { console.error('media upload jobs', e); }
  }

  window.mfMediaUploadOpen = function () {
    FILES = [];
    draw();
    document.getElementById('media-up-input').value = '';
    loadJobs();
    openModal('media-upload-modal');
    if (window.lucide) lucide.createIcons();
  };

  window.mfMediaUploadPick = function (list) {
    FILES = FILES.concat([...list]);
    draw();
  };

  window.mfMediaUploadGo = async function () {
    if (!FILES.length) { toast(T('media.up.none'), 'error'); return; }
    const btn = document.getElementById('media-up-go');
    btn.disabled = true;
    const job = document.getElementById('media-up-job').value;
    const tags = document.getElementById('media-up-tags').value.trim();
    const desc = document.getElementById('media-up-desc').value.trim();
    let ok = 0;
    const failed = [];
    for (const f of FILES) {
      const fd = new FormData();
      fd.append('file', f);
      if (job) fd.append('job_id', job);
      if (tags) fd.append('tags', tags);
      if (desc) fd.append('description', desc);
      try {
        const res = await fetch('/dam/api/assets/upload', { method: 'POST', body: fd, credentials: 'same-origin' });
        if (res.ok) ok++; else failed.push(f.name);
      } catch (e) { failed.push(f.name); }
    }
    btn.disabled = false;
    if (failed.length) toast(T('media.up.failed').replace('{names}', failed.join(', ')), 'error');
    if (ok) {
      toast(T('media.up.done').replace('{n}', ok), 'success');
      closeModal('media-upload-modal');
      mfMediaLoad(true);
    }
  };

  document.addEventListener('DOMContentLoaded', () => {
    const drop = document.getElementById('media-up-drop');
    if (!drop) return;
    ['dragenter', 'dragover'].forEach(ev => drop.addEventListener(ev, e => { e.preventDefault(); drop.classList.add('over'); }));
    ['dragleave', 'drop'].forEach(ev => drop.addEventListener(ev, e => { e.preventDefault(); drop.classList.remove('over'); }));
    drop.addEventListener('drop', e => { if (e.dataTransfer && e.dataTransfer.files) mfMediaUploadPick(e.dataTransfer.files); });
  });
})();
