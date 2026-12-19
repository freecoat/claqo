"""Consegne nel lotto, fatture da lotto emesse (α.172.380, fase 3c).

Decisioni di Matteo del 19/12:
- le consegne entrano nel lotto del periodo in cui sono consegnate/approvate;
- le fatture emesse da un lotto sono "emesse", non bozze: la bozza resta
  solo per le fatture fatte a mano.
"""
from datetime import date, datetime

import pytest

from tests.test_role_access_matrix import as_role, env  # noqa: F401  (fixture)

BASE = "/finance/api/billing"


@pytest.fixture
def bill(env, monkeypatch):  # noqa: F811
    import app.services.italian_tax as it
    from app.models import (
        DeliverableBillingStatus, Job, JobCostLine, JobDeliverable, JCLBillingStatus,
    )
    monkeypatch.setattr(it, "invoice_sdi_compliance_check", lambda **kw: [])
    s = env["s"]
    job = Job(tenant_id=1, code="J-3C", title="Job 3c", project_id=env["project"],
              client_id=env["client"])
    s.add(job); s.flush()
    jcl = JobCostLine(tenant_id=1, job_id=job.id, description="Color", unit="day",
                      quantity_quoted=2, quantity_actual=2, unit_price=500.0, total_quoted=1000.0,
                      total_accrued=1000.0, is_billable=True, work_date=date(2026, 12, 9),
                      billing_status=JCLBillingStatus.not_billed)
    dcp = JobDeliverable(tenant_id=1, job_id=job.id, name="DCP 2K", unit="pc", unit_price=400.0,
                         quantity_planned=1, quantity_delivered=1, total_quoted=400.0,
                         total_accrued=400.0, delivered_date=date(2026, 12, 10),
                         billing_status=DeliverableBillingStatus.not_billed)
    late = JobDeliverable(tenant_id=1, job_id=job.id, name="Master gennaio", unit="pc",
                          unit_price=300.0, quantity_planned=1, quantity_delivered=1,
                          total_quoted=300.0, total_accrued=300.0,
                          delivered_date=date(2027, 1, 15),
                          billing_status=DeliverableBillingStatus.not_billed)
    s.add_all([jcl, dcp, late]); s.commit()
    return {**env, "job": job.id, "jcl": jcl.id, "dcp": dcp.id, "late": late.id,
            "admin": as_role(env, "admin")}


def _jd(b, key):
    from app.models import JobDeliverable
    b["s"].expire_all()
    return b["s"].get(JobDeliverable, b[key])


def _transmit(b, **extra):
    data = {"project_id": b["project"], "period_start": "2026-12-01",
            "period_end": "2026-12-31", **extra}
    r = b["admin"].post(BASE, data=data)
    assert r.status_code == 200, r.text
    return r.json()


def _emit(b, batch_id):
    assert b["admin"].post(f"{BASE}/{batch_id}/approve").status_code == 200
    r = b["admin"].post(f"{BASE}/{batch_id}/invoice", data={"issue_date": "2026-12-20"})
    assert r.status_code == 200, r.text
    return r.json()


def test_preview_lists_deliverables(bill):
    p = bill["admin"].get(f"{BASE}/preview", params={"project_id": bill["project"]}).json()
    assert p["deliverable_count"] == 2
    assert {d["id"] for d in p["deliverable_lines"]} == {bill["dcp"], bill["late"]}
    assert p["total_proposed"] == 1700.0


def test_deliverable_enters_batch_of_its_period(bill):
    from app.models import DeliverableBillingStatus
    batch = _transmit(bill)
    kinds = sorted(l["kind"] for l in batch["lines"])
    assert kinds == ["cost_line", "deliverable"]
    line = next(l for l in batch["lines"] if l["kind"] == "deliverable")
    assert (line["job_deliverable_id"], line["total_proposed"]) == (bill["dcp"], 400.0)
    assert _jd(bill, "dcp").billing_status == DeliverableBillingStatus.in_batch
    # consegnata a gennaio: resta fuori dal lotto di dicembre
    assert _jd(bill, "late").billing_status == DeliverableBillingStatus.not_billed
    assert batch["total_proposed"] == 1400.0


def test_selection_only_deliverables(bill):
    batch = _transmit(bill, jcl_ids="", deliverable_ids=str(bill["dcp"]))
    assert [l["kind"] for l in batch["lines"]] == ["deliverable"]


def test_selection_only_cost_lines_keeps_deliverables_out(bill):
    batch = _transmit(bill, jcl_ids=str(bill["jcl"]))
    assert [l["kind"] for l in batch["lines"]] == ["cost_line"]


def test_emitted_invoice_is_issued_and_bills_deliverable(bill):
    from app.models import DeliverableBillingStatus, Invoice, InvoiceStatus
    batch = _transmit(bill)
    res = _emit(bill, batch["id"])
    inv = bill["s"].get(Invoice, res["invoice_id"])
    assert inv.status == InvoiceStatus.approved       # emessa, non bozza
    assert inv.subtotal == pytest.approx(1400.0)
    jd = _jd(bill, "dcp")
    assert (jd.billing_status, jd.billed_amount) == (DeliverableBillingStatus.billed, 400.0)
    # un incasso su una fattura emessa si registra
    r = bill["admin"].post(f"/finance/api/invoices/{inv.id}/payments",
                           data={"amount": 100, "payment_date": "2026-12-21"})
    assert r.status_code == 200, r.text


def test_storno_puts_deliverable_back_in_batch(bill):
    from app.models import DeliverableBillingStatus
    batch = _transmit(bill)
    res = _emit(bill, batch["id"])
    r = bill["admin"].post(f"{BASE}/invoice/{res['invoice_id']}/storno",
                           data={"issue_date": "2026-12-22", "reason": "errore"})
    assert r.status_code == 200, r.text
    jd = _jd(bill, "dcp")
    assert (jd.billing_status, jd.billed_amount) == (DeliverableBillingStatus.in_batch, 0.0)


def test_cancel_batch_releases_deliverable(bill):
    from app.models import DeliverableBillingStatus
    batch = _transmit(bill)
    assert bill["admin"].post(f"{BASE}/{batch['id']}/cancel").status_code == 200
    assert _jd(bill, "dcp").billing_status == DeliverableBillingStatus.not_billed


def test_defer_deliverable_line(bill):
    from app.models import DeliverableBillingStatus
    batch = _transmit(bill)
    line = next(l for l in batch["lines"] if l["kind"] == "deliverable")
    r = bill["admin"].post(f"{BASE}/{batch['id']}/lines/{line['id']}/defer")
    assert r.status_code == 200, r.text
    assert _jd(bill, "dcp").billing_status == DeliverableBillingStatus.not_billed


def test_zeroed_deliverable_line_is_lost(bill):
    from app.models import DeliverableBillingStatus
    batch = _transmit(bill)
    line = next(l for l in batch["lines"] if l["kind"] == "deliverable")
    r = bill["admin"].patch(f"{BASE}/{batch['id']}/lines/{line['id']}",
                            data={"total_approved": 0, "loss_reason": "manager_discount"})
    assert r.status_code == 200, r.text
    _emit(bill, batch["id"])
    assert _jd(bill, "dcp").billing_status == DeliverableBillingStatus.lost


def test_closing_blocked_by_unbilled_deliverable(bill):
    pre = bill["admin"].get(f"{BASE}/closing-precheck/{bill['project']}").json()
    assert pre["pending_deliverables_count"] == 2
    assert pre["can_close"] is False


def test_payment_refused_on_draft_invoice(bill):
    from app.models import Invoice, InvoiceStatus
    s = bill["s"]
    inv = Invoice(tenant_id=1, number="M-1", client_id=bill["client"], status=InvoiceStatus.draft,
                  issue_date=date(2026, 12, 20), subtotal=100, total=122)
    s.add(inv); s.commit()
    r = bill["admin"].post(f"/finance/api/invoices/{inv.id}/payments",
                           data={"amount": 50, "payment_date": "2026-12-21"})
    assert r.status_code == 409


def test_migration_makes_cost_line_optional(tmp_path, monkeypatch):
    from sqlalchemy import create_engine, inspect, text
    import app.database as database
    from app.main import _auto_migrate_batch_line_deliverable
    eng = create_engine(f"sqlite:///{tmp_path / 'old.db'}", future=True)
    with eng.begin() as c:
        c.execute(text("CREATE TABLE billing_batch_lines (id INTEGER PRIMARY KEY, "
                       "batch_id INTEGER NOT NULL, job_cost_line_id INTEGER NOT NULL, "
                       "description VARCHAR(255) NOT NULL, quantity FLOAT NOT NULL, "
                       "unit VARCHAR(20) NOT NULL, unit_price FLOAT NOT NULL, "
                       "total_proposed FLOAT NOT NULL, total_approved FLOAT NOT NULL, "
                       "is_extra BOOLEAN NOT NULL, notes TEXT)"))
        c.execute(text("INSERT INTO billing_batch_lines VALUES "
                       "(7, 1, 3, 'Color', 2, 'day', 500, 1000, 1000, 0, NULL)"))
    monkeypatch.setattr(database, "engine", eng)
    _auto_migrate_batch_line_deliverable()
    _auto_migrate_batch_line_deliverable()  # idempotente
    cols = {c["name"]: c for c in inspect(eng).get_columns("billing_batch_lines")}
    assert cols["job_cost_line_id"]["nullable"] and "job_deliverable_id" in cols
    with eng.begin() as c:
        assert c.execute(text("SELECT id, job_cost_line_id, total_approved "
                              "FROM billing_batch_lines")).fetchall() == [(7, 3, 1000.0)]
        c.execute(text("INSERT INTO billing_batch_lines (batch_id, job_deliverable_id, description, "
                       "quantity, unit, unit_price, total_proposed, total_approved, is_extra) "
                       "VALUES (1, 9, 'DCP', 1, 'pc', 400, 400, 400, 0)"))
