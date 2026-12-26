"""Tariffe per progetto, extra segnati persi, note spese (α.172.408)."""
from datetime import datetime

import pytest

from tests.test_batch_overruns_172_407 import BASE, _batch, ctx  # noqa: F401
from tests.test_role_access_matrix import as_role, env  # noqa: F401

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 32


# ── tariffa concordata per progetto ──────────────────────────

@pytest.fixture
def rated(ctx):  # noqa: F811
    from app.models import (
        Booking, BookingAssignment, BookingExecutionStatus, Job, Project, Resource,
        ResourceCostType, ResourceType,
    )
    s = ctx["s"]
    r = Resource(tenant_id=1, name="Colorist", type=ResourceType.person_freelance,
                 cost_type=ResourceCostType.freelance, freelance_hourly_cost=50)
    emp = Resource(tenant_id=1, name="Interno", type=ResourceType.person_internal,
                   cost_type=ResourceCostType.employee, monthly_gross_salary=2000)
    p2 = Project(tenant_id=1, code="P2", title="Altro", client_id=ctx["client"])
    s.add_all([r, emp, p2]); s.flush()
    j2 = Job(tenant_id=1, code="J2", title="J2", project_id=p2.id, client_id=ctx["client"])
    s.add(j2); s.flush()
    from tests.test_batch_overruns_172_407 import _jcl
    other = _jcl(s, j2, 0, 0, extra=True)
    for job, line in ((ctx["job"], ctx["color"]), (j2, other)):
        t0, t1 = datetime(2026, 12, 1, 9), datetime(2026, 12, 1, 17)
        b = Booking(tenant_id=1, job_id=job.id, job_cost_line_id=line.id,
                    start_datetime=t0, end_datetime=t1, execution_status=BookingExecutionStatus.done)
        s.add(b); s.flush()
        s.add(BookingAssignment(booking_id=b.id, resource_id=r.id, start_datetime=t0, end_datetime=t1))
    s.commit()
    ctx.update(res=r.id, emp=emp.id, other=other.id, url=f"/projects/api/{ctx['project']}/resource-rates")
    return ctx


def _cost(env, line_id):  # noqa: F811
    from app.models import JobCostLine
    from app.services.cost_line_sync import recompute_cost_line_actual
    env["s"].expire_all()
    line = env["s"].get(JobCostLine, line_id)
    recompute_cost_line_actual(env["s"], line)
    return line.total_cost_accrued


def test_project_rate_replaces_cost_only_there_and_is_reversible(rated):
    adm, color = as_role(rated, "admin"), rated["color"].id
    assert _cost(rated, color) == 400
    r = adm.put(f"{rated['url']}/{rated['res']}", data={"amount": "240", "basis": "day", "hours_per_day": "8"})
    assert r.status_code == 200 and r.json()["hourly"] == 30 and r.json()["recomputed"] == 1, r.text
    assert (_cost(rated, color), _cost(rated, rated["other"])) == (240, 400)
    row = next(x for x in adm.get(rated["url"]).json()["rows"] if x["resource_id"] == rated["res"])
    assert (row["standard_hourly"], row["hourly"], row["on_project"]) == (50, 30, True)
    # zero = lavoro offerto, non "nessuna tariffa"
    assert adm.put(f"{rated['url']}/{rated['res']}", data={"amount": "0"}).status_code == 200
    assert _cost(rated, color) == 0
    assert adm.delete(f"{rated['url']}/{rated['res']}").status_code == 200
    assert _cost(rated, color) == 400


def test_project_rate_rules(rated):
    adm = as_role(rated, "admin")
    assert adm.put(f"{rated['url']}/{rated['emp']}", data={"amount": "10"}).status_code == 400
    assert rated["emp"] not in {x["resource_id"] for x in adm.get(rated["url"]).json()["rows"]}
    for bad in ({"amount": "-1"}, {"amount": "nan"}, {"amount": "5", "basis": "month"},
                {"amount": "5", "basis": "day", "hours_per_day": "0"}):
        assert adm.put(f"{rated['url']}/{rated['res']}", data=bad).status_code == 400, bad
    for role, read, write in (("producer", 200, 200), ("accounting", None, None),
                              ("operator", 403, 403), ("viewer", 403, 403)):
        c = as_role(rated, role)
        if read:
            assert c.get(rated["url"]).status_code == read, role
            assert c.put(f"{rated['url']}/{rated['res']}", data={"amount": "10"}).status_code == write, role


# ── extra persi ──────────────────────────────────────────────

def _lines(c, b):
    return c.get(f"{BASE}/{b}").json()["lines"]


def test_producer_drops_extras_with_trace(ctx):  # noqa: F811
    from app.models import LossEntry, LossReason
    ctx["color"].total_cost_accrued = 700
    b = _batch(ctx, "BB-L", [(ctx["color"], 1300), (ctx["extra"], 200)])
    prod = as_role(ctx, "producer")
    assert prod.get(f"{BASE}/{b}").json()["actions"]["drop_extras"] is True
    color, extra = _lines(prod, b)
    assert (color["beyond"], extra["beyond"]) == (300, 200)
    r = prod.post(f"{BASE}/{b}/lines/{color['id']}/drop-extras", data={"notes": "errore nostro"})
    assert r.status_code == 200 and r.json()["lost"] == 300, r.text
    d = prod.get(f"{BASE}/{b}").json()
    assert (d["total_approved"], d["total_lost"], d["beyond_quote"]) == (1200, 300, 200)
    ev = d["events"][-1]
    assert (ev["kind"], ev["note"], ev["user_name"]) == ("extra_lost", "errore nostro", "Producer")
    assert (ev["detail"]["lost"], ev["detail"]["internal_cost"]) == (300, 700)
    loss = ctx["s"].query(LossEntry).one()
    assert (loss.amount, loss.reason) == (300, LossReason.extra_lost)
    # seconda volta: niente da togliere, nessun doppione
    assert prod.post(f"{BASE}/{b}/lines/{color['id']}/drop-extras").status_code == 400
    assert ctx["s"].query(LossEntry).count() == 1


def test_who_can_drop_extras(ctx):  # noqa: F811
    b = _batch(ctx, "BB-W", [(ctx["extra"], 200)])
    line = _lines(as_role(ctx, "admin"), b)[0]["id"]
    for role in ("accounting", "operator", "viewer"):
        assert as_role(ctx, role).post(f"{BASE}/{b}/lines/{line}/drop-extras").status_code == 403, role


def test_all_lost_closes_without_invoice(ctx):  # noqa: F811
    from app.models import JCLBillingStatus, JobCostLine
    b = _batch(ctx, "BB-Z", [(ctx["extra"], 200)])
    adm = as_role(ctx, "admin")
    line = _lines(adm, b)[0]["id"]
    assert adm.post(f"{BASE}/{b}/lines/{line}/drop-extras").status_code == 200
    r = adm.post(f"{BASE}/{b}/approve")
    assert r.status_code == 200 and r.json()["status"] == "closed", r.text
    assert adm.post(f"{BASE}/{b}/invoice", data={"issue_date": "2026-12-31"}).status_code == 400
    assert adm.post(f"{BASE}/{b}/lines/{line}/drop-extras").status_code == 400
    ctx["s"].expire_all()
    assert ctx["s"].get(JobCostLine, ctx["extra"].id).billing_status == JCLBillingStatus.lost
    # ripensamento: annullando il lotto la voce torna da fatturare
    assert adm.post(f"{BASE}/{b}/cancel").status_code == 200
    ctx["s"].expire_all()
    assert ctx["s"].get(JobCostLine, ctx["extra"].id).billing_status == JCLBillingStatus.not_billed


# ── note spese ───────────────────────────────────────────────

E = "/expenses/api"
ITEM = {"item_date": "2026-01-10", "category": "meals", "description": "Pranzo", "amount": "25.50"}


def _approve(c, cid):
    return c.post(f"{E}/{cid}/approve", data={"revision": c.get(f"{E}/{cid}").json()["submitted_at"]})


def test_approve_only_the_version_read(env):  # noqa: F811
    op, acc = as_role(env, "operator"), as_role(env, "accounting")
    cid, (item,) = _new(op)
    op.post(f"{E}/{cid}/submit")
    seen = acc.get(f"{E}/{cid}").json()["submitted_at"]
    op.post(f"{E}/{cid}/withdraw")
    assert op.put(f"{E}/{cid}/items/{item}", data={**ITEM, "amount": "900"}).status_code == 200
    op.post(f"{E}/{cid}/submit")
    assert acc.post(f"{E}/{cid}/approve", data={"revision": seen}).status_code == 409
    assert acc.post(f"{E}/{cid}/approve").status_code == 409
    assert acc.get(f"{E}/{cid}").json()["status"] == "submitted"
    d = _approve(acc, cid).json()
    assert (d["status"], d["history"][-1]["total"]) == ("approved", 900)


def _new(c, items=1):
    cid = c.post(E, data={"title": "Trasferta"}).json()["id"]
    ids = [c.post(f"{E}/{cid}/items", data=ITEM).json()["id"] for _ in range(items)]
    return cid, ids


def test_expense_claim_full_flow(env):  # noqa: F811
    from app.models import Notification
    op, acc = as_role(env, "operator"), as_role(env, "accounting")
    cid, (item,) = _new(op)
    assert op.post(f"{E}/{cid}/items/{item}/receipt", files={"file": ("s.png", PNG)}).status_code == 200
    km = {**ITEM, "category": "km", "km": "100", "km_rate": "0.42", "amount": "9999"}
    assert op.post(f"{E}/{cid}/items", data=km).json()["total"] == 67.5
    # la bozza la vede solo chi la scrive
    assert acc.get(f"{E}/{cid}").status_code == 404 and acc.get(f"{E}?scope=all").json() == []
    assert op.post(f"{E}/{cid}/submit").json()["status"] == "submitted"
    assert op.post(f"{E}/{cid}/items", data=ITEM).status_code == 400
    assert {n.user_id for n in env["s"].query(Notification).filter_by(kind="expense_submitted")} >= {
        env["users"]["accounting"]}
    r = acc.get(f"{E}/{cid}/items/{item}/receipt")
    assert r.status_code == 200 and r.content == PNG
    assert acc.post(f"{E}/{cid}/return", data={"note": " "}).status_code == 400
    assert acc.post(f"{E}/{cid}/return", data={"note": "manca la data"}).json()["status"] == "returned"
    assert op.get(f"{E}/{cid}").json()["returned_note"] == "manca la data"
    op.post(f"{E}/{cid}/submit")
    assert acc.post(f"{E}/{cid}/reimburse", data={"paid_on": "2026-01-31"}).status_code == 400
    assert _approve(acc, cid).json()["status"] == "approved"
    assert op.post(f"{E}/{cid}/withdraw").status_code == 400
    d = acc.post(f"{E}/{cid}/reimburse", data={"paid_on": "2026-01-31", "payment_ref": "CRO 1"}).json()
    assert (d["status"], d["reimbursed_on"], d["payment_ref"]) == ("reimbursed", "2026-01-31", "CRO 1")
    assert [h["kind"] for h in d["history"]] == ["submitted", "returned", "submitted", "approved", "reimbursed"]


def test_expense_privacy_and_permissions(env):  # noqa: F811
    op, viewer, prod = (as_role(env, r) for r in ("operator", "viewer", "producer"))
    cid, (item,) = _new(op)
    op.post(f"{E}/{cid}/items/{item}/receipt", files={"file": ("s.png", PNG)})
    op.post(f"{E}/{cid}/submit")
    for c in (viewer, prod):
        assert c.get(f"{E}/{cid}").status_code == 404
        assert c.get(f"{E}/{cid}/items/{item}/receipt").status_code == 404
        assert c.post(f"{E}/{cid}/approve").status_code == 404
        assert c.get(f"{E}?scope=all").status_code == 403
        assert c.get(E).json() == []
    assert op.post(f"{E}/{cid}/approve").status_code == 403
    # un operatore non lega la spesa a un progetto che non vede
    cid2, _ = _new(op, 0)
    assert op.post(f"{E}/{cid2}/items", data={**ITEM, "project_id": env["project"]}).status_code == 404
    assert op.get(f"{E}/projects").json() == []


def test_nobody_approves_their_own_unless_alone(env, monkeypatch):  # noqa: F811
    acc = as_role(env, "accounting")
    cid, _ = _new(acc)
    acc.post(f"{E}/{cid}/submit")
    assert acc.get(f"{E}/{cid}").json()["actions"]["approve"] is False
    assert acc.post(f"{E}/{cid}/approve").status_code == 403
    from app.models import User
    for code in ("admin", "manager"):
        env["s"].get(User, env["users"][code]).is_active = False
    env["s"].commit()
    assert _approve(acc, cid).status_code == 200


def test_expense_input_checks(env, tmp_path):  # noqa: F811
    op = as_role(env, "operator")
    cid, (item,) = _new(op)
    for bad in ({"amount": "0"}, {"amount": "nan"}, {"category": "boh"}, {"item_date": "2999-01-01"},
                {"category": "km"}, {"description": " "}):
        assert op.post(f"{E}/{cid}/items", data={**ITEM, **bad}).status_code == 400, bad
    up = f"{E}/{cid}/items/{item}/receipt"
    assert op.post(up, files={"file": ("x.exe", b"MZ")}).status_code == 400
    assert op.post(up, files={"file": ("x.png", b"<script>")}).status_code == 400
    empty, _ = _new(op, 0)
    assert op.post(f"{E}/{empty}/submit").status_code == 400
    # sostituire il file o eliminare la bozza non lascia file orfani
    from app.routers.expenses import receipts_dir
    op.post(up, files={"file": ("a.png", PNG)}); op.post(up, files={"file": ("b.png", PNG)})
    assert len(list(receipts_dir().iterdir())) == 1
    assert op.delete(f"{E}/{cid}").status_code == 200 and not list(receipts_dir().iterdir())


def test_receipts_not_served_by_uploads(tmp_path):
    from app.main import _UploadsFiles
    (tmp_path / "expenses").mkdir(); (tmp_path / "ok").mkdir()
    (tmp_path / "expenses/a.png").write_bytes(PNG); (tmp_path / "ok/a.png").write_bytes(PNG)
    files = _UploadsFiles(directory=tmp_path)
    assert files.lookup_path("ok/a.png")[1] is not None
    for p in ("expenses/a.png", "EXPENSES/a.png", "ok/../expenses/a.png", "/expenses/a.png", "./expenses/a.png"):
        assert files.lookup_path(p)[1] is None, p


def test_translations_complete():
    import re
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / "app"
    js = (root / "static/js/i18n.js").read_text(encoding="utf-8")
    used = set()
    for f in ("expenses", "project_detail", "finance", "cost_report"):
        t = (root / f"templates/pages/{f}.html").read_text(encoding="utf-8")
        used |= set(re.findall(r"['\"]((?:exp|prr|bb|wo)\.[a-z_.]*[a-z])['\"]", t))
    used |= {f"exp.cat.{c}" for c in __import__("app.routers.expenses", fromlist=["x"]).CATEGORIES}
    missing = [k for k in sorted(used) if len(re.findall(rf"^\s*'{re.escape(k)}':", js, re.M)) != 1]
    assert not missing


def test_rate_card_only_for_who_sees_money(env):  # noqa: F811
    url = f"/projects/{env['project']}"
    assert 'id="prr-rows"' in as_role(env, "producer").get(url).text
    assert 'id="prr-rows"' not in as_role(env, "operator").get(url).text
