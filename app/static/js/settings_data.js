// v3.5.0-alpha.172.374 — Impostazioni → Dati: storico dei file eliminati (+ backup α.375).
(function () {
  const T = (k) => (typeof mfT === 'function' ? mfT(k) : k);

  async function retentionLoad() {
    const sel = document.getElementById('sdata-ret-months');
    if (!sel) return;
    try {
      const r = await api('GET', '/settings/admin/data/retention');
      sel.value = String(r.months);
      if (sel.value !== String(r.months)) {
        // valore non in elenco (impostato a mano): lo aggiungo
        const o = document.createElement('option');
        o.value = String(r.months);
        o.textContent = String(r.months);
        sel.appendChild(o);
        sel.value = String(r.months);
      }
      sel.dispatchEvent(new Event('change'));   // aggiorna il menu grafico (mf-ss)
    } catch (e) { /* pannello solo admin */ }
  }

  window.sdataRetentionSave = async function () {
    const sel = document.getElementById('sdata-ret-months');
    const fd = new FormData();
    fd.append('months', sel.value);
    try {
      await api('POST', '/settings/admin/data/retention', fd);
      toast(T('sdata.ret.saved'), 'success');
    } catch (e) { toast(e.message, 'error'); }
  };

  // v3.5.0-alpha.172.375 — backup automatico
  const $ = (id) => document.getElementById(id);
  const esc = (s) => (typeof escapeHtml === 'function' ? escapeHtml(String(s)) : String(s));
  const fmtWhen = (iso) => { try { return new Date(iso).toLocaleString(); } catch (e) { return iso; } };
  const fmtSize = (b) => b >= 1048576 ? (b / 1048576).toFixed(1) + ' MB' : Math.max(1, Math.round(b / 1024)) + ' KB';

  function backupRender(d) {
    const c = d.config;
    $('sdata-bk-enabled').checked = !!c.enabled;
    $('sdata-bk-dest').value = c.dest_dir || '';
    $('sdata-bk-dest-abs').textContent = T('sdata.bk.destAbs').replace('{p}', d.dest_abs);
    $('sdata-bk-hour').value = String(c.hour);
    $('sdata-bk-hour').dispatchEvent(new Event('change'));   // menu grafico (mf-ss)
    $('sdata-bk-daily').value = c.keep_daily;
    $('sdata-bk-monthly').value = c.keep_monthly;
    $('sdata-bk-uploads').checked = !!c.include_uploads;
    $('sdata-bk-env').checked = !!c.include_env;
    const st = d.status || {};
    const parts = [];
    if (st.last_ok) parts.push(`<span style="color:var(--green,#16a34a);">✓ ${esc(T('sdata.bk.lastOk').replace('{d}', fmtWhen(st.last_ok)).replace('{s}', fmtSize(st.last_size || 0)))}</span>`);
    else parts.push(`<span class="text-muted">${esc(T('sdata.bk.never'))}</span>`);
    if (st.last_error && (!st.last_ok || st.last_error_at > st.last_ok)) {
      parts.push(`<div style="color:var(--rose,#dc2626);">⚠ ${esc(T('sdata.bk.lastError').replace('{d}', fmtWhen(st.last_error_at)))}: ${esc(st.last_error)}</div>`);
    }
    if (!c.enabled) parts.push(`<div style="color:var(--amber,#d97706);">${esc(T('sdata.bk.off'))}</div>`);
    $('sdata-bk-status').innerHTML = parts.join('');
    const rows = d.backups || [];
    $('sdata-bk-list').innerHTML = rows.length
      ? `<b>${esc(T('sdata.bk.list'))}</b><br>` + rows.slice(0, 10).map(r => `${esc(r.name)} — ${esc(fmtSize(r.size))}`).join('<br>')
      : '';
  }

  async function backupLoad() {
    const sel = $('sdata-bk-hour');
    if (!sel) return;
    if (!sel.options.length) {
      for (let h = 0; h < 24; h++) {
        const o = document.createElement('option');
        o.value = String(h);
        o.textContent = String(h).padStart(2, '0') + ':00';
        sel.appendChild(o);
      }
    }
    try { backupRender(await api('GET', '/settings/admin/data/backup')); } catch (e) { /* solo admin */ }
  }

  window.sdataBackupSave = async function () {
    const fd = new FormData();
    fd.append('enabled', $('sdata-bk-enabled').checked);
    fd.append('dest_dir', $('sdata-bk-dest').value.trim());
    fd.append('hour', $('sdata-bk-hour').value);
    fd.append('keep_daily', $('sdata-bk-daily').value);
    fd.append('keep_monthly', $('sdata-bk-monthly').value);
    fd.append('include_uploads', $('sdata-bk-uploads').checked);
    fd.append('include_env', $('sdata-bk-env').checked);
    try {
      backupRender(await api('POST', '/settings/admin/data/backup', fd));
      toast(T('sdata.bk.saved'), 'success');
    } catch (e) { toast(e.message, 'error'); }
  };

  window.sdataBackupRun = async function () {
    const b = $('sdata-bk-run');
    b.disabled = true;
    toast(T('sdata.bk.running'), 'info');
    try {
      const d = await api('POST', '/settings/admin/data/backup/run');
      backupRender(d);
      toast(T('sdata.bk.done').replace('{f}', d.result.file), 'success');
    } catch (e) {
      toast(e.message, 'error');
      backupLoad();
    } finally { b.disabled = false; }
  };

  document.addEventListener('DOMContentLoaded', () => { retentionLoad(); backupLoad(); });
})();
