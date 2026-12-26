"""Quanto di un lotto supera il preventivo (α.172.407).

Regola di Matteo del 25/12/2026: gli extra di un cost report (righe extra e
quantità oltre il quotato) si fatturano solo se approvati nel pacchetto che li
propone; altrimenti vale il costo in quotazione.
"""
from __future__ import annotations

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.models import (
    AdvancePayment, AdvancePaymentAllocation, AdvancePaymentStatus, BillingBatch,
    BillingBatchLine, BillingBatchStatus, Invoice, JCLBilledSlice, JobCostLine, JobDeliverable,
    LossEntry, QuoteLine, QuoteStatus,
)
from app.services.quote_pricing import effective_line_total

OPEN = (BillingBatchStatus.draft, BillingBatchStatus.approved)


def open_batch_cost_lines(db: Session):
    """Sottoquery: voci già in un lotto non ancora fatturato. Non si trasmettono
    una seconda volta, altrimenti lo stesso maturato sta in due lotti."""
    return (db.query(BillingBatchLine.job_cost_line_id)
            .join(BillingBatch, BillingBatch.id == BillingBatchLine.batch_id)
            .filter(BillingBatch.status.in_(OPEN), BillingBatchLine.job_cost_line_id.isnot(None)))


def _quote_total(db: Session, quote_line_id) -> float:
    """Totale della riga di preventivo: è bloccata dall'approvazione, mentre il
    quotato copiato su voci e consegne si può modificare. Senza preventivo, o
    con una quotazione a consuntivo non ancora promossa, il quotato è zero."""
    line = db.get(QuoteLine, quote_line_id) if quote_line_id else None
    q = line.quote if line is not None else None
    if q is None or q.is_phantom or q.status != QuoteStatus.approved:
        return 0.0
    return effective_line_total(line)


def _closed_before(db: Session, line) -> float:
    """Quota della voce già chiusa altrove: fatturata, persa, in un altro lotto
    aperto o coperta da acconti pagati. Il quotato si consuma una volta sola."""
    jid = line.job_cost_line_id
    slices = db.query(func.coalesce(func.sum(JCLBilledSlice.billed_amount), 0.0)).filter(
        JCLBilledSlice.job_cost_line_id == jid, JCLBilledSlice.voided_at.is_(None))
    losses = db.query(func.coalesce(func.sum(LossEntry.amount), 0.0)).filter(
        LossEntry.job_cost_line_id == jid,
        or_(LossEntry.billing_batch_line_id.is_(None), LossEntry.billing_batch_line_id != line.id))
    waiting = 0.0
    if line.batch is not None and line.batch.status in (
            BillingBatchStatus.invoiced, BillingBatchStatus.billed_outside):
        # lotto già fatturato, solo per mostrarlo: conta quello che c'era prima
        own = db.query(func.min(JCLBilledSlice.id)).filter(
            JCLBilledSlice.billing_batch_line_id == line.id).scalar()
        if own:
            slices = slices.filter(JCLBilledSlice.id < own)
        losses = losses.filter(func.coalesce(LossEntry.billing_batch_line_id, 0) < line.id)
    else:
        waiting = (db.query(func.coalesce(func.sum(BillingBatchLine.total_approved), 0.0))
                   .join(BillingBatch, BillingBatch.id == BillingBatchLine.batch_id)
                   .filter(BillingBatchLine.job_cost_line_id == jid, BillingBatchLine.id != line.id,
                           BillingBatch.status.in_(OPEN)).scalar())
    paid = 0.0
    for amount, inv_paid, total in (
            db.query(AdvancePaymentAllocation.amount, Invoice.amount_paid, Invoice.total)
            .join(AdvancePayment, AdvancePayment.id == AdvancePaymentAllocation.advance_payment_id)
            .join(Invoice, Invoice.id == AdvancePayment.invoice_id)
            .filter(AdvancePaymentAllocation.job_cost_line_id == jid,
                    AdvancePayment.status != AdvancePaymentStatus.cancelled)):
        if total and total > 0:
            paid += (amount or 0.0) * min(1.0, (inv_paid or 0.0) / total)
    return float(slices.scalar() or 0.0) + float(losses.scalar() or 0.0) + float(waiting or 0.0) + paid


def quoted_part(db: Session, line) -> float:
    """Parte di `total_proposed` coperta dal preventivo, o da una quotazione a
    consuntivo approvata (α.172.415)."""
    from app.services.extras_quote import covered
    proposed = line.total_proposed or 0.0
    more = covered(db, jcl_id=line.job_cost_line_id, deliverable_id=line.job_deliverable_id)
    if line.is_extra and not more:
        return 0.0
    if line.job_deliverable_id:
        jd = db.query(JobDeliverable).filter(JobDeliverable.id == line.job_deliverable_id).execution_options(
            include_deleted=True).first()
        if jd is None:
            return 0.0
        # una riga di preventivo può generare più consegne uguali
        same = db.query(func.count(JobDeliverable.id)).filter(
            JobDeliverable.quote_line_id == jd.quote_line_id,
            JobDeliverable.deleted_at.is_(None)).scalar() if jd.quote_line_id else 0
        free = min(jd.total_quoted or 0.0, _quote_total(db, jd.quote_line_id) / max(1, same or 1)) + more
    elif line.is_extra:
        free = more - _closed_before(db, line)
    else:
        jcl = db.get(JobCostLine, line.job_cost_line_id)
        free = _quote_total(db, jcl.quote_line_id if jcl else None) + more - _closed_before(db, line)
    # scarti di un centesimo da arrotondamento: non sono sforamenti
    if proposed <= free + 0.02:
        return round(proposed, 2)
    return round(max(0.0, free), 2)


def approved_beyond_quote(db: Session, batch) -> float:
    """Importo del lotto, al netto delle rettifiche, oltre il preventivo."""
    return round(sum(max(0.0, (ln.total_approved or 0.0) - quoted_part(db, ln))
                     for ln in batch.lines), 2)
