// Claqo — Copilot AI drawer
// Pattern "AI propone, utente dispone": ogni azione richiede conferma esplicita.

(function () {
  const state = {
    conversationId: null,
    messages: [],          // [{role, content, actions?}]
    typing: false,
    // v3.5.0-alpha.51: allegati pending del prossimo messaggio (svuotati on send)
    attachments: [],       // [{file_id, filename, kind, extracted_text?, ...}]
  };

  // ── α.172.351: finestra separata ─────────────────────────
  // In finestra separata il contesto è quello della finestra principale
  // (window.opener, stessa origine), e lo segue mentre l'utente naviga.
  const STANDALONE = !!window.CP_STANDALONE;
  function _mainWin() {
    if (!STANDALONE) return window;
    try {
      const o = window.opener;
      if (o && !o.closed && o.location.origin === location.origin) return o;
    } catch (e) { /* altra origine o finestra chiusa */ }
    return null;
  }

  // ── Context detection ────────────────────────────────────
  function detectContext() {
    const w = _mainWin();
    if (!w) return { page: "/ai/finestra" };
    const path = w.location.pathname;
    const ctx = { page: path };
    let m;
    if ((m = path.match(/^\/projects\/(\d+)/))) ctx.project_id = parseInt(m[1]);
    else if ((m = path.match(/^\/quotes\/(\d+)/))) ctx.quote_id = parseInt(m[1]);
    else if ((m = path.match(/^\/jobs\/(\d+)/))) ctx.job_id = parseInt(m[1]);
    // α.172.390 — altre pagine con l'oggetto nell'indirizzo
    else if ((m = path.match(/^\/cost-report\/(?:finance\/)?(\d+)/))) ctx.job_id = parseInt(m[1]);
    else if ((m = path.match(/^\/physical-assets\/delivery-notes\/(\d+)/))) { ctx.entity_type = "delivery_note"; ctx.entity_id = parseInt(m[1]); }
    else if ((m = path.match(/^\/physical-assets\/(\d+)/))) { ctx.entity_type = "physical_asset"; ctx.entity_id = parseInt(m[1]); }
    else if ((m = path.match(/^\/clients\/(\d+)/))) { ctx.entity_type = "client"; ctx.entity_id = parseInt(m[1]); }
    if (path.startsWith("/quotes") && w.location.hash) {
      const qid = parseInt(w.location.hash.slice(1));
      if (!isNaN(qid)) ctx.quote_id = qid;
    }
    // α.172.390 — oggetto aperto nella pagina (editor, finestra di dettaglio),
    // dichiarato con mfSetAIContext. Prima il preventivo aperto dalla lista
    // si leggeva da w.currentQuoteId, che però è un `let` e non sta su window:
    // il copilot non lo vedeva mai.
    let f = null;
    try { f = typeof w.mfAIContext === "function" ? w.mfAIContext() : null; } catch (e) { f = null; }
    if (f) {
      ctx.focus_label = f.label || "";
      if (f.type === "quote") ctx.quote_id = f.id;
      else if (f.type === "project") ctx.project_id = f.id;
      else if (f.type === "job") ctx.job_id = f.id;
      ctx.entity_type = f.type; ctx.entity_id = f.id; ctx.entity_label = f.label || "";
    }
    return ctx;
  }

  function ctxTag() {
    const c = detectContext();
    if (c.focus_label) return c.focus_label;   // α.172.390: quello che hai aperto
    if (c.entity_type && c.entity_id) return `${c.entity_type} #${c.entity_id}`;
    if (c.project_id) return `progetto #${c.project_id}`;
    if (c.quote_id) return `quote #${c.quote_id}`;
    if (c.job_id) return `job #${c.job_id}`;
    const w = _mainWin();
    if (!w) return _T("cpa.window_detached", "Finestra separata");
    // α.172.349: nome della pagina dal titolo ("Progetti — Claqo" → "Progetti")
    const t = (w.document.title || "").split(/\s+[—–-]\s+/)[0].trim();
    return t || c.page.replace(/^\/|\/$/g, "") || "home";
  }

  window.copilotPopout = function () {
    const w = Math.min(560, screen.availWidth), h = Math.min(860, screen.availHeight);
    const left = Math.max(0, screen.availWidth - w - 24), top = Math.max(0, Math.round((screen.availHeight - h) / 2));
    const url = "/ai/finestra" + (state.conversationId ? "?conv=" + encodeURIComponent(state.conversationId) : "");
    const pop = window.open(url, "claqo-ai", `popup=yes,width=${w},height=${h},left=${left},top=${top}`);
    if (!pop) { toast(_T("cpa.popup_blocked", "Il browser ha bloccato la finestra: consenti i popup per Claqo"), "error"); return; }
    pop.focus();
    copilotClose();
  };

  if (STANDALONE) {
    document.addEventListener("DOMContentLoaded", async () => {
      document.body.classList.add("cp-standalone");
      await copilotOpen();
      const conv = new URLSearchParams(location.search).get("conv");
      if (conv) { try { await copilotLoadConv(conv); } catch (e) {} }
      // etichetta del contesto aggiornata quando si torna sulla finestra o la principale naviga
      const upd = () => { const el = document.getElementById("cp-context-tag"); if (el) el.textContent = ctxTag(); };
      window.addEventListener("focus", upd);
      setInterval(upd, 2000);
    });
    // link interni (risultati, "Apri →", markdown): si aprono nella finestra principale
    document.addEventListener("click", (e) => {
      const a = e.target.closest && e.target.closest('#copilot-drawer a[href^="/"]');
      if (!a || e.ctrlKey || e.metaKey || e.shiftKey) return;
      const w = _mainWin();
      e.preventDefault();
      if (w) { w.location.href = a.getAttribute("href"); w.focus(); }
      else window.open(a.getAttribute("href"), "_blank");
    });
  }

  // ── Open/close drawer ────────────────────────────────────
  window.copilotOpen = async function () {
    _initDrawer();
    document.body.classList.add("copilot-open");
    document.getElementById("cp-context-tag").textContent = ctxTag();
    _renderWelcome();  // v3.5.0-alpha.50: quick prompts contestuali
    setTimeout(() => { const ta = document.getElementById("cp-input"); if (ta) ta.focus(); }, 260);
    await loadConversations();
  };

  // ── α.172.349: larghezza, menu "+", incolla email ─────────
  const W_KEY = "cp.width", WIDE_KEY = "cp.wide";
  const W_MIN = 380;
  function _T(k, fb) { const v = window.mfT ? mfT(k) : k; return (v && v !== k) ? v : fb; }
  function _icons(root) { try { if (window.lucide) lucide.createIcons({ root: root || document }); } catch (e) {} }
  function _clampW(w) { return Math.max(W_MIN, Math.min(w, window.innerWidth - 72)); }
  let _inited = false;
  function _initDrawer() {
    if (_inited) return;
    _inited = true;
    const dr = document.getElementById("copilot-drawer");
    if (!dr) return;
    dr.setAttribute("data-drop-label", _T("cpa.drop", "Rilascia qui per allegare"));
    const saved = parseInt(localStorage.getItem(W_KEY) || "", 10);
    if (saved) dr.style.setProperty("--cp-w", _clampW(saved) + "px");
    if (localStorage.getItem(WIDE_KEY) === "1") _setWide(true);
    const h = document.getElementById("cp-resize");
    if (h) h.addEventListener("pointerdown", (e) => {
      e.preventDefault();
      if (dr.classList.contains("cp-wide")) _setWide(false);
      dr.classList.add("cp-resizing");
      try { h.setPointerCapture(e.pointerId); } catch (_) { /* puntatore sintetico */ }
      const move = (ev) => dr.style.setProperty("--cp-w", _clampW(window.innerWidth - ev.clientX) + "px");
      const up = () => {
        dr.classList.remove("cp-resizing");
        h.removeEventListener("pointermove", move);
        h.removeEventListener("pointerup", up);
        const w = parseInt(dr.style.getPropertyValue("--cp-w"), 10);
        if (w) localStorage.setItem(W_KEY, w);
      };
      h.addEventListener("pointermove", move);
      h.addEventListener("pointerup", up);
    });
    document.addEventListener("keydown", (e) => {
      if (e.key !== "Escape" || !document.body.classList.contains("copilot-open")) return;
      const sheet = document.getElementById("cp-email-sheet");
      if (sheet && sheet.classList.contains("open")) { copilotEmailSheet(false); return; }
      if (document.getElementById("cp-menu").classList.contains("open")) { copilotMenu(false); return; }
      if (dr.classList.contains("cp-hist-open")) { copilotToggleHistory(false); return; }
    });
    document.addEventListener("click", (e) => {
      const menu = document.getElementById("cp-menu");
      if (menu && menu.classList.contains("open") && !e.target.closest("#cp-menu, #cp-plus")) copilotMenu(false);
    });
  }
  function _setWide(on) {
    const dr = document.getElementById("copilot-drawer");
    dr.classList.toggle("cp-wide", on);
    localStorage.setItem(WIDE_KEY, on ? "1" : "0");
    const b = document.getElementById("cp-expand");
    if (b) {
      b.title = on ? _T("cpa.shrink", "Riduci") : _T("cpa.expand", "Allarga");
      b.innerHTML = `<i data-lucide="${on ? "minimize-2" : "maximize-2"}"></i>`;
      _icons(b);
    }
  }
  window.copilotToggleWide = function () {
    _setWide(!document.getElementById("copilot-drawer").classList.contains("cp-wide"));
  };
  window.copilotMenu = function (open) {
    const m = document.getElementById("cp-menu");
    m.classList.toggle("open", open === undefined ? !m.classList.contains("open") : !!open);
  };
  window.copilotEmailSheet = function (open) {
    const s = document.getElementById("cp-email-sheet");
    s.classList.toggle("open", !!open);
    if (open) setTimeout(() => document.getElementById("cp-email-text").focus(), 30);
  };
  window.copilotEmailSubmit = function () {
    const t = document.getElementById("cp-email-text");
    const email = (t.value || "").trim();
    if (!email) return;
    t.value = "";
    copilotEmailSheet(false);
    const ta = document.getElementById("cp-input");
    ta.value = mfT("copilot.email.instruction") + "\n\n" + email;
    copilotSend();
  };

  // v3.5.0-alpha.50: renderWelcome popola il box con quick prompts cliccabili,
  // selezionati in base alla pagina corrente. Quando si clicca un prompt, il
  // testo viene messo nell'input e inviato automaticamente.
  // α.172.338 — domande pronte per l'entità aperta (progetto, preventivo,
  // job, mail): usate dalla casella Ctrl+K e in cima ai suggerimenti.
  function _entityPrompts(ctx) {
    const path = ctx.page || "";
    if (ctx.project_id) return [
      { sec: mfT("cpk.sec.this_project") },
      { txt: mfT("cpk.p.project_summary"), icon: "📋" },
      { txt: mfT("cpk.p.project_deadlines"), icon: "📅" },
      { txt: mfT("cpk.p.project_costs"), icon: "💶" },
    ];
    if (ctx.quote_id) return [
      { sec: mfT("cpk.sec.this_quote") },
      { txt: mfT("cpk.p.quote_review"), icon: "🔎" },
      { txt: mfT("cpk.p.quote_plan"), icon: "🗓" },
    ];
    if (ctx.job_id) return [
      { sec: mfT("cpk.sec.this_job") },
      { txt: mfT("cpk.p.job_status"), icon: "📋" },
      { txt: mfT("cpk.p.job_deliverables"), icon: "📦" },
    ];
    if (path.indexOf("/mail") === 0) {
      // Con un'email aperta i suggerimenti la usano direttamente.
      const tid = typeof window.mfMailOpenThreadId === "function" ? window.mfMailOpenThreadId() : null;
      if (tid && typeof window.mfMailAskAI === "function") return [
        { sec: mfT("cpk.sec.this_mail") },
        { txt: mfT("ai.btn.quote_from_mail"), icon: "📝", run: () => window.mfMailAskAI(tid, "quote") },
        { txt: mfT("ai.btn.booking_from_mail"), icon: "🗓", run: () => window.mfMailAskAI(tid, "booking") },
        { txt: mfT("ai.btn.kdm_from_mail"), icon: "🔑", run: () => window.mfMailAskAI(tid, "kdm") },
        { txt: mfT("ai.btn.extract_from_mail"), icon: "📥", run: () => window.mfMailAskAI(tid, "extract") },
      ];
      return [
        { sec: "Mail" },
        { txt: mfT("cpk.p.mail_quote"), icon: "📝", fill: true },
        { txt: mfT("cpk.p.mail_booking"), icon: "🗓", fill: true },
      ];
    }
    return [];
  }

  function _promptsFor(ctx) {
    const path = ctx.page || "";
    let prompts;
    if (path.indexOf("/planning") === 0) {
      prompts = [
        { sec: "Diagnostica" },
        { txt: "Mostrami i conflitti orari della prossima settimana", icon: "⚠" },
        { txt: "Quali risorse sono sotto-utilizzate questa settimana?", icon: "📊" },
        { txt: "Riepilogo job critici (deadline ≤ 14 giorni)", icon: "🔴" },
        { sec: "Pianificazione" },
        { txt: mfT("copilot.placeholder_booking"), icon: "+", fill: true },
        { txt: "Sposta il booking #N di +1 giorno", icon: "📅" },
        { txt: "Cambia risorsa del booking #N da Luca a Marco", icon: "🔄" },
        { txt: "Allunga il booking #N di 2 ore", icon: "⏱" },
        { txt: mfT("cpk.p.booking_from_mail"), icon: "✉", fill: true },
      ];
    } else if (path.indexOf("/kdm") === 0) {
      prompts = [
        { sec: "KDM" },
        { txt: mfT("cpk.p.kdm_from_mail"), icon: "✉", fill: true },
        { txt: mfT("cpk.p.kdm_urgent"), icon: "⏱" },
      ];
    } else if (path.indexOf("/cost-report") === 0) {
      prompts = [
        { sec: "Cost Report" },
        { txt: mfT("cpk.p.cost_comment_any"), icon: "✨", fill: true },
        { txt: "Quale job ha il margine più stretto?", icon: "📉" },
        { txt: "Mostra i job con sforamento ore", icon: "⚠" },
        { txt: "Riepilogo perso del progetto attivo", icon: "💸" },
      ];
    } else if (path.indexOf("/quotes") === 0) {
      prompts = [
        { sec: "Quote" },
        { txt: mfT("cpk.p.quote_from_mail"), icon: "✉", fill: true },
        { txt: mfT("cpk.p.quote_from_spec"), icon: "📄", fill: true },
        { txt: "Crea una quote per il progetto …", icon: "📝" },
        { txt: "Aggiungi voce listino: descrizione, unità, prezzo", icon: "+", fill: true },
        { txt: "Cerca specifiche di consegna Netflix 2026", icon: "🔍" },
      ];
    } else if (path.indexOf("/clients") === 0 || path.indexOf("/projects") === 0) {
      prompts = [
        { sec: "Anagrafica" },
        { txt: "Crea cliente RAI con sede a Roma", icon: "🏢", fill: true },
        { txt: "Cerca P.IVA e contatti di …", icon: "🔍" },
        { txt: "Crea progetto: titolo, cliente, durata, deadline", icon: "🎬", fill: true },
      ];
    } else {
      // Default
      prompts = [
        { sec: "Esempi" },
        { txt: "Crea cliente RAI con sede a Roma", icon: "🏢", fill: true },
        { txt: mfT("copilot.placeholder_pricelist"), icon: "+", fill: true },
        { txt: "Aggiorna durata di questo progetto a 90 minuti", icon: "✎", fill: true },
        { txt: "Cerca specifiche di consegna Netflix 2026", icon: "🔍" },
      ];
    }
    // α.172.343 — sempre disponibili: riepilogo del mattino, piano di post del cliente
    const daily = [
      { sec: mfT("cpk.sec.daily") },
      { txt: mfT("cpk.p.morning"), icon: "☀" },
      { txt: mfT("cpk.p.post_plan"), icon: "🗓", fill: true },
    ];
    return _entityPrompts(ctx).concat(daily, prompts);
  }
  window.copilotPromptsFor = _promptsFor;

  function _renderWelcome() {
    const host = document.getElementById("cp-welcome");
    if (!host || state.messages.length) return;
    const ctx = detectContext();
    // Le scorciatoie che eseguono un'azione (p.run) stanno solo in Ctrl+K.
    const prompts = _promptsFor(ctx).filter((p, i, a) =>
      p.sec ? (a[i + 1] && !a[i + 1].sec && !a[i + 1].run) : !p.run);
    const html = [`<div class="cp-hello">${escapeHtml(_T("cpa.hello", "Cosa facciamo?"))}</div>`,
                  `<div class="cp-hello-sub">${escapeHtml(_T("cpa.hello_sub", "Chiedi, incolla una mail o allega un documento. Le azioni le confermi tu."))}</div>`,
                  '<div class="cp-quick-prompts">'];
    for (const p of prompts) {
      if (p.sec) {
        html.push(`<div class="cp-qp-section">${escapeHtml(p.sec)}</div>`);
      } else {
        html.push(`<button class="cp-qp-btn" type="button" onclick="copilotQuickPrompt(${JSON.stringify(p.txt).replace(/"/g, "&quot;")})">`);
        html.push(`<span class="cp-qp-icon">${p.icon || "💬"}</span>${escapeHtml(p.txt)}`);
        html.push(`</button>`);
      }
    }
    html.push("</div>");
    host.innerHTML = html.join("");
  }
  window.copilotQuickPrompt = function (txt) {
    const ta = document.getElementById("cp-input");
    ta.value = txt;
    copilotResizeInput(ta);
    ta.focus();
    // Non inviare automaticamente: utente può rifinire prima di Ctrl+Enter
  };
  window.copilotClose = function () {
    if (STANDALONE) { window.close(); return; }
    document.body.classList.remove("copilot-open");
    copilotToggleHistory(false);
  };
  window.copilotNewConv = function () {
    state.conversationId = null;
    state.messages = [];
    copilotToggleHistory(false);
    render();
    const ta = document.getElementById("cp-input");
    if (ta) ta.focus();
  };

  // ── Conversations history (α.172.349: elenco con ricerca) ──
  state.convs = [];
  async function loadConversations() {
    try {
      state.convs = await api("GET", "/ai/api/conversations") || [];
    } catch (e) { state.convs = []; }
    copilotRenderHistory();
  }

  function _when(iso) {
    if (!iso) return "";
    const d = new Date(iso), now = new Date();
    const lang = (window.mfLang && mfLang()) || document.documentElement.lang || "it";
    if (d.toDateString() === now.toDateString()) return d.toLocaleTimeString(lang, { hour: "2-digit", minute: "2-digit" });
    return d.toLocaleDateString(lang, { day: "numeric", month: "short" });
  }

  window.copilotRenderHistory = function () {
    const host = document.getElementById("cp-hist-list");
    if (!host) return;
    const q = (document.getElementById("cp-hist-q").value || "").trim().toLowerCase();
    const rows = state.convs.filter(c => !q || (c.title || "").toLowerCase().includes(q));
    if (!rows.length) {
      host.innerHTML = `<div class="cp-hist-empty">${escapeHtml(_T("cpa.hist_empty", "Nessuna conversazione"))}</div>`;
      return;
    }
    host.innerHTML = rows.map(c => `
      <div class="cp-hist-item${c.id == state.conversationId ? " current" : ""}" data-id="${c.id}" onclick="copilotLoadConv(${c.id})">
        <div class="cp-hi-main">
          <div class="cp-hi-title">${escapeHtml(c.title || "—")}</div>
          <div class="cp-hi-meta">${escapeHtml(_when(c.created_at))} · ${c.message_count} ${escapeHtml(_T("cpa.msgs", "messaggi"))}</div>
        </div>
        <button class="cp-icon-btn" type="button" title="${escapeHtml(_T("cpa.rename", "Rinomina"))}"
                onclick="event.stopPropagation(); copilotRenameConv(${c.id})"><i data-lucide="pencil"></i></button>
        <button class="cp-icon-btn" type="button" title="${escapeHtml(_T("cpa.delete", "Elimina"))}"
                onclick="event.stopPropagation(); copilotDeleteConv(${c.id}, this)"><i data-lucide="trash-2"></i></button>
      </div>`).join("");
    _icons(host);
  };

  window.copilotToggleHistory = function (open) {
    const dr = document.getElementById("copilot-drawer");
    if (!dr) return;
    const on = open === undefined ? !dr.classList.contains("cp-hist-open") : !!open;
    dr.classList.toggle("cp-hist-open", on);
    const b = document.getElementById("cp-hist-btn");
    if (b) b.classList.toggle("on", on);
    if (on) {
      copilotRenderHistory();
      setTimeout(() => document.getElementById("cp-hist-q").focus(), 30);
    }
  };

  window.copilotLoadConv = async function (id) {
    if (!id) { copilotNewConv(); return; }
    try {
      const data = await api("GET", `/ai/api/conversations/${id}`);
      state.conversationId = data.id;
      state.messages = data.messages.map(m => ({ role: m.role, content: m.content, actions: [] }));
      copilotToggleHistory(false);
      render();
    } catch (e) { toast(_T("cpa.load_error", "Errore caricamento conversazione") + ": " + e.message, "error"); }
  };

  // Rinomina in linea nell'elenco (niente finestre del browser).
  window.copilotRenameConv = function (id) {
    const row = document.querySelector(`.cp-hist-item[data-id="${id}"]`);
    const conv = state.convs.find(c => c.id == id);
    if (!row || !conv) return;
    const main = row.querySelector(".cp-hi-main");
    main.innerHTML = `<input type="text" maxlength="255" value="${escapeHtml(conv.title || "")}">`;
    row.onclick = null;
    const inp = main.querySelector("input");
    inp.addEventListener("click", e => e.stopPropagation());
    let done = false;
    const save = async (ok) => {
      if (done) return;
      done = true;
      const clean = inp.value.trim().slice(0, 255);
      if (ok && clean && clean !== conv.title) {
        try {
          const fd = new FormData();
          fd.append("title", clean);
          await api("PATCH", `/ai/api/conversations/${id}/title`, fd);
          conv.title = clean;
        } catch (e) { toast(_T("cpa.rename_error", "Errore rinomina") + ": " + e.message, "error"); }
      }
      copilotRenderHistory();
    };
    inp.addEventListener("keydown", e => {
      if (e.key === "Enter") { e.preventDefault(); save(true); }
      if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); save(false); }
    });
    inp.addEventListener("blur", () => save(true));
    inp.focus(); inp.select();
  };

  // Elimina: primo clic chiede conferma sul pulsante stesso, secondo clic elimina.
  window.copilotDeleteConv = async function (id, btn) {
    if (btn && !btn.classList.contains("confirm")) {
      btn.classList.add("confirm");
      btn.textContent = _T("cpa.delete_confirm", "Elimina?");
      setTimeout(() => { if (btn.isConnected) copilotRenderHistory(); }, 3500);
      return;
    }
    try {
      await api("DELETE", `/ai/api/conversations/${id}`);
      if (id == state.conversationId) { state.conversationId = null; state.messages = []; render(); }
      await loadConversations();
    } catch (e) {
      toast(_T("cpa.delete_error", "Errore eliminazione") + ": " + e.message, "error");
    }
  };

  // ── Send message ─────────────────────────────────────────
  // Convenzione: Enter = a capo nel testo, Ctrl/⌘+Enter = invia.
  window.copilotInputKey = function (e) {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
      e.preventDefault();
      copilotSendOrStop();
    }
  };
  window.copilotResizeInput = function (ta) {
    ta.style.height = "36px";
    ta.style.height = Math.min(160, ta.scrollHeight) + "px";
  };

  // Stato per abort della richiesta in corso
  state.abortCtrl = null;

  window.copilotSendOrStop = function () {
    if (state.typing && state.abortCtrl) {
      state.abortCtrl.abort();
      return;
    }
    copilotSend();
  };

  window.copilotSend = async function () {
    const ta = document.getElementById("cp-input");
    const text = ta.value.trim();
    if (!text || state.typing) return;
    ta.value = ""; copilotResizeInput(ta);

    state.messages.push({ role: "user", content: text });
    render();

    state.abortCtrl = new AbortController();
    setTyping(true);

    const ctx = detectContext();
    // v3.5.0-alpha.51: snapshot allegati per questo invio + reset state
    const sentAttachments = state.attachments.slice();
    state.attachments = [];
    _renderAttachments();
    const body = {
      messages: state.messages.filter(m => m.role !== "system").map(m => ({ role: m.role, content: m.content })),
      page: ctx.page,
      project_id: ctx.project_id || null,
      quote_id: ctx.quote_id || null,
      job_id: ctx.job_id || null,
      // α.172.390 — oggetto aperto nella pagina
      entity_type: ctx.entity_type || null,
      entity_id: ctx.entity_id || null,
      entity_label: ctx.entity_label || null,
      conversation_id: state.conversationId,
      attachments: sentAttachments.map(a => ({
        file_id: a.file_id, filename: a.filename, kind: a.kind,
        extracted_text: a.extracted_text || null,
        extracted_text_chars: a.extracted_text_chars || 0,
        url: a.url, width: a.width, height: a.height,
      })),
    };

    state.live = { text: "", steps: [] };
    try {
      const data = await _chatStream(body, state.abortCtrl.signal);
      if (data.status && data.error === "http_error") throw new Error(data.reply || ("HTTP " + data.status));
      state.conversationId = data.conversation_id || state.conversationId;
      state.messages.push({
        role: "assistant",
        content: data.reply || "",
        actions: data.actions || [],
      });
      if (data.error === "provider_disabled") {
        toast("AI non configurata. Vai in Impostazioni → tab AI.", "info");
      } else {
        // v3.5.0-alpha.29: chime soft al completamento AI (toggle in /settings).
        try { if (typeof playSound === 'function') playSound('ai_done'); } catch (e) {}
      }
    } catch (e) {
      if (e.name === "AbortError") {
        state.messages.push({
          role: "assistant",
          content: "_(generazione interrotta)_",
          actions: [],
        });
      } else {
        state.messages.push({ role: "assistant", content: "Errore: " + e.message, actions: [] });
      }
    } finally {
      state.abortCtrl = null;
      state.live = null;
      setTyping(false);
      render();
      loadConversations();
    }
  };

  // α.172.357 — risposta in streaming (SSE su POST): passi degli strumenti e
  // testo progressivo nel blocco "dal vivo"; alla fine la stessa risposta di
  // /ai/api/chat. Se il server non risponde in streaming (es. versione
  // vecchia in cache) si ricade sulla chiamata classica.
  function _chatStream(body, signal) {
    return _postStream("/ai/api/chat/stream", body, signal, async () => {
      const r2 = await fetch("/ai/api/chat", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body), signal,
      });
      const d2 = await r2.json();
      if (!r2.ok) throw new Error(d2.detail || ("HTTP " + r2.status));
      return d2;
    });
  }

  // α.172.369 — POST con risposta SSE: gli eventi vanno nel blocco dal vivo,
  // il `done` finale è il risultato. `fallback` se l'endpoint non esiste (404).
  async function _postStream(url, body, signal, fallback) {
    const init = { method: "POST", headers: { "Accept": "text/event-stream" }, signal };
    if (body != null) {
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(body);
    }
    const r = await fetch(url, init);
    const ctype = r.headers.get("content-type") || "";
    if (!r.ok || !ctype.includes("text/event-stream") || !r.body) {
      if (r.status === 404 && fallback) return fallback();
      let detail = "HTTP " + r.status;
      try { const d = await r.json(); detail = d.detail || detail; } catch (e) {}
      throw new Error(detail);
    }
    const reader = r.body.getReader();
    const dec = new TextDecoder();
    let buf = "", result = null;
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      let cut;
      while ((cut = buf.indexOf("\n\n")) >= 0) {
        const frame = buf.slice(0, cut); buf = buf.slice(cut + 2);
        const line = frame.split("\n").filter(l => l.startsWith("data:")).map(l => l.slice(5).trim()).join("");
        if (!line) continue;
        let ev; try { ev = JSON.parse(line); } catch (e) { continue; }
        if (ev.type === "done") { result = ev.result || {}; continue; }
        _onLiveEvent(ev);
      }
    }
    if (!result) throw new Error(_T("cpa.stream_cut", "Connessione interrotta prima della fine della risposta."));
    return result;
  }

  function _stepLabel(name) {
    const own = _T("cpa.step." + name, "");
    if (own) return own;
    const tpl = _T("cpa.step_generic", "Consulto i dati: {name}");
    return tpl.replace("{name}", String(name || "").replace(/_/g, " "));
  }

  function _onLiveEvent(ev) {
    const L = state.live;
    if (!L) return;
    if (ev.type === "applied") {          // esito dell'azione, prima del seguito
      if (L.onApplied) L.onApplied(ev);
      return;
    }
    if (ev.type === "turn") {
      // Nuovo giro del modello: il testo del giro precedente era un commento
      // intermedio, la risposta finale è quella dell'ultimo giro.
      if (ev.n > 0) L.text = "";
    } else if (ev.type === "tool") {
      const label = _stepLabel(ev.name) + (ev.detail ? " · " + ev.detail : "");
      const last = L.steps[L.steps.length - 1];
      if (last && last.label === label) last.n++;      // stessa ricerca ripetuta: una riga sola
      else L.steps.push({ label, n: 1 });
    } else if (ev.type === "delta") {
      L.text += ev.text || "";
    } else {
      return;
    }
    _renderLive();
  }

  function _liveHtml() {
    const L = state.live;
    const parts = [];
    if (L && L.steps.length) {
      parts.push('<ul class="cp-steps">' + L.steps.map((s, i) =>
        `<li class="${i === L.steps.length - 1 && !L.text ? "cur" : "ok"}">${escapeHtml(s.label)}` +
        `${s.n > 1 ? ` <span class="cp-muted">×${s.n}</span>` : ""}</li>`).join("") + "</ul>");
    }
    if (L && L.text) {
      parts.push(`<div class="cp-msg assistant cp-live-text">${renderMarkdownBasic(L.text)}</div>`);
    } else {
      parts.push(`<div class="cp-working"><span class="cp-dots"><i></i><i></i><i></i></span>` +
                 `${escapeHtml(_T("cpa.working", "Claqo sta lavorando…"))}</div>`);
    }
    return parts.join("");
  }

  // Aggiorna solo il blocco dal vivo (niente re-render di tutta la chat a ogni pezzo).
  let _liveRaf = 0;
  function _renderLive() {
    if (_liveRaf) return;
    _liveRaf = requestAnimationFrame(() => {
      _liveRaf = 0;
      const el = document.getElementById("cp-live");
      if (!el) { render(); return; }
      const wrap = document.getElementById("cp-messages");
      const atBottom = wrap.scrollHeight - wrap.scrollTop - wrap.clientHeight < 60;
      el.innerHTML = _liveHtml();
      if (atBottom) wrap.scrollTop = wrap.scrollHeight;
    });
  }

  function setTyping(v) {
    state.typing = v;
    const btn = document.getElementById("cp-send");
    btn.classList.toggle("cp-stop", v);
    btn.disabled = false;  // resta cliccabile per fare abort
    btn.title = v ? _T("cpa.stop", "Ferma") : _T("cpa.send", "Invia");
    btn.innerHTML = `<i data-lucide="${v ? "square" : "arrow-up"}"></i>`;
    _icons(btn);
    if (v) render();
  }

  // ── Render ───────────────────────────────────────────────
  function escapeHtml(s) {
    return (s || "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }

  function renderMarkdownBasic(text) {
    // α.172.349: renderer completo (titoli, elenchi, tabelle, link) da md_render.js
    if (window.mfRenderMarkdown) return window.mfRenderMarkdown(text);
    let html = escapeHtml(text);
    html = html.replace(/```([\s\S]*?)```/g, (_, c) => `<pre>${c}</pre>`);
    html = html.replace(/`([^`]+)`/g, "<code>$1</code>");
    html = html.replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>");
    html = html.replace(/(^|\s)\*([^*\n]+)\*/g, "$1<i>$2</i>");
    html = html.replace(/\n/g, "<br>");
    return html;
  }

  // α.172.349: tipo senza etichetta dedicata → "propose_post_plan" diventa "Post plan".
  function _humanType(t) {
    const s = String(t || "").replace(/^(propose|update|query|check)_/, "").replace(/_/g, " ").trim();
    return escapeHtml(s ? s.charAt(0).toUpperCase() + s.slice(1) : "—");
  }

  // Riepilogo generico: i campi semplici della proposta, leggibili (max 8).
  function summaryGeneric(d) {
    const rows = [];
    for (const [k, v] of Object.entries(d || {})) {
      if (rows.length >= 8) break;
      if (v === null || v === "" || v === undefined) continue;
      let val;
      if (Array.isArray(v)) val = v.length + " " + escapeHtml(_T("cpa.items", "elementi"));
      else if (typeof v === "object") continue;
      else val = escapeHtml(String(v).slice(0, 160));
      rows.push(`<span class="cp-muted">${escapeHtml(k.replace(/_/g, " "))}:</span> ${val}`);
    }
    return rows.join("<br>");
  }

  function actionTypeLabel(t) {
    return ({
      "propose_client": mfT("copilot.client_new"),
      "propose_project": mfT("copilot.project_new"),
      "propose_project_metadata": "Progetto (metadati)",
      "propose_quote": mfT("copilot.quote_new"),
      "update_quote": mfT("copilot.quote_edit"),
      "propose_quote_line": "Riga quote",
      "propose_price_item": "Voce listino",
      "propose_new_item_and_line": "Nuova voce listino + riga quote",
      "propose_resource": mfT("copilot.resource_new"),
      "propose_booking": mfT("copilot.booking_new"),
      // v3.5.0-alpha.50 — Planning operations
      "propose_move_booking": "📅 Sposta booking",
      "propose_resize_booking": "📅 Ridimensiona booking",
      "propose_delete_booking": "📅 Cancella booking",
      // v3.5.0-alpha.54 — Planning avanzato + Financial Copilot
      "analyze_conflicts": "⚠ Analisi conflitti",
      "find_free_slots": "🔍 Slot liberi",
      "propose_recurring_bookings": "🔁 Booking ricorrenti",
      "propose_bulk_move": "📦 Spostamento bulk",
      "propose_transmit_to_billing": "💸 Trasmetti a fatturazione",
      "query_project_finance": "📊 Stato finanziario progetto",
      "web_search": "Ricerca web",
      // v3.5.0-alpha.19 — Settings
      "list_settings_schemas": "⚙ Discovery aree configurabili",
      "read_setting": "⚙ Lettura impostazione",
      "update_setting": "⚙ Modifica impostazioni",
    })[t] || _humanType(t);
  }

  function render() {
    const wrap = document.getElementById("cp-messages");
    if (!state.messages.length) {
      // Nuova conversazione: svuota il contenitore e ripristina il benvenuto
      wrap.innerHTML = '<div class="cp-empty" id="cp-welcome"></div>';
      _renderWelcome();
      return;
    }
    const html = [];
    state.messages.forEach((m, i) => {
      if (m.role === "user") {
        html.push(`<div class="cp-msg user">${escapeHtml(m.content)}</div>`);
      } else {
        if (m.content) {
          html.push(`<div class="cp-msg assistant">${renderMarkdownBasic(m.content)}` +
            `<div class="cp-msg-tools"><button type="button" onclick="copilotCopy(${i}, this)">` +
            `<i data-lucide="copy"></i><span>${escapeHtml(_T("cpa.copy", "Copia"))}</span></button></div></div>`);
        }
        for (const a of (m.actions || [])) {
          html.push(renderActionCard(a));
        }
      }
    });
    if (state.typing) {
      html.push(`<div id="cp-live">${_liveHtml()}</div>`);
    }
    wrap.innerHTML = html.join("");
    _icons(wrap);
    wrap.scrollTop = wrap.scrollHeight;
  }

  window.copilotCopy = async function (i, btn) {
    const m = state.messages[i];
    if (!m) return;
    try {
      await navigator.clipboard.writeText(m.content || "");
      const tools = btn.parentElement;
      btn.innerHTML = `<i data-lucide="check"></i><span>${escapeHtml(_T("cpa.copied", "Copiato"))}</span>`;
      tools.classList.add("done");
      _icons(btn);
      setTimeout(() => {
        if (!btn.isConnected) return;
        btn.innerHTML = `<i data-lucide="copy"></i><span>${escapeHtml(_T("cpa.copy", "Copia"))}</span>`;
        tools.classList.remove("done");
        _icons(btn);
      }, 1500);
    } catch (e) { toast(e.message, "error"); }
  };

  const _STATUS = { proposed: ["cpa.st.proposed", "Da confermare"], applied: ["cpa.st.applied", "Applicata"],
                    rejected: ["cpa.st.rejected", "Rifiutata"], failed: ["cpa.st.failed", "Non riuscita"] };

  // Esito leggibile: messaggio e link all'oggetto creato; JSON solo nei dati tecnici.
  function _resultHtml(a) {
    const r = a.result;
    if (!r) return "";
    if (typeof r === "string") {
      return `<div class="cp-ac-result${a.status === "failed" ? " err" : ""}">${escapeHtml(r)}</div>`;
    }
    const parts = [];
    if (r.message) parts.push(escapeHtml(r.message));
    else if (r.error) parts.push(escapeHtml(r.error));
    const url = typeof r.url === "string" && /^\/(?!\/)/.test(r.url) ? r.url : null;
    if (url) parts.push(`<a href="${escapeHtml(url)}">${escapeHtml(_T("cpa.open", "Apri"))} →</a>`);
    if (!parts.length) return "";
    return `<div class="cp-ac-result${a.status === "failed" ? " err" : ""}">${parts.join(" · ")}</div>`;
  }

  function renderActionCard(a) {
    const status = a.status || "proposed";
    const cls = "cp-action-card " + status;
    const st = _STATUS[status] || [null, status];
    const raw = { data: a.data || {} };
    if (a.result && typeof a.result === "object") raw.result = a.result;
    const summary = renderActionSummary(a);
    let actions = "";
    if (status === "proposed") {
      actions = `
        <button class="btn btn-primary btn-sm" onclick="copilotApply(${a.id})">${escapeHtml(_T("cpa.apply", "Applica"))}</button>
        <button class="btn btn-secondary btn-sm" onclick="copilotReject(${a.id})">${escapeHtml(_T("cpa.reject", "Rifiuta"))}</button>
      `;
    }
    return `
      <div class="${cls}" data-action-id="${a.id}">
        <div class="cp-ac-head">
          <div class="cp-action-type">${actionTypeLabel(a.action_type)}</div>
          <span class="cp-badge ${escapeHtml(status)}">${escapeHtml(st[0] ? _T(st[0], st[1]) : st[1])}</span>
        </div>
        <div class="cp-action-title">${escapeHtml(a.title || "")}</div>
        ${summary ? `<div class="cp-action-summary">${summary}</div>` : ""}
        ${_resultHtml(a)}
        <div class="cp-action-actions">${actions}
          <button class="cp-debug-toggle" type="button" onclick="copilotToggleJSON(this)">${escapeHtml(_T("cpa.raw_show", "Dati tecnici"))}</button>
        </div>
        <pre class="cp-action-data" hidden>${escapeHtml(JSON.stringify(raw, null, 2))}</pre>
      </div>
    `;
  }

  // ── Renderer human-readable per type ─────────────────────
  function renderActionSummary(a) {
    const d = a.data || {};
    switch (a.action_type) {
      case "propose_client": return summaryClient(d);
      case "propose_project": return summaryProject(d);
      case "propose_project_metadata": return summaryProjectMeta(d);
      case "propose_quote": return summaryQuote(d);
      case "update_quote": return summaryUpdateQuote(d);
      case "propose_quote_line": return summaryQuoteLine(d);
      case "propose_price_item": return summaryPriceItem(d);
      case "propose_new_item_and_line": return summaryNewItemAndLine(d);
      case "propose_resource": return summaryResource(d);
      case "propose_booking": return summaryBooking(d);
      // v3.5.0-alpha.50 — Planning operations
      case "propose_move_booking": return summaryMoveBooking(d);
      case "propose_resize_booking": return summaryResizeBooking(d);
      case "propose_delete_booking": return summaryDeleteBooking(d);
      // v3.5.0-alpha.54 — Planning avanzato + Financial
      case "analyze_conflicts": return summaryAnalyzeConflicts(d);
      case "find_free_slots": return summaryFindFreeSlots(d);
      case "propose_recurring_bookings": return summaryRecurringBookings(d);
      case "propose_bulk_move": return summaryBulkMove(d);
      case "propose_transmit_to_billing": return summaryTransmitToBilling(d);
      case "query_project_finance": return summaryQueryProjectFinance(d);
      case "web_search": return `<div>Cerca: <b>${escapeHtml(d.query || "—")}</b></div>`;
      case "update_setting": return summaryUpdateSetting(d);
      default: return summaryGeneric(d);
    }
  }

  // v3.5.0-alpha.19 — diff visivo per update_setting (settings registry).
  // Il payload è {key, patch:{field: new_value, ...}}. Mostriamo "key" + ogni
  // field con freccia "→ nuovo_valore". Lo stato attuale (per il "vecchio
  // valore") non è disponibile lato client, ma il backend lo aggiunge al
  // tool_result post-apply ("applied: {field: {old, new}}"). Per la card
  // pre-apply mostriamo solo i nuovi valori e il nome dell'area.
  function summaryUpdateSetting(d) {
    const SETTINGS_LABEL = {
      "working_hours": "Orario di lavoro (default tenant)",
      "tenant_settings": "Dati azienda",
      "notification_preferences": "Preferenze notifiche",
    };
    const lines = [];
    const lbl = SETTINGS_LABEL[d.key] || d.key || "—";
    lines.push(`<b>${escapeHtml(lbl)}</b>`);
    const patch = d.patch || {};
    const keys = Object.keys(patch);
    if (!keys.length) {
      lines.push(`<span class="cp-muted">(nessun campo specificato)</span>`);
      return lines.join("<br>");
    }
    lines.push(`<span class="cp-muted">Modifiche proposte:</span>`);
    const rows = keys.map(k => {
      const v = patch[k];
      const vRender = typeof v === "boolean"
        ? (v ? "✓ true" : "✗ false")
        : (v == null ? "—" : escapeHtml(String(v)));
      return `<div style="font-size:12px;"><span class="cp-muted">${escapeHtml(k)}:</span> <b>${vRender}</b></div>`;
    });
    lines.push(rows.join(""));
    return lines.join("<br>");
  }

  function fmtCur(n) {
    if (n == null || n === "") return "—";
    const num = Number(n);
    if (isNaN(num)) return escapeHtml(String(n));
    return "€ " + num.toLocaleString("it-IT", { minimumFractionDigits: 0, maximumFractionDigits: 2 });
  }

  function summaryClient(d) {
    const lines = [];
    if (d.name) lines.push(`<b>${escapeHtml(d.name)}</b>`);
    const meta = [d.legal_form, d.industry].filter(Boolean).map(escapeHtml).join(" · ");
    if (meta) lines.push(`<span class="cp-muted">${meta}</span>`);
    const loc = [d.city, d.country].filter(Boolean).map(escapeHtml).join(", ");
    if (loc) lines.push(loc);
    if (d.vat_number) lines.push(`P.IVA <span class="mono">${escapeHtml(d.vat_number)}</span>`);
    if (d.contact_email) lines.push(`<span class="cp-muted">${escapeHtml(d.contact_email)}</span>`);
    return lines.join("<br>") || `<span class="cp-muted">Nessun campo</span>`;
  }

  function summaryProject(d) {
    const lines = [];
    const head = `${d.code ? `<b>${escapeHtml(d.code)}</b> · ` : ""}${escapeHtml(d.title || "")}`;
    if (head.trim() && head.trim() !== "·") lines.push(head);
    if (d.client_name) lines.push(`Cliente: ${escapeHtml(d.client_name)}`);
    else if (d.client_id) lines.push(`<span class="cp-muted">Cliente #${d.client_id}</span>`);
    const tech = [
      d.length_minutes ? `${d.length_minutes} min` : null,
      d.production_material,
      d.fps ? `${d.fps} fps` : null,
    ].filter(Boolean).map(escapeHtml).join(" · ");
    if (tech) lines.push(`<span class="cp-muted">${tech}</span>`);
    return lines.join("<br>") || `<span class="cp-muted">Nessun campo</span>`;
  }

  function summaryUpdateQuote(d) {
    const lines = [];
    const head = d.quote_id
      ? `<b>Quote #${escapeHtml(String(d.quote_id))}</b>`
      : (d.quote_number ? `<b>${escapeHtml(d.quote_number)}</b>` : "<b>(quote)</b>");
    lines.push(head + " — modifica");
    const fields = [
      ["title", "titolo"], ["issue_date", "data emiss."], ["valid_until", "scadenza"],
      ["vat_rate", "IVA %"], ["package_discount", "sconto pkg %"],
      ["payment_terms", "pagamento"], ["notes", "note"],
    ];
    for (const [k, lbl] of fields) {
      if (d[k] !== undefined && d[k] !== null && d[k] !== "") {
        lines.push(`<span class="cp-muted">${lbl}:</span> ${escapeHtml(String(d[k])).slice(0, 120)}`);
      }
    }
    return lines.join("<br>");
  }

  function summaryProjectMeta(d) {
    const items = Object.entries(d).filter(([k]) => k !== "project_id" && k !== "id");
    if (!items.length) return `<span class="cp-muted">Nessun campo</span>`;
    return items.map(([k, v]) =>
      `<div><span class="cp-muted">${escapeHtml(k)}:</span> ${escapeHtml(String(v))}</div>`
    ).join("");
  }

  // v3.5.0-alpha.33
  function summaryResource(d) {
    const lines = [];
    if (d.name) lines.push(`<b>${escapeHtml(d.name)}</b>`);
    const typeLabel = ({
      person_internal: "Persona interna",
      person_freelance: "Freelance",
      studio: "Sala/Studio",
      equipment: "Attrezzatura",
      software: "Software",
      vehicle: "Veicolo",
    })[d.type] || d.type || "—";
    const head = [typeLabel, d.role].filter(Boolean).map(escapeHtml).join(" · ");
    if (head) lines.push(`<span class="cp-muted">${head}</span>`);
    const dept = d.department_name || (d.department_id ? `#${d.department_id}` : null);
    if (dept) lines.push(`Reparto: <b>${escapeHtml(dept)}</b>`);
    const rates = [];
    if (d.daily_rate) rates.push(`${d.daily_rate}€/g`);
    if (d.hourly_rate) rates.push(`${d.hourly_rate}€/h`);
    if (rates.length) lines.push(`<span class="cp-muted">Tariffe:</span> ${escapeHtml(rates.join(" · "))}`);
    if (d.email)  lines.push(`<span class="cp-muted">${escapeHtml(d.email)}</span>`);
    if (d.phone)  lines.push(`<span class="cp-muted">${escapeHtml(d.phone)}</span>`);
    return lines.join("<br>") || `<span class="cp-muted">Nessun campo</span>`;
  }

  function summaryBooking(d) {
    const lines = [];
    const job = d.job_code ? `Job <b>${escapeHtml(d.job_code)}</b>` :
                d.job_id   ? `Job #${d.job_id}` :
                (d.kind && d.kind !== 'project') ? `<span class="cp-muted">${escapeHtml(d.kind)}</span>` : null;
    if (job) lines.push(job);
    const ass = Array.isArray(d.assignments) ? d.assignments : [];
    if (ass.length) {
      const assLines = ass.slice(0, 4).map(a => {
        const who = a.resource_name || (a.resource_id ? `#${a.resource_id}` : "—");
        const s = a.start_datetime ? new Date(a.start_datetime).toLocaleString("it-IT", {day:"2-digit", month:"2-digit", hour:"2-digit", minute:"2-digit"}) : "?";
        const e = a.end_datetime   ? new Date(a.end_datetime).toLocaleString("it-IT",   {day:"2-digit", month:"2-digit", hour:"2-digit", minute:"2-digit"}) : "?";
        return `<div>• <b>${escapeHtml(who)}</b> · ${escapeHtml(s)} → ${escapeHtml(e)}</div>`;
      }).join("");
      lines.push(assLines);
      if (ass.length > 4) lines.push(`<span class="cp-muted">+${ass.length - 4} altre risorse</span>`);
    }
    if (d.notes) lines.push(`<span class="cp-muted">Note: ${escapeHtml(String(d.notes).slice(0, 80))}</span>`);
    return lines.join("<br>") || `<span class="cp-muted">Nessun campo</span>`;
  }

  // ── v3.5.0-alpha.50: renderer planning operations ────────
  function summaryMoveBooking(d) {
    const lines = [`Booking <b>#${d.booking_id || "?"}</b>`];
    if (d.shift_minutes) {
      const m = parseInt(d.shift_minutes);
      const dir = m >= 0 ? "avanti" : "indietro";
      const abs = Math.abs(m);
      const hr = abs >= 60 ? `${(abs/60).toFixed(1)}h` : `${abs}min`;
      lines.push(`Shift ${dir}: <b>${hr}</b>`);
    }
    if (d.new_start_date) lines.push(`Nuova data inizio: <b>${escapeHtml(d.new_start_date)}</b>`);
    if (d.new_resource_id) lines.push(`Nuova risorsa per TUTTI: <b>#${d.new_resource_id}</b>`);
    const remap = Array.isArray(d.assignments_remap) ? d.assignments_remap : [];
    if (remap.length) {
      lines.push(`<span class="cp-muted">Rimappa ${remap.length} risorse:</span>`);
      remap.slice(0, 3).forEach(r => {
        lines.push(`• #${r.from_resource_id} → #${r.to_resource_id}`);
      });
      if (remap.length > 3) lines.push(`<span class="cp-muted">+${remap.length-3} altre</span>`);
    }
    return lines.join("<br>");
  }
  function summaryResizeBooking(d) {
    const m = parseInt(d.delta_minutes || 0);
    const sign = m > 0 ? "+" : "";
    const hr = Math.abs(m) >= 60 ? `${(m/60).toFixed(1)}h` : `${m}min`;
    return `Booking <b>#${d.booking_id || "?"}</b> · durata <b>${sign}${hr}</b>`;
  }
  function summaryDeleteBooking(d) {
    const lines = [`Cancella booking <b>#${d.booking_id || "?"}</b>`];
    if (d.reason) lines.push(`<span class="cp-muted">Motivo: ${escapeHtml(d.reason)}</span>`);
    lines.push(`<span class="cp-muted" style="font-size:11px;">Soft-delete: recuperabile dal Cestino.</span>`);
    return lines.join("<br>");
  }

  // ── v3.5.0-alpha.54: renderer planning avanzato + financial ──
  function summaryAnalyzeConflicts(d) {
    const lines = [];
    const days = d.days || 14;
    lines.push(`Finestra: <b>prossimi ${days} giorni</b>`);
    if (d.project_id) lines.push(`Progetto: <b>#${d.project_id}</b>`);
    if (d.department_id) lines.push(`Reparto: <b>#${d.department_id}</b>`);
    lines.push(`<span class="cp-muted" style="font-size:11px;">Readonly: nessuna modifica al DB. Restituisce coppie in overlap con suggerimento.</span>`);
    return lines.join("<br>");
  }
  function summaryFindFreeSlots(d) {
    const lines = [];
    const m = parseInt(d.duration_minutes || 0);
    const dur = m >= 60 ? `${(m/60).toFixed(1)}h` : `${m}min`;
    lines.push(`Durata richiesta: <b>${dur}</b>`);
    if (d.resource_id) lines.push(`Risorsa: <b>#${d.resource_id}</b>`);
    if (d.department_id) lines.push(`Reparto: <b>#${d.department_id}</b>`);
    if (d.from_date) lines.push(`Da: <b>${escapeHtml(d.from_date)}</b>`);
    if (d.days) lines.push(`Giorni scan: <b>${d.days}</b>`);
    if (d.work_hours_start || d.work_hours_end) {
      lines.push(`Orario: <b>${escapeHtml(d.work_hours_start || "09:00")}–${escapeHtml(d.work_hours_end || "18:00")}</b>`);
    }
    return lines.join("<br>");
  }
  function summaryRecurringBookings(d) {
    const lines = [];
    if (d.title) lines.push(`<b>${escapeHtml(d.title)}</b>`);
    lines.push(`Job: <b>#${d.job_id || "?"}</b> · Risorsa: <b>#${d.resource_id || "?"}</b>`);
    lines.push(`Regola: <b>${escapeHtml(d.rule || "WEEKDAYS")}</b>`);
    lines.push(`Periodo: <b>${escapeHtml(d.start_date || "?")}</b> → <b>${escapeHtml(d.until_date || "?")}</b>`);
    lines.push(`Orario giornata: <b>${escapeHtml(d.start_time || "?")}–${escapeHtml(d.end_time || "?")}</b>`);
    lines.push(`<span class="cp-muted" style="font-size:11px;">Le occorrenze in conflitto vengono saltate (non bloccanti).</span>`);
    return lines.join("<br>");
  }
  function summaryBulkMove(d) {
    const ids = Array.isArray(d.booking_ids) ? d.booking_ids : [];
    const m = parseInt(d.shift_minutes || 0);
    const sign = m > 0 ? "+" : "";
    const dir = m >= 0 ? "avanti" : "indietro";
    const abs = Math.abs(m);
    const hr = abs >= 60 ? `${(abs/60).toFixed(1)}h` : `${abs}min`;
    const lines = [`Sposta <b>${ids.length}</b> booking ${dir} di <b>${sign}${hr}</b>`];
    if (ids.length) {
      const preview = ids.slice(0, 8).map(i => `#${i}`).join(", ");
      lines.push(`<span class="cp-muted" style="font-size:12px;">${preview}${ids.length > 8 ? ` (+${ids.length-8})` : ""}</span>`);
    }
    lines.push(`<span class="cp-muted" style="font-size:11px;">Atomic: se uno fallisce, nessuno viene spostato.</span>`);
    return lines.join("<br>");
  }
  function summaryTransmitToBilling(d) {
    const lines = [`Progetto: <b>#${d.project_id || "?"}</b>`];
    const xtras = (d.include_extras !== false);
    lines.push(`Includi extra: <b>${xtras ? "sì" : "no"}</b>`);
    if (d.notes) lines.push(`Note: ${escapeHtml(d.notes)}`);
    lines.push(`<span class="cp-muted" style="font-size:11px;">Crea un BillingBatch in stato draft. Periodo derivato auto dai booking done.</span>`);
    return lines.join("<br>");
  }
  function summaryQueryProjectFinance(d) {
    return `Progetto: <b>#${d.project_id || "?"}</b><br><span class="cp-muted" style="font-size:11px;">Readonly: aggrega quotato, maturato, atteso, spese, margine, billing breakdown e fatture.</span>`;
  }

  function summaryQuote(d) {
    const head = [];
    if (d.number) head.push(`<b>${escapeHtml(d.number)}</b>`);
    if (d.title) head.push(escapeHtml(d.title));
    if (d.project_id && !d.title) head.push(`<span class="cp-muted">progetto #${d.project_id}</span>`);
    let body = head.length ? head.join(" · ") : "";
    const meta = [];
    if (d.issue_date) meta.push(`Emessa ${escapeHtml(d.issue_date)}`);
    if (d.valid_until) meta.push(`valida fino ${escapeHtml(d.valid_until)}`);
    if (d.vat_rate != null) meta.push(`IVA ${d.vat_rate}%`);
    if (meta.length) body += `<br><span class="cp-muted">${meta.join(" · ")}</span>`;
    const arr = d.lines || [];
    if (arr.length) {
      const rows = arr.slice(0, 8).map(l => `
        <tr>
          <td>${escapeHtml(l.description || "")}</td>
          <td>${l.quantity ?? ""}</td>
          <td>${escapeHtml(l.unit || "")}</td>
          <td>${l.unit_price != null ? fmtCur(l.unit_price) : ""}</td>
        </tr>`).join("");
      body += `
        <table class="cp-mini-table">
          <thead><tr><th>Descrizione</th><th>Q.tà</th><th>Unità</th><th>€</th></tr></thead>
          <tbody>${rows}</tbody>
        </table>`;
      if (arr.length > 8) body += `<div class="cp-muted">+${arr.length - 8} altre righe…</div>`;
    }
    return body || `<span class="cp-muted">Nessun campo</span>`;
  }

  function summaryQuoteLine(d) {
    const lines = [];
    const desc = d.description || (d.price_item_id ? `(da listino #${d.price_item_id})` : "—");
    lines.push(`<b>${escapeHtml(desc)}</b>`);
    const qty = `${d.quantity ?? "?"} ${escapeHtml(d.unit || "")}`;
    const price = d.unit_price != null ? `× ${fmtCur(d.unit_price)}` : "";
    lines.push(`<span class="cp-muted">${qty} ${price}</span>`);
    if (d.quote_id) lines.push(`<span class="cp-muted">in quote #${d.quote_id}</span>`);
    if (d.price_item_id) {
      lines.push(`<span class="cp-muted">✓ legata a voce listino #${d.price_item_id}</span>`);
    } else {
      lines.push(`<span class="cp-muted">⚠ voce libera (non legata al listino)</span>`);
    }
    if (d.category_override) lines.push(`<span class="cp-muted">categoria: ${escapeHtml(d.category_override)}</span>`);
    return lines.join("<br>");
  }

  function summaryNewItemAndLine(d) {
    const lines = [];
    lines.push(`<b>${escapeHtml(d.name || d.description || "—")}</b>`);
    const meta = [d.category_name, d.unit].filter(Boolean).map(escapeHtml).join(" · ");
    if (meta) lines.push(`<span class="cp-muted">${meta}</span>`);
    if (d.price_list != null) lines.push(`Listino: <b>${fmtCur(d.price_list)}</b>`);
    const qty = d.quantity ?? 1;
    if (d.price_list != null) {
      const tot = qty * Number(d.price_list);
      lines.push(`<span class="cp-muted">→ ${qty} ${escapeHtml(d.unit || "")} × ${fmtCur(d.price_list)} = ${fmtCur(tot)}</span>`);
    }
    if (d.quote_id) lines.push(`<span class="cp-muted">in quote #${d.quote_id}</span>`);
    if (d.quote_number) lines.push(`<span class="cp-muted">in quote ${escapeHtml(d.quote_number)}</span>`);
    return lines.join("<br>");
  }

  function summaryPriceItem(d) {
    const lines = [];
    lines.push(`<b>${escapeHtml(d.description || d.name || "")}</b>`);
    const meta = [d.category, d.unit].filter(Boolean).map(escapeHtml).join(" · ");
    if (meta) lines.push(`<span class="cp-muted">${meta}</span>`);
    const prices = [];
    if (d.price_list != null) prices.push(`Listino: ${fmtCur(d.price_list)}`);
    if (d.price_average != null) prices.push(`Medio: ${fmtCur(d.price_average)}`);
    if (d.price_low != null) prices.push(`Basso: ${fmtCur(d.price_low)}`);
    if (prices.length) lines.push(prices.join(" · "));
    if (d.keywords) {
      const kws = Array.isArray(d.keywords) ? d.keywords : String(d.keywords).split(",");
      lines.push(`<span class="cp-muted">keywords: ${kws.map(k => escapeHtml(k.trim())).join(", ")}</span>`);
    }
    return lines.join("<br>");
  }

  window.copilotToggleJSON = function (btn) {
    const card = btn.closest(".cp-action-card");
    const pre = card && card.querySelector(".cp-action-data");
    if (!pre) return;
    const show = pre.hasAttribute("hidden");
    pre.toggleAttribute("hidden", !show);
    btn.textContent = show ? _T("cpa.raw_hide", "Nascondi dati tecnici") : _T("cpa.raw_show", "Dati tecnici");
  };

  // ── Apply / Reject ───────────────────────────────────────
  // α.172.369 — Applica/Rifiuta in streaming: la scheda si aggiorna appena
  // l'azione è eseguita, poi il seguito del modello compare dal vivo (passi
  // e testo) come per un messaggio normale.
  async function _actionStream(actionId, kind, onApplied) {
    state.abortCtrl = new AbortController();
    state.live = { text: "", steps: [], onApplied };
    setTyping(true);
    try {
      return await _postStream(`/ai/api/actions/${actionId}/${kind}/stream`, null, state.abortCtrl.signal,
                               () => api("POST", `/ai/api/actions/${actionId}/${kind}`));
    } finally {
      state.abortCtrl = null;
      state.live = null;
      setTyping(false);
      render();
    }
  }

  function _streamError(res) {
    if (!res) return null;
    if (res.error === "http_error") return res.detail || res.reply || ("HTTP " + res.status);
    if (res.error === "internal_error") return res.reply || "Errore interno";
    return null;
  }

  function _markApplied(actionId, res) {
    if (res && res.ok === false) {
      const msg = res.error || "Errore sconosciuto";
      updateActionStatus(actionId, "failed", msg);
      toast("Applicazione fallita: " + msg, "error");
    } else {
      updateActionStatus(actionId, "applied", res ? res.result : null);
      toast("Azione applicata", "success");
    }
  }

  window.copilotApply = async function (actionId) {
    if (state.typing) return;            // un'azione o un messaggio alla volta
    let marked = false;
    try {
      const res = await _actionStream(actionId, "apply", (ev) => { marked = true; _markApplied(actionId, ev); });
      const err = _streamError(res);
      if (err && !marked) throw new Error(err);
      if (err) { toast(err, "error"); return; }
      // Il backend può ritornare 200 con {ok: false, error} per Apply
      // fallito ma processato (stato applicativo, non errore HTTP).
      if (!marked) _markApplied(actionId, res);
      if (res && res.ok !== false) {
        // v3.5.0-alpha.13: notifica le pagine in ascolto in modo che possano
        // fare un refresh realtime (es. lista /quotes deve apparire la nuova
        // quote senza F5). I listener si registrano via:
        //   document.addEventListener('mf:ai-action-applied', e => ...)
        // L'evento porta `detail = {actionId, actionType, result}`.
        try {
          const action = _findAction(actionId);
          // v3.5.0-alpha.172.140 — `handled` flag: una pagina con refresh
          // mirato (quotes/planning) lo setta true per RECLAMARE la
          // responsabilità del refresh e sopprimere il reload globale (così
          // il drawer resta aperto e il dialogo continua). Le pagine senza
          // listener lasciano handled=false → reload soft (vedi sotto).
          const detail = {
            actionId,
            actionType: action ? action.action_type : null,
            result: res.result || null,
            handled: false,
          };
          // α.172.351: in finestra separata la pagina da aggiornare è la principale
          const mw = _mainWin();
          if (mw) mw.document.dispatchEvent(new mw.CustomEvent('mf:ai-action-applied', { detail }));
          else detail.handled = true;   // principale chiusa: nessuna pagina da aggiornare
          // Non reloadare se il batch multi-azione non è finito (ci sono
          // altre card da applicare o il loop è ancora sospeso).
          const cont = res && res.continuation;
          const moreWork = !!(cont && ((cont.actions && cont.actions.length) || cont.still_pending));
          if (!detail.handled && !moreWork) {
            setTimeout(() => { mw.location.reload(); }, 700);
          }
        } catch(_) { /* fail-safe */ }
      }
      handleContinuation(res && res.continuation);
    } catch (e) {
      if (e.name === "AbortError") {
        toast(_T("cpa.cont_stopped", "Seguito interrotto: l'azione resta fatta e la risposta finisce comunque nella conversazione."), "info");
        return;
      }
      if (!marked) updateActionStatus(actionId, "failed", e.message);
      toast("Applicazione fallita: " + e.message, "error");
    }
  };

  // Helper: ritrova un'azione dal state per leggere action_type
  function _findAction(actionId) {
    for (const m of state.messages) {
      for (const a of (m.actions || [])) {
        if (a.id === actionId) return a;
      }
    }
    return null;
  }

  window.copilotReject = async function (actionId) {
    if (state.typing) return;
    let marked = false;
    try {
      const res = await _actionStream(actionId, "reject", () => {
        marked = true;
        updateActionStatus(actionId, "rejected", null);
      });
      const err = _streamError(res);
      if (err) throw new Error(err);
      if (!marked) updateActionStatus(actionId, "rejected", null);
      handleContinuation(res && res.continuation);
    } catch (e) {
      if (e.name === "AbortError") {
        toast(_T("cpa.cont_stopped", "Seguito interrotto: l'azione resta fatta e la risposta finisce comunque nella conversazione."), "info");
        return;
      }
      toast(e.message, "error");
    }
  };

  // Quando il backend ha riavviato il loop tool_use dopo un Apply/Reject,
  // restituisce `continuation = {text, actions, done, still_pending}`.
  // Mostriamo testo e nuove card come una nuova bubble assistant.
  function handleContinuation(c) {
    if (!c) return;
    if (!c.text && !(c.actions && c.actions.length)) return;
    state.messages.push({
      role: "assistant",
      content: c.text || "",
      actions: c.actions || [],
    });
    render();
    loadConversations();
  }

  function updateActionStatus(actionId, status, result) {
    for (const m of state.messages) {
      for (const a of (m.actions || [])) {
        if (a.id === actionId) { a.status = status; a.result = result; }
      }
    }
    render();
  }

  // ── v3.5.0-alpha.51: upload allegati copilot ─────────────
  window.copilotHandleFiles = async function (files) {
    if (!files || !files.length) return;
    for (const f of files) {
      // Crea entry placeholder con stato "uploading"
      const tmpId = "tmp_" + Math.random().toString(36).slice(2);
      const placeholder = {
        _tmpId: tmpId, filename: f.name, size: f.size,
        kind: f.type.startsWith("image/") ? "image" : "text",
        _uploading: true,
      };
      state.attachments.push(placeholder);
      _renderAttachments();
      try {
        const fd = new FormData();
        fd.append("file", f);
        const r = await fetch("/ai/api/upload", { method: "POST", body: fd });
        if (!r.ok) {
          const err = await r.json().catch(() => ({ detail: r.statusText }));
          throw new Error(err.detail || "Errore upload");
        }
        const meta = await r.json();
        // Sostituisci placeholder con metadata reali
        const idx = state.attachments.findIndex(a => a._tmpId === tmpId);
        if (idx >= 0) state.attachments[idx] = meta;
      } catch (e) {
        const idx = state.attachments.findIndex(a => a._tmpId === tmpId);
        if (idx >= 0) {
          state.attachments[idx]._error = e.message || "Errore";
          state.attachments[idx]._uploading = false;
        }
        toast("Upload fallito: " + (e.message || "?"), "error");
      }
      _renderAttachments();
    }
  };

  window.copilotRemoveAttachment = function (refId) {
    state.attachments = state.attachments.filter(a =>
      a.file_id !== refId && a._tmpId !== refId
    );
    _renderAttachments();
  };

  function _renderAttachments() {
    const host = document.getElementById("cp-attachments");
    if (!host) return;
    if (!state.attachments.length) {
      host.style.display = "none";
      host.innerHTML = "";
      return;
    }
    host.style.display = "";
    host.innerHTML = state.attachments.map(a => {
      const refId = a.file_id || a._tmpId;
      const sizeKb = (a.size || 0) / 1024;
      const sizeLbl = sizeKb < 1024
        ? `${sizeKb.toFixed(0)} KB`
        : `${(sizeKb / 1024).toFixed(1)} MB`;
      let badge;
      if (a._uploading) badge = `<span class="cp-att-meta">⏳ caricamento…</span>`;
      else if (a._error) badge = `<span class="cp-att-meta" style="color:var(--rose);">⚠ ${escapeHtml(a._error)}</span>`;
      else if (a.kind === "image") badge = `<span class="cp-att-meta">🖼 ${a.width || "?"}x${a.height || "?"}</span>`;
      else if (a.extracted_text_chars) badge = `<span class="cp-att-meta">📝 ${a.extracted_text_chars} caratteri</span>`;
      else badge = `<span class="cp-att-meta">📄</span>`;
      const cls = "cp-attachment" + (a._uploading ? " uploading" : "") + (a._error ? " error" : "");
      return `<div class="${cls}">
        <span class="cp-att-name">${escapeHtml(a.filename || "?")}</span>
        ${badge}
        <span class="cp-att-meta">${sizeLbl}</span>
        <button class="cp-att-x" type="button" onclick="copilotRemoveAttachment('${refId}')" title="Rimuovi">×</button>
      </div>`;
    }).join("");
  }

  // Drag & drop file su tutto il drawer
  function _bindDnD() {
    const drawer = document.getElementById("copilot-drawer");
    if (!drawer || drawer._dndBound) return;
    drawer._dndBound = true;
    let dragDepth = 0;
    drawer.addEventListener("dragenter", (e) => {
      if (e.dataTransfer && Array.from(e.dataTransfer.types || []).includes("Files")) {
        dragDepth++;
        document.body.classList.add("cp-dragover");
        e.preventDefault();
      }
    });
    drawer.addEventListener("dragover", (e) => { e.preventDefault(); });
    drawer.addEventListener("dragleave", (e) => {
      dragDepth--;
      if (dragDepth <= 0) {
        dragDepth = 0;
        document.body.classList.remove("cp-dragover");
      }
    });
    drawer.addEventListener("drop", (e) => {
      e.preventDefault();
      dragDepth = 0;
      document.body.classList.remove("cp-dragover");
      if (e.dataTransfer && e.dataTransfer.files) {
        copilotHandleFiles(e.dataTransfer.files);
      }
    });
  }
  // ── α.172.338 — Chiedi a Claqo: API per pulsanti ✨ e casella Ctrl+K ──
  // copilotAsk(testo, {send, fresh}): apre il drawer con la richiesta già
  // scritta; send=true la invia subito, fresh=true apre una conversazione nuova.
  window.copilotAsk = async function (text, opts) {
    opts = opts || {};
    if (opts.fresh && !state.typing) copilotNewConv();
    await copilotOpen();
    const ta = document.getElementById("cp-input");
    ta.value = text || "";
    copilotResizeInput(ta);
    if (opts.send && ta.value.trim()) copilotSend();
    else ta.focus();
  };

  // Un suggerimento con "…" o "#N" è un modello da completare: va nella casella.
  function _isTemplate(p) { return !!p.fill || /…|#N\b/.test(p.txt || ""); }

  let _pal = null, _palSel = -1;
  function _palItems() { return _pal ? Array.from(_pal.querySelectorAll(".cpk-item")) : []; }
  function _palHighlight(i) {
    const items = _palItems();
    _palSel = items.length ? (i + items.length) % items.length : -1;
    items.forEach((el, k) => el.classList.toggle("active", k === _palSel));
    if (_palSel >= 0) items[_palSel].scrollIntoView({ block: "nearest" });
  }
  function _palBuild() {
    _pal = document.createElement("div");
    _pal.id = "cp-palette";
    _pal.setAttribute("role", "dialog");
    _pal.setAttribute("aria-label", mfT("cpk.title"));
    _pal.innerHTML =
      '<div class="cpk-box">' +
      '<div class="cpk-head"><i data-lucide="search"></i>' +
      '<input id="cpk-input" type="text" autocomplete="off" spellcheck="false"></div>' +
      '<div class="cpk-ctx" id="cpk-ctx"></div>' +
      '<div class="cpk-list" id="cpk-list"></div>' +
      '<div class="cpk-foot" id="cpk-foot"></div></div>';
    _pal.addEventListener("mousedown", (e) => { if (e.target === _pal) copilotPaletteClose(); });
    document.body.appendChild(_pal);
    if (window.mfRenderIcons) mfRenderIcons(_pal);
    const inp = _pal.querySelector("#cpk-input");
    inp.addEventListener("keydown", (e) => {
      if (e.key === "Escape") { e.preventDefault(); copilotPaletteClose(); }
      else if (e.key === "ArrowDown") { e.preventDefault(); _palHighlight(_palSel + 1); }
      else if (e.key === "ArrowUp") { e.preventDefault(); _palHighlight(_palSel - 1); }
      else if (e.key === "Enter") {
        e.preventDefault();
        const items = _palItems(), txt = inp.value.trim();
        if (_palSel >= 0 && items[_palSel] && !(e.ctrlKey || e.metaKey)) items[_palSel].click();
        else if (txt) _palSubmit(txt);
      }
    });
    inp.addEventListener("input", () => { _palRender(inp.value); _palSearch(inp.value.trim()); });
  }
  // α.172.396 — Ctrl+K apre anche pagine e dati (progetti, quotazioni, clienti…).
  // I risultati del server arrivano dopo: si aggiungono senza toccare il testo.
  let _palData = [], _palTimer = null, _palSeq = 0;
  function _palSearch(q) {
    clearTimeout(_palTimer);
    const seq = ++_palSeq;
    if (q.length < 2) return;
    _palTimer = setTimeout(async () => {
      let d;
      try { d = await api("GET", "/api/quick-search?q=" + encodeURIComponent(q)); } catch (_) { return; }
      if (seq !== _palSeq) return;       // nel frattempo il testo è cambiato
      _palData = d.groups || [];
      _palRender(_pal.querySelector("#cpk-input").value);
    }, 160);
  }
  const _PAL_ICONS = { projects: "clapperboard", jobs: "briefcase", quotes: "file-spreadsheet", clients: "building-2",
                       invoices: "receipt-text", items: "hard-drive", recent: "history" };
  function _palLinks(kind, rows) {
    if (!rows.length) return "";
    return `<div class="cpk-sec">${escapeHtml(mfT("cpk.sec." + kind))}</div>` + rows.map((r) =>
      `<a class="cpk-item" href="${escapeHtml(r.url)}"><span class="cpk-icon"><i data-lucide="${r.icon || _PAL_ICONS[kind]}"></i></span>` +
      `<span class="cpk-txt">${escapeHtml(r.title)}</span><span class="cpk-kind">${escapeHtml(r.sub || "")}</span></a>`).join("");
  }
  function _palSubmit(text) {
    copilotPaletteClose();
    copilotAsk(text, { send: true, fresh: true });
  }
  function _palRender(filter) {
    const ctx = detectContext();
    const q = (filter || "").trim().toLowerCase();
    const list = _pal.querySelector("#cpk-list");
    const all = _promptsFor(ctx);
    const html = [];
    if (q) {
      html.push(_palLinks("pages", mfFindPages(q)));
      if (q.length >= 2) _palData.forEach((g) => html.push(_palLinks(g.kind, g.rows)));
      else _palData = [];
    } else {
      _palData = [];
      html.push(_palLinks("recent", mfRecentPages()));
    }
    let section = null;
    const runs = [];
    all.forEach((p) => {
      if (p.sec) { section = p.sec; return; }
      if (q && (p.txt || "").toLowerCase().indexOf(q) < 0) return;
      if (section) { html.push(`<div class="cpk-sec">${escapeHtml(section)}</div>`); section = null; }
      const tpl = !p.run && _isTemplate(p);
      const runAttr = p.run ? ` data-run="${runs.push(p.run) - 1}"` : "";
      html.push(`<button type="button" class="cpk-item" data-txt="${escapeHtml(p.txt)}" data-tpl="${tpl ? 1 : 0}"${runAttr}>` +
        `<span class="cpk-icon">${p.icon || "💬"}</span><span class="cpk-txt">${escapeHtml(p.txt)}</span>` +
        `<span class="cpk-kind">${tpl ? mfT("cpk.complete") : mfT("cpk.ask")}</span></button>`);
    });
    if (q) {
      const raw = filter.trim();
      html.push(`<div class="cpk-sec">${escapeHtml(mfT("cpk.sec.ask"))}</div>` +
        `<button type="button" class="cpk-item" data-txt="${escapeHtml(raw)}" data-tpl="0"><span class="cpk-icon"><i data-lucide="sparkles"></i></span>` +
        `<span class="cpk-txt">${escapeHtml(raw)}</span><span class="cpk-kind">${mfT("cpk.ask")}</span></button>`);
    }
    list.innerHTML = html.join("");
    if (window.mfRenderIcons) mfRenderIcons(list);
    // stessa pagina, altra ancora (es. da una quotazione a un'altra): basta chiudere
    list.querySelectorAll("a.cpk-item").forEach((a) => a.addEventListener("click", copilotPaletteClose));
    list.querySelectorAll("button.cpk-item").forEach((b) => b.addEventListener("click", () => {
      const txt = b.getAttribute("data-txt");
      if (b.hasAttribute("data-run")) {
        copilotPaletteClose();
        runs[parseInt(b.getAttribute("data-run"), 10)]();
      } else if (b.getAttribute("data-tpl") === "1") {
        const inp = _pal.querySelector("#cpk-input");
        inp.value = txt; inp.focus();
        const at = txt.search(/…|#N\b/);
        if (at >= 0) inp.setSelectionRange(at, at + (txt[at] === "…" ? 1 : 2));
        _palRender(""); _palSel = -1;
      } else {
        _palSubmit(txt);
      }
    }));
    _palSel = -1;
    if (q) _palHighlight(0);
    _pal.querySelector("#cpk-foot").textContent = mfT("cpk.hint");
  }
  window.copilotPaletteOpen = function () {
    if (!_pal) _palBuild();
    const inp = _pal.querySelector("#cpk-input");
    inp.placeholder = mfT("cpk.placeholder");
    _pal.querySelector("#cpk-ctx").textContent = mfT("cpk.context") + " " + ctxTag();
    inp.value = "";
    _palRender("");
    document.body.classList.add("cpk-open");
    inp.focus();
  };
  window.copilotPaletteClose = function () {
    document.body.classList.remove("cpk-open");
  };
  document.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && !e.shiftKey && !e.altKey && (e.key || "").toLowerCase() === "k") {
      e.preventDefault();
      if (document.body.classList.contains("cpk-open")) copilotPaletteClose();
      else copilotPaletteOpen();
    }
  });

  // Bind DnD al primo open del drawer
  const _originalOpen = window.copilotOpen;
  window.copilotOpen = async function () {
    _bindDnD();
    await _originalOpen.apply(this, arguments);
  };

})();
