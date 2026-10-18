"""tests/test_planning_week_view.py — Vista "Settimana" (prototipo, α.172.289).

Verifica l'integrazione della nuova vista week in /planning:
- GET /planning/?view=week → 200, markup della vista presente (tab, container,
  toolbar), script/CSS dedicati referenziati.
- File statici planning_week.js / planning_week.css serviti (200).
- View sconosciuta → fallback a "jobs" (comportamento pre-esistente).
"""
import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client_admin(monkeypatch):
    """TestClient autenticato come admin su un DB in-memory isolato.

    Stesso pattern di tests/test_billable_hours_mode.py: engine :memory:
    StaticPool agganciato sia a database.engine/SessionLocal (middleware auth)
    sia all'override di get_db (endpoint), admin seedato, cookie JWT.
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


def test_week_view_renders(client_admin):
    """La vista week è nel markup e il tab la punta."""
    r = client_admin.get("/planning/?view=week")
    assert r.status_code == 200
    html = r.text
    assert 'data-view="week"' in html                  # tab bar
    assert 'id="view-week"' in html                    # container vista
    assert 'pwNav(-7)' in html                         # toolbar
    assert 'planning_week.js' in html                  # script dedicato
    assert 'planning_week.css' in html                 # css dedicato


def test_week_static_assets_served(client_admin):
    """JS/CSS della vista sono serviti come statici."""
    for path, needle in (
        ("/static/js/planning_week.js", "pwRender"),
        ("/static/css/planning_week.css", ".pw-grid"),
    ):
        r = client_admin.get(path)
        assert r.status_code == 200, path
        assert needle in r.text, path


def test_invalid_view_falls_back_to_jobs(client_admin):
    """View non valida → fallback 'jobs' (regressione guard VALID_VIEWS)."""
    r = client_admin.get("/planning/?view=bogus")
    assert r.status_code == 200
    assert 'const ACTIVE_VIEW = "jobs"' in r.text


def test_week_view_is_active_view(client_admin):
    """?view=week viene accettato dal server (VALID_VIEWS) come active_view."""
    r = client_admin.get("/planning/?view=week")
    assert r.status_code == 200
    assert 'const ACTIVE_VIEW = "week"' in r.text
