"""Branding aziendale per tenant (v3.5.0-alpha.172.352).

Copre: colore validato e schiarito, anagrafica/branding letti e scritti sul
tenant della sessione (non più sul tenant 1), logo in una cartella per
tenant con rifiuto dei file che non sono immagini, PDF (fattura, fattura
legacy, Post Monitor) con logo e colore del tenant.
"""
import io

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.models import Role
from app.models.models import Base, Tenant, User, UserRole
from app.services.branding import DEFAULT_BRAND_COLOR, brand_hex, get_branding, tint


def _png() -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (200, 80), (200, 30, 30)).save(buf, "PNG")
    return buf.getvalue()


def test_brand_hex_and_tint():
    assert brand_hex({"brand_color": "#A1B2C3"}) == "#A1B2C3"
    for bad in (None, "", "red", "#12345", "#GGGGGG", "#1234567"):
        assert brand_hex({"brand_color": bad}) == DEFAULT_BRAND_COLOR
    assert tint("#000000", 0.5) == "#80808" + "0"
    assert tint("#ff0000", 1.0) == "#ffffff"
    assert tint("#ff0000", 0.0) == "#ff0000"


@pytest.fixture
def env(monkeypatch, tmp_path):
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
    # Il logo si salva in uploads/ relativo alla cartella corrente
    monkeypatch.chdir(tmp_path)
    s = TS()
    s.add_all([Tenant(id=1, name="Uno", slug="t1", is_active=True, legal_name="Uno S.r.l."),
               Tenant(id=2, name="Due", slug="t2", is_active=True, legal_name="Due S.p.A.")])
    s.flush()
    perms = ["manage_settings_global"]
    r1 = Role(tenant_id=1, code="admin", name="Admin", permissions=perms, is_system=True, is_active=True)
    r2 = Role(tenant_id=2, code="admin2", name="Admin", permissions=perms, is_system=True, is_active=True)
    s.add_all([r1, r2]); s.flush()
    s.add_all([
        User(tenant_id=1, email="a@t1.it", full_name="A1", hashed_password="x",
             role=UserRole.admin, role_id=r1.id, is_active=True),
        User(tenant_id=2, email="a@t2.it", full_name="A2", hashed_password="x",
             role=UserRole.admin, role_id=r2.id, is_active=True),
    ])
    s.commit()

    def _override():
        yield s
    main_mod.app.dependency_overrides[get_db] = _override

    def client_for(email, tid):
        tok = create_access_token({"sub": email, "tid": tid})
        return TestClient(main_mod.app, headers={"Cookie": f"access_token={tok}"}, follow_redirects=False)

    try:
        yield {"s": s, "c1": client_for("a@t1.it", 1), "c2": client_for("a@t2.it", 2), "tmp": tmp_path}
    finally:
        main_mod.app.dependency_overrides.pop(get_db, None)
        s.close()


def test_company_branding_is_per_tenant(env):
    c1, c2, s = env["c1"], env["c2"], env["s"]
    assert c1.put("/settings/api/company", data={"brand_color": "#112233", "tagline": "Uno"}).status_code == 200
    assert c2.put("/settings/api/company", data={"brand_color": "#aa0000", "tagline": "Due"}).status_code == 200
    g1, g2 = c1.get("/settings/api/company").json(), c2.get("/settings/api/company").json()
    assert (g1["id"], g1["brand_color"], g1["tagline"]) == (1, "#112233", "Uno")
    assert (g2["id"], g2["brand_color"], g2["tagline"]) == (2, "#aa0000", "Due")
    s.expire_all()
    assert get_branding(s, 1)["brand_color"] == "#112233"
    assert get_branding(s, 2)["brand_color"] == "#aa0000"
    assert get_branding(s, 2)["name"] == "Due S.p.A."


def test_get_branding_follows_request_tenant(env):
    from app.context import reset_tenant_id, set_tenant_id
    s = env["s"]
    s.get(Tenant, 2).brand_color = "#00aa00"
    s.commit()
    tok = set_tenant_id(2)
    try:
        assert get_branding(s)["brand_color"] == "#00aa00"
    finally:
        reset_tenant_id(tok)


def test_logo_upload_separate_folder_per_tenant(env):
    c1, c2, s, tmp = env["c1"], env["c2"], env["s"], env["tmp"]
    r1 = c1.post("/settings/api/company/logo", files={"file": ("logo.png", _png(), "image/png")})
    r2 = c2.post("/settings/api/company/logo", files={"file": ("brand.png", _png(), "image/png")})
    assert r1.status_code == 200 and r2.status_code == 200, (r1.text, r2.text)
    assert r1.json()["logo_path"] == "uploads/tenant/1/logo.png"
    assert r2.json()["logo_path"] == "uploads/tenant/2/logo.png"
    assert (tmp / "uploads/tenant/1/logo.png").exists()
    assert (tmp / "uploads/tenant/2/logo.png").exists()
    s.expire_all()
    assert get_branding(s, 2)["logo_path"].name == "logo.png"
    assert "tenant" in str(get_branding(s, 2)["logo_path"]) and "2" in get_branding(s, 2)["logo_path"].parts


def test_logo_upload_rejects_non_images(env):
    r = env["c1"].post("/settings/api/company/logo",
                       files={"file": ("logo.png", b"not an image at all", "image/png")})
    assert r.status_code == 400
    r = env["c1"].post("/settings/api/company/logo", files={"file": ("logo.gif", _png(), "image/gif")})
    assert r.status_code == 400


def _branded(env, tid=2, color="#aa0000"):
    s = env["s"]
    env["c2" if tid == 2 else "c1"].post("/settings/api/company/logo",
                                         files={"file": ("logo.png", _png(), "image/png")})
    t = s.get(Tenant, tid)
    s.refresh(t)
    t.brand_color = color
    s.commit()
    return t


def test_invoice_pdf_uses_tenant_logo_and_color(env):
    from datetime import date
    from types import SimpleNamespace
    from app.services.invoice_pdf import generate_invoice_pdf
    t = _branded(env)
    class _Inv(SimpleNamespace):
        def __getattr__(self, name):  # campi snapshot non usati qui: vuoti
            return None

    inv = _Inv(
        number="FT-1", doc_type="TD01", issue_date=date(2026, 12, 2), due_date=date(2027, 1, 1),
        lines=[], subtotal=0, vat_amount=0, total=0, vat_rate=22, currency="EUR",
        fx_rate_to_base=1.0, notes=None, payment_method=None, payment_terms_days=30,
        discount_amount=0, discount_pct=0, withholding_amount=0, amount_paid=0,
    )
    pdf = generate_invoice_pdf(inv, tenant=t)
    assert pdf.startswith(b"%PDF")
    assert b"/Subtype /Image" in pdf  # logo del tenant incluso


def test_legacy_invoice_pdf_no_placeholder_address(env):
    from app.services.pdf_export import generate_invoice_pdf
    _branded(env)
    b = get_branding(env["s"], 2)
    pdf = generate_invoice_pdf({"number": "1", "subtotal": 0, "vat_rate": 22, "vat_amount": 0, "total": 0},
                               [], branding=b)
    assert pdf.startswith(b"%PDF") and b"/Subtype /Image" in pdf
    plain = generate_invoice_pdf({"number": "1", "subtotal": 0, "vat_rate": 22, "vat_amount": 0, "total": 0}, [])
    assert b"Via Esempio" not in plain


def test_tenant_text_is_not_markup_in_pdfs(env, tmp_path):
    """Nome/indirizzo con '<', '&' o un tag <img> non diventano markup
    ReportLab: il PDF esce e non incorpora immagini dal disco."""
    from types import SimpleNamespace
    from app.services.invoice_pdf import generate_invoice_pdf as inv_pdf
    from app.services.pdf_export import generate_client_cost_report_pdf, generate_invoice_pdf
    img = tmp_path / "segreto.png"
    img.write_bytes(_png())
    evil = f'Rossi & Figli <srl> <img src="{img.as_posix()}" width="50" height="50"/>'
    b = {"name": evil, "info": evil, "tagline": evil, "document_header": evil}
    base = {"number": "1", "subtotal": 0, "vat_rate": 22, "vat_amount": 0, "total": 0}
    for pdf in (generate_invoice_pdf(base, [], branding=b),
                generate_client_cost_report_pdf({"job": {}}, branding=b)):
        assert pdf.startswith(b"%PDF") and b"/Subtype /Image" not in pdf

    class _Obj(SimpleNamespace):
        def __getattr__(self, n):
            return None
    t = _Obj(name=evil, legal_name=evil, address=evil)
    inv = _Obj(number="1", doc_type="TD01", lines=[], subtotal=0, vat_amount=0, total=0, vat_rate=22)
    pdf = inv_pdf(inv, tenant=t)
    assert pdf.startswith(b"%PDF") and b"/Subtype /Image" not in pdf


def test_post_monitor_pdfs_with_brand(env):
    from app.services import post_export as px
    _branded(env)
    b = get_branding(env["s"], 2)
    board = {"projects": [], "weeks": ["2026-W49"], "phases": []}
    assert b"/Subtype /Image" in px.board_pdf(board, brand=b)
    assert b"/Subtype /Image" not in px.board_pdf(board)  # senza branding: come prima
    pdf = px.project_pdf({}, {"code": "P1", "title": "Titolo"}, {}, [], brand=b)
    assert pdf.startswith(b"%PDF") and b"/Subtype /Image" in pdf


def test_delivery_note_pdf_uses_logo_of_its_tenant(env):
    import os
    from app.models.models import Client, DeliveryNote
    from app.services.delivery_notes import render_pdf
    s = env["s"]
    _branded(env, tid=2)
    cli = Client(tenant_id=2, name="Cliente Due")
    s.add(cli); s.flush()
    n = DeliveryNote(tenant_id=2, number="DDT-1", direction="out", client_id=cli.id,
                     sender={"name": "Due S.p.A.", "address": "Via Due 2"}, recipient={"name": "Cliente Due"})
    s.add(n); s.commit()
    pdf = render_pdf(s, n)
    assert b"/Subtype /Image" in pdf
    if os.environ.get("BRANDING_PDF_OUT"):  # ispezione visiva manuale
        open(os.environ["BRANDING_PDF_OUT"], "wb").write(pdf)
    # Un logo corrotto non deve bloccare la bolla
    (env["tmp"] / "uploads/tenant/2/logo.png").write_bytes(b"rotto")
    pdf = render_pdf(s, n)
    assert pdf.startswith(b"%PDF") and b"/Subtype /Image" not in pdf
