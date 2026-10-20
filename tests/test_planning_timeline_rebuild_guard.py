"""tests/test_planning_timeline_rebuild_guard.py — Timeline, guardie α.172.292.

Regressione sul fix "memoria saturata su Firefox" (rebuild storm):
coalescing render, padding di prefetch proporzionale, tetto zoom-out,
handler one-shot a livello modulo (retention closure).

α.172.292: bucket adattivi 7/14/28gg su griglia stabile (lunedì), una sola
barra per cella con gradient progetti, densità valutata anche con filtro data
manuale, heatmap aggregata in "Per progetto", refresh in-place incrementale
senza destroy/ricrea di vis-timeline.

α.172.293: la densità viene valutata anche sul CARICO reale (vista+pad), non
solo sui visibili: una vista mese da 248 assegnazioni visibili caricava 373
booking con pad 10 e su Firefox il working set arrivava a ~4,6 GB prima del GC.

Il file JS è statico: si verifica per stringhe chiave, stesso approccio
di test_web_assets_local.py. Il backend heatmap è verificato per la griglia
bucket stabile.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
JS = ROOT / "app" / "static" / "js" / "planning_page.js"
PLANNING_PY = ROOT / "app" / "routers" / "planning.py"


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


# ── α.172.292 — heatmap multi-mese ─────────────────────────────────────


def test_heatmap_bucket_adattivi_e_griglia_stabile():
    txt = _js_text()
    assert "function tlHeatmapBucketDays" in txt
    assert "if (d <= 45) return 7;" in txt
    assert "if (d <= 120) return 14;" in txt
    assert "return 28;" in txt
    # Backend: griglia ancorata al lunedì 2020-01-06, non a from_date.
    py = PLANNING_PY.read_text(encoding="utf-8")
    assert "origin = datetime(2020, 1, 6)" in py
    assert "idx0 = (s - origin) // bucket_span" in py
    assert "    origin = from_date" not in py


def test_heatmap_una_barra_per_cella_con_gradient():
    txt = _js_text()
    assert "function tlBuildHeatmapItems" in txt
    assert "linear-gradient(90deg" in txt
    # Il vecchio split per progetto creava un item per segmento (id con idx).
    assert "'hm-' + c.resource_id + '-' + c.bucket_start + '-' + idx" not in txt
    assert "_heat: { resource_id:" in txt


def test_filtro_data_manuale_non_bypassa_densita():
    txt = _js_text()
    assert "const _visWin = _tlClampWindow(_tlBaseWin.start, _tlBaseWin.end, _dateBounds);" in txt
    assert "if (_visWin && _estCount > TL_HEATMAP_THRESHOLD)" in txt
    # Il vecchio ramo saltava del tutto il controllo densità.
    assert "const _userSetDate" not in txt
    assert "_heatmapEligible" not in txt
    assert "function _tlDateBoundsFromFilters" in txt
    assert "function _tlClampWindow" in txt


def test_refresh_in_place_senza_destroy():
    txt = _js_text()
    assert "async function tlRefreshInPlace" in txt
    assert "async function _tlRefreshHeatmapInPlace" in txt
    assert "async function _tlRefreshDetailInPlace" in txt
    assert "const ok = await tlRefreshInPlace();" in txt
    assert "if (!ok) renderTimeline(true);" in txt
    # Riferimenti canonici esposti per il refresh incrementale.
    assert "window._tlGroupsDS = groupsDS" in txt
    assert "window._tlItemsArr = items" in txt
    assert "window._tlBookingsArr = bookings" in txt
    assert "window._tlMilestoneGroup = milestoneGroup" in txt


def test_refresh_incrementale_delta():
    txt = _js_text()
    assert "const bucketChanged = window._tlHeatmapBucketDays !== bucketDays;" in txt
    assert "const toRemove = oldHeat.filter" in txt
    assert "const toAdd = newItems.filter" in txt
    assert "if (toRemove.length) ds.remove(toRemove);" in txt
    assert "if (toAdd.length) ds.add(toAdd);" in txt
    assert "ds.update(toUpdate)" in txt
    # Niente clear()+add() dell'intero DataSet nel refresh heatmap.
    assert "window._tlItemsDS.clear();\n  window._tlItemsDS.add([...keep, ...newItems]);" not in txt


def test_progetto_heatmap_e_group_stabili():
    txt = _js_text()
    assert "function tlBuildProjectHeatmap" in txt
    assert "window._tlHeatmapGroups = built.groups" in txt
    assert "window._tlHeatmapGroups = newGroups" in txt
    assert "groups = (window._tlHeatmapGroups || []).slice();" in txt
    assert "const groupIdOf = (label) => 'ph-' + encodeURIComponent(label);" in txt


def test_budget_dettaglio_proporzionale():
    txt = _js_text()
    assert "const budget = Math.min(TL_DETAIL_LOAD_BUDGET, Math.max(250, Math.round(spanDays * 15)));" in txt
    assert "<= budget" in txt


def test_densita_valutata_sul_carico_reale():
    txt = _js_text()
    # Fast-path sulla finestra visibile invariato.
    assert "if (_visWin && _estCount > TL_HEATMAP_THRESHOLD)" in txt
    # Il picker espone il count anche per l'ultimo tier (prima usciva senza).
    assert "const isLast = i === tiers.length - 1;" in txt
    assert "return { start: w.start, end: w.end, pad, count };" in txt
    assert "if (i === tiers.length - 1) return { start: w.start, end: w.end, pad };" not in txt
    # Il render aggrega se il carico reale (vista+pad) supera la soglia.
    assert "picked.count != null && picked.count > TL_HEATMAP_THRESHOLD" in txt
    assert "_heatmapLoaded = await loadHeatmapView(picked.count);" in txt
    assert "const loadHeatmapView = async (densityCount) =>" in txt
    # Il dettaglio resta disponibile sotto soglia (14gg: 91 item).
    assert "if (!_heatmapLoaded) {" in txt


def test_zoom_arma_refresh_per_granularita_e_modo():
    txt = _js_text()
    assert "const bucketNeeded = window._tlHeatmapMode &&" in txt
    assert "const modeCheck = !window._tlHeatmapMode && spanDaysNow > 45;" in txt
    assert "if (nearEdge || bucketNeeded || modeCheck)" in txt


def test_filtro_bordo_non_entra_in_loop():
    txt = _js_text()
    assert "const _canLeft = !_nb.from || visStart.getTime() > _nb.from.getTime();" in txt
    assert "const _canRight = !_nb.to || visEnd.getTime() < _nb.to.getTime();" in txt
    assert "(_canLeft && (visStart.getTime() - marginMs < window._tlLoadedFrom.getTime()))" in txt


def test_heatmap_nasconde_background_e_redraw_guard():
    txt = _js_text()
    assert "const _hideBg = (window._tlGroupBy === 'project') || tlIsLightMode() || window._tlHeatmapMode;" in txt
    # Timeout di redraw: guardia contro istanza distrutta/ricreata nel frattempo.
    assert "if (tlInstance) setTimeout(() => { if (tlInstance) tlInstance.redraw(); }, 200);" in txt
