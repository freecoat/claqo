// Post Monitor v2 — F2 scheda lavorazione. v3.5.0-alpha.172.327
// Sezione nel pannello progetto della lavagna: tipo lav., PO, accordo,
// PAWS, piano di post, persone (risorse o nomi liberi), note e
// fatturazione per fase-trigger. API: /post-monitor/api/sheet/{id}.
(function () {
  "use strict";
  const esc = (s) => escapeHtml(s == null ? "" : String(s));
  const T = (k) => mfT(k);
  const ROLES = ["colorist", "mixer", "post_spv", "producer_v", "producer_a"];
  const PTYPES = ["feature_film", "short_film", "series", "documentary", "spot", "music_video", "corporate", "internal"];
  const TRI = ["yes", "no", "unknown"];
  const MISS = { work_type: "ps.work_type", project_type: "ps.format", po: "ps.po", agreement: "ps.agreement",
                 post_plan: "ps.post_plan", post_spv: "ps.role.post_spv", producer: "ps.producer" };
  let S = null, box = null;

  function fmtDate(v) { if (!v) return "—"; const [y, m, d] = v.split("-"); return `${d}/${m}/${y}`; }
  function money(v) { return (Number(v) || 0).toLocaleString("it-IT", { style: "currency", currency: "EUR" }); }
  function triLabel(v) { return T("ps." + (v || "unknown")); }
  function ptypeLabel(v) { return v ? (PTYPES.includes(v) ? T("ps.ptype." + v) : v) : "—"; }
  function safeUrl(u) { return /^https?:\/\//i.test(u || "") ? u : null; }

  async function load(projectId, container) {
    box = container;
    box.innerHTML = `<div class="pm-drawer-empty">…</div>`;
    try { S = await api("GET", "/post-monitor/api/sheet/" + projectId); }
    catch (e) { box.innerHTML = `<div class="pm-drawer-empty">${esc(e.message)}</div>`; return; }
    view();
  }

  // ── lettura ──────────────────────────────────────────────
  function view() {
    const kv = (label, value) => `<dt>${esc(label)}</dt><dd>${value}</dd>`;
    const ppl = (r) => (S.people[r] || []).map((x) => esc(x.label) + (x.resource_id ? "" : ` <span class="text-xs text-muted">(${esc(T("ps.external"))})</span>`)).join(", ") || "—";
    const plan = safeUrl(S.post_plan_url);
    const miss = S.missing.length
      ? `<span class="ps-badge ps-warn">${esc(T("ps.data_missing"))} ${S.missing.map((m) => esc(T(MISS[m] || m))).join(", ")}</span>`
      : `<span class="ps-badge ps-ok">${esc(T("ps.data_ok"))}</span>`;
    let h = `<div class="pm-drawer-section">
      <h4 style="display:flex;align-items:center;gap:8px;">${esc(T("ps.title"))}
        ${S.can_edit ? `<button class="btn btn-ghost btn-sm" id="ps-edit" style="margin-left:auto;">${esc(T("ps.edit"))}</button>` : ""}</h4>
      <div style="margin-bottom:8px;">${miss}</div>
      <dl class="pm-drawer-kv">
        ${kv(T("ps.work_type"), esc(S.work_type || "—"))}
        ${kv(T("ps.format"), esc(ptypeLabel(S.project_type)))}
        ${kv(T("ps.director"), esc(S.director || "—"))}
        ${kv("DOP", esc(S.dop || "—"))}
        ${kv("PO", esc(triLabel(S.po_status)) + (S.po_number ? " · " + esc(S.po_number) : ""))}
        ${kv(T("ps.agreement"), esc(triLabel(S.agreement_status)) + (S.agreement_signed_at ? " · " + fmtDate(S.agreement_signed_at) : ""))}
        ${kv("PAWS", esc(triLabel(S.paws_status)))}
        ${kv(T("ps.post_plan"), esc(triLabel(S.post_plan_status)) + (plan ? ` · <a href="${esc(plan)}" target="_blank" rel="noopener noreferrer" style="color:#a8b3ff;">${esc(T("ps.open_link"))}</a>` : ""))}
        ${ROLES.map((r) => kv(T("ps.role." + r), ppl(r))).join("")}
        ${S.notes ? kv(T("ps.notes"), esc(S.notes).replace(/\n/g, "<br>")) : ""}
        ${"economic_notes" in S && S.economic_notes ? kv(T("ps.economic_notes"), esc(S.economic_notes).replace(/\n/g, "<br>")) : ""}
      </dl></div>`;
    if (S.billing) h += billingHtml();
    box.innerHTML = h;
    if (S.can_edit) box.querySelector("#ps-edit").onclick = edit;
    box.querySelectorAll("[data-bmark]").forEach((b) => { b.onclick = () => markForm(b.dataset.bmark); });
    box.querySelectorAll("[data-bclear]").forEach((b) => { b.onclick = () => saveBilling(b.dataset.bclear, {}); });
  }

  function billingHtml() {
    if (!S.billing.length) return "";
    const rows = S.billing.map((b) => {
      const exp = b.expected ? fmtDate(b.expected) + (b.forecast ? ` <i class="text-xs">${esc(T("ps.b.forecast"))}</i>` : "") : "—";
      let st = `<span class="ps-badge ps-${b.status}">${esc(T("ps.b.st." + b.status))}</span>`;
      if (b.status === "invoiced") {
        st += `<div class="text-xs">${fmtDate(b.invoiced_on)}${b.invoice ? " · " + esc(b.invoice.number) + " · " + money(b.invoice.total) : ""}</div>`;
      } else if (b.suggestion) {
        st += `<div class="text-xs text-muted">${esc(T("ps.b.suggest"))} ${esc(b.suggestion.number)} (${fmtDate(b.suggestion.issue_date)})</div>`;
      }
      if (b.note) st += `<div class="text-xs text-muted">✎ ${esc(b.note)}</div>`;
      const act = !S.can_edit_billing ? "" : b.status === "invoiced"
        ? `<button class="btn btn-ghost btn-sm" data-bclear="${esc(b.phase)}">${esc(T("ps.b.unmark"))}</button>`
        : `<button class="btn btn-ghost btn-sm" data-bmark="${esc(b.phase)}">${esc(T("ps.b.mark"))}</button>`;
      return `<tr data-brow="${esc(b.phase)}"><td><span class="ps-dot" style="background:${esc(b.color)}"></span>${esc(b.phase)}<div class="text-xs text-muted">${esc(b.billing || "")}</div></td>
        <td>${exp}</td><td>${st}</td><td style="text-align:right;">${act}</td></tr>`;
    }).join("");
    return `<div class="pm-drawer-section"><h4>${esc(T("ps.billing"))}</h4>
      <table class="pm-drawer-table"><thead><tr><th>${esc(T("ps.b.phase"))}</th><th>${esc(T("ps.b.expected"))}</th><th>${esc(T("ps.b.status"))}</th><th></th></tr></thead>
      <tbody>${rows}</tbody></table></div>`;
  }

  function markForm(phase) {
    const b = S.billing.find((x) => x.phase === phase);
    const tr = box.querySelector(`tr[data-brow="${CSS.escape(phase)}"]`);
    if (!b || !tr) return;
    const sel = (b.suggestion || {}).id;
    const today = new Date().toISOString().slice(0, 10);
    const opts = `<option value="">${esc(T("ps.b.no_invoice"))}</option>` + (S.invoices || []).map((i) =>
      `<option value="${i.id}" ${i.id === sel ? "selected" : ""}>${esc(i.number)} · ${fmtDate(i.issue_date)} · ${money(i.total)}</option>`).join("");
    const row = document.createElement("tr");
    row.innerHTML = `<td colspan="4"><div class="ps-bform">
      <label>${esc(T("ps.b.invoice"))}<select class="form-select" data-f="inv">${opts}</select></label>
      <label>${esc(T("ps.b.date"))}<input type="date" class="form-input" data-f="date" value="${sel ? "" : today}"></label>
      <label>${esc(T("ps.b.note"))}<input type="text" class="form-input" data-f="note" maxlength="300" value="${esc(b.note || "")}"></label>
      <div><button class="btn btn-primary btn-sm" data-f="ok">${esc(T("pb.ed.save"))}</button>
      <button class="btn btn-ghost btn-sm" data-f="no">${esc(T("pb.ed.cancel"))}</button></div></div></td>`;
    tr.after(row);
    const f = (k) => row.querySelector(`[data-f="${k}"]`);
    f("no").onclick = () => row.remove();
    f("ok").onclick = () => saveBilling(phase, { invoice_id: f("inv").value, invoiced_on: f("date").value, note: f("note").value });
  }

  async function saveBilling(phase, v) {
    const fd = new FormData();
    fd.append("phase", phase);
    if (v.invoice_id) fd.append("invoice_id", v.invoice_id);
    if (v.invoiced_on) fd.append("invoiced_on", v.invoiced_on);
    if (v.note) fd.append("note", v.note);
    try { S.billing = await api("PUT", `/post-monitor/api/sheet/${S.project_id}/billing`, fd); toast(T("pb.saved"), "success"); view(); }
    catch (e) { toast(e.message, "error"); }
  }

  // ── modifica ─────────────────────────────────────────────
  function triSel(name, v) {
    return `<select class="form-select" name="${name}" data-no-search="true">` +
      TRI.map((x) => `<option value="${x}" ${x === (v || "unknown") ? "selected" : ""}>${esc(triLabel(x))}</option>`).join("") + "</select>";
  }

  function edit() {
    const res = S.resources || [];
    const dl = `<datalist id="ps-res">${res.map((r) => `<option value="${esc(r.name)}">${esc(r.role || "")}</option>`).join("")}</datalist>`
      + `<datalist id="ps-wt">${S.work_types.map((w) => `<option value="${esc(w)}">`).join("")}</datalist>`;
    const fld = (label, inner) => `<label class="ps-f"><span>${esc(label)}</span>${inner}</label>`;
    const inp = (name, v, extra = "") => `<input class="form-input" name="${name}" value="${esc(v || "")}" ${extra}>`;
    const pt = PTYPES.includes(S.project_type) || !S.project_type ? PTYPES : [S.project_type, ...PTYPES];
    const proj = S.can_edit_project ? [
      fld(T("ps.format"), `<select class="form-select" name="project_type" data-no-search="true"><option value="">—</option>` +
        pt.map((x) => `<option value="${esc(x)}" ${x === S.project_type ? "selected" : ""}>${esc(ptypeLabel(x))}</option>`).join("") + "</select>"),
      fld(T("ps.director"), inp("director", S.director, 'maxlength="255"')),
      fld("DOP", inp("dop", S.dop, 'maxlength="255"')),
    ].join("") : "";
    box.innerHTML = `<div class="pm-drawer-section"><h4>${esc(T("ps.title"))}</h4>${dl}
      <form id="ps-form" class="ps-form">
        ${fld(T("ps.work_type"), inp("work_type", S.work_type, 'list="ps-wt" maxlength="40"'))}
        ${proj}
        <div class="ps-row">${fld("PO", triSel("po_status", S.po_status))}${fld(T("ps.po_number"), inp("po_number", S.po_number, 'maxlength="80"'))}</div>
        <div class="ps-row">${fld(T("ps.agreement"), triSel("agreement_status", S.agreement_status))}${fld(T("ps.agreement_date"), `<input type="date" class="form-input" name="agreement_signed_at" value="${esc(S.agreement_signed_at || "")}">`)}</div>
        <div class="ps-row">${fld("PAWS", triSel("paws_status", S.paws_status))}${fld(T("ps.post_plan"), triSel("post_plan_status", S.post_plan_status))}</div>
        ${fld(T("ps.post_plan_url"), inp("post_plan_url", S.post_plan_url, 'type="url" maxlength="500" placeholder="https://…"'))}
        <div class="text-xs text-muted" style="margin:6px 0;">${esc(T("ps.people_hint"))}</div>
        ${ROLES.map((r) => fld(T("ps.role." + r), inp("people_" + r, (S.people[r] || []).map((x) => x.label).join(", "), 'list="ps-res" maxlength="400"'))).join("")}
        ${fld(T("ps.notes"), `<textarea class="form-input" name="notes" rows="3" maxlength="4000">${esc(S.notes || "")}</textarea>`)}
        ${"economic_notes" in S ? fld(T("ps.economic_notes"), `<textarea class="form-input" name="economic_notes" rows="3" maxlength="4000">${esc(S.economic_notes || "")}</textarea>`) : ""}
        <div style="display:flex;gap:8px;margin-top:10px;">
          <button type="submit" class="btn btn-primary btn-sm">${esc(T("pb.ed.save"))}</button>
          <button type="button" class="btn btn-ghost btn-sm" id="ps-cancel">${esc(T("pb.ed.cancel"))}</button>
        </div>
      </form></div>`;
    box.querySelector("#ps-cancel").onclick = view;
    box.querySelector("#ps-form").addEventListener("submit", (e) => { e.preventDefault(); save(e.target); });
  }

  function parsePeople(text) {
    const byName = new Map((S.resources || []).map((r) => [r.name.trim().toLowerCase(), r.id]));
    return text.split(/[,;\n]/).map((s) => s.trim()).filter(Boolean).map((n) => {
      const id = byName.get(n.toLowerCase());
      return id ? { resource_id: id } : { name: n };
    });
  }

  async function save(form) {
    const fd = new FormData();
    const skip = new Set(ROLES.map((r) => "people_" + r));
    new FormData(form).forEach((v, k) => { if (!skip.has(k)) fd.append(k, v); });
    const people = {};
    ROLES.forEach((r) => { people[r] = parsePeople(form.elements["people_" + r].value); });
    fd.append("people_json", JSON.stringify(people));
    try {
      const out = await api("PUT", "/post-monitor/api/sheet/" + S.project_id, fd);
      S = Object.assign(S, out);
      toast(T("pb.saved"), "success");
      view();
      if (window.pbReload) window.pbReload();
    } catch (e) { toast(e.message, "error"); }
  }

  window.psRenderSheet = load;
})();
