"""Riesame completo del codice (α.172.393): ogni test fissa un errore trovato."""
import ast
import builtins
import importlib
import json
from datetime import date, datetime
from pathlib import Path

import pytest

from app.models import (
    Booking, BookingAssignment, BookingStatus, Job, JobCostLine, JobStatus, Quote, Resource,
)
from app.models.models import (
    ApiKey, BookingExecutionStatus, NumberingConfig, ProjectMilestone, QuoteStatus, ResourceType, User,
)
from tests.test_role_access_matrix import ROLES, allowed, as_role, env, matrix  # noqa: F401

APP = Path(__file__).resolve().parent.parent / "app"
FINANCE = {"admin", "manager", "account_manager", "producer", "accounting"}


@pytest.fixture
def plan(env):  # noqa: F811
    """Job con una lavorazione a ore e una prenotazione svolta di 4 ore."""
    s = env["s"]
    q = Quote(tenant_id=1, number="Q-1", project_id=env["project"], client_id=env["client"],
              title="Preventivo", status=QuoteStatus.approved, issue_date=date(2026, 12, 1),
              total_with_vat=1220.0)
    s.add(q); s.flush()
    j = Job(tenant_id=1, code="J1", title="Color", project_id=env["project"], client_id=env["client"],
            quote_id=q.id, status=JobStatus.active, budget_quoted=1234.5)
    r = Resource(tenant_id=1, name="Anna", type=ResourceType.person_internal, is_active=True)
    s.add_all([j, r]); s.flush()
    line = JobCostLine(tenant_id=1, job_id=j.id, description="Grading", unit="hour", unit_price=77.0,
                       quantity_quoted=8, total_quoted=616.0)
    s.add(line); s.flush()
    b = Booking(tenant_id=1, job_id=j.id, job_cost_line_id=line.id,
                start_datetime=datetime(2027, 3, 1, 9), end_datetime=datetime(2027, 3, 1, 13),
                status=BookingStatus.confirmed, execution_status=BookingExecutionStatus.done)
    s.add(b); s.flush()
    s.add(BookingAssignment(booking_id=b.id, resource_id=r.id, start_datetime=b.start_datetime,
                            end_datetime=b.end_datetime))
    s.commit()
    return {**env, "job": j.id, "res": r.id, "line": line.id, "booking": b.id, "quote": q.id}


# ── permessi ────────────────────────────────────────────────────

def test_numbering_only_with_settings_permission(env):  # noqa: F811
    got = {code: allowed(as_role(env, code).put(
        "/settings/api/numbering/invoice", data={"format_pattern": "{YYYY}-{NNNNN}"}).status_code)
        for code in ROLES}
    assert {c for c, ok in got.items() if ok} == {"admin", "manager"}


def test_numbering_unchanged_after_refusal(env):  # noqa: F811
    as_role(env, "operator").put("/settings/api/numbering/invoice", data={"format_pattern": "X-{NNN}"})
    assert env["s"].query(NumberingConfig).count() == 0


def test_delete_milestone_requires_edit_projects(env):  # noqa: F811
    s = env["s"]
    m = ProjectMilestone(project_id=env["project"], title="Consegna", target_date=date(2027, 1, 1))
    s.add(m); s.commit()
    url = f"/projects/api/{env['project']}/milestones/{m.id}"
    assert as_role(env, "viewer").delete(url).status_code == 403
    assert as_role(env, "operator").delete(url).status_code == 403
    assert as_role(env, "producer").delete(url).status_code == 200


# ── importi nelle risposte ──────────────────────────────────────

@pytest.mark.parametrize("path,values", [
    ("/jobs/api/{job}", ("1234.5", "77.0", "616.0")),
    ("/jobs/api/{job}/cost-lines/{line}/detail", ("77.0", "616.0")),
    ("/planning/api/jobs", ("1234.5",)),
    ("/planning/api/jobs/{job}", ("1234.5",)),
    ("/projects/api/{project}", ("1234.5", "1220.0")),
])
def test_amounts_only_with_view_finance(plan, path, values):
    url = path.format(**plan)
    for code in ROLES:
        r = as_role(plan, code).get(url, headers={"accept": "application/json"})
        assert r.status_code == 200, (code, url, r.text[:200])
        seen = [v for v in values if v in r.text]
        assert seen == (list(values) if code in FINANCE else []), (code, url)


def _set_rates(plan):
    from app.models.models import JobDeliverable, JobResourceAssignment, ResourceCostType
    s = plan["s"]
    r = s.get(Resource, plan["res"])
    r.daily_rate = r.hourly_rate = r.freelance_hourly_cost = 4321.5
    r.cost_type = ResourceCostType.freelance
    s.add(JobResourceAssignment(job_id=plan["job"], resource_id=r.id, agreed_daily_rate=4321.5))
    d = JobDeliverable(tenant_id=1, job_id=plan["job"], name="DCP")
    s.add(d); s.flush()
    s.get(Booking, plan["booking"]).job_deliverable_id = d.id
    s.commit()
    return d.id


def test_rates_and_internal_costs_only_with_view_finance(plan):
    did = _set_rates(plan)
    for url, value in ((f"/projects/api/{plan['project']}/assignments", "4321.5"),
                       (f"/jobs/api/deliverables/{did}", "4321.5"),
                       (f"/projects/api/{plan['project']}/job-context", "1220.0")):
        for code in ROLES:
            r = as_role(plan, code).get(url, headers={"accept": "application/json"})
            assert r.status_code == 200, (code, url, r.text[:200])
            assert (value in r.text) is (code in FINANCE), (code, url)


def test_client_charge_for_shipping_not_derivable(plan):
    """Costo vettore visibile a chi spedisce; ricarico e addebito al cliente no."""
    from app.models import PhysicalAsset, Project
    from app.models.models import PhysicalAssetKind
    s = plan["s"]
    s.get(Project, plan["project"]).shipping_markup_pct = 37.0
    pa = PhysicalAsset(tenant_id=1, label="HDD", kind=list(PhysicalAssetKind)[0], project_id=plan["project"])
    s.add(pa); s.commit()
    r = as_role(plan, "admin").post("/physical-assets/api/shipments", data={
        "direction": "outgest", "shipping_payer": "charged_to_client", "shipping_cost": "100",
        "billable_to_project_id": plan["project"], "physical_asset_ids": str(pa.id)})
    assert r.status_code == 200, r.text
    line = s.get(JobCostLine, r.json()["auto_billed_jcl_id"])
    assert line.unit_price == 137.0
    urls = (f"/projects/api/{plan['project']}", f"/jobs/api/{plan['job']}",
            f"/jobs/api/{plan['job']}/cost-lines/{line.id}/detail", "/physical-assets/api/ingest-batches",
            f"/physical-assets/api/ingest-batches/{r.json()['batch_id']}")
    for code in ("operator", "viewer"):
        for url in urls:
            x = as_role(plan, code).get(url, headers={"accept": "application/json"})
            assert x.status_code == 200, (code, url)
            assert "137" not in x.text and "37.0" not in x.text and "37%" not in x.text, (code, url)
    data = as_role(plan, "admin").get("/physical-assets/api/ingest-batches").json()
    assert data["total_charged_to_client"] == 137.0


# ── risorse nelle prenotazioni ──────────────────────────────────

def _assignment(rid):
    return {"assignments": json.dumps([{"resource_id": rid, "start_datetime": "2027-03-02T09:00:00",
                                        "end_datetime": "2027-03-02T11:00:00"}]), "force_single_type": "true"}


def test_operator_cannot_move_booking_to_someone_else(plan):
    s = plan["s"]
    s.get(Resource, plan["res"]).user_id = plan["users"]["operator"]
    other = Resource(tenant_id=1, name="Bruno", type=ResourceType.person_internal, is_active=True)
    s.add(other); s.commit()
    url = f"/planning/api/bookings/{plan['booking']}"
    r = as_role(plan, "operator").put(url, data=_assignment(other.id))
    assert r.status_code == 403, r.text
    s.expire_all()
    assert [a.resource_id for a in s.get(Booking, plan["booking"]).assignments] == [plan["res"]]
    r = as_role(plan, "admin").put(url, data=_assignment(other.id))
    assert r.status_code == 200, r.text


def test_resource_of_another_tenant_is_not_assignable(plan):
    from app.models import Tenant
    s = plan["s"]
    if not s.get(Tenant, 2):
        s.add(Tenant(id=2, name="Altra", slug="altra")); s.flush()
    x = Resource(tenant_id=2, name="Estranea", type=ResourceType.person_internal, is_active=True)
    s.add(x); s.commit()
    c = as_role(plan, "admin")
    b = f"/planning/api/bookings/{plan['booking']}"
    span = {"start_datetime": "2027-03-02T09:00:00", "end_datetime": "2027-03-02T11:00:00"}
    assert c.put(b, data=_assignment(x.id)).status_code == 404
    assert c.post(b + "/assignments", data={"resource_id": x.id, **span}).status_code == 404
    assert c.post(f"/projects/api/{plan['project']}/assignments",
                  data={"job_id": plan["job"], "resource_id": x.id}).status_code == 404


# ── chiave API ──────────────────────────────────────────────────

def test_api_key_acts_as_its_own_user(env):  # noqa: F811
    """Senza cookie, resolve_current_user ripiegava sul primo utente (admin)."""
    from fastapi.testclient import TestClient
    from app.services.api_keys import hash_api_key
    s = env["s"]
    plain = "clq_" + "a" * 43
    s.add(ApiKey(tenant_id=1, user_id=env["users"]["viewer"], name="t", key_hash=hash_api_key(plain),
                 key_prefix=plain[:12], is_active=True))
    s.commit()
    c = TestClient(env["app"], follow_redirects=False)
    h = {"authorization": f"Bearer {plain}"}
    assert c.get("/settings/api/me", headers=h).json()["email"] == "viewer@t1.it"
    assert c.get("/settings/api/fs-scan-paths", headers=h).status_code == 403
    c.put("/settings/api/me", headers=h, data={"full_name": "Nuovo nome"})
    s.expire_all()
    assert s.get(User, env["users"]["admin"]).full_name == "Admin"
    assert s.get(User, env["users"]["viewer"]).full_name == "Nuovo nome"


# ── accesso ─────────────────────────────────────────────────────

@pytest.mark.parametrize("email,ok", [
    ("Admin@T1.it", True), (" admin@t1.it ", True), ("altro@t1.it", False),
])
def test_login_ignores_case_and_spaces(env, email, ok):  # noqa: F811
    from fastapi.testclient import TestClient
    c = TestClient(env["app"], follow_redirects=False)
    r = c.post("/auth/login", data={"email": email, "password": "Segreta-123!", "next": "/dashboard"})
    assert (r.status_code == 303) is ok


def test_mfa_pending_token_is_not_a_session(env):  # noqa: F811
    from app.services.auth import create_access_token, get_current_user_from_token
    base = {"sub": "admin@t1.it", "tid": 1}
    assert get_current_user_from_token(env["s"], create_access_token(base)) is not None
    assert get_current_user_from_token(env["s"], create_access_token({**base, "mfa_pending": True})) is None


# ── errori interni ──────────────────────────────────────────────

def test_add_assignment_to_booking(plan):
    r = as_role(plan, "admin").post(f"/planning/api/bookings/{plan['booking']}/assignments", data={
        "resource_id": plan["res"], "role": "colorist",
        "start_datetime": "2027-03-01T14:00:00", "end_datetime": "2027-03-01T16:00:00"})
    assert r.status_code == 200, r.text
    plan["s"].expire_all()
    assert len(plan["s"].get(Booking, plan["booking"]).assignments) == 2


def test_compact_view_without_bookings(env):  # noqa: F811
    r = as_role(env, "admin").get("/planning/api/bookings/compact")
    assert r.status_code == 200, r.text


def test_delivery_variants_page_opens(env):  # noqa: F811
    assert as_role(env, "admin").get("/delivery-variants/").status_code == 200


def test_assign_missing_resource_is_404(plan):
    c = as_role(plan, "admin")
    assert c.post(f"/cost-report/api/job/{plan['job']}/assign-resource", data={"resource_id": 99999}).status_code == 404
    assert c.post("/cost-report/api/job/99999/assign-resource", data={"resource_id": plan["res"]}).status_code == 404


# ── azioni dell'assistente ──────────────────────────────────────

def test_ai_split_recomputes_cost_line(plan, caplog):
    from app.services.ai_caps.planning import _h_propose_split_booking
    s = plan["s"]
    out = _h_propose_split_booking(s, {"booking_id": plan["booking"],
                                       "new_start_datetime": "2027-03-01T09:00:00",
                                       "new_end_datetime": "2027-03-02T18:00:00"})
    s.commit()
    assert "recompute_for_booking failed" not in caplog.text
    b = s.get(Booking, plan["booking"])
    assert len(b.assignments) == out["segments_count"]
    from app.services.cost_line_sync import _booking_billable_hours
    line = s.get(JobCostLine, plan["line"])
    assert line.quantity_actual > 4  # prima restava alle 4 ore iniziali
    assert line.quantity_actual == pytest.approx(_booking_billable_hours(b), abs=0.01)


def test_ai_conflicts_by_project_and_not_only_neighbours(plan, monkeypatch):
    from app.services.ai_caps import planning_analysis as pa
    s = plan["s"]
    monkeypatch.setattr(pa, "now_utc", lambda: datetime(2027, 3, 1))
    # 9-13 esistente; 10-11 e 12-13 si accavallano entrambe con la prima
    for h1, h2 in ((10, 11), (12, 13)):
        b = Booking(tenant_id=1, job_id=plan["job"], start_datetime=datetime(2027, 3, 1, h1),
                    end_datetime=datetime(2027, 3, 1, h2), status=BookingStatus.confirmed)
        s.add(b); s.flush()
        s.add(BookingAssignment(booking_id=b.id, resource_id=plan["res"], start_datetime=b.start_datetime,
                                end_datetime=b.end_datetime))
    s.commit()
    out = pa._h_analyze_conflicts(s, {"project_id": plan["project"]})
    assert out["conflicts_count"] == 2
    assert [c["overlap_minutes"] for c in out["conflicts"]] == [60, 60]
    assert pa._h_analyze_conflicts(s, {"project_id": 99999})["conflicts_count"] == 0


def test_ai_supplier_invoices_query(env):  # noqa: F811
    from app.services.ai_caps.suppliers import _h_query_supplier_invoices
    assert _h_query_supplier_invoices(env["s"], {})["count"] == 0


# ── nomi inesistenti in tutto app/ ──────────────────────────────

def _modules():
    for f in sorted(APP.rglob("*.py")):
        yield f, ".".join(("app", *f.relative_to(APP).with_suffix("").parts)).removesuffix(".__init__")


def test_every_internal_import_exists():
    """Un import dentro una funzione fallisce solo quando la funzione gira: qui si provano tutti."""
    bad = []
    for f, _ in _modules():
        for n in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if isinstance(n, ast.ImportFrom) and n.level == 0 and (n.module or "").split(".")[0] == "app":
                try:
                    mod = importlib.import_module(n.module)
                except ModuleNotFoundError:
                    bad.append(f"{f.name}:{n.lineno} {n.module}")
                    continue
                for a in n.names:
                    if a.name != "*" and not hasattr(mod, a.name):
                        try:
                            importlib.import_module(f"{n.module}.{a.name}")
                        except ModuleNotFoundError:
                            bad.append(f"{f.name}:{n.lineno} {n.module}.{a.name}")
    assert not bad, bad


def test_no_undefined_global_names():
    """Nomi usati nelle funzioni ma mai definiti nel modulo (NameError a runtime)."""
    import symtable
    bad = []
    for f, name in _modules():
        mod = importlib.import_module(name)
        stack = [symtable.symtable(f.read_text(encoding="utf-8"), str(f), "exec")]
        while stack:
            t = stack.pop()
            stack += t.get_children()
            if t.get_type() != "function":
                continue
            for s in t.get_symbols():
                if s.is_global() and s.is_referenced() and not hasattr(mod, s.get_name()) \
                        and not hasattr(builtins, s.get_name()) and s.get_name() != "__class__":
                    bad.append(f"{f.name}:{t.get_lineno()} {s.get_name()}")
    assert not bad, bad


def test_payload_filter_keeps_non_money_fields():
    from app.services.rbac import hide_money
    out = hide_money({"id": 1, "budget": 5, "rows": [{"unit_price": 3, "quantity_quoted": 2}]}, None)
    assert json.loads(json.dumps(out)) == {"id": 1, "budget": None, "rows": [{"unit_price": None, "quantity_quoted": 2}]}
