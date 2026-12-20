"""Allineamento ai processi (α.172.385, fase 3d).

- Rettifiche sulle righe del cost report (stato di fatturazione, passa al
  commerciale) = validazione: account manager del progetto o sostituto.
- Avvisi che andavano per ruolo ora vanno ai destinatari dei passaggi.
- I progetti creati da acquisizioni e copilot ricevono un account manager.
"""
import pytest

from tests.test_role_access_matrix import as_role, env  # noqa: F401  (fixture)


@pytest.fixture
def jcl(env):  # noqa: F811
    from app.models import Job, JobCostLine, JCLBillingStatus, Project
    s = env["s"]
    s.get(Project, env["project"]).account_manager_user_id = env["users"]["account_manager"]
    job = Job(tenant_id=1, code="J-AL", title="J", project_id=env["project"], client_id=env["client"])
    s.add(job); s.flush()
    line = JobCostLine(tenant_id=1, job_id=job.id, description="Conform", unit="day", unit_price=500,
                       total_quoted=500, total_accrued=500, is_billable=True,
                       billing_status=JCLBillingStatus.not_billed)
    s.add(line); s.commit()
    return line.id


def test_line_status_is_a_validation(env, jcl):  # noqa: F811
    url = f"/finance/api/billing/jcl/{jcl}/billing-status"
    assert as_role(env, "manager").patch(url, data={"new_status": "lost"}).status_code == 403
    assert as_role(env, "producer").patch(url, data={"new_status": "lost"}).status_code == 403
    assert as_role(env, "account_manager").patch(url, data={"new_status": "lost"}).status_code == 200
    # "pagata" è il passaggio incassi: la contabilità sì, l'account manager no
    assert as_role(env, "accounting").patch(url, data={"new_status": "paid"}).status_code == 200
    assert as_role(env, "account_manager").patch(url, data={"new_status": "paid"}).status_code == 403


def test_refer_to_sales_is_a_validation(env, jcl):  # noqa: F811
    data = {"jcl_id": str(jcl), "mode": "new_linked"}
    assert as_role(env, "manager").post("/finance/api/billing/refer-to-sales", data=data).status_code == 403
    assert as_role(env, "accounting").post("/finance/api/billing/refer-to-sales", data=data).status_code == 403
    # l'account manager passa il controllo (poi il contenuto può non bastare)
    assert as_role(env, "account_manager").post("/finance/api/billing/refer-to-sales",
                                                data=data).status_code != 403


def test_approve_billing_permission_is_gone(env):  # noqa: F811
    from app.services.rbac import ALL_PERMISSION_KEYS, PRESET_PERMISSIONS
    assert "approve_billing" not in ALL_PERMISSION_KEYS
    assert all("approve_billing" not in v for v in PRESET_PERMISSIONS.values())


def test_step_notifications_reach_submitters_and_referent(env):  # noqa: F811
    from app.models import Notification, Project
    from app.services import processes as proc
    s = env["s"]
    prj = s.get(Project, env["project"])
    prj.account_manager_user_id = env["users"]["account_manager"]
    s.commit()
    n = proc.notify_step(s, "cost_report", "submit", prj, kind="extra_after_billed",
                         title="Extra", severity="action_required", payload={"jcl_id": 7},
                         extra_user_ids=proc.referent_ids(s, prj), commit=True)
    rows = s.query(Notification).filter_by(kind="extra_after_billed").all()
    who = {r.user_id for r in rows}
    assert n == len(rows)
    assert {env["users"]["producer"], env["users"]["account_manager"]} <= who
    assert env["users"]["accounting"] not in who and env["users"]["viewer"] not in who
    assert all(r.severity == "action_required" and r.payload["jcl_id"] == 7 for r in rows)


def test_booking_project_helper(env):  # noqa: F811
    from types import SimpleNamespace
    from app.models import Job
    from app.routers.planning import _booking_project
    s = env["s"]
    job = Job(tenant_id=1, code="J-BK", title="J", project_id=env["project"], client_id=env["client"])
    s.add(job); s.commit()
    assert _booking_project(s, SimpleNamespace(job_id=job.id)).id == env["project"]
    assert _booking_project(s, SimpleNamespace(job_id=None)) is None


def test_copilot_project_gets_account_manager(env):  # noqa: F811
    from app.models import User
    from app.services.ai_caps.commercial import _h_propose_project
    s = env["s"]
    am = s.get(User, env["users"]["account_manager"])
    prod = s.get(User, env["users"]["producer"])
    r = _h_propose_project(s, {"code": "AI1", "title": "Da AI", "client_id": env["client"]}, user=am)
    from app.models import Project
    assert s.get(Project, r["project_id"]).account_manager_user_id == am.id
    # chi applica non può esserlo: nessuno (→ general manager)
    r = _h_propose_project(s, {"code": "AI2", "title": "Da AI", "client_id": env["client"]}, user=prod)
    assert s.get(Project, r["project_id"]).account_manager_user_id is None
    with pytest.raises(ValueError):
        _h_propose_project(s, {"code": "AI3", "title": "X", "client_id": env["client"],
                               "account_manager_user_id": env["users"]["viewer"]}, user=am)


def test_acquisition_project_gets_owner_as_account_manager(env):  # noqa: F811
    from app.models import Project
    from app.models.models import Acquisition
    s = env["s"]
    acq = Acquisition(tenant_id=1, title="Film nuovo", client_id=env["client"],
                      owner_user_id=env["users"]["account_manager"])
    s.add(acq); s.commit()
    from app.services.acquisition_service import convert_to_project
    p = convert_to_project(s, acq, code="ACQ1", actor_user_id=env["users"]["manager"])
    assert s.get(Project, p.id).account_manager_user_id == env["users"]["account_manager"]


def test_account_manager_sees_own_project(env):  # noqa: F811
    from app.models import Project, User
    from app.services.project_access import accessible_project_ids, user_can_access_project
    s = env["s"]
    am = s.get(User, env["users"]["account_manager"])
    assert not user_can_access_project(am, env["project"], s)
    s.get(Project, env["project"]).account_manager_user_id = am.id
    s.commit()
    assert user_can_access_project(am, env["project"], s)
    assert env["project"] in accessible_project_ids(am, s)


def test_candidates_need_project_rights(env):  # noqa: F811
    url = "/projects/api/account-manager-candidates"
    assert as_role(env, "viewer").get(url).status_code == 403
    assert as_role(env, "account_manager").get(url).status_code == 200


def test_project_notices_only_to_who_sees_project(env):  # noqa: F811
    from app.models import Notification, Project
    from app.services import processes as proc
    s = env["s"]
    prj = s.get(Project, env["project"])
    proc.notify_step(s, "cost_report", "validate", prj, kind="t_cr", title="x", commit=True)
    proc.notify_step(s, "invoice", "emit", prj, kind="t_inv", title="x", commit=True)
    cr = {n.user_id for n in s.query(Notification).filter_by(kind="t_cr")}
    inv = {n.user_id for n in s.query(Notification).filter_by(kind="t_inv")}
    # nessun AM sul progetto: valida chi ha il permesso, ma l'account manager non vede il progetto
    assert env["users"]["account_manager"] not in cr and env["users"]["manager"] in cr
    assert env["users"]["accounting"] in inv


def test_refer_to_sales_other_tenant_is_404(env):  # noqa: F811
    from app.models import Client, Job, JobCostLine, Project, Tenant
    s = env["s"]
    s.add(Tenant(id=2, name="Altro", slug="t2", is_active=True)); s.flush()
    cl = Client(tenant_id=2, name="Altro cliente"); s.add(cl); s.flush()
    pr = Project(tenant_id=2, code="X2", title="Altro", client_id=cl.id); s.add(pr); s.flush()
    job = Job(tenant_id=2, code="J-X2", title="J", project_id=pr.id, client_id=cl.id); s.add(job); s.flush()
    line = JobCostLine(tenant_id=2, job_id=job.id, description="X", unit="day", unit_price=1,
                       total_quoted=1, total_accrued=5, is_billable=True)
    s.add(line); s.commit()
    r = as_role(env, "admin").post("/finance/api/billing/refer-to-sales",
                                    data={"jcl_id": str(line.id), "mode": "new_linked"})
    assert r.status_code == 404
