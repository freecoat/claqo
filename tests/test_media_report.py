"""Media Library α.364: report asset CSV/PDF tipo YoYotta, progetti multipli,
descrizione, import senza consegna."""
import io
import json

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.main as main_mod
from app.models.models import (
    Asset, AssetProject, AssetProposedState, AssetType, Base, Client, Project,
    StorageVolume, Tenant, User, UserRole,
)
from app.services.auth import create_access_token


@pytest.fixture
def env(monkeypatch, tmp_path):
    import app.database as database
    from app.database import get_db
    e = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False},
                      poolclass=StaticPool, future=True)
    Base.metadata.create_all(e)
    S = sessionmaker(bind=e, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(database, "engine", e)
    monkeypatch.setattr(database, "SessionLocal", S)
    s = S()
    s.add_all([Tenant(id=1, name="T", slug="t", is_active=True), Tenant(id=2, name="T2", slug="t2", is_active=True)])
    s.add(User(id=1, tenant_id=1, email="admin@t.local", full_name="Admin", hashed_password="x",
               role=UserRole.admin, is_active=True))
    s.flush()
    cl = Client(tenant_id=1, name="Fandango"); s.add(cl); s.flush()
    p1 = Project(tenant_id=1, client_id=cl.id, code="ABU25", title="Abu")
    p2 = Project(tenant_id=1, client_id=cl.id, code="SKY26", title="Serie Sky")
    cl2 = Client(tenant_id=2, name="Altro"); s.add(cl2); s.flush()
    p3 = Project(tenant_id=2, client_id=cl2.id, code="X", title="Altro tenant")
    s.add_all([p1, p2, p3]); s.flush()
    root = tmp_path / "NAS"; (root / "OUT" / "EP01").mkdir(parents=True)
    vol = StorageVolume(tenant_id=1, name="NAS Post", mount_path=str(root), is_active=True)
    s.add(vol); s.flush()
    tech = {"container": {"format": "mov,mp4,m4a", "duration_sec": 3725.4},
            "video": {"width": 3840, "height": 2160, "codec": "prores", "framerate": 25.0},
            "audio": [{"codec": "pcm_s24le", "channels": 6, "sample_rate": 48000}, {"codec": "pcm_s24le", "channels": 2}]}
    a1 = Asset(tenant_id=1, filename="EP01_MASTER.mov", original_name="EP01_MASTER_ProRes4444_UHD_HDR_v03_FINAL.mov",
               file_path=str(root / "OUT/EP01/EP01_MASTER.mov"), rel_path="OUT/EP01/EP01_MASTER.mov",
               file_size=5 * 1024 ** 3, mime_type="video/quicktime", asset_type=AssetType.video, uploaded_by=1,
               project_id=p1.id, storage_volume_id=vol.id, checksum_xxhash="a1b2c3d4e5f60718",
               proposed_state=AssetProposedState.confirmed, tech_specs_json=tech)
    a2 = Asset(tenant_id=1, filename="mix.wav", original_name="mix.wav", file_path=str(root / "OUT/mix.wav"),
               rel_path="OUT/mix.wav", file_size=2048, mime_type="audio/wav", asset_type=AssetType.audio,
               uploaded_by=1, proposed_state=AssetProposedState.confirmed)
    a3 = Asset(tenant_id=2, filename="segreto.mov", original_name="segreto.mov", file_path="/x/segreto.mov",
               file_size=1, mime_type="video/quicktime", asset_type=AssetType.video, uploaded_by=1,
               proposed_state=AssetProposedState.confirmed)
    s.add_all([a1, a2, a3]); s.commit()
    main_mod.app.dependency_overrides[get_db] = lambda: s
    tok = create_access_token({"sub": "admin@t.local", "tid": 1})
    with TestClient(main_mod.app, headers={"Cookie": f"access_token={tok}"}) as c:
        yield {"c": c, "s": s, "p1": p1, "p2": p2, "p3": p3, "a1": a1, "a2": a2, "a3": a3, "vol": vol, "root": root}
    main_mod.app.dependency_overrides.pop(get_db, None)


def _items(*assets):
    return json.dumps([{"nature": "digital", "id": a.id} for a in assets])


def _pdf_text(b):
    return "\n".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(b)).pages)


def test_report_csv_selected(env):
    c, a1, a2 = env["c"], env["a1"], env["a2"]
    r = c.post("/media/api/report", data={"format": "csv", "items": _items(a1, a2),
                                          "columns": "name,path,volume,vcodec,res,fps,duration,audio,size,checksum,projects"})
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("text/csv")
    text = r.content.decode("utf-8")
    assert text.startswith("﻿")
    lines = text.lstrip("﻿").splitlines()
    assert lines[0].startswith("Nome file,Percorso,Volume,Codec,Risoluzione,Fps,Durata,Audio,Dimensione,Checksum")
    assert lines[0].endswith(",Byte")
    row = lines[1]
    assert "EP01_MASTER_ProRes4444_UHD_HDR_v03_FINAL.mov" in row and "OUT/EP01/EP01_MASTER.mov" in row
    assert "NAS Post" in row and "PRORES" in row and "3840×2160" in row and "01:02:05" in row
    assert "PCM_S24LE 6ch 48 kHz (+1)" in row and "5,0 GB" in row and "a1b2c3d4e5f60718" in row and "ABU25" in row
    assert row.endswith(str(5 * 1024 ** 3))


def test_report_pdf_grouped_and_tenant(env):
    c = env["c"]
    r = c.post("/media/api/report", data={"format": "pdf", "items": _items(env["a1"], env["a2"], env["a3"]),
                                          "group": "folder", "subtitle": "Selezione manuale",
                                          "labels": json.dumps({"title": "Asset report"})})
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "application/pdf"
    t = _pdf_text(r.content)
    assert "Asset report" in t and "Selezione manuale" in t
    assert "OUT/EP01" in t and "EP01_MASTER" in t and "mix.wav" in t
    assert "segreto" not in t                       # altro tenant escluso
    assert "Pagina 1 di 1" in t


def test_report_from_filters_and_validation(env):
    c = env["c"]
    r = c.post("/media/api/report", data={"format": "csv", "filters": json.dumps({"nature": "digital", "q": "mix"})})
    assert r.status_code == 200
    body = r.content.decode("utf-8")
    assert "mix.wav" in body and "EP01" not in body
    assert c.post("/media/api/report", data={"format": "xls"}).status_code == 400
    assert c.post("/media/api/report", data={"format": "csv", "columns": "name,boh"}).status_code == 400
    assert c.post("/media/api/report", data={"format": "pdf", "group": "x"}).status_code == 400
    assert c.post("/media/api/report", data={"format": "csv", "items": _items(env["a1"]),
                                             "columns": "name,size", "headers": '["solo uno"]'}).status_code == 400
    assert c.post("/media/api/report", data={"format": "csv", "filters": json.dumps({"q": "nessunmatch"})}).status_code == 400


def test_set_projects_and_detail(env):
    c, s, a2, p1, p2, p3 = env["c"], env["s"], env["a2"], env["p1"], env["p2"], env["p3"]
    r = c.post(f"/media/api/asset/digital/{a2.id}/projects", data={"project_ids": f"{p2.id},{p1.id}"})
    assert r.status_code == 200, r.text
    d = c.get(f"/media/api/asset/digital/{a2.id}").json()
    assert [p["code"] for p in d["projects"]] == ["SKY26", "ABU25"]
    assert d["file_path"].endswith("mix.wav") and d["mime_type"] == "audio/wav"
    # sostituzione: resta solo p1
    c.post(f"/media/api/asset/digital/{a2.id}/projects", data={"project_ids": str(p1.id)})
    s.refresh(a2)
    assert a2.project_id == p1.id
    assert {x.project_id for x in s.execute(select(AssetProject).where(AssetProject.asset_id == a2.id)).scalars()} == {p1.id}
    # svuota
    c.post(f"/media/api/asset/digital/{a2.id}/projects", data={"project_ids": ""})
    s.refresh(a2)
    assert a2.project_id is None
    assert c.post(f"/media/api/asset/digital/{a2.id}/projects", data={"project_ids": str(p3.id)}).status_code == 404
    assert c.post(f"/media/api/asset/digital/{env['a3'].id}/projects", data={"project_ids": ""}).status_code == 404
    # descrizione
    assert c.post(f"/media/api/asset/digital/{a2.id}/description", data={"description": "  Mix 5.1 finale  "}).status_code == 200
    s.refresh(a2)
    assert a2.description == "Mix 5.1 finale"


def test_ingest_without_delivery_with_projects(env):
    c, s, root, p1, p2 = env["c"], env["s"], env["root"], env["p1"], env["p2"]
    f = root / "OUT" / "nuovo.mov"; f.write_bytes(b"x" * 10)
    r = c.post("/media/api/ingest", data={"files": json.dumps([{"path": str(f)}]),
                                          "project_ids": f"{p2.id},{p1.id}"})
    assert r.status_code == 200, r.text
    assert r.json()["created"] == 1 and r.json()["deliverable_id"] is None and r.json()["linked"] == 0
    a = s.query(Asset).filter(Asset.filename == "nuovo.mov").one()
    assert a.project_id == p2.id and a.job_id is None
    assert {x.project_id for x in s.execute(select(AssetProject).where(AssetProject.asset_id == a.id)).scalars()} == {p1.id, p2.id}
    # anche senza progetti né consegna
    g = root / "OUT" / "libero.mov"; g.write_bytes(b"y" * 3)
    r = c.post("/media/api/ingest", data={"files": json.dumps([{"path": str(g)}])})
    assert r.status_code == 200 and r.json()["created"] == 1
    assert c.post("/media/api/ingest", data={"files": json.dumps([{"path": str(g)}]),
                                             "project_ids": str(env["p3"].id)}).status_code == 404


def test_i18n_keys_and_assets():
    import re
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / "app"
    i18n = (root / "static/js/i18n.js").read_text(encoding="utf-8")
    js = (root / "static/js/media_detail.js").read_text(encoding="utf-8")
    tpl = (root / "templates/pages/media_library.html").read_text(encoding="utf-8")
    keys = set(re.findall(r"T\('((?:mr|mld)\.[a-z_]+)'\)", js)) | set(re.findall(r'data-i18n="((?:mr|mld)\.[a-z_]+)"', tpl))
    keys |= {"media.ingest.mode.none", "media.ingest.confirm2"}
    assert len(keys) > 30
    for k in keys:
        m = re.search(r"^'" + re.escape(k) + r"': \{(.*)\},$", i18n, re.M)
        assert m, k
        for lang in ("it", "en", "fr", "de", "es"):
            assert lang + ":" in m.group(1), (k, lang)
    assert "media_detail.js" in tpl and "project_multi.js" in tpl


def test_tpn_hidden_projects_kept_and_not_shown(env):
    """Utente non admin che vede solo ABU25: SKY26 non compare nella scheda né
    nel report, sostituire i progetti non lo toglie, e un asset già registrato
    che non vede non viene ricollegato dall'import."""
    from app.models.models import ProjectAccessGrant, Role
    s, c0, a1, a2, p1, p2, root = env["s"], env["c"], env["a1"], env["a2"], env["p1"], env["p2"], env["root"]
    c0.post(f"/media/api/asset/digital/{a1.id}/projects", data={"project_ids": f"{p1.id},{p2.id}"})
    role = Role(tenant_id=1, code="op", name="Op", permissions=["manage_assets"], is_system=False, is_active=True)
    s.add(role); s.flush()
    op = User(tenant_id=1, email="op@t.local", full_name="Op", hashed_password="x",
              role=UserRole.staff, role_id=role.id, is_active=True)
    s.add(op); s.flush()
    s.add(ProjectAccessGrant(tenant_id=1, project_id=p1.id, user_id=op.id)); s.commit()
    hdr = {"Cookie": f"access_token={create_access_token({'sub': 'op@t.local', 'tid': 1})}"}
    d = c0.get(f"/media/api/asset/digital/{a1.id}", headers=hdr).json()
    assert [p["code"] for p in d["projects"]] == ["ABU25"]
    csv_text = c0.post("/media/api/report", headers=hdr, data={"format": "csv", "items": _items(a1),
                                                              "columns": "name,projects"}).content.decode("utf-8")
    assert "ABU25" in csv_text and "SKY26" not in csv_text
    r = c0.post(f"/media/api/asset/digital/{a1.id}/projects", headers=hdr, data={"project_ids": str(p1.id)})
    assert r.status_code == 200 and [p["code"] for p in r.json()["projects"]] == ["ABU25"]
    links = {x.project_id for x in s.execute(select(AssetProject).where(AssetProject.asset_id == a1.id)).scalars()}
    assert links == {p1.id, p2.id}
    s.refresh(a1)
    assert a1.project_id == p1.id
    # svuotare i progetti visibili non può spostare l'asset su uno nascosto
    assert c0.post(f"/media/api/asset/digital/{a1.id}/projects", headers=hdr, data={"project_ids": ""}).status_code == 400
    s.refresh(a1)
    assert a1.project_id == p1.id
    # import: a2 (senza progetto, di admin) non è visibile a op → non si ricollega
    root.joinpath("OUT", "mix.wav").write_bytes(b"m" * 2048)
    r = c0.post("/media/api/ingest", headers=hdr, data={"files": json.dumps([{"path": a2.file_path}]),
                                                      "project_ids": str(p1.id)})
    assert r.status_code == 200, r.text
    assert r.json()["skipped_duplicates"] == 1 and r.json()["created"] == 0
    s.refresh(a2)
    assert a2.project_id is None
    assert not list(s.execute(select(AssetProject).where(AssetProject.asset_id == a2.id)).scalars())


def test_report_pdf_fonts(env):
    c, a1 = env["c"], env["a1"]
    from app.services.pdf_style import FONTS
    for key in FONTS:
        r = c.post("/media/api/report", data={"format": "pdf", "items": _items(a1), "font": key})
        assert r.status_code == 200, (key, r.text)
        assert "EP01_MASTER" in _pdf_text(r.content)
    r = c.post("/media/api/report", data={"format": "pdf", "items": _items(a1), "font": "plex"})
    assert b"IBMPlexSans" in r.content
    assert c.post("/media/api/report", data={"format": "pdf", "items": _items(a1), "font": "comic"}).status_code == 400
