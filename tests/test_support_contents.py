"""v3.5.0-alpha.172.372 — file sui supporti, con storico (passo 2).

Matteo 14/12/2026: "i files possono essere salvati sui supporti e i supporti
mantengono lo storico dei materiali/assets in esso contenuti". Qui: metti e
togli un file da un supporto (niente doppioni, lo storico resta), lo storico
del supporto racconta i file aggiunti/tolti (raggruppati: un catalogo LTO ne
porta migliaia), la scheda file dice su quali supporti sta e su quali stava.
"""
import re
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.models import Role
from app.models.models import (
    Asset, AssetContentState, AssetMembership, AssetProposedState, AssetType, Base, Client,
    PhysicalAsset, PhysicalAssetKind, Project, Tenant, User, UserRole,
)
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
    ra = Role(tenant_id=1, code="admin", name="Admin", is_system=True, is_active=True,
              permissions=["edit_planning_all", "assign_resources", "manage_assets"])
    rv = Role(tenant_id=1, code="viewer", name="Viewer", permissions=[], is_system=True, is_active=True)
    s.add_all([ra, rv])
    s.flush()
    admin = User(tenant_id=1, email="a@t1.it", full_name="Anna Admin", hashed_password="x",
                 role=UserRole.admin, role_id=ra.id, is_active=True)
    viewer = User(tenant_id=1, email="v@t1.it", full_name="Vera Viewer", hashed_password="x",
                  role=UserRole.viewer, role_id=rv.id, is_active=True)
    s.add_all([admin, viewer])
    cli = Client(tenant_id=1, name="Produzione")
    s.add(cli)
    s.flush()
    prj = Project(tenant_id=1, code="ART25", title="Arte", client_id=cli.id)
    s.add(prj)
    s.flush()

    def asset(name, state=AssetContentState.online):
        a = Asset(tenant_id=1, filename=name, original_name=name, file_path=f"/up/{name}",
                  file_size=100, mime_type="video/quicktime", asset_type=AssetType.video,
                  uploaded_by=admin.id, project_id=prj.id,
                  proposed_state=AssetProposedState.confirmed, content_state=state)
        s.add(a)
        return a

    f1, f2, f3 = asset("master.mov"), asset("mix.wav", AssetContentState.archived_only), asset("sub.srt")
    lto = PhysicalAsset(tenant_id=1, kind=PhysicalAssetKind.lto, label="L00001",
                        volume="ART25_LTO_01", project_id=prj.id, archive_status="in_archive")
    hdd = PhysicalAsset(tenant_id=1, kind=PhysicalAssetKind.hdd, label="H00001",
                        project_id=prj.id, archive_status="in_archive")
    s.add_all([lto, hdd])
    s.commit()

    def _override():
        yield s

    main_mod.app.dependency_overrides[get_db] = _override

    def client_for(email):
        tok = create_access_token({"sub": email, "tid": 1})
        return TestClient(main_mod.app, headers={"Cookie": f"access_token={tok}"}, follow_redirects=False)

    c = client_for("a@t1.it")
    try:
        with c:
            yield {"admin": c, "client_for": client_for, "s": s, "f1": f1.id, "f2": f2.id,
                   "f3": f3.id, "lto": lto.id, "hdd": hdd.id}
    finally:
        main_mod.app.dependency_overrides.pop(get_db, None)
        s.close()
        engine.dispose()


def _add(c, pa, aid):
    return c.post(f"/physical-assets/api/{pa}/contents/add", data={"digital_asset_id": aid})


def test_put_and_remove_file_keeps_history(env):
    c = env["admin"]
    r = _add(c, env["lto"], env["f2"])
    assert r.status_code == 200, r.text
    m = r.json()
    assert m["is_present"] and m["content_state"] == "archived_only"
    # lo stesso file due volte sullo stesso supporto: no
    assert _add(c, env["lto"], env["f2"]).status_code == 409
    assert c.post(f"/physical-assets/api/{env['lto']}/contents/{m['id']}/remove").status_code == 200
    assert c.get(f"/physical-assets/api/{env['lto']}/contents").json() == []
    hist = c.get(f"/physical-assets/api/{env['lto']}/contents?include_removed=1").json()
    assert len(hist) == 1 and hist[0]["removed_at"] and not hist[0]["is_present"]
    # tolto, si può rimettere
    assert _add(c, env["lto"], env["f2"]).status_code == 200


def test_viewer_cannot_change_contents(env):
    v = env["client_for"]("v@t1.it")
    with v:
        assert _add(v, env["lto"], env["f1"]).status_code == 403


def test_support_history_tells_files_grouped(env):
    c = env["admin"]
    _add(c, env["hdd"], env["f1"])
    ev = [e for e in c.get(f"/physical-assets/archive/api/{env['hdd']}/history").json()
          if e["kind"] == "contents"]
    assert len(ev) == 1 and ev[0]["title"] == "File aggiunto: master.mov"
    assert ev[0]["detail"] == "Anna Admin"
    _add(c, env["hdd"], env["f2"])
    _add(c, env["hdd"], env["f3"])
    ev = [e for e in c.get(f"/physical-assets/archive/api/{env['hdd']}/history").json()
          if e["kind"] == "contents"]
    assert len(ev) == 1 and ev[0]["title"] == "3 file aggiunti"
    assert "master.mov" in ev[0]["detail"]
    mid = c.get(f"/physical-assets/api/{env['hdd']}/contents").json()[0]["id"]
    c.post(f"/physical-assets/api/{env['hdd']}/contents/{mid}/remove")
    titles = [e["title"] for e in c.get(f"/physical-assets/archive/api/{env['hdd']}/history").json()
              if e["kind"] == "contents"]
    assert any(t.startswith("File tolto: ") for t in titles)


def test_file_sheet_lists_supports_present_first(env):
    c, s = env["admin"], env["s"]
    old = now_utc() - timedelta(days=30)
    s.add(AssetMembership(tenant_id=1, physical_asset_id=env["hdd"], asset_id=env["f2"],
                          added_at=old, removed_at=old + timedelta(days=1)))
    # supporto nel cestino: non si mostra
    trashed = PhysicalAsset(tenant_id=1, kind=PhysicalAssetKind.hdd, label="H00099",
                            deleted_at=now_utc(), archive_status="in_archive")
    s.add(trashed)
    s.flush()
    s.add(AssetMembership(tenant_id=1, physical_asset_id=trashed.id, asset_id=env["f2"]))
    s.commit()
    _add(c, env["lto"], env["f2"])
    d = c.get(f"/media/api/asset/digital/{env['f2']}").json()
    sup = d["supports"]
    assert [x["label"] for x in sup] == ["L00001", "H00001"]
    assert sup[0]["present"] and sup[0]["kind"] == "lto" and sup[0]["volume"] == "ART25_LTO_01"
    assert not sup[1]["present"] and sup[1]["removed_at"]
    assert d["media_count"] == 1


def test_support_page_edit_controls_only_with_permission(env):
    html = env["admin"].get(f"/physical-assets/{env['lto']}").text
    assert 'data-can-edit="1"' in html and 'id="it-add-file"' in html
    assert 'value="contents"' in html
    v = env["client_for"]("v@t1.it")
    with v:
        html = v.get(f"/physical-assets/{env['lto']}").text
    assert 'data-can-edit="0"' in html and 'id="it-add-file"' not in html


def test_i18n_five_languages():
    src = (ROOT / "app/static/js/i18n.js").read_text(encoding="utf-8")
    keys = ["media.sup.title", "media.sup.none", "media.sup.add", "media.sup.searchPh",
            "media.sup.since", "media.sup.removedOn", "media.sup.remove", "media.sup.removeConfirm",
            "media.sup.added", "media.sup.removed", "media.sup.noResults", "media.sup.history",
            "arc.it.show_removed", "arc.it.add_file", "arc.it.file_search_ph", "pa.arch.ev.contents"]
    for k in keys:
        m = re.search(r"^\s*'" + re.escape(k) + r"':\s*\{([^\n]*)\}", src, re.M)
        assert m, k
        for lang in ("it", "en", "fr", "de", "es"):
            assert re.search(r"\b" + lang + r":\s*['\"]", m.group(1)), (k, lang)
