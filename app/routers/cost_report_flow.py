"""Cost report per progetto: fotografia e invio con una scelta per voce (α.172.410).

Per ogni voce si decide quanto fatturare e quanto segnare perso; il resto è
rimandato e torna nel prossimo cost report. Tutto in una sola transazione: se
nel frattempo un importo è cambiato non si invia niente (409).
"""
from __future__ import annotations

import json
import math
from typing import Optional

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from sqlalchemy.orm import Session

from app.context import current_tenant_id
from app.database import get_db
from app.models import (
    BillingBatch, BillingBatchLine, BillingBatchStatus, JCLBillingStatus, Job, JobCostLine, LossReason,
    Project, User, WriteOff,
)
from app.routers import billing as _billing
from app.routers import write_offs as _wo
from app.services import batch_events as _bev
from app.services import batch_line_billing as _blb
from app.services import cost_report_flow as _flow
from app.services import invoice_client as _icl
from app.services import processes as _proc
from app.services.billing_slice_guard import billed_locked_bulk
from app.services.clock import now_utc
from app.services.project_access import user_can_access_project
from app.services.rbac import has_permission

router = APIRouter(prefix="/projects/api", tags=["cost-report-flow"])

EPS = 0.01


def _open(request: Request, db: Session, project_id: int, read_only: bool = False) -> tuple[User, Project]:
    """Serve l'accesso al progetto. In sola lettura basta `view_invoices`:
    l'amministrazione fattura i cost report di tutti i progetti."""
    user = _billing._require_finance(request)
    p = db.query(Project).filter(Project.id == project_id, Project.tenant_id == current_tenant_id()).first()
    if p is None:
        raise HTTPException(404, "Progetto non trovato")
    if not user_can_access_project(user, project_id, db):
        if not has_permission(user, "view_invoices"):
            raise HTTPException(404, "Progetto non trovato")
        if not read_only:
            raise HTTPException(403, "Non hai accesso a questo progetto: puoi solo leggere il cost report")
    return user, p


@router.get("/{project_id}/cost-report")
async def project_cost_report(project_id: int, request: Request, job_id: Optional[int] = None,
                              db: Session = Depends(get_db)):
    user, project = _open(request, db, project_id, read_only=True)
    if job_id is not None and not db.query(Job.id).filter(
            Job.id == job_id, Job.project_id == project_id).first():
        raise HTTPException(404, "Preventivo non trovato in questo progetto")
    return _flow.overview(db, project, user, job_id)


def _parse(raw: str) -> dict[str, dict]:
    try:
        rows = json.loads(raw)
        out = {}
        for r in rows:
            vals = {k: round(float(r.get(k) or 0.0), 2) for k in ("bill", "lost", "expected")}
            if not all(math.isfinite(v) and v >= 0 for v in vals.values()):
                raise ValueError
            out[str(r["key"])] = vals
        if len(out) != len(rows):
            raise ValueError
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        raise HTTPException(400, "Scelte non valide: ricarica la pagina") from None
    return {k: v for k, v in out.items() if v["bill"] > 0 or v["lost"] > 0}


@router.post("/{project_id}/cost-report/send")
async def send_cost_report(project_id: int, request: Request, items: str = Form(...),
                           reason: Optional[str] = Form(None), notes: Optional[str] = Form(None),
                           db: Session = Depends(get_db)):
    """`items`: JSON `[{key, bill, lost, expected}]`, chiavi della fotografia.
    `expected` è l'importo che chi invia aveva davanti."""
    user, project = _open(request, db, project_id)
    _proc.require(db, user, "cost_report", "submit", project)
    choices = _parse(items)
    if not choices:
        raise HTTPException(400, "Scegli almeno una voce da fatturare o da segnare persa")
    reason = (reason or "").strip()
    if not reason and any(c["lost"] > 0 for c in choices.values()):
        raise HTTPException(400, "Indica il motivo degli importi persi")

    free = {it["key"]: it for it in _wo.open_items(db, project_id) if it["batch_line"] is None}
    for key, c in choices.items():
        it = free.get(key)
        if it is None or abs(it["amount"] - c["expected"]) > EPS:
            raise HTTPException(409, "Qualche importo è cambiato nel frattempo: ricarica e ricontrolla")
        total = round(c["bill"] + c["lost"], 2)
        if total > it["amount"] + EPS:
            raise HTTPException(400, f"{it['description']}: più di quanto resta da fatturare")
        if key[0] == "d" and abs(total - it["amount"]) > EPS:
            # una consegna si chiude in un colpo solo: il resto non tornerebbe più
            raise HTTPException(400, f"{it['description']}: di una consegna il resto si può solo segnare perso")

    billed = {k: c for k, c in choices.items() if c["bill"] > 0}
    clients = _icl.clients_of_jobs(db, [free[k]["job_id"] for k in billed]) if billed else {}
    if len(clients) > 1:
        raise HTTPException(400, "Le voci scelte sono di clienti diversi "
                                 f"({_icl.describe(db, clients)}): invia un cost report per ciascuno")

    batch = _new_batch(db, project, user, notes, [free[k]["row"] for k in billed]) if billed else None
    for key, c in billed.items():
        _add_line(db, batch, free[key], c, user, reason)
    if batch is not None:
        db.flush()
        _billing._recompute_batch_totals(batch)
    lost_only = {k: c["lost"] for k, c in choices.items() if c["bill"] <= 0}
    write_off = _write_off(db, project, user, reason, free, lost_only) if lost_only else None
    if batch is not None:
        _billing._announce_submitted(db, batch, user, project, notes)
    elif write_off is not None:
        _wo.notify_written_off(db, project, user, write_off)
    db.commit()
    return {"ok": True, "batch_id": batch.id if batch else None, "batch_code": batch.code if batch else None,
            "billed": round(sum(c["bill"] for c in choices.values()), 2),
            "lost": round(sum(c["lost"] for c in choices.values()), 2)}


def _new_batch(db: Session, project: Project, user: User, notes: Optional[str], rows: list) -> BillingBatch:
    """Lotto in bozza; il periodo copre tutte le voci scelte, nessuna resta fuori."""
    start, end, src = _billing._period_from_bookings(db, [r.id for r in rows if isinstance(r, JobCostLine)])
    d_start, d_end = _flow.candidates_period(rows)
    if d_start:
        fallback = src == "current_month_fallback"
        start = d_start if fallback else min(start, d_start)
        end = d_end if fallback else max(end, d_end)
    batch = BillingBatch(
        tenant_id=current_tenant_id(), code=_billing._next_batch_code(db, project=project),
        project_id=project.id, status=BillingBatchStatus.draft, period_start=start, period_end=end,
        notes=(notes or "").strip() or None, transmitted_by_user_id=user.id, transmitted_at=now_utc())
    db.add(batch)
    db.flush()
    return batch


def _add_line(db: Session, batch: BillingBatch, item: dict, choice: dict, user: User, reason: str) -> None:
    row, proposed = item["row"], round(choice["bill"] + choice["lost"], 2)
    beyond = item["amount"] - _flow.within_quote(db, row, item["amount"])
    if isinstance(row, JobCostLine):
        line = BillingBatchLine(
            batch_id=batch.id, job_cost_line_id=row.id, description=row.description,
            quantity=row.quantity_actual, unit=row.unit, unit_price=row.unit_price,
            total_proposed=proposed, total_approved=proposed, is_extra=row.is_extra)
        db.add(line)
        if row.billing_status == JCLBillingStatus.not_billed:
            row.billing_status = JCLBillingStatus.in_batch
            row.billing_batch_id = batch.id
    else:
        line = _blb.add_deliverable_line(db, batch, row)
    db.flush()
    if choice["lost"] > 0:
        only_beyond = choice["lost"] <= beyond + 0.02
        _billing._set_extras_lost(
            db, batch, line, choice["bill"], user, LossReason.extra_lost if only_beyond else LossReason.other,
            reason, _bev.EXTRA_LOST if only_beyond else _bev.LINE_EDITED,
            lost=choice["lost"], internal_cost=_wo._cost(row))


def _write_off(db: Session, project: Project, user: User, reason: str, free: dict,
               lost: dict[str, float]) -> WriteOff:
    billed = billed_locked_bulk(db, [free[k]["row"].id for k in lost if k[0] == "l"])
    codes = dict(db.query(Job.id, Job.code).filter(Job.project_id == project.id).all())
    saved = [_wo.lose_free_item(db, project.id, free[k], amount, user, reason, billed, codes)
             for k, amount in lost.items()]
    return _wo.save_write_off(db, project.id, user, reason, saved)
