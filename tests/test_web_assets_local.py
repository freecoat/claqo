"""tests/test_web_assets_local.py — Performance: librerie on-demand e locali (α.172.290).

Verifica la strategia introdotta in v3.5.0-alpha.172.290:
- FullCalendar e vis-timeline sono servite da /static/vendor (non più CDN):
  funzionano anche senza internet e restano cacheabili.
- FullCalendar non è più globale in base.html: /calendar la carica in locale,
  /planning la carica on-demand (renderCalendar).
- vis-timeline non è più caricata in /planning (α.172.312: la timeline è la
  canvas); resta in /static/vendor per il Gantt di /post-monitor.
- planning.html non contiene più il megablocco JS inline: la logica è in
  /static/js/planning_page.js, statico e senza tag Jinja.
"""
import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client_admin(monkeypatch):
    """TestClient autenticato come admin su un DB in-memory isolato.

    Stesso pattern di tests/test_planning_week_view.py e
    tests/test_billable_hours_mode.py: engine :memory: StaticPool agganciato
    sia a database.engine/SessionLocal (middleware auth) sia all'override di
    get_db (endpoint), admin seedato, cookie JWT.
    """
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
            yield c
    finally:
        main_mod.app.dependency_overrides.pop(get_db, None)
        session.close()
        engine.dispose()


VENDOR = "/static/vendor"


def test_vendor_assets_served(client_admin):
    """Le due librerie sono servite in locale dal server."""
    r = client_admin.get(VENDOR + "/fullcalendar-6.1.15.min.js")
    assert r.status_code == 200
    assert len(r.content) > 250_000
    assert "FullCalendar" in r.text

    r = client_admin.get(VENDOR + "/vis-timeline-graph2d-7.7.3.min.js")
    assert r.status_code == 200
    assert len(r.content) > 500_000

    r = client_admin.get(VENDOR + "/vis-timeline-graph2d-7.7.3.min.css")
    assert r.status_code == 200
    assert ".vis-time-axis" in r.text


def test_planning_page_slim_and_no_cdn_heavy(client_admin):
    """/planning non carica più le librerie pesanti nel markup (lazy + locale)."""
    r = client_admin.get("/planning/")
    assert r.status_code == 200
    html = r.text
    # JS di pagina estratto e cacheabile
    assert "planning_page.js" in html
    # niente più CDN né script vis statico nel markup della pagina
    assert "cdn.jsdelivr.net" not in html
    assert "cdnjs.cloudflare.com" not in html
    assert '<script src="/static/vendor/vis-timeline-graph2d' not in html
    # la pagina è tornata snella (era ~552 KB con lo script inline pre-α.172.290)
    assert len(r.content) < 300_000


def test_planning_page_js_is_static_and_lazy(client_admin):
    """Il JS estratto è statico puro e contiene i loader on-demand."""
    r = client_admin.get("/static/js/planning_page.js")
    assert r.status_code == 200
    js = r.text
    assert "mfEnsureScript" in js
    assert "VENDOR_FC_JS" in js
    assert "VENDOR_VIS_JS" not in js  # α.172.312: vis non serve più al planning
    # statico puro: nessun tag Jinja (altrimenti non sarebbe cacheabile)
    assert "{%" not in js and "{{" not in js


def test_calendar_page_uses_local_fullcalendar(client_admin):
    """/calendar usa la copia locale di FullCalendar (non più il CDN)."""
    r = client_admin.get("/calendar")
    assert r.status_code == 200
    assert "/static/vendor/fullcalendar-6.1.15.min.js" in r.text
    assert "cdn.jsdelivr.net/npm/fullcalendar" not in r.text
