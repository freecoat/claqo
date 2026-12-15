/* v3.5.0-alpha.172.364 — Media Library: scheda asset leggibile e report.
 *
 * Matteo: "Quando clicco su un asset il nome viene troncato, la leggibilità è
 * bassissima. Dammi più funzioni e fammi esportare anche un CSV o un documento
 * simile a un report yoyotta". Sostituisce mfMediaOpenDetail di
 * media_library.js (caricato prima) e aggiunge la finestra "Esporta report".
 */
(function () {
  const T = k => mfT(k);
  const E = s => escapeHtml(s == null ? '' : String(s));
  let CUR = null;          // dettaglio aperto
  let PM = null;           // scelta progetti nella scheda

  const fmtDur = s => { if (!s) return ''; s = Math.round(s); const p = n => String(n).padStart(2, '0'); return p(Math.floor(s / 3600)) + ':' + p(Math.floor(s % 3600 / 60)) + ':' + p(s % 60); };
  const fmtDate = s => s ? new Date(s.endsWith('Z') || s.includes('+') ? s : s + 'Z').toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' }) : '';

  function techRows(d) {
    const t = d.tech_specs_json || {}, c = t.container || {}, v = t.video || {}, au = t.audio || [];
    const rows = [
      ['mr.c_format', (c.format || '').split(',')[0].toUpperCase()],
      ['mr.c_vcodec', (v.codec || '').toUpperCase()],
      ['mr.c_res', v.width && v.height ? v.width + '×' + v.height : ''],
      ['mr.c_fps', v.framerate || ''],
      ['mr.c_duration', fmtDur(c.duration_sec || v.duration_sec)],
      ['mld.pixfmt', v.pixel_format || ''],
      ['mld.bitrate', c.bitrate_kbps ? (c.bitrate_kbps / 1000).toFixed(1).replace('.', ',') + ' Mb/s' : ''],
    ];
    au.forEach((a, i) => rows.push([i ? '' : 'mr.c_audio',
      [String(a.codec || '').toUpperCase(), a.channels ? a.channels + 'ch' : '', a.sample_rate ? (a.sample_rate / 1000) + ' kHz' : ''].filter(Boolean).join(' · ')]));
    return rows.filter(r => r[1]);
  }

  function kv(label, html) { return html ? `<dt>${E(label)}</dt><dd>${html}</dd>` : ''; }

  // α.372 — elenco supporti della scheda file
  function supportsHtml(d, can) {
    const all = d.supports || [];
    const now = all.filter(s => s.present), past = all.filter(s => !s.present);
    const row = s => `<li class="${s.present ? '' : 'gone'}">
        <a href="/physical-assets/${Number(s.physical_asset_id)}">${E(s.label || '')}</a>
        ${s.volume && s.volume !== s.label ? `<span class="mld-muted">${E(s.volume)}</span>` : ''}
        ${s.kind ? `<span class="mld-chip">${E(String(s.kind).toUpperCase())}</span>` : ''}
        ${s.path_on_media ? `<code class="mld-mono">${E(s.path_on_media)}</code>` : ''}
        <span class="mld-muted mld-when">${E(s.present ? T('media.sup.since').replace('{d}', fmtDate(s.added_at))
                                                       : T('media.sup.removedOn').replace('{d}', fmtDate(s.removed_at)))}</span>
        ${s.present && can ? `<button class="mld-x" data-act="sup-rm" data-pa="${Number(s.physical_asset_id)}" data-m="${Number(s.membership_id)}" title="${E(T('media.sup.remove'))}"><i data-lucide="x"></i></button>` : ''}
      </li>`;
    return `<h4>${E(T('media.sup.title'))} ${can ? `<button class="mld-link mf-manage" data-act="sup-add">${E(T('media.sup.add'))}</button>` : ''}</h4>
      <div class="mld-pick" id="mld-sup-pick" hidden>
        <input class="form-input" id="mld-sup-q" autocomplete="off" placeholder="${E(T('media.sup.searchPh'))}">
        <ul class="mld-sup-list" id="mld-sup-res"></ul>
      </div>
      ${now.length ? `<ul class="mld-sup-list">${now.map(row).join('')}</ul>` : `<p class="mld-none">${E(T('media.sup.none'))}</p>`}
      ${past.length ? `<details class="mld-sup-past"><summary>${E(T('media.sup.history').replace('{n}', past.length))}</summary>
        <ul class="mld-sup-list">${past.map(row).join('')}</ul></details>` : ''}`;
  }

  // α.373 — ciclo di vita: copia online dopo LTO, eliminazione con scheda conservata
  function lifeHtml(d, can) {
    const out = [];
    const p = d.online_proposal;
    if (p) {
      const ck = { match: 'media.life.ckMatch', mismatch: 'media.life.ckMismatch', unknown: 'media.life.ckUnknown' }[p.checksum];
      out.push(`<div class="mld-life warn">
        <div>${E(p.tape ? T('media.life.archivedOn').replace('{tape}', p.tape.label).replace('{d}', fmtDate(p.archived_at))
                        : T('media.life.noTape').replace('{d}', fmtDate(p.archived_at)))}
          ${p.tape ? ` <span class="mld-muted">${E(T(ck))}</span>` : ''}</div>
        ${can ? `<div class="mld-row"><b>${E(T('media.life.ask'))}</b>
          ${p.can_remove ? `<button class="btn btn-primary btn-sm" data-act="online-remove">${E(T('media.life.removeBtn'))}</button>` : ''}
          <button class="btn btn-secondary btn-sm" data-act="online-keep">${E(T('media.life.keepBtn'))}</button></div>
          <div class="mld-muted">${E(T('media.life.noDelete'))}</div>` : ''}
      </div>`);
    } else if (d.online_decision) {
      const od = d.online_decision;
      out.push(`<div class="mld-life"><span class="mld-muted">${E(T(od.decision === 'removed' ? 'media.life.removed' : 'media.life.kept')
        .replace('{by}', od.by || '—').replace('{d}', fmtDate(od.at)))}</span></div>`);
    }
    const r = d.removal;
    if (r && (r.status === 'requested' || r.status === 'approved')) {
      out.push(`<div class="mld-life danger">
        <div><b>${E(T('media.life.requested').replace('{by}', r.requested_by || '—').replace('{d}', fmtDate(r.created_at)))}</b></div>
        <div>${E(T('media.life.reason'))}: ${E(r.reason || '')}</div>
        <div class="mld-muted">${E(r.status === 'approved' ? T('media.life.approved').replace('{by}', r.approved_by || '—') : T('media.life.waiting'))}</div>
        <div class="mld-row">
          ${r.can_approve ? `<button class="btn btn-primary btn-sm" data-act="del-approve" data-rid="${Number(r.id)}">${E(T('media.life.approve'))}</button>
            <button class="btn btn-secondary btn-sm" data-act="del-reject" data-rid="${Number(r.id)}">${E(T('media.life.reject'))}</button>` : ''}
          ${r.can_done ? `<button class="btn btn-primary btn-sm" data-act="del-done" data-rid="${Number(r.id)}">${E(T('media.life.markDone'))}</button>` : ''}
          ${r.can_verify ? `<button class="btn btn-secondary btn-sm" data-act="del-verify" data-rid="${Number(r.id)}">${E(T('media.life.verify'))}</button>` : ''}
          ${r.can_cancel ? `<button class="btn btn-ghost btn-sm" data-act="del-cancel" data-rid="${Number(r.id)}">${E(T('media.life.cancel'))}</button>` : ''}
        </div></div>`);
    } else if (r && r.status === 'done') {
      out.push(`<div class="mld-life"><div>${E(T('media.life.deleted').replace('{d}', fmtDate(r.closed_at)).replace('{by}', r.closed_by || r.approved_by || '—'))}</div>
        <div class="mld-muted">${E(T('media.life.reason'))}: ${E(r.reason || '')}</div>
        ${d.purge_on ? `<div class="mld-muted">${E(T('media.life.purgeOn').replace('{d}', fmtDate(d.purge_on)))}</div>` : ''}</div>`);
    }
    if (d.can_delete && d.content_state !== 'deleted' && !(r && (r.status === 'requested' || r.status === 'approved'))) {
      out.push(`<div class="mld-life-del" id="mld-del-form" hidden>
        <textarea id="mld-del-reason" class="form-input" rows="2" placeholder="${E(T('media.life.reasonPh'))}"></textarea>
        <div class="mld-row"><button class="btn btn-danger btn-sm" data-act="del-send">${E(T('media.life.send'))}</button>
        <span class="mld-muted">${E(T('media.life.deleteHint'))}</span></div></div>`);
    }
    return out.join('');
  }

  let supTimer = null;
  async function supSearch() {
    const q = document.getElementById('mld-sup-q').value.trim();
    const ul = document.getElementById('mld-sup-res');
    if (q.length < 2) { ul.innerHTML = ''; return; }
    let rows;
    try { rows = await api('GET', `/physical-assets/api?limit=15&q=${encodeURIComponent(q)}`); }
    catch (e) { ul.innerHTML = `<li>${E(e.message)}</li>`; return; }
    rows = Array.isArray(rows) ? rows : (rows.rows || rows.items || []);
    ul.innerHTML = rows.length ? rows.map(p => `<li class="pick" data-act="sup-pick" data-pa="${Number(p.id)}">
        <b>${E(p.label || '')}</b> ${p.volume ? `<span class="mld-muted">${E(p.volume)}</span>` : ''}
        ${p.kind ? `<span class="mld-chip">${E(String(p.kind).toUpperCase())}</span>` : ''}</li>`).join('')
      : `<li class="mld-muted">${E(T('media.sup.noResults'))}</li>`;
  }

  window.mfMediaOpenDetail = async function (key) {
    // ?open=digital:ID arriva anche per file fuori dalla pagina caricata
    const km = /^(digital):(\d+)$/.exec(key || '');
    const r = _mediaRowIndex[key] || (km ? { nature: km[1], id: Number(km[2]) } : null);
    if (!r) return;
    let d;
    try { d = await api('GET', `/media/api/asset/${r.nature}/${r.id}`); }
    catch (e) { toast(T('media.loadError'), 'error'); return; }
    CUR = Object.assign({ key }, d);
    const dig = d.nature === 'digital';
    const type = dig ? (d.asset_type || '') : (d.physical_kind || '').toUpperCase();
    document.getElementById('media-detail-title').textContent = d.name || '';

    const path = d.rel_path || (d.storage && d.storage.path) || '';
    const tech = techRows(d);
    const deliv = (d.deliverables || []).length ? `<table class="mld-table"><tbody>${d.deliverables.map(x => `
        <tr class="${x.superseded ? 'sup' : ''}"><td><b>${E(x.job || '')}</b></td><td>${E(x.status || '')}</td>
        <td>${E(x.section_label || '—')}</td><td>${E(x.broadcaster || '—')}</td>
        <td>${x.superseded ? '<span class="badge">' + E(T('media.superseded')) + '</span>' : ''}</td></tr>`).join('')}</tbody></table>`
      : `<p class="mld-none">${E(T('mld.no_deliv'))}</p>`;
    const flags = d.flags || {};
    const can = typeof mfMediaCan === 'function' && mfMediaCan('manage');
    const st = d.content_state || 'online';

    document.getElementById('media-detail-body').innerHTML = `
      <div class="mld-chips">
        <span class="md-st ${E(st)}">${E(T('media.avail.' + st))}</span>
        ${type ? `<span class="mld-chip">${E(type)}</span>` : ''}
        ${d.media_count ? `<span class="mld-chip" title="${E(T('media.onMediaTip'))}">📼 ${E(T('media.onMedia').replace('{n}', d.media_count))}</span>` : ''}
        <span class="mld-chip">${E(_mediaFmtSize(d.size_bytes))}</span>
        ${flags.internal_archive ? `<span class="mld-chip on">${E(T('media.fltArchive'))}</span>` : ''}
        ${flags.delivered_external ? `<span class="mld-chip on">${E(T('media.fltDelivered'))}</span>` : ''}
        ${d.linked_to_delivery ? `<span class="mld-chip">${E(T('mld.linked'))}</span>` : ''}
      </div>
      <div class="mld-actions">
        ${d.downloadable ? `<a class="btn btn-primary btn-sm" href="/dam/download/${E(d.id)}" target="_blank" rel="noopener"><i data-lucide="download"></i> ${E(T('media.download'))}</a>` : ''}
        ${path ? `<button class="btn btn-secondary btn-sm" data-act="copy-path"><i data-lucide="copy"></i> ${E(T('mld.copy_path'))}</button>` : ''}
        ${d.checksum ? `<button class="btn btn-secondary btn-sm" data-act="copy-ck"><i data-lucide="fingerprint"></i> ${E(T('mld.copy_ck'))}</button>` : ''}
        ${d.sheet_url ? `<a class="btn btn-secondary btn-sm" href="${E(d.sheet_url)}"><i data-lucide="external-link"></i> ${E(T('mld.open_sheet'))}</a>` : ''}
        <button class="btn btn-secondary btn-sm mf-manage" data-act="archive"><i data-lucide="archive"></i> ${E(T(flags.internal_archive ? 'media.unarchiveBtn' : 'media.archiveBtn'))}</button>
        <button class="btn btn-secondary btn-sm mf-manage" data-act="assoc"><i data-lucide="link"></i> ${E(T('media.assocBtn'))}</button>
        <button class="btn btn-secondary btn-sm" data-act="report"><i data-lucide="file-text"></i> ${E(T('mld.report_one'))}</button>
        ${dig && d.can_delete && st !== 'deleted' && !(d.removal && ['requested', 'approved'].includes(d.removal.status))
          ? `<button class="btn btn-ghost btn-sm" data-act="del-open" style="color:var(--rose);"><i data-lucide="trash-2"></i> ${E(T('media.life.deleteBtn'))}</button>` : ''}
      </div>
      ${dig ? lifeHtml(d, can) : ''}
      <div class="mld-grid">
        <section>
          <h4>${E(T('media.detail.section_anagrafica'))}</h4>
          <dl class="mld-dl">
            ${kv(T('media.colName'), `<span class="mld-name">${E(d.name)}</span>`)}
            ${dig && d.file_path && !d.file_path.endsWith(d.name) ? kv(T('mld.on_disk'), E(d.file_path.split(/[\\/]/).pop())) : ''}
            ${kv(T('media.type'), E([type, d.mime_type].filter(Boolean).join(' · ')))}
            ${kv(T('media.size'), E(_mediaFmtSize(d.size_bytes)) + (d.size_bytes ? ` <span class="mld-muted">(${Number(d.size_bytes).toLocaleString()} byte)</span>` : ''))}
            ${kv(T('media.fltClient'), d.client ? E(d.client.name) : '')}
            ${kv(T('media.fltDepartment'), d.department ? E(d.department.name) : '')}
            ${kv(T('media.detail.created_at'), E(fmtDate(d.created_at)))}
          </dl>
          <h4>${E(T('media.detail.section_storage'))}</h4>
          <dl class="mld-dl">
            ${kv(T('mr.c_volume'), d.storage && d.storage.volume_name ? E(d.storage.volume_name) : '')}
            ${kv(T('mr.c_path'), path ? `<code class="mld-mono">${E(path)}</code>` : '')}
            ${dig && d.file_path && d.file_path !== path ? kv(T('mld.full_path'), `<code class="mld-mono">${E(d.file_path)}</code>`) : ''}
            ${kv(T('media.checksum'), d.checksum ? `<code class="mld-mono">${E(d.checksum)}</code>` : `<span class="mld-muted">${E(T('mld.no_ck'))}</span>`)}
          </dl>
        </section>
        <section>
          <h4>${E(T('mld.projects'))} ${dig ? `<button class="mld-link mf-manage" data-act="edit-proj">${E(T('mld.edit'))}</button>` : ''}</h4>
          <div id="mld-proj">${(d.projects || []).length ? d.projects.map((p, i) => `<span class="mld-chip ${i ? '' : 'on'}">${E((p.code ? p.code + ' · ' : '') + (p.title || ''))}</span>`).join(' ') : `<p class="mld-none">${E(T('mld.no_proj'))}</p>`}</div>
          <div id="mld-proj-edit" hidden><div id="mld-pm"></div>
            <div class="mld-row"><button class="btn btn-primary btn-sm" data-act="save-proj">${E(T('mld.save'))}</button>
            <span class="mld-muted">${E(T('mld.first_main'))}</span></div></div>
          ${dig ? `<h4>${E(T('mld.description'))}</h4>
          <textarea id="mld-desc" class="form-input" rows="3" ${can ? '' : 'readonly'} placeholder="${E(T('mld.desc_ph'))}">${E(d.description || '')}</textarea>
          <div class="mld-row mf-manage"><button class="btn btn-secondary btn-sm" data-act="save-desc">${E(T('mld.save'))}</button></div>` : ''}
          <h4>${E(T('media.detail.section_tech'))}</h4>
          ${tech.length ? `<dl class="mld-dl">${tech.map(([k, v]) => `<dt>${k ? E(T(k)) : ''}</dt><dd>${E(v)}</dd>`).join('')}</dl>`
            : `<p class="mld-none">${E(T('mld.no_tech'))}</p>`}
        </section>
      </div>
      ${dig ? supportsHtml(d, can) : ''}
      <h4>${E(T('media.detail.section_deliveries'))}</h4>
      ${deliv}`;
    if (window.lucide) lucide.createIcons();
    openModal('media-detail-modal');
  };

  async function downloadReport(fd, fallbackName) {
    const res = await fetch('/media/api/report', { method: 'POST', body: fd, credentials: 'same-origin' });
    if (!res.ok) {
      let msg = T('mr.err');
      try { const j = await res.json(); if (j.detail) msg = j.detail; } catch (e) { /* non JSON */ }
      throw new Error(msg);
    }
    const blob = await res.blob();
    const cd = res.headers.get('content-disposition') || '';
    const m = cd.match(/filename="?([^"]+)"?/);
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob); a.download = m ? m[1] : fallbackName;
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 4000);
  }

  function reportLabels() {
    return JSON.stringify({ kind: T('mr.kind'), title: T('mr.title'), date: T('mr.date'), count: T('mr.count'),
      total: T('mr.total'), checksum: T('mr.with_ck'), files: T('mr.files'), page: T('arc.pdf.page'), of: T('mr.of'), none: '—' });
  }

  document.getElementById('media-detail-body').addEventListener('click', async e => {
    const b = e.target.closest('[data-act]'); if (!b || !CUR) return;
    const act = b.dataset.act;
    const item = [{ nature: CUR.nature, id: CUR.id }];
    try {
      if (act === 'copy-path' || act === 'copy-ck') {
        const txt = act === 'copy-ck' ? CUR.checksum : (CUR.file_path || CUR.rel_path || (CUR.storage && CUR.storage.path) || '');
        await navigator.clipboard.writeText(txt);
        toast(T('mld.copied'), 'success');
      } else if (act === 'archive') {
        const fd = new FormData();
        fd.append('items', JSON.stringify(item));
        fd.append('internal_archive', CUR.flags && CUR.flags.internal_archive ? '0' : '1');
        await api('POST', '/media/api/flags', fd);
        toast(T('wf.saved'), 'success');
        mfMediaLoad(true); mfMediaOpenDetail(CUR.key);
      } else if (act === 'assoc') {
        _mediaSel.clear(); _mediaSel.add(CUR.key); mfMediaSyncBar();
        closeModal('media-detail-modal'); mfMediaOpenAssociate();
      } else if (act === 'report') {
        const fd = new FormData();
        fd.append('format', 'pdf'); fd.append('items', JSON.stringify(item)); fd.append('font', PREF.font || '');
        fd.append('columns', 'name,path,volume,format,vcodec,res,fps,duration,audio,size,checksum,projects');
        fd.append('headers', JSON.stringify(MR_COLS.filter(c => ['name','path','volume','format','vcodec','res','fps','duration','audio','size','checksum','projects'].includes(c[0])).map(c => T(c[1]))));
        fd.append('labels', reportLabels());
        await downloadReport(fd, 'report_asset.pdf');
      } else if (act === 'edit-proj') {
        document.getElementById('mld-proj-edit').hidden = false;
        PM = ProjectMulti(document.getElementById('mld-pm'));
        PM.set((CUR.projects || []).map(p => p.id));
      } else if (act === 'save-proj') {
        const fd = new FormData(); fd.append('project_ids', PM.get().join(','));
        await api('POST', `/media/api/asset/digital/${CUR.id}/projects`, fd);
        toast(T('wf.saved'), 'success');
        PM = null; mfMediaLoad(true); mfMediaOpenDetail(CUR.key);
      } else if (act === 'online-remove' || act === 'online-keep') {
        if (act === 'online-remove' && !confirm(T('media.life.confirmRemove'))) return;
        const fd = new FormData(); fd.append('decision', act === 'online-remove' ? 'remove' : 'keep');
        await api('POST', `/media/api/asset/digital/${CUR.id}/online-copy`, fd);
        toast(T('media.life.saved'), 'success');
        mfMediaLoad(true); mfMediaTodoLoad(); mfMediaOpenDetail(CUR.key);
      } else if (act === 'del-open') {
        const f = document.getElementById('mld-del-form');
        if (f) { f.hidden = !f.hidden; if (!f.hidden) document.getElementById('mld-del-reason').focus(); }
      } else if (act === 'del-send') {
        const fd = new FormData(); fd.append('reason', document.getElementById('mld-del-reason').value);
        await api('POST', `/media/api/asset/digital/${CUR.id}/deletion`, fd);
        toast(T('media.life.saved'), 'success');
        mfMediaTodoLoad(); mfMediaOpenDetail(CUR.key);
      } else if (act.startsWith('del-')) {
        const action = { 'del-approve': 'approve', 'del-reject': 'reject', 'del-done': 'done',
                         'del-verify': 'verify', 'del-cancel': 'cancel' }[act];
        if (!action) return;
        if (action === 'done' && !confirm(T('media.life.confirmDone'))) return;
        await api('POST', `/media/api/deletion/${b.dataset.rid}/${action}`);
        toast(T(action === 'verify' ? 'media.life.verifyQueued' : 'media.life.saved'), 'success');
        mfMediaLoad(true); mfMediaTodoLoad(); mfMediaOpenDetail(CUR.key);
      } else if (act === 'sup-add') {
        const p = document.getElementById('mld-sup-pick'); p.hidden = !p.hidden;
        if (!p.hidden) document.getElementById('mld-sup-q').focus();
      } else if (act === 'sup-pick') {
        const fd = new FormData(); fd.append('digital_asset_id', CUR.id);
        await api('POST', `/physical-assets/api/${b.dataset.pa}/contents/add`, fd);
        toast(T('media.sup.added'), 'success');
        mfMediaLoad(true); mfMediaOpenDetail(CUR.key);
      } else if (act === 'sup-rm') {
        if (!confirm(T('media.sup.removeConfirm'))) return;
        await api('POST', `/physical-assets/api/${b.dataset.pa}/contents/${b.dataset.m}/remove`);
        toast(T('media.sup.removed'), 'success');
        mfMediaLoad(true); mfMediaOpenDetail(CUR.key);
      } else if (act === 'save-desc') {
        const fd = new FormData(); fd.append('description', document.getElementById('mld-desc').value);
        await api('POST', `/media/api/asset/digital/${CUR.id}/description`, fd);
        toast(T('wf.saved'), 'success');
      }
    } catch (err) { toast(err.message || T('media.actionError'), 'error'); }
  });

  document.getElementById('media-detail-body').addEventListener('input', e => {
    if (e.target.id !== 'mld-sup-q') return;
    clearTimeout(supTimer); supTimer = setTimeout(supSearch, 250);
  });

  // ── Finestra "Esporta report" ────────────────────────────────────
  const MR_COLS = [
    ['name', 'mr.c_name'], ['path', 'mr.c_path'], ['volume', 'mr.c_volume'], ['type', 'mr.c_type'],
    ['format', 'mr.c_format'], ['vcodec', 'mr.c_vcodec'], ['res', 'mr.c_res'], ['fps', 'mr.c_fps'],
    ['duration', 'mr.c_duration'], ['audio', 'mr.c_audio'], ['size', 'mr.c_size'], ['checksum', 'mr.c_checksum'],
    ['projects', 'mr.c_projects'], ['client', 'mr.c_client'], ['created', 'mr.c_created'],
  ];
  const DEF = ['name', 'path', 'volume', 'format', 'vcodec', 'res', 'fps', 'duration', 'audio', 'size', 'checksum', 'projects'];
  const KEY = 'mf_media_report_v1';
  let PREF;
  try { PREF = JSON.parse(localStorage.getItem(KEY) || 'null'); } catch (e) { PREF = null; }
  PREF = Object.assign({ format: 'pdf', group: 'folder', font: '', cols: DEF }, PREF || {});

  function drawCols() {
    document.getElementById('mr-cols').innerHTML = MR_COLS.map(([k, lk]) =>
      `<label><input type="checkbox" value="${k}" ${PREF.cols.includes(k) ? 'checked' : ''}> ${E(T(lk))}</label>`).join('');
  }
  function filterSummary() {
    const parts = [];
    document.querySelectorAll('.media-filters select').forEach(s => {
      if (s.value && s.selectedOptions[0]) parts.push(s.selectedOptions[0].textContent.trim());
    });
    const q = document.getElementById('media-q');
    if (q && q.value.trim()) parts.push('"' + q.value.trim() + '"');
    return parts.join(' · ');
  }
  window.mfMediaReportOpen = function () {
    const n = _mediaSel.size;
    document.getElementById('mr-info').textContent = n ? T('mr.info_sel').replace('{n}', n) : T('mr.info_all');
    document.querySelector(`input[name="mr-format"][value="${PREF.format}"]`).checked = true;
    document.getElementById('mr-group').value = PREF.group;
    document.getElementById('mr-font').value = PREF.font;
    drawCols(); syncFormat();
    openModal('modal-media-report');
  };
  function syncFormat() {
    const pdf = document.querySelector('input[name="mr-format"]:checked').value === 'pdf';
    document.getElementById('mr-group-row').style.display = pdf ? '' : 'none';
    document.getElementById('mr-font-row').style.display = pdf ? '' : 'none';
  }
  document.querySelectorAll('input[name="mr-format"]').forEach(r => r.addEventListener('change', syncFormat));
  document.getElementById('mr-def').addEventListener('click', () => { PREF.cols = DEF.slice(); drawCols(); });
  document.getElementById('mr-all').addEventListener('click', () => { PREF.cols = MR_COLS.map(c => c[0]); drawCols(); });
  document.getElementById('mr-go').addEventListener('click', async () => {
    const cols = [...document.querySelectorAll('#mr-cols input:checked')].map(i => i.value);
    if (!cols.length) { toast(T('arc.pdf.no_cols'), 'error'); return; }
    const format = document.querySelector('input[name="mr-format"]:checked').value;
    const group = document.getElementById('mr-group').value;
    const font = document.getElementById('mr-font').value;
    PREF = { format, group, font, cols };
    localStorage.setItem(KEY, JSON.stringify(PREF));
    const fd = new FormData();
    fd.append('format', format); fd.append('group', group); fd.append('font', font); fd.append('columns', cols.join(','));
    fd.append('headers', JSON.stringify(cols.map(k => T(MR_COLS.find(c => c[0] === k)[1]))));
    fd.append('labels', reportLabels());
    if (_mediaSel.size) {
      fd.append('items', JSON.stringify(_mediaSelItems()));
      fd.append('subtitle', T('mr.info_sel').replace('{n}', _mediaSel.size));
    } else {
      fd.append('filters', JSON.stringify(mfMediaCollectFilters()));
      const fs = filterSummary();
      fd.append('subtitle', fs ? T('mr.filters') + ': ' + fs : T('mr.all_assets'));
    }
    const btn = document.getElementById('mr-go'); btn.disabled = true;
    try { await downloadReport(fd, 'report_asset.' + format); closeModal('modal-media-report'); }
    catch (err) { toast(err.message || T('mr.err'), 'error'); }
    finally { btn.disabled = false; }
  });
})();
