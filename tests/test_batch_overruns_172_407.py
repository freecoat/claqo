"""Extra e sforamenti: si fatturano solo se approvati, altrimenti vale il quotato (α.172.407)."""
from datetime import date

import pytest

from tests.test_role_access_matrix import as_role, env  # noqa: F401  (fixture)

BASE = "/finance/api/billing"
FISCAL = dict(vat_number="01234567897", sdi_code="ABCDEFG", address="Via Roma 1",
              zip_code="00100", city="Roma", province="RM", country="IT")


def _jcl(s, job, quoted, accrued, extra=False):
    from app.models import JCLBillingStatus, JobCostLine
    j = JobCostLine(tenant_id=1, job_id=job.id, description="Extra" if extra else "Color",
                    unit="hr", unit_price=100, quantity_quoted=quoted / 100,
                    quantity_actual=accrued / 100, total_quoted=quoted, total_accrued=accrued,
                    is_billable=True, is_extra=extra, billing_status=JCLBillingStatus.in_batch)
    s.add(j); s.flush()
    return j


def _batch(env, code, rows):  # noqa: F811
    """rows: [(jcl, importo)]"""
    from app.models import BillingBatch, BillingBatchLine, BillingBatchStatus
    s = env["s"]
    tot = sum(a for _, a in rows)
    b = BillingBatch(tenant_id=1, project_id=env["project"], code=code,
                     period_start=date(2026, 12, 1), period_end=date(2026, 12, 31),
                     status=BillingBatchStatus.draft, total_proposed=tot, total_approved=tot)
    s.add(b); s.flush()
    for j, a in rows:
        s.add(BillingBatchLine(batch_id=b.id, job_cost_line_id=j.id, description=j.description,
                               quantity=a / 100, unit="hr", unit_price=100, total_proposed=a,
                               total_approved=a, is_extra=j.is_extra))
    s.commit()
    return b.id


@pytest.fixture
def ctx(env):  # noqa: F811
    from app.models import Client, Job, Tenant
    s = env["s"]
    for k, v in dict(vat_number="01234567897", fiscal_regime="RF01", legal_name="Frame",
                     street_address="Via Po 2", zip_code="00100", city="Roma",
                     province="RM").items():
        setattr(s.get(Tenant, 1), k, v)
    for k, v in FISCAL.items():
        setattr(s.get(Client, env["client"]), k, v)
    job = Job(tenant_id=1, code="J-OV", title="J", project_id=env["project"], client_id=env["client"])
    s.add(job); s.flush()
    env["job"] = job
    env["color"], env["extra"] = _jcl(s, job, 1000, 1300), _jcl(s, job, 0, 200, extra=True)
    return env


def _optional_validation(monkeypatch):
    from app.services import processes
    real = processes.is_mandatory
    monkeypatch.setattr(processes, "is_mandatory",
                        lambda db, p, st: False if (p, st) == ("cost_report", "validate") else real(db, p, st))


def test_approve_with_extras_bills_everything(ctx):
    b = _batch(ctx, "BB-A", [(ctx["color"], 1300), (ctx["extra"], 200)])
    adm = as_role(ctx, "admin")
    d = adm.get(f"{BASE}/{b}").json()
    assert [ln["over"] for ln in d["lines"]] == [300, 0] and d["beyond_quote"] == 500
    r = adm.post(f"{BASE}/{b}/approve")
    assert r.status_code == 200 and r.json()["total_approved"] == 1500


def test_quoted_only_keeps_the_quote_and_tracks_the_rest(ctx):
    from app.models import LossEntry
    b = _batch(ctx, "BB-Q", [(ctx["color"], 1300), (ctx["extra"], 200)])
    adm = as_role(ctx, "admin")
    r = adm.post(f"{BASE}/{b}/approve", data={"only_quoted": "true"})
    assert r.status_code == 200, r.text
    d = r.json()
    assert [ln["total_approved"] for ln in d["lines"]] == [1000, 0]
    assert (d["total_approved"], d["total_lost"], d["beyond_quote"]) == (1000, 500, 0)
    assert sorted(x.amount for x in ctx["s"].query(LossEntry).all()) == [200, 300]
    kinds = [e["kind"] for e in adm.get(f"{BASE}/{b}").json()["events"]]
    assert kinds == ["line_edited", "line_edited", "validated"]
    r = adm.post(f"{BASE}/{b}/invoice", data={"issue_date": "2026-12-31"})
    assert r.status_code == 200 and r.json()["subtotal"] == pytest.approx(1000)


def test_quoted_only_respects_a_lower_manual_amount(ctx):
    b = _batch(ctx, "BB-M", [(ctx["color"], 1300)])
    adm = as_role(ctx, "admin")
    line = adm.get(f"{BASE}/{b}").json()["lines"][0]["id"]
    assert adm.patch(f"{BASE}/{b}/lines/{line}", data={"total_approved": "800"}).status_code == 200
    d = adm.post(f"{BASE}/{b}/approve", data={"only_quoted": "true"}).json()
    assert (d["total_approved"], d["total_lost"]) == (800, 500)


def test_only_extras_cannot_be_validated_as_quoted(ctx):
    b = _batch(ctx, "BB-E", [(ctx["extra"], 200)])
    adm = as_role(ctx, "admin")
    assert adm.post(f"{BASE}/{b}/approve", data={"only_quoted": "true"}).status_code == 400
    ctx["s"].expire_all()
    assert adm.get(f"{BASE}/{b}").json()["status"] == "draft"


def test_extras_need_approval_even_if_validation_is_optional(ctx, monkeypatch):
    _optional_validation(monkeypatch)
    adm = as_role(ctx, "admin")
    b = _batch(ctx, "BB-O", [(ctx["color"], 1300)])
    assert adm.get(f"{BASE}/{b}").json()["actions"]["emit"] is False
    r = adm.post(f"{BASE}/{b}/invoice", data={"issue_date": "2026-12-31"})
    assert r.status_code == 409 and "300.00" in r.text
    ctx["s"].expire_all()
    assert adm.get(f"{BASE}/{b}").json()["status"] == "draft"
    # dentro il quotato la validazione resta facoltativa
    ok = _batch(ctx, "BB-P", [(_jcl(ctx["s"], ctx["job"], 1000, 900), 900)])
    assert adm.post(f"{BASE}/{ok}/invoice", data={"issue_date": "2026-12-31"}).status_code == 200


def test_second_batch_after_the_quote_is_used_up(ctx):
    """Quotato già fatturato: le ore successive sono tutte oltre il preventivo."""
    adm, s = as_role(ctx, "admin"), ctx["s"]
    first = _batch(ctx, "BB-1", [(ctx["color"], 1000)])
    assert adm.get(f"{BASE}/{first}").json()["beyond_quote"] == 0
    assert adm.post(f"{BASE}/{first}/approve").status_code == 200
    assert adm.post(f"{BASE}/{first}/invoice", data={"issue_date": "2026-12-31"}).status_code == 200
    s.expire_all()
    second = _batch(ctx, "BB-2", [(ctx["color"], 300)])
    assert adm.get(f"{BASE}/{second}").json()["lines"][0]["over"] == 300
    # il primo lotto, riaperto dopo, non cambia
    assert adm.get(f"{BASE}/{first}").json()["beyond_quote"] == 0
