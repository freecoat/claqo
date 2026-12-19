"""Ricalcolo del prezzo effettivo su righe job e consegne già create (α.172.377).

Fino ad α.172.376 righe job (JobCostLine) e consegne (JobDeliverable) nate
da un preventivo copiavano il prezzo di listino, senza mark-up né sconti di
riga, categoria e pacchetto. ``reprice_jobs`` le riallinea al prezzo
effettivo (``quote_pricing.effective_unit_price``) e ricalcola maturato e
previsto.

Righe già fatturate (slice attiva) e consegne già in un lotto o fatturate
NON vengono toccate: sono elencate con la differenza, perché la correzione
passa da una nota di credito (TD04), decisione di chi fattura.
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from app.models import JobCostLine, JobDeliverable, QuoteLine
from app.services.billing_slice_guard import find_any_active_slice_for_jcl
from app.services.quote_pricing import effective_unit_price

_EPS = 0.005


def reprice_jobs(db: Session, *, apply: bool = False, tenant_id: int | None = None) -> dict:
    """Ritorna il resoconto; con ``apply=True`` scrive (senza commit)."""
    from app.services.cost_line_sync import recompute_cost_line_actual
    from app.services.deliverable_cost_sync import recompute_deliverable_cost

    out = {"jcl_repriced": [], "jcl_billed": [], "dlv_repriced": [], "dlv_billed": []}

    q = (db.query(JobCostLine, QuoteLine)
         .join(QuoteLine, QuoteLine.id == JobCostLine.quote_line_id))
    if tenant_id is not None:
        q = q.filter(JobCostLine.tenant_id == tenant_id)
    for jcl, line in q.all():
        new_up = effective_unit_price(line)
        old_up = float(jcl.unit_price or 0.0)
        if abs(new_up - old_up) < _EPS:
            continue
        row = {"job_id": jcl.job_id, "jcl_id": jcl.id, "description": jcl.description,
               "old_unit_price": old_up, "new_unit_price": new_up,
               "old_total_quoted": float(jcl.total_quoted or 0.0),
               "new_total_quoted": round(float(jcl.quantity_quoted or 0.0) * new_up, 2),
               "old_total_accrued": float(jcl.total_accrued or 0.0)}
        sl = find_any_active_slice_for_jcl(db, jcl.id)
        if sl is not None:
            row["invoice"] = sl.invoice.number if sl.invoice else None
            row["overbilled_estimate"] = round(
                float(jcl.quantity_actual or 0.0) * (old_up - new_up), 2)
            out["jcl_billed"].append(row)
            continue
        if apply:
            jcl.unit_price = new_up
            jcl.total_quoted = row["new_total_quoted"]
            recompute_cost_line_actual(db, jcl)
            row["new_total_accrued"] = float(jcl.total_accrued or 0.0)
        out["jcl_repriced"].append(row)

    q = (db.query(JobDeliverable, QuoteLine)
         .join(QuoteLine, QuoteLine.id == JobDeliverable.quote_line_id))
    if tenant_id is not None:
        q = q.filter(JobDeliverable.tenant_id == tenant_id)
    for d, line in q.all():
        new_up = effective_unit_price(line)
        old_up = float(d.unit_price or 0.0)
        if abs(new_up - old_up) < _EPS:
            continue
        row = {"job_id": d.job_id, "deliverable_id": d.id, "name": d.name,
               "old_unit_price": old_up, "new_unit_price": new_up}
        status = getattr(d.billing_status, "value", d.billing_status)
        if d.billing_batch_id or status in ("in_batch", "billed", "paid"):
            row["billing_status"] = status
            out["dlv_billed"].append(row)
            continue
        if apply:
            d.unit_price = new_up
            d.total_quoted = round(float(d.quantity_planned or 0.0) * new_up, 2)
            recompute_deliverable_cost(db, d)
        out["dlv_repriced"].append(row)
    return out
