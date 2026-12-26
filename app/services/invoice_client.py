"""Intestatario delle fatture: il cliente del preventivo (α.172.406).

Decisione di Matteo del 25/12/2026: "le fatture le intestiamo come da
quotazione". Un progetto può avere preventivi intestati a clienti diversi (il
produttore, il distributore, una coproduzione): prima ogni fattura andava al
cliente del progetto.

Il cliente si ricava dai job delle righe: preventivo del job, poi il job, poi
il progetto. Una fattura ha un solo intestatario, quindi righe di clienti
diversi non stanno nello stesso lotto né nella stessa fattura.
"""
from __future__ import annotations

from typing import Iterable, Optional

from sqlalchemy import and_, func, or_
from sqlalchemy.orm import Session

from app.models import (
    BillingBatchLine, Client, Job, JobCostLine, JobDeliverable, Project, Quote,
)

_CLIENT_ID = func.coalesce(Quote.client_id, Job.client_id, Project.client_id)


def _jobs_with_client(db: Session, *cols):
    return (db.query(*cols).select_from(Job)
            .outerjoin(Quote, Quote.id == Job.quote_id)
            .outerjoin(Project, Project.id == Job.project_id)
            .execution_options(include_deleted=True))


def clients_of_jobs(db: Session, job_ids: Iterable[int]) -> dict[int, list[str]]:
    """{client_id: [codici dei job]} per i job dati."""
    ids = {i for i in job_ids if i}
    out: dict[int, list[str]] = {}
    if ids:
        for cid, code in (_jobs_with_client(db, _CLIENT_ID, Job.code)
                          .filter(Job.id.in_(ids)).order_by(Job.id)):
            if cid:
                out.setdefault(cid, []).append(code)
    return out


def _batch_job_ids(db: Session, batch_ids: Iterable[int]) -> list[int]:
    rows = (db.query(func.coalesce(JobCostLine.job_id, JobDeliverable.job_id))
            .select_from(BillingBatchLine)
            .outerjoin(JobCostLine, JobCostLine.id == BillingBatchLine.job_cost_line_id)
            .outerjoin(JobDeliverable, JobDeliverable.id == BillingBatchLine.job_deliverable_id)
            .filter(BillingBatchLine.batch_id.in_(list(batch_ids)))
            .execution_options(include_deleted=True).distinct())
    return [r[0] for r in rows if r[0]]


def batch_clients(db: Session, batches) -> dict[int, list[str]]:
    ids = [b.id for b in batches]
    return clients_of_jobs(db, _batch_job_ids(db, ids)) if ids else {}


def client_names(db: Session, client_ids: Iterable[int]) -> dict[int, str]:
    ids = list(client_ids)
    if not ids:
        return {}
    return dict(db.query(Client.id, Client.name).filter(Client.id.in_(ids)).all())


def describe(db: Session, clients: dict[int, list[str]]) -> str:
    names = client_names(db, clients)
    return "; ".join(f"{names.get(c, c)} ({', '.join(codes)})" for c, codes in clients.items())


def single_client_id(db: Session, clients: dict[int, list[str]],
                     fallback: Optional[int]) -> Optional[int]:
    """L'unico intestatario; `fallback` (cliente del progetto) se non ci sono
    righe collegate a un job. ValueError se i clienti sono più di uno."""
    if len(clients) > 1:
        raise ValueError(
            "Righe di preventivi intestati a clienti diversi: "
            f"{describe(db, clients)}. Serve una fattura per ciascun cliente."
        )
    return next(iter(clients), fallback)


def advance_client_id(db: Session, ap) -> Optional[int]:
    """Intestatario di un acconto: la sua fattura; se non è ancora emessa, il
    cliente dei preventivi a cui è allocato, poi il progetto. None se le
    allocazioni sono di clienti diversi."""
    if ap.invoice is not None:
        return ap.invoice.client_id
    if ap.client_id:
        return ap.client_id
    clients = clients_of_jobs(db, [a.job_cost_line.job_id for a in ap.allocations
                                   if a.job_cost_line])
    if len(clients) > 1:
        return None
    return next(iter(clients), ap.project.client_id if ap.project else None)


def batch_ids_for_client(db: Session, client_id: int):
    """Sottoquery: i lotti con righe intestate a `client_id`."""
    return (db.query(BillingBatchLine.batch_id)
            .outerjoin(JobCostLine, JobCostLine.id == BillingBatchLine.job_cost_line_id)
            .outerjoin(JobDeliverable, JobDeliverable.id == BillingBatchLine.job_deliverable_id)
            .join(Job, or_(Job.id == JobCostLine.job_id,
                           and_(JobCostLine.id.is_(None), Job.id == JobDeliverable.job_id)))
            .outerjoin(Quote, Quote.id == Job.quote_id)
            .outerjoin(Project, Project.id == Job.project_id)
            .filter(_CLIENT_ID == client_id)
            .execution_options(include_deleted=True))
