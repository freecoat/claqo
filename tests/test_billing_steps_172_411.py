"""Fasi dei progetti e scaglioni 30/40/30 (α.172.411)."""
from datetime import date, datetime, timedelta

import pytest

from tests.test_batch_overruns_172_407 import FISCAL, _batch, _jcl, ctx  # noqa: F401  (fixture)
from tests.test_role_access_matrix import as_role, env, matrix  # noqa: F401  (fixture)

API = "/finance/api/steps"


@pytest.fixture
def prj(ctx):  # noqa: F811
    """Un progetto con preventivo da 1000 al suo cliente, senza calendario né ore."""
    from app.models import JobCostLine, Project, Quote
    s = ctx["s"]
    for j in s.query(JobCostLine):
        j.quantity_actual = j.total_accrued = 0
    s.query(Quote).filter_by(number="Q-OV").one().total_after_discount = 1000
    s.commit()
    ctx["p"] = s.get(Project, ctx["project"])
    return ctx


def look(c, d=None):
    from app.services import billing_steps
    c["s"].expire_all()
    return billing_steps.overview(c["s"], 1, [c["p"]], now=d)[c["project"]]


def book(c, when, label="COLOR", state="done"):
    from app.models import Booking, BookingState
    c["s"].add(Booking(tenant_id=1, job_id=c["job"].id, start_datetime=when, end_datetime=when + timedelta(hours=4),
                       notes=label + "\n[nota]", state=BookingState(state)))
    c["s"].commit()


def states(o):
    return [x["state"] for x in o["clients"][0]["steps"]]


def test_phases_follow_the_calendar(prj):
    now = datetime(2026, 12, 20)
    assert look(prj, now)["phase"] == "todo"
    book(prj, now - timedelta(days=9), "DAILIES COLOR")          # giornalieri: lavoro iniziato, non color
    o = look(prj, now)
    assert (o["phase"], o["due"], states(o)) == ("work", 300, ["due", "later", "later"])
    book(prj, now - timedelta(days=5))
    prj["color"].quantity_actual = 6
    prj["s"].commit()
    assert look(prj, now)["phase"] == "delivery"
    book(prj, now + timedelta(days=5), state="tentative")        # altra sessione in calendario: non è finita
    assert look(prj, now)["phase"] == "work"


def test_color_needs_half_of_the_quoted_hours_or_a_delivery(prj):
    from app.models import DeliverableStatus, JobDeliverable
    now = datetime(2026, 12, 20)
    book(prj, now - timedelta(days=5))
    prj["color"].quantity_actual = 2
    prj["s"].commit()
    assert look(prj, now)["phase"] == "work"
    prj["s"].add(JobDeliverable(tenant_id=1, job_id=prj["job"].id, name="DCP", status=DeliverableStatus.delivered))
    prj["s"].commit()
    assert look(prj, now)["phase"] == "delivery"


def test_completed_project_owes_everything_and_amounts_add_up(prj):
    from app.models import ProjectStatus, Quote
    prj["p"].status = ProjectStatus.completed
    prj["s"].query(Quote).one().total_after_discount = 1000.01
    prj["s"].commit()
    o = look(prj)
    assert o["phase"] == "done" and o["due"] == 1000.01
    assert round(sum(x["amount"] for x in o["clients"][0]["steps"]), 2) == 1000.01


def test_manual_correction_and_back_to_automatic(prj):
    adm = as_role(prj, "admin")
    url = f"{API}/{prj['project']}"
    d = adm.put(f"{url}/color", data={"reached": "yes", "on": "2026-12-01"}).json()
    assert d["phase"] == "delivery" and d["due"] == 700 and d["moments"]["color"]["manual"]
    assert d["moments"]["start"]["reached"]                      # il momento dopo comprende il precedente
    d = adm.put(f"{url}/start", data={"reached": "no"}).json()
    assert d["due"] == 400
    adm.put(f"{url}/start", data={"reached": "auto"})
    assert adm.put(f"{url}/color", data={"reached": "auto"}).json()["phase"] == "todo"
    assert adm.put(f"{url}/altro", data={"reached": "yes"}).status_code == 400
    assert adm.put(f"{url}/color", data={"reached": "forse"}).status_code == 400


def test_percentages_must_make_100(prj):
    adm = as_role(prj, "admin")
    url = f"{API}/{prj['project']}/plan"
    assert adm.put(url, data={"start": 50, "color": 50, "end": 10}).status_code == 400
    assert adm.put(url, data={"start": 120, "color": -20, "end": 0}).status_code == 400
    d = adm.put(url, data={"start": 50, "color": 0, "end": 50}).json()
    assert [x["amount"] for x in d["clients"][0]["steps"]] == [500, 0, 500]


def test_billed_outside_covers_the_step_and_can_be_undone(prj):
    acc, adm = as_role(prj, "accounting"), as_role(prj, "admin")
    url = f"{API}/{prj['project']}"
    form = {"client_id": prj["client"], "reference": "FT 12/2026"}
    assert acc.post(f"{url}/start/billed-outside", data=form).status_code == 409      # non ancora raggiunto
    adm.put(f"{url}/start", data={"reached": "yes"})
    assert acc.post(f"{url}/start/billed-outside", data={**form, "reference": "  "}).status_code == 400
    assert acc.post(f"{url}/start/billed-outside", data={**form, "client_id": 999}).status_code == 404
    d = acc.post(f"{url}/start/billed-outside", data=form).json()
    assert (d["billed"], d["due"], states(d)[0]) == (300, 0, "billed")
    assert acc.post(f"{url}/start/billed-outside", data=form).status_code == 409      # due volte no
    d = acc.delete(f"{url}/outside/{d['outside'][0]['id']}").json()
    assert (d["billed"], d["due"], d["outside"]) == (0, 300, [])


def test_paid_part_of_an_outside_invoice(prj):
    adm, url = as_role(prj, "admin"), f"{API}/{prj['project']}"
    adm.put(f"{url}/start", data={"reached": "yes"})
    form = {"client_id": prj["client"], "reference": "FT 1"}
    assert adm.get(url).json()["paid"] is None
    assert adm.post(f"{url}/start/billed-outside", data={**form, "paid": 301}).status_code == 400
    d = adm.post(f"{url}/start/billed-outside", data={**form, "paid": 150}).json()
    assert (d["billed"], d["paid"]) == (300, 150)
    one = f"{url}/outside/{d['outside'][0]['id']}"
    assert adm.put(one, data={"reference": "FT 2", "paid": -1}).status_code == 400
    assert as_role(prj, "producer").put(one, data={"reference": "FT 2", "paid": 300}).status_code == 403
    d = adm.put(one, data={"reference": "FT 2", "paid": 300}).json()
    assert d["paid"] == 300 and d["outside"][0]["reference"] == "FT 2"
    assert adm.get(API).json()["totals"]["paid"] == 300


def test_final_invoice_deducts_what_was_billed_outside(prj):
    from app.models import Invoice, InvoiceLine
    adm = as_role(prj, "admin")
    url = f"{API}/{prj['project']}"
    adm.put(f"{url}/start", data={"reached": "yes"})
    d = adm.post(f"{url}/start/billed-outside", data={"client_id": prj["client"], "reference": "FT 12/2026"}).json()
    ap = d["outside"][0]["id"]
    b = _batch(prj, "BB-S", [(prj["color"], 1000)])
    base = "/finance/api/billing"
    assert adm.post(f"{base}/{b}/approve").status_code == 200
    r = adm.post(f"{base}/{b}/invoice", data={"issue_date": "2026-12-31", "advance_consumptions": f"{ap}:300"})
    assert r.status_code == 200, r.text
    s = prj["s"]; s.expire_all()
    inv = s.query(Invoice).filter(Invoice.project_id == prj["project"]).one()
    assert inv.subtotal == 700
    assert s.query(InvoiceLine).filter(InvoiceLine.total < 0).one().description == "Scomputo acconto FT 12/2026"
    d = adm.get(url).json()
    assert d["billed"] == 1000 and d["due"] == 0 and d["outside"][0]["used"]
    assert adm.delete(f"{url}/outside/{ap}").status_code == 409


def test_each_client_pays_its_own_quote(prj):
    from app.models import Client, Invoice, Quote, QuoteStatus
    s = prj["s"]
    other, stranger = (Client(tenant_id=1, name=n, **FISCAL) for n in ("Secondo", "Estraneo"))
    s.add_all([other, stranger]); s.flush()
    s.add(Quote(tenant_id=1, number="Q-2", title="Q2", project_id=prj["project"], client_id=other.id,
                status=QuoteStatus.approved, issue_date=date(2026, 12, 1), total_after_discount=500))
    s.commit()
    adm = as_role(prj, "admin")
    d = adm.put(f"{API}/{prj['project']}/start", data={"reached": "yes"}).json()
    assert {c["client"]: c["due"] for c in d["clients"]} == {"Cliente Uno": 300, "Secondo": 150}
    url = f"/finance/api/projects/{prj['project']}/advances"
    form = {"amount": 150, "issue_date": "2026-12-26"}
    assert adm.post(url, data={**form, "client_id": stranger.id}).status_code == 400
    r = adm.post(url, data={**form, "client_id": other.id})
    assert r.status_code == 200, r.text
    assert s.query(Invoice).filter(Invoice.project_id == prj["project"]).one().client_id == other.id
    d = adm.get(f"{API}/{prj['project']}").json()
    assert {c["client"]: c["due"] for c in d["clients"]} == {"Cliente Uno": 300, "Secondo": 0}


def test_who_can_see_and_change(prj):
    from app.services.rbac import PRESET_PERMISSIONS
    has = lambda *ps: {r for r, own in PRESET_PERMISSIONS.items() if all(p in own for p in ps)}  # noqa: E731
    see = has("view_finance")
    matrix(prj, lambda c: c.get(API), see)
    for role in set(PRESET_PERMISSIONS) - see:
        c = as_role(prj, role)
        assert c.get(f"{API}/{prj['project']}").status_code == 403
        assert c.put(f"{API}/{prj['project']}/start", data={"reached": "yes"}).status_code == 403
    for role in set(PRESET_PERMISSIONS) - has("view_finance", "emit_invoices"):
        r = as_role(prj, role).post(f"{API}/{prj['project']}/start/billed-outside",
                                    data={"client_id": prj["client"], "reference": "x"})
        assert r.status_code == 403, role


def test_project_list_shows_phase_to_all_and_money_only_to_finance(prj):
    row = as_role(prj, "admin").get("/projects/api?steps=1").json()[0]
    assert row["phase"] == "todo" and row["agreed"] == 1000
    assert "phase" not in as_role(prj, "admin").get("/projects/api").json()[0]
    rows = as_role(prj, "viewer").get("/projects/api?steps=1").json()
    assert all(r["agreed"] is None and r["due"] is None and r["phase"] for r in rows)


def test_list_hides_amounts_of_projects_the_user_cannot_open(prj, monkeypatch):
    from app.routers import projects as router
    monkeypatch.setattr(router, "sees_all_projects", lambda u: False)
    monkeypatch.setattr(router, "has_permission", lambda u, p: False)
    monkeypatch.setattr(router, "accessible_project_ids", lambda u, db: set())
    row = as_role(prj, "admin").get("/projects/api?steps=1").json()[0]
    assert row["agreed"] is None and row["due"] is None and row["phase"]
    monkeypatch.setattr(router, "accessible_project_ids", lambda u, db: {prj["project"]})
    assert as_role(prj, "admin").get("/projects/api?steps=1").json()[0]["agreed"] == 1000


def test_lost_project_keeps_what_was_billed_outside(prj):
    from app.models import AdvancePayment, Quote, QuoteStatus
    adm, url = as_role(prj, "admin"), f"{API}/{prj['project']}"
    adm.put(f"{url}/start", data={"reached": "yes"})
    assert adm.post(f"{url}/start/billed-outside", data={"client_id": prj["client"], "reference": "FT 1"}).status_code == 200
    q = prj["s"].query(Quote).filter_by(number="Q-OV").one()
    q.status, prj["job"].quote_id = QuoteStatus.approved, q.id
    prj["s"].commit()
    r = adm.put(f"/quotes/api/{q.id}/status", data={"status": "rejected", "mode": "lost"})
    assert r.status_code == 409 and "acconti già fatturati" in r.json()["detail"], r.text
    prj["s"].expire_all()
    assert prj["s"].query(AdvancePayment).one().status.value == "open"


def test_menu_levels_keep_the_open_page_in_view(env):  # noqa: F811
    from app.models import User
    from app.services import navigation as nav
    u = env["s"].get(User, env["users"]["admin"])
    assert [x["id"] for x in nav.nav_for(u, "finance")["tabs"]["more"]] == ["suppliers", "overhead", "finance_reports"]
    for a in nav.AREAS:
        for p in a.pages:
            if not p.can(u):
                continue
            tabs = nav.nav_for(u, p.id)["tabs"]
            assert p.id in [x["id"] for x in tabs["main"]], p.id
            assert len(tabs["more"]) != 1, p.id
