"""Tariffa a corpo, progetto/attività persi, già fatturato fuori (α.172.408)."""
from datetime import datetime

import pytest

from tests.test_batch_overruns_172_407 import BASE, _batch, _jcl, ctx  # noqa: F401
from tests.test_rates_extras_expenses_172_408 import _cost, rated  # noqa: F401
from tests.test_role_access_matrix import as_role, env  # noqa: F401


# ── tariffa a corpo ──────────────────────────────────────────

def _book(c, line, hours, day):
    from app.models import Booking, BookingAssignment, BookingExecutionStatus
    s = c["s"]
    t0, t1 = datetime(2026, 12, day, 8), datetime(2026, 12, day, 8 + hours)
    b = Booking(tenant_id=1, job_id=line.job_id, job_cost_line_id=line.id, start_datetime=t0,
                end_datetime=t1, execution_status=BookingExecutionStatus.done)
    s.add(b); s.flush()
    s.add(BookingAssignment(booking_id=b.id, resource_id=c["res"], start_datetime=t0, end_datetime=t1))
    s.commit()
    return b.id


def test_flat_fee_total_never_changes_with_hours(rated):  # noqa: F811
    from app.models import Booking, JobCostLine
    from app.services.cost_line_sync import recompute_cost_line_actual
    s, adm = rated["s"], as_role(rated, "admin")
    color, extra, other = rated["color"].id, rated["extra"].id, rated["other"]
    r = adm.put(f"{rated['url']}/{rated['res']}", data={"amount": "1000", "basis": "flat"})
    assert r.status_code == 200, r.text
    assert (_cost(rated, color), _cost(rated, other)) == (1000, 400)  # 8 h; l'altro progetto non cambia
    # più ore su un'altra voce: basta ricalcolare quella, l'importo si ridistribuisce
    _book(rated, s.get(JobCostLine, extra), 8, 2)
    recompute_cost_line_actual(s, s.get(JobCostLine, extra))
    assert (s.get(JobCostLine, color).total_cost_accrued, s.get(JobCostLine, extra).total_cost_accrued) == (500, 500)
    # meno ore: resta tutto l'importo su quelle svolte
    s.query(Booking).filter(Booking.job_cost_line_id == color).one().status = "cancelled"
    s.flush()
    recompute_cost_line_actual(s, s.get(JobCostLine, color))
    assert (s.get(JobCostLine, color).total_cost_accrued, s.get(JobCostLine, extra).total_cost_accrued) == (0, 1000)
    s.commit()
    row = next(x for x in adm.get(rated["url"]).json()["rows"] if x["resource_id"] == rated["res"])
    assert (row["basis"], row["amount"], row["flat_hours"], row["hourly"]) == ("flat", 1000, 8, 125)


def test_flat_fee_without_hours_costs_nothing_yet(rated):  # noqa: F811
    from app.models import Booking
    rated["s"].query(Booking).update({"status": "cancelled"}); rated["s"].commit()
    adm = as_role(rated, "admin")
    assert adm.put(f"{rated['url']}/{rated['res']}", data={"amount": "1000", "basis": "flat"}).json()["hourly"] == 0
    assert _cost(rated, rated["color"].id) == 0


# ── progetto o attività persi ────────────────────────────────

@pytest.fixture
def lost(ctx):  # noqa: F811
    """color nel lotto; free e una consegna libere, in un'altra attività."""
    from app.models import Job, JobDeliverable, JCLBillingStatus
    s = ctx["s"]
    j2 = Job(tenant_id=1, code="J-2", title="Audio", project_id=ctx["project"], client_id=ctx["client"])
    s.add(j2); s.flush()
    free = _jcl(s, j2, 0, 500, extra=True)
    free.billing_status, free.total_cost_accrued = JCLBillingStatus.not_billed, 120
    dcp = JobDeliverable(tenant_id=1, job_id=j2.id, name="DCP", unit="pc", quantity_planned=1,
                         quantity_delivered=1, unit_price=300, total_quoted=300, total_accrued=300)
    s.add(dcp); s.flush()
    ctx.update(batch=_batch(ctx, "BB-W", [(ctx["color"], 1300)]), free=free.id, dcp=dcp.id, job2=j2.id,
               url=f"/projects/api/{ctx['project']}/write-offs")
    ctx["extra"].billing_status = JCLBillingStatus.lost
    s.commit()
    return ctx


def _keys(d, job=None):
    return [i["key"] for g in d["groups"] for i in g["items"] if job in (None, g["job_id"])]


def _status(c):
    from app.models import JobCostLine, JobDeliverable
    c["s"].expire_all()
    return (c["s"].get(JobCostLine, c["free"]).billing_status.value,
            c["s"].get(JobDeliverable, c["dcp"]).billing_status.value)


def test_one_activity_lost_and_back(lost):
    from app.models import LossEntry
    prod = as_role(lost, "producer")
    d = prod.get(lost["url"]).json()
    assert len(_keys(d)) == 3
    keys = ",".join(_keys(d, lost["job2"]))
    assert prod.post(lost["url"], data={"items": keys, "note": " "}).status_code == 400
    r = prod.post(lost["url"], data={"items": keys, "note": "cliente fallito"})
    assert r.status_code == 200 and (r.json()["total"], r.json()["internal_cost"]) == (800, 120), r.text
    assert _status(lost) == ("lost", "lost")
    assert sum(x.amount for x in lost["s"].query(LossEntry).all()) == 800
    prev = f"{BASE}/preview?project_id={lost['project']}"
    assert as_role(lost, "admin").get(prev).json()["candidate_count"] == 0
    d = prod.get(lost["url"]).json()
    assert len(_keys(d)) == 1
    h = d["history"][0]
    assert (h["note"], h["user"], h["total"], len(h["items"])) == ("cliente fallito", "Producer", 800, 2)
    # stessa selezione due volte: rifiutata, nessun doppione
    assert prod.post(lost["url"], data={"items": keys, "note": "x"}).status_code == 409
    assert prod.post(f"{lost['url']}/{h['id']}/revert").status_code == 200
    assert _status(lost) == ("not_billed", "not_billed") and lost["s"].query(LossEntry).count() == 0
    assert as_role(lost, "admin").get(prev).json()["total_proposed"] == 800
    assert prod.post(f"{lost['url']}/{h['id']}/revert").status_code == 400


def test_whole_project_lost_includes_the_open_batch(lost):
    from app.models import LossEntry
    adm = as_role(lost, "admin")
    r = adm.post(lost["url"], data={"items": ",".join(_keys(adm.get(lost["url"]).json())), "note": "abbandonato"})
    assert r.json()["total"] == 2100 and r.json()["batches_to_close"] == ["BB-W"], r.text
    assert adm.get(f"{BASE}/{lost['batch']}").json()["total_approved"] == 0
    # indietro: il lotto riprende il suo importo e non resta perso niente
    wid = r.json()["id"]
    assert adm.post(f"{lost['url']}/{wid}/revert").status_code == 200
    b = adm.get(f"{BASE}/{lost['batch']}").json()
    assert (b["total_approved"], b["total_lost"], lost["s"].query(LossEntry).count()) == (1300, 0, 0)
    # di nuovo perso, poi validato: chiuso senza fattura, e da lì non si torna senza annullare il lotto
    r = adm.post(lost["url"], data={"items": ",".join(_keys(adm.get(lost["url"]).json())), "note": "abbandonato"})
    assert adm.post(f"{BASE}/{lost['batch']}/approve").json()["status"] == "closed"
    assert adm.post(f"{lost['url']}/{r.json()['id']}/revert").status_code == 400


def test_validated_batch_is_locked_and_roles(lost):
    adm = as_role(lost, "admin")
    key = next(k for k in _keys(adm.get(lost["url"]).json()) if k[0] == "b")
    adm.post(f"{BASE}/{lost['batch']}/approve")
    assert adm.post(lost["url"], data={"items": key, "note": "x"}).status_code == 400
    for role in ("accounting", "operator", "viewer"):
        c = as_role(lost, role)
        assert c.get(lost["url"]).status_code == 403 and c.post(
            lost["url"], data={"items": key, "note": "x"}).status_code == 403, role


def test_revert_only_own_or_validator(lost):
    adm, prod = as_role(lost, "admin"), as_role(lost, "producer")
    keys = _keys(prod.get(lost["url"]).json(), lost["job2"])
    wid = adm.post(lost["url"], data={"items": keys[0], "note": "deciso da chi valida"}).json()["id"]
    assert prod.get(lost["url"]).json()["history"][0]["can_revert"] is False
    assert prod.post(f"{lost['url']}/{wid}/revert").status_code == 403
    own = prod.post(lost["url"], data={"items": keys[1], "note": "x"}).json()["id"]
    assert adm.get(lost["url"]).json()["history"][0]["can_revert"] is True
    assert prod.post(f"{lost['url']}/{own}/revert").status_code == 200
    assert adm.post(f"{lost['url']}/{wid}/revert").status_code == 200


def test_write_offs_need_finance_permission(lost, monkeypatch):
    from app.routers import write_offs
    real = write_offs.has_permission
    monkeypatch.setattr(write_offs, "has_permission", lambda u, p: p != "view_finance" and real(u, p))
    assert as_role(lost, "producer").get(lost["url"]).status_code == 403


def test_undo_billed_outside_needs_invoice_permission(lost, monkeypatch):
    from app.models import BillingBatch
    from app.routers import billing
    adm, url = as_role(lost, "admin"), f"{BASE}/{lost['batch']}"
    adm.post(f"{url}/billed-outside", data={"reference": "FT 1"})
    real = billing._can
    monkeypatch.setattr(billing, "_can", lambda db, u, p, s, pr: (p, s) != ("invoice", "emit") and real(db, u, p, s, pr))
    assert adm.get(url).json()["actions"]["cancel"] is False
    assert adm.post(f"{url}/cancel").status_code == 403
    lost["s"].expire_all()
    assert lost["s"].get(BillingBatch, lost["batch"]).status.value == "billed_outside"


def test_whole_batch_line_lost(lost):
    prod = as_role(lost, "producer")
    line = prod.get(f"{BASE}/{lost['batch']}").json()["lines"][0]["id"]
    r = prod.post(f"{BASE}/{lost['batch']}/lines/{line}/drop-extras", data={"whole": "true"})
    assert r.status_code == 200 and (r.json()["lost"], r.json()["total_approved"]) == (1300, 0), r.text
    assert prod.get(f"{BASE}/{lost['batch']}").json()["events"][-1]["kind"] == "line_lost"


# ── già fatturato fuori da Claqo ─────────────────────────────

def test_billed_outside_and_undo(lost):
    from app.models import BillingBatch, BillingBatchLine, Invoice, JobCostLine, JobDeliverable
    s = lost["s"]
    invoices = s.query(Invoice).count()
    s.add(BillingBatchLine(batch_id=lost["batch"], job_deliverable_id=lost["dcp"], description="DCP", quantity=1,
                           unit="pc", unit_price=300, total_proposed=300, total_approved=300))
    s.get(JobDeliverable, lost["dcp"]).billing_status = "in_batch"
    b = s.get(BillingBatch, lost["batch"]); b.total_proposed = b.total_approved = 1600
    s.commit()
    url = f"{BASE}/{lost['batch']}"
    assert as_role(lost, "producer").post(f"{url}/billed-outside", data={"reference": "x"}).status_code == 403
    adm = as_role(lost, "admin")
    assert adm.post(f"{url}/billed-outside", data={"reference": " "}).status_code == 400
    r = adm.post(f"{url}/billed-outside", data={"reference": "FT 12/2026"})
    assert r.status_code == 200 and r.json()["total"] == 1600, r.text
    s.expire_all()
    line, dcp = s.get(JobCostLine, lost["color"].id), s.get(JobDeliverable, lost["dcp"])
    assert (line.billing_status.value, line.billed_amount, dcp.billing_status.value, dcp.billed_amount) == (
        "billed", 1300, "billed", 300)
    assert s.query(Invoice).count() == invoices
    d = adm.get(url).json()
    assert (d["status"], d["events"][-1]["note"], d["beyond_quote"]) == ("billed_outside", "FT 12/2026", 600)  # la consegna di prova è senza preventivo
    # non si ripropone, non si fattura due volte, e il cost report lo conta come fatturato
    assert adm.get(f"{BASE}/preview?project_id={lost['project']}").json()["total_proposed"] == 500
    assert adm.post(f"{url}/invoice", data={"issue_date": "2026-12-31"}).status_code == 400
    assert adm.post(f"{url}/billed-outside", data={"reference": "x"}).status_code == 400
    rep = adm.get("/cost-report/api/list").json()
    row = next(x for x in (rep if isinstance(rep, list) else rep["rows"]) if x["id"] == lost["job"].id)
    assert row["billed_admin_net"] == 0
    # indietro
    assert adm.post(f"{url}/cancel").status_code == 200
    s.expire_all()
    line, dcp = s.get(JobCostLine, lost["color"].id), s.get(JobDeliverable, lost["dcp"])
    assert (line.billing_status.value, line.billed_amount, dcp.billing_status.value, dcp.billed_amount) == (
        "not_billed", None, "not_billed", 0)
    assert adm.get(f"{BASE}/preview?project_id={lost['project']}").json()["total_proposed"] == 2100


def test_accounting_cannot_skip_validation(lost):
    c = as_role(lost, "accounting")
    url = f"{BASE}/{lost['batch']}/billed-outside"
    assert c.post(url, data={"reference": "x"}).status_code == 403
    as_role(lost, "admin").post(f"{BASE}/{lost['batch']}/approve")
    assert as_role(lost, "accounting").post(url, data={"reference": "x"}).status_code == 200


