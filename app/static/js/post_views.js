// Post Monitor v2 — F5 viste Sale, Personale, Audio + F6 export e link. v3.5.0-alpha.172.328
// Dati da /post-monitor/api/views/*; export da /post-monitor/export/*;
// link in sola lettura da /post-monitor/api/shares (permesso edit_post_monitor).
(function () {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const esc = (s) => escapeHtml(s == null ? "" : String(s));
  const T = (k) => mfT(k);
  const PV = { view: null, data: {}, ranges: {} };
  const LS = {
    get(k, d) { try { const v = localStorage.getItem("pv_" + k); return v == null ? d : v; } catch (e) { return d; } },
    set(k, v) { try { localStorage.setItem("pv_" + k, v); } catch (e) {} },
  };
  const HEX = /^#[0-9a-fA-F]{6}$/;

  function iso(d) { return d.toISOString().slice(0, 10); }
  function addDays(d, n) { const x = new Date(d); x.setDate(x.getDate() + n); return x; }
  function mondayOf(d) { const x = new Date(d); x.setDate(x.getDate() - ((x.getDay() + 6) % 7)); return x; }
  function fmtWeek(s) { const [y, m, d] = s.split("-"); return `${d}/${m}/${y.slice(2)}`; }
  function fmtDate(s) { if (!s) return "—"; const [y, m, d] = s.split("-"); return `${d}/${m}/${y}`; }
  function bg(c) { return c && HEX.test(c) ? `background:${c};color:#1b1f2e;` : ""; }

  function defaultRange(view) {
    const today = new Date();
    if (view === "audio") return { from: `${today.getFullYear()}-01-01`, to: `${today.getFullYear()}-12-31` };
    const m = mondayOf(today);
    return { from: iso(addDays(m, -14)), to: iso(addDays(m, 7 * 12)) };
  }

  function range(view) {
    if (!PV.ranges[view]) {
      const d = defaultRange(view);
      PV.ranges[view] = { from: LS.get(view + "_from", d.from), to: LS.get(view + "_to", d.to) };
    }
    return PV.ranges[view];
  }

  // ── caricamento ──────────────────────────────────────────
  async function show(view) {
    PV.view = view;
    // style.display: le classi .pb-bar-group/.pb-check impostano display e vincerebbero su [hidden]
    const vis = (id, on) => { $(id).style.display = on ? "" : "none"; };
    vis("pv-ctrl-rooms", view === "rooms");
    vis("pv-ctrl-range", view !== "rooms");
    vis("pv-all-wrap", view === "people");
    vis("pv-dept", view === "people");
    if (view !== "rooms") { const r = range(view); $("pv-from").value = r.from; $("pv-to").value = r.to; }
    $("pv-hint").textContent = T("pv.hint." + view);
    $("pv-body").innerHTML = `<div style="padding:16px;" class="text-muted">${esc(T("pv.loading"))}</div>`;
    let url;
    if (view === "rooms") url = "/post-monitor/api/views/rooms?year=" + encodeURIComponent($("pv-year").value);
    else url = `/post-monitor/api/views/${view}?` + new URLSearchParams({ start: $("pv-from").value, end: $("pv-to").value });
    try { PV.data[view] = await api("GET", url); }
    catch (e) { $("pv-body").innerHTML = `<div style="padding:16px;color:var(--rose);">${esc(e.message)}</div>`; return; }
    if (PV.view !== view) return;
    render();
  }

  function render() {
    const v = PV.view, d = PV.data[v];
    if (!d) return;
    if (v === "rooms") renderRooms(d);
    else if (v === "people") renderPeople(d);
    else renderAudio(d);
  }

  // ── Sale ─────────────────────────────────────────────────
  const ROOM_COLS = [["useful", "pv.r.useful"], ["worked", "pv.r.worked"], ["holiday_worked", "pv.r.holiday_worked"],
    ["holidays", "pv.r.holidays"], ["maintenance", "pv.r.maintenance"], ["lost", "pv.r.lost"], ["free", "pv.r.free"]];

  function occ(v) {
    const col = v >= 70 ? "var(--emerald, #34d399)" : v >= 40 ? "#f5c451" : "var(--rose, #f87171)";
    return `<div style="display:flex;align-items:center;gap:6px;min-width:90px;">
      <div style="flex:1;height:6px;background:var(--bg3);border-radius:3px;overflow:hidden;">
        <div style="width:${Math.min(100, v)}%;height:100%;background:${col};"></div></div><b>${v}%</b></div>`;
  }

  function renderRooms(d) {
    if (!d.rooms.length) { $("pv-body").innerHTML = `<div style="padding:16px;" class="text-muted">${esc(T("pv.r.none"))}</div>`; return; }
    const sems = [["H1", "pv.r.h1"], ["H2", "pv.r.h2"]];
    let h = `<table class="pb-set-table pv-table"><thead><tr><th rowspan="2">${esc(T("pv.r.room"))}</th>`;
    sems.forEach(([, k]) => { h += `<th colspan="${ROOM_COLS.length + 1}" style="text-align:center;">${esc(T(k))}</th>`; });
    h += `</tr><tr>`;
    sems.forEach(() => {
      ROOM_COLS.forEach(([, k]) => { h += `<th style="text-align:right;">${esc(T(k))}</th>`; });
      h += `<th>${esc(T("pv.r.occupancy"))}</th>`;
    });
    h += `</tr></thead><tbody>`;
    let dept = null;
    d.rooms.forEach((r) => {
      if (r.department !== dept) {
        dept = r.department;
        h += `<tr><td colspan="${1 + 2 * (ROOM_COLS.length + 1)}" class="pv-group">${esc(dept || T("pv.no_dept"))}</td></tr>`;
      }
      h += `<tr><td><b>${esc(r.name)}</b>${r.role ? `<div class="text-xs text-muted">${esc(r.role)}</div>` : ""}</td>`;
      sems.forEach(([s]) => {
        const x = r.semesters[s];
        ROOM_COLS.forEach(([k]) => {
          const warn = (k === "lost" && x[k] > 0) ? "color:var(--rose,#f87171);" : "";
          h += `<td style="text-align:right;${warn}">${x[k] || (k === "useful" ? 0 : "")}</td>`;
        });
        h += `<td>${occ(x.occupancy)}</td>`;
      });
      h += `</tr>`;
    });
    h += `</tbody></table>`;
    if (d.holidays.length) {
      h += `<div class="text-xs text-muted" style="padding:8px 10px;">${esc(T("pv.r.holiday_list"))}: ` +
        d.holidays.map((x) => `${esc(fmtDate(x.date))} ${esc(x.name)}`).join(" · ") + `</div>`;
    }
    $("pv-body").innerHTML = h;
  }

  // ── Personale ────────────────────────────────────────────
  function fillDepts(d) {
    const sel = $("pv-dept"), cur = sel.value;
    const depts = [...new Set(d.people.map((p) => p.department || ""))].sort((a, b) => a.localeCompare(b));
    sel.innerHTML = `<option value="">${esc(T("pb.dept.all"))}</option>` +
      depts.map((x) => `<option value="${esc(x)}">${esc(x || T("pv.no_dept"))}</option>`).join("");
    if (depts.includes(cur)) sel.value = cur;
  }

  function renderPeople(d) {
    fillDepts(d);
    const all = $("pv-all").checked, dept = $("pv-dept").value;
    const rows = d.people.filter((p) => (all || p.active) && (!dept || (p.department || "") === dept));
    if (!rows.length) { $("pv-body").innerHTML = `<div style="padding:16px;" class="text-muted">${esc(T("pv.p.none"))}</div>`; return; }
    let h = `<table class="pb-set-table pv-table pv-people"><thead><tr><th class="pv-sticky">${esc(T("pv.p.person"))}</th>`;
    d.weeks.forEach((w) => { h += `<th class="${w === d.today_week ? "pv-today" : ""}">${esc(fmtWeek(w))}</th>`; });
    h += `</tr></thead><tbody>`;
    let group = null;
    rows.forEach((p) => {
      if (p.department !== group) {
        group = p.department;
        h += `<tr><td colspan="${d.weeks.length + 1}" class="pv-group">${esc(group || T("pv.no_dept"))}</td></tr>`;
      }
      h += `<tr><td class="pv-sticky"><b>${esc(p.name)}</b>${p.freelance ? ` <span class="text-xs text-muted">(${esc(T("pv.p.freelance"))})</span>` : ""}` +
        `${p.role ? `<div class="text-xs text-muted">${esc(p.role)}</div>` : ""}</td>`;
      d.weeks.forEach((w) => {
        const items = p.cells[w] || [];
        h += `<td class="${w === d.today_week ? "pv-today" : ""}">` + items.map((x) => {
          const cls = x.kind === "absence" ? "pv-chip pv-abs" : x.kind === "internal" ? "pv-chip pv-int" : "pv-chip";
          const tip = [x.code, x.phase, `${x.days} ${T("pv.days")}`].filter(Boolean).join(" · ");
          return `<span class="${cls}" style="${bg(x.color)}" title="${esc(tip)}">${esc(x.label)}${x.days < 5 ? ` <small>${x.days}${esc(T("pv.d"))}</small>` : ""}</span>`;
        }).join("") + `</td>`;
      });
      h += `</tr>`;
    });
    $("pv-body").innerHTML = h + `</tbody></table>`;
  }

  // ── Audio ────────────────────────────────────────────────
  function renderAudio(d) {
    if (!d.projects.length) { $("pv-body").innerHTML = `<div style="padding:16px;" class="text-muted">${esc(T("pv.a.none"))}</div>`; return; }
    let h = `<table class="pb-set-table pv-table"><thead><tr>
      <th>${esc(T("pv.a.code"))}</th><th>${esc(T("pv.a.title"))}</th><th>${esc(T("pv.a.type"))}</th>
      <th>${esc(T("pv.a.start"))}</th><th>${esc(T("pv.a.end"))}</th><th>${esc(T("pv.a.client"))}</th>
      <th>${esc(T("pv.a.director"))}</th><th>${esc(T("pv.a.mixer"))}</th>`;
    d.rooms.forEach((r) => { h += `<th style="text-align:right;">${esc(r)}</th>`; });
    h += `</tr></thead><tbody>`;
    d.projects.forEach((p) => {
      const ptype = p.project_type ? T("ps.ptype." + p.project_type) : "";
      h += `<tr><td>${esc(p.code || "")}</td><td><b>${esc(p.title || "")}</b>` +
        (p.source === "board" ? ` <span class="text-xs text-muted" title="${esc(T("pv.a.from_board"))}">✎</span>` : "") +
        (!p.only_mix ? ` <span class="text-xs text-muted">${esc(T("pv.a.no_mix"))}</span>` : "") + `</td>
        <td>${esc(ptype.startsWith("ps.ptype.") ? p.project_type : ptype)}</td>
        <td>${esc(fmtDate(p.mix_start))}</td><td>${esc(fmtDate(p.mix_end))}</td>
        <td>${esc(p.client || "")}</td><td>${esc(p.director || "")}</td><td>${esc((p.mixer || []).join(", "))}</td>`;
      d.rooms.forEach((r) => { h += `<td style="text-align:right;">${p.rooms[r] || ""}</td>`; });
      h += `</tr>`;
    });
    if (d.rooms.length) {
      h += `<tr><td colspan="8" style="text-align:right;"><b>${esc(T("pv.a.total"))}</b></td>`;
      d.rooms.forEach((r) => { h += `<td style="text-align:right;"><b>${d.totals[r] || 0}</b></td>`; });
      h += `</tr>`;
    }
    $("pv-body").innerHTML = h + `</tbody></table>`;
  }

  // ── export ───────────────────────────────────────────────
  function download(url) { window.location.href = url; }

  function boardParams() {
    const s = window.pbExportState ? window.pbExportState() : { ids: [] };
    return new URLSearchParams({ start: s.start || "", end: s.end || "", idle: s.idle || 0, ids: (s.ids || []).join(",") });
  }

  function viewsParams() {
    const p = range("people"), a = range("audio");
    return new URLSearchParams({ year: $("pv-year").value, start: p.from, end: p.to, astart: a.from, aend: a.to });
  }

  // ── link in sola lettura ─────────────────────────────────
  const STATE_LABEL = { active: "px.sh.active", expired: "px.sh.expired", revoked: "px.sh.revoked" };

  async function loadShares() {
    let rows;
    try { rows = await api("GET", "/post-monitor/api/shares"); }
    catch (e) { $("px-sh-rows").innerHTML = `<tr><td colspan="5" style="color:var(--rose);">${esc(e.message)}</td></tr>`; return; }
    if (!rows.length) { $("px-sh-rows").innerHTML = `<tr><td colspan="5" class="text-muted">${esc(T("px.sh.none"))}</td></tr>`; return; }
    $("px-sh-rows").innerHTML = rows.map((r) => `<tr>
      <td><b>${esc(r.label)}</b><div class="text-xs text-muted">${r.project_ids.length ? `${r.project_ids.length} ${esc(T("px.sh.n_projects"))}` : esc(T("px.sh.all_short"))}</div></td>
      <td>${esc(T(STATE_LABEL[r.state]))}</td>
      <td>${esc(fmtDate(r.expires_at.slice(0, 10)))}</td>
      <td>${r.access_count}${r.last_access_at ? `<div class="text-xs text-muted">${esc(fmtDate(r.last_access_at.slice(0, 10)))}</div>` : ""}</td>
      <td>${r.state === "active" ? `<button class="btn btn-ghost btn-sm" data-revoke="${r.id}">${esc(T("px.sh.revoke"))}</button>` : ""}</td>
    </tr>`).join("");
    $("px-sh-rows").querySelectorAll("[data-revoke]").forEach((b) => {
      b.onclick = async () => {
        if (b.dataset.armed !== "1") { b.dataset.armed = "1"; b.textContent = T("px.sh.revoke_confirm"); return; }
        try { await api("DELETE", "/post-monitor/api/shares/" + encodeURIComponent(b.dataset.revoke)); toast(T("px.sh.revoked_ok"), "success"); loadShares(); }
        catch (e) { toast(e.message, "error"); }
      };
    });
  }

  function shareCount() {
    const s = window.pbExportState ? window.pbExportState() : { ids: [] };
    $("px-sh-count").textContent = $("px-sh-scope").value === "filtered" ? `${s.ids.length} ${T("px.sh.n_projects")}` : "";
  }

  function openShare() {
    $("px-sh-new").hidden = true;
    $("px-sh-url").value = "";
    shareCount();
    openModal("px-share-modal");
    loadShares();
  }

  async function createShare() {
    const s = window.pbExportState ? window.pbExportState() : { ids: [] };
    const scope = $("px-sh-scope").value;
    if (scope === "filtered" && !s.ids.length) { toast(T("px.sh.no_projects"), "error"); return; }
    const fd = new FormData();
    fd.append("label", $("px-sh-label").value.trim());
    fd.append("days", $("px-sh-days").value);
    fd.append("weeks_back", $("px-sh-back").value);
    fd.append("weeks_ahead", $("px-sh-ahead").value);
    fd.append("project_ids", scope === "filtered" ? s.ids.join(",") : "");
    try {
      const r = await api("POST", "/post-monitor/api/shares", fd);
      $("px-sh-url").value = r.url;
      $("px-sh-new").hidden = false;
      $("px-sh-url").select();
      loadShares();
    } catch (e) { toast(e.message, "error"); }
  }

  async function copyUrl() {
    const v = $("px-sh-url").value;
    try { await navigator.clipboard.writeText(v); toast(T("px.sh.copied"), "success"); }
    catch (e) { $("px-sh-url").select(); document.execCommand && document.execCommand("copy"); toast(T("px.sh.copied"), "success"); }
  }

  // ── avvio ────────────────────────────────────────────────
  window.pvShow = show;
  function init() {
    if (!$("pm-views-view")) return;
    const y = new Date().getFullYear();
    $("pv-year").innerHTML = [y - 2, y - 1, y, y + 1].map((x) => `<option value="${x}">${x}</option>`).join("");
    $("pv-year").value = LS.get("year", String(y));
    if (!$("pv-year").value) $("pv-year").value = String(y);
    $("pv-year").onchange = () => { LS.set("year", $("pv-year").value); show("rooms"); };
    ["pv-from", "pv-to"].forEach((id) => {
      $(id).onchange = () => {
        const v = PV.view;
        PV.ranges[v] = { from: $("pv-from").value, to: $("pv-to").value };
        LS.set(v + "_from", PV.ranges[v].from); LS.set(v + "_to", PV.ranges[v].to);
        show(v);
      };
    });
    $("pv-all").onchange = render;
    $("pv-dept").onchange = render;
    $("pv-xlsx").onclick = () => download("/post-monitor/export/views.xlsx?" + viewsParams());
    if ($("pb-xlsx")) $("pb-xlsx").onclick = () => download("/post-monitor/export/board.xlsx?" + boardParams());
    if ($("pb-pdf")) $("pb-pdf").onclick = () => download("/post-monitor/export/board.pdf?" + boardParams());
    if ($("pb-share-btn")) {
      $("pb-share-btn").onclick = openShare;
      $("px-sh-create").onclick = createShare;
      $("px-sh-copy").onclick = copyUrl;
      $("px-sh-scope").onchange = shareCount;
    }
  }
  // Script in fondo alla pagina: il markup c'è già. Subito, così la vista
  // ricordata (pmSwitchView al DOMContentLoaded) trova i controlli pronti.
  init();
})();
