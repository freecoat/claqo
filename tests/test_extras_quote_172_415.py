"""Quotazione a consuntivo di soli extra e passaggio automatico degli scaglioni (α.172.415)."""
import json

import pytest

from tests.test_batch_overruns_172_407 import BASE, _batch, ctx  # noqa: F401  (fixture)
from tests.test_billing_steps_172_411 import API, prj  # noqa: F401  (fixture)
from tests.test_role_access_matrix import as_role, env, holders  # noqa: F401  (fixture)


@pytest.fixture
def x(ctx):  # noqa: F811
    """Color 1000 quotati e 1300 fatti, più un extra da 200: tutto in un cost report da validare."""
    from app.models import Quote
    s = ctx["s"]
    s.query(Quote).filter_by(number="Q-OV").one().total_after_discount = 1000
    ctx["batch"] = _batch(ctx, "BB-X", [(ctx["color"], 1300), (ctx["extra"], 200)])
    ctx["adm"], ctx["url"] = as_role(ctx, "admin"), f"/projects/api/{ctx['project']}"
    return ctx


def extras(c):
    c["s"].expire_all()
    return c["adm"].get(f"{c['url']}/extras").json()


def create(c, keys=None):
    items = [{"key": i["key"], "expected": i["amount"]} for i in extras(c)["items"] if keys is None or i["key"] in keys]
    r = c["adm"].post(f"{c['url']}/extras-quote", data={"items": json.dumps(items)})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def status(c, q, new):
    c["s"].expire_all()
    return c["adm"].put(f"/quotes/api/{q}/status", data={"status": new})


def report(c):
    c["s"].expire_all()
    return c["adm"].get(f"{c['url']}/cost-report").json()


def batch(c, b=None):
    c["s"].expire_all()
    return c["adm"].get(f"{BASE}/{b or c['batch']}").json()


def new_batch(c):
    from app.models import BillingBatch
    c["s"].expire_all()
    return c["s"].query(BillingBatch).filter(BillingBatch.extras_quote_id.isnot(None)).one()


# ── creazione ────────────────────────────────────────────────

def test_only_extras_enter_the_quote_and_leave_the_cost_report(x):
    items = extras(x)["items"]
    assert {(i["description"], i["amount"], tuple(i["batches"])) for i in items} == {
        ("Color", 300, ("BB-X",)), ("Extra", 200, ("BB-X",))}
    q = x["adm"].get(f"/quotes/api/{create(x)}").json()
    assert q["is_extras"] and q["status"] == "draft" and q["total_after_discount"] == 500
    assert sorted((ln["quantity"], ln["unit"], ln["unit_price"]) for ln in q["lines"]) == [(2, "hr", 100), (3, "hr", 100)]
    b = batch(x)
    assert (b["total_approved"], b["beyond_quote"], b["status"]) == (1000, 0, "draft")
    assert "extra_quoted" in [e["kind"] for e in b["events"]]
    assert extras(x)["items"] == [] and report(x)["money"]["in_quote"] == 500


def test_batch_with_nothing_left_is_closed(x):
    x["s"].query(type(x["extra"])).filter_by(id=x["color"].id).update({"total_accrued": 1000})
    from app.models import BillingBatchLine
    x["s"].query(BillingBatchLine).filter_by(job_cost_line_id=x["color"].id).delete()
    x["s"].commit()
    create(x)
    assert batch(x)["status"] == "cancelled"


def test_stale_amount_is_refused(x):
    r = x["adm"].post(f"{x['url']}/extras-quote", data={
        "items": json.dumps([{"key": f"l{x['color'].id}", "expected": 250}])})
    assert r.status_code == 409 and batch(x)["total_approved"] == 1500
    for bad in ("[]", "no", '[{"key":"l1","expected":"nan"}]'):
        assert x["adm"].post(f"{x['url']}/extras-quote", data={"items": bad}).status_code == 400


def test_new_overrun_after_the_quote_is_still_seen(x):
    create(x)
    x["adm"].post(f"{BASE}/{x['batch']}/cancel")
    x["color"].total_accrued = 1400
    x["s"].commit()
    (row,) = report(x)["lines"]
    assert (row["amount"], row["within"], row["beyond"]) == (1100, 1000, 100)
    assert [i["amount"] for i in extras(x)["items"]] == [100]


def test_validated_and_corrected_extras_stay_where_they_are(x):
    line = next(ln for ln in batch(x)["lines"] if ln["over"] == 300)
    x["adm"].patch(f"{BASE}/{x['batch']}/lines/{line['id']}", data={"total_approved": "1200"})
    assert [i["description"] for i in extras(x)["items"]] == ["Extra"]
    x["adm"].post(f"{BASE}/{x['batch']}/approve")
    assert extras(x)["items"] == []


def test_who_can_prepare_it(x):
    ok = holders("edit_quotes") & holders("validate_cost_report")
    items = [{"key": f"l{x['extra'].id}", "expected": 200}]
    from app.models import Project
    x["s"].get(Project, x["project"]).account_manager_user_id = x["users"]["account_manager"]
    x["s"].commit()
    r = as_role(x, "account_manager").post(f"{x['url']}/extras-quote", data={"items": json.dumps(items)})
    assert r.status_code == 200, r.text
    for role in x["users"]:
        r = as_role(x, role).post(f"{x['url']}/extras-quote", data={"items": json.dumps(items)})
        x["s"].expire_all()
        if role in ok:
            assert r.status_code in (200, 403, 409), (role, r.text)   # 403: progetto non suo
        else:
            assert r.status_code in (403, 404), role


# ── approvazione ─────────────────────────────────────────────

def test_approved_quote_goes_straight_to_administration(x):
    from app.models import Job, Notification
    jobs = x["s"].query(Job).count()
    q = create(x)
    x["adm"].put(f"/quotes/api/{q}", data={"package_discount": "-0.10"})
    assert status(x, q, "sent").status_code == 200
    r = status(x, q, "approved")
    assert r.status_code == 200 and r.json()["batch"]["total"] == 450
    b = new_batch(x)
    assert (b.status.value, b.total_proposed, b.total_approved, b.total_lost) == ("approved", 500, 450, 50)
    assert x["s"].query(Job).count() == jobs
    assert x["s"].query(Notification).filter_by(kind="extras_quote_approved").count() > 0
    assert batch(x, b.id)["beyond_quote"] == 0 and batch(x)["beyond_quote"] == 0
    # tutti e due i lotti si fatturano, una volta sola
    r = x["adm"].post(f"{BASE}/{b.id}/invoice", data={"issue_date": "2026-12-31"})
    assert r.status_code == 200 and r.json()["subtotal"] == pytest.approx(450)
    assert batch(x)["beyond_quote"] == 0
    assert x["adm"].post(f"{BASE}/{x['batch']}/approve").json()["total_approved"] == 1000
    r = x["adm"].post(f"{BASE}/{x['batch']}/invoice", data={"issue_date": "2026-12-31"})
    assert r.status_code == 200 and r.json()["subtotal"] == pytest.approx(1000)
    d = report(x)
    assert d["lines"] == [] and extras(x)["items"] == [] and d["money"]["billed"] == 1450
    assert status(x, q, "rejected").status_code == 409


def test_extras_stay_out_of_the_steps(x):
    from app.services import billing_steps
    from app.models import Project

    def steps():
        x["s"].expire_all()
        return billing_steps.overview(x["s"], 1, [x["s"].get(Project, x["project"])])[x["project"]]
    q = create(x)
    status(x, q, "approved")
    b = new_batch(x)
    o = steps()
    assert (o["agreed"], o["extras"]) == (1000, {"agreed": 500, "billed": 0})
    x["adm"].post(f"{BASE}/{b.id}/invoice", data={"issue_date": "2026-12-31"})
    o = steps()
    assert (o["billed"], o["extras"]["billed"]) == (0, 500)
    x["color"].total_expected, x["extra"].total_expected = 1300, 200
    x["s"].commit()
    row = x["adm"].get(API).json()["rows"][0]
    assert row["agreed"] == 1000 and row["overall"] == 1500


def test_rejected_or_deleted_quote_frees_the_extras(x):
    q = create(x)
    assert status(x, q, "rejected").status_code == 200
    assert sum(i["amount"] for i in extras(x)["items"]) == 500
    again = create(x)
    assert status(x, q, "draft").status_code == 409          # gli stessi extra sono nell'altra
    assert x["adm"].delete(f"/quotes/api/{again}").status_code == 200
    assert sum(i["amount"] for i in extras(x)["items"]) == 500
    assert status(x, q, "draft").status_code == 200
    assert extras(x)["items"] == []


def test_approval_can_be_undone_before_the_invoice(x):
    from app.models import BillingBatch, LossEntry
    q = create(x)
    x["adm"].put(f"/quotes/api/{q}", data={"package_discount": "-0.10"})
    status(x, q, "approved")
    b = new_batch(x).id
    assert x["adm"].post(f"{BASE}/{b}/cancel").status_code == 409
    assert x["adm"].delete(f"/quotes/api/{q}").status_code == 409
    assert status(x, q, "draft").status_code == 200
    assert x["s"].get(BillingBatch, b).status.value == "cancelled" and x["s"].query(LossEntry).count() == 0
    assert status(x, q, "approved").status_code == 200 and new_batch(x).total_approved == 450


def test_cash_forecast_drops_the_extras_once_invoiced(x, monkeypatch):
    from app.services import quote_forecast
    seen, real = [], quote_forecast.yearly_forecast
    monkeypatch.setattr(quote_forecast, "yearly_forecast", lambda *a, **k: seen.append(real(*a, **k)) or seen[-1])

    def to_come():
        from datetime import date, timedelta      # la previsione cade 30 giorni dopo il preventivo
        assert x["adm"].get(f"/finance/api/cashflow/{(date.today() + timedelta(days=30)).year}").status_code == 200
        return sum(m["weighted_open"] for m in seen[-1]["months"])
    before = to_come()
    q = create(x)
    status(x, q, "approved")
    assert to_come() == pytest.approx(before + 500 * 1.22 * 0.9)
    x["adm"].post(f"{BASE}/{new_batch(x).id}/invoice", data={"issue_date": "2026-12-31"})
    assert to_come() == pytest.approx(before)


def test_credit_note_gives_the_batch_back(x):
    q = create(x)
    status(x, q, "approved")
    b = new_batch(x).id
    inv = x["adm"].post(f"{BASE}/{b}/invoice", data={"issue_date": "2026-12-31"}).json()["invoice_id"]
    r = x["adm"].post(f"{BASE}/invoice/{inv}/storno", data={"issue_date": "2026-12-31"})
    assert r.status_code == 200, r.text
    assert new_batch(x).status.value == "approved" and report(x)["money"]["billed"] == 0
    assert status(x, q, "rejected").status_code == 200


# ── limiti: solo extra, mai di più del consuntivo ────────────

def test_only_extras_and_never_more_than_the_actual(x):
    from app.models import QuoteLine
    q = create(x)
    assert x["adm"].post(f"/quotes/api/{q}/lines", data={"description": "Altro", "unit_price": "10"}).status_code == 409
    for path in ("duplicate", "new-version"):
        assert x["adm"].post(f"/quotes/api/{q}/{path}").status_code == 409
    line = x["adm"].get(f"/quotes/api/{q}").json()["lines"][0]
    x["adm"].put(f"/quotes/api/{q}/lines/{line['id']}", data={"unit_price": "150"})
    assert status(x, q, "sent").status_code == 400
    x["adm"].put(f"/quotes/api/{q}/lines/{line['id']}", data={"unit_price": "80"})
    x["s"].add(QuoteLine(quote_id=q, description="Fuori", quantity=1, unit="hr", unit_price=5, total=5))
    x["s"].commit()
    assert status(x, q, "approved").status_code == 400


def test_actuals_that_shrink_stop_the_approval(x):
    q = create(x)
    x["color"].total_accrued = 1100
    x["s"].commit()
    assert status(x, q, "approved").status_code == 409


def phantom(c):
    """Il consuntivo di un lavoro senza preventivo, da accorpare altrove."""
    from datetime import date
    from app.models import PhantomStatus, Quote, QuoteStatus
    ph = Quote(tenant_id=1, number="Q-PH", project_id=c["project"], client_id=c["job"].client_id, title="C",
               issue_date=date(2026, 12, 1), status=QuoteStatus.approved, is_phantom=True,
               phantom_status=PhantomStatus.standby)
    c["s"].add(ph)
    c["s"].commit()
    return ph.id


def test_approved_quote_cannot_be_changed_from_any_door(x):
    from app.models import Quote, QuoteLine, QuoteStatus
    s, adm, q = x["s"], x["adm"], create(x)
    other = s.query(Quote).filter_by(number="Q-OV").one().id
    ph = phantom(x)
    line = adm.get(f"/quotes/api/{q}").json()["lines"][0]["id"]
    # accorpare, spostare righe, creare job: mai, nemmeno in bozza
    assert adm.post(f"/quotes/api/{ph}/merge-into/{q}").status_code == 409
    for path in ("lines-duplicate", "lines-transfer", "convert-to-job", "migrate-job", "promote-phantom",
                 "load-from-template", "advance-schedules", "promote-line-to-cost-line"):
        assert adm.post(f"/quotes/api/{q}/{path}", data={"line_ids": str(line)}).status_code == 409, path
    assert status(x, q, "approved").status_code == 200
    for r in (adm.delete(f"/quotes/api/{q}/lines/{line}"),
              adm.delete(f"/quotes/api/{other}/lines/{line}"),       # riga giusta, preventivo sbagliato
              adm.post(f"/quotes/api/{q}/lines-batch-delete", data={"line_ids": str(line)}),
              adm.put(f"/quotes/api/{q}/lines/{line}", data={"unit_price": "1"}),
              adm.put(f"/quotes/api/{q}", data={"package_discount": "-0.50"}),
              adm.put(f"/quotes/api/{q}/category-discount", data={"category": "A", "discount": "-0.5"}),
              adm.delete(f"/quotes/api/{q}?force=true")):
        assert r.status_code == 409, r.text
    # lo stesso numero scritto in un altro modo
    for odd in (f"{q}.0", f"%20{q}", f"+{q}", f"0_{q}"):
        assert adm.delete(f"/quotes/api/{odd}/lines/{line}").status_code == 422, odd
        assert adm.put(f"/quotes/api/{odd}", data={"package_discount": "-0.50"}).status_code == 422, odd
    assert adm.delete(f"/quotes/api/{q}/lines/{line}.0").status_code == 422
    s.expire_all()
    assert s.get(QuoteLine, line).quote_id == q and s.get(Quote, q).status == QuoteStatus.approved
    assert new_batch(x).total_approved == 500


def test_line_is_deleted_only_through_its_own_quote(x):
    from datetime import date
    from app.models import Quote, QuoteLine
    s, adm = x["s"], x["adm"]
    approved = s.query(Quote).filter_by(number="Q-OV").one()
    line = adm.get(f"/quotes/api/{approved.id}").json()["lines"][0]["id"]
    draft = Quote(tenant_id=1, number="Q-DR", project_id=x["project"], client_id=approved.client_id, title="D",
                  issue_date=date(2026, 12, 1))
    s.add(draft)
    s.commit()
    assert adm.delete(f"/quotes/api/{draft.id}/lines/{line}").status_code == 404
    s.expire_all()
    assert s.get(QuoteLine, line) is not None


def test_lines_cannot_enter_from_elsewhere(x):
    from fastapi import HTTPException
    from app.models import Quote
    from app.services import reverse_quote
    from app.services.ai_caps import billing, commercial
    s, q = x["s"], create(x)
    other = s.query(Quote).filter_by(number="Q-OV").one()
    line = x["adm"].get(f"/quotes/api/{other.id}").json()["lines"][0]["id"]
    r = x["adm"].post(f"/quotes/api/{other.id}/lines-transfer",
                      data={"line_ids": str(line), "mode": "copy", "target": "existing", "target_quote_id": str(q)})
    assert r.status_code == 409
    with pytest.raises(HTTPException) as e:
        reverse_quote.attach_to_pending_quote(s, q, x["project"], 1, quantity=1)
    assert e.value.status_code == 409
    with pytest.raises(ValueError, match="solo extra"):
        commercial._resolve_quote(s, {"quote_id": q})
    assert commercial._resolve_quote(s, {"quote_id": other.id}).id == other.id
    with pytest.raises(ValueError, match="solo extra"):
        billing._h_propose_merge_phantom(s, {"source_quote_id": phantom(x), "target_quote_id": q})


def test_only_who_validates_the_cost_report_can_approve(x, monkeypatch):
    from app.services import processes
    q, real = create(x), processes.can_execute
    monkeypatch.setattr(processes, "can_execute",
                        lambda db, u, p, st, prj=None: p != "cost_report" and real(db, u, p, st, prj))
    assert status(x, q, "sent").status_code == 200
    assert status(x, q, "approved").status_code == 403
    monkeypatch.setattr(processes, "can_execute", real)
    assert status(x, q, "approved").status_code == 200
    monkeypatch.setattr(processes, "can_execute",
                        lambda db, u, p, st, prj=None: p != "cost_report" and real(db, u, p, st, prj))
    assert status(x, q, "draft").status_code == 403
    assert new_batch(x).status.value == "approved"


def test_removed_line_goes_back_to_the_project(x):
    q = create(x)
    line = next(ln for ln in x["adm"].get(f"/quotes/api/{q}").json()["lines"] if ln["description"] == "Extra")
    assert x["adm"].delete(f"/quotes/api/{q}/lines/{line['id']}").status_code == 200
    assert [i["description"] for i in extras(x)["items"]] == ["Extra"]


def test_extra_delivery_goes_whole(x):
    from app.models import JobDeliverable
    s = x["s"]
    s.add(JobDeliverable(tenant_id=1, job_id=x["job"].id, name="DCP extra", unit="pc", unit_price=400,
                         quantity_delivered=1, total_quoted=0, total_accrued=400))
    s.commit()
    key = next(i["key"] for i in extras(x)["items"] if i["description"] == "DCP extra")
    q = create(x, [key])
    assert "DCP extra" not in [r["description"] for r in report(x)["lines"]]
    assert status(x, q, "approved").status_code == 200
    b = new_batch(x)
    assert b.total_approved == 400 and batch(x, b.id)["beyond_quote"] == 0


# ── scaglioni: passano da soli ───────────────────────────────

def passed(c):
    from app.models import Notification
    c["s"].expire_all()
    return c["s"].query(Notification).filter_by(kind="billing_step_due").all()


def test_reached_step_passes_once_to_administration_and_account(prj):  # noqa: F811
    from app.services import step_passages
    s, adm, url = prj["s"], as_role(prj, "admin"), f"{API}/{prj['project']}"
    account = next(u for r, u in prj["users"].items() if r not in holders("emit_invoices"))
    prj["p"].account_manager_user_id = account
    s.commit()
    assert step_passages.run(s) == 0
    d = adm.put(f"{url}/start", data={"reached": "yes"}).json()
    assert d["passed"]["start"]["referent"]
    users = [n.user_id for n in passed(prj)]
    assert account in users and len(users) == len(set(users)) > 1
    assert step_passages.run(s) == 0 and len(passed(prj)) == len(users)
    # momento tolto e rimesso: è un passaggio nuovo
    assert "start" not in adm.put(f"{url}/start", data={"reached": "no"}).json()["passed"]
    adm.put(f"{url}/start", data={"reached": "yes"})
    assert len(passed(prj)) == 2 * len(users)


def test_billed_step_does_not_pass_again(prj):  # noqa: F811
    from app.models import Quote
    from app.services import step_passages
    s, adm, url = prj["s"], as_role(prj, "admin"), f"{API}/{prj['project']}"
    adm.put(f"{url}/start", data={"reached": "yes"})
    n = len(passed(prj))
    adm.post(f"{url}/start/billed-outside", data={"client_id": prj["client"], "reference": "FT 1"})
    assert step_passages.run(s) == 0 and len(passed(prj)) == n
    s.query(Quote).one().total_after_discount = 3000          # il 30% passa da 300 a 900: ne restano 600
    s.commit()
    assert step_passages.run(s) == 1
