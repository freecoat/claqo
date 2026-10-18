"""tests/test_planning_timeline_rebuild_guard.py — Timeline, guardie α.172.291.

Regressione sul fix "memoria saturata su Firefox" (rebuild storm):
coalescing render, padding di prefetch proporzionale, tetto zoom-out,
handler one-shot a livello modulo (retention closure).

Il file JS è statico: si verifica per stringhe chiave, stesso approccio
di test_web_assets_local.py.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
JS = ROOT / "app" / "static" / "js" / "planning_page.js"


def _js_text() -> str:
    return JS.read_text(encoding="utf-8")


def test_render_coalescing_presente():
    txt = _js_text()
    assert "_tlPendingRerender" in txt, "manca lo stato di coalescing del render"
    assert "_tlRendering" in txt, "manca il flag di render in corso"
    # Vecchia coda illimitata: nessuna dichiarazione/uso residuo.
    assert "_tlRenderQueue = Promise" not in txt, "vecchia coda ancora dichiarata"
    assert "_tlRenderQueue.then" not in txt, "vecchio incatenamento ancora presente"
    # Solo 1 richiesta in coda può esistere oltre al render in corso.
    assert "(_tlPendingRerender = { preserve: false, resolvers: [] })" in txt


def test_padding_proporzionale():
    txt = _js_text()
    assert "TL_DETAIL_LOAD_BUDGET = 600" in txt, "manca il budget di dettaglio"
    assert "_padWide" in txt and "_padTiers" in txt, "manca il pad proporzionale"
    assert "for (const pad of [45, 10, 3])" not in txt, "tier fissi ancora presenti"
    # Il pad è ~75% della vista con floor storico 45gg e tetto 60gg.
    assert "Math.round(_spanDays * 0.75)" in txt
    assert "Math.min(60, Math.max(45" in txt


def test_tetto_zoom_out():
    txt = _js_text()
    assert "zoomMax: 180 * 86400000" in txt, "manca il tetto di zoom-out (6 mesi)"


def test_handler_oneshot_a_livello_modulo():
    txt = _js_text()
    assert "function _tlHostTrackMouse" in txt
    assert "function _tlTooltipHoverMove" in txt
    assert "host.addEventListener('mousemove', _tlHostTrackMouse)" in txt
    assert "_tlHostEl.addEventListener('mousemove', _tlTooltipHoverMove)" in txt
    assert "_tlHostEl.addEventListener('mouseleave', tlTooltipHide)" in txt
    # Le vecchie arrow inline (retention dello scope) non devono esistere.
    assert "host.addEventListener('mousemove', e => {" not in txt
