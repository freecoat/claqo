"""Scanner QR in-app + modalità mobile — porting Frame MAM, fase 4 (v3.5.0-alpha.172.316).

Copre: risoluzione dei codici letti (URL etichetta, token, formato MAM,
nome/volume/barcode/seriale, ID, location per URL/codice/nome; ambiguità,
non trovato, altro tenant), QR/etichetta delle location, pagina
/scan/loc/{id}, pagina di arrivo dell'etichetta con "Sposta qui",
spostamento via scanner, asset statici e barra mobile nel layout.
"""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.models import Role
from app.models.models import (
    Base, Client, PhysicalAsset, PhysicalAssetKind, PhysicalAssetLocationMove, PhysicalLocation,
    Project, Tenant, User, UserRole,
)


@pytest.fixture
def env(monkeypatch, tmp_path):
    import app.database as database
    import app.main as main_mod
    from app.config import settings
    from app.database import get_db
    from app.services.auth import create_access_token

    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False},
                           poolclass=StaticPool, future=True)
    Base.metadata.create_all(engine)
    TS = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(database, "engine", engine)
    monkeypatch.setattr(database, "SessionLocal", TS)
    monkeypatch.setattr(settings, "upload_dir", tmp_path)
    s = TS()
    s.add_all([Tenant(id=1, name="Frame", slug="t1", is_active=True),
               Tenant(id=2, name="Altro", slug="t2", is_active=True)])
    s.flush()
    perms = ["edit_planning_all", "assign_resources", "manage_settings_global"]
    r1 = Role(tenant_id=1, code="sc_admin", name="Admin", permissions=perms, is_system=True, is_active=True)
    rv = Role(tenant_id=1, code="sc_view", name="Viewer", permissions=[], is_system=True, is_active=True)
    r2 = Role(tenant_id=2, code="sc_admin2", name="Admin", permissions=perms, is_system=True, is_active=True)
    s.add_all([r1, rv, r2]); s.flush()
    s.add_all([
        User(tenant_id=1, email="a@t1.it", full_name="Anna Admin", hashed_password="x",
             role=UserRole.admin, role_id=r1.id, is_active=True),
        User(tenant_id=1, email="v@t1.it", full_name="Vera Viewer", hashed_password="x",
             role=UserRole.viewer, role_id=rv.id, is_active=True),
        User(tenant_id=2, email="a@t2.it", full_name="Altro", hashed_password="x",
             role=UserRole.admin, role_id=r2.id, is_active=True),
    ])
    cli = Client(tenant_id=1, name="Produzione Uno")
    s.add(cli); s.flush()
    prj = Project(tenant_id=1, code="ART25", title="Arte", client_id=cli.id)
    s.add(prj); s.flush()
    l1 = PhysicalLocation(tenant_id=1, code="LOC01", name="Front Desk", kind="reception")
    l2 = PhysicalLocation(tenant_id=1, code="LOC02", name="Archivio A", kind="archive")
    l3 = PhysicalLocation(tenant_id=1, code="LOC03", name="Vecchia sala", kind="workroom", is_active=False)
    lx = PhysicalLocation(tenant_id=2, code="LOC01", name="Altrove", kind="archive")
    s.add_all([l1, l2, l3, lx]); s.flush()
    a1 = PhysicalAsset(tenant_id=1, kind=PhysicalAssetKind.raid, label="R00001", volume="ART25_RAW",
                       barcode="BC-77", serial_number="SN123", project_id=prj.id, qr_code_token="tok-a1",
                       location_id=l1.id, archive_status="in_archive", shelf="S3")
    a2 = PhysicalAsset(tenant_id=1, kind=PhysicalAssetKind.lto, label="L00001", volume="DUP",
                       qr_code_token="tok-a2", archive_status="out")
    a3 = PhysicalAsset(tenant_id=1, kind=PhysicalAssetKind.lto, label="L00002", volume="DUP",
                       qr_code_token="tok-a3")
    ax = PhysicalAsset(tenant_id=2, kind=PhysicalAssetKind.raid, label="X00001", volume="ALTRO",
                       qr_code_token="tok-x")
    s.add_all([a1, a2, a3, ax]); s.commit()

    def _override():
        yield s

    main_mod.app.dependency_overrides[get_db] = _override

    def client_for(email, tid):
        tok = create_access_token({"sub": email, "tid": tid})
        return TestClient(main_mod.app, headers={"Cookie": f"access_token={tok}"}, follow_redirects=False)

    admin = client_for("a@t1.it", 1)
    try:
        with admin:
            yield {"c": admin, "client_for": client_for, "s": s, "a1": a1.id, "a2": a2.id, "a3": a3.id,
                   "ax": ax.id, "l1": l1.id, "l2": l2.id, "l3": l3.id, "lx": lx.id, "prj": prj.id}
    finally:
        main_mod.app.dependency_overrides.pop(get_db, None)
        s.close(); engine.dispose()


def _res(env, code, client=None):
    return (client or env["c"]).get("/physical-assets/archive/api/resolve", params={"code": code})


# ── Risoluzione codici ──────────────────────────────────────

@pytest.mark.parametrize("code", [
    "http://192.168.1.10:8000/physical-assets/scan/tok-a1",   # URL dell'etichetta Claqo
    "tok-a1",                                                  # token nudo
    "https://mam.frame.it/#/asset/R00001",                     # etichetta Frame MAM
    "r00001", "art25_raw", "BC-77", "sn123",                   # nome, volume, barcode, seriale
])
def test_resolve_asset(env, code):
    r = _res(env, code)
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["type"] == "asset" and j["id"] == env["a1"] and j["label"] == "R00001"
    assert j["location_name"] == "Front Desk" and j["url"] == f"/physical-assets/{env['a1']}"   # α.361: scheda supporto


def test_resolve_by_id_and_status(env):
    j = _res(env, str(env["a2"])).json()
    assert j["id"] == env["a2"] and j["archive_status"] == "out" and j["location_name"] is None


@pytest.mark.parametrize("code", [
    "/physical-assets/scan/loc/{l2}", "LOC02", "archivio a", "https://mam.frame.it/#/loc/LOC02",
])
def test_resolve_location(env, code):
    j = _res(env, code.format(l2=env["l2"])).json()
    assert j == {"type": "location", "id": env["l2"], "name": "Archivio A", "code": "LOC02",
                 "color": j["color"], "is_active": True, "url": f"/physical-assets/board?loc={env['l2']}"}


def test_resolve_errors(env):
    assert _res(env, "DUP").status_code == 409                 # due supporti con lo stesso volume
    assert "L00001" in _res(env, "DUP").json()["detail"]
    assert _res(env, "NIENTE").status_code == 404
    assert _res(env, "   ").status_code == 400
    assert _res(env, "x" * 600).status_code == 400
    assert _res(env, "/physical-assets/scan/tok-x").status_code == 404      # etichetta di un altro tenant
    assert _res(env, f"/physical-assets/scan/loc/{env['lx']}").status_code == 404
    assert _res(env, "ALTRO").status_code == 404
    assert _res(env, "99999").status_code == 404


def test_resolve_other_tenant_sees_own(env):
    t2 = env["client_for"]("a@t2.it", 2)
    assert _res(env, "/physical-assets/scan/tok-x", client=t2).json()["id"] == env["ax"]
    assert _res(env, "LOC01", client=t2).json()["id"] == env["lx"]
    assert _res(env, "tok-a1", client=t2).status_code == 404


def test_deleted_asset_not_resolved(env):
    from app.services.clock import now_utc
    s = env["s"]
    a = s.get(PhysicalAsset, env["a3"]); a.deleted_at = now_utc(); s.commit()
    assert _res(env, "DUP").json()["id"] == env["a2"]          # resta un solo "DUP"
    assert _res(env, "tok-a3").status_code == 404


# ── QR delle location ───────────────────────────────────────

def test_location_qr_and_label(env):
    c = env["c"]
    for path in (f"/physical-assets/archive/api/locations/{env['l1']}/qr.png",
                 f"/physical-assets/archive/api/locations/{env['l1']}/label.png"):
        r = c.get(path)
        assert r.status_code == 200 and r.headers["content-type"] == "image/png"
        assert r.content[:8] == b"\x89PNG\r\n\x1a\n"
    assert c.get(f"/physical-assets/archive/api/locations/{env['lx']}/qr.png").status_code == 404
    assert c.get(f"/physical-assets/archive/api/locations/{env['l1']}/label.png?width_mm=5").status_code == 400


def test_scan_location_page(env):
    r = env["c"].get(f"/physical-assets/scan/loc/{env['l2']}")
    assert r.status_code == 302 and r.headers["location"] == f"/physical-assets/board?loc={env['l2']}"
    assert env["c"].get(f"/physical-assets/scan/loc/{env['lx']}").status_code == 404
    from app.main import app
    anon = TestClient(app, follow_redirects=False)
    r = anon.get(f"/physical-assets/scan/loc/{env['l2']}")
    assert r.status_code in (302, 303, 307) and "login" in r.headers["location"]


# ── Pagina dell'etichetta + Sposta qui ──────────────────────

def test_scan_page_shows_archive_fields_and_move(env):
    r = env["c"].get("/physical-assets/scan/tok-a1?lite=1")   # α.361: senza lite il QR apre la scheda
    assert r.status_code == 200
    t = r.text
    assert "ART25_RAW" in t and "ART25 — Arte" in t and "Front Desk" in t and "S3" in t
    assert 'id="scan-move-btn"' in t and "Archivio A" in t
    assert "Vecchia sala" not in t                              # location disattivate escluse
    assert f"/physical-assets/{env['a1']}" in t and "/physical-assets/?scan=1" in t


def test_scan_page_no_move_for_viewer_or_out(env):
    v = env["client_for"]("v@t1.it", 1)
    assert 'id="scan-move-btn"' not in v.get("/physical-assets/scan/tok-a1?lite=1").text
    t = env["c"].get("/physical-assets/scan/tok-a2?lite=1").text       # supporto uscito
    assert 'id="scan-move-btn"' not in t and "fuori sede" in t


def test_move_via_scanner(env):
    r = env["c"].post("/physical-assets/archive/api/move",
                      data={"asset_ids": str(env["a1"]), "location_id": str(env["l2"]), "via": "scanner"})
    assert r.status_code == 200 and r.json()["moved"] == 1
    mv = env["s"].query(PhysicalAssetLocationMove).filter_by(physical_asset_id=env["a1"]).one()
    assert mv.via == "scanner" and mv.to_location_id == env["l2"]
    ev = env["c"].get(f"/physical-assets/archive/api/{env['a1']}/history").json()
    assert any("con scanner" in e["detail"] for e in ev if e["kind"] == "location")


# ── Layout / statici ────────────────────────────────────────

def test_layout_has_scanner_and_mobile_nav(env):
    t = env["c"].get("/physical-assets/board").text
    assert "/static/js/qr_scanner.js" in t and 'class="mf-mobnav"' in t and 'id="topbar-scan-btn"' in t
    assert "pbScanMove" in t and "mf_mobile" in t


def test_static_assets_served(env):
    r = env["c"].get("/static/vendor/jsQR.js")
    assert r.status_code == 200 and "jsQR" in r.text[:300]
    r = env["c"].get("/static/js/qr_scanner.js")
    assert r.status_code == 200 and "window.MfScanner" in r.text
