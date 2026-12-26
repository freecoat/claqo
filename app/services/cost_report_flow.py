"""Cost report leggibile: a che punto è il progetto e cosa va deciso (α.172.410).

`overview` dà una sola fotografia (preventivo, fatto, dove sono i soldi, a chi
tocca) e le voci ancora da inviare, divise tra oltre il preventivo, pronte e
ancora in corso. Le regole di calcolo sono quelle dei lotti (batch_overruns,
billing_slice_guard): qui si raccolgono soltanto.
"""
from __future__ import annotations

from types import SimpleNamespace
from typing import Optional

from sqlalchemy import func
from sqlalchemy.orm import Session, joinedload

from app.context import current_tenant_id
from app.models import (
    BillingBatch, BillingBatchLine, BillingBatchStatus, DeliverableBillingStatus, Job, JobCostLine,
    JobDeliverable, JobStatus, LossEntry, Project,
)
from app.services import batch_line_billing as _blb
from app.services import batch_overruns as _bov
from app.services import extras_quote as _xq
from app.services import processes as _proc
from app.services.billing_slice_guard import billed_locked_bulk, closed_bulk
from app.services.clock import now_utc

# Sotto questa quota del preventivo la voce è considerata ancora in corso.
IN_PROGRESS_BELOW = 0.95


def within_quote(db: Session, row, amount: float) -> float:
    """Parte di `amount` coperta dal preventivo, per una voce non ancora in un lotto."""
    is_line = isinstance(row, JobCostLine)
    return _bov.quoted_part(db, SimpleNamespace(
        id=0, batch=None, total_proposed=amount, is_extra=is_line and row.is_extra,
        job_cost_line_id=row.id if is_line else None, job_deliverable_id=None if is_line else row.id))


def _row(db: Session, item: dict, jobs: dict) -> dict:
    row, amount = item["row"], item["amount"]
    is_line = isinstance(row, JobCostLine)
    quoted = 0.0 if (is_line and row.is_extra) else round(row.total_quoted or 0.0, 2)
    done = round(row.total_accrued or 0.0, 2)
    within = within_quote(db, row, amount)
    beyond = round(amount - within, 2)
    if beyond > 0.02:
        kind = "over"
    elif is_line and quoted > 0 and done < quoted * IN_PROGRESS_BELOW:
        kind = "open"
    else:
        kind = "ready"
    job = jobs[item["job_id"]]
    return {
        "key": item["key"], "type": "line" if is_line else "deliverable", "kind": kind,
        "job_id": job.id, "job_code": job.code, "description": item["description"],
        "is_extra": bool(is_line and row.is_extra),
        "quoted": quoted, "done": done, "amount": amount, "within": within, "beyond": max(0.0, beyond),
        "unit": row.unit or "", "quantity_quoted": (row.quantity_quoted if is_line else row.quantity_planned) or 0.0,
        "quantity_done": (row.quantity_actual if is_line else row.quantity_delivered) or 0.0,
    }


def _lost(db: Session, line_ids: list[int], deliverables: list[JobDeliverable]) -> float:
    total = float(db.query(func.coalesce(func.sum(LossEntry.amount), 0.0)).filter(
        LossEntry.job_cost_line_id.in_(line_ids)).scalar() or 0.0) if line_ids else 0.0
    if deliverables:
        in_batch = dict(db.query(BillingBatchLine.job_deliverable_id, func.sum(LossEntry.amount))
                        .join(LossEntry, LossEntry.billing_batch_line_id == BillingBatchLine.id)
                        .filter(BillingBatchLine.job_deliverable_id.in_([d.id for d in deliverables]))
                        .group_by(BillingBatchLine.job_deliverable_id).all())
        for d in deliverables:
            whole = ((d.total_accrued or 0.0) - (d.billed_amount or 0.0)
                     if d.billing_status == DeliverableBillingStatus.lost else 0.0)
            total += max(whole, float(in_batch.get(d.id) or 0.0))
    return round(total, 2)


def _people(db: Session, step: tuple[str, str], project: Project) -> list[str]:
    return sorted({u.full_name or u.email for u in _proc.executors(db, *step, project)}, key=str.casefold)


def overview(db: Session, project: Project, user, job_id: Optional[int] = None) -> dict:
    from app.routers.write_offs import _advance_paid, open_items
    all_jobs = (db.query(Job).options(joinedload(Job.client)).filter(
        Job.project_id == project.id, Job.tenant_id == current_tenant_id(),
        Job.status != JobStatus.cancelled).order_by(Job.code).all())
    jobs = {j.id: j for j in all_jobs if job_id in (None, j.id)}
    lines = db.query(JobCostLine).filter(JobCostLine.job_id.in_(jobs), JobCostLine.is_billable.is_(True)).all()
    dlvs = db.query(JobDeliverable).filter(JobDeliverable.job_id.in_(jobs), JobDeliverable.deleted_at.is_(None)).all()
    line_ids = [ln.id for ln in lines]

    free = [it for it in open_items(db, project.id) if it["job_id"] in jobs and it["batch_line"] is None]
    rows = [_row(db, it, jobs) for it in free]
    rows.sort(key=lambda r: (-r["beyond"], (r["job_code"] or "").casefold(), (r["description"] or "").casefold()))

    batches = (db.query(BillingBatch).options(joinedload(BillingBatch.lines)).filter(
        BillingBatch.project_id == project.id).order_by(BillingBatch.id.desc()).all())
    waiting = {BillingBatchStatus.draft: 0.0, BillingBatchStatus.approved: 0.0}
    in_open: dict[int, float] = {}
    shown = []
    for b in batches:
        mine = [ln for ln in b.lines if (ln.job_cost_line or ln.job_deliverable) is not None
                and (ln.job_cost_line or ln.job_deliverable).job_id in jobs]
        if b.status in waiting:
            waiting[b.status] += sum(ln.total_approved or 0.0 for ln in mine)
            for ln in mine:
                if ln.job_cost_line_id:
                    in_open[ln.job_cost_line_id] = in_open.get(ln.job_cost_line_id, 0.0) + (ln.total_approved or 0.0)
        if mine or b.status in (BillingBatchStatus.returned, BillingBatchStatus.cancelled):
            shown.append({
                "id": b.id, "code": b.code, "status": b.status.value, "total": round(b.total_approved or 0.0, 2),
                "lost": round(b.total_lost or 0.0, 2), "returned_note": b.returned_note,
                "period_start": b.period_start.isoformat() if b.period_start else None,
                "period_end": b.period_end.isoformat() if b.period_end else None,
                "can_withdraw": b.status == BillingBatchStatus.draft and b.transmitted_by_user_id == user.id
                or (b.status in waiting and _proc.can_execute(db, user, "cost_report", "validate", project)),
            })

    # resto lasciato indietro con «rimanda»: si invia quando il lotto aperto è fatturato
    closed = closed_bulk(db, list(in_open))
    paid_open = _advance_paid(db, list(in_open)) if in_open else {}
    left = sum(max(0.0, (ln.total_accrued or 0.0) - closed.get(ln.id, 0.0) - paid_open.get(ln.id, 0.0)
                   - in_open[ln.id]) for ln in lines if ln.id in in_open)
    left = round(left, 2) if left > 0.02 else 0.0

    quoted = sum(ln.total_quoted or 0.0 for ln in lines if not ln.is_extra) + sum(d.total_quoted or 0.0 for d in dlvs)
    done = sum(r.total_accrued or 0.0 for r in (*lines, *dlvs))
    beyond = sum(max(0.0, (r.total_accrued or 0.0) - (0.0 if getattr(r, "is_extra", False) else (r.total_quoted or 0.0)))
                 for r in (*lines, *dlvs))
    advances = _advance_paid(db, line_ids) if line_ids else {}
    held = round(sum(_xq.reserved(db, line_ids).values()) + sum(
        d.total_accrued or 0.0 for d in dlvs if d.id in {i for (i,) in _xq.reserved_deliverables(db)}), 2)

    submitted = [b for b in batches if b.status == BillingBatchStatus.draft and b.transmitted_at]
    days = (now_utc() - min(b.transmitted_at for b in submitted)).days if submitted else None
    can = {s: _proc.can_execute(db, user, p, s, project)
           for p, s in (("cost_report", "submit"), ("cost_report", "validate"), ("invoice", "emit"))}
    to_send = round(sum(r["amount"] for r in rows), 2)
    steps = [
        {"step": "submit", "amount": to_send, "mine": can["submit"], "days": None,
         "people": _people(db, ("cost_report", "submit"), project)},
        {"step": "validate", "amount": round(waiting[BillingBatchStatus.draft], 2), "mine": can["validate"],
         "days": days, "people": _people(db, ("cost_report", "validate"), project)},
        {"step": "invoice", "amount": round(waiting[BillingBatchStatus.approved], 2), "mine": can["emit"],
         "days": None, "people": _people(db, ("invoice", "emit"), project)},
    ]
    return {
        "project": {"id": project.id, "code": project.code, "title": project.title},
        "job_id": job_id,
        "jobs": [{"id": j.id, "code": j.code, "title": j.title, "client_id": j.client_id,
                  "client": j.client.name if j.client else None} for j in all_jobs],
        "clients": sorted({j.client.name for j in jobs.values() if j.client}, key=str.casefold),
        "mixed_clients": len({j.client_id for j in jobs.values()}) > 1,
        "totals": {"quoted": round(quoted, 2), "done": round(done, 2), "beyond": round(beyond, 2)},
        "money": {
            "billed": round(sum(billed_locked_bulk(db, line_ids).values()) + sum(d.billed_amount or 0.0 for d in dlvs), 2),
            "advance": round(sum(advances.values()), 2),
            "to_invoice": steps[2]["amount"], "to_validate": steps[1]["amount"],
            "in_quote": held, "to_send": round(to_send + left, 2), "lost": _lost(db, line_ids, dlvs),
        },
        "left_in_open_batch": left,
        "steps": steps, "can_send": can["submit"], "lines": rows, "batches": shown,
    }


def candidates_period(rows: list) -> tuple:
    """Date delle voci scelte, per allargare il periodo del lotto."""
    days = [d for d in ((_blb.deliverable_work_date(r) if isinstance(r, JobDeliverable) else r.work_date)
                        for r in rows) if d]
    return (min(days), max(days)) if days else (None, None)
