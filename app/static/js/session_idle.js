/* v3.5.0-alpha.172.318 — Chiusura per inattività (porting Frame MAM, fase 6).
 *
 * Il server chiude la sessione dopo N minuti senza attività dell'utente
 * (Impostazioni → Sicurezza). I controlli automatici in background non
 * contano: qui si segnala al server l'interazione reale (mouse, tastiera,
 * tocco) al massimo ogni 2 minuti, e un minuto prima della chiusura compare
 * l'avviso con "Resta collegato". Più schede aperte: prima di avvisare si
 * chiede al server, che conosce l'attività di tutte.
 */
(function () {
  const T = k => (typeof mfT === 'function' ? mfT(k) : k);
  const PING_EVERY = 120 * 1000;
  const WARN_AT = 70;            // secondi
  let idleMin = null;
  let lastLocal = Date.now();
  let lastPing = Date.now();
  let warnTimer = null;
  let modal = null;

  window.mfGoLogin = function (reason) {
    const next = encodeURIComponent(location.pathname + location.search);
    location.href = `/auth/login?next=${next}${reason ? '&reason=' + encodeURIComponent(reason) : ''}`;
  };

  async function post(url) {
    const r = await fetch(url, { method: 'POST', credentials: 'same-origin' });
    if (r.status === 401) { window.mfGoLogin('idle'); return null; }
    return r.ok ? r.json() : null;
  }

  async function status() {
    const r = await fetch('/auth/api/session/status', { credentials: 'same-origin' });
    if (r.status === 401) { window.mfGoLogin('idle'); return null; }
    return r.ok ? r.json() : null;
  }

  function hideWarn() {
    if (modal) { modal.remove(); modal = null; }
    if (warnTimer) { clearInterval(warnTimer); warnTimer = null; }
  }

  function showWarn(seconds) {
    if (modal) return;
    modal = document.createElement('div');
    modal.className = 'modal-overlay open';
    modal.style.zIndex = '5000';
    modal.innerHTML = `<div class="modal" style="max-width:420px;">
      <div class="modal-header"><span class="modal-title"></span></div>
      <div class="modal-body"><p style="margin:0;" id="mf-idle-msg"></p></div>
      <div class="modal-footer"><button class="btn btn-ghost" id="mf-idle-out"></button><span style="flex:1;"></span>
        <button class="btn btn-primary" id="mf-idle-stay"></button></div></div>`;
    modal.querySelector('.modal-title').textContent = T('sec.idle_title');
    modal.querySelector('#mf-idle-out').textContent = T('sec.idle_logout');
    modal.querySelector('#mf-idle-stay').textContent = T('sec.idle_stay');
    document.body.appendChild(modal);
    let left = seconds;
    const paint = () => { const m = modal && modal.querySelector('#mf-idle-msg'); if (m) m.textContent = T('sec.idle_msg').replace('{s}', String(left)); };
    paint();
    warnTimer = setInterval(() => {
      left -= 1;
      if (left <= 0) { hideWarn(); window.mfGoLogin('idle'); return; }
      paint();
    }, 1000);
    modal.querySelector('#mf-idle-stay').onclick = async () => {
      const r = await post('/auth/api/session/activity');
      lastLocal = lastPing = Date.now();
      if (r) hideWarn();
    };
    modal.querySelector('#mf-idle-out').onclick = () => { location.href = '/auth/logout'; };
    modal.querySelector('#mf-idle-stay').focus();
  }

  function onInteraction() {
    if (modal) return;   // con l'avviso aperto serve "Resta collegato"
    lastLocal = Date.now();
    if (lastLocal - lastPing > PING_EVERY) {
      lastPing = lastLocal;
      post('/auth/api/session/activity');
    }
  }

  async function tick() {
    if (idleMin == null || modal) return;
    const est = idleMin * 60 - (Date.now() - lastLocal) / 1000;
    if (est > WARN_AT + 15) return;
    const s = await status();      // il server sa se un'altra scheda è attiva
    if (!s || !s.enforced) return;
    if (s.seconds_left <= WARN_AT) showWarn(Math.max(1, s.seconds_left));
    else lastLocal = Date.now() - (idleMin * 60 - s.seconds_left) * 1000;
  }

  document.addEventListener('DOMContentLoaded', async () => {
    if (!window._mfUser || !window._mfUser.id) return;
    const s = await status().catch(() => null);
    if (!s || !s.enforced) return;
    idleMin = s.idle_minutes;
    ['mousedown', 'keydown', 'touchstart', 'wheel', 'scroll'].forEach(ev =>
      window.addEventListener(ev, onInteraction, { passive: true, capture: true }));
    setInterval(tick, 15000);
  });
})();
