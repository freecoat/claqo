"""Capability AI — finanza progetto, preventivo da capitolato.

Estratto da ai_assistant.py (α.172.337), nessun cambio di comportamento."""
from __future__ import annotations
from app.services.ai_provider import ai_task
from app.services.clock import now_utc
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
from app.services.ai_caps.commercial import _resolve_quote  # noqa: E402


@ai_capability("query_project_finance")
def _h_query_project_finance(db: Session, data: dict) -> dict:
    """READONLY. Stato finanziario aggregato di un progetto: quotato,
    maturato, atteso, spese, margine, fatturato, incassato, ripartizione
    JCL per billing_status, top job per scostamento.

    Payload: {"project_id": int}
    """
    from sqlalchemy import func as _func
    from app.models import Expense, Invoice
    from app.models.models import InvoiceStatus
    pid = int(data.get("project_id") or 0)
    if not pid:
        raise ValueError("project_id obbligatorio")
    proj = db.query(Project).filter(
        Project.id == pid, Project.tenant_id == current_tenant_id()
    ).first()
    if not proj:
        raise ValueError(f"Progetto #{pid} non trovato")

    jobs = db.query(Job).filter(Job.project_id == pid).all()
    if not jobs:
        return {
            "project_id": pid, "project_code": proj.code, "project_title": proj.title,
            "jobs_count": 0, "summary": {}, "billing_status_breakdown": {},
            "invoices": {}, "top_jobs_by_variance": [],
        }
    job_ids = [j.id for j in jobs]

    # JCL aggregati
    cost_lines = []
    for j in jobs:
        cost_lines.extend(j.cost_lines)
    total_quoted   = sum(l.total_quoted   or 0 for l in cost_lines)
    total_accrued  = sum(l.total_accrued  or 0 for l in cost_lines)
    total_expected = sum(l.total_expected or 0 for l in cost_lines)
    budget_quoted  = sum(j.budget_quoted  or 0 for j in jobs)

    # Spese
    total_expenses = db.query(_func.sum(Expense.amount)).filter(
        Expense.job_id.in_(job_ids)
    ).scalar() or 0

    # Fatturato (Invoice sent/paid) + incassato (Invoice paid)
    invoiced = db.query(_func.sum(Invoice.total)).filter(
        Invoice.job_id.in_(job_ids),
        Invoice.status.in_([InvoiceStatus.sent, InvoiceStatus.paid]),
    ).scalar() or 0
    paid = db.query(_func.sum(Invoice.total)).filter(
        Invoice.job_id.in_(job_ids),
        Invoice.status == InvoiceStatus.paid,
    ).scalar() or 0

    # Billing status breakdown su JCL
    bs = {"not_billed": 0.0, "in_batch": 0.0, "billed": 0.0, "paid": 0.0, "lost": 0.0}
    for l in cost_lines:
        st = l.billing_status.value if l.billing_status else "not_billed"
        amt = (l.billed_amount if st in ("billed", "paid") and l.billed_amount is not None
               else l.total_accrued)
        if st in bs:
            bs[st] += amt or 0

    margin = total_quoted - (total_expected + (total_expenses or 0))

    # Top 5 job per scostamento (over-under = quoted − expected)
    job_variances = []
    for j in jobs:
        jq = sum(l.total_quoted   or 0 for l in j.cost_lines)
        je = sum(l.total_expected or 0 for l in j.cost_lines)
        job_variances.append({
            "job_id": j.id, "code": j.code, "title": j.title,
            "status": j.status.value if hasattr(j.status, "value") else str(j.status),
            "quoted": round(jq, 2), "expected": round(je, 2),
            "variance": round(jq - je, 2),
        })
    job_variances.sort(key=lambda x: x["variance"])  # più rosso prima

    return {
        "project_id": pid,
        "project_code": proj.code,
        "project_title": proj.title,
        "jobs_count": len(jobs),
        "summary": {
            "budget_quoted":  round(budget_quoted, 2),
            "total_quoted":   round(total_quoted, 2),
            "total_accrued":  round(total_accrued, 2),
            "total_expected": round(total_expected, 2),
            "total_expenses": round(total_expenses, 2),
            "margin":         round(margin, 2),
            "over_under":     round(total_quoted - total_expected, 2),
        },
        "billing_status_breakdown": {k: round(v, 2) for k, v in bs.items()},
        "invoices": {
            "invoiced": round(invoiced, 2),
            "paid":     round(paid, 2),
            "to_collect": round((invoiced or 0) - (paid or 0), 2),
        },
        "top_jobs_by_variance": job_variances[:5],
    }


# ── Capitolati → quote (v3.5.0-alpha.69) ──────────────────────

@ai_capability("propose_quote_from_template")
def _h_propose_quote_from_template(db: Session, data: dict) -> dict:
    """MUTATION. Carica suggested_items di un DeliveryTemplate dentro una
    quote esistente (bulk-add). Skip duplicati + voci con price_item
    mancante. Idempotente."""
    from app.models import DeliveryTemplate, PriceLevel
    # Resolve template
    t = None
    tid = data.get("template_id")
    if tid:
        t = db.query(DeliveryTemplate).filter(
            DeliveryTemplate.id == int(tid),
            DeliveryTemplate.tenant_id == current_tenant_id(),
        ).first()
    if not t:
        code = (data.get("template_code") or "").strip().upper()
        if code:
            t = db.query(DeliveryTemplate).filter(
                DeliveryTemplate.code == code,
                DeliveryTemplate.tenant_id == current_tenant_id(),
            ).first()
    if not t:
        raise ValueError(
            f"Template non trovato (template_id={tid!r}, template_code={data.get('template_code')!r})."
        )
    items = t.suggested_items or []
    if not items:
        raise ValueError(
            f"Il template {t.code} non ha suggested_items configurate. "
            "Vai in /delivery-templates e popola le voci suggerite prima."
        )
    # Resolve quote
    q = _resolve_quote(db, data)
    if q.status in (QuoteStatus.approved, QuoteStatus.rejected):
        raise ValueError(f"Quote {q.number} in stato {q.status.value}, non modificabile")
    # Price level
    level_str = (data.get("price_level") or "list_price").strip()
    try:
        price_level = PriceLevel(level_str)
    except ValueError:
        price_level = PriceLevel.list_price
    existing_pi = {l.price_item_id for l in q.lines if l.price_item_id}
    sort_order = max((l.sort_order for l in q.lines), default=0)
    added = 0
    skipped_dup = 0
    skipped_missing = 0
    section_counters: dict[str, int] = {}
    for it in items:
        pid = it.get("price_item_id")
        if not pid:
            skipped_missing += 1
            continue
        if pid in existing_pi:
            skipped_dup += 1
            continue
        item = db.query(PriceItem).filter(
            PriceItem.id == int(pid),
            PriceItem.tenant_id == current_tenant_id(),
            PriceItem.is_active == True,  # noqa: E712
        ).first()
        if not item:
            skipped_missing += 1
            continue
        price = {
            PriceLevel.list_price: item.price_list,
            PriceLevel.average: item.price_average,
            PriceLevel.low: item.price_low,
        }.get(price_level, item.price_list) or 0.0
        section = (it.get("section") or "A").strip().upper()[:1]
        section_counters[section] = section_counters.get(section, 0) + 1
        position = f"{section}.{section_counters[section]}"
        sort_order += 10
        qty = float(it.get("qty_hint") or 1)
        from app.models import QuoteLine
        line = QuoteLine(
            quote_id=q.id,
            description=item.name,
            section=section,
            position=position,
            detail=(it.get("notes") or None),
            quantity=qty,
            unit=item.unit,
            price_level=price_level,
            unit_price=price,
            allowance=0.0,
            line_discount_pct=0.0,
            total=0.0,
            hardcosts=0.0,
            price_item_id=item.id,
            sort_order=sort_order,
            is_optional=False,
        )
        db.add(line)
        added += 1
        existing_pi.add(item.id)
    if added > 0:
        from app.routers.quotes import _recalc_quote
        db.flush()
        db.refresh(q)
        _recalc_quote(q)
    return {
        "ok": True,
        "template_id": t.id,
        "template_code": t.code,
        "quote_id": q.id,
        "quote_number": q.number,
        "added": added,
        "skipped_duplicate": skipped_dup,
        "skipped_missing": skipped_missing,
        "message": (
            f"Aggiunte {added} righe da template {t.code} alla quote {q.number}. "
            f"({skipped_dup} duplicati + {skipped_missing} mancanti saltati)"
        ),
    }
