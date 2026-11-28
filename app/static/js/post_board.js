// Post Monitor v2 — lavagna (F1). v3.5.0-alpha.172.325
// Righe = settimane, colonne = progetti (⇄ per invertire). Dati da
// /post-monitor/api/board; modifica celle con /api/cell (permesso
// edit_post_monitor); impostazioni fasi/mappa con manage_settings_global.
(function () {
  "use strict";
  const PB = { data: null, flip: false, editing: null, scrolled: false, phases: {} };
  const $ = (id) => document.getElementById(id);
  const esc = (s) => escapeHtml(s == null ? "" : String(s));
  const T = (k) => mfT(k);
  const LS = {
    get(k, d) { try { const v = localStorage.getItem("pb_" + k); return v == null ? d : v; } catch (e) { return d; } },
    set(k, v) { try { localStorage.setItem("pb_" + k, v); } catch (e) {} },
  };

  function iso(d) { return d.toISOString().slice(0, 10); }
  function addWeeks(d, n) { const x = new Date(d); x.setDate(x.getDate() + n * 7); return x; }
  function mondayOf(d) { const x = new Date(d); const wd = (x.getDay() + 6) % 7; x.setDate(x.getDate() - wd); return x; }
  function fmtWeek(isoStr) { const [y, m, d] = isoStr.split("-"); return `${d}/${m}/${y.slice(2)}`; }
  function fmtDate(v) { if (!v) return "—"; const [y, m, d] = v.split("-"); return `${d}/${m}/${y}`; }
  function money(v) { return (Number(v) || 0).toLocaleString(undefined, { maximumFractionDigits: 0 }) + " €"; }

  // ── caricamento ──────────────────────────────────────────
  async function load() {
    const params = new URLSearchParams({ start: $("pb-from").value, end: $("pb-to").value, idle: $("pb-idle").checked ? 1 : 0 });
    let data;
    try { data = await api("GET", "/post-monitor/api/board?" + params.toString()); }
    catch (e) { $("pb-table").innerHTML = `<tbody><tr><td style="padding:16px;color:var(--rose);">${esc(e.message)}</td></tr></tbody>`; return; }
    PB.data = data;
    PB.phases = {};
    data.phases.forEach((p) => { PB.phases[p.name] = p; });
    fillClients();
    renderLegend();
    renderUnmapped();
    render();
  }

  function fillClients() {
    const sel = $("pb-client"), cur = sel.value;
    const m = new Map();
    PB.data.projects.forEach((p) => { if (p.client_id) m.set(p.client_id, p.client || "—"); });
    const opts = [...m.entries()].sort((a, b) => a[1].localeCompare(b[1], undefined, { sensitivity: "base" }));
    sel.innerHTML = `<option value="">${esc(T("pb.client.all"))}</option>` +
      opts.map(([id, n]) => `<option value="${id}">${esc(n)}</option>`).join("");
    sel.value = opts.some(([id]) => String(id) === cur) ? cur : "";
    // F2: tipo lavorazione e producer dalla scheda lavorazione
    const fillSel = (id, allKey, values) => {
      const s = $(id), c = s.value;
      const vals = [...new Set(values.filter(Boolean))].sort((a, b) => a.localeCompare(b, undefined, { sensitivity: "base" }));
      s.innerHTML = `<option value="">${esc(T(allKey))}</option>` + vals.map((v) => `<option value="${esc(v)}">${esc(v)}</option>`).join("");
      s.value = vals.includes(c) ? c : "";
    };
    fillSel("pb-wtype", "pb.wtype.all", PB.data.projects.map((p) => (p.sheet || {}).work_type));
    fillSel("pb-producer", "pb.producer.all", PB.data.projects.flatMap(producers));
  }

  function producers(p) {
    const pp = (p.sheet || {}).people || {};
    return [...(pp.producer_v || []), ...(pp.producer_a || [])];
  }

  function renderLegend() {
    $("pb-legend").innerHTML = PB.data.phases.map((p) =>
      `<span style="background:${esc(p.color)}" title="${esc([p.department, p.billing, p.description].filter(Boolean).join(" · "))}">${esc(p.name)} <small>${esc(p.code)}</small></span>`).join("");
  }

  function renderUnmapped() {
    const box = $("pb-unmapped");
    const u = PB.data.unmapped || [];
    if (!u.length || !window.PB_CAN_SETTINGS) { box.hidden = true; return; }
    box.hidden = false;
    box.innerHTML = `<span>${esc(T("pb.unmapped"))}</span>` +
      u.slice(0, 8).map((x) => `<code title="${x.count}">${esc(x.label)}</code>`).join("") +
      `<button class="btn btn-ghost btn-sm" id="pb-unmapped-open">${esc(T("pb.unmapped_open"))}</button>`;
    $("pb-unmapped-open").onclick = openSettings;
  }

  // ── filtri ───────────────────────────────────────────────
  function filtered() {
    const q = $("pb-q").value.trim().toLowerCase();
    const client = $("pb-client").value, status = $("pb-status").value;
    const wtype = $("pb-wtype").value, prod = $("pb-producer").value;
    return PB.data.projects.filter((p) => {
      if (client && String(p.client_id) !== client) return false;
      if (wtype && (p.sheet || {}).work_type !== wtype) return false;
      if (prod && !producers(p).includes(prod)) return false;
      if (status === "active" && p.status !== "active") return false;
      if (status === "other" && p.status === "active") return false;
      if (q && ![p.code, p.title, p.client].some((v) => (v || "").toLowerCase().includes(q))) return false;
      return true;
    });
  }

  function deptOk(phase) {
    const d = $("pb-dept").value;
    if (!d) return true;
    const pd = (PB.phases[phase] || {}).department || "";
    return d === "Prod" ? pd === "Prod" : (pd === d || pd === "V+A");
  }

  function cellView(cell) {
    if (!cell) return null;
    const toks = cell.tokens.filter((t) => !t.phase || deptOk(t.phase));
    if (!toks.length && cell.tokens.length) return null;          // tutto filtrato dal reparto
    const shown = toks.slice(0, 2), hidden = toks.length - shown.length;
    const colors = shown.map((t) => (PB.phases[t.phase] || {}).color).filter(Boolean);
    let bg = "";
    if (colors.length === 1) bg = colors[0];
    else if (colors.length > 1) bg = `linear-gradient(90deg, ${colors[0]} 50%, ${colors[1]} 50%)`;
    return {
      text: shown.map((t) => t.text).join(" / ") + (hidden > 0 ? ` +${hidden}` : ""),
      bg, fc: shown.some((t) => t.forecast), free: toks.some((t) => t.free),
      all: toks, cleared: cell.source !== "auto" && !cell.tokens.length,
    };
  }

  function cellTitle(p, w, cell, v) {
    const lines = [`${p.code || ""} ${p.title || ""} — ${fmtWeek(w)}`];
    if (v && v.all.length) v.all.forEach((t) => lines.push("• " + t.text));
    if (cell) {
      lines.push(T(cell.source === "auto" ? "pb.src.auto" : cell.source === "import" ? "pb.src.import" : "pb.src.manual"));
      if (cell.diff) lines.push(T("pb.src.diff") + " " + (cell.auto_text || "—"));
      if (cell.stale_forecast) lines.push(T("pb.src.stale"));
      if (cell.note) lines.push("✎ " + cell.note);
    }
    return lines.join("\n");
  }

  function tdHtml(pi, w) {
    const p = PB.cols[pi], cell = p.cells[w], v = cellView(cell);
    const cls = [], style = [];
    if (!v) cls.push(cell ? "" : "pb-empty");
    if (v && v.bg) style.push(`background:${esc(v.bg)}`);
    if (v && !v.bg) style.push("color:var(--text)");
    if (v && v.fc) cls.push("pb-fc");
    if (v && v.free) cls.push("pb-free");
    if (v && v.cleared) cls.push("pb-cleared");
    if (cell && cell.source !== "auto") cls.push("pb-manual");
    if (cell && cell.stale_forecast) cls.push("pb-stale");
    if (window.PB_CAN_EDIT) cls.push("pb-editable");
    const extra = (cell && cell.diff ? `<span class="pb-diff"></span>` : "") + (cell && cell.note ? `<span class="pb-note">✎</span>` : "");
    return `<td class="${cls.join(" ")}" style="${style.join(";")}" data-p="${pi}" data-w="${w}" title="${esc(cellTitle(p, w, cell, v))}">${extra}${esc(v ? v.text : "")}</td>`;
  }

  function headHtml(p, pi) {
    const nxt = p.next ? `${fmtWeek(p.next.week)} · ${p.next.text}` : "";
    return `<span class="pb-h-code">${esc(p.code || "")}</span><span class="pb-h-title">${esc(p.title || "")}</span>` +
      (nxt ? `<span class="pb-h-next">→ ${esc(nxt)}</span>` : "");
  }

  // ── disegno ──────────────────────────────────────────────
  function render() {
    if (!PB.data) return;
    PB.cols = filtered();
    const weeks = PB.data.weeks, today = PB.data.today_week;
    const tbl = $("pb-table");
    $("pb-scroll").classList.toggle("pb-flip", PB.flip);
    if (!PB.cols.length) { tbl.innerHTML = `<tbody><tr><td style="padding:20px;color:var(--text2);">${esc(T("pb.empty"))}</td></tr></tbody>`; return; }
    let h = "";
    if (!PB.flip) {
      h += `<thead><tr><th class="pb-corner">${esc(T("pb.week"))}</th>` +
        PB.cols.map((p, i) => `<th data-hp="${i}">${headHtml(p, i)}</th>`).join("") + "</tr></thead><tbody>";
      let prevMonth = null;
      weeks.forEach((w) => {
        const m = w.slice(0, 7), cls = [w === today ? "pb-today" : "", prevMonth && m !== prevMonth ? "pb-month" : ""].join(" ");
        prevMonth = m;
        h += `<tr class="${cls}" data-week="${w}"><th>${fmtWeek(w)}</th>` + PB.cols.map((p, i) => tdHtml(i, w)).join("") + "</tr>";
      });
    } else {
      h += `<thead><tr><th class="pb-corner">${esc(T("pb.project"))}</th>` +
        weeks.map((w) => `<th style="${w === today ? "background:#3b47b8;color:#fff;" : ""}">${fmtWeek(w)}</th>`).join("") + "</tr></thead><tbody>";
      PB.cols.forEach((p, i) => {
        h += `<tr><th data-hp="${i}">${headHtml(p, i)}</th>` + weeks.map((w) => tdHtml(i, w)).join("") + "</tr>";
      });
    }
    tbl.innerHTML = h + "</tbody>";
    if (!PB.scrolled && !PB.flip) {
      const row = tbl.querySelector(`tr[data-week="${today}"]`);
      if (row) { $("pb-scroll").scrollTop = Math.max(0, row.offsetTop - 120); PB.scrolled = true; }
    }
  }

  // ── scheda progetto al passaggio del mouse ───────────────
  function showCard(th) {
    const p = PB.cols[+th.dataset.hp];
    if (!p) return;
    const pop = $("pb-card-pop");
    const quotes = (p.quotes || []).map((q) => `${esc(q.number)} · ${money(q.total)}`).join("<br>") || "—";
    const jobs = (p.jobs || []).map((j) => esc(j.code || j.title)).join(", ") || "—";
    const shoot = p.shoot_start || p.shoot_end ? `${fmtDate(p.shoot_start)} → ${fmtDate(p.shoot_end)}` : "—";
    const sh = p.sheet || {}, pp = sh.people || {};
    const tri = (v) => (v === "yes" ? "✓" : v === "no" ? "✗" : "?");
    const ppl = (role, key) => (pp[role] || []).length ? `<dt>${esc(T(key))}</dt><dd>${esc(pp[role].join(", "))}</dd>` : "";
    pop.innerHTML = `<b>${esc(p.title)}</b> <span class="text-xs text-muted">${esc(p.code || "")}</span>
      <dl>
        <dt>${esc(T("pb.c.client"))}</dt><dd>${esc(p.client || "—")}</dd>
        <dt>${esc(T("ps.work_type"))}</dt><dd>${esc(sh.work_type || "—")}</dd>
        <dt>${esc(T("ps.flags"))}</dt><dd>PO ${tri(sh.po_status)} · ${esc(T("ps.agreement"))} ${tri(sh.agreement_status)} · ${esc(T("ps.post_plan"))} ${tri(sh.post_plan_status)}</dd>
        ${ppl("post_spv", "ps.role.post_spv")}${ppl("producer_v", "ps.role.producer_v")}${ppl("producer_a", "ps.role.producer_a")}
        ${ppl("colorist", "ps.role.colorist")}${ppl("mixer", "ps.role.mixer")}
        <dt>${esc(T("pb.c.status"))}</dt><dd>${esc(p.status || "—")}${p.project_type ? " · " + esc(p.project_type) : ""}</dd>
        <dt>${esc(T("pb.c.director"))}</dt><dd>${esc(p.director || "—")}</dd>
        <dt>${esc(T("pb.c.producer"))}</dt><dd>${esc(p.producer || "—")}</dd>
        <dt>DOP</dt><dd>${esc(p.dop || "—")}</dd>
        <dt>${esc(T("pb.c.shoot"))}</dt><dd>${shoot}</dd>
        <dt>${esc(T("pb.c.post"))}</dt><dd>${fmtDate(p.post_start)}</dd>
        <dt>${esc(T("pb.c.delivery"))}</dt><dd>${fmtDate(p.delivery_deadline)}</dd>
        <dt>${esc(T("pb.c.next"))}</dt><dd>${p.next ? esc(fmtWeek(p.next.week) + " · " + p.next.text) : "—"}</dd>
        ${p.quotes ? `<dt>${esc(T("pb.c.quotes"))}</dt><dd>${quotes}</dd>` : ""}
        <dt>${esc(T("pb.c.jobs"))}</dt><dd>${jobs}</dd>
      </dl>
      <div class="text-xs text-muted" style="margin-top:6px;">${esc(T("pb.c.click"))}</div>`;
    const r = th.getBoundingClientRect();
    pop.hidden = false;
    const left = Math.min(window.innerWidth - 336, Math.max(8, r.left));
    const top = r.bottom + 6 + pop.offsetHeight > window.innerHeight ? Math.max(8, r.top - pop.offsetHeight - 6) : r.bottom + 6;
    pop.style.left = left + "px";
    pop.style.top = top + "px";
  }

  // ── editor cella ─────────────────────────────────────────
  let previewTimer = null;
  function openEditor(td) {
    const p = PB.cols[+td.dataset.p], w = td.dataset.w, cell = p.cells[w];
    PB.editing = { p, w, cell };
    $("pb-ed-title").textContent = `${p.code || ""} ${p.title || ""}`.trim();
    $("pb-ed-week").textContent = T("pb.ed.week") + " " + fmtWeek(w);
    $("pb-ed-text").value = cell ? cell.tokens.map((t) => t.text).join(" / ") : "";
    $("pb-ed-note").value = (cell && cell.note) || "";
    $("pb-ed-auto").textContent = cell && cell.source !== "auto"
      ? `${T("pb.ed.auto_was")} ${cell.auto_text || "—"}` : (cell ? T("pb.ed.from_planning") : "");
    $("pb-ed-auto-btn").style.display = cell && cell.source !== "auto" ? "" : "none";
    const ed = $("pb-editor");
    ed.hidden = false;
    const r = td.getBoundingClientRect();
    ed.style.left = Math.min(window.innerWidth - 356, Math.max(8, r.left)) + "px";
    ed.style.top = (r.bottom + 6 + ed.offsetHeight > window.innerHeight ? Math.max(8, r.top - ed.offsetHeight - 6) : r.bottom + 6) + "px";
    preview();
    $("pb-ed-text").focus();
    $("pb-ed-text").select();
  }
  function closeEditor() { $("pb-editor").hidden = true; PB.editing = null; }

  function preview() {
    clearTimeout(previewTimer);
    previewTimer = setTimeout(async () => {
      const txt = $("pb-ed-text").value;
      if (!txt.trim()) { $("pb-ed-preview").innerHTML = `<span class="text-xs text-muted" style="color:var(--text2)">${esc(T("pb.ed.empty"))}</span>`; return; }
      try {
        const r = await api("GET", "/post-monitor/api/parse?text=" + encodeURIComponent(txt));
        $("pb-ed-preview").innerHTML = r.tokens.map((t) => {
          const c = (PB.phases[t.phase] || {}).color;
          const label = t.free != null ? t.free : t.phase + (t.mod ? " " + t.mod : "");
          return `<span class="${t.forecast ? "fc" : ""}" style="background:${c ? esc(c) : "var(--bg3)"};${c ? "" : "color:var(--text)"}">${esc(label)}${t.forecast ? " ?" : ""}${t.free != null ? " ⚠" : ""}</span>`;
        }).join("");
      } catch (e) { /* anteprima facoltativa */ }
    }, 200);
  }

  async function saveCell(text) {
    const e = PB.editing;
    if (!e) return;
    try {
      if (text === null) {
        await api("DELETE", `/post-monitor/api/cell?project_id=${e.p.id}&week=${e.w}`);
      } else {
        const fd = new FormData();
        fd.append("project_id", e.p.id); fd.append("week", e.w); fd.append("text", text);
        fd.append("note", $("pb-ed-note").value);
        await api("PUT", "/post-monitor/api/cell", fd);
      }
      closeEditor();
      toast(T("pb.saved"), "success");
      const st = $("pb-scroll").scrollTop, sl = $("pb-scroll").scrollLeft;
      await load();
      $("pb-scroll").scrollTop = st; $("pb-scroll").scrollLeft = sl;
    } catch (err) { toast(err.message, "error"); }
  }

  // ── impostazioni ─────────────────────────────────────────
  async function openSettings() {
    let s;
    try { s = await api("GET", "/post-monitor/api/settings"); } catch (e) { toast(e.message, "error"); return; }
    const depts = ["", "Prod", "V", "A", "V+A"];
    $("pb-set-phases").innerHTML = s.phases.map((p) => `
      <tr data-id="${p.id}">
        <td><b style="font-weight:600;">${esc(p.name)}</b></td>
        <td><input class="form-input" data-f="code" value="${esc(p.code)}" style="width:70px;"></td>
        <td><input type="color" data-f="color" value="${esc(p.color)}" style="width:44px;padding:0;"></td>
        <td><select class="form-select" data-f="department" data-no-search="true">${depts.map((d) => `<option value="${d}" ${d === (p.department || "") ? "selected" : ""}>${d || "—"}</option>`).join("")}</select></td>
        <td><input class="form-input" data-f="billing" value="${esc(p.billing || "")}" style="width:110px;"></td>
        <td><input class="form-input" type="number" min="0" max="100" step="1" data-f="weight_pct" value="${p.weight_pct}" style="width:70px;"></td>
        <td><input type="checkbox" data-f="is_active" ${p.is_active ? "checked" : ""}></td>
      </tr>`).join("");
    $("pb-set-phases").querySelectorAll("[data-f]").forEach((el) => {
      el.onchange = async () => {
        const fd = new FormData();
        fd.append(el.dataset.f, el.type === "checkbox" ? el.checked : el.value);
        try { await api("PUT", `/post-monitor/api/settings/phases/${el.closest("tr").dataset.id}`, fd); toast(T("pb.saved"), "success"); load(); }
        catch (e) { toast(e.message, "error"); }
      };
    });
    const phaseOpts = (sel) => `<option value="">${esc(T("pb.set.hide"))}</option>` +
      s.phases.map((p) => `<option value="${esc(p.name)}" ${p.name === sel ? "selected" : ""}>${esc(p.name)}</option>`).join("");
    $("pb-map-phase").innerHTML = phaseOpts("");
    $("pb-set-map").innerHTML = s.map.map((m) => `
      <tr data-id="${m.id}" data-label="${esc(m.label)}">
        <td style="width:50%;">${esc(m.label)}</td>
        <td><select class="form-select" data-no-search="true">${phaseOpts(m.include ? m.phase : "")}</select></td>
        <td style="width:30px;"><button class="btn btn-ghost btn-sm" data-del style="color:var(--rose);">✕</button></td>
      </tr>`).join("");
    $("pb-set-map").querySelectorAll("tr").forEach((tr) => {
      tr.querySelector("select").onchange = (ev) => saveMap(tr.dataset.label, ev.target.value);
      tr.querySelector("[data-del]").onclick = async () => {
        try { await api("DELETE", `/post-monitor/api/settings/map/${tr.dataset.id}`); tr.remove(); load(); }
        catch (e) { toast(e.message, "error"); }
      };
    });
    const u = (PB.data && PB.data.unmapped) || [];
    if (u.length && !$("pb-map-label").value) $("pb-map-label").value = u[0].label;
    openModal("pb-settings-modal");
  }

  async function saveMap(label, phase) {
    const fd = new FormData();
    fd.append("label", label); fd.append("phase", phase || ""); fd.append("include", phase ? "true" : "false");
    try { await api("POST", "/post-monitor/api/settings/map", fd); toast(T("pb.saved"), "success"); load(); return true; }
    catch (e) { toast(e.message, "error"); return false; }
  }

  // ── importazione dal Google Sheet ────────────────────────
  function impMapping() {
    const m = {};
    document.querySelectorAll("#pb-imp-rows select[data-code]").forEach((s) => {
      if (s.dataset.changed === "1") m[s.dataset.code] = Number(s.value || 0);
    });
    return m;
  }
  function impForm() {
    const f = $("pb-imp-file").files[0];
    if (!f) { toast(T("pb.imp.nofile"), "error"); return null; }
    const fd = new FormData();
    fd.append("file", f);
    fd.append("mapping_json", JSON.stringify(impMapping()));
    return fd;
  }
  async function impPreview() {
    const fd = impForm();
    if (!fd) return;
    let p;
    try { p = await api("POST", "/post-monitor/api/import/preview", fd); } catch (e) { toast(e.message, "error"); return; }
    $("pb-imp-result").hidden = false;
    $("pb-imp-summary").textContent = `${p.matched}/${p.codes.length} ${T("pb.imp.matched")} · ${p.cells} ${T("pb.imp.cells_n")}` +
      (p.conflicts ? ` · ${p.conflicts} ${T("pb.imp.conflicts")}` : "") + (p.first_week ? ` · ${fmtWeek(p.first_week)} → ${fmtWeek(p.last_week)}` : "");
    const opts = (sel) => `<option value="0">${esc(T("pb.imp.skip"))}</option>` +
      p.all_projects.map((x) => `<option value="${x.id}" ${x.id === sel ? "selected" : ""}>${esc(x.label)}</option>`).join("");
    const badge = { code: "", title: T("pb.imp.by_title"), manual: T("pb.imp.by_hand"), none: "", ignored: "" };
    $("pb-imp-rows").innerHTML = p.codes.map((r) => `
      <tr style="${r.project_id ? "" : "opacity:.7"}">
        <td><b style="font-weight:600;">${esc(r.code)}</b><div class="text-xs text-muted">${esc(r.title || "")}</div></td>
        <td>${r.cells}</td>
        <td><select class="form-select" data-no-search="true" data-code="${esc(r.code)}">${opts(r.project_id)}</select>
          ${badge[r.match] ? `<span class="text-xs text-muted">${esc(badge[r.match])}</span>` : ""}</td>
      </tr>`).join("");
    $("pb-imp-rows").querySelectorAll("select").forEach((s) => { s.onchange = () => { s.dataset.changed = "1"; }; });
  }
  async function impApply(btn) {
    if (btn.dataset.armed !== "1") {     // conferma a due clic, senza finestre del browser
      const o = btn.textContent; btn.dataset.armed = "1"; btn.textContent = T("pb.imp.confirm");
      setTimeout(() => { btn.dataset.armed = ""; btn.textContent = o; }, 4000);
      return;
    }
    btn.dataset.armed = "";
    const fd = impForm();
    if (!fd) return;
    fd.append("overwrite", $("pb-imp-overwrite").checked);
    try {
      const r = await api("POST", "/post-monitor/api/import/apply", fd);
      toast(`${r.written} ${T("pb.imp.written")}` + (r.skipped ? ` · ${r.skipped} ${T("pb.imp.skipped")}` : ""), "success");
      $("pb-imp-result").hidden = true;
      load();
    } catch (e) { toast(e.message, "error"); }
  }

  // ── avvio ────────────────────────────────────────────────
  window.pbReload = () => load();
  // F6 (α.172.328): stato corrente per export e link (progetti filtrati, periodo)
  window.pbExportState = () => ({
    ids: PB.data ? filtered().map((p) => p.id) : [],
    start: $("pb-from").value, end: $("pb-to").value, idle: $("pb-idle").checked ? 1 : 0,
  });
  function init() {
    if (!$("pb-table")) return;
    const today = mondayOf(new Date());
    $("pb-from").value = LS.get("from", iso(addWeeks(today, -4)));
    $("pb-to").value = LS.get("to", iso(addWeeks(today, 26)));
    PB.flip = LS.get("flip", "0") === "1";
    $("pb-idle").checked = LS.get("idle", "0") === "1";
    ["pb-q", "pb-client", "pb-status", "pb-dept", "pb-wtype", "pb-producer"].forEach((id) => $(id).addEventListener("input", render));
    $("pb-idle").onchange = () => { LS.set("idle", $("pb-idle").checked ? "1" : "0"); load(); };
    ["pb-from", "pb-to"].forEach((id) => $(id).onchange = () => { LS.set(id.slice(3), $(id).value); PB.scrolled = false; load(); });
    $("pb-today").onclick = () => {
      $("pb-from").value = iso(addWeeks(today, -4)); $("pb-to").value = iso(addWeeks(today, 26));
      LS.set("from", $("pb-from").value); LS.set("to", $("pb-to").value); PB.scrolled = false; load();
    };
    $("pb-flip").onclick = () => { PB.flip = !PB.flip; LS.set("flip", PB.flip ? "1" : "0"); PB.scrolled = false; render(); };
    $("pb-legend-btn").onclick = () => { $("pb-legend").hidden = !$("pb-legend").hidden; };
    if ($("pb-settings-btn")) $("pb-settings-btn").onclick = openSettings;
    if ($("pb-imp-preview")) $("pb-imp-preview").onclick = impPreview;
    if ($("pb-imp-apply")) $("pb-imp-apply").onclick = function () { impApply(this); };
    if ($("pb-map-add")) $("pb-map-add").onclick = async () => {
      const lab = $("pb-map-label").value.trim();
      if (!lab) return;
      if (await saveMap(lab, $("pb-map-phase").value)) { $("pb-map-label").value = ""; openSettings(); }
    };
    const tbl = $("pb-table");
    tbl.addEventListener("mouseover", (e) => { const th = e.target.closest("th[data-hp]"); if (th) showCard(th); });
    tbl.addEventListener("mouseout", (e) => { if (e.target.closest("th[data-hp]")) $("pb-card-pop").hidden = true; });
    tbl.addEventListener("click", (e) => {
      const th = e.target.closest("th[data-hp]");
      if (th) { $("pb-card-pop").hidden = true; const p = PB.cols[+th.dataset.hp]; if (p && window.pmOpenDrawer) window.pmOpenDrawer(p.id); return; }
      const td = e.target.closest("td[data-p]");
      if (td && window.PB_CAN_EDIT) openEditor(td);
    });
    $("pb-ed-text").addEventListener("input", preview);
    $("pb-ed-text").addEventListener("keydown", (e) => {
      if (e.key === "Enter") { e.preventDefault(); saveCell($("pb-ed-text").value); }
      if (e.key === "Escape") closeEditor();
    });
    $("pb-ed-save").onclick = () => saveCell($("pb-ed-text").value);
    $("pb-ed-clear").onclick = () => saveCell("");
    $("pb-ed-auto-btn").onclick = () => saveCell(null);
    $("pb-ed-cancel").onclick = closeEditor;
    document.addEventListener("mousedown", (e) => {
      if (!$("pb-editor").hidden && !e.target.closest("#pb-editor") && !e.target.closest("td[data-p]")) closeEditor();
    });
    load().then(() => {
      $("pb-ed-list").innerHTML = PB.data.phases.flatMap((p) => [p.name, p.name + " START", p.name + " END"])
        .map((v) => `<option value="${esc(v)}">`).join("");
    });
  }

  document.addEventListener("DOMContentLoaded", init);
})();
