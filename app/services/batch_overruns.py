"""Quanto di un lotto supera il preventivo (α.172.407).

Regola di Matteo del 25/12/2026: gli extra di un cost report (righe extra e
quantità oltre il quotato) si fatturano solo se approvati nel pacchetto che li
propone; altrimenti vale il costo in quotazione.
"""
from __future__ import annotations

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models import (
    AdvancePayment, AdvancePaymentAllocation, AdvancePaymentStatus, Invoice, JCLBilledSlice,
    JobCostLine, JobDeliverable, LossEntry,
)


def _closed_before(db: Session, line) -> float:
    """Quota della voce già chiusa prima di questa riga: fatturata, persa o
    coperta da acconti pagati. Il quotato si consuma una volta sola."""
    jid = line.job_cost_line_id
    billed = db.query(func.coalesce(func.sum(JCLBilledSlice.billed_amount), 0.0)).filter(
        JCLBilledSlice.job_cost_line_id == jid, JCLBilledSlice.voided_at.is_(None),
        func.coalesce(JCLBilledSlice.billing_batch_line_id, 0) < line.id).scalar()
    lost = db.query(func.coalesce(func.sum(LossEntry.amount), 0.0)).filter(
        LossEntry.job_cost_line_id == jid,
        func.coalesce(LossEntry.billing_batch_line_id, 0) < line.id).scalar()
    paid = 0.0
    for amount, inv_paid, total in (
            db.query(AdvancePaymentAllocation.amount, Invoice.amount_paid, Invoice.total)
            .join(AdvancePayment, AdvancePayment.id == AdvancePaymentAllocation.advance_payment_id)
            .join(Invoice, Invoice.id == AdvancePayment.invoice_id)
            .filter(AdvancePaymentAllocation.job_cost_line_id == jid,
                    AdvancePayment.status != AdvancePaymentStatus.cancelled)):
        if total and total > 0:
            paid += (amount or 0.0) * min(1.0, (inv_paid or 0.0) / total)
    return float(billed or 0.0) + float(lost or 0.0) + paid


def quoted_part(db: Session, line) -> float:
    """Parte di `total_proposed` coperta dal preventivo."""
    proposed = line.total_proposed or 0.0
    if line.is_extra:
        return 0.0
    if line.job_deliverable_id:
        quoted = db.query(JobDeliverable.total_quoted).filter(
            JobDeliverable.id == line.job_deliverable_id).execution_options(
            include_deleted=True).scalar() or 0.0
        return round(min(proposed, quoted), 2)
    quoted = db.query(JobCostLine.total_quoted).filter(
        JobCostLine.id == line.job_cost_line_id).scalar() or 0.0
    # scarti di un centesimo da arrotondamento: non sono sforamenti
    if proposed <= quoted + 0.02 and quoted > 0:
        before = _closed_before(db, line)
        if before + proposed <= quoted + 0.02:
            return round(proposed, 2)
        return round(max(0.0, min(proposed, quoted - before)), 2)
    return round(max(0.0, min(proposed, quoted - _closed_before(db, line))), 2)


def approved_beyond_quote(db: Session, batch) -> float:
    """Importo del lotto, al netto delle rettifiche, oltre il preventivo."""
    return round(sum(max(0.0, (ln.total_approved or 0.0) - quoted_part(db, ln))
                     for ln in batch.lines), 2)
