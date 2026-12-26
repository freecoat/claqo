/* Cost report, scheda «Da fatturare» (α.172.410).
 *
 * Una fotografia del progetto e una scelta per voce: Fattura, Parziale, Perso,
 * Rimanda. I conti li fa il server (cost_report_flow.py); qui si traduce la
 * scelta in quanto fatturare e quanto perdere, e lo si dice a parole. */

// Scelta → importi. Usata anche dalla validazione in Finanza.
const MF_CHOICES = ['bill', 'partial', 'lost', 'later'];

/* Righe di consegne uguali (17 volte lo stesso file) stanno su una riga sola:
 * la scelta vale per tutte, il parziale ne fattura quante ci stanno. */
function mfChoiceSplit(row, ch) {
  if (!row.keys) return [{ key: row.key, expected: row.amount, ...mfChoiceAmounts(row, ch) }];
  const one = { ...row, keys: null, amount: row.each, within: row.within / row.keys.length, beyond: row.beyond / row.keys.length };
  let left = mfRound(Math.min(row.amount, Math.max(0, Number(ch.amount) || 0)));
  return row.keys.map(key => {
    if (ch.mode !== 'partial') return { key, expected: row.each, ...mfChoiceAmounts(one, ch) };
    const bill = mfRound(Math.min(left, row.each));
    left = mfRound(left - bill);
    return { key, expected: row.each, bill, lost: bill > 0 || ch.rest === 'lost' ? mfRound(row.each - bill) : 0 };
  });
}

function mfRound(n) { return Math.round(n * 100) / 100; }

function mfChoiceAmounts(row, ch) {
  if (row.keys) return mfChoiceSplit(row, ch).reduce((t, x) => ({ bill: mfRound(t.bill + x.bill), lost: mfRound(t.lost + x.lost) }), { bill: 0, lost: 0 });
  const all = row.amount, split = row.beyond > 0.02 && row.within > 0.02;
  if (ch.mode === 'bill') return { bill: all, lost: 0 };
  if (ch.mode === 'lost') return split ? { bill: row.within, lost: row.beyond } : { bill: 0, lost: all };
  // una consegna non si divide tra due cost report: rimandata, resta fuori tutta
  if (ch.mode === 'later') return split && row.type === 'line' ? { bill: row.within, lost: 0 } : { bill: 0, lost: 0 };
  const bill = mfRound(Math.min(all, Math.max(0, Number(ch.amount) || 0)));
  return { bill, lost: ch.rest === 'lost' || row.type === 'deliverable' ? mfRound(all - bill) : 0 };
}

function mfChoiceControl(id, row, ch, handler) {
  const t = k => escapeHtml(mfT(k));
  const seg = `<div class="seg mf-choice" role="group" aria-label="${escapeHtml(row.description || '')}">${MF_CHOICES.map(m =>
    `<button type="button" class="${ch.mode === m ? 'active ' : ''}is-${m}" aria-pressed="${ch.mode === m}" onclick="${handler}('${id}','mode','${m}')">${t('crf.ch.' + m)}</button>`).join('')}</div>`;
  if (ch.mode !== 'partial') return seg;
  const rest = row.type === 'deliverable' && !row.keys
    ? `<span class="text-sm text-muted">${t('crf.rest_is_lost')}</span>`
    : `<select class="form-select" aria-label="${t('crf.rest')}" onchange="${handler}('${id}','rest',this.value)">
        <option value="later" ${ch.rest === 'later' ? 'selected' : ''}>${t(row.keys ? 'crf.rest_units_later' : 'crf.rest_later')}</option>
        <option value="lost" ${ch.rest === 'lost' ? 'selected' : ''}>${t('crf.rest_lost')}</option></select>`;
  return `${seg}<div class="mf-partial">
    <label class="text-sm" for="amt-${id}">${t('crf.amount')}</label>
    <input class="form-input" id="amt-${id}" type="number" min="0" max="${row.amount}" step="0.01" value="${ch.amount ?? ''}" onchange="${handler}('${id}','amount',this.value)">
    ${rest}</div>`;
}

function mfChoiceSentence(row, ch) {
  if (ch.mode === 'bill') return '';   // già scritto in «Da inviare»
  const { bill, lost } = mfChoiceAmounts(row, ch);
  const later = Math.round((row.amount - bill - lost) * 100) / 100;
  const parts = [];
  if (bill > 0.005) parts.push(`${mfT('crf.w.bill')} ${fmtCurrency(bill)}`);
  if (lost > 0.005) parts.push(`${mfT('crf.w.lost')} ${fmtCurrency(lost)}`);
  if (later > 0.005) parts.push(`${mfT('crf.w.later')} ${fmtCurrency(later)}`);
  return parts.join(' · ');
}

// ── scheda ────────────────────────────────────────────────────
const crf = { data: null, job: null, project: null, choice: {}, open: {} };
const crfT = k => escapeHtml(mfT(k));

async function crfLoad(projectId, jobId) {
  const root = document.getElementById('crf-root');
  if (!projectId) {
    crf.data = null;
    root.innerHTML = `<div class="card text-muted">${crfT('crf.no_project')}</div>`;
    return;
  }
  const get = j => api('GET', `/projects/api/${projectId}/cost-report${j ? '?job_id=' + j : ''}`);
  try {
    let d = await get(jobId);
    // un cost report diventa una fattura: con più clienti si guarda un preventivo alla volta
    if (!jobId && d.mixed_clients) { jobId = currentJobId; d = await get(jobId); }
    if (projectId !== crf.project || jobId !== crf.job) { crf.choice = {}; crf.open = {}; }
    d.lines = crfMerge(d.lines);
    crf.data = d; crf.job = jobId || null; crf.project = projectId;
  } catch (e) {
    root.innerHTML = `<div class="card" style="color:var(--rose);">${escapeHtml(e.message || '')}</div>`;
    return;
  }
  const keys = new Set(crf.data.lines.map(r => r.key));
  for (const k of Object.keys(crf.choice)) if (!keys.has(k)) delete crf.choice[k];
  for (const r of crf.data.lines) {
    crf.choice[r.key] = crf.choice[r.key]
      || { mode: r.kind === 'open' ? 'later' : 'bill', amount: r.within > 0.02 ? r.within : r.amount, rest: r.type === 'line' || r.keys ? 'later' : 'lost' };
  }
  crfRender();
}

function crfMerge(lines) {
  const out = [], seen = new Map();
  for (const r of lines) {
    const sig = r.type === 'deliverable' ? [r.job_id, r.kind, r.description, r.unit, r.quoted, r.done, r.amount, r.within].join('|') : null;
    const g = sig && seen.get(sig);
    if (!g) { out.push(r); if (sig) seen.set(sig, r); continue; }
    if (!g.keys) { g.keys = [g.key]; g.each = g.amount; g.one = { ...g }; }
    g.keys.push(r.key);
    for (const f of ['quoted', 'done', 'amount', 'within', 'beyond', 'quantity_quoted', 'quantity_done']) g[f] = mfRound(g.one[f] * g.keys.length);
  }
  return out;
}

const crfMixed = () => new Set((crf.data?.jobs || []).map(j => j.client_id)).size > 1;

function crfRender() {
  const d = crf.data, m = d.money, tot = d.totals;
  const over = d.lines.filter(r => r.kind === 'over'), ready = d.lines.filter(r => r.kind === 'ready');
  const open = d.lines.filter(r => r.kind === 'open');
  const segs = [['billed', m.billed, 'green'], ['advance', m.advance, 'teal'], ['to_invoice', m.to_invoice, 'purple'],
                ['to_validate', m.to_validate, 'indigo'], ['in_quote', m.in_quote, 'text3'], ['to_send', m.to_send, 'amber'], ['lost', m.lost, 'rose']]
    .filter(s => s[1] > 0.005);
  const sum = segs.reduce((t, s) => t + s[1], 0) || 1;
  const root = document.getElementById('crf-root');
  root.innerHTML = `
    <div class="card mb-4">
      <div class="crf-totals">
        <div><span>${crfT('crf.quoted')}</span><b>${fmtCurrency(tot.quoted)}</b><small>${crfT('crf.quoted_sub')}</small></div>
        <div><span>${crfT('crf.done')}</span><b>${fmtCurrency(tot.done)}</b><small>${tot.quoted > 0 ? Math.round(tot.done / tot.quoted * 100) + '% ' + crfT('crf.of_quote') : ''}</small></div>
        <div><span>${crfT('crf.beyond')}</span><b class="${tot.beyond > 0.02 ? 'is-warn' : ''}">${tot.beyond > 0.02 ? '+' : ''}${fmtCurrency(tot.beyond)}</b>
          <small>${over.length ? `${over.length} ${crfT(over.length === 1 ? 'crf.to_decide_1' : 'crf.to_decide_n')}` : crfT('crf.nothing_to_decide')}</small></div>
      </div>
      ${segs.length ? `<div class="crf-bar" aria-hidden="true">${segs.map(s => `<i style="flex:${s[1] / sum} 1 0;background:var(--${s[2]});"></i>`).join('')}</div>
      <div class="crf-legend">${segs.map(s => `<span><i style="background:var(--${s[2]});"></i>${crfT('crf.m.' + s[0])} <b>${fmtCurrency(s[1])}</b></span>`).join('')}</div>` : ''}
      ${d.left_in_open_batch > 0.005 ? `<p class="text-sm text-muted" style="margin:10px 0 0;">${crfT('crf.left_note').replace('{x}', fmtCurrency(d.left_in_open_batch))}</p>` : ''}
    </div>
    <ol class="crf-steps mb-4">${d.steps.map((s, i) => {
      const some = s.amount > 0.005;
      const who = s.people.length ? escapeHtml(s.people.slice(0, 2).join(', ') + (s.people.length > 2 ? ` +${s.people.length - 2}` : '')) : crfT('crf.nobody');
      const what = some ? `${fmtCurrency(s.amount)} ${crfT('crf.wait.' + s.step)}${s.days > 0 ? ' ' + crfT(s.days === 1 ? 'crf.since_1' : 'crf.since_n').replace('{n}', s.days) : ''}` : crfT('crf.nothing_waiting');
      return `<li class="${some && s.mine ? 'is-mine' : ''}"><b>${i + 1}. ${crfT('crf.step.' + s.step)}</b>
        <span>${some && s.mine ? `<strong>${crfT('crf.your_turn')}</strong> ` : ''}${what}</span><small>${who}</small></li>`;
    }).join('')}</ol>
    ${over.length ? crfGroup('over', over, true) : ''}
    ${ready.length ? crfGroup('ready', ready, crf.open.ready ?? true) : ''}
    ${open.length ? crfGroup('open', open, crf.open.open ?? true) : ''}
    ${d.lines.length || d.left_in_open_batch > 0.005 ? '' : `<div class="card mb-4 text-muted">${crfT('crf.empty')}</div>`}
    ${crfBatches(d.batches)}
    <div id="crf-foot" class="crf-foot"></div>`;
  crfFoot();
  if (typeof mfApplySearchable === 'function') mfApplySearchable(root);
}

function crfGroup(kind, rows, isOpen) {
  const total = rows.reduce((t, r) => t + r.amount, 0);
  const head = `<b>${crfT('crf.g.' + kind)}</b> <span class="text-muted">· ${crfT('crf.g.' + kind + '_sub')} · ${rows.length} ${crfT(rows.length === 1 ? 'crf.item_1' : 'crf.item_n')}, ${fmtCurrency(total)}</span>`;
  const table = `<div class="table-wrap"><table class="crf-table"><thead><tr><th>${crfT('crf.col.item')}</th><th class="text-right">${crfT('crf.quoted')}</th>
    <th class="text-right">${crfT('crf.col.done')}</th><th class="text-right">${crfT('crf.col.left')}</th><th>${crfT('crf.col.choice')}</th></tr></thead>
    <tbody>${rows.map(crfRow).join('')}</tbody></table></div>`;
  return kind === 'over'
    ? `<section class="card mb-4 crf-group is-over"><div class="crf-head bd-head"><span>${head}</span><a class="btn btn-ghost btn-sm" href="/projects/${crf.project}#extras">${crfT('xq.link')}</a></div>${table}</section>`
    : `<details class="card mb-4 crf-group" ${isOpen ? 'open' : ''} ontoggle="crf.open.${kind}=this.open"><summary class="crf-head">${head}</summary>${table}</details>`;
}

const CRF_UNITS = { hr: 'h', hour: 'h', day: 'day', pc: 'pc', allow: '', flat: '' };
function crfQty(r) {
  const n = q => Number(q).toLocaleString('it-IT', { maximumFractionDigits: 1 });
  if (r.is_extra || r.quoted <= 0.005) return mfT('crf.not_quoted');
  const u = CRF_UNITS[(r.unit || '').toLowerCase()];
  if (u === '') return '';
  const unit = u ? mfT('crf.u.' + u) : (r.unit || '');
  return mfT('crf.qty').replace('{q}', n(r.quantity_quoted)).replace('{d}', n(r.quantity_done)).replace('{u}', unit);
}

function crfRow(r) {
  const ch = crf.choice[r.key], many = crf.data.jobs.length > 1 && !crf.job;
  const sub = [r.type === 'deliverable' ? mfT('tm.deliverable') : '', crfQty(r), many ? r.job_code : ''].filter(Boolean).join(' · ');
  return `<tr id="crf-${r.key}"><td><div class="crf-name">${escapeHtml(r.description || '')}${r.keys ? ` <span class="text-muted">× ${r.keys.length}</span>` : ''}</div><small>${escapeHtml(sub)}</small></td>
    <td class="mono text-right">${fmtCurrency(r.quoted)}</td><td class="mono text-right">${fmtCurrency(r.done)}</td>
    <td class="mono text-right"><b>${fmtCurrency(r.amount)}</b>${r.beyond > 0.02 ? `<small class="is-warn">${crfT('crf.of_which_beyond').replace('{x}', fmtCurrency(r.beyond))}</small>` : ''}</td>
    <td class="crf-choice">${crfChoice(r, ch)}</td></tr>`;
}

function crfChoice(r, ch) {
  if (!crf.data.can_send) return '<span class="text-muted">—</span>';
  return `${mfChoiceControl(r.key, r, ch, 'crfSet')}${ch.mode === 'bill' ? '' : `<small>${escapeHtml(mfChoiceSentence(r, ch))}</small>`}`;
}

function crfSet(key, field, value) {
  const r = crf.data.lines.find(x => x.key === key), ch = crf.choice[key];
  if (!r) return;
  if (field === 'amount') {
    const n = Math.round(Number(value) * 100) / 100;
    if (!(n >= 0) || n > r.amount + 0.005) toast(mfT('crf.amount_range').replace('{x}', fmtCurrency(r.amount)), 'warning');
    ch.amount = Math.min(r.amount, Math.max(0, n || 0));
  } else ch[field] = value;
  const cell = document.querySelector(`#crf-${key} .crf-choice`);
  cell.innerHTML = crfChoice(r, ch);
  if (typeof mfApplySearchable === 'function') mfApplySearchable(cell);
  const focus = field === 'mode' ? (value === 'partial' ? cell.querySelector('input') : cell.querySelector(`.is-${value}`))
    : field === 'amount' ? null : cell.querySelector('select');
  if (focus) focus.focus();
  crfFoot();
}

function crfTotals() {
  let bill = 0, lost = 0; const items = [];
  for (const r of crf.data.lines) {
    for (const a of mfChoiceSplit(r, crf.choice[r.key])) {
      bill += a.bill; lost += a.lost;
      if (a.bill > 0 || a.lost > 0) items.push(a);
    }
  }
  return { bill: Math.round(bill * 100) / 100, lost: Math.round(lost * 100) / 100, items };
}

function crfFoot() {
  const el = document.getElementById('crf-foot');
  if (!crf.data.can_send || !crf.data.lines.length) { el.innerHTML = ''; return; }
  const reason = document.getElementById('crf-reason')?.value || '';
  const t = crfTotals();
  const to = crf.data.steps[1].people.slice(0, 2).join(', ');
  const say = [t.bill > 0.005 ? `${crfT('crf.f.send')} <b>${fmtCurrency(t.bill)}</b>${to ? ` ${crfT('crf.f.to')} ${escapeHtml(to)}` : ''}` : '',
               t.lost > 0.005 ? `${crfT('crf.f.lost')} <b class="is-bad">${fmtCurrency(t.lost)}</b>` : ''].filter(Boolean).join(' · ');
  el.innerHTML = `<span>${say || crfT('crf.f.none')}</span>
    ${t.lost > 0.005 ? `<input class="form-input" id="crf-reason" maxlength="500" placeholder="${crfT('crf.f.reason')}" aria-label="${crfT('crf.f.reason')}">` : ''}
    <button class="btn btn-primary" id="crf-send" onclick="crfSend()" ${t.items.length ? '' : 'disabled'}>${crfT(t.bill > 0.005 || !t.items.length ? 'crf.f.btn_send' : 'wo.save')}</button>`;
  if (t.lost > 0.005) document.getElementById('crf-reason').value = reason;
}

async function crfSend() {
  const t = crfTotals(), reason = document.getElementById('crf-reason');
  if (t.lost > 0.005 && !reason.value.trim()) { toast(mfT('crf.need_reason'), 'warning'); reason.focus(); return; }
  const btn = document.getElementById('crf-send');
  btn.disabled = true;
  const fd = new FormData();
  fd.append('items', JSON.stringify(t.items));
  if (t.lost > 0.005) fd.append('reason', reason.value.trim());
  try {
    const r = await api('POST', `/projects/api/${crf.project}/cost-report/send`, fd);
    toast(r.batch_code ? mfT('crf.sent').replace('{c}', r.batch_code).replace('{x}', fmtCurrency(r.billed)) : `${mfT('wo.done')} −${fmtCurrency(r.lost)}`, 'success', 6000);
    crf.choice = {};
    await loadReport(currentJobId);
  } catch (e) {
    toast(e.message || '', 'error', 8000);
    btn.disabled = false;
    await crfLoad(crf.project, crf.job);
  }
}

const CRF_BATCH_COLOR = { draft: 'indigo', approved: 'purple', invoiced: 'green', billed_outside: 'green', returned: 'amber', cancelled: 'text3', closed: 'text3' };
function crfBatches(all) {
  const rows = all.filter(b => b.status !== 'cancelled'), hidden = all.length - rows.length;
  if (!all.length) return '';
  return `<section class="card mb-4 crf-group"><div class="crf-head"><b>${crfT('crf.sent_title')}</b></div>
    ${rows.length ? `<div class="table-wrap"><table class="crf-table"><tbody>${rows.map(b => `<tr>
      <td><a class="mono" href="/finance#batch-${b.id}">${escapeHtml(b.code)}</a>${b.returned_note && b.status === 'returned' ? `<small class="is-warn">${escapeHtml(b.returned_note)}</small>` : ''}</td>
      <td><span class="crf-dot"><i style="background:var(--${CRF_BATCH_COLOR[b.status] || 'text3'});"></i>${crfT('bb.st.' + b.status)}</span></td>
      <td class="text-muted">${b.period_start ? `${fmtDate(b.period_start)} – ${fmtDate(b.period_end)}` : ''}</td>
      <td class="mono text-right">${fmtCurrency(b.total)}${b.lost > 0.005 ? `<small class="is-bad">${crfT('crf.w.lost')} ${fmtCurrency(b.lost)}</small>` : ''}</td>
      <td class="text-right">${b.can_withdraw ? `<button class="btn btn-ghost btn-sm" onclick="withdrawBatch(${b.id}, ${jsArg(b.code)}, '${b.status}')">${crfT('crf.withdraw')}</button>` : ''}</td></tr>`).join('')}</tbody></table></div>` : ''}
    ${hidden ? `<p class="text-sm text-muted" style="margin:8px 0 0;">${crfT(hidden === 1 ? 'crf.cancelled_1' : 'crf.cancelled_n').replace('{n}', hidden)}</p>` : ''}</section>`;
}

// ── schede e scelta del preventivo ────────────────────────────
let crTab = 'flow';
let crTabStale = {};   // schede da caricare solo quando si aprono
function crShowTab(tab) {
  crTab = tab;
  document.querySelectorAll('#cr-tabs button').forEach(b => {
    b.classList.toggle('active', b.dataset.tab === tab);
    b.setAttribute('aria-selected', b.dataset.tab === tab);
  });
  document.querySelectorAll('[data-cr-tab]').forEach(el => { el.hidden = el.dataset.crTab !== tab; });
  if (crTabStale[tab] && currentJobId) {
    crTabStale[tab] = false;
    if (tab === 'hours') renderBookingSummary(currentJobId); else renderAdvancesCard();
  }
  crJobSelect();
}

function crJobSelect() {
  const wrap = document.getElementById('cr-job-wrap'), sel = document.getElementById('cr-job');
  const jobs = crf.data?.jobs || [];
  wrap.style.display = jobs.length > 1 ? '' : 'none';
  if (jobs.length < 2) return;
  const all = crTab === 'flow' && !crfMixed();
  sel.innerHTML = (all ? `<option value="">${crfT('crf.all_quotes')}</option>` : '')
    + jobs.map(j => `<option value="${j.id}">${escapeHtml(`${j.code} · ${j.title || ''}${crfMixed() && j.client ? ` (${j.client})` : ''}`)}</option>`).join('');
  sel.value = crTab === 'flow' ? (crf.job || '') : currentJobId;
  if (typeof mfApplySearchable === 'function') mfApplySearchable(wrap);
}

async function crPickJob(value) {
  if (crTab === 'flow' && !value) { await crfLoad(crf.project, null); crJobSelect(); return; }
  crf.job = Number(value);
  await loadReport(Number(value));
}
