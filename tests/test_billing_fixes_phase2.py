"""Fase 2 del piano correzioni E2E (α.172.377): fatturazione.

- F1 righe job e consegne con prezzo effettivo (mark-up, sconto di riga,
  di categoria e pacchetto): somma = totale scontato del preventivo;
  ricalcolo dei job esistenti che salta le righe già fatturate;
- F1 PrezzoUnitario FatturaPA fino a 8 decimali;
- F3 sede strutturata dell'azienda da Impostazioni;
- F4 line_discount_pct solo tra 0 e 1;
- scadenza dai termini di pagamento; B1 denominazione senza "Srl Srl".
"""
from datetime import date, datetime

import pytest
from fastapi import HTTPException

from tests.test_role_access_matrix import as_role, env  # noqa: F401  (fixture)


# ── F1 prezzo effettivo ────────────────────────────────────

@pytest.fixture
def quote_ctx(db):
    from app.models import Client, Project, Quote, QuoteStatus
    cli = Client(tenant_id=1, name="Sconti Srl")
    db.add(cli); db.flush()
    prj = Project(tenant_id=1, code="P-DSC", title="Sconti", client_id=cli.id)
    db.add(prj); db.flush()
    q = Quote(tenant_id=1, number="Q-DSC-001", title="Sconti", project_id=prj.id,
              client_id=cli.id, status=QuoteStatus.approved, issue_date=date(2026, 12, 1),
              package_discount=-0.10, category_discounts={"Altro": 0.05})
    db.add(q); db.flush()
    return q


def _line(db, q, **kw):
    from app.models import QuoteLine
    base = dict(quote_id=q.id, description="Grading", quantity=8.0, unit="day",
                unit_price=1650.0, line_discount_pct=0.10, is_deliverable=False)
    base.update(kw)
    ln = QuoteLine(**base)
    db.add(ln); db.flush()
    return ln


def test_f1_job_lines_use_effective_price(db, quote_ctx):
    from app.routers.quotes import _create_job_from_quote, _recalc_quote
    q = quote_ctx
    _line(db, q)                                                     # 8 gg, -10%
    _line(db, q, description="Conform", quantity=3.0, unit_price=500.0,
          line_discount_pct=0.0, allowance=0.20)                     # +20%
    _line(db, q, description="DCP", quantity=2.0, unit="pc", unit_price=400.0,
          line_discount_pct=0.0, is_deliverable=True)                # consegna
    db.refresh(q)
    _recalc_quote(q)
    job = _create_job_from_quote(db, q)
    db.flush()
    db.refresh(job)
    grading = next(c for c in job.cost_lines if c.description == "Grading")
    # 1650 × 0.90 (riga) × 0.95 (categoria) × 0.90 (pacchetto)
    assert grading.unit_price == pytest.approx(1650 * 0.90 * 0.95 * 0.90, abs=1e-4)
    from app.models import JobDeliverable
    dlv = db.query(JobDeliverable).filter_by(job_id=job.id).all()
    total = sum(c.total_quoted for c in job.cost_lines) + sum(d.total_quoted for d in dlv)
    assert total == pytest.approx(q.total_after_discount, abs=0.02)
    assert dlv[0].unit_price == pytest.approx(400 * 0.95 * 0.90, abs=1e-4)


def test_f1_reprice_skips_billed_lines(db, quote_ctx):
    from app.models import JobCostLine, JCLBilledSlice
    from app.routers.quotes import _create_job_from_quote, _recalc_quote
    from app.services.job_repricing import reprice_jobs
    q = quote_ctx
    a = _line(db, q, description="A")
    b = _line(db, q, description="B")
    db.refresh(q); _recalc_quote(q)
    job = _create_job_from_quote(db, q); db.flush()
    # simula righe create con la vecchia regola (prezzo di listino)
    jcls = db.query(JobCostLine).filter_by(job_id=job.id).all()
    for c in jcls:
        c.unit_price = 1650.0
    billed = next(c for c in jcls if c.quote_line_id == b.id)
    db.add(JCLBilledSlice(job_cost_line_id=billed.id, period_start=date(2026, 12, 1),
                          period_end=date(2026, 12, 31)))
    db.flush()
    rep = reprice_jobs(db, apply=True)
    assert [r["jcl_id"] for r in rep["jcl_billed"]] == [billed.id]
    assert [r["jcl_id"] for r in rep["jcl_repriced"] if r["job_id"] == job.id] != [billed.id]
    db.flush()
    fixed = next(c for c in jcls if c.quote_line_id == a.id)
    assert fixed.unit_price == pytest.approx(1650 * 0.90 * 0.95 * 0.90, abs=1e-4)
    assert billed.unit_price == 1650.0


def test_f1_sdi_unit_price_keeps_decimals():
    from app.services.sdi_xml import _fmt_unit_price
    assert _fmt_unit_price(1650) == "1650.00"
    assert _fmt_unit_price(1269.7425) == "1269.7425"
    assert _fmt_unit_price(0.1) == "0.10"


# ── F4 sconto di riga ──────────────────────────────────────

def test_f4_line_discount_must_be_fraction():
    from app.routers.quotes import _check_line_discount
    assert _check_line_discount(0.15) == 0.15
    assert _check_line_discount(None) is None
    for bad in (10, -0.1, 1.5):
        with pytest.raises(HTTPException) as e:
            _check_line_discount(bad)
        assert e.value.status_code == 400
    with pytest.raises(HTTPException) as e:
        _check_line_discount(10)
    assert "0.1" in e.value.detail


# ── F3 sede dell'azienda ───────────────────────────────────

def test_f3_company_structured_address(env):  # noqa: F811
    c = as_role(env, "admin")
    r = c.put("/settings/api/company", data={
        "street_address": "Via Tiburtina 100", "zip_code": "00159",
        "city": "Roma", "province": "rm", "country": ""})
    assert r.status_code == 200, r.text
    d = c.get("/settings/api/company").json()
    assert (d["street_address"], d["zip_code"], d["city"], d["province"], d["country"]) == \
        ("Via Tiburtina 100", "00159", "Roma", "RM", "IT")
    assert c.put("/settings/api/company", data={"zip_code": "0015"}).status_code == 400
    assert c.put("/settings/api/company", data={"province": "Roma"}).status_code == 400


# ── Scadenza e denominazione ───────────────────────────────

class _O:
    def __init__(self, **kw):
        self.__dict__.update(kw)


def test_due_date_from_project_then_tenant_terms():
    from app.services.invoice_defaults import default_due_date, payment_terms_for
    tenant = _O(payment_terms_default=30)
    assert payment_terms_for(_O(billing_terms_days=60), tenant) == 60
    assert payment_terms_for(_O(billing_terms_days=None), tenant) == 30
    assert payment_terms_for(None, tenant) == 30
    assert default_due_date(date(2026, 12, 19), None, 30) == date(2027, 1, 18)
    assert default_due_date(date(2026, 12, 19), date(2027, 2, 1), 30) == date(2027, 2, 1)
    assert default_due_date(date(2026, 12, 19), None, None) is None


def test_b1_legal_form_not_repeated():
    from app.services.invoice_defaults import client_legal_name
    assert client_legal_name(_O(name="Frame Post Srl", legal_form="Srl")) == "Frame Post Srl"
    assert client_legal_name(_O(name="Frame Post S.r.l.", legal_form="SRL")) == "Frame Post S.r.l."
    assert client_legal_name(_O(name="Frame Post", legal_form="Srl")) == "Frame Post Srl"
    assert client_legal_name(_O(name="Frame Post", legal_form=None)) == "Frame Post"
