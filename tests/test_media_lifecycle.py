"""v3.5.0-alpha.172.373 — copia online dopo LTO ed eliminazione dalla pagina Media.

Matteo 14/12/2026: dopo l'archiviazione su LTO Claqo PROPONE di togliere la
copia online e l'utente conferma; un file rimosso del tutto conserva la
scheda; Claqo registra soltanto, non cancella file.
"""
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.models import Role
from app.models.models import (
    ArchiveTicket, Asset, AssetContentState, AssetMembership, AssetProposedState, AssetType,
    Base, Client, PhysicalAsset, PhysicalAssetKind, Project, Tenant, User, UserRole,
)
from app.services import online_copy
from app.services.clock import now_utc

ROOT = Path(__file__).resolve().parents[1]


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
    s.add(Tenant(id=1, name="T1", slug="t1", is_active=True))
    s.flush()
    rm = Role(tenant_id=1, code="mgr", name="Media", is_system=True, is_active=True,
              permissions=["manage_assets"])
    rb = Role(tenant_id=1, code="boss", name="Capo", is_system=True, is_active=True,
              permissions=["manage_assets", "approve_destruction"])
    rv = Role(tenant_id=1, code="viewer", name="Viewer", permissions=[], is_system=True, is_active=True)
    s.add_all([rm, rb, rv])
    s.flush()
    mgr = User(tenant_id=1, email="m@t1.it", full_name="Marco Media", hashed_password="x",
               role=UserRole.staff, role_id=rm.id, is_active=True)
    boss = User(tenant_id=1, email="b@t1.it", full_name="Bea Capo", hashed_password="x",
                role=UserRole.staff, role_id=rb.id, is_active=True)
    viewer = User(tenant_id=1, email="v@t1.it", full_name="Vera Viewer", hashed_password="x",
                  role=UserRole.viewer, role_id=rv.id, is_active=True)
    s.add_all([mgr, boss, viewer])
    cli = Client(tenant_id=1, name="Prod")
    s.add(cli)
    s.flush()
    prj = Project(tenant_id=1, code="ART25", title="Arte", client_id=cli.id)
    s.add(prj)
    s.flush()
    from app.models.models import ProjectAccessGrant
    s.add_all([ProjectAccessGrant(tenant_id=1, project_id=prj.id, user_id=u.id)
               for u in (mgr, boss, viewer)])

    def asset(name, ck=None):
        a = Asset(tenant_id=1, filename=name, original_name=name, file_path=f"/up/{name}",
                  file_size=100, mime_type="video/quicktime", asset_type=AssetType.video,
                  uploaded_by=mgr.id, project_id=prj.id, checksum_xxhash=ck,
                  proposed_state=AssetProposedState.confirmed)
        s.add(a)
        return a

    good, bad, plain = asset("good.mov", "abc123"), asset("bad.mov", "abc123"), asset("plain.mov")
    lto = PhysicalAsset(tenant_id=1, kind=PhysicalAssetKind.lto, label="L00007", project_id=prj.id,
                        archive_status="in_archive")
    s.add(lto)
    s.flush()
    s.add_all([
        AssetMembership(tenant_id=1, physical_asset_id=lto.id, asset_id=good.id, checksum="ABC123"),
        AssetMembership(tenant_id=1, physical_asset_id=lto.id, asset_id=bad.id, checksum="fff000"),
    ])
    for a in (good, bad):
        s.add(ArchiveTicket(tenant_id=1, kind="archive", status="done", asset_id=a.id,
                            closed_at=now_utc(), online_copy="pending"))
    s.commit()

    def _override():
        yield s

    main_mod.app.dependency_overrides[get_db] = _override

    def client_for(email):
        tok = create_access_token({"sub": email, "tid": 1})
        return TestClient(main_mod.app, headers={"Cookie": f"access_token={tok}"}, follow_redirects=False)

    c = client_for("m@t1.it")
    try:
        with c:
            yield {"mgr": c, "client_for": client_for, "s": s,
                   "good": good, "bad": bad, "plain": plain, "lto": lto}
    finally:
        main_mod.app.dependency_overrides.pop(get_db, None)
        s.close()
        engine.dispose()


def _names(c, todo):
    return {r["name"] for r in c.get(f"/media/api/assets?todo={todo}").json()["rows"]}


def test_proposal_shown_with_checksum_check(env):
    c = env["mgr"]
    p = c.get(f"/media/api/asset/digital/{env['good'].id}").json()["online_proposal"]
    assert p["tape"]["label"] == "L00007" and p["checksum"] == "match" and p["can_remove"]
    p = c.get(f"/media/api/asset/digital/{env['bad'].id}").json()["online_proposal"]
    assert p["checksum"] == "mismatch" and not p["can_remove"]
    assert c.get(f"/media/api/asset/digital/{env['plain'].id}").json()["online_proposal"] is None
    assert _names(c, "online") == {"good.mov", "bad.mov"}
    assert c.get("/media/api/todo").json() == {"online": 2, "deletion": 0}


def test_confirm_removes_online_copy_only_in_claqo(env):
    c, a = env["mgr"], env["good"]
    r = c.post(f"/media/api/asset/digital/{a.id}/online-copy", data={"decision": "remove"})
    assert r.status_code == 200 and r.json()["content_state"] == "archived_only"
    d = c.get(f"/media/api/asset/digital/{a.id}").json()
    assert d["online_proposal"] is None
    assert d["online_decision"]["decision"] == "removed" and d["online_decision"]["by"] == "Marco Media"
    assert _names(c, "online") == {"bad.mov"}
    # il file non si tocca: Claqo registra soltanto
    assert env["s"].get(Asset, a.id).file_path == "/up/good.mov"


def test_mismatch_blocks_removal_keep_allowed(env):
    c, a = env["mgr"], env["bad"]
    r = c.post(f"/media/api/asset/digital/{a.id}/online-copy", data={"decision": "remove"})
    assert r.status_code == 400 and "checksum" in r.json()["detail"]
    r = c.post(f"/media/api/asset/digital/{a.id}/online-copy", data={"decision": "keep"})
    assert r.status_code == 200 and r.json()["content_state"] == "online"
    assert c.post(f"/media/api/asset/digital/{a.id}/online-copy",
                  data={"decision": "keep"}).status_code == 400   # già deciso


def test_no_tape_no_removal(env):
    s, a = env["s"], env["good"]
    m = s.query(AssetMembership).filter_by(asset_id=a.id).one()
    m.removed_at = now_utc()
    s.commit()
    p = online_copy.proposal(s, a)
    assert p["tape"] is None and not p["can_remove"]
    with pytest.raises(ValueError):
        online_copy.decide(s, a, remove=True, user_id=None)


def test_deletion_double_confirmation_keeps_sheet(env):
    c, a = env["mgr"], env["plain"]
    assert c.post(f"/media/api/asset/digital/{a.id}/deletion", data={"reason": " "}).status_code == 400
    r = c.post(f"/media/api/asset/digital/{a.id}/deletion", data={"reason": "Doppione"})
    assert r.status_code == 200
    rid = r.json()["id"]
    assert _names(c, "deletion") == {"plain.mov"}
    d = c.get(f"/media/api/asset/digital/{a.id}").json()["removal"]
    assert d["status"] == "requested" and d["requested_by"] == "Marco Media" and not d["can_approve"]
    # chi chiede non approva, e senza permesso non si approva
    assert c.post(f"/media/api/deletion/{rid}/approve").status_code == 403
    boss = env["client_for"]("b@t1.it")
    with boss:
        assert boss.get(f"/media/api/asset/digital/{a.id}").json()["removal"]["can_approve"]
        assert boss.post(f"/media/api/deletion/{rid}/approve").status_code == 200
    assert c.post(f"/media/api/deletion/{rid}/done").status_code == 200
    d = c.get(f"/media/api/asset/digital/{a.id}").json()
    assert d["content_state"] == "deleted" and d["removal"]["status"] == "done"
    assert d["removal"]["reason"] == "Doppione"
    # nascosto di base, la scheda resta e si trova col filtro
    assert "plain.mov" not in {r["name"] for r in c.get("/media/api/assets").json()["rows"]}
    assert "plain.mov" in {r["name"] for r in c.get("/media/api/assets?content_state=deleted").json()["rows"]}
    assert c.post(f"/media/api/asset/digital/{a.id}/deletion", data={"reason": "x"}).status_code == 400


def test_deletion_of_archived_file_keeps_archive_state(env):
    c, a = env["mgr"], env["good"]
    rid = c.post(f"/media/api/asset/digital/{a.id}/deletion", data={"reason": "Spazio"}).json()["id"]
    boss = env["client_for"]("b@t1.it")
    with boss:
        boss.post(f"/media/api/deletion/{rid}/approve")
    c.post(f"/media/api/deletion/{rid}/done")
    # resta la copia su LTO: solo in archivio, non eliminato
    assert c.get(f"/media/api/asset/digital/{a.id}").json()["content_state"] == "archived_only"


def test_viewer_cannot_decide_or_delete(env):
    v = env["client_for"]("v@t1.it")
    a = env["good"]
    with v:
        assert v.post(f"/media/api/asset/digital/{a.id}/online-copy", data={"decision": "remove"}).status_code == 403
        assert v.post(f"/media/api/asset/digital/{a.id}/deletion", data={"reason": "x"}).status_code == 403
        assert v.get("/media/api/todo").json() == {"online": 0, "deletion": 0}


def test_i18n_five_languages():
    src = (ROOT / "app/static/js/i18n.js").read_text(encoding="utf-8")
    used = set(re.findall(r"media\.(?:life|todo)(?:\.[A-Za-z]+)?",
                          (ROOT / "app/static/js/media_detail.js").read_text(encoding="utf-8")
                          + (ROOT / "app/static/js/media_library.js").read_text(encoding="utf-8")
                          + (ROOT / "app/templates/pages/media_library.html").read_text(encoding="utf-8")))
    assert len(used) > 20
    for k in used:
        m = re.search(r"^\s*'" + re.escape(k) + r"':\s*\{([^\n]*)\}", src, re.M)
        assert m, k
        for lang in ("it", "en", "fr", "de", "es"):
            assert re.search(r"\b" + lang + r":\s*['\"]", m.group(1)), (k, lang)
