"""tests/test_planning_canvas_view.py — Vista "Timeline (canvas)" (α.172.294).

Due blocchi:
- integrazione pagina: ?view=canvas accettato, markup/asset presenti, la vista
  vis-timeline resta al suo posto (convivenza, non sostituzione);
- endpoint `/planning/api/bookings/compact`: forma del payload colonnare,
  coerenza con `/api/bookings` sugli stessi filtri, flag e lane.
"""
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client_admin(monkeypatch):
    """TestClient admin su DB :memory: isolato (stesso pattern di
    tests/test_planning_week_view.py)."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool
    from app.models.models import Base
    from app.models import User, Role
    import app.database as database
    import app.main as main_mod
    from app.services.auth import create_access_token

    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(engine)
    TestSession = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)

    monkeypatch.setattr(database, "engine", engine)
    monkeypatch.setattr(database, "SessionLocal", TestSession)

    session = TestSession()
    admin_role = Role(
        tenant_id=1, code="admin", name="Admin",
        permissions=["manage_roles"], is_system=True, is_active=True,
    )
    session.add(admin_role)
    session.flush()
    admin = User(
        tenant_id=1, email="admin@test.local", full_name="Admin Test",
        hashed_password="x", role_id=admin_role.id, is_active=True,
    )
    session.add(admin)
    session.commit()

    from app.database import get_db

    def _override_get_db():
        yield session

    main_mod.app.dependency_overrides[get_db] = _override_get_db
    token = create_access_token({"sub": admin.email, "tid": 1})
    try:
        with TestClient(main_mod.app, headers={"Cookie": f"access_token={token}"}) as c:
            c._session = session
            yield c
    finally:
        main_mod.app.dependency_overrides.pop(get_db, None)
        session.close()
        engine.dispose()


# ── Integrazione pagina ────────────────────────────────────────────────

def test_canvas_view_renders(client_admin):
    r = client_admin.get("/planning/?view=canvas")
    assert r.status_code == 200
    html = r.text
    assert 'data-view="canvas"' in html
    assert 'id="view-canvas"' in html
    assert 'id="pc-host"' in html
    assert "pcNav(-1)" in html
    assert "planning_canvas.js" in html
    assert "planning_canvas.css" in html


def test_canvas_view_is_active_view(client_admin):
    r = client_admin.get("/planning/?view=canvas")
    assert 'const ACTIVE_VIEW = "canvas"' in r.text


def test_vis_timeline_view_removed(client_admin):
    """α.172.311 — la vista vis-timeline è stata rimossa: la canvas è l'unica
    timeline risorse. I vecchi link `view=timeline` atterrano sulla canvas."""
    r = client_admin.get("/planning/?view=timeline")
    assert r.status_code == 200
    assert 'id="view-timeline"' not in r.text
    assert 'data-view="timeline"' not in r.text
    assert "vis-timeline-graph2d" not in r.text
    assert 'const ACTIVE_VIEW = "canvas"' in r.text
    # Legenda e pannello look restano disponibili nella canvas.
    assert 'id="tl-legend-pop"' in r.text
    assert 'id="tl-prefs-pop"' in r.text


def test_canvas_assets_served(client_admin):
    for path, needle in (
        ("/static/js/planning_canvas.js", "function pcRender"),
        ("/static/css/planning_canvas.css", "#pc-host"),
    ):
        r = client_admin.get(path)
        assert r.status_code == 200, path
        assert needle in r.text, path


def test_canvas_js_has_no_jinja(client_admin):
    """Il file è statico e cacheabile: nessun placeholder di template."""
    src = (
        client_admin.get("/static/js/planning_canvas.js").text
    )
    assert "{{" not in src and "{%" not in src


def test_canvas_registers_planning_view_adapter(client_admin):
    """α.172.295 — fase 0 del piano: la canvas implementa il contratto
    PlanningView, così bulk/undo/copia-incolla/menu sono codice condiviso."""
    src = client_admin.get("/static/js/planning_canvas.js").text
    assert "PlanningView.register(" in src
    for method in ("getSelection", "setSelection", "refresh", "bookingIdsOf",
                   "assignmentsOfBookings", "snapshot", "getFullBookings",
                   "getFullBookingsOf", "isBlockedHard", "snapMinutes", "hostEl"):
        assert method in src, method
    # i record pieni arrivano dal filtro booking_id, non da una cache vis
    assert "/planning/api/bookings?booking_id=" in src


def test_shared_timeline_code_goes_through_adapter(client_admin):
    """Il codice condiviso non deve più leggere la selezione da vis."""
    src = client_admin.get("/static/js/planning_page.js").text
    assert "window.PlanningView = {" in src
    for fn in ("function tlOpenBulkModal()", "async function tlBulkDeleteSelection()",
               "function tlOnSelectionChange()"):
        body = src.split(fn, 1)[1].split("\n}\n", 1)[0]
        assert "_tlInstance.getSelection" not in body, fn
        assert "PlanningView.active()" in body, fn
    # la tastiera è attiva su qualunque vista registrata, non solo 'timeline'
    assert "view.dataset.view !== 'timeline'" not in src


def test_canvas_toolbar_has_selection_controls(client_admin):
    r = client_admin.get("/planning/?view=canvas")
    assert r.status_code == 200
    for el_id in ("pc-undo-btn", "pc-redo-btn", "pc-area-btn", "pc-bulk-btn",
                  "pc-bulk-delete-btn"):
        assert f'id="{el_id}"' in r.text, el_id


def test_canvas_i18n_keys_in_all_languages(client_admin):
    src = client_admin.get("/static/js/i18n.js").text
    for key in ("plan.canvas.area", "plan.canvas.legend_select", "plan.canvas.legend_copy"):
        line = next(l for l in src.splitlines() if f"'{key}'" in l)
        for lang in ("it:", "en:", "fr:", "de:", "es:"):
            assert lang in line, (key, lang)


def test_canvas_reads_shared_look_prefs(client_admin):
    """α.172.296 — il look della canvas viene dalle stesse preferenze della
    vista vis (⚙ Look timeline + stile label risorse), non da una copia."""
    src = client_admin.get("/static/js/planning_canvas.js").text
    assert "tlPrefsLoad()" in src
    assert "mf_tl_res_label_style" in src
    for pref in ("p.bg", "p.text_color", "p.font_family", "p.font", "p.accent",
                 "p.anim", "p.today_glow", "p.weekend_bg"):
        assert pref in src, pref
    for preset in ("'text'", "'solid'", "'outline'", "'plain'"):
        assert preset in src, preset
    # righe raggruppate per reparto e ordine 🔀 condiviso
    assert "_tlApplyResourceOrder" in src
    assert "hdr: true" in src


def test_shared_look_changes_repaint_canvas(client_admin):
    src = client_admin.get("/static/js/planning_page.js").text
    for fn in ("function tlPrefsApply(p)", "function tlSetResourceLabelStyle(preset)"):
        body = src.split(fn, 1)[1].split("\n}\n", 1)[0]
        assert "pcLookChanged()" in body, fn
    for fn in ("function tlPrefsToggle(ev)", "function tlLegendToggle(ev)"):
        body = src.split(fn, 1)[1].split("\n}\n", 1)[0]
        assert "_tlAnchorPopover(pop, ev)" in body, fn


def test_canvas_toolbar_has_look_controls(client_admin):
    html = client_admin.get("/planning/?view=canvas").text
    toolbar = html.split('id="view-canvas"', 1)[1].split('id="pc-host"', 1)[0]
    assert 'id="pc-res-label-style"' in toolbar
    assert 'tlPrefsToggle(event)' in toolbar
    assert 'tlLegendToggle(event)' in toolbar
    src = client_admin.get("/static/js/i18n.js").text
    for key in ("plan.canvas.label_auto", "plan.canvas.label_text", "plan.canvas.label_solid",
                "plan.canvas.label_outline", "plan.canvas.label_plain", "plan.canvas.label_title",
                "plan.canvas.look_title", "plan.canvas.legend_title"):
        line = next(l for l in src.splitlines() if f"'{key}'" in l)
        for lang in ("it:", "en:", "fr:", "de:", "es:"):
            assert lang in line, (key, lang)


def test_canvas_repaints_on_app_theme_change(client_admin):
    """α.172.297 — regressione segnalata da Matteo: cambiando tema/font
    dell'app la canvas restava coi vecchi colori fino al reload."""
    src = client_admin.get("/static/js/planning_canvas.js").text
    assert "new MutationObserver(() => pcLookChanged())" in src
    assert "attributeFilter: ['class', 'style']" in src
    assert "window.addEventListener('storage'" in src


def test_canvas_resize_handles(client_admin):
    """α.172.297 — fase 5: resize dal bordo, stesse guardie dello
    spostamento, undo condiviso, Esc annulla."""
    src = client_admin.get("/static/js/planning_canvas.js").text
    assert "mode: 'resize'" in src
    assert "function _pcEdgeAt(" in src
    body = src.split("async function _pcCommitResize(d)", 1)[1].split("\n}\n", 1)[0]
    assert "_pcIsBlockedHard(" in body
    assert "/planning/api/booking-assignments/" in body
    assert "type: 'update_assignment'" in body
    assert "function _pcOverlaps(" in src
    assert "ev.key !== 'Escape' || !st.drag" in src
    i18n = client_admin.get("/static/js/i18n.js").text
    line = next(l for l in i18n.splitlines() if "'plan.canvas.legend_resize'" in l)
    for lang in ("it:", "en:", "fr:", "de:", "es:"):
        assert lang in line, lang


def test_canvas_backgrounds_and_milestones(client_admin):
    """α.172.298 — fase 6: ferie/malattia/altro e timbrature dipinte sotto le
    barre, riga ⭐ Milestones con lo stesso endpoint e modal della vista vis."""
    src = client_admin.get("/static/js/planning_canvas.js").text
    # stessi endpoint di vis
    assert "/hr/api/punches?" in src
    assert "/projects/api/milestones-all?from_date=" in src
    # timbrature solo con la preferenza ⚙, e refetch quando cambia
    assert "show_punches !== false" in src
    body = src.split("function pcLookChanged()", 1)[1].split("\n}\n", 1)[0]
    assert "_pcPunchesPref()" in body
    for kind in ("vacation:", "sick:", "other:"):
        assert kind in src.split("const PC_UNAV_STYLE", 1)[1].split("};", 1)[0], kind
    # blocco hard solo ferie/malattia approvate (come _blocking_hard di vis)
    assert "u.kind !== 'vacation' && u.kind !== 'sick'" in src
    # milestone: modal esistenti
    for fn in ("tlMilestoneEdit(", "tlMilestoneNewFromPicker("):
        assert fn in src, fn
    html = client_admin.get("/planning/?view=canvas").text
    assert 'id="pc-show-ms"' in html
    page = client_admin.get("/static/js/planning_page.js").text
    save = page.split("async function msModalSave()", 1)[1].split("\n}\n", 1)[0]
    assert "PlanningView.refresh()" in save
    i18n = client_admin.get("/static/js/i18n.js").text
    for key in ("plan.canvas.milestones", "plan.canvas.milestones_title"):
        line = next(l for l in i18n.splitlines() if f"'{key}'" in l)
        for lang in ("it:", "en:", "fr:", "de:", "es:"):
            assert lang in line, (key, lang)


def test_lavorazione_filter_categories(client_admin):
    """α.172.299 — "Tipo lavorazione": prima match per sottostringa del valore
    dell'<option> (14% delle assegnazioni reali fuori da ogni categoria). Ora
    termini per categoria, a inizio parola, e la voce "altro"."""
    src = client_admin.get("/static/js/planning_page.js").text
    terms = src.split("const TL_LAVORAZIONE_TERMS = {", 1)[1].split("};", 1)[0]
    for t in ("'qc'", "'dnx'", "'h264'", "'imf'", "'download'", "'kdm'"):
        assert t in terms, t
    assert "selected.includes('altro')" in src
    html = client_admin.get("/planning/?view=canvas").text
    assert '<option value="altro"' in html


def test_canvas_applies_sidebar_filters(client_admin):
    """α.172.299 — la canvas applica "Tipo lavorazione" e, soprattutto,
    riscarica quando cambiano i filtri (prima ridisegnava i dati vecchi)."""
    src = client_admin.get("/static/js/planning_canvas.js").text
    assert "tlLavorazioneMatches(" in src
    assert "function _pcFilterSig()" in src
    assert "sig === st.filterSig" in src


def test_canvas_project_grouping(client_admin):
    """α.172.299 — fase 7: vista "Per progetto" sulla canvas, stessa
    preferenza della vista vis."""
    src = client_admin.get("/static/js/planning_canvas.js").text
    assert "function pcSetGroupBy(" in src
    assert "mf_tl_groupby" in src
    assert "function _pcProjectRows()" in src
    assert "st.byJob" in src
    html = client_admin.get("/planning/?view=canvas").text
    toolbar = html.split('id="view-canvas"', 1)[1].split('id="pc-host"', 1)[0]
    assert 'id="pc-groupby"' in toolbar
    i18n = client_admin.get("/static/js/i18n.js").text
    for key in ("plan.canvas.by_resource", "plan.canvas.by_project", "plan.lav.other"):
        line = next(l for l in i18n.splitlines() if f"'{key}'" in l)
        for lang in ("it:", "en:", "fr:", "de:", "es:"):
            assert lang in line, (key, lang)


def test_compact_label_is_first_notes_line(client_admin):
    """Senza JCL l'etichetta è la prima riga delle note (come vis): il resto è
    testo libero che rompeva filtro e colori per lavorazione."""
    s = client_admin._session
    start = datetime(2026, 12, 7, 9, 0)
    b = _seed_booking(s, start=start, end=start + timedelta(hours=2), resources=(1,))
    b.notes = "QC\nmail del cliente: rivedere il rullo 3"
    s.commit()
    d = client_admin.get(
        "/planning/api/bookings/compact"
        "?from_date=2026-12-01T00:00:00&to_date=2026-12-31T23:59:59"
    ).json()
    meta = d["bk"][str(b.id)]
    assert meta["l"] == "QC"
    assert "ji" in meta


def test_canvas_contour_controls(client_admin):
    """α.172.301 — fase 8: vai a data, ⛶ finestra dedicata, ? scorciatoie,
    click sul nome = dettaglio risorsa/job, contatore risorse filtrate."""
    html = client_admin.get("/planning/?view=canvas").text
    toolbar = html.split('id="view-canvas"', 1)[1].split('id="pc-host"', 1)[0]
    for needle in ('id="pc-goto-date"', "pcGoTo()", "pcShortcutsToggle(event)", "pcOpenStandalone()"):
        assert needle in toolbar, needle
    src = client_admin.get("/static/js/planning_canvas.js").text
    assert "/planning/full?view=canvas" in src
    assert "tlShowResourceDetail(row.id)" in src
    assert "showJobDetail(row.ji)" in src
    assert "risorse (filtrate)" in src
    i18n = client_admin.get("/static/js/i18n.js").text
    keys = ["plan.canvas.goto", "plan.canvas.window", "plan.canvas.window_title",
            "plan.canvas.shortcuts_title"]
    keys += [k for _, k, _ in __import__("re").findall(r"\['([^']*)', '(plan\.canvas\.sc\.[a-z_]+)', '([^']*)'\]", src)]
    assert len(keys) > 10
    for key in keys:
        line = next(l for l in i18n.splitlines() if f"'{key}'" in l)
        for lang in ("it:", "en:", "fr:", "de:", "es:"):
            assert lang in line, (key, lang)


def test_full_screen_window_opens_canvas(client_admin):
    r = client_admin.get("/planning/full?view=canvas")
    assert r.status_code == 200
    assert 'const ACTIVE_VIEW = "canvas"' in r.text
    assert 'class="no-chrome"' in r.text
    # dentro la finestra il bottone ⛶ non serve
    toolbar = r.text.split('id="view-canvas"', 1)[1].split('id="pc-host"', 1)[0]
    assert "pcOpenStandalone()" not in toolbar
    # α.172.311 — vis rimossa: la finestra apre sempre la canvas
    for q in ("", "?view=jobs", "?view=timeline"):
        r2 = client_admin.get("/planning/full" + q)
        assert 'const ACTIVE_VIEW = "canvas"' in r2.text, q


def test_canvas_js_reports_fetch_failures(client_admin):
    """Regressione α.172.294: con il fetch in errore la vista restava muta —
    niente barre E niente righe, indistinguibile da "non c'è lavoro". Ora
    disegna comunque le righe e mostra il motivo, col caso 404 (processo
    server più vecchio del codice su disco) chiamato per nome."""
    src = client_admin.get("/static/js/planning_canvas.js").text
    assert "_pcPaintNotice" in src
    assert "bookings/compact non trovato" in src
    assert "Nessun booking in questo periodo" in src
    # nel ramo di errore si passa comunque da _pcIngest: righe dal seed
    catch_block = src.split("} catch (e) {", 1)[1].split("return;", 1)[0]
    assert "_pcIngest(" in catch_block
    assert "st.loadedFrom = st.loadedTo = null" in catch_block


# ── Endpoint compatto ──────────────────────────────────────────────────

def _seed_booking(session, *, start, end, resources=(1,), state=None, tenant=1):
    from app.models import models as m

    res_ids = []
    for rid in resources:
        r = session.get(m.Resource, rid)
        if not r:
            r = m.Resource(id=rid, tenant_id=tenant, name=f"Risorsa {rid}",
                           type=m.ResourceType.person, is_active=True)
            session.add(r)
            session.flush()
        res_ids.append(r.id)

    b = m.Booking(
        tenant_id=tenant, kind=m.BookingKind.project,
        start_datetime=start, end_datetime=end,
    )
    if state is not None:
        b.state = state
    session.add(b)
    session.flush()
    for rid in res_ids:
        session.add(m.BookingAssignment(
            booking_id=b.id, resource_id=rid,
            start_datetime=start, end_datetime=end,
        ))
    session.commit()
    return b


def test_compact_payload_shape(client_admin):
    s = client_admin._session
    start = datetime(2026, 7, 6, 9, 0)
    _seed_booking(s, start=start, end=start + timedelta(hours=4), resources=(1,))

    r = client_admin.get(
        "/planning/api/bookings/compact"
        "?from_date=2026-07-01T00:00:00&to_date=2026-07-31T23:59:59"
    )
    assert r.status_code == 200
    d = r.json()
    assert set(d) == {"t0", "step", "states", "count", "b", "bk"}
    assert d["count"] == 1
    row = d["b"][0]
    assert len(row) == 7                      # aid,bid,rid,s,e,stato,flags
    assert row[2] == 1                        # resource_id
    # s/e sono unità da t0, non epoch: 4 ore = 240 minuti
    assert row[4] - row[3] == 240
    assert d["states"][row[5]] in {
        "tentative", "confirmed", "in_progress", "done", "not_done",
    }
    assert str(row[1]) in {str(k) for k in d["bk"]}
    # α.172.296 — titolo job per il testo della barra (None se senza job)
    assert "t" in d["bk"][str(row[1])]


def test_compact_matches_full_endpoint_count(client_admin):
    """Stessa finestra, stessi filtri → stesso numero di assegnazioni.
    I due endpoint condividono `_apply_booking_filters` proprio per questo."""
    s = client_admin._session
    start = datetime(2026, 8, 3, 10, 0)
    _seed_booking(s, start=start, end=start + timedelta(hours=2), resources=(1, 2))
    _seed_booking(s, start=start + timedelta(days=40),
                  end=start + timedelta(days=40, hours=2), resources=(1,))

    qs = "from_date=2026-08-01T00:00:00&to_date=2026-08-31T23:59:59"
    full = client_admin.get(f"/planning/api/bookings?{qs}").json()
    comp = client_admin.get(f"/planning/api/bookings/compact?{qs}").json()
    assert comp["count"] == len(full) == 2
    assert {row[0] for row in comp["b"]} == {it["assignment_id"] for it in full}


def test_compact_respects_resource_filter(client_admin):
    s = client_admin._session
    start = datetime(2026, 9, 7, 9, 0)
    _seed_booking(s, start=start, end=start + timedelta(hours=1), resources=(1, 2))

    qs = "from_date=2026-09-01T00:00:00&to_date=2026-09-30T23:59:59"
    d = client_admin.get(f"/planning/api/bookings/compact?{qs}&resource_id=2").json()
    assert d["count"] == 1
    assert d["b"][0][2] == 2


def test_compact_empty_window_is_valid_payload(client_admin):
    d = client_admin.get(
        "/planning/api/bookings/compact"
        "?from_date=2030-01-01T00:00:00&to_date=2030-01-31T23:59:59"
    ).json()
    assert d["count"] == 0
    assert d["b"] == []
    assert d["bk"] == {}
    assert isinstance(d["t0"], int)


def test_compact_group_size_counts_all_resources(client_admin):
    s = client_admin._session
    start = datetime(2026, 10, 5, 9, 0)
    b = _seed_booking(s, start=start, end=start + timedelta(hours=3), resources=(1, 2, 3))
    d = client_admin.get(
        "/planning/api/bookings/compact"
        "?from_date=2026-10-01T00:00:00&to_date=2026-10-31T23:59:59"
    ).json()
    assert d["count"] == 3
    assert d["bk"][str(b.id)]["n"] == 3


def test_compact_payload_is_much_smaller_than_full(client_admin):
    """Il senso dell'endpoint: stessa informazione utile al disegno, una
    frazione dei byte. Soglia prudente (3×) per non legare il test a un
    rapporto esatto; in misura reale è ~12×."""
    s = client_admin._session
    base = datetime(2026, 11, 2, 9, 0)
    for i in range(30):
        _seed_booking(s, start=base + timedelta(days=i % 20, hours=i % 6),
                      end=base + timedelta(days=i % 20, hours=(i % 6) + 2),
                      resources=(1 + (i % 3),))
    qs = "from_date=2026-11-01T00:00:00&to_date=2026-11-30T23:59:59"
    full = client_admin.get(f"/planning/api/bookings?{qs}")
    comp = client_admin.get(f"/planning/api/bookings/compact?{qs}")
    assert len(comp.content) * 3 < len(full.content)
