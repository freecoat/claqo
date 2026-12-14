"""Task 6 — router /media: page gate + API read (assets/filters/detail).
Pattern JWT-cookie reale + monkeypatch database.engine/SessionLocal
(auth_guard middleware globale risolve l'utente dal cookie prima del router).
Le funzioni media_library sono monkeypatchate: qui si testa il router, non
la logica di query (coperta da test_media_library.py)."""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.models.models import Base, Tenant, User, UserRole
from app.services.auth import create_access_token
import app.main as main_mod


@pytest.fixture
def client(monkeypatch):
    import app.database as database
    from app.database import get_db
    e = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False},
                      poolclass=StaticPool, future=True)
    Base.metadata.create_all(e)
    S = sessionmaker(bind=e, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(database, "engine", e)
    monkeypatch.setattr(database, "SessionLocal", S)
    s = S()
    s.add(Tenant(id=1, name="T", slug="t", is_active=True))
    s.add(User(id=1, tenant_id=1, email="admin@t.local", full_name="Admin",
               hashed_password="x", role=UserRole.admin, is_active=True))
    s.commit()
    main_mod.app.dependency_overrides[get_db] = lambda: s
    tok = create_access_token({"sub": "admin@t.local", "tid": 1})
    with TestClient(main_mod.app, headers={"Cookie": f"access_token={tok}"}) as c:
        yield c, s
    main_mod.app.dependency_overrides.pop(get_db, None)


def _viewer_client(s):
    viewer = User(id=2, tenant_id=1, email="viewer@t.local", full_name="Viewer",
                  hashed_password="x", role=UserRole.viewer, is_active=True)
    s.add(viewer)
    s.commit()
    tok = create_access_token({"sub": "viewer@t.local", "tid": 1})
    return TestClient(main_mod.app, headers={"Cookie": f"access_token={tok}"})


def test_media_page_open_to_logged_users(client):
    # α.371 — Media sostituisce anche l'Asset Library: chi entrava nel DAM
    # entra qui (vede solo i file dei suoi progetti, regole TPN nel servizio).
    c, s = client
    vc = _viewer_client(s)
    r = vc.get("/media")
    assert r.status_code == 200
    assert 'data-can-manage="0"' in r.text


def test_media_page_requires_login():
    with TestClient(main_mod.app) as anon:
        r = anon.get("/media", follow_redirects=False)
    assert r.status_code in (302, 303, 307, 401)


def test_dam_page_redirects_to_media(client):
    c, s = client
    r = c.get("/dam/?project_id=3", follow_redirects=False)
    assert r.status_code == 307
    assert r.headers["location"] == "/media?project_id=3"


def test_assets_api_ok(client, monkeypatch):
    c, s = client
    import app.routers.media as m
    monkeypatch.setattr(m.media_library, "list_assets",
                        lambda db, u, f, **k: {"rows": [{"nature": "digital", "id": 1, "name": "x"}],
                                               "total": 1, "next_offset": None})
    r = c.get("/media/api/assets?nature=digital")
    assert r.status_code == 200
    assert r.json()["rows"][0]["id"] == 1


def test_assets_api_passes_section_label_and_broadcaster(client, monkeypatch):
    c, s = client
    import app.routers.media as m
    captured = {}
    def _fake(db, u, f, **k):
        captured.update(f)
        return {"rows": [], "total": 0, "next_offset": None}
    monkeypatch.setattr(m.media_library, "list_assets", _fake)
    r = c.get("/media/api/assets?section_label=SKY&broadcaster=Sky")
    assert r.status_code == 200
    assert captured.get("section_label") == "SKY"
    assert captured.get("broadcaster") == "Sky"


def test_assets_api_passes_group_by(client, monkeypatch):
    c, s = client
    import app.routers.media as m
    captured = {}
    def _fake(db, u, f, **k):
        captured.update(k)
        return {"rows": [], "total": 0, "next_offset": None, "groups": []}
    monkeypatch.setattr(m.media_library, "list_assets", _fake)
    r = c.get("/media/api/assets?group_by=broadcaster")
    assert r.status_code == 200
    assert captured.get("group_by") == "broadcaster"
    assert r.json()["groups"] == []


def test_assets_api_viewer_digital_only(client, monkeypatch):
    # α.371 — lettura aperta, ma sempre e solo file digitali (i supporti
    # stanno in Archivio), anche se si chiede nature=physical.
    c, s = client
    import app.routers.media as m
    captured = {}
    def _fake(db, u, f, **k):
        captured.update(f)
        return {"rows": [], "total": 0, "next_offset": None}
    monkeypatch.setattr(m.media_library, "list_assets", _fake)
    vc = _viewer_client(s)
    r = vc.get("/media/api/assets?nature=physical&physical_kind=lto")
    assert r.status_code == 200
    assert captured.get("nature") == "digital"
    assert "physical_kind" not in captured


def test_viewer_cannot_see_agent_proposals(client, monkeypatch):
    # Le proposte dell'agente (pending_review) restano a chi ha manage_assets:
    # filtro tolto lato server, scheda per id 404.
    c, s = client
    import app.routers.media as m
    captured = {}
    def _fake(db, u, f, **k):
        captured.clear(); captured.update(f)
        return {"rows": [], "total": 0, "next_offset": None}
    monkeypatch.setattr(m.media_library, "list_assets", _fake)
    monkeypatch.setattr(m.media_library, "asset_detail",
                        lambda db, u, n, i: {"nature": n, "id": i, "name": "p.mov",
                                             "proposed_state": "pending_review"})
    vc = _viewer_client(s)
    assert vc.get("/media/api/assets?proposed_state=pending_review").status_code == 200
    assert "proposed_state" not in captured
    assert vc.get("/media/api/asset/digital/5").status_code == 404
    # l'admin invece le vede
    assert c.get("/media/api/assets?proposed_state=pending_review").status_code == 200
    assert captured.get("proposed_state") == "pending_review"
    assert c.get("/media/api/asset/digital/5").status_code == 200


def test_asset_detail_physical_404(client, monkeypatch):
    c, s = client
    import app.routers.media as m
    monkeypatch.setattr(m.media_library, "asset_detail",
                        lambda db, u, n, i: {"nature": n, "id": i, "name": "LTO"})
    assert c.get("/media/api/asset/physical/1").status_code == 404


def test_filters_api(client, monkeypatch):
    c, s = client
    import app.routers.media as m
    monkeypatch.setattr(m.media_library, "filter_options",
                        lambda db, u: {"projects": [], "asset_types": ["video"]})
    r = c.get("/media/api/filters")
    assert r.status_code == 200
    assert "video" in r.json()["asset_types"]


def test_asset_detail_ok(client, monkeypatch):
    c, s = client
    import app.routers.media as m
    monkeypatch.setattr(m.media_library, "asset_detail",
                        lambda db, u, n, i: {"nature": n, "id": i, "name": "a.mov"})
    r = c.get("/media/api/asset/digital/7")
    assert r.status_code == 200
    assert r.json()["id"] == 7


def test_asset_detail_404(client, monkeypatch):
    c, s = client
    import app.routers.media as m
    monkeypatch.setattr(m.media_library, "asset_detail", lambda db, u, n, i: None)
    assert c.get("/media/api/asset/digital/999").status_code == 404


def test_asset_detail_bad_nature_404(client):
    c, s = client
    assert c.get("/media/api/asset/weird/1").status_code == 404


def test_associate_ok(client, monkeypatch):
    c, s = client
    import app.routers.media as m
    monkeypatch.setattr(m.media_actions, "associate",
                        lambda db, u, **k: {"linked": 1, "superseded": 1, "status_reset": True})
    r = c.post("/media/api/associate", data={"deliverable_id": "1",
               "items": '[{"nature":"digital","id":5}]', "reason": "QC"})
    assert r.status_code == 200 and r.json()["superseded"] == 1

def test_associate_bad_items_400(client):
    c, s = client
    r = c.post("/media/api/associate", data={"deliverable_id": "1", "items": "not-json"})
    assert r.status_code == 400

def test_associate_missing_deliverable_404(client, monkeypatch):
    c, s = client
    import app.routers.media as m
    def _raise(db, u, **k):
        raise m.media_actions.MediaActionError("x")
    monkeypatch.setattr(m.media_actions, "associate", _raise)
    r = c.post("/media/api/associate", data={"deliverable_id": "9",
               "items": '[{"nature":"digital","id":5}]'})
    assert r.status_code == 404

def test_flags_ok(client, monkeypatch):
    c, s = client
    import app.routers.media as m
    monkeypatch.setattr(m.media_actions, "set_flags", lambda db, u, items, **k: {"updated": 2})
    r = c.post("/media/api/flags", data={"items": '[{"nature":"digital","id":1}]',
               "internal_archive": "1"})
    assert r.status_code == 200 and r.json()["updated"] == 2

def test_unlink_ok(client, monkeypatch):
    c, s = client
    import app.routers.media as m
    monkeypatch.setattr(m.media_actions, "unlink", lambda db, u, **k: {"removed": 1})
    r = c.post("/media/api/unlink", data={"deliverable_id": "1",
               "items": '[{"nature":"digital","id":1}]'})
    assert r.status_code == 200 and r.json()["removed"] == 1

def test_export_csv_download(client, monkeypatch):
    c, s = client
    import app.routers.media as m
    monkeypatch.setattr(m.media_actions, "export_manifest_csv", lambda db, u, **k: "nature,name\ndigital,x\n")
    r = c.get("/media/api/export?nature=digital")
    assert r.status_code == 200
    assert "text/csv" in r.headers["content-type"]
    assert "attachment" in r.headers.get("content-disposition", "")

def test_associate_denied_viewer(client):
    c, s = client
    vc = _viewer_client(s)
    r = vc.post("/media/api/associate", data={"deliverable_id": "1", "items": "[]"})
    assert r.status_code == 403


# ── Fase 4a — ingest via browsing ──────────────────────────────────────────

def test_browse_ok(client, monkeypatch):
    c, s = client
    import app.routers.media as m
    monkeypatch.setattr(m.media_ingest, "browse",
                        lambda db, u, path: {"path": path, "parent": None,
                                             "roots": None, "folders": [], "files": []})
    r = c.get("/media/api/browse?path=/vol/sub")
    assert r.status_code == 200
    assert r.json()["path"] == "/vol/sub"


def test_browse_outside_whitelist_403(client, monkeypatch):
    c, s = client
    import app.routers.media as m
    def _raise(db, u, path):
        raise m.media_ingest.PathNotAllowedError("nope")
    monkeypatch.setattr(m.media_ingest, "browse", _raise)
    r = c.get("/media/api/browse?path=/etc")
    assert r.status_code == 403


def test_browse_not_found_400(client, monkeypatch):
    c, s = client
    import app.routers.media as m
    def _raise(db, u, path):
        raise m.media_ingest.PathNotFoundError("ghost")
    monkeypatch.setattr(m.media_ingest, "browse", _raise)
    r = c.get("/media/api/browse?path=/vol/ghost")
    assert r.status_code == 400


def test_browse_denied_viewer(client):
    c, s = client
    vc = _viewer_client(s)
    assert vc.get("/media/api/browse?path=").status_code == 403


def test_ingest_ok(client, monkeypatch):
    c, s = client
    import app.routers.media as m
    monkeypatch.setattr(m.media_ingest, "ingest",
                        lambda db, u, **k: {"created": 1, "linked": 1,
                                            "skipped_duplicates": 0, "deliverable_id": 7})
    r = c.post("/media/api/ingest", data={
        "deliverable_id": "7",
        "files": '[{"path":"/vol/a.mov"}]',
        "compute_checksum": "false",
    })
    assert r.status_code == 200
    assert r.json()["created"] == 1


def test_ingest_deliverable_not_found_404(client, monkeypatch):
    c, s = client
    import app.routers.media as m
    def _raise(db, u, **k):
        raise m.media_ingest.MediaIngestError("Consegna non trovata")
    monkeypatch.setattr(m.media_ingest, "ingest", _raise)
    r = c.post("/media/api/ingest", data={
        "deliverable_id": "999", "files": '[{"path":"/vol/a.mov"}]',
        "compute_checksum": "false",
    })
    assert r.status_code == 404


def test_ingest_path_outside_whitelist_403(client, monkeypatch):
    c, s = client
    import app.routers.media as m
    def _raise(db, u, **k):
        raise m.media_ingest.PathNotAllowedError("nope")
    monkeypatch.setattr(m.media_ingest, "ingest", _raise)
    r = c.post("/media/api/ingest", data={
        "deliverable_id": "1", "files": '[{"path":"/etc/passwd"}]',
        "compute_checksum": "false",
    })
    assert r.status_code == 403


def test_ingest_missing_file_400(client, monkeypatch):
    c, s = client
    import app.routers.media as m
    def _raise(db, u, **k):
        raise m.media_ingest.PathNotFoundError("ghost")
    monkeypatch.setattr(m.media_ingest, "ingest", _raise)
    r = c.post("/media/api/ingest", data={
        "deliverable_id": "1", "files": '[{"path":"/vol/ghost.mov"}]',
        "compute_checksum": "false",
    })
    assert r.status_code == 400


def test_ingest_bad_files_json_400(client):
    c, s = client
    r = c.post("/media/api/ingest", data={
        "deliverable_id": "1", "files": "not-json", "compute_checksum": "false",
    })
    assert r.status_code == 400


def test_ingest_denied_viewer(client):
    c, s = client
    vc = _viewer_client(s)
    r = vc.post("/media/api/ingest", data={
        "deliverable_id": "1", "files": "[]", "compute_checksum": "false",
    })
    assert r.status_code == 403


# ── Fase 4b — POST /media/api/deliverables ───────────────────────────


def test_create_deliverable_ok(client, monkeypatch):
    c, s = client
    import app.routers.media as m
    monkeypatch.setattr(m.media_ingest, "create_deliverable_and_ingest",
                        lambda db, u, **k: {"deliverable_id": 42, "created": 1,
                                            "linked": 1, "skipped_duplicates": 0})
    r = c.post("/media/api/deliverables", data={
        "job_id": "1", "name": "Master extra", "nature": "digital",
        "files": '[{"path":"/vol/a.mov"}]', "compute_checksum": "false",
    })
    assert r.status_code == 200
    assert r.json()["deliverable_id"] == 42


def test_create_deliverable_job_not_found_404(client, monkeypatch):
    c, s = client
    import app.routers.media as m
    def _raise(db, u, **k):
        raise m.media_ingest.MediaIngestError("Job non trovato")
    monkeypatch.setattr(m.media_ingest, "create_deliverable_and_ingest", _raise)
    r = c.post("/media/api/deliverables", data={
        "job_id": "999", "name": "X", "nature": "digital",
        "files": '[{"path":"/vol/a.mov"}]', "compute_checksum": "false",
    })
    assert r.status_code == 404


def test_create_deliverable_path_outside_whitelist_403(client, monkeypatch):
    c, s = client
    import app.routers.media as m
    def _raise(db, u, **k):
        raise m.media_ingest.PathNotAllowedError("nope")
    monkeypatch.setattr(m.media_ingest, "create_deliverable_and_ingest", _raise)
    r = c.post("/media/api/deliverables", data={
        "job_id": "1", "name": "X", "nature": "digital",
        "files": '[{"path":"/etc/passwd"}]', "compute_checksum": "false",
    })
    assert r.status_code == 403


def test_create_deliverable_denied_viewer(client):
    c, s = client
    vc = _viewer_client(s)
    r = vc.post("/media/api/deliverables", data={
        "job_id": "1", "name": "X", "nature": "digital",
        "files": "[]", "compute_checksum": "false",
    })
    assert r.status_code == 403


# ── Fase 4b — POST /media/api/extra-proposals ────────────────────────


def test_create_extra_proposal_ok(client, monkeypatch):
    c, s = client
    import app.routers.media as m
    from app.services import extra_billing as _eb

    class _FakeProposal:
        id = 7
        status = "proposed"
        job_id = 1
        job_deliverable_id = None
        note = "nota"
        suggested_price_item_id = None

    monkeypatch.setattr(_eb, "create_proposal", lambda db, u, **k: _FakeProposal())
    r = c.post("/media/api/extra-proposals", data={
        "job_id": "1", "note": "Cliente ha chiesto un extra",
    })
    assert r.status_code == 200
    assert r.json()["id"] == 7


def test_create_extra_proposal_empty_400(client, monkeypatch):
    c, s = client
    from app.services import extra_billing as _eb
    def _raise(db, u, **k):
        raise _eb.ExtraBillingError("vuota")
    monkeypatch.setattr(_eb, "create_proposal", _raise)
    r = c.post("/media/api/extra-proposals", data={"job_id": "1"})
    assert r.status_code == 400


def test_create_extra_proposal_denied_viewer(client):
    c, s = client
    vc = _viewer_client(s)
    r = vc.post("/media/api/extra-proposals", data={"job_id": "1", "note": "x"})
    assert r.status_code == 403
