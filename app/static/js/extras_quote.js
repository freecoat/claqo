/* Quotazione a consuntivo dagli extra di un progetto (α.172.415).
   MfExtras.mount(host, id)  extra ancora da decidere e quotazioni già fatte */
window.MfExtras = (() => {
  const T = (k, v = {}) => Object.entries(v).reduce((s, [n, x]) => s.replace(`{${n}}`, x), mfT(k));
  const E = s => escapeHtml(String(s ?? ''));
  const TONE = { draft: 'later', sent: 'due', approved: 'billed', rejected: 'lost', expired: 'lost' };

  function itemsTable(d, client, rows, several) {
    const head = several ? `<h4 class="bs-client">${E(client)}</h4>` : '';
    return `<form data-client="${E(client)}">${head}<div class="table-wrap"><table class="crf-table xq-table"><thead><tr>
        ${d.can_create ? `<th><input type="checkbox" data-all checked aria-label="${E(T('xq.all'))}"></th>` : ''}
        <th>${E(T('crf.col.item'))}</th><th>${E(T('xq.where'))}</th><th class="text-right">${E(T('xq.amount'))}</th></tr></thead><tbody>
      ${rows.map(r => `<tr>${d.can_create ? `<td><input type="checkbox" id="xq-${r.key}" data-key="${r.key}" data-amount="${r.amount}" checked></td>` : ''}
        <td><label class="crf-name" for="xq-${r.key}">${E(r.description)}</label><small>${E([T(r.whole ? 'crf.not_quoted' : 'xq.overrun'), r.job].filter(Boolean).join(' · '))}</small></td>
        <td class="text-sm text-muted">${E(r.batches.length ? T('xq.in_batch', { b: r.batches.join(', ') }) : T('xq.free'))}</td>
        <td class="mono text-right"><b>${fmtCurrency(r.amount)}</b></td></tr>`).join('')}</tbody></table></div>
      ${d.can_create ? `<div class="xq-foot"><span data-sum></span><button class="btn btn-primary">${E(T('xq.create'))}</button></div>` : ''}</form>`;
  }

  function quotesTable(d) {
    if (!d.quotes.length) return '';
    return `<h4 class="bs-client">${E(T('xq.done'))}</h4><div class="table-wrap"><table><thead><tr><th>${E(T('col.number'))}</th><th>${E(T('col.date'))}</th>
      <th class="text-right">${E(T('xq.actual'))}</th><th class="text-right">${E(T('xq.asked'))}</th><th>${E(T('bs.col.state'))}</th></tr></thead><tbody>
      ${d.quotes.map(q => `<tr class="is-link" data-href="/quotes#${q.id}"><td><a href="/quotes#${q.id}">${E(q.number)}</a></td><td>${q.date ? fmtDate(q.date) : '—'}</td>
        <td class="mono text-right">${fmtCurrency(q.actual)}</td><td class="mono text-right"><b>${fmtCurrency(q.total)}</b></td>
        <td><span class="bs-state is-${TONE[q.status] || 'later'}">${E(T('xq.s.' + q.status))}</span>${q.batch ? `<small class="text-muted"> ${E(T(q.batch.status === 'approved' ? 'xq.to_invoice' : 'xq.invoiced'))}</small>` : ''}</td></tr>`).join('')}
      </tbody></table></div>`;
  }

  function mount(host, id) {
    const load = async () => {
      let d;
      try { d = await api('GET', `/projects/api/${id}/extras`); }
      catch (e) { host.innerHTML = `<p class="text-muted">${E(e.message)}</p>`; return; }
      const clients = [...new Set(d.items.map(i => i.client))].sort((a, b) => a.localeCompare(b));
      host.innerHTML = `<div class="card-title">${E(T('xq.title'))}</div><p class="text-sm text-muted" style="margin:4px 0 14px;">${E(T('xq.help'))}</p>
        ${d.items.length ? clients.map(c => itemsTable(d, c, d.items.filter(i => i.client === c), clients.length > 1)).join('')
          : `<p class="text-muted">${E(T('xq.none'))}</p>`}
        ${d.items.length && !d.can_create ? `<p class="text-sm text-muted">${E(d.account ? T('xq.who_name', { n: d.account }) : T('xq.who'))}</p>` : ''}${quotesTable(d)}`;
      host.querySelectorAll('form').forEach(f => sum(f));
    };
    const picked = f => [...f.querySelectorAll('[data-key]:checked')];
    const sum = f => {
      const out = f.querySelector('[data-sum]');
      if (!out) return;
      const rows = picked(f);
      out.innerHTML = `${E(T('xq.chosen', { n: rows.length }))} <b>${fmtCurrency(rows.reduce((t, r) => t + Number(r.dataset.amount), 0))}</b>`;
      f.querySelector('button').disabled = !rows.length;
      const all = f.querySelector('[data-all]'), n = f.querySelectorAll('[data-key]').length;
      all.checked = rows.length === n;
      all.indeterminate = rows.length > 0 && rows.length < n;
    };
    host.onchange = e => {
      const f = e.target.closest('form');
      if (!f) return;
      if ('all' in e.target.dataset) f.querySelectorAll('[data-key]').forEach(c => { c.checked = e.target.checked; });
      sum(f);
    };
    host.onsubmit = async e => {
      e.preventDefault();
      const f = e.target, b = f.querySelector('button'), fd = new FormData();
      fd.append('items', JSON.stringify(picked(f).map(c => ({ key: c.dataset.key, expected: Number(c.dataset.amount) }))));
      b.disabled = true;
      try {
        const q = await api('POST', `/projects/api/${id}/extras-quote`, fd);
        location.href = `/quotes#${q.id}`;
      } catch (err) { toast(err.message, 'error'); await load(); }
    };
    return load();
  }

  return { mount };
})();
