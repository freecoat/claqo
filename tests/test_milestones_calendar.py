"""α.172.345 — Milestone dei progetti nel calendario: marcatori per chi vede i
progetti, spostamento con permesso, altra azienda invisibile; strumenti AI
query_milestones / propose_milestone; PUT/DELETE progetti limitati all'azienda."""
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.models.models import (Base, Client, Project, ProjectMilestone, Role, Tenant, User, UserRole)
from app.services.auth import create_access_token

D = date(2026, 12, 10)


def _make(perms):
    e = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False},
                      poolclass=StaticPool, future=True)
    Base.metadata.create_all(e)
    S = sessionmaker(bind=e, expire_on_commit=False, autoflush=False)
    s = S()
    s.add_all([Tenant(id=1, name="T", slug="t", is_active=True), Tenant(id=2, name="U", slug="u", is_active=True)])
    s.flush()
    role = Role(tenant_id=1, code="custom", name="R", permissions=perms, is_system=False, is_active=True)
    s.add(role); s.flush()
    s.add(User(id=1, tenant_id=1, email="a@t.local", full_name="A", hashed_password="x",
               role=UserRole.manager, role_id=role.id, is_active=True))
    for tid, code in ((1, "DOVE"), (2, "SEGRETO")):
        c = Client(tenant_id=tid, name=f"C{tid}"); s.add(c); s.flush()
        p = Project(tenant_id=tid, code=code, title=code.title(), client_id=c.id); s.add(p); s.flush()
        s.add(ProjectMilestone(project_id=p.id, title=f"Consegna DCP {code}", target_date=D))
    s.commit()
    return e, S, s


@pytest.fixture
def mk(monkeypatch):
    import app.database as database
    import app.main as main_mod
    from app.database import get_db
    clients = []

    def factory(perms):
        e, S, s = _make(perms)
        monkeypatch.setattr(database, "engine", e)
        monkeypatch.setattr(database, "SessionLocal", S)
        main_mod.app.dependency_overrides[get_db] = lambda: s
        tok = create_access_token({"sub": "a@t.local", "tid": 1})
        c = TestClient(main_mod.app, headers={"Cookie": f"access_token={tok}"})
        c.__enter__(); clients.append(c)
        return c, s
    yield factory
    for c in clients:
        c.__exit__(None, None, None)
    main_mod.app.dependency_overrides.pop(get_db, None)


def _ms(c):
    r = c.get("/calendar/api/events", params={"start": "2026-12-01", "end": "2026-12-31"})
    assert r.status_code == 200, r.text
    return [m for m in r.json()["markers"] if m["kind"] == "milestone"]


def test_markers_and_move(mk):
    c, s = mk(["view_calendar", "view_projects", "edit_projects"])
    ms = _ms(c)
    assert [m["title"] for m in ms] == ["Consegna DCP DOVE"]          # altra azienda invisibile
    assert ms[0]["project_code"] == "DOVE" and ms[0]["editable"] is True
    r = c.put(f"/calendar/api/milestones/{ms[0]['milestone_id']}", data={"target_date": "2026-12-15"})
    assert r.status_code == 200, r.text
    assert _ms(c)[0]["date"] == "2026-12-15"
    other = s.query(ProjectMilestone).filter(ProjectMilestone.title == "Consegna DCP SEGRETO").one()
    assert c.put(f"/calendar/api/milestones/{other.id}", data={"target_date": "2026-12-15"}).status_code == 404
    # PUT/DELETE dei progetti: niente milestone di un'altra azienda
    assert c.put(f"/projects/api/{other.project_id}/milestones/{other.id}",
                 data={"title": "x"}).status_code == 404
    assert c.delete(f"/projects/api/{other.project_id}/milestones/{other.id}").status_code == 404


def test_permissions(mk):
    c, _ = mk(["view_calendar"])
    assert _ms(c) == []                                              # niente progetti → niente milestone
    c2, s2 = mk(["view_calendar", "view_projects"])
    ms = _ms(c2)
    assert ms and ms[0]["editable"] is False
    assert c2.put(f"/calendar/api/milestones/{ms[0]['milestone_id']}",
                  data={"target_date": "2026-12-15"}).status_code == 403


# ── strumenti AI ──

@pytest.fixture
def t1():
    from app.context import reset_tenant_id, set_tenant_id
    tok = set_tenant_id(1)
    yield
    reset_tenant_id(tok)


def test_ai_milestones(db, t1):
    from app.models import models as m
    from app.services import ai_milestones as am
    if not db.get(m.Tenant, 1):
        db.add(m.Tenant(id=1, name="T1", slug="t1", default_currency="EUR")); db.flush()
    c = m.Client(tenant_id=1, name="Wild"); db.add(c); db.flush()
    p = m.Project(tenant_id=1, code="MSPRJ", title="Milestone film", client_id=c.id); db.add(p); db.flush()
    today = date.today()
    db.add(m.ProjectMilestone(project_id=p.id, title="Vecchia review", target_date=today - timedelta(days=2)))
    db.commit()

    out = am.propose_milestone(db, {"op": "create", "project": "MSPRJ", "title": "Consegna DCP",
                                    "date": (today + timedelta(days=10)).isoformat()})
    assert out["ok"] and out["milestone_id"]
    again = am.propose_milestone(db, {"op": "create", "project_id": p.id, "title": "Consegna DCP",
                                      "date": (today + timedelta(days=10)).isoformat()})
    assert again["milestone_id"] == out["milestone_id"]               # niente doppioni
    late = am.query_milestones(db, {"project": "MSPRJ", "status": "late"})
    assert [x["title"] for x in late["milestones"]] == ["Vecchia review"]
    am.propose_milestone(db, {"op": "move", "project": "MSPRJ", "title": "consegna dcp",
                              "date": (today + timedelta(days=12)).isoformat()})
    am.propose_milestone(db, {"op": "complete", "milestone_id": out["milestone_id"]})
    done = am.query_milestones(db, {"project_id": p.id, "status": "done"})["milestones"]
    assert done[0]["date"] == (today + timedelta(days=12)).isoformat()
    with pytest.raises(ValueError):
        am.propose_milestone(db, {"op": "move", "milestone_id": out["milestone_id"]})   # manca la data
    with pytest.raises(ValueError):
        am.propose_milestone(db, {"op": "fly"})


def test_ai_registered():
    import app.services.ai_assistant as aa
    from app.services import ai_permissions as ap
    from app.services.ai_tools import to_anthropic_tools
    names = {t["name"] for t in to_anthropic_tools()}
    for n in ("query_milestones", "propose_milestone"):
        assert n in aa._ACTION_HANDLERS and n in names
    assert ap.required("propose_milestone") == ("view_projects", "edit_projects")
