"""Capability AI — fornitori, fatture passive, fatturazione, phantom.

Estratto da ai_assistant.py (α.172.337), nessun cambio di comportamento."""
from __future__ import annotations
from app.services.ai_provider import ai_task
from app.services.clock import now_utc
from datetime import date
import json
import logging
import re
from typing import Optional
from sqlalchemy.orm import Session
from app.models import (
    Project, Quote, QuoteStatus, Job, JobStatus, PriceItem, PriceCategory, Client, Resource,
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


# ── Supplier / fatture passive (v3.5.0-alpha.68.5) ────────────

@ai_capability("propose_supplier")
def _h_propose_supplier(db: Session, data: dict) -> dict:
    """MUTATION. Crea nuovo fornitore (anagrafica commessa esterna).
    Solo `name` obbligatorio."""
    from app.models import Supplier
    name = (data.get("name") or "").strip()
    if not name:
        raise ValueError("Manca 'name'")
    s = Supplier(
        tenant_id=current_tenant_id(),
        name=name,
        vat_number=(data.get("vat_number") or "").strip() or None,
        tax_code=(data.get("tax_code") or "").strip() or None,
        contact_email=(data.get("contact_email") or "").strip() or None,
        contact_phone=(data.get("contact_phone") or "").strip() or None,
        address=(data.get("address") or "").strip() or None,
        iban=(data.get("iban") or "").strip() or None,
        default_payment_terms_days=data.get("default_payment_terms_days"),
        notes=(data.get("notes") or "").strip() or None,
    )
    db.add(s)
    db.flush()
    return {
        "created": True,
        "supplier_id": s.id,
        "name": s.name,
        "message": f"Fornitore '{s.name}' creato con id={s.id}.",
    }


@ai_capability("propose_supplier_invoice")
def _h_propose_supplier_invoice(db: Session, data: dict) -> dict:
    """MUTATION. Registra una fattura passiva. Richiede supplier_id o
    supplier_name esistente, number, issue_date, amount_net."""
    from app.models import Supplier, SupplierInvoice, SupplierInvoiceStatus
    from datetime import date as _d, timedelta
    # Resolve supplier
    sup_id = data.get("supplier_id")
    sup = None
    if sup_id:
        sup = db.query(Supplier).filter(
            Supplier.id == int(sup_id),
            Supplier.tenant_id == current_tenant_id(),
            Supplier.deleted_at.is_(None),
        ).first()
    if not sup:
        name = (data.get("supplier_name") or "").strip()
        if name:
            sup = db.query(Supplier).filter(
                Supplier.name == name,
                Supplier.tenant_id == current_tenant_id(),
                Supplier.deleted_at.is_(None),
            ).first()
    if not sup:
        raise ValueError(
            f"Fornitore non trovato (supplier_id={sup_id!r}, "
            f"supplier_name={data.get('supplier_name')!r}). "
            "Usa propose_supplier prima per crearlo."
        )
    number = (data.get("number") or "").strip()
    if not number:
        raise ValueError("Manca 'number'")
    issue_str = data.get("issue_date")
    if not issue_str:
        raise ValueError("Manca 'issue_date' (YYYY-MM-DD)")
    issue_date = _d.fromisoformat(issue_str) if isinstance(issue_str, str) else issue_str
    amount_net = float(data.get("amount_net") or 0)
    if amount_net <= 0:
        raise ValueError("'amount_net' deve essere > 0")
    vat_rate = float(data.get("vat_rate") if data.get("vat_rate") is not None else 22.0)
    amount_vat = round(amount_net * (vat_rate / 100.0), 2)
    amount_total = round(amount_net + amount_vat, 2)
    amount_paid = float(data.get("amount_paid") or 0)
    # Pre-check unicità (supplier+number)
    dup = db.query(SupplierInvoice).filter(
        SupplierInvoice.supplier_id == sup.id,
        SupplierInvoice.number == number,
        SupplierInvoice.tenant_id == current_tenant_id(),
        SupplierInvoice.deleted_at.is_(None),
    ).first()
    if dup:
        raise ValueError(f"Fattura {number} già registrata per {sup.name}")
    # due_date: explicit, oppure derivato da terms
    due_date = None
    due_str = data.get("due_date")
    if due_str:
        due_date = _d.fromisoformat(due_str) if isinstance(due_str, str) else due_str
    elif sup.default_payment_terms_days:
        due_date = issue_date + timedelta(days=sup.default_payment_terms_days)
    # status
    if amount_paid <= 0:
        status = SupplierInvoiceStatus.unpaid
    elif amount_paid >= amount_total:
        status = SupplierInvoiceStatus.paid
    else:
        status = SupplierInvoiceStatus.partial
    inv = SupplierInvoice(
        tenant_id=current_tenant_id(),
        supplier_id=sup.id,
        number=number,
        issue_date=issue_date,
        due_date=due_date,
        project_id=data.get("project_id"),
        job_id=data.get("job_id"),
        job_cost_line_id=data.get("job_cost_line_id"),
        amount_net=amount_net,
        vat_rate=vat_rate,
        amount_vat=amount_vat,
        amount_total=amount_total,
        currency=(data.get("currency") or "EUR").upper(),
        payment_status=status,
        amount_paid=amount_paid,
        notes=(data.get("notes") or "").strip() or None,
    )
    db.add(inv)
    db.flush()
    return {
        "created": True,
        "supplier_invoice_id": inv.id,
        "supplier_id": sup.id,
        "supplier_name": sup.name,
        "number": inv.number,
        "amount_total": inv.amount_total,
        "payment_status": status.value,
        "message": (
            f"Fattura passiva {inv.number} da {sup.name} registrata: "
            f"€{inv.amount_total:.2f} ({status.value})."
        ),
    }


@ai_capability("propose_transmit_to_billing")
def _h_propose_transmit_to_billing(db: Session, data: dict) -> dict:
    """MUTATION. Trasmetti il maturato di un progetto come BillingBatch
    in stato draft. Equivalente al bottone "Trasmetti" dal Cost Report
    ma invocato dall'AI.

    Payload: {"project_id": int, "include_extras"?: bool, "notes"?: str}
    """
    from app.routers.billing import _transmit_core
    return _transmit_core(
        db,
        project_id=int(data["project_id"]),
        include_extras=bool(data.get("include_extras", True)),
        notes=(data.get("notes") or None),
    )


# ── Phantom / Quotazione a Consuntivo (v3.5.0-alpha.171.6 Step 8) ──

@ai_capability("propose_promote_phantom")
def _h_propose_promote_phantom(db: Session, data: dict) -> dict:
    """MUTATION. Promuove una Quotazione a Consuntivo standby a quote
    effettiva (is_phantom=False, phantom_status=promoted). Lo status quote
    (di solito approved) resta invariato.

    Payload: {"quote_id": int} (PK numerico Consuntivo).
    """
    from app.models import PhantomStatus
    qid = data.get("quote_id")
    if not qid:
        raise ValueError("quote_id richiesto")
    q = db.query(Quote).filter(
        Quote.id == int(qid),
        Quote.tenant_id == current_tenant_id(),
    ).first()
    if not q:
        raise ValueError(f"Quote {qid} non trovata")
    if not q.is_phantom:
        raise ValueError(f"Quote {q.number} non è Quotazione a Consuntivo (is_phantom=False)")
    if q.phantom_status != PhantomStatus.standby:
        raise ValueError(
            f"Quote {q.number} è in stato '{q.phantom_status.value if q.phantom_status else 'unknown'}', "
            f"solo standby può essere promossa."
        )
    q.is_phantom = False
    q.phantom_status = PhantomStatus.promoted
    db.commit()
    return {
        "quote_id": q.id, "quote_number": q.number,
        "status": q.status.value,
        "phantom_status": q.phantom_status.value,
        "promoted": True,
    }


@ai_capability("propose_merge_phantom")
def _h_propose_merge_phantom(db: Session, data: dict) -> dict:
    """MUTATION. Accorpa una Quotazione a Consuntivo standby in una quote
    target (anche approvata). Crea una NUOVA VERSIONE della target con le
    voci della Consuntivo aggiunte.

    Payload: {"source_quote_id": int, "target_quote_id": int}.
    Vincoli: source = Consuntivo standby; target non-phantom, stesso project.
    """
    from app.models import PhantomStatus, QuoteLine
    from app.routers.quotes import _quote_root, _quote_chain, _copy_quote_lines, _recalc_quote
    import re

    src_id = data.get("source_quote_id")
    tgt_id = data.get("target_quote_id")
    if not src_id or not tgt_id:
        raise ValueError("source_quote_id e target_quote_id richiesti")
    src = db.query(Quote).filter(
        Quote.id == int(src_id),
        Quote.tenant_id == current_tenant_id(),
    ).first()
    if not src or not src.is_phantom or src.phantom_status != PhantomStatus.standby:
        raise ValueError("Source non è Quotazione a Consuntivo standby")
    tgt = db.query(Quote).filter(
        Quote.id == int(tgt_id),
        Quote.tenant_id == current_tenant_id(),
    ).first()
    if not tgt or tgt.is_phantom:
        raise ValueError("Target non valida (non esiste o è phantom)")
    if tgt.is_extras:  # α.172.415
        raise ValueError("Una quotazione a consuntivo contiene solo extra già fatti: non si aggiungono voci.")
    if tgt.project_id != src.project_id:
        raise ValueError("Source e target devono appartenere allo stesso progetto")

    root = _quote_root(db, tgt)
    chain = _quote_chain(db, root)
    next_version = max(q.version for q in chain) + 1
    base_number = re.sub(r"-v\d+$", "", root.number)
    new_number = f"{base_number}-v{next_version}"

    new_q = Quote(
        number=new_number,
        version=next_version,
        parent_quote_id=tgt.id,
        project_id=tgt.project_id,
        client_id=tgt.client_id,
        title=tgt.title,
        status=QuoteStatus.draft,
        issue_date=date.today(),
        valid_until=tgt.valid_until,
        vat_rate=tgt.vat_rate,
        notes=(tgt.notes or "") + f"\n[AI merge] da Consuntivo {src.number}",
        tenant_id=current_tenant_id(),
    )
    db.add(new_q); db.flush()

    new_lines_target = _copy_quote_lines(tgt.lines, new_q.id, track_parent=True)
    db.add_all(new_lines_target)
    new_lines_phantom = _copy_quote_lines(src.lines, new_q.id, track_parent=False)
    for nl in new_lines_phantom:
        nl.detail = (nl.detail or "") + f"\n[da Consuntivo {src.number}]"
    db.add_all(new_lines_phantom)
    db.flush()

    _recalc_quote(new_q)

    tgt.superseded_by_id = new_q.id
    if tgt.status != QuoteStatus.superseded:
        tgt.status = QuoteStatus.superseded
    src.phantom_status = PhantomStatus.merged_into
    src.merged_into_quote_id = new_q.id
    db.commit()
    return {
        "new_version_id": new_q.id, "new_version_number": new_q.number,
        "target_id": tgt.id, "target_number": tgt.number,
        "source_id": src.id, "source_number": src.number,
        "lines_from_target": len(new_lines_target),
        "lines_from_phantom": len(new_lines_phantom),
    }
