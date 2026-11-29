"""Capability AI — HR, righe preventivo, consegne del job.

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


# ── α.172.29 — Capability HR: CCNL params + Holiday set ───────

@ai_capability("propose_ccnl_params")
def _h_propose_ccnl_params(db: Session, data: dict) -> dict:
    """MUTATION. Aggiorna parametri CCNL su WorkingHoursPolicy.

    Args (tutti opzionali eccetto `working_hours_policy_id`):
    - `working_hours_policy_id` (int): ID WHP da aggiornare. Se omesso → policy default tenant.
    - `ccnl_label` (str): etichetta CCNL applicato
    - `annual_leave_days_default` (float): giorni ferie annui maturati
    - `monthly_rol_hours_accrual` (float): ore ROL maturate al mese
    - `monthly_permit_hours_accrual` (float): ore permessi retribuiti / mese
    - `daily_hours_threshold` (float): soglia overtime giornaliera
    - `weekly_hours_threshold` (float): soglia overtime settimanale
    - `overtime_brackets` (list): scaglioni JSON [{from_hour, multiplier}, ...]
    - `permit_multiplier` (float): coefficiente report HR per ore permesso
    """
    from app.models import WorkingHoursPolicy
    whp_id = data.get("working_hours_policy_id")
    if whp_id:
        whp = db.query(WorkingHoursPolicy).filter(
            WorkingHoursPolicy.id == int(whp_id),
            WorkingHoursPolicy.tenant_id == current_tenant_id(),
        ).first()
    else:
        whp = db.query(WorkingHoursPolicy).filter(
            WorkingHoursPolicy.tenant_id == current_tenant_id(),
            WorkingHoursPolicy.is_default == True,  # noqa: E712
        ).first()
    if not whp:
        raise ValueError("WorkingHoursPolicy non trovata. Specifica `working_hours_policy_id` o crea una policy default.")

    changed: list[str] = []
    for fld in ("ccnl_label",):
        if fld in data and data[fld] is not None:
            v = (str(data[fld])).strip()[:120]
            if v != getattr(whp, fld):
                setattr(whp, fld, v); changed.append(fld)
    for fld in (
        "annual_leave_days_default", "monthly_rol_hours_accrual",
        "monthly_permit_hours_accrual", "daily_hours_threshold",
        "weekly_hours_threshold", "permit_multiplier",
    ):
        if fld in data and data[fld] is not None:
            try:
                v = float(data[fld])
            except Exception:
                raise ValueError(f"Campo {fld}: atteso numero")
            if v != getattr(whp, fld):
                setattr(whp, fld, v); changed.append(fld)
    if "overtime_brackets" in data and data["overtime_brackets"] is not None:
        brk = data["overtime_brackets"]
        if not isinstance(brk, list):
            raise ValueError("overtime_brackets deve essere lista di {from_hour, multiplier}")
        whp.overtime_brackets = brk
        changed.append("overtime_brackets")

    db.flush()
    return {
        "updated": True,
        "working_hours_policy_id": whp.id,
        "name": whp.name,
        "ccnl_label": whp.ccnl_label,
        "fields_changed": changed,
        "message": f"WorkingHoursPolicy '{whp.name}' aggiornata ({len(changed)} campi).",
    }


@ai_capability("propose_holiday_set")
def _h_propose_holiday_set(db: Session, data: dict) -> dict:
    """MUTATION. Inserisce festività custom in blocco.

    Args:
    - `holidays` (list, obbligatorio): [{date: 'YYYY-MM-DD', name: str, kind?: str,
       scope_location?: str, scope_resource_id?: int}, ...]
    - `replace_existing` (bool, default false): se true cancella (is_active=False)
       le custom esistenti dello stesso anno prima di inserire le nuove
    """
    from app.models import Holiday, HolidayKind
    from datetime import date as _d
    items = data.get("holidays") or []
    if not isinstance(items, list) or not items:
        raise ValueError("'holidays' obbligatorio (lista non vuota)")
    replace_existing = bool(data.get("replace_existing", False))

    years = set()
    parsed: list[dict] = []
    for i, it in enumerate(items):
        if not isinstance(it, dict):
            raise ValueError(f"Item {i}: atteso oggetto")
        try:
            d = _d.fromisoformat(str(it.get("date") or "").strip())
        except Exception:
            raise ValueError(f"Item {i}: data non valida (atteso YYYY-MM-DD)")
        name = (it.get("name") or "").strip()
        if not name:
            raise ValueError(f"Item {i}: nome obbligatorio")
        kind_str = (it.get("kind") or "local").strip()
        try:
            kind = HolidayKind(kind_str)
        except ValueError:
            kind = HolidayKind.local
        years.add(d.year)
        parsed.append({
            "date": d, "name": name[:200], "kind": kind,
            "scope_location": (it.get("scope_location") or None),
            "scope_resource_id": it.get("scope_resource_id"),
        })

    if replace_existing:
        from sqlalchemy import extract
        for yr in years:
            existing = db.query(Holiday).filter(
                Holiday.tenant_id == current_tenant_id(),
                extract("year", Holiday.date) == yr,
                Holiday.is_active == True,  # noqa: E712
            ).all()
            for h in existing:
                h.is_active = False

    created_ids: list[int] = []
    for p in parsed:
        h = Holiday(
            tenant_id=current_tenant_id(),
            date=p["date"], name=p["name"], kind=p["kind"],
            scope_location=(p["scope_location"][:100] if p["scope_location"] else None),
            scope_resource_id=p["scope_resource_id"],
        )
        db.add(h); db.flush()
        created_ids.append(h.id)

    return {
        "created_count": len(created_ids),
        "years": sorted(list(years)),
        "replaced_existing": replace_existing,
        "message": f"{len(created_ids)} festività custom inserite per anni {sorted(list(years))}.",
    }


@ai_capability("read_quote_lines")
def _h_read_quote_lines(db: Session, data: dict) -> dict:
    """READONLY. Righe di una quotazione classificate per natura:
    - lavorazione = unità a tempo (hr/day/turno) — servizi di postproduzione;
    - consegna (deliverable) = pc/TB/lump/lot/version/... — formati di consegna finale.

    Usa SEMPRE questo tool per contare/elencare le CONSEGNE (deliverables) o le
    LAVORAZIONI di una quote, anche quando la quote non è quella aperta a video.

    Payload: {"quote_id": int} OPPURE {"quote_number": str} (es. "Q-2026-008-v4").
    """
    from app.services.cost_line_sync import line_is_deliverable
    qid = data.get("quote_id")
    qnum = (data.get("quote_number") or "").strip()
    q = None
    if qid:
        q = db.query(Quote).filter(
            Quote.id == int(qid), Quote.tenant_id == current_tenant_id()
        ).first()
    elif qnum:
        q = db.query(Quote).filter(
            Quote.number == qnum, Quote.tenant_id == current_tenant_id()
        ).first()
    else:
        raise ValueError("Fornisci quote_id o quote_number")
    if not q:
        raise ValueError(f"Quotazione non trovata ({qid or qnum})")

    lines = []
    n_lav = n_cons = 0
    for l in sorted(q.lines, key=lambda x: x.sort_order or 0):
        is_time = not line_is_deliverable(l)  # α.172.302 — flag riga/listino
        if is_time:
            n_lav += 1
        else:
            n_cons += 1
        lines.append({
            "position": l.position,
            "description": l.description,
            "unit": l.unit,
            "quantity": l.quantity,
            "nature": "lavorazione" if is_time else "consegna",
            "section_label": l.section_label,
            "is_optional": bool(l.is_optional),
            "total": l.total,
        })
    return {
        "quote_id": q.id,
        "quote_number": q.number,
        "status": q.status.value if hasattr(q.status, "value") else str(q.status),
        "total_after_discount": q.total_after_discount,
        "counts": {"total": len(lines), "lavorazioni": n_lav, "consegne": n_cons},
        "lines": lines,
    }


@ai_capability("read_job_deliverables")
def _h_read_job_deliverables(db: Session, data: dict) -> dict:
    """READONLY. Lista dei deliverable (consegne) del Planning HUB di un job o
    progetto: id, nome, unità, quantità, sezione (section_label della riga quote),
    stato. Usa per ENUMERARE i deliverable prima di proporne il rinomino con
    propose_rename_deliverables (es. aggiungere suffissi episodio).
    Payload: {"job_id": int} OPPURE {"project_code": str} OPPURE {"quote_number": str}.
    """
    job = None
    if data.get("job_id"):
        job = db.query(Job).filter(Job.id == int(data["job_id"]), Job.tenant_id == current_tenant_id()).first()
    elif data.get("project_code"):
        proj = db.query(Project).filter(Project.code == str(data["project_code"]).strip()).first()
        if proj:
            job = db.query(Job).filter(Job.project_id == proj.id).first()
    elif data.get("quote_number"):
        qz = db.query(Quote).filter(Quote.number == str(data["quote_number"]).strip()).first()
        if qz:
            job = db.query(Job).filter(Job.quote_id == qz.id).first()
    if not job:
        raise ValueError("Job non trovato (passa job_id, project_code o quote_number)")
    from app.models import JobDeliverable as _JD, QuoteLine as _QL
    rows = db.query(_JD).filter(_JD.job_id == job.id, _JD.deleted_at.is_(None)).order_by(_JD.id).all()
    qlsec = {}
    qlids = {d.quote_line_id for d in rows if d.quote_line_id}
    if qlids:
        for ql in db.query(_QL).filter(_QL.id.in_(qlids)).all():
            qlsec[ql.id] = ql.section_label
    items = [{
        "id": d.id, "name": d.name, "unit": d.unit,
        "quantity": d.quantity_planned, "section_label": qlsec.get(d.quote_line_id),
        "status": d.status.value if hasattr(d.status, "value") else str(d.status),
    } for d in rows]
    return {"job_id": job.id, "job_code": job.code, "count": len(items), "items": items}


@ai_capability("propose_rename_deliverables")
def _h_propose_rename_deliverables(db: Session, data: dict) -> dict:
    """MUTATION (gated Apply). Rinomina in batch i deliverable del Planning HUB.
    Payload: {"renames": [{"deliverable_id": int, "new_name": str}, ...]}.
    Scope tenant; salta id non trovati (conteggio in 'skipped'). Usato per
    sequenze episodi: prima read_job_deliverables, poi calcola i new_name.
    """
    renames = data.get("renames") or []
    if not renames:
        raise ValueError("renames vuoto")
    from app.models import JobDeliverable as _JD
    renamed = 0; skipped = 0; details = []
    for r in renames:
        did = r.get("deliverable_id")
        new_name = (r.get("new_name") or "").strip()
        if not did or not new_name:
            skipped += 1; continue
        d = db.query(_JD).filter(_JD.id == int(did), _JD.tenant_id == current_tenant_id(),
                                 _JD.deleted_at.is_(None)).first()
        if not d:
            skipped += 1; continue
        old = d.name
        d.name = new_name[:255]
        renamed += 1
        details.append({"id": int(did), "old": old, "new": d.name})
    db.flush()
    return {"renamed": renamed, "skipped": skipped, "details": details[:100]}
