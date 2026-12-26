"""Lavoro fatto e mai fatturato, segnato come perso (α.172.408).

Vale per un intero progetto, un'attività (job) o singole voci e consegne.
Riguarda il maturato non ancora fatturato: quello libero diventa perso subito,
quello in un lotto da validare viene azzerato nel lotto. Ogni operazione resta
registrata (WriteOff) con importi, costi, autore e motivo e si può annullare.
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from sqlalchemy.orm import Session

from app.context import current_tenant_id
from app.database import get_db
from app.models import (
    AdvancePayment, AdvancePaymentAllocation, AdvancePaymentStatus, BillingBatch, BillingBatchLine,
    BillingBatchStatus, DeliverableBillingStatus, Invoice, JCLBillingStatus, Job, JobCostLine,
    JobDeliverable, JobStatus, LossEntry, LossReason, Project, User, WriteOff,
)
from app.routers import billing as _billing
from app.services import batch_events as _bev
from app.services import batch_line_billing as _blb
from app.services import batch_overruns as _bov
from app.services.billing_slice_guard import billed_locked_bulk, closed_bulk
from app.services.clock import now_utc
from app.services.project_access import user_can_access_project
from app.services.rbac import current_user, has_permission

router = APIRouter(prefix="/projects/api", tags=["write-offs"])


def _guard(request: Request, db: Session, project_id: int) -> tuple[User, Project]:
    """Chi invia o chi valida il cost report del progetto."""
    _billing._perm_first(request, "validate_cost_report", "submit_cost_report")
    user = current_user(request)
    if not has_permission(user, "view_finance"):
        raise HTTPException(403, "Permesso richiesto: dati finanziari")
    p = db.query(Project).filter(Project.id == project_id, Project.tenant_id == current_tenant_id()).first()
    if p is None or not user_can_access_project(user, project_id, db):
        raise HTTPException(404, "Progetto non trovato")
    if not any(_billing._can(db, user, "cost_report", step, p) for step in ("validate", "submit")):
        raise HTTPException(403, "Lo può fare chi invia o chi valida il cost report")
    return user, p


def _advance_paid(db: Session, jcl_ids: list[int]) -> dict[int, float]:
    out: dict[int, float] = {}
    for jid, amount, paid, total in (
            db.query(AdvancePaymentAllocation.job_cost_line_id, AdvancePaymentAllocation.amount,
                     Invoice.amount_paid, Invoice.total)
            .join(AdvancePayment, AdvancePayment.id == AdvancePaymentAllocation.advance_payment_id)
            .join(Invoice, Invoice.id == AdvancePayment.invoice_id)
            .filter(AdvancePaymentAllocation.job_cost_line_id.in_(jcl_ids),
                    AdvancePayment.status != AdvancePaymentStatus.cancelled)):
        if total and total > 0:
            out[jid] = out.get(jid, 0.0) + (amount or 0.0) * min(1.0, (paid or 0.0) / total)
    return out


def _cost(row) -> float:
    return round((row.total_cost_accrued or 0.0) + (getattr(row, "total_cost_external", None) or 0.0), 2)


def open_items(db: Session, project_id: int) -> list[dict]:
    """Maturato non fatturato del progetto: voci e consegne libere o in un lotto aperto."""
    items = []
    lines = (db.query(JobCostLine).join(Job, Job.id == JobCostLine.job_id).filter(
        Job.project_id == project_id, Job.status != JobStatus.cancelled,
        JobCostLine.billing_status.in_([JCLBillingStatus.not_billed, JCLBillingStatus.billed,
                                        JCLBillingStatus.paid]),
        JobCostLine.total_accrued > 0, JobCostLine.is_billable == True,  # noqa: E712
        JobCostLine.id.notin_(_bov.open_batch_cost_lines(db))).all())
    ids = [ln.id for ln in lines]
    closed, paid = (closed_bulk(db, ids), _advance_paid(db, ids)) if ids else ({}, {})
    for ln in lines:
        amount = round((ln.total_accrued or 0.0) - closed.get(ln.id, 0.0) - paid.get(ln.id, 0.0), 2)
        if amount > 0.005:
            items.append(dict(key=f"l{ln.id}", row=ln, job_id=ln.job_id, description=ln.description,
                              amount=amount, batch_line=None))
    for jd in _blb.deliverable_candidates(db, project_id):
        items.append(dict(key=f"d{jd.id}", row=jd, job_id=jd.job_id, description=jd.name,
                          amount=_blb.deliverable_billable_now(jd), batch_line=None))
    for bl in (db.query(BillingBatchLine).join(BillingBatch, BillingBatch.id == BillingBatchLine.batch_id)
               .filter(BillingBatch.project_id == project_id, BillingBatch.status.in_(_bov.OPEN),
                       BillingBatchLine.total_approved > 0.005)):
        row = bl.job_cost_line or bl.job_deliverable
        if row is not None:
            items.append(dict(key=f"b{bl.id}", row=row, job_id=row.job_id, description=bl.description,
                              amount=round(bl.total_approved, 2), batch_line=bl))
    return items


def _record(it: dict, amount: float, codes: dict[int, str]) -> dict:
    return {"key": it["key"], "description": it["description"], "job": codes.get(it["job_id"]),
            "amount": amount, "internal_cost": _cost(it["row"])}


def lose_free_item(db: Session, project_id: int, it: dict, amount: float, user: User, note: str,
                   billed: dict[int, float], codes: dict[int, str]) -> dict:
    """Segna perso `amount` di una voce che non è in un lotto. Se ne resta una
    parte, la voce rimane da fatturare per il resto."""
    row = it["row"]
    is_line = isinstance(row, JobCostLine)
    loss = LossEntry(tenant_id=current_tenant_id(), project_id=project_id,
                     job_cost_line_id=row.id if is_line else None, amount=amount,
                     reason=LossReason.written_off,
                     notes=f"{it['description']}: {note}", created_by_user_id=user.id)
    db.add(loss)
    db.flush()
    if amount >= it["amount"] - 0.005:
        if not is_line:
            row.billing_status = DeliverableBillingStatus.lost
        elif billed.get(row.id, 0.0) <= 0.005:
            row.billing_status = JCLBillingStatus.lost
    return {**_record(it, amount, codes), "loss_id": loss.id}


def save_write_off(db: Session, project_id: int, user: User, note: str, saved: list[dict]) -> WriteOff:
    w = WriteOff(tenant_id=current_tenant_id(), project_id=project_id, note=note, items=saved,
                 total=round(sum(i["amount"] for i in saved), 2),
                 internal_cost=round(sum(i["internal_cost"] for i in saved), 2),
                 created_by_user_id=user.id)
    db.add(w)
    return w


def notify_written_off(db: Session, project: Project, user: User, w: WriteOff) -> None:
    from app.services import processes as _proc
    _proc.notify_step(db, "cost_report", "validate", project, kind="cost_report_written_off",
                      title=f"Lavoro segnato perso: {_billing._who(project)}",
                      body=f"−{w.total:.2f} € · {w.note}", link=f"/projects/{project.id}",
                      actor_user_id=user.id)


@router.get("/{project_id}/write-offs")
async def list_write_offs(project_id: int, request: Request, db: Session = Depends(get_db)):
    user, project = _guard(request, db, project_id)
    validates = _billing._can(db, user, "cost_report", "validate", project)
    jobs = {j.id: j for j in db.query(Job).filter(Job.project_id == project_id)}
    groups: dict[int, dict] = {}
    for it in open_items(db, project_id):
        j, bl = jobs[it["job_id"]], it["batch_line"]
        g = groups.setdefault(j.id, {"job_id": j.id, "code": j.code, "title": j.title, "items": []})
        g["items"].append({
            "key": it["key"], "description": it["description"], "amount": it["amount"],
            "internal_cost": _cost(it["row"]),
            "batch_code": bl.batch.code if bl else None,
            # già validato: prima va annullato il lotto
            "locked": bool(bl and bl.batch.status != BillingBatchStatus.draft)})
    names = {u.id: u.full_name or u.email for u in db.query(User).filter(User.tenant_id == current_tenant_id())}
    history = [{
        "id": w.id, "at": w.created_at.isoformat(), "user": names.get(w.created_by_user_id),
        "note": w.note, "total": w.total, "internal_cost": w.internal_cost,
        "items": [{"description": i["description"], "job": i["job"], "amount": i["amount"]} for i in w.items],
        "reverted_at": w.reverted_at.isoformat() if w.reverted_at else None,
        "reverted_by": names.get(w.reverted_by_user_id),
        "can_revert": not w.reverted_at and (validates or w.created_by_user_id == user.id),
    } for w in db.query(WriteOff).filter(WriteOff.project_id == project_id).order_by(WriteOff.id.desc())]
    return {"groups": sorted(groups.values(), key=lambda g: (g["code"] or "").casefold()), "history": history}


@router.post("/{project_id}/write-offs")
async def create_write_off(project_id: int, request: Request, items: str = Form(...),
                           note: str = Form(...), db: Session = Depends(get_db)):
    """`items`: chiavi separate da virgola, come restituite dalla lista."""
    user, project = _guard(request, db, project_id)
    note = note.strip()
    if not note:
        raise HTTPException(400, "Indica il motivo")
    wanted = {k.strip() for k in items.split(",") if k.strip()}
    chosen = [it for it in open_items(db, project_id) if it["key"] in wanted]
    if not chosen or len(chosen) != len(wanted):
        raise HTTPException(409, "Alcune voci non sono più da fatturare: ricarica l'elenco")
    locked = sorted({it["batch_line"].batch.code for it in chosen
                     if it["batch_line"] and it["batch_line"].batch.status != BillingBatchStatus.draft})
    if locked:
        raise HTTPException(400, f"Lotto già validato ({', '.join(locked)}): va prima annullato")
    billed = billed_locked_bulk(db, [it["row"].id for it in chosen if it["key"][0] == "l"])
    codes = dict(db.query(Job.id, Job.code).filter(Job.project_id == project_id).all())
    saved, batches = [], {}
    for it in chosen:
        bl, amount = it["batch_line"], it["amount"]
        if bl is None:
            saved.append(lose_free_item(db, project_id, it, amount, user, note, billed, codes))
            continue
        rec = _record(it, amount, codes)
        _billing._set_extras_lost(db, bl.batch, bl, 0.0, user, LossReason.written_off, note,
                                  _bev.LINE_LOST, lost=amount, internal_cost=rec["internal_cost"])
        batches[bl.batch_id] = bl.batch
        saved.append(rec)
    for b in batches.values():
        _billing._recompute_batch_totals(b)
    w = save_write_off(db, project_id, user, note, saved)
    notify_written_off(db, project, user, w)
    db.commit()
    return {"ok": True, "id": w.id, "total": w.total, "internal_cost": w.internal_cost,
            "batches_to_close": sorted(b.code for b in batches.values() if (b.total_approved or 0) <= 0.005)}


@router.post("/{project_id}/write-offs/{write_off_id}/revert")
async def revert_write_off(project_id: int, write_off_id: int, request: Request,
                           db: Session = Depends(get_db)):
    """Annulla: le voci tornano da fatturare (o all'importo che avevano nel lotto)."""
    user, project = _guard(request, db, project_id)
    w = db.query(WriteOff).filter(WriteOff.id == write_off_id, WriteOff.project_id == project_id).first()
    if w is None:
        raise HTTPException(404, "Operazione non trovata")
    # chi invia annulla solo le proprie: quelle altrui sono decisioni di chi valida
    if w.created_by_user_id != user.id and not _billing._can(db, user, "cost_report", "validate", project):
        raise HTTPException(403, "La annulla chi l'ha registrata o chi valida il cost report")
    if w.reverted_at:
        raise HTTPException(400, "Già annullata")
    batches = {}
    for i in w.items:
        kind, rid = i["key"][0], int(i["key"][1:])
        if kind == "b":
            bl = db.get(BillingBatchLine, rid)
            if bl is None or bl.batch.status in (BillingBatchStatus.cancelled, BillingBatchStatus.returned):
                continue  # lotto annullato: la voce è già tornata da fatturare
            if bl.batch.status != BillingBatchStatus.draft:
                raise HTTPException(400, f"Il lotto {bl.batch.code} è già stato chiuso: annulla prima il lotto")
            if (bl.total_approved or 0.0) > 0.005:
                continue  # già rettificata a mano
            _billing._set_extras_lost(db, bl.batch, bl, i["amount"], user, LossReason.other, w.note,
                                      _bev.LINE_EDITED)
            if bl.total_proposed - i["amount"] <= 0.005:
                db.flush()
                db.query(LossEntry).filter(LossEntry.billing_batch_line_id == bl.id).delete(
                    synchronize_session=False)
            batches[bl.batch_id] = bl.batch
            continue
        db.query(LossEntry).filter(LossEntry.id == i["loss_id"]).delete(synchronize_session=False)
        row = db.get(JobCostLine if kind == "l" else JobDeliverable, rid)
        if row is not None and row.billing_status.value == "lost":
            row.billing_status = type(row.billing_status).not_billed
    for b in batches.values():
        _billing._recompute_batch_totals(b)
    w.reverted_at, w.reverted_by_user_id = now_utc(), user.id
    db.commit()
    return {"ok": True}
