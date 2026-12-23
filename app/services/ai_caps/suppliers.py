"""Capability AI — fornitori e fatture passive (lettura), invio fattura.

Estratto da ai_assistant.py (α.172.337), nessun cambio di comportamento."""
from __future__ import annotations
from app.services.ai_provider import ai_task
from app.services.clock import now_utc
import json
import logging
import re
from typing import Optional
from sqlalchemy.orm import Session, joinedload
from app.models import (
    Project, Quote, Job, JobStatus, PriceItem, PriceCategory, Client, Resource,
    Asset, Department,
    Booking, BookingAssignment, BookingStatus, BookingExecutionStatus,
    ResourceUnavailability, UnavailabilityKind, UnavailabilityStatus,
    JobCostLine, BookingChange,
)
from app.models.models import AIAction, JCLBillingStatus
from app.models.models import (
    Acquisition, AcquisitionStage, Activity, ActivityType, Contact,
    ContactAcquisition, ContactProject,
)
from app.context import current_tenant_id
from app.services.ai_provider import get_provider_for_user, get_provider, safe_json_parse
from app.services.ai_context import (
    ASSISTANT_SYSTEM_PROMPT,
    _short_money,
    build_context,
    _build_planning_context,
)
from app.services.ai_legacy_parser import (
    VALID_ACTION_TYPES,
    extract_proposed_actions,
    _balanced_json_at,
)
from app.services.ai_capability_registry import (
    ai_capability,
    get_handlers as _registry_get_handlers,
    get_action_types as _registry_get_action_types,
)
logger = logging.getLogger("app.services.ai_assistant")


# ── Query supplier / fatture passive read-only (v3.5.0-alpha.71) ──

@ai_capability("query_suppliers")
def _h_query_suppliers(db: Session, data: dict) -> dict:
    """READONLY. Lista fornitori con KPI outstanding + overdue count.
    Filtri opzionali: q (nome contiene), only_with_outstanding."""
    from app.models import Supplier, SupplierInvoice, SupplierInvoiceStatus
    from datetime import date as _d
    q_str = (data.get("q") or "").strip().lower()
    only_outstanding = bool(data.get("only_with_outstanding", False))
    rows = db.query(Supplier).filter(
        Supplier.tenant_id == current_tenant_id(),
        Supplier.deleted_at.is_(None),
        Supplier.is_active == True,  # noqa: E712
    ).all()
    if q_str:
        rows = [r for r in rows if q_str in (r.name or "").lower()]
    today = _d.today()
    out = []
    for s in rows:
        invs = db.query(SupplierInvoice).filter(
            SupplierInvoice.supplier_id == s.id,
            SupplierInvoice.tenant_id == current_tenant_id(),
            SupplierInvoice.deleted_at.is_(None),
            SupplierInvoice.payment_status != SupplierInvoiceStatus.cancelled,
        ).all()
        outstanding = sum(
            (i.amount_total or 0) - (i.amount_paid or 0)
            for i in invs
            if i.payment_status != SupplierInvoiceStatus.paid
        )
        overdue = sum(
            1 for i in invs
            if i.due_date and i.due_date < today
            and i.payment_status != SupplierInvoiceStatus.paid
        )
        if only_outstanding and outstanding <= 0:
            continue
        out.append({
            "supplier_id": s.id,
            "name": s.name,
            "vat_number": s.vat_number,
            "invoices_count": len(invs),
            "outstanding": round(outstanding, 2),
            "overdue_count": overdue,
        })
    out.sort(key=lambda r: r["outstanding"], reverse=True)
    return {
        "count": len(out),
        "suppliers": out[:50],
        "total_outstanding": round(sum(r["outstanding"] for r in out), 2),
    }


@ai_capability("query_supplier_invoices")
def _h_query_supplier_invoices(db: Session, data: dict) -> dict:
    """READONLY. Lista fatture passive filtrate.
    Filtri: supplier_id|supplier_name, status (unpaid/partial/paid),
    only_overdue, project_id, job_id, limit (default 30)."""
    from app.models import Supplier, SupplierInvoice, SupplierInvoiceStatus
    from datetime import date as _d
    q = db.query(SupplierInvoice).options(
        joinedload(SupplierInvoice.supplier)
    ).filter(
        SupplierInvoice.tenant_id == current_tenant_id(),
        SupplierInvoice.deleted_at.is_(None),
    )
    sup_id = data.get("supplier_id")
    if sup_id:
        q = q.filter(SupplierInvoice.supplier_id == int(sup_id))
    sup_name = (data.get("supplier_name") or "").strip()
    if sup_name and not sup_id:
        sup = db.query(Supplier).filter(
            Supplier.name == sup_name,
            Supplier.tenant_id == current_tenant_id(),
            Supplier.deleted_at.is_(None),
        ).first()
        if sup:
            q = q.filter(SupplierInvoice.supplier_id == sup.id)
        else:
            return {"count": 0, "invoices": [], "message": f"Fornitore '{sup_name}' non trovato"}
    status = (data.get("status") or "").strip()
    if status:
        try:
            st = SupplierInvoiceStatus(status)
            q = q.filter(SupplierInvoice.payment_status == st)
        except ValueError:
            raise ValueError(f"Stato non valido: {status}")
    if data.get("only_overdue"):
        q = q.filter(
            SupplierInvoice.due_date < _d.today(),
            SupplierInvoice.payment_status.in_([
                SupplierInvoiceStatus.unpaid, SupplierInvoiceStatus.partial,
            ]),
        )
    if data.get("project_id"):
        q = q.filter(SupplierInvoice.project_id == int(data["project_id"]))
    if data.get("job_id"):
        q = q.filter(SupplierInvoice.job_id == int(data["job_id"]))
    limit = min(int(data.get("limit") or 30), 100)
    rows = q.order_by(SupplierInvoice.issue_date.desc()).limit(limit).all()
    return {
        "count": len(rows),
        "invoices": [
            {
                "id": i.id,
                "supplier_id": i.supplier_id,
                "supplier_name": i.supplier.name if i.supplier else None,
                "number": i.number,
                "issue_date": str(i.issue_date) if i.issue_date else None,
                "due_date": str(i.due_date) if i.due_date else None,
                "amount_net": i.amount_net,
                "amount_total": i.amount_total,
                "amount_paid": i.amount_paid,
                "outstanding": round((i.amount_total or 0) - (i.amount_paid or 0), 2),
                "status": i.payment_status.value if i.payment_status else None,
            }
            for i in rows
        ],
    }


# ── Send invoice email (v3.5.0-alpha.130) ─────────────────────

@ai_capability("propose_send_invoice_email")
def _h_propose_send_invoice_email(db: Session, data: dict) -> dict:
    """MUTATION. Invia fattura via email cliente con PDF allegato.

    Args (uno fra invoice_id/invoice_number richiesto):
    - invoice_id: ID fattura
    - invoice_number: fallback se ID ignoto, cerca per number
    - recipient_override: email diverso da admin_email cliente (opzionale)

    Riusa `app.services.invoice_email.send_invoice_via_smtp`. Errori
    sollevati come ValueError per integration con apply_action.
    """
    from app.services.invoice_email import send_invoice_via_smtp, InvoiceEmailError
    invoice_id = data.get("invoice_id")
    invoice_number = (data.get("invoice_number") or "").strip()
    if not invoice_id and invoice_number:
        from app.models import Invoice as _Inv
        row = db.query(_Inv).filter(
            _Inv.number == invoice_number,
        ).first()
        if not row:
            raise ValueError(f"Fattura con numero '{invoice_number}' non trovata")
        invoice_id = row.id
    if not invoice_id:
        raise ValueError("Manca invoice_id o invoice_number")
    recipient = (data.get("recipient_override") or "").strip() or None
    try:
        result = send_invoice_via_smtp(db, int(invoice_id), recipient_override=recipient)
    except InvoiceEmailError as e:
        raise ValueError(f"[{e.code}] {e.message}")
    return result
