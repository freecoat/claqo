/* v3.5.0-alpha.172.316 — Scanner QR in-app (porting Frame MAM, fase 4).
 *
 * MfScanner.open(opts) apre la fotocamera (posteriore) e legge i QR delle
 * etichette: supporti e location. Decodifica con BarcodeDetector quando c'è
 * (Chrome/Android), altrimenti jsQR caricato al volo (Safari/iOS, Firefox).
 * Il campo manuale accetta nome, volume, barcode, ID o codice location.
 *
 * opts:
 *   title       titolo della finestra
 *   hint        testo sotto il video
 *   continuous  true = resta aperto e continua a leggere (bolle, spostamenti)
 *   onResult(r) r = risposta di /archive/api/resolve ({type:'asset'|'location',…}).
 *               Ritorna {ok:bool, msg:string} (o una Promise): il messaggio va
 *               nell'elenco. Senza onResult: apre la scheda / la location.
 *   doneLabel   testo del pulsante di chiusura in modalità continua
 *   onClose()   chiamata quando la finestra si chiude (es. ricaricare la pagina)
 *
 * La fotocamera richiede https o localhost: in http su rete locale resta il
 * campo manuale (e la fotocamera del telefono sull'etichetta, che apre la
 * pagina /physical-assets/scan/…).
 */
(function () {
  const T = k => (typeof mfT === 'function' ? mfT(k) : k);
  const esc = s => (typeof escapeHtml === 'function' ? escapeHtml(s) : String(s ?? ''));
  const MID = 'modal-mf-scan';
  let S = null;          // sessione: {stop, stream, opts, last, lastT, busy}
  let jsqrPromise = null;

  function loadJsQR() {
    if (window.jsQR) return Promise.resolve(window.jsQR);
    if (!jsqrPromise) {
      jsqrPromise = new Promise((res, rej) => {
        const s = document.createElement('script');
        s.src = '/static/vendor/jsQR.js';
        s.onload = () => (window.jsQR ? res(window.jsQR) : rej(new Error('jsQR')));
        s.onerror = () => { jsqrPromise = null; rej(new Error('jsQR')); };
        document.head.appendChild(s);
      });
    }
    return jsqrPromise;
  }

  function ensureModal() {
    let m = document.getElementById(MID);
    if (m) return m;
    m = document.createElement('div');
    m.className = 'modal-overlay';
    m.id = MID;
    m.innerHTML = `
      <div class="modal mf-scan-modal" style="max-width:460px;">
        <div class="modal-header"><span class="modal-title" id="mfs-title"></span>
          <button class="btn btn-ghost btn-icon" data-mfs-close>✕</button></div>
        <div class="modal-body">
          <div class="mf-scan-view" id="mfs-view"><video id="mfs-video" playsinline muted autoplay></video><div class="mf-scan-frame"></div></div>
          <p class="text-sm text-muted" id="mfs-msg" style="margin:10px 0;"></p>
          <label class="form-label" data-i18n="scan.manual">Oppure digita nome, volume, barcode o codice</label>
          <div style="display:flex;gap:8px;">
            <input class="form-input" id="mfs-manual" autocomplete="off" autocapitalize="characters" placeholder="R00012 · RAFFA_M01 · LOC01">
            <button class="btn btn-primary" id="mfs-go" data-i18n="scan.open">Apri</button>
          </div>
          <div id="mfs-res" style="margin-top:12px;max-height:40vh;overflow:auto;"></div>
        </div>
        <div class="modal-footer" id="mfs-foot" style="display:none;"><span style="flex:1;"></span>
          <button class="btn btn-primary" data-mfs-close id="mfs-done"></button></div>
      </div>`;
    document.body.appendChild(m);
    m.querySelectorAll('[data-mfs-close]').forEach(b => b.onclick = () => closeModal(MID));
    m.querySelector('#mfs-go').onclick = () => {
      const i = m.querySelector('#mfs-manual');
      const v = i.value.trim();
      if (v) handle(v, true);
      i.value = '';
      i.focus();
    };
    m.querySelector('#mfs-manual').addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); m.querySelector('#mfs-go').click(); } });
    // chiusura con ✕, Esc, click fuori: spegne sempre la fotocamera
    new MutationObserver(() => { if (!m.classList.contains('open')) stop(); })
      .observe(m, { attributes: true, attributeFilter: ['class'] });
    if (typeof window.applyI18n === 'function') { try { window.applyI18n(m); } catch (_) {} }
    return m;
  }

  function msg(html, color) {
    const el = document.getElementById('mfs-msg');
    if (el) { el.innerHTML = html; el.style.color = color || ''; }
  }

  function addResult(ok, text) {
    const host = document.getElementById('mfs-res');
    if (!host) return;
    const c = ok ? 'var(--green)' : 'var(--rose)';
    host.insertAdjacentHTML('afterbegin',
      `<div style="display:flex;gap:8px;align-items:flex-start;padding:6px 8px;margin-bottom:6px;border-radius:6px;border-left:3px solid ${c};background:var(--bg2);font-size:13px;">
         <span style="color:${c};font-weight:700;">${ok ? '✓' : '✕'}</span><span>${esc(text)}</span></div>`);
  }

  async function resolve(code) {
    return api('GET', '/physical-assets/archive/api/resolve?code=' + encodeURIComponent(code));
  }

  function defaultResult(r) {
    closeModal(MID);
    location.href = r.url;
    return { ok: true, msg: '' };
  }

  async function handle(code, manual) {
    if (!S || S.busy) return;
    const now = Date.now();
    if (!manual && code === S.last && now - S.lastT < 2500) return;
    const sess = S;
    sess.last = code; sess.lastT = now; sess.busy = true;
    try {
      let r;
      try { r = await resolve(code); }
      catch (e) {
        if (S !== sess) return;
        msg(esc(e.message || T('scan.not_found')), 'var(--rose)');
        if (sess.opts.continuous) addResult(false, e.message || code);
        return;
      }
      if (S !== sess) return;  // finestra chiusa nel frattempo
      if (navigator.vibrate) { try { navigator.vibrate(60); } catch (_) {} }
      const fn = sess.opts.onResult || defaultResult;
      const out = (await fn(r)) || { ok: true, msg: '' };
      if (S !== sess) return;
      if (sess.opts.continuous) {
        if (out.msg) addResult(out.ok !== false, out.msg);
        msg(esc(sess.opts.hint || T('scan.hint')));
      } else if (out.ok === false) {
        msg(esc(out.msg || ''), 'var(--rose)');
      } else if (document.getElementById(MID).classList.contains('open')) {
        closeModal(MID);
      }
    } finally {
      sess.busy = false;
    }
  }

  function stop() {
    if (!S) return;
    const sess = S;
    S = null;
    sess.stop = true;
    if (sess.stream) sess.stream.getTracks().forEach(t => t.stop());
    const v = document.getElementById('mfs-video');
    if (v) v.srcObject = null;
    if (typeof sess.opts.onClose === 'function') { try { sess.opts.onClose(); } catch (_) {} }
  }

  async function startCamera() {
    const view = document.getElementById('mfs-view');
    if (!window.isSecureContext || !navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      view.style.display = 'none';
      msg(esc(T('scan.no_camera_https')));
      return;
    }
    const sess = S;
    let stream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: 'environment' }, audio: false });
    } catch (e) {
      view.style.display = 'none';
      msg(esc(T('scan.camera_denied')));
      return;
    }
    if (!S || S !== sess || sess.stop) { stream.getTracks().forEach(t => t.stop()); return; }
    sess.stream = stream;
    view.style.display = '';
    const v = document.getElementById('mfs-video');
    v.srcObject = stream;
    try { await v.play(); } catch (_) {}

    let detect;
    let native = false;
    if ('BarcodeDetector' in window) {
      try {
        const fmts = await window.BarcodeDetector.getSupportedFormats();
        if (fmts.includes('qr_code')) native = true;
      } catch (_) {}
    }
    if (native) {
      const det = new window.BarcodeDetector({ formats: ['qr_code'] });
      detect = async () => { const r = await det.detect(v); return r[0] ? r[0].rawValue : null; };
    } else {
      let jq;
      try { jq = await loadJsQR(); } catch (_) { msg(esc(T('scan.decoder_missing')), 'var(--rose)'); return; }
      const cv = document.createElement('canvas');
      const ctx = cv.getContext('2d', { willReadFrequently: true });
      detect = async () => {
        // riduce il frame: jsQR è lento su 1080p
        const scale = Math.min(1, 720 / Math.max(v.videoWidth, v.videoHeight));
        cv.width = Math.round(v.videoWidth * scale); cv.height = Math.round(v.videoHeight * scale);
        ctx.drawImage(v, 0, 0, cv.width, cv.height);
        const img = ctx.getImageData(0, 0, cv.width, cv.height);
        const r = jq(img.data, img.width, img.height, { inversionAttempts: 'dontInvert' });
        return r ? r.data : null;
      };
    }
    let lastRun = 0;
    const tick = async (t) => {
      if (!S || S !== sess || sess.stop) return;
      if (v.readyState >= 2 && !sess.busy && t - lastRun > 120) {
        lastRun = t;
        let txt = null;
        try { txt = await detect(); } catch (_) {}
        if (txt) await handle(txt, false);
      }
      requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
  }

  function open(opts) {
    opts = opts || {};
    stop();
    const m = ensureModal();
    S = { stop: false, stream: null, opts, last: '', lastT: 0, busy: false };
    m.querySelector('#mfs-title').textContent = opts.title || T('scan.title');
    m.querySelector('#mfs-res').innerHTML = '';
    m.querySelector('#mfs-foot').style.display = opts.continuous ? '' : 'none';
    m.querySelector('#mfs-done').textContent = opts.doneLabel || T('scan.done');
    m.querySelector('#mfs-view').style.display = '';
    msg(esc(opts.hint || T('scan.hint')));
    openModal(MID);
    startCamera();
  }

  window.MfScanner = { open, stop, resolve, addResult };

  // ?scan=1 (es. "Scansiona un altro" dalla pagina di un'etichetta) apre lo scanner
  document.addEventListener('DOMContentLoaded', () => {
    const p = new URLSearchParams(location.search);
    if (p.get('scan') !== '1') return;
    p.delete('scan');
    const qs = p.toString();
    history.replaceState(null, '', location.pathname + (qs ? '?' + qs : '') + location.hash);
    open();
  });
})();
