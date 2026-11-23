"""Registro copie YoYotta / MHL — porting Frame MAM, fase 3 (v3.5.0-alpha.172.315).

Copre: import CSV YoYotta a livello file (abbinamento destinazione per volume,
progetto ereditato, elenco file sul disco di destinazione), salto dei report
già importati, MHL v1 e v2, tabella incollata (una riga = una copia, esito
verifica), file non riconoscibili, copia manuale con abbinamento automatico,
modifica, eliminazione e reimport, ricollegamento, storico del supporto,
permessi e isolamento tenant.
"""
import io

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.models import Role
from app.models.models import (
    AssetMembership, Base, Client, PhysicalAsset, PhysicalAssetKind, PhysicalCopy, Project,
    Tenant, User, UserRole,
)
from app.services import physical_copies as svc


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
    r1 = Role(tenant_id=1, code="cp_admin", name="Admin", permissions=perms, is_system=True, is_active=True)
    rv = Role(tenant_id=1, code="cp_view", name="Viewer", permissions=[], is_system=True, is_active=True)
    r2 = Role(tenant_id=2, code="cp_admin2", name="Admin", permissions=perms, is_system=True, is_active=True)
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
    prj2 = Project(tenant_id=1, code="MARE", title="Mare Nostrum", client_id=cli.id)
    s.add_all([prj, prj2]); s.flush()
    a1 = PhysicalAsset(tenant_id=1, kind=PhysicalAssetKind.raid, label="R00001", volume="ART25_RAW",
                       project_id=prj.id, qr_code_token="t1")
    a2 = PhysicalAsset(tenant_id=1, kind=PhysicalAssetKind.lto, label="L00001", volume="ART25_LTO",
                       project_id=prj.id, qr_code_token="t2")
    # stesso volume su due supporti: abbinamento ambiguo → nessun collegamento
    d1 = PhysicalAsset(tenant_id=1, kind=PhysicalAssetKind.raid, label="R00002", volume="DUP", qr_code_token="t3")
    d2 = PhysicalAsset(tenant_id=1, kind=PhysicalAssetKind.raid, label="R00003", volume="DUP", qr_code_token="t4")
    other = PhysicalAsset(tenant_id=2, kind=PhysicalAssetKind.raid, label="R00001", volume="ART25_LTO",
                          qr_code_token="t5")
    s.add_all([a1, a2, d1, d2, other]); s.commit()

    def _override():
        yield s

    main_mod.app.dependency_overrides[get_db] = _override

    def client_for(email, tid):
        from app.services.auth import create_access_token as cat
        tok = cat({"sub": email, "tid": tid})
        return TestClient(main_mod.app, headers={"Cookie": f"access_token={tok}"}, follow_redirects=False)

    admin = client_for("a@t1.it", 1)
    try:
        with admin:
            yield {"c": admin, "client_for": client_for, "s": s, "prj": prj.id, "prj2": prj2.id,
                   "a1": a1.id, "a2": a2.id, "other": other.id}
    finally:
        main_mod.app.dependency_overrides.pop(get_db, None)
        s.close(); engine.dispose()


YOYO_CSV = (
    "File Name,Path,Size,xxHash,Transfer Date\n"
    "A001C001.mov,/Volumes/ART25_LTO/ART25/A001/A001C001.mov,1000000000,aa11,2026-11-20 10:00\n"
    "A001C002.mov,/Volumes/ART25_LTO/ART25/A001/A001C002.mov,500000000,bb22,2026-11-20 10:05\n"
    "B001C001.mov,/Volumes/ART25_LTO/ART25/B001/B001C001.mov,250000000,cc33,2026-11-20 10:10\n"
)


def _import(env, files, client=None):
    c = client or env["c"]
    payload = [("files", (name, io.BytesIO(data.encode() if isinstance(data, str) else data), "text/plain"))
               for name, data in files]
    return c.post("/physical-assets/copies/api/import", files=payload)


# ── Parser ──────────────────────────────────────────────────

def test_parse_yoyotta_file_level_csv():
    [o] = svc.parse_report("ART25_job_2026-11-21_1830.csv", YOYO_CSV.encode())
    assert o["origin"] == "yoyotta_csv" and o["job_name"] == "ART25_job_2026-11-21_1830"
    assert o["copied_at"].isoformat() == "2026-11-21T18:30:00"   # data dal nome del file
    assert o["destination"] == "ART25_LTO" and o["source"] == "A001, B001"
    assert o["file_count"] == 3 and o["size_gb"] == 1.75 and o["checksum_types"] == "xxHash"
    assert o["entries"][0] == {"filename": "A001C001.mov", "path": "/Volumes/ART25_LTO/ART25/A001/A001C001.mov",
                               "size_bytes": 1000000000, "checksum": "aa11"}


def test_parse_semicolon_csv_and_dates():
    txt = "Filename;Size (MB);MD5\nclip.mov;1500;abc\n"
    [o] = svc.parse_report("report.csv", txt.encode())
    assert o["size_gb"] == 1.5 and o["checksum_types"] == "MD5"
    assert svc.parse_any_date("21/11/2026 18:30").isoformat() == "2026-11-21T18:30:00"
    assert svc.parse_any_date("boh") is None
    assert svc.normalize_verification("Verified") == "ok"
    assert svc.normalize_verification("Checksum mismatch") == "error"


def test_parse_mhl_v1_and_v2():
    v1 = """<?xml version="1.0" encoding="UTF-8"?>
<hashlist version="1.1"><creatorinfo><hostname>mac-dit</hostname><tool>YoYotta 3.2</tool>
<startdate>2026-11-20T09:00:00Z</startdate></creatorinfo>
<hash><file>R00001/A001/a.mov</file><size>2000000000</size><xxhash64be>ff01</xxhash64be></hash>
<hash><file>R00001/A001/b.mov</file><size>1000000000</size><md5>aa</md5></hash></hashlist>"""
    [o] = svc.parse_report("ART25.mhl", v1.encode())
    assert o["origin"] == "mhl" and o["file_count"] == 2 and o["size_gb"] == 3.0
    assert o["source"] == "R00001" and o["operator"] == "YoYotta 3.2"
    assert o["checksum_types"] == "MD5 + XXH64" and o["copied_at"].isoformat() == "2026-11-20T09:00:00"
    assert "host mac-dit" in o["notes"]
    v2 = """<?xml version="1.0"?><hashlist version="2.0" xmlns="urn:ASC:MHL:v2.0">
<creatorinfo><creationdate>2026-11-22T08:00:00</creationdate><tool version="1.0">ascmhl</tool></creatorinfo>
<hashes><hash><path size="4000000000">CARD1/x.mxf</path><xxh64>11</xxh64></hash></hashes></hashlist>"""
    [o2] = svc.parse_report("x.xml", v2.encode())
    assert o2["file_count"] == 1 and o2["size_gb"] == 4.0 and o2["operator"] == "ascmhl 1.0"


# ── Import ──────────────────────────────────────────────────

def test_import_csv_links_dest_project_and_listing(env):
    r = _import(env, [("ART25_2026-11-21_1830.csv", YOYO_CSV)])
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["copies"] == 1 and j["linked"] == 1 and j["files_listed"] == 3 and j["skipped"] == 0
    s = env["s"]
    c = s.query(PhysicalCopy).one()
    assert c.dest_asset_id == env["a2"] and c.source_asset_id is None
    assert c.project_id == env["prj"]                 # ereditato dal supporto
    assert c.report_sha256 and c.created_by_user_id
    paths = {m.path_on_media for m in s.query(AssetMembership).filter_by(physical_asset_id=env["a2"])}
    assert "/Volumes/ART25_LTO/ART25/B001/B001C001.mov" in paths and len(paths) == 3

    lst = env["c"].get("/physical-assets/copies/api").json()
    assert lst[0]["dest_asset"]["label"] == "L00001" and lst[0]["project_code"] == "ART25"
    assert env["c"].get(f"/physical-assets/copies/api?asset_id={env['a2']}").json()[0]["id"] == c.id
    assert env["c"].get("/physical-assets/copies/api?q=B001").json()[0]["id"] == c.id
    assert env["c"].get("/physical-assets/copies/api?q=ART25").json()   # via codice progetto


def test_reimport_skips_same_report_and_dupes_in_batch(env):
    _import(env, [("a.csv", YOYO_CSV)])
    j = _import(env, [("rinominato.csv", YOYO_CSV), ("b.csv", YOYO_CSV.replace("aa11", "zz99")),
                      ("b_copia.csv", YOYO_CSV.replace("aa11", "zz99"))]).json()
    assert j["copies"] == 1 and j["skipped"] == 2
    assert env["s"].query(PhysicalCopy).count() == 2


def test_mhl_with_dtd_rejected():
    bomb = ('<?xml version="1.0"?><!DOCTYPE l [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;">]>'
            '<hashlist><hash><file>&b;</file><size>1</size></hash></hashlist>')
    assert svc.parse_report("x.mhl", bomb.encode()) == []


def test_import_bad_files(env):
    j = _import(env, [("vuoto.csv", ""), ("note.txt", "solo testo\n"), ("rotto.mhl", "<hashlist><hash>")]).json()
    assert j["copies"] == 0 and j["bad"] == 3
    assert {d["status"] for d in j["details"]} == {"bad"}


def test_ambiguous_name_not_linked(env):
    csv_ = "Filename,Size,MD5,Destination\nx.mov,10,aa,DUP\n"
    _import(env, [("dup.csv", csv_)])
    c = env["s"].query(PhysicalCopy).one()
    assert c.dest_asset_id is None and c.destination == "DUP"


def test_paste_job_table(env):
    table = ("Date\tJob\tProject\tSource\tDestination\tFiles\tSize\tStatus\tOperator\tExtra\n"
             "2026-11-19 14:00\tJ-001\tMare Nostrum\tR00001\tL00001\t120\t1.5 TB\tVerified\tLuca\tx1\n"
             "2026-11-19 16:00\tJ-002\t\tCARD9\tLTO999\t10\t200\tChecksum error\tLuca\t\n")
    r = env["c"].post("/physical-assets/copies/api/paste", data={"text": table})
    assert r.status_code == 200, r.text
    assert r.json() == {"copies": 2, "linked": 1, "skipped": 0}
    s = env["s"]
    c1 = s.query(PhysicalCopy).filter_by(job_name="J-001").one()
    assert c1.origin == "yoyotta_web" and c1.size_gb == 1500 and c1.file_count == 120
    assert c1.verification == "ok" and c1.source_asset_id == env["a1"] and c1.dest_asset_id == env["a2"]
    assert c1.project_id == env["prj2"]               # dal titolo nel report, non dal supporto
    assert "Extra: x1" in c1.notes
    c2 = s.query(PhysicalCopy).filter_by(job_name="J-002").one()
    assert c2.verification == "error" and c2.source_asset_id is None
    cnt = env["c"].get("/physical-assets/copies/api/counts").json()
    assert cnt == {"all": 2, "error": 1, "unlinked": 1}
    assert len(env["c"].get("/physical-assets/copies/api?verification=error").json()) == 1
    # stessa tabella di nuovo → saltata
    assert env["c"].post("/physical-assets/copies/api/paste", data={"text": table}).json()["skipped"] == 1
    assert env["c"].post("/physical-assets/copies/api/paste", data={"text": "  "}).status_code == 400


# ── Manuale / modifica / eliminazione ───────────────────────

def test_manual_copy_crud(env):
    c = env["c"]
    assert c.post("/physical-assets/copies/api", data={"notes": "x"}).status_code == 400
    r = c.post("/physical-assets/copies/api", data={
        "copied_at": "2026-11-22T11:15", "job_name": "manuale", "source": "ART25_RAW",
        "destination": "L00001", "source_asset_id": "auto", "dest_asset_id": "auto",
        "file_count": "12", "size_gb": "3,5", "verification": "ok"})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["source_asset"]["id"] == env["a1"] and j["dest_asset"]["id"] == env["a2"]
    assert j["origin"] == "manual" and j["operator"] == "Anna Admin" and j["size_gb"] == 3.5
    assert j["project_id"] == env["prj"] and j["copied_at"] == "2026-11-22T11:15:00"

    r = c.put(f"/physical-assets/copies/api/{j['id']}", data={
        "dest_asset_id": "", "verification": "ERRORE", "project_id": str(env["prj2"])})
    assert r.status_code == 200, r.text
    j2 = r.json()
    assert j2["dest_asset"] is None and j2["verification"] == "error" and j2["project_id"] == env["prj2"]
    assert j2["source_asset"]["id"] == env["a1"]     # campi non inviati restano
    assert c.put(f"/physical-assets/copies/api/{j['id']}", data={"dest_asset_id": str(env["other"])}).status_code == 400
    assert c.put(f"/physical-assets/copies/api/{j['id']}", data={"copied_at": "ieri"}).status_code == 400
    assert c.put(f"/physical-assets/copies/api/{j['id']}", data={"file_count": "tanti"}).status_code == 400

    assert c.delete(f"/physical-assets/copies/api/{j['id']}").status_code == 200
    assert c.get("/physical-assets/copies/api").json() == []
    assert c.put(f"/physical-assets/copies/api/{j['id']}", data={"notes": "x"}).status_code == 404


def test_deleted_report_can_be_reimported(env):
    _import(env, [("a.csv", YOYO_CSV)])
    cid = env["s"].query(PhysicalCopy).one().id
    env["c"].delete(f"/physical-assets/copies/api/{cid}")
    assert _import(env, [("a.csv", YOYO_CSV)]).json()["copies"] == 1


def test_relink_after_new_asset(env):
    csv_ = "Filename,Size,MD5,Destination\nx.mov,10,aa,NUOVO_LTO\n"
    _import(env, [("n.csv", csv_)])
    s = env["s"]
    assert s.query(PhysicalCopy).one().dest_asset_id is None
    na = PhysicalAsset(tenant_id=1, kind=PhysicalAssetKind.lto, label="L00009", volume="nuovo_lto",
                       project_id=env["prj2"], qr_code_token="t9")
    s.add(na); s.commit()
    assert env["c"].post("/physical-assets/copies/api/relink").json() == {"relinked": 1}
    c = s.query(PhysicalCopy).one()
    assert c.dest_asset_id == na.id and c.project_id == env["prj2"]


def test_asset_history_shows_copies(env):
    _import(env, [("ART25_2026-11-21_1830.csv", YOYO_CSV)])
    ev = env["c"].get(f"/physical-assets/archive/api/{env['a2']}/history").json()
    cp = [e for e in ev if e["kind"] == "copy"]
    assert len(cp) == 1 and cp[0]["title"] == "Copia ricevuta da A001, B001"
    assert "3 file" in cp[0]["detail"] and cp[0]["ts"] == "2026-11-21T18:30:00"


# ── Permessi / tenant ───────────────────────────────────────

def test_viewer_cannot_write(env):
    v = env["client_for"]("v@t1.it", 1)
    assert _import(env, [("a.csv", YOYO_CSV)], client=v).status_code == 403
    assert v.post("/physical-assets/copies/api/paste", data={"text": "a\tb\n1\t2"}).status_code == 403
    assert v.post("/physical-assets/copies/api", data={"job_name": "x"}).status_code == 403
    assert v.get("/physical-assets/copies/api").status_code == 200


def test_tenant_isolation(env):
    _import(env, [("a.csv", YOYO_CSV)])
    cid = env["s"].query(PhysicalCopy).one().id
    t2 = env["client_for"]("a@t2.it", 2)
    assert t2.get("/physical-assets/copies/api").json() == []
    assert t2.put(f"/physical-assets/copies/api/{cid}", data={"notes": "x"}).status_code == 404
    assert t2.delete(f"/physical-assets/copies/api/{cid}").status_code == 404
    # stesso report nel tenant 2: non è "già importato", e si abbina al suo supporto
    j = _import(env, [("a.csv", YOYO_CSV)], client=t2).json()
    assert j["copies"] == 1 and j["skipped"] == 0
    c2 = env["s"].query(PhysicalCopy).filter_by(tenant_id=2).one()
    assert c2.dest_asset_id == env["other"]


def test_page_renders(env):
    r = env["c"].get("/physical-assets/copies/")
    assert r.status_code == 200 and "cp-import-btn" in r.text
