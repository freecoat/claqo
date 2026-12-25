"""Extra e sforamenti: si fatturano solo se approvati, altrimenti vale il quotato (α.172.407)."""
from datetime import date

import pytest

from tests.test_role_access_matrix import as_role, env  # noqa: F401  (fixture)

BASE = "/finance/api/billing"
FISCAL = dict(vat_number="01234567897", sdi_code="ABCDEFG", address="Via Roma 1",
              zip_code="00100", city="Roma", province="RM", country="IT")


def _jcl(s, job, quoted, accrued, extra=False):
    from app.models import JCLBillingStatus, JobCostLine, Quote, QuoteLine, QuoteStatus
    ql = None
    if not extra:
        q = s.query(Quote).filter_by(number="Q-OV").first()
        if q is None:
            q = Quote(tenant_id=1, number="Q-OV", title="Q", project_id=job.project_id,
                      client_id=job.client_id, status=QuoteStatus.approved, issue_date=date(2026, 12, 1))
            s.add(q); s.flush()
        ql = QuoteLine(quote_id=q.id, description="Color", quantity=quoted / 100, unit="hr",
                       unit_price=100, total=quoted, is_deliverable=False)
        s.add(ql); s.flush()
    j = JobCostLine(quote_line_id=ql.id if ql else None, tenant_id=1, job_id=job.id, description="Extra" if extra else "Color",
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


def test_raising_the_line_quote_does_not_avoid_approval(ctx, monkeypatch):
    """La contabilità può modificare il quotato della voce, ma conta il preventivo."""
    from app.models import JobCostLine
    _optional_validation(monkeypatch)
    b = _batch(ctx, "BB-R", [(ctx["color"], 1300)])
    acc = as_role(ctx, "accounting")
    acc.put(f"/jobs/api/{ctx['job'].id}/cost-lines/{ctx['color'].id}", data={"quantity_quoted": "20"})
    s = ctx["s"]
    s.expire_all()
    s.get(JobCostLine, ctx["color"].id).total_quoted = 2000
    s.commit()
    assert acc.get(f"{BASE}/{b}").json()["beyond_quote"] == 300
    assert acc.post(f"{BASE}/{b}/invoice", data={"issue_date": "2026-12-31"}).status_code == 409


def test_older_batch_counts_what_a_newer_one_billed(ctx):
    adm = as_role(ctx, "admin")
    old = _batch(ctx, "BB-OLD", [(ctx["color"], 300)])
    new = _batch(ctx, "BB-NEW", [(ctx["color"], 1000)])
    assert adm.get(f"{BASE}/{old}").json()["beyond_quote"] == 300
    assert adm.post(f"{BASE}/{new}/approve").status_code == 200
    assert adm.post(f"{BASE}/{new}/invoice", data={"issue_date": "2026-12-31"}).status_code == 200
    ctx["s"].expire_all()
    assert adm.get(f"{BASE}/{old}").json()["beyond_quote"] == 300


def test_line_in_an_open_batch_is_not_sent_twice(ctx):
    from app.models import JCLBillingStatus
    _batch(ctx, "BB-W", [(ctx["color"], 300)])
    ctx["color"].billing_status = JCLBillingStatus.billed   # fatturata in parte in passato
    ctx["s"].commit()
    adm = as_role(ctx, "admin")
    data = {"project_id": str(ctx["project"]), "period_start": "2026-12-01", "period_end": "2026-12-31"}
    assert adm.get(f"{BASE}/preview", params=data).json()["lines"] == []
    r = adm.post(BASE, data={**data, "jcl_ids": str(ctx["color"].id)})
    assert r.status_code == 400, r.text


def test_deliverable_beyond_its_quote_line(ctx):
    from app.models import BillingBatch, BillingBatchLine, BillingBatchStatus, JobDeliverable, QuoteLine
    s = ctx["s"]
    ql = QuoteLine(quote_id=s.get(QuoteLine, ctx["color"].quote_line_id).quote_id, description="DCP",
                   quantity=2, unit="pc", unit_price=500, total=1000, is_deliverable=True)
    s.add(ql); s.flush()
    b = BillingBatch(tenant_id=1, project_id=ctx["project"], code="BB-D", period_start=date(2026, 12, 1),
                     period_end=date(2026, 12, 31), status=BillingBatchStatus.draft)
    s.add(b); s.flush()
    for amount in (500, 900):   # la seconda ha il prezzo alzato a mano
        d = JobDeliverable(tenant_id=1, job_id=ctx["job"].id, name="DCP", quote_line_id=ql.id,
                           quantity_planned=1, unit="pc", unit_price=amount, total_quoted=amount,
                           total_accrued=amount)
        s.add(d); s.flush()
        s.add(BillingBatchLine(batch_id=b.id, job_deliverable_id=d.id, description="DCP", quantity=1,
                               unit="pc", unit_price=amount, total_proposed=amount, total_approved=amount))
    s.commit()
    assert as_role(ctx, "admin").get(f"{BASE}/{b.id}").json()["beyond_quote"] == 400


def test_discounts_of_an_approved_quote_are_locked(ctx):
    from app.models import Quote, QuoteLine, QuoteStatus
    from app.services.ai_caps.commercial import _h_update_quote as ai_update
    s = ctx["s"]
    qid = s.get(QuoteLine, ctx["color"].quote_line_id).quote_id
    q = s.get(Quote, qid)
    q.package_discount, q.category_discounts = -0.2, {"Altro": 0.1}
    s.commit()
    b = _batch(ctx, "BB-S", [(ctx["color"], 1300)])
    adm = as_role(ctx, "admin")
    assert adm.get(f"{BASE}/{b}").json()["beyond_quote"] == 580    # 1300 - 1000 x 0,9 x 0,8
    pkg, cat = f"/quotes/api/{qid}", f"/quotes/api/{qid}/category-discount"
    assert adm.put(pkg, data={"package_discount": "0.5"}).status_code == 409
    assert adm.put(cat, data={"category": "Altro", "pct": "0"}).status_code == 409
    with pytest.raises(ValueError):
        ai_update(s, {"quote_id": qid, "package_discount": 0})
    s.rollback()
    # lo stesso valore, o altri campi, restano ammessi
    assert adm.put(pkg, data={"package_discount": "-0.2", "notes": "ok"}).status_code == 200
    assert adm.get(f"{BASE}/{b}").json()["beyond_quote"] == 580
    # in bozza si modificano, entro i limiti; una bozza non copre nulla
    s.expire_all()
    s.get(Quote, qid).status = QuoteStatus.draft
    s.commit()
    assert adm.put(pkg, data={"package_discount": "0.5"}).status_code == 400
    assert adm.put(cat, data={"category": "Altro", "pct": "-1"}).status_code == 400
    assert adm.put(pkg, data={"package_discount": "-0.1"}).status_code == 200
    assert adm.get(f"{BASE}/{b}").json()["beyond_quote"] == 1300


@pytest.mark.parametrize("status,code", [("approved", 409), ("draft", 400)])
def test_not_a_number_discounts_are_refused(ctx, status, code):
    from app.models import Quote, QuoteLine, QuoteStatus
    from app.services.ai_caps.commercial import _h_update_quote
    s = ctx["s"]
    qid = s.get(QuoteLine, ctx["color"].quote_line_id).quote_id
    s.get(Quote, qid).status = QuoteStatus(status)
    s.commit()
    adm = as_role(ctx, "admin")
    for bad in ("nan", "inf", "-inf"):
        assert adm.put(f"/quotes/api/{qid}", data={"package_discount": bad}).status_code == code
        assert adm.put(f"/quotes/api/{qid}/category-discount",
                       data={"category": "Altro", "pct": bad}).status_code == code
    for bad in ("nan", "inf", 500, -5):
        with pytest.raises(ValueError):
            _h_update_quote(s, {"quote_id": qid, "package_discount": bad})
    s.rollback(); s.expire_all()
    q = s.get(Quote, qid)
    assert not q.package_discount and not q.category_discounts
