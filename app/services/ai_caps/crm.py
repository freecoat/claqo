"""Capability AI — acquisizioni, contatti, calendario.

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


# ── Capability AI Acquisizioni (Task 11) ──────────────────────

@ai_capability("propose_acquisition")
def _h_propose_acquisition(db: Session, data: dict) -> dict:
    title = (data.get("title") or "").strip()
    if not title:
        raise ValueError("Manca 'title'")
    acq = Acquisition(
        tenant_id=current_tenant_id(), title=title,
        client_id=data.get("client_id"),
        prospect_name=data.get("prospect_name"),
        stage=AcquisitionStage(data.get("stage") or "lead"),
        estimated_value=data.get("estimated_value") or 0,
        next_action=data.get("next_action"))
    db.add(acq); db.flush()
    return {"created": True, "acquisition_id": acq.id,
            "message": f"Trattativa '{title}' creata (stadio {acq.stage.value})."}


@ai_capability("propose_activity")
def _h_propose_activity(db: Session, data: dict) -> dict:
    subject = (data.get("subject") or "").strip()
    if not subject:
        raise ValueError("Manca 'subject'")
    a = Activity(tenant_id=current_tenant_id(),
                 acquisition_id=data.get("acquisition_id"),
                 client_id=data.get("client_id"), project_id=data.get("project_id"),
                 type=ActivityType(data.get("type") or "note"), subject=subject,
                 body=data.get("body"))
    db.add(a); db.flush()
    return {"created": True, "activity_id": a.id,
            "message": f"Attività '{subject}' registrata."}


@ai_capability("propose_contact")
def _h_propose_contact(db: Session, data: dict) -> dict:
    name = (data.get("name") or "").strip()
    if not name:
        raise ValueError("Serve 'name'")
    cid = data.get("client_id")
    if cid is not None:
        cl = db.query(Client).filter(
            Client.id == cid, Client.tenant_id == current_tenant_id()).first()
        if not cl:
            raise ValueError(f"Cliente {cid} non trovato")
    c = Contact(
        tenant_id=current_tenant_id(), client_id=cid, name=name,
        role=data.get("role"), email=data.get("email"), phone=data.get("phone"),
        company_text=data.get("company_text") if not cid else None,
        source="ai", ai_extracted=True,
    )
    db.add(c)
    db.flush()

    links_msg = []
    aid = data.get("acquisition_id")
    if aid:
        acq = db.query(Acquisition).filter(
            Acquisition.id == aid, Acquisition.tenant_id == current_tenant_id()).first()
        if not acq:
            raise ValueError(f"Trattativa {aid} non trovata")
        db.add(ContactAcquisition(tenant_id=current_tenant_id(), contact_id=c.id, acquisition_id=aid))
        links_msg.append(f"trattativa {aid}")
    pid = data.get("project_id")
    if pid:
        proj = db.query(Project).filter(
            Project.id == pid, Project.tenant_id == current_tenant_id()).first()
        if not proj:
            raise ValueError(f"Progetto {pid} non trovato")
        db.add(ContactProject(tenant_id=current_tenant_id(), contact_id=c.id, project_id=pid))
        links_msg.append(f"progetto {pid}")
    db.flush()

    extra = f" (collegato a {', '.join(links_msg)})" if links_msg else ""
    return {"created": True, "contact_id": c.id,
            "message": f"Contatto '{name}' aggiunto alla rubrica{extra}."}


@ai_capability("propose_acquisition_stage")
def _h_propose_acquisition_stage(db: Session, data: dict) -> dict:
    aid = data.get("acquisition_id")
    if not aid:
        raise ValueError("Manca 'acquisition_id'")
    if not data.get("stage"):
        raise ValueError("Manca 'stage'")
    acq = db.query(Acquisition).filter(Acquisition.id == aid,
                                       Acquisition.tenant_id == current_tenant_id()).first()
    if not acq:
        raise ValueError(f"Trattativa {aid} non trovata")
    from app.services.acquisition_service import apply_stage_change
    apply_stage_change(db, acq, AcquisitionStage(data.get("stage")))
    return {"updated": True, "acquisition_id": acq.id,
            "message": f"Trattativa avanzata a stadio {acq.stage.value}."}


# ── Capability AI Calendario (Fase B) ─────────────────────────

@ai_capability("propose_calendar_event")
def _h_propose_calendar_event(db: Session, data: dict) -> dict:
    from datetime import datetime
    from app.models.models import CalendarEvent
    title = (data.get("title") or "").strip()
    if not title:
        raise ValueError("Manca 'title'")

    def _dt(s):
        if not s:
            raise ValueError("Manca start_at/end_at")
        return datetime.fromisoformat(str(s).replace("Z", "+00:00"))

    ev = CalendarEvent(
        tenant_id=current_tenant_id(), title=title,
        start_at=_dt(data.get("start_at")), end_at=_dt(data.get("end_at")),
        acquisition_id=data.get("acquisition_id"), project_id=data.get("project_id"),
        client_id=data.get("client_id"),
        location=(data.get("location") or None), meeting_url=(data.get("meeting_url") or None))
    db.add(ev); db.flush()
    return {"created": True, "calendar_event_id": ev.id,
            "message": f"Appuntamento '{title}' proposto."}
