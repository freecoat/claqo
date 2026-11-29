"""α.172.340 — Letture della fase 3: costi/ricavi di progetto (numeri del Cost
Report), fatturato, ferie e permessi, richieste KDM. Azienda, permessi e regole
di calcolo (imponibile, note di credito, scaduto)."""
from datetime import date, datetime, timedelta

import pytest

from app.context import reset_tenant_id, set_tenant_id
from app.models import models as m
from app.services import ai_insights as ai
from app.services import ai_permissions as ap


@pytest.fixture
def t1():
    tok = set_tenant_id(1)
    yield
    reset_tenant_id(tok)


def _tenant(db, tid):
    if not db.get(m.Tenant, tid):
        db.add(m.Tenant(id=tid, name=f"T{tid}", slug=f"t{tid}", default_currency="EUR")); db.flush()


def _project(db, tid=1, code="PRJ", client="Wildside srl"):
    _tenant(db, tid)
    c = m.Client(tenant_id=tid, name=client); db.add(c); db.flush()
    p = m.Project(tenant_id=tid, code=code, title="Titolo " + code, client_id=c.id); db.add(p); db.flush()
    return c, p


def _job(db, c, p, code):
    j = m.Job(code=code, title=code, client_id=c.id, project_id=p.id, status=m.JobStatus.approved,
              budget_quoted=0.0)
    db.add(j); db.flush()
    return j


def _inv(db, c, number, d, subtotal, *, status=m.InvoiceStatus.sent, doc_type="TD01", paid=0.0,
         due=None, tid=1, job=None):
    i = m.Invoice(tenant_id=tid, number=number, client_id=c.id, issue_date=d, subtotal=subtotal,
                  total=round(subtotal * 1.22, 2), status=status, doc_type=doc_type, amount_paid=paid,
                  due_date=due, job_id=job.id if job else None)
    db.add(i); db.flush()
    return i


def test_tools_are_registered_with_permissions():
    import app.services.ai_assistant as aa
    from app.services.ai_tools import to_anthropic_tools
    names = {t["name"] for t in to_anthropic_tools()}
    for n in ai.INSIGHT_TOOL_NAMES:
        assert n in aa._ACTION_HANDLERS and n in names
        assert ap.required(n)
    assert ap.required("revenue_report") == ("view_finance",)
    assert ap.required("leave_requests") == ("approve_unavailability",)


def test_revenue_report_rules(db, t1):
    c, p = _project(db)
    c2 = m.Client(tenant_id=1, name="Fandango"); db.add(c2); db.flush()
    today = date.today()
    _inv(db, c, "1", date(today.year, 1, 15), 1000, paid=1220, status=m.InvoiceStatus.paid)
    _inv(db, c, "2", date(today.year, 2, 10), 500, due=today - timedelta(days=5))       # scaduta
    _inv(db, c, "NC1", date(today.year, 2, 20), 200, doc_type="TD04")                  # nota di credito
    _inv(db, c, "B", date(today.year, 2, 21), 9999, status=m.InvoiceStatus.draft)      # bozza: esclusa
    _inv(db, c2, "3", date(today.year, 3, 1), 300)
    _tenant(db, 2)
    cx = m.Client(tenant_id=2, name="Altra"); db.add(cx); db.flush()
    _inv(db, cx, "X", date(today.year, 3, 1), 7777, tid=2)                             # altra azienda
    db.commit()

    out = ai.revenue_report(db, {"date_from": f"{today.year}-01-01"})
    assert out["totals"]["revenue_net"] == 1000 + 500 - 200 + 300
    assert out["totals"]["invoices"] == 4
    rows = {r["group"]: r for r in out["rows"]}
    assert set(rows) == {"Wildside srl", "Fandango"}
    w = rows["Wildside srl"]
    assert w["revenue_net"] == 1300 and w["paid"] == 1220
    assert w["overdue"] == pytest.approx(610.0)
    months = ai.revenue_report(db, {"date_from": f"{today.year}-01-01", "group_by": "month"})["rows"]
    assert [r["group"] for r in months] == sorted(r["group"] for r in months)
    only = ai.revenue_report(db, {"date_from": f"{today.year}-01-01", "client": "fandango"})
    assert only["totals"]["revenue_net"] == 300
    with pytest.raises(ValueError):
        ai.revenue_report(db, {"group_by": "boh"})


def test_project_economics_supplier_counted_once(db, t1):
    c, p = _project(db, code="FUME26")
    j1, j2 = _job(db, c, p, "J1"), _job(db, c, p, "J2")
    s = m.Supplier(tenant_id=1, name="Lab"); db.add(s); db.flush()
    db.add(m.SupplierInvoice(tenant_id=1, supplier_id=s.id, number="S1", issue_date=date.today(),
                             amount_total=1000.0, project_id=p.id))
    _inv(db, c, "F1", date.today(), 400, job=j1)
    db.commit()
    out = ai.project_economics(db, {"project": "fume"})
    assert out["project_id"] == p.id and out["jobs_count"] == 2
    assert out["totals"]["supplier_invoices"] == 1000.0          # non 2000: una volta per progetto
    assert out["totals"]["real_margin_full"] == -1000.0
    assert {r["code"] for r in out["jobs"]} == {"J1", "J2"}
    with pytest.raises(ValueError):
        ai.project_economics(db, {})


def test_project_economics_other_tenant_hidden(db, t1):
    _tenant(db, 2)
    c = m.Client(tenant_id=2, name="Altra"); db.add(c); db.flush()
    p = m.Project(tenant_id=2, code="ALT", title="Altro", client_id=c.id); db.add(p); db.commit()
    with pytest.raises(ValueError):
        ai.project_economics(db, {"project_id": p.id})


def test_leave_requests_default_pending(db, t1):
    _tenant(db, 1)
    r = m.Resource(name="Claudio", tenant_id=1, type="person_internal", is_active=True); db.add(r); db.flush()
    d = date.today()
    U, S, K = m.ResourceUnavailability, m.UnavailabilityStatus, m.UnavailabilityKind
    db.add_all([
        U(resource_id=r.id, start_date=d, end_date=d + timedelta(days=4), kind=K.vacation, status=S.pending),
        U(resource_id=r.id, start_date=d, end_date=d, kind=K.sick, status=S.approved),
        U(resource_id=r.id, start_date=d, end_date=d, kind=K.holiday, status=S.approved),
    ])
    db.commit()
    out = ai.leave_requests(db, {})
    assert out["total"] == 1 and out["requests"][0]["days"] == 5
    assert out["requests"][0]["resource"] == "Claudio"
    every = ai.leave_requests(db, {"status": "all"})
    assert every["total"] == 2                                    # festività escluse
    assert ai.leave_requests(db, {"status": "all", "resource": "marco"})["total"] == 0


def test_kdm_requests_open_and_48h(db, t1):
    _tenant(db, 1)
    now = datetime.utcnow()
    K = m.KdmRequest
    db.add_all([
        K(tenant_id=1, request_type="kdm", status="received", requested_title="QUEER_FTR",
          valid_from=now + timedelta(hours=10), valid_to=now + timedelta(days=7)),
        K(tenant_id=1, request_type="kdm", status="delivered", requested_title="OLD_FTR"),
        K(tenant_id=1, request_type="kdm", status="received", requested_title="GONE",
          deleted_at=now),
    ])
    db.commit()
    out = ai.kdm_requests(db, {})
    assert [r["title"] for r in out["requests"]] == ["QUEER_FTR"]
    assert out["requests"][0]["starts_within_48h"] is True
    assert ai.kdm_requests(db, {"status": "all"})["total"] == 2
    assert ai.kdm_requests(db, {"status": "all", "query": "old"})["total"] == 1
