"""Fase 4b (spec 2026-07-19) — coda ExtraBillingProposal: l'operatore
segnala (nota + eventuale voce di listino suggerita, MAI un prezzo),
finance prezza e applica (crea JobCostLine is_extra=True) o rifiuta con
motivo. Stati terminali (applied/rejected): nessun supersede, per
correggere si rifiuta e si ricrea (vedi spec design)."""
from __future__ import annotations

from typing import Optional

from sqlalchemy.orm import Session

from app.context import current_tenant_id
from app.services.clock import now_utc
from app.models.models import (
    ExtraBillingProposal, ExtraProposalStatus, Job, JobCostLine, JobDeliverable,
)


class ExtraBillingError(Exception):
    """Errore applicativo: job/deliverable non trovato, dati mancanti,
    proposta non piu' in stato 'proposed' (404/400 nel router)."""


def _get_job(db: Session, job_id: int) -> Job:
    job = db.query(Job).filter(
        Job.id == job_id, Job.tenant_id == current_tenant_id()
    ).first()
    if job is None:
        raise ExtraBillingError(f"Job #{job_id} non trovato")
    return job


def create_proposal(db: Session, user, *, job_id: int,
                    job_deliverable_id: Optional[int],
                    note: Optional[str],
                    suggested_price_item_id: Optional[int]) -> ExtraBillingProposal:
    """Crea una proposta extra. Almeno uno tra `note` e
    `suggested_price_item_id` deve essere valorizzato (una proposta senza
    nota ne' voce suggerita non comunica nulla a finance). NON committa."""
    tid = current_tenant_id()
    job = _get_job(db, job_id)

    note = (note or "").strip() or None
    if note is None and suggested_price_item_id is None:
        raise ExtraBillingError("La proposta deve avere una nota o una voce di listino suggerita")

    if job_deliverable_id is not None:
        jd = db.query(JobDeliverable).filter(
            JobDeliverable.id == job_deliverable_id,
            JobDeliverable.tenant_id == tid,
            JobDeliverable.deleted_at.is_(None),
        ).first()
        if jd is None:
            raise ExtraBillingError(f"Consegna #{job_deliverable_id} non trovata")

    proposal = ExtraBillingProposal(
        tenant_id=tid,
        job_id=job.id,
        job_deliverable_id=job_deliverable_id,
        proposed_by_user_id=user.id,
        note=note,
        suggested_price_item_id=suggested_price_item_id,
        status=ExtraProposalStatus.proposed,
    )
    db.add(proposal)
    db.flush()
    return proposal


def _get_proposal_for_review(db: Session, proposal_id: int) -> ExtraBillingProposal:
    p = db.query(ExtraBillingProposal).filter(
        ExtraBillingProposal.id == proposal_id,
        ExtraBillingProposal.tenant_id == current_tenant_id(),
        ExtraBillingProposal.status == ExtraProposalStatus.proposed,
    ).first()
    if p is None:
        raise ExtraBillingError(f"Proposta #{proposal_id} non trovata o gia' gestita")
    return p


def apply_proposal(db: Session, user, *, proposal_id: int,
                   quantity: float, unit: str, unit_price: float) -> JobCostLine:
    """Prezza e applica una proposta: crea una JobCostLine extra coerente
    con add_cost_line (jobs.py:354) e chiude la proposta. NON committa."""
    if quantity <= 0:
        raise ExtraBillingError("quantity deve essere > 0")

    p = _get_proposal_for_review(db, proposal_id)
    total = quantity * unit_price
    line = JobCostLine(
        job_id=p.job_id,
        description=(p.note or "Extra da proposta Media Library")[:255],
        quantity_quoted=0.0,
        quantity_actual=0.0,
        unit=unit,
        unit_price=unit_price,
        total_quoted=0.0,
        total_expected=total,
        is_billable=True,
        is_extra=True,
        quote_line_id=None,
    )
    db.add(line)
    db.flush()

    p.status = ExtraProposalStatus.applied
    p.applied_cost_line_id = line.id
    p.reviewed_by_user_id = user.id
    p.reviewed_at = now_utc()
    db.flush()
    return line


def reject_proposal(db: Session, user, *, proposal_id: int,
                    reason: str) -> ExtraBillingProposal:
    """Rifiuta una proposta con motivo obbligatorio. NON committa."""
    reason = (reason or "").strip()
    if not reason:
        raise ExtraBillingError("reason e' obbligatorio per il rifiuto")

    p = _get_proposal_for_review(db, proposal_id)
    p.status = ExtraProposalStatus.rejected
    p.reason = reason
    p.reviewed_by_user_id = user.id
    p.reviewed_at = now_utc()
    db.flush()
    return p


def list_proposals(db: Session, *, job_id: Optional[int] = None,
                   status: Optional[str] = None) -> list[ExtraBillingProposal]:
    """Coda per il Cost Report — tenant-scoped, ordinata created_at desc."""
    q = db.query(ExtraBillingProposal).filter(
        ExtraBillingProposal.tenant_id == current_tenant_id()
    )
    if job_id is not None:
        q = q.filter(ExtraBillingProposal.job_id == job_id)
    if status:
        try:
            status_enum = ExtraProposalStatus(status)
        except ValueError:
            raise ExtraBillingError(f"status non valido: {status}")
        q = q.filter(ExtraBillingProposal.status == status_enum)
    return q.order_by(ExtraBillingProposal.created_at.desc()).all()
