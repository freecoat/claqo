"""Ore fatturate secondo l'orario di lavoro (α.172.378, fase 3b).

Decisioni di Matteo del 19/12:
- 9–18 sono 9 ore; con la pausa pranzo di un'ora diventano 8. L'orario è
  quello aziendale (WorkingHoursPolicy predefinita), modificabile per persona.
- Lo straordinario si fattura solo dopo l'approvazione.
"""
from datetime import datetime, time

import pytest

from app.models import (
    Booking, BookingAssignment, BookingExecutionStatus, BookingOvertimeStatus, BookingStatus,
    Client, Job, JobCostLine, Project, Resource, ResourceType, WorkingHoursPolicy,
)
from app.services.booking_cost import compute_assignment_breakdown, has_overtime_window, split_hours
from app.services.cost_line_sync import (
    _booking_billable_hours, booking_outside_hours, recompute_cost_line_actual,
)

MON = datetime(2026, 12, 14)   # lunedì
SUN = datetime(2026, 12, 13)   # domenica


def at(day, h, m=0):
    return day.replace(hour=h, minute=m)


def _policy(db, *, default=True, name="Azienda", afternoon=(14, 18), morning=(9, 13)):
    p = WorkingHoursPolicy(
        tenant_id=1, name=name, is_default=default,
        morning_start=time(*((morning[0], 0))), morning_end=time(morning[1], 0),
        afternoon_start=time(afternoon[0], 0) if afternoon else None,
        afternoon_end=time(afternoon[1], 0) if afternoon else None,
        holidays_country="IT",
    )
    db.add(p); db.flush()
    return p


@pytest.fixture
def env(db):
    _policy(db)
    cli = Client(tenant_id=1, name="ACME"); db.add(cli); db.flush()
    prj = Project(tenant_id=1, code="P1", title="P", client_id=cli.id); db.add(prj); db.flush()
    job = Job(tenant_id=1, code="J1", title="J", project_id=prj.id, client_id=cli.id)
    db.add(job); db.flush()
    jcl = JobCostLine(tenant_id=1, job_id=job.id, description="Color", unit="hr",
                      quantity_quoted=20, unit_price=100.0)
    db.add(jcl); db.flush()
    carlo = Resource(tenant_id=1, name="Carlo", type=ResourceType.person_internal, is_active=True)
    sala = Resource(tenant_id=1, name="Sala A", type=ResourceType.studio, is_active=True)
    db.add_all([carlo, sala]); db.flush()
    return {"db": db, "job": job, "jcl": jcl, "carlo": carlo, "sala": sala}


def _booking(env, start, end, *, resources=("carlo",), ot=BookingOvertimeStatus.none, done=True):
    db = env["db"]
    b = Booking(tenant_id=1, job_id=env["job"].id, job_cost_line_id=env["jcl"].id,
                start_datetime=start, end_datetime=end, status=BookingStatus.confirmed,
                execution_status=BookingExecutionStatus.done if done else BookingExecutionStatus.planned,
                overtime_status=ot)
    db.add(b); db.flush()
    for key in resources:
        db.add(BookingAssignment(booking_id=b.id, resource_id=env[key].id,
                                 start_datetime=start, end_datetime=end))
    db.flush(); db.refresh(b)
    return b


# ── divisione delle ore ────────────────────────────────────

def test_full_day_with_lunch_is_eight_hours(db):
    p = _policy(db)
    s = split_hours(at(MON, 9), at(MON, 18), p)
    assert (s.regular, s.lunch, s.outside) == (8.0, 1.0, 0.0)


def test_lunch_not_overtime(db):
    p = _policy(db)
    assert not has_overtime_window(at(MON, 9), at(MON, 18), p)
    assert has_overtime_window(at(MON, 9), at(MON, 20), p)


def test_working_through_lunch_only_is_outside_hours(db):
    p = _policy(db)
    s = split_hours(at(MON, 13), at(MON, 14), p)
    assert (s.regular, s.lunch, s.outside) == (0.0, 0.0, 1.0)


def test_morning_only_has_no_lunch(db):
    p = _policy(db)
    s = split_hours(at(MON, 9), at(MON, 13), p)
    assert (s.regular, s.lunch, s.outside) == (4.0, 0.0, 0.0)


def test_continuous_schedule_has_no_lunch(db):
    p = _policy(db, afternoon=None, morning=(9, 17))
    s = split_hours(at(MON, 9), at(MON, 18), p)
    assert (s.regular, s.lunch, s.outside) == (8.0, 0.0, 1.0)


def test_sunday_is_all_outside(db):
    p = _policy(db)
    s = split_hours(at(SUN, 9), at(SUN, 18), p)
    assert (s.regular, s.outside) == (0.0, 9.0)


def test_breakdown_does_not_count_lunch_as_overtime(env):
    b = _booking(env, at(MON, 9), at(MON, 18))
    pol = env["db"].query(WorkingHoursPolicy).first()
    br = compute_assignment_breakdown(b.assignments[0], pol, set(), b)
    assert (br.regular_hours, br.overtime_hours, br.break_hours) == (8.0, 0.0, 1.0)
    assert br.weighted_factor == 8.0


# ── ore fatturabili ────────────────────────────────────────

def test_billable_hours_skip_lunch(env):
    assert _booking_billable_hours(_booking(env, at(MON, 9), at(MON, 18))) == 8.0


def test_overtime_billed_only_when_approved(env):
    pending = _booking(env, at(MON, 9), at(MON, 20), ot=BookingOvertimeStatus.pending)
    assert _booking_billable_hours(pending) == 8.0
    assert booking_outside_hours(env["db"], pending) == 2.0
    approved = _booking(env, at(MON + (MON - SUN), 9), at(MON + (MON - SUN), 20),
                        ot=BookingOvertimeStatus.approved)
    assert _booking_billable_hours(approved) == 10.0


def test_person_outside_hours_does_not_fall_back_to_room_hours(env):
    b = _booking(env, at(MON, 19), at(MON, 22), resources=("carlo", "sala"))
    assert _booking_billable_hours(b) == 0.0


def test_room_only_booking_keeps_gross_hours(env):
    b = _booking(env, at(MON, 9), at(MON, 18), resources=("sala",))
    assert _booking_billable_hours(b) == 9.0


def test_per_person_schedule_overrides_company(env):
    db = env["db"]
    part_time = _policy(db, default=False, name="Part-time", afternoon=None, morning=(9, 13))
    env["carlo"].working_hours_policy_id = part_time.id
    db.flush(); db.refresh(env["carlo"])
    b = _booking(env, at(MON, 9), at(MON, 18))
    assert _booking_billable_hours(b) == 4.0
    assert booking_outside_hours(db, b) == 5.0


def test_manual_mode_untouched(env):
    b = _booking(env, at(MON, 9), at(MON, 18))
    b.billable_hours_mode = "manual"; b.billable_hours_manual = 9.0
    assert _booking_billable_hours(b) == 9.0


def test_accrued_uses_billable_hours(env):
    _booking(env, at(MON, 9), at(MON, 18))
    _booking(env, at(MON + (MON - SUN), 9), at(MON + (MON - SUN), 20),
             ot=BookingOvertimeStatus.pending)
    recompute_cost_line_actual(env["db"], env["jcl"])
    assert env["jcl"].quantity_actual == 16.0
    assert env["jcl"].total_accrued == 1600.0


# ── stato straordinario dei booking esistenti ──────────────

def test_recheck_overtime_script(env):
    from app.services.overtime_recheck import recheck_overtime
    lunch_only = _booking(env, at(MON, 9), at(MON, 18), ot=BookingOvertimeStatus.pending)
    late = _booking(env, at(MON + (MON - SUN), 9), at(MON + (MON - SUN), 20))
    rep = recheck_overtime(env["db"], apply=False)
    assert [i["booking_id"] for i in rep["pending_to_none"]] == [lunch_only.id]
    assert [i["booking_id"] for i in rep["none_to_pending"]] == [late.id]
    assert lunch_only.overtime_status == BookingOvertimeStatus.pending  # anteprima
    rep = recheck_overtime(env["db"], apply=True)
    assert lunch_only.overtime_status == BookingOvertimeStatus.none
    assert late.overtime_status == BookingOvertimeStatus.pending
    assert rep["cost_lines_recomputed"] == 1


# ── planning: lo straordinario si segnala già alla creazione ─

import json  # noqa: E402

from fastapi.testclient import TestClient  # noqa: E402


@pytest.fixture
def web(monkeypatch):
    """App su DB in-memory con un producer (approva straordinari ma non in
    automatico) e un admin (approva in automatico)."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool
    from app.models import Role, User
    from app.models.models import Base
    import app.database as database
    import app.main as main_mod
    from app.database import get_db
    from app.services.auth import create_access_token

    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False},
                           poolclass=StaticPool, future=True)
    Base.metadata.create_all(engine)
    TS = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(database, "engine", engine)
    monkeypatch.setattr(database, "SessionLocal", TS)
    s = TS()
    _policy(s)
    perms = ["view_planning", "edit_planning_own", "edit_planning_all", "assign_resources",
             "approve_overtime", "view_projects"]
    roles = {"producer": Role(tenant_id=1, code="producer", name="Producer", permissions=perms,
                              is_system=True, is_active=True),
             "admin": Role(tenant_id=1, code="admin", name="Admin", permissions=perms + ["manage_roles", "approve_overtime_self"],
                           is_system=True, is_active=True)}
    s.add_all(roles.values()); s.flush()
    users = {}
    for code, r in roles.items():
        u = User(tenant_id=1, email=f"{code}@t.it", full_name=code, hashed_password="x",
                 role_id=r.id, is_active=True)
        s.add(u); s.flush(); users[code] = u
    carlo = Resource(tenant_id=1, name="Carlo", type=ResourceType.person_internal, is_active=True)
    cli = Client(tenant_id=1, name="ACME"); s.add_all([carlo, cli]); s.flush()
    prj = Project(tenant_id=1, code="P1", title="P", client_id=cli.id); s.add(prj); s.flush()
    job = Job(tenant_id=1, code="J1", title="J", project_id=prj.id, client_id=cli.id)
    s.add(job); s.flush()
    jcl = JobCostLine(tenant_id=1, job_id=job.id, description="Color", unit="hr",
                      quantity_quoted=20, unit_price=100.0)
    s.add(jcl); s.commit()

    def _override():
        yield s

    main_mod.app.dependency_overrides[get_db] = _override

    def client(code):
        tok = create_access_token({"sub": users[code].email, "tid": 1})
        return TestClient(main_mod.app, headers={"Cookie": f"access_token={tok}"})

    try:
        yield {"s": s, "client": client, "carlo": carlo.id, "users": users, "job": job.id,
               "jcl": jcl.id}
    finally:
        main_mod.app.dependency_overrides.pop(get_db, None)
        s.close(); engine.dispose()


def _create(web, who, start, end):
    r = web["client"](who).post("/planning/api/bookings", data={
        "assignments": json.dumps([{"resource_id": web["carlo"], "start_datetime": start,
                                    "end_datetime": end}]),
        "job_id": web["job"], "job_cost_line_id": web["jcl"], "status": "confirmed", "force_single_type": "true"})
    assert r.status_code == 200, r.text
    return web["s"].get(Booking, r.json()["id"])


def test_create_booking_outside_hours_goes_pending(web):
    from app.models import Notification
    b = _create(web, "producer", "2026-12-14T09:00:00", "2026-12-14T20:00:00")
    web["s"].refresh(b)
    assert b.overtime_status == BookingOvertimeStatus.pending
    # l'admin approva straordinari: riceve la notifica
    n = web["s"].query(Notification).filter(Notification.user_id == web["users"]["admin"].id).all()
    assert n and "Straordinario" in n[-1].title


def test_create_booking_with_lunch_is_not_overtime(web):
    b = _create(web, "producer", "2026-12-14T09:00:00", "2026-12-14T18:00:00")
    web["s"].refresh(b)
    assert b.overtime_status == BookingOvertimeStatus.none


def test_admin_booking_outside_hours_auto_approved(web):
    b = _create(web, "admin", "2026-12-15T09:00:00", "2026-12-15T20:00:00")
    web["s"].refresh(b)
    assert b.overtime_status == BookingOvertimeStatus.approved


def test_preview_shows_lunch_and_pending_overtime(web):
    r = web["client"]("producer").post("/planning/api/bookings/preview-billable", data={
        "assignments": json.dumps([{"resource_id": web["carlo"],
                                    "start_datetime": "2026-12-14T09:00:00",
                                    "end_datetime": "2026-12-14T20:00:00"}])})
    body = r.json()
    assert body["billable_hours"] == 8.0
    assert body["overtime_pending_hours"] == 2.0
    row = body["breakdown"][0]
    assert (row["gross_hours"], row["lunch_hours"], row["overtime_hours"]) == (11.0, 1.0, 2.0)


def test_other_tenant_default_policy_ignored(env):
    from app.models import Tenant
    db = env["db"]
    db.query(WorkingHoursPolicy).delete()
    db.add(Tenant(id=2, name="Altro", slug="t2", is_active=True)); db.flush()
    db.add(WorkingHoursPolicy(tenant_id=2, name="Altro", is_default=True,
                              morning_start=time(9, 0), morning_end=time(10, 0)))
    db.flush()
    # senza orario del proprio tenant: ore lorde, non l'orario dell'altro tenant
    assert _booking_billable_hours(_booking(env, at(MON, 9), at(MON, 18))) == 9.0


def test_very_long_interval_not_split_per_day(env):
    from app.services.cost_line_sync import human_assignment_split
    assert human_assignment_split(env["db"], env["carlo"], at(MON, 9),
                                  datetime(2126, 12, 14, 18)) is None
