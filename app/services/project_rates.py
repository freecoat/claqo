"""Costo dei collaboratori esterni concordato per singolo progetto (α.172.408).

Il costo orario di una prenotazione è, in ordine: tariffa del progetto,
snapshot sulla prenotazione, costo della scheda risorsa. Vale solo per i
collaboratori esterni: il costo dei dipendenti deriva dallo stipendio.

Una tariffa a corpo è un importo unico per il progetto: si ripartisce sulle
ore svolte, quindi il totale resta quello pattuito con più o meno ore.
"""
from __future__ import annotations

from typing import Optional

from sqlalchemy.orm import Session

from app.models import (
    Booking, BookingAssignment, BookingDeliverable, BookingExecutionStatus, BookingState, BookingStatus, Job, JobCostLine, JobDeliverable,
    ProjectResourceRate, Resource, ResourceCostType, ResourceType,
)


def is_external(resource: Optional[Resource]) -> bool:
    if resource is None or resource.cost_type == ResourceCostType.employee:
        return False
    return (resource.type == ResourceType.person_freelance
            or resource.cost_type in (ResourceCostType.freelance, ResourceCostType.external))


def _costed_hours(db: Session, project_id: int, resource_id: int) -> float:
    """Ore della risorsa che pesano sui costi del progetto, contate come fanno
    cost_line_sync (voci: svolte) e deliverable_cost_sync (consegne: svolte o in corso)."""
    total = 0.0
    for a, b in (db.query(BookingAssignment, Booking).join(Booking, Booking.id == BookingAssignment.booking_id)
                 .join(Job, Job.id == Booking.job_id)
                 .filter(Job.project_id == project_id, BookingAssignment.resource_id == resource_id,
                         Booking.status != BookingStatus.cancelled)):
        if not a.start_datetime or not a.end_datetime:
            continue
        places = int(bool(b.job_cost_line_id) and b.execution_status == BookingExecutionStatus.done)
        if b.state in (BookingState.done, BookingState.in_progress):
            places += int(db.query(BookingDeliverable.id).filter(
                BookingDeliverable.booking_id == b.id).first() is not None)
        total += places * max(0.0, (a.end_datetime - a.start_datetime).total_seconds() / 3600.0)
    return round(total, 4)


def sync_flat(db: Session, job_id: Optional[int]) -> None:
    """Se le ore svolte sono cambiate, ripartisce di nuovo gli importi a corpo
    del progetto su tutte le sue voci. Va chiamata prima di ogni ricalcolo; il
    ricalcolo delle altre voci la richiama, ma a ore invariate non fa nulla."""
    if not job_id:
        return
    rows = (db.query(ProjectResourceRate).join(Job, Job.project_id == ProjectResourceRate.project_id)
            .filter(Job.id == job_id, ProjectResourceRate.basis == "flat").all())
    for r in rows:
        hours = _costed_hours(db, r.project_id, r.resource_id)
        if abs(hours - (r.flat_hours or 0.0)) > 1e-4:
            r.flat_hours = hours
            recompute_project(db, r.project_id, r.resource_id)


def job_rates(db: Session, job_id: Optional[int]) -> dict[int, float]:
    """{resource_id: costo orario} concordati sul progetto del job."""
    if not job_id:
        return {}
    rows = (db.query(ProjectResourceRate).join(Job, Job.project_id == ProjectResourceRate.project_id)
            .filter(Job.id == job_id).all())
    return {r.resource_id: r.hourly for r in rows}


def resource_job_rates(db: Session, resource_id: int) -> dict[int, float]:
    """{job_id: costo orario} per una risorsa, solo dove c'è una tariffa di progetto."""
    out = {}
    for r in db.query(ProjectResourceRate).filter(ProjectResourceRate.resource_id == resource_id).all():
        for (jid,) in db.query(Job.id).filter(Job.project_id == r.project_id):
            out[jid] = r.hourly
    return out


def assignment_rate(a: BookingAssignment, rates: dict[int, float]) -> Optional[float]:
    """Costo orario di un'assegnazione; None se non configurato. Una tariffa di
    progetto a zero è valida (lavoro offerto)."""
    if a.resource_id in rates:
        return rates[a.resource_id]
    rate = getattr(a, "cost_rate_snap", None)
    if rate is None or rate <= 0:
        res = getattr(a, "resource", None)
        rate = res.internal_cost_hourly if res is not None else None
    return rate if rate and rate > 0 else None


def recompute_project(db: Session, project_id: int, resource_id: int) -> int:
    """Ricalcola voci e consegne del progetto su cui la risorsa ha lavorato."""
    from app.services.cost_line_sync import recompute_cost_line_actual
    from app.services.deliverable_cost_sync import recompute_deliverable_cost
    mine = (db.query(Booking.id).join(Job, Job.id == Booking.job_id)
            .join(BookingAssignment, BookingAssignment.booking_id == Booking.id)
            .filter(Job.project_id == project_id, BookingAssignment.resource_id == resource_id))
    lines = db.query(JobCostLine).filter(JobCostLine.id.in_(
        db.query(Booking.job_cost_line_id).filter(
            Booking.id.in_(mine), Booking.job_cost_line_id.isnot(None)))).all()
    for jcl in lines:
        recompute_cost_line_actual(db, jcl)
    dlvs = db.query(JobDeliverable).filter(JobDeliverable.id.in_(
        db.query(BookingDeliverable.job_deliverable_id).filter(
            BookingDeliverable.booking_id.in_(mine)))).all()
    for d in dlvs:
        recompute_deliverable_cost(db, d)
    return len(lines) + len(dlvs)
