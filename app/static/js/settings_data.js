// v3.5.0-alpha.172.374 — Impostazioni → Dati: storico dei file eliminati.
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

  document.addEventListener('DOMContentLoaded', retentionLoad);
})();
