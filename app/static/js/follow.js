/* v3.5.0-alpha.172.317 — pulsante "☆ Segui" (porting Frame MAM, fase 5).
 *
 * MfFollow.mount(el, type, id): trasforma `el` (un <button>) nel pulsante
 * Segui / Segui già per una produzione (client), un progetto o un supporto
 * (asset). Chi segue riceve ingressi, uscite, bolle firmate, "da
 * riconsegnare" e spostamenti di quell'elemento (preferenze in /notifications/).
 */
(function () {
  const T = k => (typeof mfT === 'function' ? mfT(k) : k);

  function paint(el, on) {
    el.dataset.following = on ? '1' : '0';
    el.classList.toggle('btn-primary', on);
    el.classList.toggle('btn-secondary', !on);
    el.textContent = (on ? '★ ' : '☆ ') + T(on ? 'follow.on' : 'follow.off');
    el.title = T('follow.hint');
  }

  async function mount(el, type, id) {
    if (!el || !id) return;
    el.disabled = true;
    el.dataset.followType = type;
    el.dataset.followId = String(id);
    try {
      const r = await api('GET', `/notifications/api/follow?type=${encodeURIComponent(type)}&id=${Number(id)}`);
      paint(el, !!r.following);
    } catch (_) { paint(el, false); }
    el.disabled = false;
    el.onclick = async (e) => {
      e.preventDefault();
      e.stopPropagation();
      const next = el.dataset.following !== '1';
      const fd = new FormData();
      fd.append('type', type); fd.append('id', String(id)); fd.append('on', next ? 'true' : 'false');
      el.disabled = true;
      try {
        const r = await api('POST', '/notifications/api/follow', fd);
        paint(el, !!r.following);
        toast(T(r.following ? 'follow.toast_on' : 'follow.toast_off'), 'success');
      } catch (err) { toast(err.message, 'error'); }
      el.disabled = false;
    };
  }

  window.MfFollow = { mount };
})();
