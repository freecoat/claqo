/* v3.5.0-alpha.172.361 — elementi comuni dell'Archivio in stile Frame MAM
   (elenco supporti, scheda supporto, etichette QR). Colori di Claqo.
   window.ArcUI: kindLabel, kindChip, statusChip, locationChip,
   labelQueue / labelQueueAdd / labelQueueRemove / labelQueueClear. */
(function () {
  const E = s => escapeHtml(s);
  const T = k => mfT(k);
  const KIND = {
    raid: 'RAID', lto: 'LTO', hdd: 'HDD', ssd: 'SSD', cru: 'CRU', bluray: 'Blu-Ray',
    dvd: 'DVD', case: 'Case', card: null, equipment: null, other: null,
  };
  // tinte per tipo: sfondo tenue + testo, leggibili sul tema scuro
  const KIND_HUE = {
    raid: '#6272f5', lto: '#8b5cf6', hdd: '#22c55e', ssd: '#14b8a6', cru: '#f59e0b',
    bluray: '#3b82f6', dvd: '#6366f1', case: '#94a3b8', card: '#eab308', equipment: '#64748b', other: '#64748b',
  };
  const STATUS_CLS = { in_archive: 'ok', to_return: 'warn', in_use: 'info', out: 'off' };

  function kindLabel(k) {
    if (!k) return '';
    if (KIND[k]) return KIND[k];
    const v = T('pa.kind.' + k);
    return v && !v.startsWith('pa.kind.') ? v : String(k).toUpperCase();
  }
  function kindChip(k) {
    const c = KIND_HUE[k] || '#64748b';
    return `<span class="ar-kind" style="--k:${c}">${E(kindLabel(k))}</span>`;
  }
  function statusChip(st) {
    st = st || 'in_archive';
    return `<span class="ar-st ${STATUS_CLS[st] || ''}"><i></i>${E(T('pa.arch.st.' + st))}</span>`;
  }
  function locationChip(a) {
    if (a.archive_status === 'out') return `<span class="ar-loc off">${E(T('pa.arch.out_of_site'))}</span>`;
    if (!a.location_id) return `<span class="ar-loc none">${E(T('pa.arch.unassigned'))}</span>`;
    return `<span class="ar-loc"><i style="background:${E(a.location_color || '#64748b')}"></i>${E(a.location_name || '')}</span>`;
  }

  // ── Coda etichette QR (come nel MAM: si riempie dall'elenco o dalla scheda) ──
  const QKEY = 'mf_qr_label_queue';
  function labelQueue() {
    try { const v = JSON.parse(localStorage.getItem(QKEY) || '[]'); return Array.isArray(v) ? v.filter(Number.isInteger) : []; }
    catch (e) { return []; }
  }
  function _save(q) { try { localStorage.setItem(QKEY, JSON.stringify(q.slice(0, 1000))); } catch (e) {} }
  function labelQueueAdd(ids) {
    const q = labelQueue();
    let added = 0;
    (Array.isArray(ids) ? ids : [ids]).forEach(id => { id = Number(id); if (Number.isInteger(id) && !q.includes(id)) { q.push(id); added++; } });
    _save(q);
    return added;
  }
  function labelQueueRemove(id) { _save(labelQueue().filter(x => x !== Number(id))); }
  function labelQueueClear() { _save([]); }

  window.ArcUI = { kindLabel, kindChip, statusChip, locationChip, labelQueue, labelQueueAdd, labelQueueRemove, labelQueueClear };
})();
