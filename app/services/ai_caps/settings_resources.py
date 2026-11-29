"""Capability AI — impostazioni (registro) e risorse.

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


# ── Settings registry handlers (v3.5.0-alpha.19) ─────────────
# Tre tool generici per scoprire/leggere/modificare qualsiasi area di settings
# registrata in `settings_registry.SCHEMAS`. Sostituiscono l'idea di una
# capability AI per ogni area. Per estendere a una nuova area: aggiungi una
# `SettingsSchema` al registry, niente codice qui da toccare.

@ai_capability("list_settings_schemas")
def _h_list_settings_schemas(db: Session, data: dict) -> dict:
    from app.services.settings_registry import list_schemas
    schemas = list_schemas()
    return {
        "schemas": schemas,
        "message": (
            f"Aree configurabili: {', '.join(s['key'] for s in schemas)}. "
            "Usa read_setting per vedere lo stato corrente di un'area, "
            "update_setting per proporre modifiche."
        ),
    }


@ai_capability("read_setting")
def _h_read_setting(db: Session, data: dict, *, user=None) -> dict:
    from app.services.settings_registry import get_schema
    key = (data.get("key") or "").strip()
    if not key:
        raise ValueError("Manca 'key' (es. 'working_hours', 'tenant_settings')")
    schema = get_schema(key)
    if not schema:
        raise ValueError(f"Schema settings '{key}' non trovato")
    state = schema.read(db, user)
    return {
        "key": key,
        "label": schema.label,
        "permission_required": schema.permission,
        "current": state,
        "fields": [f.to_dict() for f in schema.fields],
    }


@ai_capability("update_setting")
def _h_update_setting(db: Session, data: dict, *, user=None) -> dict:
    from app.services.settings_registry import get_schema, can_user_access
    key = (data.get("key") or "").strip()
    if not key:
        raise ValueError("Manca 'key'")
    patch = data.get("patch") or {}
    if not isinstance(patch, dict) or not patch:
        raise ValueError("'patch' deve essere un dict non vuoto con i campi da modificare")
    schema = get_schema(key)
    if not schema:
        raise ValueError(f"Schema settings '{key}' non trovato")
    if user is not None and not can_user_access(schema, user):
        raise ValueError(
            f"Permesso negato: per modificare '{schema.label}' serve permesso "
            f"'{schema.permission}'"
        )
    result = schema.write(db, user, patch)
    applied = result.get("applied") or {}
    if not applied:
        return {
            "key": key,
            "label": schema.label,
            "applied": {},
            "current": result.get("current"),
            "message": f"Nessuna modifica effettiva su '{schema.label}' (i valori erano già corretti).",
        }
    diff_lines = [f"{k}: {v['old']} → {v['new']}" for k, v in applied.items()]
    return {
        "key": key,
        "label": schema.label,
        "applied": applied,
        "current": result.get("current"),
        "message": f"'{schema.label}' aggiornato. Cambi: " + " · ".join(diff_lines),
    }


@ai_capability("propose_resource")
def _h_propose_resource(db: Session, data: dict) -> dict:
    """Crea una nuova Resource (v3.5.0-alpha.33).

    Risolve il reparto via `department_id` (PK) o `department_name` (match esatto).
    `type` deve essere uno dei ResourceType supportati. Tariffe ignorate se 0/None.
    """
    from app.models import ResourceType
    name = (data.get("name") or "").strip()
    if not name:
        raise ValueError("Manca 'name'")
    type_str = (data.get("type") or "").strip()
    try:
        rtype = ResourceType(type_str)
    except Exception:
        raise ValueError(
            f"'type' non valido: '{type_str}'. Valori ammessi: "
            "person_internal, person_freelance, studio, equipment, software, vehicle."
        )

    # Risolvi reparto: id (PK) o name (string match esatto)
    dept_id = data.get("department_id")
    department = None
    if isinstance(dept_id, int) or (isinstance(dept_id, str) and str(dept_id).isdigit()):
        department = db.query(Department).filter(Department.id == int(dept_id)).first()
    if department is None:
        dept_name = (data.get("department_name") or "").strip()
        if dept_name:
            department = db.query(Department).filter(Department.name == dept_name).first()
            if not department:
                raise ValueError(
                    f"Reparto '{dept_name}' non trovato. Usa il PK numerico o il nome esatto "
                    "(vedi DEPARTMENTS nel contesto)."
                )

    # Tariffe: 0 e None considerati "non noto" → NULL in DB (consistente col modello)
    def _opt_num(key):
        v = data.get(key)
        if v is None: return None
        try:
            n = float(v)
            return n if n > 0 else None
        except Exception:
            return None

    color = (data.get("color") or "").strip() or "#6272f5"
    if not color.startswith("#") or len(color) not in (4, 7):
        color = "#6272f5"

    r = Resource(
        tenant_id=current_tenant_id(),
        name=name,
        type=rtype,
        department_id=(department.id if department else None),
        role=(data.get("role") or None),
        description=(data.get("description") or None),
        daily_rate=_opt_num("daily_rate"),
        hourly_rate=_opt_num("hourly_rate"),
        email=(data.get("email") or None),
        phone=(data.get("phone") or None),
        internal_phone=(data.get("internal_phone") or None),
        color=color,
        is_active=True,
    )
    db.add(r); db.flush()
    return {
        "created": True,
        "resource_id": r.id,
        "name": r.name,
        "type": r.type.value if hasattr(r.type, "value") else r.type,
        "department_id": r.department_id,
        "department_name": (department.name if department else None),
        "message": (
            f"Risorsa '{r.name}' creata"
            + (f" nel reparto {department.name}" if department else "")
            + f" (id={r.id})."
        ),
    }
