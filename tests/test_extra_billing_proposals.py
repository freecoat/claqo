"""Fase 4b — coda ExtraBillingProposal: create/list/apply/reject.
Service `extra_billing`."""
from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.models.models import (
    Base, Tenant, Client, Project, Job, User, UserRole,
    JobDeliverable, DeliverableStatus, DeliverableNature,
    PriceCategory, PriceItem, JobCostLine, ExtraBillingProposal, ExtraProposalStatus,
    JCLBillingStatus,
)
from app.services import extra_billing


def _session():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)()


@pytest.fixture
def ctx():
    db = _session()
    db.add(Tenant(id=1, name="Tenant 1", slug="t1"))
    db.add(Tenant(id=2, name="Tenant 2", slug="t2"))
    db.flush()

    operator = User(id=1, tenant_id=1, email="op@t.local", full_name="Operatore",
                    hashed_password="x", role=UserRole.staff, is_active=True)
    finance_user = User(id=2, tenant_id=1, email="fin@t.local", full_name="Finance",
                        hashed_password="x", role=UserRole.manager, is_active=True)
    db.add_all([operator, finance_user])

    client = Client(tenant_id=1, name="Cliente Uno")
    db.add(client)
    db.flush()
    project = Project(tenant_id=1, code="PRJ001", title="Progetto Uno", client_id=client.id)
    db.add(project)
    db.flush()
    job = Job(tenant_id=1, code="J001", title="Job Uno", project_id=project.id,
              client_id=client.id)
    job_other_tenant = Job(tenant_id=2, code="J999", title="Job tenant 2",
                           project_id=project.id, client_id=client.id)
    db.add_all([job, job_other_tenant])
    db.flush()
    jd = JobDeliverable(tenant_id=1, job_id=job.id, name="DCP 2K",
                        nature=DeliverableNature.digital, status=DeliverableStatus.planned)
    db.add(jd)
    db.flush()

    cat = PriceCategory(tenant_id=1, name="Video")
    db.add(cat)
    db.flush()
    price_item = PriceItem(tenant_id=1, category_id=cat.id, name="Upres 4K",
                           unit="pc", price_list=100.0)
    db.add(price_item)
    db.commit()

    return {"db": db, "operator": operator, "finance_user": finance_user,
            "job": job, "job_other_tenant": job_other_tenant,
            "deliverable": jd, "price_item": price_item}


def test_create_proposal_with_note_only(ctx):
    p = extra_billing.create_proposal(
        ctx["db"], ctx["operator"], job_id=ctx["job"].id,
        job_deliverable_id=ctx["deliverable"].id,
        note="Cliente ha chiesto un secondo master, non tracciato in planning",
        suggested_price_item_id=None,
    )
    assert p.status == ExtraProposalStatus.proposed
    assert p.tenant_id == 1
    assert p.proposed_by_user_id == ctx["operator"].id
    assert p.job_deliverable_id == ctx["deliverable"].id
    assert p.applied_cost_line_id is None
    assert p.reviewed_at is None


def test_create_proposal_with_suggested_item_only(ctx):
    p = extra_billing.create_proposal(
        ctx["db"], ctx["operator"], job_id=ctx["job"].id,
        job_deliverable_id=None, note=None,
        suggested_price_item_id=ctx["price_item"].id,
    )
    assert p.suggested_price_item_id == ctx["price_item"].id
    assert p.job_deliverable_id is None


def test_create_proposal_empty_raises(ctx):
    with pytest.raises(extra_billing.ExtraBillingError):
        extra_billing.create_proposal(
            ctx["db"], ctx["operator"], job_id=ctx["job"].id,
            job_deliverable_id=None, note=None, suggested_price_item_id=None,
        )


def test_create_proposal_job_not_found_raises(ctx):
    with pytest.raises(extra_billing.ExtraBillingError):
        extra_billing.create_proposal(
            ctx["db"], ctx["operator"], job_id=999999,
            job_deliverable_id=None, note="nota", suggested_price_item_id=None,
        )


def test_create_proposal_other_tenant_job_raises(ctx):
    with pytest.raises(extra_billing.ExtraBillingError):
        extra_billing.create_proposal(
            ctx["db"], ctx["operator"], job_id=ctx["job_other_tenant"].id,
            job_deliverable_id=None, note="nota", suggested_price_item_id=None,
        )


def _proposed(ctx, **kw):
    defaults = dict(job_id=ctx["job"].id, job_deliverable_id=ctx["deliverable"].id,
                    note="nota extra", suggested_price_item_id=None)
    defaults.update(kw)
    return extra_billing.create_proposal(ctx["db"], ctx["operator"], **defaults)


def test_apply_proposal_creates_cost_line(ctx):
    p = _proposed(ctx)
    ctx["db"].commit()

    jcl = extra_billing.apply_proposal(
        ctx["db"], ctx["finance_user"], proposal_id=p.id,
        quantity=2.0, unit="pc", unit_price=150.0,
    )
    ctx["db"].commit()

    assert jcl.job_id == ctx["job"].id
    assert jcl.is_extra is True
    assert jcl.quote_line_id is None
    assert jcl.quantity_quoted == 0.0
    assert jcl.quantity_actual == 0.0
    assert jcl.unit == "pc"
    assert jcl.unit_price == 150.0
    assert jcl.total_quoted == 0.0
    assert jcl.total_expected == 300.0
    assert jcl.billing_status == JCLBillingStatus.not_billed

    ctx["db"].refresh(p)
    assert p.status == ExtraProposalStatus.applied
    assert p.applied_cost_line_id == jcl.id
    assert p.reviewed_by_user_id == ctx["finance_user"].id
    assert p.reviewed_at is not None


def test_apply_proposal_not_found_raises(ctx):
    with pytest.raises(extra_billing.ExtraBillingError):
        extra_billing.apply_proposal(ctx["db"], ctx["finance_user"], proposal_id=999999,
                                     quantity=1.0, unit="pc", unit_price=10.0)


def test_apply_proposal_already_applied_raises(ctx):
    p = _proposed(ctx)
    ctx["db"].commit()
    extra_billing.apply_proposal(ctx["db"], ctx["finance_user"], proposal_id=p.id,
                                 quantity=1.0, unit="pc", unit_price=10.0)
    ctx["db"].commit()
    with pytest.raises(extra_billing.ExtraBillingError):
        extra_billing.apply_proposal(ctx["db"], ctx["finance_user"], proposal_id=p.id,
                                     quantity=1.0, unit="pc", unit_price=10.0)


def test_apply_proposal_invalid_quantity_raises(ctx):
    p = _proposed(ctx)
    ctx["db"].commit()
    with pytest.raises(extra_billing.ExtraBillingError):
        extra_billing.apply_proposal(ctx["db"], ctx["finance_user"], proposal_id=p.id,
                                     quantity=0.0, unit="pc", unit_price=10.0)


def test_reject_proposal_sets_terminal_state(ctx):
    p = _proposed(ctx)
    ctx["db"].commit()

    rejected = extra_billing.reject_proposal(
        ctx["db"], ctx["finance_user"], proposal_id=p.id,
        reason="Voce gia' inclusa nel preventivo originale",
    )
    ctx["db"].commit()

    assert rejected.status == ExtraProposalStatus.rejected
    assert rejected.reason == "Voce gia' inclusa nel preventivo originale"
    assert rejected.reviewed_by_user_id == ctx["finance_user"].id
    assert rejected.reviewed_at is not None
    assert rejected.applied_cost_line_id is None


def test_reject_proposal_empty_reason_raises(ctx):
    p = _proposed(ctx)
    ctx["db"].commit()
    with pytest.raises(extra_billing.ExtraBillingError):
        extra_billing.reject_proposal(ctx["db"], ctx["finance_user"],
                                      proposal_id=p.id, reason="  ")


def test_reject_proposal_already_rejected_raises(ctx):
    p = _proposed(ctx)
    ctx["db"].commit()
    extra_billing.reject_proposal(ctx["db"], ctx["finance_user"],
                                  proposal_id=p.id, reason="motivo")
    ctx["db"].commit()
    with pytest.raises(extra_billing.ExtraBillingError):
        extra_billing.reject_proposal(ctx["db"], ctx["finance_user"],
                                      proposal_id=p.id, reason="motivo 2")


def test_list_proposals_scoped_and_filterable(ctx):
    p1 = _proposed(ctx, note="Prima")
    p2 = _proposed(ctx, note="Seconda")
    ctx["db"].commit()
    extra_billing.reject_proposal(ctx["db"], ctx["finance_user"],
                                  proposal_id=p2.id, reason="no")
    ctx["db"].commit()

    all_ = extra_billing.list_proposals(ctx["db"])
    assert len(all_) == 2
    assert all_[0].id == p2.id  # created_at desc

    only_proposed = extra_billing.list_proposals(ctx["db"], status="proposed")
    assert [p.id for p in only_proposed] == [p1.id]

    by_job = extra_billing.list_proposals(ctx["db"], job_id=ctx["job"].id)
    assert len(by_job) == 2
