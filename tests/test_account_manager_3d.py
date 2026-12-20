"""Referente del progetto e sostituto (α.172.383, fase 3d).

Decisione di Matteo del 20/12: ogni progetto ha un account manager; se
manca (non assegnato, disattivato, assente oggi) se ne occupa il suo diretto
superiore: responsabile di reparto, poi general manager.
"""
from datetime import date, timedelta

from tests.test_role_access_matrix import as_role, env  # noqa: F401  (fixture)


def _setup(env, with_head=True):
    from app.models import Department, Project, Resource, ResourceType, Tenant
    s = env["s"]
    u = env["users"]
    dept = Department(tenant_id=1, code="COMM", name="Commerciale",
                      head_user_id=u["manager"] if with_head else None)
    s.add(dept); s.flush()
    s.add(Resource(tenant_id=1, name="AM", type=ResourceType.person_internal,
                   user_id=u["account_manager"], department_id=dept.id))
    s.get(Tenant, 1).general_manager_user_id = u["admin"]
    prj = s.get(Project, env["project"])
    prj.account_manager_user_id = u["account_manager"]
    s.commit()
    return prj


def _ref(env):
    from app.models import Project
    from app.services.account_manager import effective_referent
    s = env["s"]
    s.expire_all()
    return effective_referent(s, s.get(Project, env["project"]))


def test_assigned_account_manager(env):  # noqa: F811
    _setup(env)
    r = _ref(env)
    assert (r.user.id, r.reason) == (env["users"]["account_manager"], "assigned")


def test_absent_today_goes_to_department_head(env):  # noqa: F811
    from app.models import (Resource, ResourceUnavailability, UnavailabilityKind,
                            UnavailabilityStatus)
    _setup(env)
    s = env["s"]
    res = s.query(Resource).filter_by(user_id=env["users"]["account_manager"]).first()
    today = date.today()
    # permesso di due ore: non conta
    s.add(ResourceUnavailability(resource_id=res.id, start_date=today, end_date=today,
                                 start_time=__import__("datetime").time(9), end_time=__import__("datetime").time(11),
                                 kind=UnavailabilityKind.vacation, status=UnavailabilityStatus.approved))
    s.commit()
    assert _ref(env).reason == "assigned"
    # ferie di giornata intera, approvate
    s.add(ResourceUnavailability(resource_id=res.id, start_date=today - timedelta(days=1),
                                 end_date=today + timedelta(days=2), kind=UnavailabilityKind.vacation,
                                 status=UnavailabilityStatus.approved))
    s.commit()
    r = _ref(env)
    assert (r.user.id, r.reason) == (env["users"]["manager"], "absent")


def test_inactive_without_head_goes_to_general_manager(env):  # noqa: F811
    from app.models import User
    _setup(env, with_head=False)
    s = env["s"]
    s.get(User, env["users"]["account_manager"]).is_active = False
    s.commit()
    r = _ref(env)
    assert (r.user.id, r.reason) == (env["users"]["admin"], "inactive")


def test_unassigned_goes_to_general_manager(env):  # noqa: F811
    from app.models import Project
    _setup(env)
    s = env["s"]
    s.get(Project, env["project"]).account_manager_user_id = None
    s.commit()
    r = _ref(env)
    assert (r.user.id, r.reason) == (env["users"]["admin"], "unassigned")


def test_process_uses_substitute(env):  # noqa: F811
    from app.models import Project, User
    from app.services import processes as proc
    _setup(env)
    s = env["s"]
    s.get(User, env["users"]["account_manager"]).is_active = False
    s.commit()
    s.expire_all()
    prj = s.get(Project, env["project"])
    mgr = s.get(User, env["users"]["manager"])   # responsabile del reparto dell'AM
    adm = s.get(User, env["users"]["admin"])
    assert proc.step_settings(s, "quote", "approve").mode == "project_am"
    assert proc.can_execute(s, mgr, "quote", "approve", prj)
    assert not proc.can_execute(s, adm, "quote", "approve", prj)


def test_project_creation_requires_account_manager(env):  # noqa: F811
    from app.models import Project
    s = env["s"]
    base = {"code": "P-NEW", "title": "Nuovo", "client_id": str(env["client"])}
    # il producer non può essere AM: deve indicarlo
    prod = as_role(env, "producer")
    assert prod.post("/projects/api", data=base).status_code == 400
    r = prod.post("/projects/api", data={**base, "account_manager_user_id": str(env["users"]["account_manager"])})
    assert r.status_code == 200, r.text
    assert s.get(Project, r.json()["id"]).account_manager_user_id == env["users"]["account_manager"]
    # l'account manager che crea è proposto come referente
    am = as_role(env, "account_manager")
    r = am.post("/projects/api", data={**base, "code": "P-NEW2"})
    assert r.status_code == 200, r.text
    s.expire_all()
    assert s.get(Project, r.json()["id"]).account_manager_user_id == env["users"]["account_manager"]
    # il viewer non può essere referente
    r = am.post("/projects/api", data={**base, "code": "P-NEW3",
                                        "account_manager_user_id": str(env["users"]["viewer"])})
    assert r.status_code == 400


def test_general_manager_and_department_head_settings(env):  # noqa: F811
    from app.models import Department, Tenant
    s = env["s"]
    admin = as_role(env, "admin")
    r = admin.put("/settings/api/processes/general-manager", data={"user_id": str(env["users"]["manager"])})
    assert r.status_code == 200, r.text
    s.expire_all()
    assert s.get(Tenant, 1).general_manager_user_id == env["users"]["manager"]
    assert as_role(env, "manager").put("/settings/api/processes/general-manager",
                                       data={"user_id": "0"}).status_code == 403
    r = admin.post("/departments/api", data={"code": "AUD", "name": "Audio",
                                             "head_user_id": str(env["users"]["producer"])})
    assert r.status_code == 200, r.text
    s.expire_all()
    assert s.query(Department).filter_by(code="AUD").first().head_user_id == env["users"]["producer"]
    page = admin.get("/departments/", follow_redirects=True)
    assert page.status_code == 200 and 'id="ed-head"' in page.text
