"""Finanza leggibile, fatture fuori da Claqo, scontrini letti dall'IA (α.172.413)."""
import io
import json
from datetime import date, timedelta

import pytest

from tests.test_batch_overruns_172_407 import _batch, ctx  # noqa: F401  (fixture)
from tests.test_billing_steps_172_411 import API, prj  # noqa: F401  (fixture)
from tests.test_role_access_matrix import as_role, env, holders, matrix  # noqa: F401  (fixture)

OUT = "/finance/api/outside-invoices"
E = "/expenses/api"


@pytest.fixture
def billed(prj):  # noqa: F811
    """Primo scaglione (300) fatturato altrove il 10 marzo 2026, incassato a metà."""
    adm, url = as_role(prj, "admin"), f"{API}/{prj['project']}"
    adm.put(f"{url}/start", data={"reached": "yes"})
    r = adm.post(f"{url}/start/billed-outside", data={
        "client_id": prj["client"], "reference": "FT 7", "on": "2026-03-10", "paid": "150"})
    assert r.status_code == 200, r.text
    prj.update(adm=adm, url=url)
    return prj


# ── fatturato fuori da Claqo ─────────────────────────────────

def test_outside_invoices_follow_every_filter(billed):
    adm = billed["adm"]
    (row,) = adm.get(OUT).json()
    assert (row["amount"], row["paid"], row["state"], row["date"], row["estimated"]) == (
        300, 150, "partial", "2026-03-10", False)
    assert row["project"]["id"] == billed["project"]
    for qs, n in ((f"client_id={billed['client']}", 1), ("client_id=99999", 0),
                  (f"project_id={billed['project']}", 1), ("project_id=99999", 0),
                  ("from_date=2026-03-01&to_date=2026-03-31", 1), ("from_date=2026-04-01", 0),
                  ("number=ft 7", 1), ("number=altro", 0)):
        assert len(adm.get(f"{OUT}?{qs}").json()) == n, qs


def test_outside_date_can_be_fixed_but_not_in_the_future(billed):
    adm = billed["adm"]
    step = int(adm.get(OUT).json()[0]["id"].split("-")[1])
    one = f"{billed['url']}/outside/{step}"
    later = (date.today() + timedelta(days=2)).isoformat()
    assert adm.put(one, data={"reference": "FT 7", "on": later}).status_code == 400
    assert adm.put(one, data={"reference": "FT 7", "on": "2025-11-05", "paid": "300"}).status_code == 200
    row = adm.get(OUT).json()[0]
    assert (row["date"], row["state"]) == ("2025-11-05", "paid")


def test_outside_invoices_need_the_invoice_permission(billed):
    assert as_role(billed, "operator").get(OUT).status_code == 403


def test_cash_page_counts_what_was_billed_outside(billed):
    adm = billed["adm"]
    d = adm.get("/finance/api/cashflow/2026").json()
    march = d["months"][2]
    assert (march["invoiced"], march["paid"], march["outstanding"]) == (300, 150, 150)
    assert d["outside"]["rows"] == 1 and d["outside"]["invoiced"] == 300
    assert sum(m["invoiced"] for m in adm.get("/finance/api/cashflow/2025").json()["months"]) == 0


@pytest.mark.parametrize("url", [
    "/finance/api/cashflow/2026", "/finance/api/cashflow/2026/by-department", "/finance/api/forecast/2026",
    "/finance/api/reports/comparison?year_a=2025&year_b=2026", "/finance/api/reports/projection/2026",
    "/finance/api/reports/export.csv?year=2026", "/finance/api/reports/export.xlsx?year=2026"])
def test_company_figures_need_a_company_wide_view(env, url):  # noqa: F811
    from app.models import User
    matrix(env, lambda c: c.get(url), holders("view_finance") & (holders("view_invoices") | holders("access_all_projects")))
    # finanza data a parte a chi vede solo i propri progetti
    env["s"].get(User, env["users"]["operator"]).extra_permissions = ["view_finance"]
    env["s"].commit()
    assert as_role(env, "operator").get(url).status_code == 403


def test_open_advances_need_the_invoice_permission(env):  # noqa: F811
    matrix(env, lambda c: c.get("/finance/api/advances/open"), holders("view_invoices"))


def test_forecast_uses_the_tenant_of_the_request(env, monkeypatch):  # noqa: F811
    from app.services import quote_forecast
    seen, real = [], quote_forecast.yearly_forecast
    monkeypatch.setattr(quote_forecast, "yearly_forecast", lambda *a, **k: seen.append(k["tenant_id"]) or real(*a, **k))
    adm = as_role(env, "admin")
    assert adm.get("/finance/api/forecast/2026").status_code == adm.get("/finance/api/cashflow/2026").status_code == 200
    assert seen == [1, 1]


# ── quotato e complessivo ────────────────────────────────────

def test_summary_compares_quoted_and_overall(billed):
    row = next(r for r in billed["adm"].get(API).json()["rows"] if r["id"] == billed["project"])
    assert row["agreed"] == 1000 and row["billed"] == 300 and row["paid"] == 150
    assert round(row["overall"] - row["agreed"], 2) == round(row["diff"], 2)


def test_open_advances_leave_out_what_has_no_invoice_in_claqo(billed):
    assert billed["adm"].get("/finance/api/advances/open").json()["rows"] == []


# ── chi valida ───────────────────────────────────────────────

def test_batches_say_who_validates(ctx):  # noqa: F811
    _batch(ctx, "BB-W", [(ctx["color"], 100)])
    row = as_role(ctx, "admin").get("/finance/api/billing").json()[0]
    assert row["status"] == "draft" and row["mine"] is True and "validator" in row


# ── scontrini letti dall'IA ──────────────────────────────────

def _photo(size=(3000, 4000)):
    from PIL import Image
    exif = Image.Exif()
    exif[0x0110] = "TelefonoSegreto"
    out = io.BytesIO()
    Image.new("RGB", size, "white").save(out, "JPEG", exif=exif)
    return out.getvalue()


class FakeAI:
    def __init__(self, answer, vision=True):
        self.answer, self.vision, self.sent = answer, vision, []

    def supports_vision(self):
        return self.vision

    def chat(self, messages, **kw):
        self.sent.append(messages)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def _read(client, cid, data=None, name="s.jpg"):
    return client.post(f"{E}/{cid}/read-receipt", files={"file": (name, data or _photo())})


def _use(monkeypatch, ai):
    from app.services import ai_provider
    monkeypatch.setattr(ai_provider, "get_provider_for_user", lambda *a, **k: ai)
    return ai


def test_receipt_is_proposed_not_saved_and_sent_clean(env, monkeypatch):  # noqa: F811
    import base64
    from PIL import Image
    op = as_role(env, "operator")
    cid = op.post(E, data={"title": "Trasferta"}).json()["id"]
    ai = _use(monkeypatch, FakeAI("```json\n" + json.dumps({"items": [
        {"date": "2026-02-03", "category": "meals", "description": "Bar  Roma", "amount": 12.5, "currency": "EUR"}]}) + "\n```"))
    r = _read(op, cid)
    assert r.status_code == 200, r.text
    assert r.json()["items"] == [{"date": "2026-02-03", "category": "meals", "description": "Bar Roma",
                                  "amount": 12.5, "foreign": None}]
    assert op.get(f"{E}/{cid}").json()["items"] == []
    image = ai.sent[0][0]["content"][1]["source"]
    raw = base64.b64decode(image["data"])
    assert b"TelefonoSegreto" not in raw and max(Image.open(io.BytesIO(raw)).size) <= 1800


def test_receipt_reading_limits(env, monkeypatch):  # noqa: F811
    op = as_role(env, "operator")
    cid = op.post(E, data={"title": "T"}).json()["id"]
    _use(monkeypatch, None)
    assert _read(op, cid).status_code == 400
    ai = _use(monkeypatch, FakeAI("{}", vision=False))
    assert "non legge le immagini" in _read(op, cid).json()["detail"]
    ai.vision = True
    assert _read(op, cid, b"<script>", "x.png").status_code == 400
    assert _read(op, cid, b"\xff\xd8\xff\xe0rotto").status_code == 400
    assert ai.sent == []
    # la nota degli altri non si legge né si riempie
    assert _read(as_role(env, "producer"), cid).status_code == 404
    _use(monkeypatch, FakeAI(RuntimeError("credit balance is too low")))
    assert _read(op, cid).status_code == 502
    _use(monkeypatch, FakeAI("non so"))
    assert _read(op, cid).status_code == 502


def test_what_the_ai_says_is_checked():
    from app.services.receipt_reader import clean
    today = date(2026, 12, 26)
    rows = clean({"items": [
        {"date": "2027-01-01", "category": "yacht", "description": None, "amount": "nan"},
        {"date": "boh", "category": "meals", "description": "x" * 400, "amount": -5},
        {"date": "2026-12-26", "category": "lodging", "description": "Hotel", "amount": "80.456", "currency": "usd"},
        "testo", {"amount": True}]}, today)
    assert [r["date"] for r in rows] == [None, None, "2026-12-26", None]
    assert [r["amount"] for r in rows] == [None] * 4
    assert rows[0]["category"] == "other" and len(rows[1]["description"]) == 255
    assert rows[2]["foreign"] == "80.46 USD"
    assert clean("x") == [] and clean({"items": None}) == []


def test_pdf_receipt_becomes_images():
    fitz = pytest.importorskip("fitz")
    from app.services.receipt_reader import MAX_PAGES, UnreadableFile, to_images
    doc = fitz.open()
    for _ in range(5):
        doc.new_page()
    pages = to_images(".pdf", doc.tobytes())
    assert len(pages) == MAX_PAGES and pages[0][:3] == b"\xff\xd8\xff"
    with pytest.raises(UnreadableFile):
        to_images(".pdf", b"%PDF-rotto")
