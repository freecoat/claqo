"""α.172.343 — Riepilogo del mattino: contenuti, il mio lavoro, sezioni
filtrate per permesso, azienda."""
from datetime import date, datetime, timedelta

import pytest

from app.context import reset_tenant_id, set_tenant_id
from app.models import models as m
from app.services import ai_brief

DAY = date(2027, 3, 3)          # mercoledì


@pytest.fixture
def t1():
    tok = set_tenant_id(1)
    yield
    reset_tenant_id(tok)


def _tenant(db, tid):
    if not db.get(m.Tenant, tid):
        db.add(m.Tenant(id=tid, name=f"T{tid}", slug=f"t{tid}", default_currency="EUR")); db.flush()


def _book(db, j, r, d, h1, h2, label, tid=1):
    b = m.Booking(tenant_id=tid, job_id=j.id, start_datetime=datetime(d.year, d.month, d.day, h1),
                  end_datetime=datetime(d.year, d.month, d.day, h2), status=m.BookingStatus.tentative, notes=label)
    db.add(b); db.flush()
    db.add(m.BookingAssignment(booking_id=b.id, resource_id=r.id, start_datetime=b.start_datetime,
                               end_datetime=b.end_datetime)); db.flush()


def _setup(db, tid=1, user_id=None):
    _tenant(db, tid)
    c = m.Client(tenant_id=tid, name="Wildside"); db.add(c); db.flush()
    p = m.Project(tenant_id=tid, code=f"DOVE{tid}", title="Dove", client_id=c.id); db.add(p); db.flush()
    j = m.Job(tenant_id=tid, code=f"J{tid}", title="Post", client_id=c.id, project_id=p.id,
              status=m.JobStatus.active, budget_quoted=0.0, end_date=DAY + timedelta(days=4)); db.add(j); db.flush()
    r1 = m.Resource(tenant_id=tid, name=f"Marco{tid}", type="person_internal", is_active=True, user_id=user_id)
    r2 = m.Resource(tenant_id=tid, name=f"Giulia{tid}", type="person_internal", is_active=True)
    db.add_all([r1, r2]); db.flush()
    return p, j, r1, r2


def test_brief_contents(db, t1, monkeypatch):
    from app.services import rbac
    monkeypatch.setattr(rbac, "has_permission", lambda user, perm: True)
    admin = type("U", (), {"id": 999999})()
    p, j, r1, r2 = _setup(db, user_id=None)
    _book(db, j, r1, DAY, 10, 13, "COLOR")
    _book(db, j, r1, DAY, 12, 15, "CONFORM")            # conflitto con COLOR
    _book(db, j, r2, DAY + timedelta(days=1), 10, 18, "MIX")
    db.add(m.ResourceUnavailability(resource_id=r2.id, start_date=DAY, end_date=DAY,
                                    kind=m.UnavailabilityKind.sick, status=m.UnavailabilityStatus.approved))
    db.add(m.ProjectMilestone(project_id=p.id, title="Consegna DCP", target_date=DAY + timedelta(days=2)))
    db.add(m.ProjectMilestone(project_id=p.id, title="Vecchia", target_date=DAY - timedelta(days=1)))
    po, jo, ro, _ = _setup(db, tid=2)                    # altra azienda
    _book(db, jo, ro, DAY, 9, 18, "SEGRETO", tid=2)
    db.commit()

    with pytest.raises(ValueError):
        ai_brief.morning_brief(db, {"date": DAY.isoformat()})          # senza utente: niente
    out = ai_brief.morning_brief(db, {"date": DAY.isoformat()}, user=admin)
    assert out["weekday"] == "mercoledì" and out["next_working_day"] == "2027-03-04"
    assert out["planning_today"]["bookings"] == 2 and set(out["planning_today"]["by_resource"]) == {"Marco1"}
    assert len(out["conflicts"]["today"]) == 1 and out["conflicts"]["today"][0]["resource"] == "Marco1"
    assert out["planning_next_day"]["bookings"] == 1
    assert out["absences"][0]["resource"] == "Giulia1" and out["absences"][0]["today"] is True
    titles = {x["title"]: x["late"] for x in out["milestones_7d"]}
    assert titles == {"Vecchia": True, "Consegna DCP": False}
    assert out["jobs_ending_7d"][0]["code"] == "J1"
    assert "SEGRETO" not in str(out)


def test_brief_my_day_and_permissions(db, t1, monkeypatch):
    _tenant(db, 1)
    u = db.query(m.User).first()
    if u is None:
        u = type("U", (), {"id": 4242})()
    p, j, r1, r2 = _setup(db, user_id=u.id)
    _book(db, j, r1, DAY, 10, 13, "COLOR")
    db.commit()
    from app.services import rbac
    monkeypatch.setattr(rbac, "has_permission", lambda user, perm: perm == "view_planning")
    out = ai_brief.morning_brief(db, {"date": DAY.isoformat()}, user=u)
    assert out["my_day"][DAY.isoformat()][0]["what"] == "COLOR"
    assert "finance" not in out and "leave_to_approve" not in out and "kdm" not in out and "archive" not in out
    assert "finanza" in out["not_visible"]
    monkeypatch.setattr(rbac, "has_permission", lambda user, perm: False)
    out2 = ai_brief.morning_brief(db, {"date": DAY.isoformat()}, user=u)
    assert "planning_today" not in out2 and "my_day" in out2


def test_registered():
    import app.services.ai_assistant as aa
    from app.services import ai_permissions as ap
    from app.services.ai_tools import to_anthropic_tools
    assert "morning_brief" in aa._ACTION_HANDLERS
    assert "morning_brief" in {t["name"] for t in to_anthropic_tools()}
    assert ap.required("morning_brief") == ()
