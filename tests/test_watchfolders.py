"""Cartelle osservate (v3.5.0-alpha.172.363): scansione periodica via agente,
conferma in blocco delle proposte con uno o più progetti."""
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.models import Role, Tenant, User
from app.models.models import (
    AgentJob, AgentJobType, Asset, AssetProject, AssetProposedState, AssetType,
    Base, Client, Project, StorageVolume, UserRole,
)
from app.services.clock import now_utc
from app.services.watchfolders import enqueue_due_scans, parse_ids

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def c(monkeypatch):
    import app.database as database
    import app.main as main_mod
    from app.database import get_db
    from app.services.auth import create_access_token

    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False},
                           poolclass=StaticPool, future=True)
    Base.metadata.create_all(engine)
    TS = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(database, "engine", engine)
    monkeypatch.setattr(database, "SessionLocal", TS)
    s = TS()
    s.add_all([Tenant(id=1, name="T", slug="t1", is_active=True), Tenant(id=2, name="T2", slug="t2", is_active=True)])
    s.flush()
    role = Role(tenant_id=1, code="admin", name="Admin", permissions=["edit_planning_all"], is_system=True, is_active=True)
    s.add(role); s.flush()
    s.add(User(tenant_id=1, email="admin@test.local", full_name="Admin", hashed_password="x",
               role=UserRole.admin, role_id=role.id, is_active=True))
    s.commit()

    def _override():
        yield s

    main_mod.app.dependency_overrides[get_db] = _override
    token = create_access_token({"sub": "admin@test.local", "tid": 1})
    try:
        with TestClient(main_mod.app, headers={"Cookie": f"access_token={token}"}, follow_redirects=False) as cl:
            cl.s = s
            yield cl
    finally:
        main_mod.app.dependency_overrides.pop(get_db, None)
        s.close(); engine.dispose()


def _vol(s, **kw):
    v = StorageVolume(tenant_id=kw.pop("tenant_id", 1), name=kw.pop("name", "SAN"), mount_path="/mnt/san", **kw)
    s.add(v); s.commit()
    return v


def _proposal(s, vol, name, tenant_id=1):
    a = Asset(tenant_id=tenant_id, filename=name, original_name=name, file_path="", asset_type=AssetType.video,
              mime_type="video/quicktime", file_size=1000, uploaded_by=1, storage_volume_id=vol.id,
              rel_path=f"OUT/EP01/{name}", proposed_state=AssetProposedState.pending_review)
    s.add(a); s.commit()
    return a


def _projects(s):
    cl = Client(tenant_id=1, name="Cliente")
    s.add(cl); s.flush()
    p1 = Project(tenant_id=1, client_id=cl.id, code="P1", title="Primo")
    p2 = Project(tenant_id=1, client_id=cl.id, code="P2", title="Secondo")
    cl2 = Client(tenant_id=2, name="Altro"); s.add(cl2); s.flush()
    p3 = Project(tenant_id=2, client_id=cl2.id, code="X", title="Altro tenant")
    s.add_all([p1, p2, p3]); s.commit()
    return p1, p2, p3


def _scan_jobs(s, vol_id):
    return [j for j in s.execute(select(AgentJob).where(AgentJob.type == AgentJobType.scan)).scalars()
            if (j.payload or {}).get("volume_id") == vol_id]


# ── scansione periodica ──────────────────────────────────────────────

def test_due_scans_respect_interval_and_dirs(c):
    s = c.s
    v_on = _vol(s, name="ON", watch_dirs=["OUT"], watch_interval_min=15)
    v_nodirs = _vol(s, name="NODIRS", watch_dirs=[], watch_interval_min=15)
    v_off = _vol(s, name="OFF", watch_dirs=["OUT"], watch_interval_min=None)
    t0 = now_utc()
    assert enqueue_due_scans(s, now=t0) == [v_on.id]
    s.commit()
    assert len(_scan_jobs(s, v_on.id)) == 1 and not _scan_jobs(s, v_nodirs.id) and not _scan_jobs(s, v_off.id)
    # prima che l'intervallo scada: niente
    assert enqueue_due_scans(s, now=t0 + timedelta(minutes=10)) == []
    # scaduto, ma il job precedente è ancora in coda: non se ne accumula un secondo
    assert enqueue_due_scans(s, now=t0 + timedelta(minutes=16)) == [v_on.id]
    s.commit()
    assert len(_scan_jobs(s, v_on.id)) == 1


def test_update_watch_validates_and_sorts(c):
    v = _vol(c.s)
    r = c.put(f"/storage/api/volumes/{v.id}/watch",
              data={"watch_dirs": '["OUT/serie", "/archive/", "OUT/serie"]', "interval_min": "15"})
    assert r.status_code == 200, r.text
    c.s.refresh(v)
    assert v.watch_dirs == ["archive", "OUT/serie"] and v.watch_interval_min == 15
    assert c.put(f"/storage/api/volumes/{v.id}/watch", data={"watch_dirs": '["../etc"]'}).status_code == 400
    assert c.put(f"/storage/api/volumes/{v.id}/watch", data={"watch_dirs": '["OUT"]', "interval_min": "7"}).status_code == 400
    assert c.put(f"/storage/api/volumes/{v.id}/watch", data={"watch_dirs": "nonjson"}).status_code == 400
    other = _vol(c.s, tenant_id=2, name="T2")
    assert c.put(f"/storage/api/volumes/{other.id}/watch", data={"watch_dirs": "[]"}).status_code == 404
    # 0 = solo a mano
    assert c.put(f"/storage/api/volumes/{v.id}/watch", data={"watch_dirs": '["OUT"]', "interval_min": "0"}).status_code == 200
    c.s.refresh(v)
    assert v.watch_interval_min is None


def test_overview_and_scan_all(c):
    v = _vol(c.s, watch_dirs=["OUT"], watch_interval_min=30)
    _vol(c.s, name="VUOTO", watch_dirs=[])
    _proposal(c.s, v, "a.mov")
    ov = c.get("/storage/api/watch").json()
    by = {x["name"]: x for x in ov["volumes"]}
    assert by["SAN"]["pending"] == 1 and by["SAN"]["interval_min"] == 30 and by["SAN"]["last_job"] is None
    r = c.post("/storage/api/scan-all").json()
    assert r["volumes"] == [v.id]
    ov = c.get("/storage/api/watch").json()
    assert {x["name"]: x for x in ov["volumes"]}["SAN"]["last_job"]["status"] == "queued"


# ── conferma in blocco con progetti ──────────────────────────────────

def test_bulk_confirm_with_multiple_projects(c):
    s = c.s
    v = _vol(s)
    a1, a2, a3 = (_proposal(s, v, n) for n in ("a.mov", "b.mov", "c.mov"))
    p1, p2, p3 = _projects(s)
    props = c.get("/storage/api/proposals").json()
    assert {p["filename"] for p in props} == {"a.mov", "b.mov", "c.mov"}
    assert props[0]["volume_name"] == "SAN" and props[0]["created_at"]
    r = c.post("/storage/api/proposals/bulk", data={"ids": f"{a1.id},{a2.id}", "action": "confirm",
                                                     "project_ids": f"{p2.id},{p1.id}"})
    assert r.status_code == 200, r.text
    assert r.json() == {"ok": True, "done": 2, "skipped": 0}
    for a in (a1, a2):
        s.refresh(a)
        assert a.proposed_state == AssetProposedState.confirmed
        assert a.project_id == p2.id     # il primo scelto è il principale
        links = {x.project_id for x in s.execute(select(AssetProject).where(AssetProject.asset_id == a.id)).scalars()}
        assert links == {p1.id, p2.id}
    s.refresh(a3)
    assert a3.proposed_state == AssetProposedState.pending_review
    # progetto di un altro tenant: rifiutato, niente confermato
    r = c.post("/storage/api/proposals/bulk", data={"ids": str(a3.id), "action": "confirm", "project_ids": str(p3.id)})
    assert r.status_code == 404
    s.refresh(a3)
    assert a3.proposed_state == AssetProposedState.pending_review


def test_bulk_confirm_without_projects_and_discard(c):
    s = c.s
    v = _vol(s)
    a1, a2 = _proposal(s, v, "a.mov"), _proposal(s, v, "b.mov")
    other_v = _vol(s, tenant_id=2, name="T2")
    foreign = _proposal(s, other_v, "x.mov", tenant_id=2)
    r = c.post("/storage/api/proposals/bulk", data={"ids": f"{a1.id},{foreign.id}", "action": "confirm"})
    assert r.json()["done"] == 1 and r.json()["skipped"] == 1
    s.refresh(a1); s.refresh(foreign)
    assert a1.proposed_state == AssetProposedState.confirmed and a1.project_id is None
    assert foreign.proposed_state == AssetProposedState.pending_review
    r = c.post("/storage/api/proposals/bulk", data={"ids": str(a2.id), "action": "discard"})
    assert r.json()["done"] == 1
    s.refresh(a2)
    assert a2.proposed_state == AssetProposedState.discarded
    assert c.post("/storage/api/proposals/bulk", data={"ids": "1,x", "action": "confirm"}).status_code == 400
    assert c.post("/storage/api/proposals/bulk", data={"ids": "1", "action": "boh"}).status_code == 400


def test_bulk_confirm_tpn_project_access(c):
    """Utente non admin senza accesso al progetto: non può collegarvi asset."""
    from app.services.auth import create_access_token
    s = c.s
    role = Role(tenant_id=1, code="op", name="Operatore", permissions=["edit_planning_all"], is_system=False, is_active=True)
    s.add(role); s.flush()
    s.add(User(tenant_id=1, email="op@test.local", full_name="Op", hashed_password="x",
               role=UserRole.staff, role_id=role.id, is_active=True))
    s.commit()
    v = _vol(s)
    a = _proposal(s, v, "a.mov")
    p1, _, _ = _projects(s)
    hdr = {"Cookie": f"access_token={create_access_token({'sub': 'op@test.local', 'tid': 1})}"}
    r = c.post("/storage/api/proposals/bulk", headers=hdr,
               data={"ids": str(a.id), "action": "confirm", "project_ids": str(p1.id)})
    assert r.status_code == 403
    s.refresh(a)
    assert a.proposed_state == AssetProposedState.pending_review
    # senza progetti può confermare
    r = c.post("/storage/api/proposals/bulk", headers=hdr, data={"ids": str(a.id), "action": "confirm"})
    assert r.status_code == 200 and r.json()["done"] == 1


def test_parse_ids():
    assert parse_ids(" 3, 5,,7 ") == [3, 5, 7]
    with pytest.raises(ValueError):
        parse_ids("3,a")


# ── scan filesystem: albero cartelle + import con più progetti ───────

def _allow(s, paths):
    t = s.get(Tenant, 1)
    t.fs_scan_allowed_paths = [str(p) for p in paths]
    s.commit()


def test_fs_browse_roots_and_guard(c, tmp_path):
    nas = tmp_path / "NAS"; (nas / "SKY" / "EP01").mkdir(parents=True); (nas / "AMZ").mkdir()
    (nas / ".hidden").mkdir(); (nas / "readme.txt").write_text("x")
    secret = tmp_path / "SECRET"; secret.mkdir()
    _allow(c.s, [nas, tmp_path / "MANCA"])
    roots = c.get("/dam/api/fs-browse").json()
    assert roots["roots"] is True
    assert [(d["path"], d["exists"]) for d in roots["dirs"]] == [(str(nas), True), (str(tmp_path / "MANCA"), False)]
    lv = c.get("/dam/api/fs-browse", params={"path": str(nas)}).json()
    assert [d["name"] for d in lv["dirs"]] == ["AMZ", "SKY"]      # alfabetico, nascoste escluse
    assert lv["files"] == 1 and lv["parent"] is None              # radice: niente "su"
    sub = c.get("/dam/api/fs-browse", params={"path": str(nas / "SKY")}).json()
    assert sub["parent"] == str(nas) and [d["name"] for d in sub["dirs"]] == ["EP01"]
    assert c.get("/dam/api/fs-browse", params={"path": str(secret)}).status_code == 403
    assert c.get("/dam/api/fs-browse", params={"path": str(nas / ".." / "SECRET")}).status_code == 403


def test_fs_import_multiple_projects(c, tmp_path):
    nas = tmp_path / "NAS"; nas.mkdir()
    (nas / "a.mov").write_bytes(b"x" * 10); (nas / "b.wav").write_bytes(b"y" * 5)
    _allow(c.s, [nas])
    p1, p2, p3 = _projects(c.s)
    r = c.post("/dam/api/fs-import", data={"base_path": str(nas), "file_paths_json": '["a.mov", "b.wav"]',
                                           "project_ids": f"{p1.id},{p2.id}"})
    assert r.status_code == 200, r.text
    assert r.json()["imported"] == 2
    assets = c.s.execute(select(Asset).where(Asset.filename.in_(["a.mov", "b.wav"]))).scalars().all()
    assert {a.project_id for a in assets} == {p1.id}
    for a in assets:
        links = {x.project_id for x in c.s.execute(select(AssetProject).where(AssetProject.asset_id == a.id)).scalars()}
        assert links == {p1.id, p2.id}
    # senza progetti va comunque; progetto di altro tenant rifiutato
    assert c.post("/dam/api/fs-import", data={"base_path": str(nas), "file_paths_json": '["a.mov"]'}).json()["imported"] == 1
    assert c.post("/dam/api/fs-import", data={"base_path": str(nas), "file_paths_json": '["a.mov"]',
                                              "project_ids": str(p3.id)}).status_code == 404


# ── pagina, menu, i18n ───────────────────────────────────────────────

def test_page_menu_and_i18n(c):
    r = c.get("/storage/watch")
    assert r.status_code == 200
    assert 'id="wf-vols"' in r.text and "project_multi.js" in r.text
    assert 'href="/storage/watch"' in r.text          # voce di menu
    i18n = (ROOT / "app/static/js/i18n.js").read_text(encoding="utf-8")
    page = (ROOT / "app/templates/pages/watchfolders.html").read_text(encoding="utf-8") + (ROOT / "app/templates/pages/fs_scan.html").read_text(encoding="utf-8")
    pmjs = (ROOT / "app/static/js/project_multi.js").read_text(encoding="utf-8")
    import re
    keys = set(re.findall(r"""(?:data-i18n="|T\(')((?:wf|pm|fsb)\.[a-z_]+)""", page + pmjs))
    keys |= set(re.findall(r"mfT\('((?:wf|pm|fsb)\.[a-z_]+)'\)", pmjs + page))
    assert keys, "nessuna chiave trovata"
    for k in keys:
        line = next((l for l in i18n.splitlines() if l.startswith(f"'{k}':")), None)
        assert line, f"chiave i18n mancante: {k}"
        for lang in ("it:", "en:", "fr:", "de:", "es:"):
            assert lang in line, f"{k} senza {lang}"
