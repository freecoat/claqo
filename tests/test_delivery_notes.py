"""Bolle firmate — porting Frame MAM, fase 2 (v3.5.0-alpha.172.314).

Copre: creazione entrata/uscita (movimenti, stato e location dei supporti,
scheda creata al volo), validazioni, numerazione configurabile, firme e
sigillo SHA-256, blocco dopo la prima firma, verifica integrità (anche dopo
una manomissione), annullamento, PDF, elenco/contatori, isolamento tenant.
"""
import base64
import json
from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.models import Role
from app.models.models import (
    AssetMovement, Base, Client, DeliveryNote, NumberingConfig, PhysicalAsset,
    PhysicalAssetKind, PhysicalLocation, Project, Tenant, User, UserRole,
)

def _png_b64() -> str:
    import io
    from PIL import Image, ImageDraw
    im = Image.new("RGBA", (120, 40), (0, 0, 0, 0))
    ImageDraw.Draw(im).line([(5, 30), (40, 8), (80, 32), (115, 10)], fill=(15, 23, 42, 255), width=3)
    buf = io.BytesIO(); im.save(buf, "PNG")
    return base64.b64encode(buf.getvalue()).decode()


SIG = "data:image/png;base64," + _png_b64()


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
    s.add_all([Tenant(id=1, name="Frame", slug="t1", is_active=True, legal_name="Frame by Frame S.p.A.",
                      street_address="Via Valadier, 42", zip_code="00193", city="Roma", province="RM",
                      vat_number="04410261004"),
               Tenant(id=2, name="Altro", slug="t2", is_active=True)])
    s.flush()
    perms = ["edit_planning_all", "assign_resources", "manage_settings_global"]
    r1 = Role(tenant_id=1, code="admin", name="Admin", permissions=perms, is_system=True, is_active=True)
    rop = Role(tenant_id=1, code="op", name="Op", permissions=["assign_resources"], is_system=True, is_active=True)
    r2 = Role(tenant_id=2, code="admin2", name="Admin", permissions=perms, is_system=True, is_active=True)
    s.add_all([r1, rop, r2]); s.flush()
    s.add_all([
        User(tenant_id=1, email="a@t1.it", full_name="Anna Admin", hashed_password="x",
             role=UserRole.admin, role_id=r1.id, is_active=True),
        User(tenant_id=1, email="o@t1.it", full_name="Oscar Operatore", hashed_password="x",
             role=UserRole.viewer, role_id=rop.id, is_active=True),
        User(tenant_id=2, email="a@t2.it", full_name="Altro", hashed_password="x",
             role=UserRole.admin, role_id=r2.id, is_active=True),
    ])
    cli = Client(tenant_id=1, name="Produzione Uno", address="Via Roma 1", zip_code="20100",
                 city="Milano", province="MI", contact_name="Luca")
    cli2 = Client(tenant_id=2, name="Cliente T2")
    s.add_all([cli, cli2]); s.flush()
    prj = Project(tenant_id=1, code="ART25", title="Arte", client_id=cli.id)
    s.add(prj); s.flush()
    loc = PhysicalLocation(tenant_id=1, code="LOC01", name="Front Desk", kind="reception")
    s.add(loc); s.flush()
    a1 = PhysicalAsset(tenant_id=1, kind=PhysicalAssetKind.raid, label="R00001", volume="ART25_RAW",
                       project_id=prj.id, qr_code_token="t1", archive_status="in_archive", location_id=loc.id)
    a2 = PhysicalAsset(tenant_id=1, kind=PhysicalAssetKind.lto, label="L00001", volume="ART25_LTO",
                       project_id=prj.id, qr_code_token="t2", archive_status="in_archive")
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
            yield {"c": admin, "client_for": client_for, "s": s, "cli": cli.id, "cli2": cli2.id,
                   "prj": prj.id, "loc": loc.id, "a1": a1.id, "a2": a2.id}
    finally:
        main_mod.app.dependency_overrides.pop(get_db, None)
        s.close(); engine.dispose()


def _create(env, direction="out", lines=None, **extra):
    data = {"direction": direction, "client_id": env["cli"], "project_id": env["prj"],
            "note_date": "2026-11-22T10:30", "referent": "Luca Rossi", "po": "PO-77",
            "lines_json": json.dumps(lines if lines is not None else [
                {"physical_asset_id": env["a1"], "contents": "girato giorno 1"},
                {"physical_asset_id": env["a2"], "contents": "backup"},
                {"item_label": "Scheda SD 64GB", "contents": "foto di scena"},
            ])}
    data.update(extra)
    return env["c"].post("/physical-assets/delivery-notes/api", data=data)


# ── Creazione ───────────────────────────────────────────────

def test_create_out_note_moves_assets(env):
    r = _create(env)
    assert r.status_code == 200, r.text
    n = r.json()
    year = datetime.utcnow().year
    assert n["number"] == f"DDT-{year}-001" and n["status"] == "to_sign"
    assert [l["item_label"] for l in n["lines"]] == ["ART25_RAW", "ART25_LTO", "Scheda SD 64GB"]
    assert n["lines"][2]["physical_asset_id"] is None and n["lines"][2]["movement_id"] is None
    assert n["recipient"]["name"] == "Produzione Uno" and n["recipient"]["zip_city"] == "20100 Milano (MI)"
    assert n["sender"]["name"] == "Frame by Frame S.p.A."
    s = env["s"]
    mvs = s.query(AssetMovement).filter_by(delivery_note_number=n["number"]).all()
    assert len(mvs) == 2 and {m.movement_type.value for m in mvs} == {"outgest"}
    a1 = s.get(PhysicalAsset, env["a1"])
    assert a1.archive_status == "out" and a1.location_id is None
    assert a1.withdrawn_by == "Luca Rossi" and str(a1.withdrawn_at) == "2026-11-22"


def test_create_in_note_creates_asset_and_places_it(env):
    r = _create(env, direction="in", intake_location_id=env["loc"], lines=[
        {"item_label": "NUOVO_SSD", "contents": "rushes", "create_asset": True, "kind": "ssd"},
        {"item_label": "busta documenti", "contents": "contratti"},
    ])
    assert r.status_code == 200, r.text
    n = r.json()
    new_id = n["lines"][0]["physical_asset_id"]
    assert new_id and n["lines"][0]["movement_id"] and n["lines"][1]["physical_asset_id"] is None
    a = env["s"].get(PhysicalAsset, new_id)
    assert a.kind.value == "ssd" and a.volume == "NUOVO_SSD" and a.project_id == env["prj"]
    assert a.owner_client_id == env["cli"] and a.location_id == env["loc"]
    assert a.archive_status == "in_archive" and a.deposited_by == "Luca Rossi"


@pytest.mark.parametrize("lines,code", [
    ([], 400),
    ([{"item_label": "", "contents": ""}], 400),
    ([{"physical_asset_id": 999999}], 400),
])
def test_create_validations(env, lines, code):
    assert _create(env, lines=lines).status_code == code


def test_create_rejects_out_asset_duplicates_and_foreign_client(env):
    c = env["c"]
    assert _create(env, lines=[{"physical_asset_id": env["a1"]}, {"physical_asset_id": env["a1"]}]).status_code == 400
    assert _create(env, lines=[{"physical_asset_id": env["a1"]}]).status_code == 200
    # già uscito
    assert _create(env, lines=[{"physical_asset_id": env["a1"]}]).status_code == 400
    r = c.post("/physical-assets/delivery-notes/api", data={
        "direction": "out", "client_id": env["cli2"], "lines_json": json.dumps([{"item_label": "x"}])})
    assert r.status_code == 400
    assert _create(env, direction="sideways").status_code == 400


def test_custom_numbering_pattern(env):
    s = env["s"]
    s.add(NumberingConfig(tenant_id=1, doc_type="ddt", format_pattern="{YYYY}/{NNNN}",
                          reset_yearly=True, current_seq=0, current_year=datetime.utcnow().year))
    s.commit()
    n1 = _create(env, lines=[{"item_label": "a"}]).json()["number"]
    n2 = _create(env, lines=[{"item_label": "b"}]).json()["number"]
    y = datetime.utcnow().year
    assert (n1, n2) == (f"{y}/0001", f"{y}/0002")


# ── Firme, sigillo, verifica ────────────────────────────────

def _sign(env, nid, party, name="Mario"):
    return env["c"].post(f"/physical-assets/delivery-notes/api/{nid}/sign",
                         data={"party": party, "signer_name": name, "image_png": SIG})


def test_sign_seal_and_verify(env):
    c, s = env["c"], env["s"]
    nid = _create(env).json()["id"]
    r = _sign(env, nid, "company", "Anna Admin")
    assert r.status_code == 200 and r.json()["status"] == "partially_signed"
    # dopo la prima firma: niente modifiche, niente doppia firma della stessa parte
    assert c.put(f"/physical-assets/delivery-notes/api/{nid}", data={"po": "X"}).status_code == 409
    assert _sign(env, nid, "company").status_code == 409
    r = _sign(env, nid, "client", "Luca Rossi")
    n = r.json()
    assert n["status"] == "signed" and n["is_signed"] and len(n["hash_sha256"]) == 64
    v = c.get(f"/physical-assets/delivery-notes/api/{nid}/verify").json()
    assert v["intact"] and v["stored"] == v["computed"]
    # firmata: niente terza firma, niente annullamento
    assert _sign(env, nid, "client").status_code == 409
    assert c.post(f"/physical-assets/delivery-notes/api/{nid}/cancel", data={"reason": "x"}).status_code == 409
    # manomissione diretta del DB → l'impronta non torna
    note = s.get(DeliveryNote, nid)
    note.notes = "aggiunta abusiva"
    s.commit()
    assert c.get(f"/physical-assets/delivery-notes/api/{nid}/verify").json()["intact"] is False


@pytest.mark.parametrize("image", ["", "data:image/jpeg;base64,AAAA", "data:image/png;base64,!!!",
                                   "data:image/png;base64," + base64.b64encode(b"not a png").decode(),
                                   "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\ncorrotto").decode()])
def test_sign_rejects_bad_images(env, image):
    nid = _create(env, lines=[{"item_label": "a"}]).json()["id"]
    r = env["c"].post(f"/physical-assets/delivery-notes/api/{nid}/sign",
                      data={"party": "company", "signer_name": "A", "image_png": image})
    assert r.status_code in (400, 422)


def test_sign_requires_name_and_valid_party(env):
    nid = _create(env, lines=[{"item_label": "a"}]).json()["id"]
    c = env["c"]
    assert c.post(f"/physical-assets/delivery-notes/api/{nid}/sign",
                  data={"party": "boss", "signer_name": "A", "image_png": SIG}).status_code == 400
    assert c.post(f"/physical-assets/delivery-notes/api/{nid}/sign",
                  data={"party": "client", "signer_name": "  ", "image_png": SIG}).status_code == 400


def test_header_edit_before_signature(env):
    c = env["c"]
    nid = _create(env, lines=[{"item_label": "a"}]).json()["id"]
    r = c.put(f"/physical-assets/delivery-notes/api/{nid}", data={
        "po": "PO-99", "recipient_json": json.dumps({"address": "Via Nuova 2", "zip_city": "00100 Roma"})})
    n = r.json()
    assert n["po"] == "PO-99" and n["recipient"]["address"] == "Via Nuova 2"
    assert n["recipient"]["name"] == "Produzione Uno"  # nome mantenuto


# ── Annullamento ────────────────────────────────────────────

def test_cancel_unsigned(env):
    c = env["c"]
    nid = _create(env, lines=[{"item_label": "a"}]).json()["id"]
    op = env["client_for"]("o@t1.it", 1)
    with op:
        assert op.post(f"/physical-assets/delivery-notes/api/{nid}/cancel", data={"reason": "x"}).status_code == 403
    assert c.post(f"/physical-assets/delivery-notes/api/{nid}/cancel", data={"reason": "  "}).status_code == 400
    n = c.post(f"/physical-assets/delivery-notes/api/{nid}/cancel", data={"reason": "errore cliente"}).json()
    assert n["status"] == "cancelled" and n["cancel_reason"] == "errore cliente" and n["cancelled_by_name"] == "Anna Admin"
    assert _sign(env, nid, "company").status_code == 409
    assert c.post(f"/physical-assets/delivery-notes/api/{nid}/cancel", data={"reason": "di nuovo"}).status_code == 409


# ── Elenco, PDF, isolamento ─────────────────────────────────

def test_list_counts_pdf_and_isolation(env):
    c = env["c"]
    n1 = _create(env, lines=[{"item_label": "a"}]).json()["id"]
    n2 = _create(env, direction="in", lines=[{"item_label": "b"}]).json()["id"]
    _sign(env, n1, "company"); _sign(env, n1, "client")
    c.post(f"/physical-assets/delivery-notes/api/{n2}/cancel", data={"reason": "x"})
    n3 = _create(env, lines=[{"item_label": "c"}]).json()["id"]
    ids = lambda qs: [n["id"] for n in c.get("/physical-assets/delivery-notes/api?" + qs).json()]
    assert set(ids("status=signed")) == {n1}
    assert set(ids("status=cancelled")) == {n2}
    assert set(ids("status=to_sign")) == {n3}
    assert set(ids("direction=in")) == {n2}
    assert set(ids("q=produzione")) == {n1, n2, n3}
    assert c.get("/physical-assets/delivery-notes/api/counts").json() == {
        "all": 3, "to_sign": 1, "signed": 1, "cancelled": 1}
    pdf = c.get(f"/physical-assets/delivery-notes/api/{n1}/pdf")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    for url in ("/physical-assets/delivery-notes/", "/physical-assets/delivery-notes/new",
                f"/physical-assets/delivery-notes/{n1}"):
        assert c.get(url).status_code == 200, url
    other = env["client_for"]("a@t2.it", 2)
    with other:
        assert other.get(f"/physical-assets/delivery-notes/api/{n1}").status_code == 404
        assert other.get("/physical-assets/delivery-notes/api").json() == []
        assert other.post(f"/physical-assets/delivery-notes/api/{n3}/sign",
                          data={"party": "company", "signer_name": "x", "image_png": SIG}).status_code == 404
