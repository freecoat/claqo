"""Archivio supporti — porting Frame MAM, fase 1 (v3.5.0-alpha.172.313).

Copre: location interne (CRUD + soft delete), campi d'archivio del supporto,
"Sposta" singolo/multiplo con storico, riassegnazione progetto con motivo,
storico unificato, foto, effetti dei DDT su stato e location, board,
isolamento tenant.
"""
import io

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.models import Role
from app.models.models import (
    Base, Client, PhysicalAsset, PhysicalAssetKind, PhysicalAssetLocationMove,
    PhysicalAssetProjectChange, PhysicalLocation, Project, Tenant, User, UserRole,
)

# PNG 1x1 valido
PNG_1PX = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082"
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
    TestSession = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(database, "engine", engine)
    monkeypatch.setattr(database, "SessionLocal", TestSession)
    monkeypatch.setattr(settings, "upload_dir", tmp_path)
    s = TestSession()

    s.add_all([Tenant(id=1, name="T1", slug="t1", is_active=True),
               Tenant(id=2, name="T2", slug="t2", is_active=True)])
    s.flush()
    perms = ["edit_planning_all", "assign_resources", "manage_settings_global"]
    r1 = Role(tenant_id=1, code="admin", name="Admin", permissions=perms, is_system=True, is_active=True)
    r2 = Role(tenant_id=2, code="admin_t2", name="Admin", permissions=perms, is_system=True, is_active=True)
    rv = Role(tenant_id=1, code="viewer", name="Viewer", permissions=[], is_system=True, is_active=True)
    rop = Role(tenant_id=1, code="op", name="Op", permissions=["assign_resources"], is_system=True, is_active=True)
    s.add_all([r1, r2, rv, rop]); s.flush()
    s.add(User(tenant_id=1, email="o@t1.it", full_name="Oscar Op", hashed_password="x",
               role=UserRole.viewer, role_id=rop.id, is_active=True))
    s.add_all([
        User(tenant_id=1, email="a@t1.it", full_name="Anna Admin", hashed_password="x",
             role=UserRole.admin, role_id=r1.id, is_active=True),
        User(tenant_id=1, email="v@t1.it", full_name="Vera Viewer", hashed_password="x",
             role=UserRole.viewer, role_id=rv.id, is_active=True),
        User(tenant_id=2, email="a@t2.it", full_name="Altro Tenant", hashed_password="x",
             role=UserRole.admin, role_id=r2.id, is_active=True),
    ])
    cli = Client(tenant_id=1, name="Produzione Uno")
    s.add(cli); s.flush()
    p1 = Project(tenant_id=1, code="ART25", title="Arte", client_id=cli.id)
    p2 = Project(tenant_id=1, code="DOVE26", title="Dove", client_id=cli.id)
    s.add_all([p1, p2]); s.flush()
    a1 = PhysicalAsset(tenant_id=1, kind=PhysicalAssetKind.raid, label="R00001",
                       volume="ART25_RAW_01", project_id=p1.id, qr_code_token="tok1",
                       archive_status="in_archive")
    a2 = PhysicalAsset(tenant_id=1, kind=PhysicalAssetKind.lto, label="L00001",
                       volume="ART25_LTO_01", project_id=p1.id, qr_code_token="tok2",
                       archive_status="in_archive")
    s.add_all([a1, a2]); s.commit()

    def _override():
        yield s

    main_mod.app.dependency_overrides[get_db] = _override

    def client_for(email, tid):
        tok = create_access_token({"sub": email, "tid": tid})
        return TestClient(main_mod.app, headers={"Cookie": f"access_token={tok}"}, follow_redirects=False)

    admin = client_for("a@t1.it", 1)
    try:
        with admin:
            yield {"admin": admin, "client_for": client_for, "s": s,
                   "p1": p1.id, "p2": p2.id, "a1": a1.id, "a2": a2.id}
    finally:
        main_mod.app.dependency_overrides.pop(get_db, None)
        s.close()
        engine.dispose()


def _loc(c, name, kind="archive", color="#7c3aed"):
    r = c.post("/physical-assets/archive/api/locations", data={"name": name, "kind": kind, "color": color})
    assert r.status_code == 200, r.text
    return r.json()


# ── Location ────────────────────────────────────────────────

def test_location_crud_and_codes(env):
    c = env["admin"]
    l1 = _loc(c, "Archivio 3° piano")
    l2 = _loc(c, "Front Desk", kind="reception", color="#d97706")
    assert (l1["code"], l2["code"]) == ("LOC01", "LOC02")
    assert l2["sort_order"] > l1["sort_order"]
    # nome duplicato (case-insensitive)
    assert c.post("/physical-assets/archive/api/locations", data={"name": "front desk"}).status_code == 409
    # tipo e colore validati
    assert c.post("/physical-assets/archive/api/locations", data={"name": "X", "kind": "garage"}).status_code == 400
    bad = c.post("/physical-assets/archive/api/locations", data={"name": "Y", "color": "red;}"}).json()
    assert bad["color"] == "#2563eb"
    r = c.put(f"/physical-assets/archive/api/locations/{l1['id']}", data={"name": "Archivio 3"})
    assert r.json()["name"] == "Archivio 3" and r.json()["code"] == "LOC01"
    # soft delete: sparisce dall'elenco attivo, resta con include_inactive
    assert c.delete(f"/physical-assets/archive/api/locations/{l2['id']}").status_code == 200
    names = [l["name"] for l in c.get("/physical-assets/archive/api/locations").json()]
    assert "Front Desk" not in names
    allnames = [l["name"] for l in c.get("/physical-assets/archive/api/locations?include_inactive=true").json()]
    assert "Front Desk" in allnames


def test_location_requires_settings_permission(env):
    viewer = env["client_for"]("v@t1.it", 1)
    with viewer:
        assert viewer.post("/physical-assets/archive/api/locations", data={"name": "Z"}).status_code == 403
        assert viewer.post("/physical-assets/archive/api/move",
                           data={"asset_ids": str(env["a1"])}).status_code == 403
    # operatore: sposta i supporti ma non gestisce le location (prima passava:
    # "edit_settings" non esiste e il controllo ripiegava su assign_resources)
    op = env["client_for"]("o@t1.it", 1)
    with op:
        assert op.post("/physical-assets/archive/api/locations", data={"name": "Z"}).status_code == 403
        assert op.post("/physical-assets/archive/api/move",
                       data={"asset_ids": str(env["a1"])}).status_code == 200
        assert op.put("/physical-assets/api/numbering/config", data={"config": "{}"}).status_code == 403


# ── Campi d'archivio ────────────────────────────────────────

def test_create_and_update_archive_fields(env):
    c = env["admin"]
    loc = _loc(c, "CED", kind="technical")
    r = c.post("/physical-assets/api", data={
        "kind": "ssd", "label": "S00001", "location_id": loc["id"], "archive_status": "in_use",
        "volume": "DOVE_SSD", "library": "A", "shelf": "A12", "box": "3", "master": "R00001",
        "color": "nero", "deposited_by": "Mario", "deposited_at": "2026-01-15",
        "custodian_name": "Luca", "project_id": env["p2"],
    })
    assert r.status_code == 200, r.text
    a = r.json()
    assert a["kind"] == "ssd" and a["archive_status"] == "in_use"
    assert (a["location_name"], a["location_color"]) == ("CED", "#7c3aed") or a["location_name"] == "CED"
    assert a["shelf"] == "A12" and a["deposited_at"] == "2026-01-15"
    assert a["project_code"] == "DOVE26" and a["client_name"] == "Produzione Uno"
    # la prima posizione entra nello storico
    s = env["s"]
    assert s.query(PhysicalAssetLocationMove).filter_by(physical_asset_id=a["id"]).count() == 1
    # update parziale: solo shelf; il resto invariato
    u = c.put(f"/physical-assets/api/{a['id']}", data={"shelf": "B01"}).json()
    assert u["shelf"] == "B01" and u["volume"] == "DOVE_SSD" and u["archive_status"] == "in_use"
    # stato non valido
    assert c.put(f"/physical-assets/api/{a['id']}", data={"archive_status": "perso"}).status_code == 400
    # un campo vuoto non svuota (FastAPI → None = "non inviato")…
    u = c.put(f"/physical-assets/api/{a['id']}", data={"box": ""}).json()
    assert u["box"] == "3"
    # …si svuota per nome con clear_fields
    u = c.put(f"/physical-assets/api/{a['id']}", data={"clear_fields": "box,deposited_at"}).json()
    assert u["box"] is None and u["deposited_at"] is None and u["shelf"] == "B01"
    assert c.put(f"/physical-assets/api/{a['id']}", data={"clear_fields": "tenant_id"}).status_code == 400


def test_update_project_and_location_are_logged(env):
    c, s = env["admin"], env["s"]
    loc = _loc(c, "Media Ops", kind="workroom")
    c.put(f"/physical-assets/api/{env['a1']}", data={"project_id": env["p2"], "location_id": loc["id"]})
    ch = s.query(PhysicalAssetProjectChange).filter_by(physical_asset_id=env["a1"]).one()
    assert (ch.from_project_id, ch.to_project_id) == (env["p1"], env["p2"])
    assert ch.reason == "modifica della scheda" and ch.user_name == "Anna Admin"
    mv = s.query(PhysicalAssetLocationMove).filter_by(physical_asset_id=env["a1"]).one()
    assert (mv.from_location_id, mv.to_location_id, mv.via) == (None, loc["id"], "manual")
    # stesso valore: nessun nuovo record
    c.put(f"/physical-assets/api/{env['a1']}", data={"project_id": env["p2"], "location_id": loc["id"]})
    assert s.query(PhysicalAssetProjectChange).filter_by(physical_asset_id=env["a1"]).count() == 1
    assert s.query(PhysicalAssetLocationMove).filter_by(physical_asset_id=env["a1"]).count() == 1


def test_list_filters_location_status_and_search(env):
    c = env["admin"]
    loc = _loc(c, "Archivio 1° piano")
    c.post("/physical-assets/archive/api/move", data={"asset_ids": str(env["a1"]), "location_id": loc["id"]})
    c.put(f"/physical-assets/api/{env['a2']}", data={"archive_status": "to_return", "shelf": "GABBIA-2"})
    ids = lambda qs: {a["id"] for a in c.get("/physical-assets/api?" + qs).json()}
    assert ids(f"location_id={loc['id']}") == {env["a1"]}
    assert ids("location_id=none") == {env["a2"]}
    assert ids("archive_status=to_return") == {env["a2"]}
    assert ids("q=gabbia") == {env["a2"]}            # scaffale
    assert ids("q=ART25_RAW") == {env["a1"]}         # volume
    assert ids("q=dove") == set()                    # titolo progetto (nessuno su DOVE26)
    assert ids("q=arte") == {env["a1"], env["a2"]}   # titolo progetto
    assert c.get("/physical-assets/api?archive_status=boh").status_code == 400


# ── Spostamenti ─────────────────────────────────────────────

def test_bulk_move_skips_out_and_unchanged(env):
    c, s = env["admin"], env["s"]
    loc = _loc(c, "Conforming 1", kind="workroom")
    c.put(f"/physical-assets/api/{env['a2']}", data={"archive_status": "out"})
    r = c.post("/physical-assets/archive/api/move", data={
        "asset_ids": f"{env['a1']},{env['a2']},999999", "location_id": loc["id"],
        "note": "per conforming", "via": "board"}).json()
    assert r["moved"] == 1 and r["skipped_out"] == ["L00001"] and r["not_found"] == 1
    again = c.post("/physical-assets/archive/api/move",
                   data={"asset_ids": str(env["a1"]), "location_id": loc["id"]}).json()
    assert again["moved"] == 0 and again["unchanged"] == 1
    mv = s.query(PhysicalAssetLocationMove).filter_by(physical_asset_id=env["a1"]).one()
    assert (mv.via, mv.note) == ("board", "per conforming")
    # rimettere "da assegnare"
    back = c.post("/physical-assets/archive/api/move", data={"asset_ids": str(env["a1"])}).json()
    assert back["moved"] == 1
    assert c.get(f"/physical-assets/api/{env['a1']}").json()["location_id"] is None
    # via riservate ai DDT non accettate dall'API
    assert c.post("/physical-assets/archive/api/move",
                  data={"asset_ids": str(env["a1"]), "via": "outgest"}).status_code == 400


def test_board_groups_in_site_assets(env):
    c = env["admin"]
    loc = _loc(c, "Archivio")
    c.post("/physical-assets/archive/api/move", data={"asset_ids": str(env["a1"]), "location_id": loc["id"]})
    c.put(f"/physical-assets/api/{env['a2']}", data={"archive_status": "out"})
    b = c.get("/physical-assets/archive/api/board").json()
    assert [l["name"] for l in b["locations"]] == ["Archivio"]
    assert [(a["id"], a["location_id"]) for a in b["assets"]] == [(env["a1"], loc["id"])]
    # location disattivata → il supporto torna fra "da assegnare" sulla board
    c.delete(f"/physical-assets/archive/api/locations/{loc['id']}")
    b = c.get("/physical-assets/archive/api/board").json()
    assert b["locations"] == [] and b["assets"][0]["location_id"] is None
    assert c.get("/physical-assets/board").status_code == 200


# ── Riassegnazione progetto ─────────────────────────────────

def test_reassign_project_requires_reason(env):
    c, s = env["admin"], env["s"]
    url = f"/physical-assets/archive/api/{env['a1']}/reassign-project"
    assert c.post(url, data={"project_id": env["p2"], "reason": "  "}).status_code == 400
    assert c.post(url, data={"project_id": 999999, "reason": "x"}).status_code == 400
    r = c.post(url, data={"project_id": env["p2"], "reason": "riuso HDD"}).json()
    assert r["changed"] and r["project_id"] == env["p2"]
    r = c.post(url, data={"project_id": env["p2"], "reason": "di nuovo"}).json()
    assert not r["changed"]
    r = c.post(url, data={"project_id": 0, "reason": "progetto interno"}).json()
    assert r["project_id"] is None
    reasons = [x.reason for x in s.query(PhysicalAssetProjectChange).order_by(PhysicalAssetProjectChange.id)]
    assert reasons == ["riuso HDD", "progetto interno"]


# ── DDT → stato e location ──────────────────────────────────

def test_outgest_clears_location_and_marks_out(env):
    c, s = env["admin"], env["s"]
    loc = _loc(c, "Front Desk", kind="reception")
    c.post("/physical-assets/archive/api/move", data={"asset_ids": str(env["a1"]), "location_id": loc["id"]})
    r = c.post(f"/physical-assets/api/{env['a1']}/movements",
               data={"movement_type": "outgest", "to_party": "Produzione Uno"})
    assert r.status_code == 200, r.text
    a = c.get(f"/physical-assets/api/{env['a1']}").json()
    assert a["archive_status"] == "out" and a["location_id"] is None
    last = s.query(PhysicalAssetLocationMove).filter_by(
        physical_asset_id=env["a1"]).order_by(PhysicalAssetLocationMove.id.desc()).first()
    assert last.via == "outgest" and last.from_location_id == loc["id"]
    # rientro: torna in archivio, location da assegnare
    c.post(f"/physical-assets/api/{env['a1']}/movements",
           data={"movement_type": "return_from_client", "from_party": "Produzione Uno"})
    a = c.get(f"/physical-assets/api/{env['a1']}").json()
    assert a["archive_status"] == "in_archive" and a["location_id"] is None


# ── Storico e foto ──────────────────────────────────────────

def test_history_and_photos(env):
    c = env["admin"]
    loc = _loc(c, "Archivio")
    c.post("/physical-assets/archive/api/move", data={"asset_ids": str(env["a1"]), "location_id": loc["id"]})
    c.post(f"/physical-assets/archive/api/{env['a1']}/reassign-project",
           data={"project_id": env["p2"], "reason": "riuso"})
    up = c.post(f"/physical-assets/archive/api/{env['a1']}/photos",
                files=[("files", ("disco.png", io.BytesIO(PNG_1PX), "image/png"))],
                data={"note": "etichetta frontale"})
    assert up.status_code == 200, up.text
    ph = up.json()[0]
    assert ph["author_name"] == "Anna Admin" and ph["note"] == "etichetta frontale"
    f = c.get(ph["url"])
    assert f.status_code == 200 and f.content == PNG_1PX
    # non-immagini rifiutate
    bad = c.post(f"/physical-assets/archive/api/{env['a1']}/photos",
                 files=[("files", ("x.txt", io.BytesIO(b"ciao"), "text/plain"))])
    assert bad.status_code == 400
    kinds = [e["kind"] for e in c.get(f"/physical-assets/archive/api/{env['a1']}/history").json()]
    assert {"location", "project", "photo", "created"} <= set(kinds)
    titles = " | ".join(e["title"] for e in c.get(f"/physical-assets/archive/api/{env['a1']}/history").json())
    assert "da assegnare → Archivio" in titles and "ART25 — Arte → DOVE26 — Dove" in titles
    assert c.delete(f"/physical-assets/archive/api/photos/{ph['id']}").status_code == 200
    assert c.get(f"/physical-assets/archive/api/{env['a1']}/photos").json() == []


# ── Isolamento tenant ───────────────────────────────────────

def test_cross_tenant_project_rejected(env):
    c, s = env["admin"], env["s"]
    cli2 = Client(tenant_id=2, name="Altro")
    s.add(cli2); s.flush()
    p_other = Project(tenant_id=2, code="X99", title="Altrui", client_id=cli2.id)
    s.add(p_other); s.commit()
    assert c.put(f"/physical-assets/api/{env['a1']}", data={"project_id": p_other.id}).status_code == 400
    assert c.post("/physical-assets/api", data={"kind": "hdd", "label": "H1",
                                                "project_id": p_other.id}).status_code == 400
    assert c.post(f"/physical-assets/archive/api/{env['a1']}/reassign-project",
                  data={"project_id": p_other.id, "reason": "x"}).status_code == 400
    assert c.get(f"/physical-assets/api/{env['a1']}").json()["project_id"] == env["p1"]


def test_tenant_isolation(env):
    c = env["admin"]
    loc = _loc(c, "Archivio T1")
    other = env["client_for"]("a@t2.it", 2)
    with other:
        assert other.get("/physical-assets/archive/api/locations").json() == []
        assert other.put(f"/physical-assets/archive/api/locations/{loc['id']}",
                         data={"name": "hack"}).status_code == 404
        r = other.post("/physical-assets/archive/api/move",
                       data={"asset_ids": str(env["a1"])}).json()
        assert r["moved"] == 0 and r["not_found"] == 1
        assert other.get(f"/physical-assets/archive/api/{env['a1']}/history").status_code == 404
        assert other.get("/physical-assets/archive/api/board").json()["assets"] == []
