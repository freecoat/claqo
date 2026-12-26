/* Finanza, scheda «Da validare e fatturare» (α.172.410).
 *
 * Il cost report inviato dal producer si legge e si decide come lì: per ogni
 * voce Fattura, Parziale, Perso o Rimanda (controlli di cost_report_flow.js).
 * Le scelte restano a schermo e partono tutte insieme con «Valida». */

const BB_COLOR = { draft: 'indigo', approved: 'purple', invoiced: 'green', billed_outside: 'green', returned: 'amber', cancelled: 'text3', closed: 'text3' };
const bbT = (k, vars) => escapeHtml(Object.entries(vars || {}).reduce((s, [n, v]) => s.replace(`{${n}}`, v), mfT(k)));

function bbStatusBadge(st) {
  return `<span class="crf-dot"><i style="background:var(--${BB_COLOR[st] || 'text3'});"></i>${bbT('bb.st.' + (BB_COLOR[st] ? st : 'draft'))}</span>`;
}

// ── elenco ────────────────────────────────────────────────────
let _batchesCache = [];
async function loadBatches() {
  const want = document.getElementById('batch-status-filter').value;
  const qs = [want && want !== 'all' ? 'status=' + (want === 'mine' ? 'draft' : want) : '', buildFinQS()].filter(Boolean).join('&');
  const tbody = document.getElementById('batches-table');
  const line = html => { tbody.innerHTML = `<tr><td colspan="7" class="text-muted" style="text-align:center;padding:24px;">${html}</td></tr>`; };
  try {
    _batchesCache = await api('GET', '/finance/api/billing' + (qs ? '?' + qs : ''));
  } catch (e) { line(escapeHtml(e.message || '')); return; }
  const toValidate = _batchesCache.filter(b => b.status === 'draft').length;
  if (want === 'mine') _batchesCache = _batchesCache.filter(b => b.mine);
  if (!want) _batchesCache = _batchesCache.filter(b => b.status === 'draft' || b.status === 'approved');
  if (!want || want === 'all' || want === 'draft') {
    const badge = document.getElementById('batches-badge');
    badge.textContent = toValidate || '';
    badge.style.display = toValidate ? '' : 'none';
  }
  const n = _batchesCache.length, sum = _batchesCache.reduce((t, b) => t + (b.total_approved || 0), 0);
  document.getElementById('batches-count').textContent = n
    ? mfT(n === 1 ? 'bb.f.count_1' : 'bb.f.count_n').replace('{n}', n).replace('{x}', fmtCurrency(sum)) : '';
  if (!n) line(bbT('bb.f.empty'));
  else tbody.innerHTML = _batchesCache.map(b => `<tr style="cursor:pointer;" onclick="openBatchDetail(${b.id})">
      <td data-sort-value="${escapeHtml(b.project_title || '')}"><a class="crf-name" href="#batch-${b.id}" onclick="event.preventDefault();">${escapeHtml(b.project_title || b.code)}</a><small>${escapeHtml(b.code)}</small></td>
      <td>${escapeHtml(b.client_name || '—')}</td>
      <td data-sort-value="${escapeHtml(b.period_start || '')}">${b.period_start && b.period_end ? `${fmtDate(b.period_start)} – ${fmtDate(b.period_end)}` : '—'}</td>
      <td>${bbStatusBadge(b.status)}</td>
      <td>${b.status !== 'draft' ? '—' : `${escapeHtml(b.validator || '—')}${b.mine ? `<div><span class="btn btn-secondary btn-sm">${bbT('bb.f.go')}</span></div>` : ''}`}</td>
      <td class="mono text-right" data-sort-value="${b.total_approved || 0}"><b>${fmtCurrency(b.total_approved)}</b>${b.total_lost > 0.005 ? `<small class="is-bad">${bbT('crf.w.lost')} ${fmtCurrency(b.total_lost)}</small>` : ''}</td>
      <td onclick="event.stopPropagation()">${b.invoice_number
        ? `<a class="mf-link" href="#" onclick="goToInvoice(${b.invoice_id}); return false;">${escapeHtml(b.invoice_number)}</a>${b.invoice_issue_date ? `<small>${fmtDate(b.invoice_issue_date)}</small>` : ''}`
        : '<span class="text-muted">—</span>'}</td></tr>`).join('');
  // /finance#batch-12: si apre una volta sola
  const m = /^#batch-(\d+)$/.exec(location.hash);
  if (m) {
    history.replaceState(null, '', location.pathname + location.search);
    openBatchDetail(Number(m[1]));
  }
}

// ── dettaglio ─────────────────────────────────────────────────
let _currentBatch = null;
const bbr = { rows: [], choice: {}, touched: new Set() };

async function openBatchDetail(batchId) {
  let b;
  try { b = await api('GET', `/finance/api/billing/${batchId}`); }
  catch (e) { toast(e.message || '', 'error'); return; }
  _currentBatch = b;
  if (typeof mfSetAIContext === 'function') mfSetAIContext('billing_batch', b.id, `cost report ${b.code || ''} ${b.project_title || ''}`.trim(), { modal: 'modal-batch-detail' });
  b._composableCount = 1;
  if (b.status === 'approved' && b.project_id && b.actions?.emit) {
    try { b._composableCount = ((await api('GET', `/finance/api/billing/composable-batches?project_id=${b.project_id}`)).batches || []).length; }
    catch (_) { /* resta la fattura singola */ }
  }
  bbr.rows = crfMerge((b.lines || []).map(l => ({
    key: 'b' + l.id, line: l, type: l.job_deliverable_id ? 'deliverable' : 'line', description: l.description, unit: l.unit,
    kind: `${(l.total_proposed || 0) - l.within > 0.02 ? 'over' : 'ready'}|${l.total_approved}|${l.notes || ''}`,
    quoted: l.total_quoted || 0, done: l.total_proposed || 0, amount: l.total_proposed || 0, within: l.within,
    beyond: mfRound((l.total_proposed || 0) - l.within), quantity_quoted: 0, quantity_done: l.quantity || 0,
  })));
  bbr.touched = new Set();
  bbr.choice = Object.fromEntries(bbr.rows.map(r => [r.key, bbStart(r)]));
  bbRender();
  openModal('modal-batch-detail');
}

// quello che è già stato deciso su una riga, detto come scelta
function bbStart(r) {
  const approved = mfRound((r.line.total_approved || 0) * (r.keys ? r.keys.length : 1));
  const split = r.within > 0.02 && r.beyond > 0.02;
  if (approved >= r.amount - 0.005) return { mode: 'bill', amount: split ? r.within : r.amount, rest: r.type === 'line' || r.keys ? 'later' : 'lost' };
  if (Math.abs(approved - (split ? r.within : 0)) < 0.01) return { mode: 'lost', amount: split ? r.within : 0, rest: 'lost' };
  return { mode: 'partial', amount: approved, rest: 'lost' };
}

const bbCanValidate = () => !!(_currentBatch.status === 'draft' && _currentBatch.actions?.validate);

function bbRender() {
  const b = _currentBatch, act = b.actions || {};
  document.getElementById('bd-title').innerHTML = `${escapeHtml(b.project_title || b.code)} <span class="text-sm text-muted">${escapeHtml([b.client_name, b.code].filter(Boolean).join(' · '))}</span>`;
  // azioni rare, accanto a rimandare e validare
  const more = [
    act.billed_outside ? `<button type="button" onclick="markBilledOutside(${b.id})">${bbT('bb.btn.billed_outside')}</button>` : '',
    act.cancel ? `<button type="button" onclick="cancelBatch(${b.id}, ${jsArg(b.code)})">${bbT('bb.btn.cancel')}</button>` : '',
    b.status === 'invoiced' && b.invoice_id ? `<button type="button" onclick="openStornoModal(${b.invoice_id}, ${jsArg(b.invoice_number || '')})">${bbT('bb.d.storno')}</button>` : '',
  ].join('');
  document.getElementById('bd-more').innerHTML = more ? `<div class="row-acts">${more}</div>` : '';

  const r = b.referent;
  const note = (html, cls) => `<p class="text-sm ${cls || 'text-muted'}" style="margin:8px 0 0;">${html}</p>`;
  document.getElementById('bd-meta').innerHTML = `
    <div class="crf-totals">
      <div><span>${bbT('bb.d.sent')}</span><b>${fmtCurrency(b.total_proposed)}</b><small>${b.period_start && b.period_end ? bbT('bb.d.period', { a: fmtDate(b.period_start), b: fmtDate(b.period_end) }) : ''}</small></div>
      <div><span>${bbT('crf.beyond')}</span><b class="${bbr.rows.some(x => x.beyond > 0.02) ? 'is-warn' : ''}">${fmtCurrency(bbr.rows.reduce((t, x) => t + x.beyond, 0))}</b><small>&nbsp;</small></div>
      <div><span>${bbStatusBadge(b.status)}</span><b id="bd-now"></b><small id="bd-lost" class="is-bad"></small></div>
    </div>
    ${b.returned_note ? note(`${bbT('bb.returned_note')}: ${escapeHtml(b.returned_note)}`, 'is-warn') : ''}
    ${b.notes ? note(escapeHtml(b.notes)) : ''}
    ${r && r.name && b.status === 'draft' ? note(`${bbT('bb.validator')}: ${escapeHtml(r.name)}${r.reason !== 'assigned' && r.assigned_name ? ` (${bbT('bb.instead_of')} ${escapeHtml(r.assigned_name)})` : ''}`) : ''}`;

  const over = bbr.rows.filter(x => x.beyond > 0.02), ready = bbr.rows.filter(x => x.beyond <= 0.02);
  document.getElementById('bd-lines').innerHTML = (over.length ? bbGroup('over', over) : '') + (ready.length ? bbGroup('ready', ready, true) : '')
    || `<p class="text-muted">${bbT('crf.f.none')}</p>`;
  document.getElementById('bd-history').innerHTML = renderBatchHistory(b);
  bbFoot();
  renderLossPanel(b.project_id);
  if (typeof mfApplySearchable === 'function') mfApplySearchable(document.getElementById('bd-lines'));
}

function bbGroup(kind, rows, isOpen) {
  const can = bbCanValidate(), sum = rows.reduce((t, r) => t + r.amount, 0);
  const [title, sub] = kind === 'over' && _currentBatch.status !== 'draft' ? ['crf.beyond', ''] : ['crf.g.' + kind, `${bbT(`crf.g.${kind}_sub`)} · `];
  const head = `<b>${bbT(title)}</b> <span class="text-muted">· ${sub}${rows.length} ${bbT(rows.length === 1 ? 'crf.item_1' : 'crf.item_n')}, ${fmtCurrency(sum)}</span>`;
  const table = `<div class="table-wrap"><table class="crf-table"><thead><tr><th>${bbT('crf.col.item')}</th><th class="text-right">${bbT('crf.quoted')}</th>
    <th class="text-right">${bbT('bb.d.sent_col')}</th>${can ? `<th>${bbT('crf.col.choice')}</th>` : `<th class="text-right">${bbT('bb.d.approved_col')}</th>`}</tr></thead>
    <tbody>${rows.map(bbRow).join('')}</tbody></table></div>`;
  if (kind === 'ready') return `<details class="crf-group" ${isOpen ? 'open' : ''}><summary class="crf-head">${head}</summary>${table}</details>`;
  const all = can ? `<button type="button" class="btn btn-ghost btn-sm" onclick="bbQuotedOnly()">${bbT('bb.d.quoted_all')}</button>` : '';
  return `<section class="crf-group mb-4"><div class="crf-head bd-head"><span>${head}</span>${all}</div>${table}</section>`;
}

function bbRow(r) {
  const l = r.line, act = _currentBatch.actions || {};
  const sub = [r.type === 'deliverable' ? mfT('tm.deliverable') : '', r.unit && r.quantity_done && l.unit_price
    ? `${Number(r.quantity_done).toLocaleString('it-IT', { maximumFractionDigits: 2 })} ${CRF_UNITS[r.unit.toLowerCase()] ? mfT('crf.u.' + CRF_UNITS[r.unit.toLowerCase()]) : r.unit} × ${fmtCurrency(l.unit_price)}` : ''].filter(Boolean).join(' · ');
  const approved = mfRound((l.total_approved || 0) * (r.keys ? r.keys.length : 1)), lost = mfRound(r.amount - approved);
  // chi ha inviato il cost report ma non valida può solo segnare perso
  const drop = !bbCanValidate() && act.drop_extras && !r.keys && approved > 0.01
    ? `<div>${l.beyond > 0.01 && r.within > 0.02 ? `<button class="btn btn-ghost btn-sm" onclick="dropBatchLineExtras(${l.id})" title="${bbT('bb.drop_hint')}">${bbT('bb.btn.drop')}</button>` : ''}
       <button class="btn btn-ghost btn-sm" onclick="dropBatchLineExtras(${l.id}, true)" title="${bbT('bb.drop_all_hint')}">${bbT('bb.btn.drop_all')}</button></div>` : '';
  return `<tr id="bbr-${r.key}"><td><div class="crf-name">${escapeHtml(r.description || '')}${r.keys ? ` <span class="text-muted">× ${r.keys.length}</span>` : ''}</div>
      <small>${escapeHtml(sub)}</small>${l.notes ? `<small>${escapeHtml(l.notes)}</small>` : ''}</td>
    <td class="mono text-right">${l.is_extra ? `<span class="text-muted">${bbT('bb.d.not_in_quote')}</span>` : fmtCurrency(r.quoted)}</td>
    <td class="mono text-right"><b>${fmtCurrency(r.amount)}</b>${r.beyond > 0.02 && r.within > 0.02 ? `<small class="is-warn">${bbT('crf.of_which_beyond', { x: fmtCurrency(r.beyond) })}</small>` : ''}</td>
    ${bbCanValidate() ? `<td class="crf-choice">${bbChoice(r)}</td>`
      : `<td class="mono text-right"><b>${fmtCurrency(approved)}</b>${lost > 0.005 ? `<small class="is-bad">${bbT('crf.w.lost')} ${fmtCurrency(lost)}</small>` : ''}${drop}</td>`}</tr>`;
}

function bbChoice(r) {
  const ch = bbr.choice[r.key];
  const say = mfChoiceSentence(r, ch).replace(mfT('crf.w.bill'), mfT('bb.w.bill'));
  return `${mfChoiceControl(r.key, r, ch, 'bbSet')}${say ? `<small>${escapeHtml(say)}</small>` : ''}
    ${r.beyond > 0.02 && !r.keys ? `<button type="button" class="btn btn-ghost btn-sm" onclick="openReferBatchLineToSales(${r.line.id})">${bbT('bb.d.to_sales')}</button>` : ''}`;
}

function bbSet(key, field, value) {
  const r = bbr.rows.find(x => x.key === key), ch = bbr.choice[key];
  if (!r) return;
  bbr.touched.add(key);
  if (field === 'amount') {
    const n = mfRound(Number(value));
    if (!(n >= 0) || n > r.amount + 0.005) toast(mfT('crf.amount_range').replace('{x}', fmtCurrency(r.amount)), 'warning');
    ch.amount = Math.min(r.amount, Math.max(0, n || 0));
  } else ch[field] = value;
  const cell = document.querySelector(`#bbr-${key} .crf-choice`);
  cell.innerHTML = bbChoice(r);
  if (typeof mfApplySearchable === 'function') mfApplySearchable(cell);
  const focus = field === 'mode' ? (value === 'partial' ? cell.querySelector('input') : cell.querySelector(`.is-${value}`))
    : field === 'amount' ? null : cell.querySelector('select');
  if (focus) focus.focus();
  bbFoot();
}

function bbQuotedOnly() {
  bbr.rows.filter(r => r.beyond > 0.02).forEach(r => bbSet(r.key, 'mode', 'lost'));
}

function bbTotals() {
  let bill = 0, lost = 0, beyond = 0, newLost = 0; const items = [];
  for (const r of bbr.rows) {
    const touched = bbr.touched.has(r.key), n = r.keys ? r.keys.length : 1;
    if (!touched) {
      const a = mfRound((r.line.total_approved || 0) * n);
      bill += a; lost += r.amount - a; beyond += Math.max(0, a - r.within);
      continue;
    }
    let rowBill = 0;
    for (const a of mfChoiceSplit(r, bbr.choice[r.key])) {
      rowBill += a.bill; lost += a.lost; newLost += a.lost;
      items.push({ line_id: Number(a.key.slice(1)), bill: a.bill, lost: a.lost, expected: a.expected });
    }
    bill += rowBill; beyond += Math.max(0, rowBill - r.within);
  }
  return { bill: mfRound(bill), lost: mfRound(lost), beyond: mfRound(beyond), newLost: mfRound(newLost), items };
}

const BB_REASONS = ['manager_discount', 'extra_lost', 'client_complaint', 'rounding', 'written_off', 'other'];

function bbFoot() {
  const b = _currentBatch, act = b.actions || {}, f = document.getElementById('bd-footer');
  const t = bbTotals();
  document.getElementById('bd-now').textContent = fmtCurrency(t.bill);
  document.getElementById('bd-lost').textContent = t.lost > 0.005 ? `${mfT('crf.w.lost')} ${fmtCurrency(t.lost)}` : '';
  const say = text => `<span class="bd-say">${text}</span>`;
  if (bbCanValidate()) {
    const keep = { reason: document.getElementById('bd-reason')?.value, note: document.getElementById('bd-note')?.value };
    const empty = t.bill <= 0.005 && t.lost <= 0.005;
    const text = empty ? bbT('bb.d.all_later') : t.bill <= 0.005 ? bbT('bb.d.nothing')
      : `${bbT('bb.d.invoice')} <b>${fmtCurrency(t.bill)}</b>${t.beyond > 0.02 ? ` <span class="is-warn">${bbT('bb.d.beyond_ok', { x: fmtCurrency(t.beyond) })}</span>` : ''}`;
    f.innerHTML = `${t.newLost > 0.005 ? `<div class="bd-reason"><select class="form-select" id="bd-reason" aria-label="${bbT('bb.d.reason')}"><option value="">${bbT('bb.d.reason')}…</option>${BB_REASONS.map(x => `<option value="${x}">${bbT('bb.reason.' + x)}</option>`).join('')}</select>
        <input class="form-input" id="bd-note" maxlength="500" placeholder="${bbT('bb.d.note')}" aria-label="${bbT('bb.d.note')}"></div>` : ''}
      ${say(text)}<button class="btn btn-secondary" onclick="returnBatch(${b.id})">${bbT('bb.btn.return')}</button>
      <button class="btn btn-primary" id="bd-validate" onclick="bbValidate()" ${empty ? 'disabled' : ''}>${bbT('bb.btn.validate')}</button>`;
    if (t.newLost > 0.005) {
      document.getElementById('bd-reason').value = keep.reason || '';
      document.getElementById('bd-note').value = keep.note || '';
      if (typeof mfApplySearchable === 'function') mfApplySearchable(f);
    }
    return;
  }
  const close = `<button class="btn btn-secondary" onclick="closeModal('modal-batch-detail')">${bbT('btn.close')}</button>`;
  if (act.emit) {
    const others = (b._composableCount || 1) - 1;
    f.innerHTML = `${close}${others > 0 ? `<button class="btn btn-secondary" onclick="closeModal('modal-batch-detail'); openComposeInvoiceModalForProject(${b.project_id})">${bbT('bb.d.join', { n: others })}</button>` : ''}
      <button class="btn btn-primary" onclick="openEmitInvoice()">${bbT('bb.d.emit')}</button>`;
  } else if (b.status === 'invoiced') {
    const pdf = b.invoice_id ? `/finance/api/billing/invoice/${b.invoice_id}/pdf` : `/finance/api/billing/${b.id}/invoice-pdf`;
    f.innerHTML = `${close}${b.invoice_id ? `<button class="btn btn-secondary" onclick="closeModal('modal-batch-detail'); goToInvoice(${b.invoice_id})">${bbT('bb.d.go_invoice')}</button>` : ''}
      <a class="btn btn-primary" href="${pdf}" target="_blank" rel="noopener">${bbT('bb.d.pdf')}</a>`;
  } else {
    const wait = { draft: 'bb.waiting_validation', approved: 'bb.waiting_invoice' }[b.status];
    f.innerHTML = (wait ? say(bbT(wait)) : '') + close;
  }
}

async function bbValidate() {
  const b = _currentBatch, t = bbTotals(), reason = document.getElementById('bd-reason');
  if (t.newLost > 0.005 && !reason.value) { toast(mfT('crf.need_reason'), 'warning'); reason.focus(); return; }
  if (t.bill <= 0.005 && !confirm(mfT('bb.confirm_close'))) return;
  const btn = document.getElementById('bd-validate');
  btn.disabled = true;
  const fd = new FormData();
  if (t.items.length) fd.append('decisions', JSON.stringify(t.items));
  if (t.newLost > 0.005) {
    fd.append('loss_reason', reason.value);
    fd.append('notes', document.getElementById('bd-note').value.trim());
  }
  try {
    await api('POST', `/finance/api/billing/${b.id}/approve`, fd);
    toast(mfT(t.bill <= 0.005 ? 'bb.closed_ok' : 'bb.validated_ok'), 'success');
    await openBatchDetail(b.id);
    await loadBatches();
  } catch (e) {
    toast(e.message || '', 'error', 8000);
    btn.disabled = false;
  }
}

// ── azioni sul cost report ────────────────────────────────────
async function bbPost(path, data, ok, reopen) {
  const fd = new FormData();
  Object.entries(data || {}).forEach(([k, v]) => fd.append(k, v));
  try {
    const r = await api('POST', `/finance/api/billing/${path}`, fd);
    toast(typeof ok === 'function' ? ok(r) : mfT(ok), 'success');
    if (reopen) await openBatchDetail(reopen); else closeModal('modal-batch-detail');
    await loadBatches();
  } catch (e) { toast(e.message || '', 'error', 6000); }
}

async function dropBatchLineExtras(lineId, whole) {
  const l = _currentBatch && _currentBatch.lines.find(x => x.id === lineId);
  if (!l) return;
  const note = prompt(`${l.description}: ${fmtCurrency(whole ? l.total_approved : l.beyond)}\n${mfT(whole ? 'bb.prompt_drop_all' : 'bb.prompt_drop')}`, '');
  if (note === null) return;
  await bbPost(`${_currentBatch.id}/lines/${lineId}/drop-extras`, whole ? { notes: note, whole: 'true' } : { notes: note },
    r => `${mfT(whole ? 'bb.drop_all_ok' : 'bb.drop_ok')} −${fmtCurrency(r.lost)}`, _currentBatch.id);
}

async function returnBatch(batchId) {
  const note = (prompt(mfT('bb.prompt_return')) || '').trim();
  if (note) await bbPost(`${batchId}/return`, { note }, 'bb.returned_ok');
}

async function markBilledOutside(batchId) {
  const reference = (prompt(mfT('bb.prompt_outside')) || '').trim();
  if (reference) await bbPost(`${batchId}/billed-outside`, { reference }, 'bb.outside_ok');
}

async function cancelBatch(batchId, code) {
  if (confirm(mfT('bb.confirm_cancel').replace('{c}', code))) await bbPost(`${batchId}/cancel`, {}, 'bb.cancelled_ok');
}

async function renderLossPanel(projectId) {
  const el = document.getElementById('bd-loss-panel');
  el.innerHTML = '';
  if (!projectId) return;
  try {
    const loss = await api('GET', `/finance/api/billing/loss/project/${projectId}`);
    if (!loss.count || _currentBatch?.project_id !== projectId) return;
    const why = Object.entries(loss.by_reason || {}).map(([r, v]) => `${bbT('bb.reason.' + r)} ${fmtCurrency(v.total)}`).join(', ');
    el.innerHTML = `<p class="text-sm text-muted" style="margin:12px 0 0;">${bbT('bb.d.losses')}: <b class="is-bad">${fmtCurrency(loss.total_lost)}</b> (${why})</p>`;
  } catch (_) { /* informazione in più: se manca, il dettaglio resta valido */ }
}
