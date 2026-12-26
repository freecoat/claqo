/* Fase dei progetti e scaglioni 30/40/30 (α.172.411).
   MfSteps.track(moments)       tre tappe in una riga, per gli elenchi
   MfSteps.mount(host, id, cb)  scheda completa del progetto
   MfSteps.list(host)           tutti i progetti, per Finanza */
window.MfSteps = (() => {
  const KINDS = ['start', 'color', 'end'];
  const PHASES = ['todo', 'work', 'delivery', 'done'];
  const T = (k, v = {}) => Object.entries(v).reduce((s, [n, x]) => s.replace(`{${n}}`, x), mfT(k));
  const E = s => escapeHtml(String(s ?? ''));
  const money = n => fmtCurrency(n || 0);

  function track(phase) {
    const n = PHASES.indexOf(phase);
    return `<span class="bs-track" role="img" aria-label="${E(T('bs.phase.' + phase))}" title="${E(T('bs.phase.' + phase))}">${KINDS.map((k, i) => `<i class="${i < n ? 'on' : ''}"></i>`).join('')}</span>`;
  }

  function moment(d, k) {
    const m = d.moments[k];
    const when = m.reached ? (m.on ? T('bs.on', { d: fmtDate(m.on) }) : T('bs.reached')) : T('bs.not_yet');
    const menu = d.can_edit ? `<details class="mf-menu"><summary aria-label="${E(T('bs.fix'))}">${E(T('bs.fix'))}</summary><div>
        <button type="button" data-set="yes">${E(T('bs.set_yes'))}</button>
        <button type="button" data-set="no">${E(T('bs.set_no'))}</button>
        ${m.manual ? `<button type="button" data-set="auto">${E(T('bs.set_auto'))}</button>` : ''}</div></details>` : '';
    return `<li class="${m.reached ? 'on' : ''}" data-kind="${k}">
      <b>${E(T('bs.k.' + k))}</b><span>${E(when)}${m.manual ? ' · ' + E(T('bs.by_hand')) : ''}</span>${menu}</li>`;
  }

  function clientTable(d, c, several) {
    const rows = c.steps.map(s => {
      const tools = !d.can_bill || s.state !== 'due' ? ''
        : `<div class="row-tools">${s.kind === 'end'
            ? `<a class="btn btn-secondary btn-sm" href="/cost-report">${E(T('bs.close_cr'))}</a>`
            : `<button type="button" class="btn btn-secondary btn-sm" data-do="invoice" data-kind="${s.kind}" data-client="${c.client_id}">${E(T('bs.prepare'))}</button>`}
          <button type="button" class="btn btn-ghost btn-sm" data-do="outside" data-kind="${s.kind}" data-client="${c.client_id}">${E(T('bs.already'))}</button></div>`;
      const partly = s.state !== 'billed' && s.billed > 0 ? `<div class="text-sm text-muted">${E(T('bs.partly', { x: money(s.billed) }))}</div>` : '';
      return `<tr><td>${E(T('bs.k.' + s.kind))} <span class="text-muted">${d.pct[s.kind]}%</span></td>
        <td class="text-right">${money(s.amount)}${partly}</td>
        <td><span class="bs-state is-${s.state}">${E(T('bs.s.' + s.state))}</span></td><td>${tools}</td></tr>`;
    }).join('');
    return `${several ? `<h4 class="bs-client">${E(c.client)}</h4>` : ''}<div class="table-wrap"><table class="bs-table">
      <thead><tr><th>${E(T('bs.col.step'))}</th><th class="text-right">${E(T('bs.col.amount'))}</th><th>${E(T('bs.col.state'))}</th><th></th></tr></thead>
      <tbody>${rows}</tbody></table></div>`;
  }

  function figures(d) {
    return `<dl class="bs-sum">${[['agreed', d.agreed], ['billed', d.billed], ...(d.paid == null ? [] : [['paid', d.paid]]), ['due', d.due]].map(([k, v]) =>
      `<div class="${k === 'due' && v > 0 ? 'is-due' : ''}"><dt>${E(T('bs.' + k))}</dt><dd>${money(v)}</dd></div>`).join('')}</dl>`;
  }

  /* Una sola finestra, riempita di volta in volta: [{id, label, type, value}] */
  function ask(title, help, fields, okLabel) {
    return new Promise(resolve => {
      document.getElementById('modal-bs')?.remove();      // chiusa con Esc dal guscio
      const w = document.createElement('div');
      w.className = 'modal-overlay'; w.id = 'modal-bs';
      w.innerHTML = `<div class="modal" style="max-width:460px;"><div class="modal-header"><span class="modal-title">${E(title)}</span>
        <button type="button" class="btn btn-ghost btn-icon" data-x aria-label="${E(T('btn.close'))}">✕</button></div>
        <form><div class="modal-body"><p class="text-sm text-muted" style="margin:0 0 12px;">${E(help)}</p>
        ${fields.map(f => `<div class="form-group"><label class="form-label" for="bs-${f.id}">${E(f.label)}</label>
          <input class="form-input" id="bs-${f.id}" type="${f.type || 'text'}" ${f.type === 'number' ? 'step="0.01" min="0"' : ''} value="${E(f.value ?? '')}" ${f.optional ? '' : 'required'}></div>`).join('')}
        </div><div class="modal-footer"><button class="btn btn-primary">${E(okLabel)}</button></div></form></div>`;
      document.body.append(w);
      const done = v => { closeModal('modal-bs'); w.remove(); resolve(v); };
      w.querySelector('[data-x]').onclick = () => done(null);
      w.addEventListener('mousedown', e => { if (e.target === w) done(null); });
      w.addEventListener('keydown', e => { if (e.key === 'Escape') { e.stopPropagation(); done(null); } });
      w.querySelector('form').onsubmit = e => {
        e.preventDefault();
        done(Object.fromEntries(fields.map(f => [f.id, w.querySelector('#bs-' + f.id).value.trim()])));
      };
      openModal('modal-bs');
      setTimeout(() => w.querySelector('input')?.focus(), 60);
    });
  }

  const form = o => { const f = new FormData(); Object.entries(o).forEach(([k, v]) => f.append(k, v)); return f; };

  const paidField = value => ({ id: 'paid', label: T('bs.paid_field'), type: 'number', value, optional: true });
  const filled = o => form(Object.fromEntries(Object.entries(o).filter(([, v]) => v !== '')));   // vuoto = non indicato

  function mount(host, id, onChange) {
    const base = `/finance/api/steps/${id}`;
    let d = null;
    const draw = () => {
      const several = d.clients.length > 1;
      host.innerHTML = `<ol class="bs-line">${KINDS.map(k => moment(d, k)).join('')}</ol>
        ${d.clients.length ? figures(d) + d.clients.map(c => clientTable(d, c, several)).join('')
          : `<p class="text-muted">${E(T('bs.no_quote'))}</p>`}
        ${d.outside.length ? `<details class="mf-more"><summary>${E(T('bs.outside_list'))}</summary><div class="bs-out">${d.outside.map(o =>
          `<div><span>${E(o.reference)} · ${money(o.amount)}${o.paid == null ? '' : ' · ' + E(T('bs.paid_of', { x: money(o.paid) }))}</span>${d.can_bill ? `<span class="row-tools"><button type="button" class="btn btn-ghost btn-sm" data-edit="${o.id}">${E(T('bs.edit'))}</button>${o.used ? '' : `<button type="button" class="btn btn-ghost btn-sm" data-undo="${o.id}">${E(T('bs.undo'))}</button>`}</span>` : ''}</div>`).join('')}</div></details>` : ''}
        ${d.clients.length ? `<p class="text-sm text-muted bs-note">${E(T('bs.note'))} ${d.can_edit ? `<button type="button" class="bs-link" data-plan>${E(T('bs.change_pct'))}</button>` : ''}</p>` : ''}`;
    };
    const run = async p => {
      try { const r = await p; if (r && r.moments) d = r; else await load(); draw(); onChange && onChange(d); }
      catch (e) { toast(e.message, 'error'); }
    };
    const load = async () => { d = await api('GET', base); };
    host.onclick = async e => {
      const b = e.target.closest('button'); if (!b) return;
      if (b.dataset.set) return run(api('PUT', `${base}/${b.closest('[data-kind]').dataset.kind}`, form({ reached: b.dataset.set })));
      if (b.dataset.undo) return run(api('DELETE', `${base}/outside/${b.dataset.undo}`));
      if (b.dataset.edit) {
        const o = d.outside.find(x => x.id === +b.dataset.edit);
        const v = await ask(money(o.amount), T('bs.already_help'), [{ id: 'reference', label: T('bs.reference'), value: o.reference }, paidField(o.paid)], T('proc.save'));
        return v && run(api('PUT', `${base}/outside/${o.id}`, filled(v)));
      }
      if ('plan' in b.dataset) {
        const v = await ask(T('bs.change_pct'), T('bs.pct_help'), KINDS.map(k => ({ id: k, label: T('bs.k.' + k) + ' %', type: 'number', value: d.pct[k] })), T('proc.save'));
        return v && run(api('PUT', `${base}/plan`, form(v)));
      }
      if (!b.dataset.do) return;
      const kind = b.dataset.kind, client = +b.dataset.client;
      const step = d.clients.find(c => c.client_id === client).steps.find(s => s.kind === kind);
      const title = `${T('bs.k.' + kind)} · ${money(step.rest)}`;
      if (b.dataset.do === 'outside') {
        const v = await ask(title, T('bs.already_help'), [{ id: 'reference', label: T('bs.reference') }, paidField()], T('bs.already'));
        return v && run(api('POST', `${base}/${kind}/billed-outside`, filled({ client_id: client, ...v })));
      }
      const v = await ask(title, T('bs.prepare_help'), [
        { id: 'issue_date', label: T('bs.issue_date'), type: 'date', value: mfIsoDate(new Date()) },
        { id: 'description', label: T('bs.description'), value: `${T('bs.k.' + kind)} ${d.pct[kind]}%` }], T('bs.prepare'));
      if (v) run(api('POST', `/finance/api/projects/${id}/advances`, form({ amount: step.rest, client_id: client, ...v })).then(r => {
        toast(T('bs.prepared', { n: r.invoice_number }), 'success'); return null;
      }));
    };
    return load().then(() => { draw(); onChange && onChange(d); }).catch(e => { host.innerHTML = `<p class="text-muted">${E(e.message)}</p>`; });
  }

  async function list(host) {
    let d;
    try { d = await api('GET', '/finance/api/steps'); } catch (e) { host.innerHTML = `<p class="text-muted">${E(e.message)}</p>`; return null; }
    const groups = [['due', r => r.due > 0], ['later', r => r.due <= 0 && r.billed < r.agreed - 0.01], ['billed', r => r.due <= 0 && r.billed >= r.agreed - 0.01]];
    const table = rows => `<div class="table-wrap"><table class="mf-sortable"><thead><tr>
      ${['project', 'client', 'phase'].map(k => `<th>${E(T('bs.col.' + k))}</th>`).join('')}
      ${['agreed', 'billed', 'paid', 'due'].map(k => `<th class="text-right">${E(T('bs.' + k))}</th>`).join('')}</tr></thead><tbody>
      ${rows.map(r => `<tr class="is-link" data-href="/projects/${r.id}#steps"><td><a href="/projects/${r.id}#steps">${E(r.title)}</a></td>
        <td>${E(r.clients.map(c => c.client).join(', '))}</td><td class="bs-phase">${track(r.phase)} ${E(T('bs.phase.' + r.phase))}</td>
        <td class="text-right">${money(r.agreed)}</td><td class="text-right">${r.billed ? money(r.billed) : '—'}</td>
        <td class="text-right">${r.paid == null ? '—' : money(r.paid)}</td>
        <td class="text-right"><b>${r.due ? money(r.due) : '—'}</b></td></tr>`).join('')}</tbody></table></div>`;
    host.innerHTML = figures(d.totals) + groups.map(([k, f], i) => {
      const rows = d.rows.filter(f);
      return rows.length ? `<details class="mf-group" ${i === 0 ? 'open' : ''}><summary>${E(T('bs.g.' + k))} <span>${rows.length}</span></summary>${table(rows)}</details>` : '';
    }).join('') + `<p class="text-sm text-muted bs-note">${E(T('bs.note'))}</p>`;
    return d;
  }

  return { track, mount, list, PHASES };
})();

/* righe di tabella che aprono una pagina: il collegamento vero resta nella prima cella */
document.addEventListener('click', e => {
  const tr = e.target.closest('tr.is-link');
  if (tr && !e.target.closest('a, button, input, select, label, details')) location.href = tr.dataset.href;
});
