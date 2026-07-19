"""Fase 4b — router finance.py: GET/POST /finance/api/extra-proposals*.
Pattern JWT-cookie reale + monkeypatch database.engine/SessionLocal,
identico a tests/test_media_api.py (auth_guard middleware globale risolve
l'utente dal cookie)."""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.models.models import (
    Base, Tenant, Client, Project, Job, User, UserRole,
    ExtraBillingProposal, ExtraProposalStatus,
)
from app.services.auth import create_access_token
import app.main as main_mod


@pytest.fixture
def client(monkeypatch):
    import app.database as database
    from app.database import get_db
    e = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False},
                      poolclass=StaticPool, future=True)
    Base.metadata.create_all(e)
    S = sessionmaker(bind=e, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(database, "engine", e)
    monkeypatch.setattr(database, "SessionLocal", S)
    s = S()
    s.add(Tenant(id=1, name="T", slug="t", is_active=True))
    s.add(User(id=1, tenant_id=1, email="admin@t.local", full_name="Admin",
               hashed_password="x", role=UserRole.admin, is_active=True))
    s.flush()
    client_ = Client(tenant_id=1, name="Cliente")
    s.add(client_)
    s.flush()
    project = Project(tenant_id=1, code="P1", title="Progetto", client_id=client_.id)
    s.add(project)
    s.flush()
    job = Job(tenant_id=1, code="J1", title="Job", project_id=project.id,
              client_id=client_.id)
    s.add(job)
    s.commit()
    main_mod.app.dependency_overrides[get_db] = lambda: s
    tok = create_access_token({"sub": "admin@t.local", "tid": 1})
    with TestClient(main_mod.app, headers={"Cookie": f"access_token={tok}"}) as c:
        yield c, s, job
    main_mod.app.dependency_overrides.pop(get_db, None)


def _viewer_client(s):
    viewer = User(id=2, tenant_id=1, email="viewer@t.local", full_name="Viewer",
                  hashed_password="x", role=UserRole.viewer, is_active=True)
    s.add(viewer)
    s.commit()
    tok = create_access_token({"sub": "viewer@t.local", "tid": 1})
    return TestClient(main_mod.app, headers={"Cookie": f"access_token={tok}"})


def _mk_proposal(s, job, status=ExtraProposalStatus.proposed):
    p = ExtraBillingProposal(tenant_id=1, job_id=job.id, proposed_by_user_id=1,
                             note="nota", status=status)
    s.add(p)
    s.commit()
    return p


def test_list_extra_proposals(client):
    c, s, job = client
    _mk_proposal(s, job)
    r = c.get("/finance/api/extra-proposals")
    assert r.status_code == 200
    assert len(r.json()) == 1


def test_apply_extra_proposal(client):
    c, s, job = client
    p = _mk_proposal(s, job)
    r = c.post(f"/finance/api/extra-proposals/{p.id}/apply", data={
        "quantity": "2", "unit": "pc", "unit_price": "100",
    })
    assert r.status_code == 200
    assert r.json()["total_expected"] == 200.0
    assert r.json()["is_extra"] is True


def test_apply_extra_proposal_already_applied_404(client):
    c, s, job = client
    p = _mk_proposal(s, job, status=ExtraProposalStatus.applied)
    r = c.post(f"/finance/api/extra-proposals/{p.id}/apply", data={
        "quantity": "1", "unit": "pc", "unit_price": "10",
    })
    assert r.status_code == 404


def test_reject_extra_proposal(client):
    c, s, job = client
    p = _mk_proposal(s, job)
    r = c.post(f"/finance/api/extra-proposals/{p.id}/reject", data={"reason": "no budget"})
    assert r.status_code == 200
    assert r.json()["status"] == "rejected"


def test_reject_extra_proposal_no_reason_400(client):
    c, s, job = client
    p = _mk_proposal(s, job)
    r = c.post(f"/finance/api/extra-proposals/{p.id}/reject", data={"reason": ""})
    assert r.status_code == 400


def test_apply_extra_proposal_denied_no_finance(client):
    c, s, job = client
    p = _mk_proposal(s, job)
    vc = _viewer_client(s)
    r = vc.post(f"/finance/api/extra-proposals/{p.id}/apply", data={
        "quantity": "1", "unit": "pc", "unit_price": "10",
    })
    assert r.status_code == 403
