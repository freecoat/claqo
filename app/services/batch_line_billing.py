"""Righe del lotto di fatturazione: riga job o consegna (α.172.380, fase 3c).

Fino all'α.172.379 una BillingBatchLine era sempre una JobCostLine: le
consegne (JobDeliverable: DCP, master, materiali…) avevano maturato e stato
di fatturazione propri ma non entravano mai in un lotto, quindi non finivano
in fattura (problema F2 del test end-to-end).

Ora una riga del lotto punta a una riga job OPPURE a una consegna. Questo
modulo raccoglie le transizioni di stato per i due tipi, usate da tutti i
punti del ciclo del lotto (trasmissione, emissione, composizione, chiusura,
rinvio, annullo, storno), e la scelta delle consegne da trasmettere.

Una consegna entra nel lotto del periodo in cui è stata consegnata
(`delivered_date`) o, se manca, confermata (`confirmed_at`) — decisione di
Matteo del 19/12: "entra nel lotto nel periodo relativo alla
approvazione/lavorazione".
"""
from __future__ import annotations

from datetime import date
from typing import Iterable, Optional

from sqlalchemy.orm import Session

from app.context import current_tenant_id
from app.models import (
    BillingBatchLine, DeliverableBillingStatus, Job, JobDeliverable, JobStatus,
)


# ── consegne candidate ───────────────────────────────────────

def deliverable_work_date(jd: JobDeliverable) -> Optional[date]:
    """Data che decide il periodo di fatturazione della consegna."""
    if jd.delivered_date:
        return jd.delivered_date
    if jd.confirmed_at:
        return jd.confirmed_at.date()
    return None


def deliverable_billable_now(jd: JobDeliverable) -> float:
    return round((jd.total_accrued or 0.0) - (jd.billed_amount or 0.0), 2)


def deliverable_candidates(db: Session, project_id: int, *,
                           ids: Optional[Iterable[int]] = None) -> list[JobDeliverable]:
    """Consegne del progetto con maturato ancora da fatturare (non in un
    lotto, non fatturate, non perse). `ids` restringe a una selezione."""
    from app.services.extras_quote import reserved_deliverables
    q = (
        db.query(JobDeliverable).join(Job, Job.id == JobDeliverable.job_id)
        .filter(
            Job.project_id == project_id,
            Job.status != JobStatus.cancelled,
            JobDeliverable.tenant_id == current_tenant_id(),
            JobDeliverable.deleted_at.is_(None),
            JobDeliverable.billing_status == DeliverableBillingStatus.not_billed,
            JobDeliverable.total_accrued > 0,
            # α.172.415 — già in una quotazione a consuntivo in attesa di risposta
            JobDeliverable.id.notin_(reserved_deliverables(db)),
        )
    )
    if ids is not None:
        ids = list(ids)
        if not ids:
            return []
        q = q.filter(JobDeliverable.id.in_(ids))
    return [jd for jd in q.all() if deliverable_billable_now(jd) > 0.005]


def in_period(jd: JobDeliverable, start: date, end: date) -> bool:
    d = deliverable_work_date(jd)
    return d is None or (start <= d <= end)


def deliverable_period(jds: Iterable[JobDeliverable]) -> tuple[Optional[date], Optional[date]]:
    dates = [d for d in (deliverable_work_date(jd) for jd in jds) if d]
    return (min(dates), max(dates)) if dates else (None, None)


def add_deliverable_line(db: Session, batch, jd: JobDeliverable) -> BillingBatchLine:
    amount = deliverable_billable_now(jd)
    qty = jd.quantity_delivered or 0.0
    line = BillingBatchLine(
        batch_id=batch.id,
        job_deliverable_id=jd.id,
        description=jd.name,
        quantity=qty,
        unit=jd.unit or "pc",
        unit_price=jd.unit_price or 0.0,
        total_proposed=amount,
        total_approved=amount,
        is_extra=False,
    )
    db.add(line)
    jd.billing_status = DeliverableBillingStatus.in_batch
    jd.billing_batch_id = batch.id
    return line


def open_deliverables_count(db: Session, project_id: int) -> int:
    """Consegne con maturato non ancora fatturate o in un lotto aperto:
    bloccano la fattura di chiusura come le righe job."""
    return (
        db.query(JobDeliverable).join(Job, Job.id == JobDeliverable.job_id)
        .filter(
            Job.project_id == project_id,
            Job.status != JobStatus.cancelled,
            JobDeliverable.deleted_at.is_(None),
            JobDeliverable.billing_status.in_([
                DeliverableBillingStatus.not_billed, DeliverableBillingStatus.in_batch,
            ]),
            JobDeliverable.total_accrued > 0,
        )
        .count()
    )


# ── transizioni per riga di lotto ────────────────────────────

def _jd(db: Session, bl) -> Optional[JobDeliverable]:
    if not getattr(bl, "job_deliverable_id", None):
        return None
    return db.query(JobDeliverable).filter(JobDeliverable.id == bl.job_deliverable_id).first()


def is_deliverable_line(bl) -> bool:
    return bool(getattr(bl, "job_deliverable_id", None)) and not getattr(bl, "job_cost_line_id", None)


def deliverable_billed(db: Session, bl) -> None:
    """Riga consegna fatturata: la consegna passa a billed."""
    jd = _jd(db, bl)
    if jd:
        jd.billing_status = DeliverableBillingStatus.billed
        jd.billed_amount = round((jd.billed_amount or 0.0) + (bl.total_approved or 0.0), 2)


def deliverable_lost(db: Session, bl) -> None:
    """Riga consegna azzerata dal manager: la consegna è persa."""
    jd = _jd(db, bl)
    if jd:
        jd.billing_status = DeliverableBillingStatus.lost


def deliverable_released(db: Session, bl) -> None:
    """Riga consegna tolta dal lotto (rinvio, annullo del lotto): torna da fatturare."""
    jd = _jd(db, bl)
    if jd and jd.billing_status in (DeliverableBillingStatus.in_batch, DeliverableBillingStatus.lost):
        jd.billing_status = DeliverableBillingStatus.not_billed
        jd.billing_batch_id = None


def deliverable_storno(db: Session, bl) -> None:
    """Fattura stornata: il lotto torna approvato con le sue righe, quindi
    la consegna torna nel lotto (in_batch) e l'importo fatturato scende."""
    jd = _jd(db, bl)
    if jd and jd.billing_status in (DeliverableBillingStatus.billed, DeliverableBillingStatus.paid):
        jd.billed_amount = max(0.0, round((jd.billed_amount or 0.0) - (bl.total_approved or 0.0), 2))
        jd.billing_status = DeliverableBillingStatus.in_batch
        jd.billing_batch_id = bl.batch_id
