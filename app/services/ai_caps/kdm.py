"""Capability AI — server cinema e KDM, allineamento tipi azione.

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


# ── KDM / Cinema Server AI capabilities (v3.5.0-alpha.172.226) ──────────────
# IMPORTANT: these handlers MUST be defined before _ACTION_HANDLERS snapshot
# (see fix(kdm): C1 — handlers registered after snapshot were dead in production).

@ai_capability("propose_cinema_server", category="mutation")
def _h_propose_cinema_server(db: Session, data: dict) -> dict:
    """Crea/registra un cinema + server dalla richiesta AI.
    data: {facility_name (obbligatorio), city?, manufacturer?, serial?, kind?}
    """
    from app.models import CinemaFacility, CinemaServer
    from app.models.models import FACILITY_KINDS
    facility_name = (data.get("facility_name") or "").strip()
    if not facility_name:
        raise ValueError("Manca 'facility_name'")
    raw_kind = (data.get("kind") or "cinema").strip()
    kind = raw_kind if raw_kind in FACILITY_KINDS else "cinema"
    fac = CinemaFacility(
        tenant_id=current_tenant_id(),
        name=facility_name,
        city=(data.get("city") or "").strip() or None,
        kind=kind,
    )
    db.add(fac)
    db.flush()
    srv = CinemaServer(
        tenant_id=current_tenant_id(),
        facility_id=fac.id,
        manufacturer=(data.get("manufacturer") or "other").strip(),
        serial=(data.get("serial") or "").strip() or None,
    )
    db.add(srv)
    db.flush()
    return {"facility_id": fac.id, "server_id": srv.id}


@ai_capability("propose_kdm_request", category="mutation")
def _h_propose_kdm_request(db: Session, data: dict) -> dict:
    """Crea una richiesta KDM/DKDM e lancia l'auto-match CPL.
    data: {request_type (kdm|dkdm), client_id? (PK int), requested_title?,
           requested_cpl_uuid?, target_server_id? (PK int)}
    """
    from app.models import KdmRequest
    from app.services.kdm_match import match_request, apply_cpl_link, AUTO_LINK_THRESHOLD
    r = KdmRequest(
        tenant_id=current_tenant_id(),
        request_type=(data.get("request_type") or "kdm").strip(),
        client_id=data.get("client_id"),
        requested_title=(data.get("requested_title") or "").strip() or None,
        requested_cpl_uuid=(data.get("requested_cpl_uuid") or "").strip() or None,
        target_server_id=data.get("target_server_id"),
        status="received",
    )
    db.add(r)
    db.flush()
    cands = match_request(db, r)
    if cands and cands[0].get("confidence", 0) >= AUTO_LINK_THRESHOLD:
        # α.172.348: stesso collegamento del router (deliverable, progetto, evento FSM)
        apply_cpl_link(db, r, cands[0]["dcp_cpl_id"], cands[0]["confidence"],
                       cands[0].get("source", "auto"))
    db.flush()
    return {
        "kdm_request_id": r.id,
        "status": r.status,
        "candidates": cands[:5],
    }


# v3.5.0-alpha.66.17.2 (R6.2) — `_ACTION_HANDLERS` derivato dal registry
# popolato dai decorator `@ai_capability("name")` sopra ogni `_h_*`.
# Manteniamo l'attributo come dict (non funzione) per compat back-compat
# call site `_ACTION_HANDLERS.get(...)`/`_ACTION_HANDLERS[...]`.
# Idem VALID_ACTION_TYPES nel modulo `ai_legacy_parser`: viene rimpiazzato
# in fondo (vedi `_sync_legacy_parser_action_types()`).
# α.172.240: snapshot `_ACTION_HANDLERS` + sync spostati in FONDO al modulo
# (vedi EOF) — prima erano qui e NON includevano gli handler definiti sotto
# (propose_acquisition/activity/contact/acquisition_stage → dispatch fallito
# a runtime; propose_calendar_event). `_ACTION_HANDLERS` è usato solo
# lazily dentro `apply_action`, quindi lo snapshot tardivo è sicuro.


def _sync_legacy_parser_action_types() -> None:
    """Aggiorna `ai_legacy_parser.VALID_ACTION_TYPES` con il set derivato
    dal registry. Eseguito una volta a import-time di questo modulo, dopo
    che TUTTI i decorator `@ai_capability` sono stati eseguiti.

    Risolve il drift documentato nell'audit: legacy parser aveva 13 type
    statici hardcoded vs 23 handler reali → 10 capability invisibili al
    parser markdown (path Ollama/Perplexity).
    """
    from app.services import ai_legacy_parser as _legacy
    actual = _registry_get_action_types()
    # Update in-place (set object identity preservata: chi ha fatto
    # `from ai_legacy_parser import VALID_ACTION_TYPES` continua a vederlo).
    _legacy.VALID_ACTION_TYPES.clear()
    _legacy.VALID_ACTION_TYPES.update(actual)
