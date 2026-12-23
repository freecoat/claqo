"""Capability AI — booking: crea, sposta, ridimensiona, dividi, elimina.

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


@ai_capability("propose_booking")
def _h_propose_booking(db: Session, data: dict) -> dict:
    """Crea un Booking con N risorse (E6 v3.4.20).

    Payload atteso:
      {
        "job_id" o "job_code": ...,
        "kind": "project" (default) | "internal_*",
        "job_cost_line_id"?: id lavorazione,
        "notes"?: str,
        "assignments": [
          {"resource_id" o "resource_name": ..., "start_datetime": ISO, "end_datetime": ISO}
        ]
      }
    """
    from app.models import Booking, BookingAssignment, BookingStatus, BookingKind, Resource, Job, JobCostLine
    from datetime import datetime as _dt

    # Risolvi job (per kind=project)
    kind_str = (data.get("kind") or "project").strip()
    try:
        kind = BookingKind(kind_str)
    except Exception:
        kind = BookingKind.project
    job_id = None
    if kind == BookingKind.project:
        job_id = data.get("job_id")
        if not job_id and data.get("job_code"):
            j = db.query(Job).filter(Job.code == data["job_code"]).first()
            if not j:
                raise ValueError(f"Job '{data['job_code']}' non trovato")
            job_id = j.id
        if not job_id:
            raise ValueError("Manca job_id o job_code per kind=project")

    line_id = data.get("job_cost_line_id")
    if line_id:
        line = db.query(JobCostLine).filter(JobCostLine.id == line_id, JobCostLine.tenant_id == current_tenant_id()).first()
        if not line:
            raise ValueError(f"Lavorazione #{line_id} non trovata")
        if line.job_id != job_id:
            raise ValueError("Lavorazione non appartiene al job indicato")

    # Risolvi assignments
    raw_ass = data.get("assignments") or []
    if not isinstance(raw_ass, list) or not raw_ass:
        raise ValueError("Servono almeno 1 risorsa in 'assignments'")
    parsed = []
    for i, a in enumerate(raw_ass):
        rid = a.get("resource_id")
        if not rid and a.get("resource_name"):
            r = db.query(Resource).filter(Resource.name.ilike(a["resource_name"])).first()
            if not r:
                raise ValueError(f"Risorsa '{a['resource_name']}' non trovata")
            rid = r.id
        if not rid:
            raise ValueError(f"assignments[{i}]: serve resource_id o resource_name")
        s = a.get("start_datetime"); e = a.get("end_datetime")
        try:
            sd = _dt.fromisoformat(s) if isinstance(s, str) else s
            ed = _dt.fromisoformat(e) if isinstance(e, str) else e
        except Exception:
            raise ValueError(f"assignments[{i}]: date non valide")
        if not sd or not ed or ed <= sd:
            raise ValueError(f"assignments[{i}]: end_datetime > start_datetime richiesto")
        parsed.append({"resource_id": int(rid), "start_datetime": sd, "end_datetime": ed})

    # Conflict check
    for i, pa in enumerate(parsed):
        c = db.query(BookingAssignment).join(Booking).filter(
            Booking.tenant_id == current_tenant_id(),
            Booking.status != BookingStatus.cancelled,
            BookingAssignment.resource_id == pa["resource_id"],
            BookingAssignment.start_datetime < pa["end_datetime"],
            BookingAssignment.end_datetime > pa["start_datetime"],
        ).first()
        if c:
            raise ValueError(f"Conflitto su risorsa per assignments[{i}]")

    # Crea Booking + assignments
    env_s = min(pa["start_datetime"] for pa in parsed)
    env_e = max(pa["end_datetime"] for pa in parsed)
    from app.models import BookingState
    b = Booking(
        tenant_id=current_tenant_id(),
        job_id=job_id, job_cost_line_id=line_id,
        start_datetime=env_s, end_datetime=env_e,
        status=BookingStatus.tentative, kind=kind,
        notes=data.get("notes"),
        state=BookingState.tentative,  # v3.5.0-alpha.66.5.1: sync state
    )
    db.add(b); db.flush()
    for pa in parsed:
        db.add(BookingAssignment(
            booking_id=b.id, resource_id=pa["resource_id"],
            start_datetime=pa["start_datetime"], end_datetime=pa["end_datetime"],
        ))
    return {"booking_id": b.id, "assignments_count": len(parsed),
            "start": b.start_datetime.isoformat(), "end": b.end_datetime.isoformat()}


# ── v3.5.0-alpha.50: capability planning (move/resize/delete booking esistente) ──

def _assert_jcl_not_locked(db: Session, b: Booking) -> None:
    """v3.5.0-alpha.51.1 fix A2: blocca AI su booking la cui JobCostLine
    è in stato `in_batch` (batch in approvazione, nessuno slice ancora).

    v3.5.0-alpha.59 affinato: per `billed`/`paid` il check granulare è ora
    in `_assert_no_blocking_slice` (basato su JCLBilledSlice + periodo del
    booking). Il blocco JCLBillingStatus resta utile solo per `in_batch`,
    quando il batch è ancora draft/approved e nessuno slice esiste."""
    if not b.job_cost_line_id:
        return
    jcl = db.query(JobCostLine).filter(JobCostLine.id == b.job_cost_line_id).first()
    if not jcl:
        return
    if jcl.billing_status == JCLBillingStatus.in_batch:
        raise ValueError(
            f"Booking #{b.id} non modificabile: la riga di costo (JCL #{jcl.id}) "
            f"è in un BillingBatch in approvazione. Il manager deve prima "
            f"approvare/annullare il batch."
        )


def _assert_no_blocking_slice(db: Session, b: Booking) -> None:
    """v3.5.0-alpha.59: blocca AI su booking dentro periodo già fatturato.
    Stesso check di `app.routers.planning._assert_no_blocking_slice` ma
    solleva ValueError (handler AI traduce in failure card)."""
    from app.services.billing_slice_guard import find_blocking_slice, slice_lock_message
    s = find_blocking_slice(db, b)
    if s is not None:
        raise ValueError(slice_lock_message(s))


def _resolve_booking_for_planning(db: Session, data: dict) -> Booking:
    """Helper comune per move/resize/delete: risolve booking_id obbligatorio."""
    bid = data.get("booking_id")
    if not bid:
        raise ValueError("Manca 'booking_id'")
    try:
        bid = int(bid)
    except (TypeError, ValueError):
        raise ValueError(f"booking_id non numerico: {bid}")
    b = db.query(Booking).filter(
        Booking.id == bid, Booking.tenant_id == current_tenant_id(),
    ).first()
    if not b:
        raise ValueError(f"Booking #{bid} non trovato")
    if b.status == BookingStatus.cancelled:
        raise ValueError(f"Booking #{bid} è già cancellato")
    _assert_jcl_not_locked(db, b)
    _assert_no_blocking_slice(db, b)  # v3.5.0-alpha.59
    return b


@ai_capability("propose_move_booking")
def _h_propose_move_booking(db: Session, data: dict) -> dict:
    """Sposta un booking esistente di un delta temporale, opzionalmente
    cambiando risorsa/risorse degli assignment.

    Payload:
      {
        "booking_id": int (obbligatorio),
        "shift_minutes"?: int (positivo = avanti, negativo = indietro),
        "new_start_date"?: "YYYY-MM-DD" (alternativa: imposta nuova data ancorata
            a min start del booking, sposta TUTTI gli assignment del delta),
        "new_resource_id"?: int (cambia risorsa di TUTTI gli assignment),
        "assignments_remap"?: [{from_resource_id, to_resource_id}, ...] (rimappa
            risorse mantenendo la struttura)
      }
    Almeno uno tra shift_minutes / new_start_date / new_resource_id /
    assignments_remap deve essere fornito.

    Conflict check sui nuovi orari prima di applicare. Atomic.
    """
    from datetime import datetime as _dt, timedelta as _td, date as _d
    b = _resolve_booking_for_planning(db, data)

    shift_min = data.get("shift_minutes")
    new_start_date_str = data.get("new_start_date")
    new_resource_id = data.get("new_resource_id")
    remap_list = data.get("assignments_remap") or []

    if not any([shift_min, new_start_date_str, new_resource_id, remap_list]):
        raise ValueError(
            "Servono almeno uno tra: shift_minutes, new_start_date, "
            "new_resource_id, assignments_remap"
        )

    delta = _td(0)
    if shift_min:
        try:
            delta += _td(minutes=int(shift_min))
        except (TypeError, ValueError):
            raise ValueError(f"shift_minutes non numerico: {shift_min}")
    if new_start_date_str:
        try:
            new_d = _d.fromisoformat(new_start_date_str)
        except Exception:
            raise ValueError(f"new_start_date non valido (atteso YYYY-MM-DD): {new_start_date_str}")
        # Calcola delta giornaliero da min(start) a new_d
        cur_start_date = min(a.start_datetime for a in b.assignments).date()
        delta += _td(days=(new_d - cur_start_date).days)

    # Costruisci remap: from_resource_id → to_resource_id
    remap: dict[int, int] = {}
    if new_resource_id:
        try:
            target = int(new_resource_id)
        except (TypeError, ValueError):
            raise ValueError(f"new_resource_id non numerico: {new_resource_id}")
        # Verifica esistenza
        if not db.query(Resource).filter(Resource.id == target, Resource.tenant_id == current_tenant_id()).first():
            raise ValueError(f"Risorsa #{target} non trovata")
        for a in b.assignments:
            remap[a.id] = target  # qui la chiave è assignment_id (univoca)
    for entry in remap_list:
        try:
            fr = int(entry["from_resource_id"])
            to = int(entry["to_resource_id"])
        except (KeyError, TypeError, ValueError):
            raise ValueError("assignments_remap entry malformato (need from_resource_id, to_resource_id)")
        if not db.query(Resource).filter(Resource.id == to, Resource.tenant_id == current_tenant_id()).first():
            raise ValueError(f"Risorsa #{to} non trovata")
        for a in b.assignments:
            if a.resource_id == fr:
                remap[a.id] = to

    # Calcola nuovi valori per ogni assignment
    new_values = []
    for a in b.assignments:
        ns = a.start_datetime + delta
        ne = a.end_datetime + delta
        nrid = remap.get(a.id, a.resource_id)
        new_values.append((a, ns, ne, nrid))

    # v3.5.0-alpha.66.16.2 — Sprint R4: pre-flight check unificato via
    # booking_mutate.assert_mutation_safe. Sostituisce 2 blocchi inline
    # (conflict check + slice-lock re-check su NEW dates) con 1 chiamata.
    # Solleva BookingConflict / SliceLocked → re-raise come ValueError (la
    # capability AI traduce ValueError in "failure card" UI).
    from app.services.booking_mutate import (
        assert_mutation_safe, BookingConflict, SliceLocked,
        audit_booking_mutation,
    )
    try:
        assert_mutation_safe(db, b, new_values, force_unlock=False)
    except BookingConflict as e:
        raise ValueError(e.message)
    except SliceLocked as e:
        raise ValueError(
            "Move bloccato: " + e.message +
            " — la nuova posizione del booking ricade in periodo già fatturato."
        )

    # Applica
    for a, ns, ne, nrid in new_values:
        a.start_datetime = ns
        a.end_datetime = ne
        a.resource_id = nrid
    # Ricalcola envelope booking
    b.start_datetime = min(a.start_datetime for a in b.assignments)
    b.end_datetime = max(a.end_datetime for a in b.assignments)
    # v3.5.0-alpha.51.1 fix C2: ricomputa la cost line. Se cambiano risorse
    # cross-reparto, il rate effettivo può variare; se il booking è done, le
    # ore stesse spostano `total_accrued`. Allineato a planning.delete_booking.
    try:
        from app.services.cost_line_sync import recompute_for_booking
        recompute_for_booking(db, b)
    except Exception as _e:
        logger.warning(f"recompute_for_booking failed in propose_move_booking: {_e}")
    # Audit log centralizzato via booking_mutate (R4)
    try:
        audit_booking_mutation(
            db, b,
            kind="ai_move",
            summary=f"AI move ({int(delta.total_seconds()/60)}min, "
                    f"{sum(1 for a in b.assignments if a.id in remap)} risorse rimappate)",
            payload={
                "delta_minutes": int(delta.total_seconds()/60),
                "resources_changed": sum(1 for a in b.assignments if a.id in remap),
            },
        )
    except Exception:
        pass
    return {
        "booking_id": b.id,
        "assignments_count": len(b.assignments),
        "new_start": b.start_datetime.isoformat(),
        "new_end": b.end_datetime.isoformat(),
        "shifted_minutes": int(delta.total_seconds() / 60),
        "resources_changed": sum(1 for a in b.assignments if a.id in remap),
    }


@ai_capability("propose_resize_booking")
def _h_propose_resize_booking(db: Session, data: dict) -> dict:
    """Cambia la durata di un booking modificando end (o start) di tutti gli
    assignment del medesimo delta. Mantenere proporzioni se booking è split
    (più assignment stessa risorsa) — il delta viene applicato all'envelope:
    sib intermedi shiftano in time per mantenere la pausa.

    Payload:
      {
        "booking_id": int,
        "delta_minutes": int (positivo = allunga end, negativo = accorcia)
      }
    """
    from datetime import timedelta as _td
    b = _resolve_booking_for_planning(db, data)
    dm = data.get("delta_minutes")
    if dm is None:
        raise ValueError("Manca 'delta_minutes'")
    try:
        dm = int(dm)
    except (TypeError, ValueError):
        raise ValueError(f"delta_minutes non numerico: {dm}")
    if dm == 0:
        raise ValueError("delta_minutes = 0, niente da fare")

    # Trova l'assignment con end massimo (l'ultimo) e applica delta a esso
    # Per gli altri (split intermedi) lascia invariati. Comportamento intuitivo:
    # "estendi/accorcia il booking" = sposta l'end finale.
    last_a = max(b.assignments, key=lambda a: a.end_datetime)
    new_end = last_a.end_datetime + _td(minutes=dm)
    if new_end <= last_a.start_datetime:
        raise ValueError(
            f"Resize porta end <= start (delta {dm}min troppo negativo). "
            f"Per cancellare il booking usa propose_delete_booking."
        )
    # v3.5.0-alpha.66.16.2 — Sprint R4: pre-flight unificato per resize.
    # Costruisco proposed_assignments con SOLO last_a modificato (gli altri
    # assignment intermedi del booking restano invariati). Combina
    # conflict-check + slice-lock NEW (estensione dentro periodo billed).
    from app.services.booking_mutate import (
        assert_mutation_safe, BookingConflict, SliceLocked,
        audit_booking_mutation,
    )
    proposed = [(last_a, last_a.start_datetime, new_end, last_a.resource_id)]
    try:
        assert_mutation_safe(db, b, proposed, force_unlock=False)
    except BookingConflict as e:
        raise ValueError(f"Resize crea conflitto: {e.message}")
    except SliceLocked as e:
        raise ValueError(
            "Resize bloccato: " + e.message +
            " — l'estensione entra in periodo già fatturato."
        )
    last_a.end_datetime = new_end
    b.end_datetime = max(a.end_datetime for a in b.assignments)
    # v3.5.0-alpha.51.1 fix C2: ricomputa cost line. Se booking è done, le
    # ore-uomo cambiano e quantity_actual / total_accrued vanno aggiornati.
    try:
        from app.services.cost_line_sync import recompute_for_booking
        recompute_for_booking(db, b)
    except Exception as _e:
        logger.warning(f"recompute_for_booking failed in propose_resize_booking: {_e}")
    # Audit log centralizzato via booking_mutate (R4)
    try:
        audit_booking_mutation(
            db, b,
            kind="ai_resize",
            summary=f"AI resize ({dm:+d}min)",
            payload={"delta_minutes": dm, "resized_assignment_id": last_a.id},
        )
    except Exception:
        pass
    return {
        "booking_id": b.id,
        "delta_minutes": dm,
        "new_end": b.end_datetime.isoformat(),
        "resized_assignment_id": last_a.id,
    }


@ai_capability("propose_split_booking")
def _h_propose_split_booking(db: Session, data: dict) -> dict:
    """Splitta a posteriori un booking esistente (v3.5.0-alpha.172.75).

    Per ogni assignment del booking applica `split_booking_smart` con la WHP
    della risorsa + ferie/festivi correnti. Replace-all atomico.

    Payload:
      {
        "booking_id": int,
        "new_start_datetime"?: ISO,  # override envelope start
        "new_end_datetime"?:   ISO,  # override envelope end
      }
    """
    from datetime import datetime as _dt
    from app.models import BookingAssignment, ResourceUnavailability, UnavailabilityStatus
    from app.services.working_hours import split_booking_smart
    from app.services.booking_mutate import audit_booking_mutation
    from app.routers.planning import _resolve_policy_for_resource

    b = _resolve_booking_for_planning(db, data)
    if not b.assignments:
        raise ValueError(f"Booking #{b.id} non ha assignment da splittare")

    # Override envelope o usa l'esistente
    new_s_raw = data.get("new_start_datetime")
    new_e_raw = data.get("new_end_datetime")
    try:
        new_s = _dt.fromisoformat(new_s_raw) if new_s_raw else None
        new_e = _dt.fromisoformat(new_e_raw) if new_e_raw else None
    except Exception:
        raise ValueError("new_start_datetime/new_end_datetime non ISO valide")
    if new_s and new_e and new_e <= new_s:
        raise ValueError("new_end_datetime deve essere > new_start_datetime")

    # Per ogni risorsa coinvolta, calcola range target e splitta
    resource_ids = sorted({a.resource_id for a in b.assignments})
    new_segments: list[dict] = []
    for rid in resource_ids:
        # Range target: nuovo envelope se passato, altrimenti envelope per-risorsa
        if new_s or new_e:
            target_s = new_s or min(a.start_datetime for a in b.assignments if a.resource_id == rid)
            target_e = new_e or max(a.end_datetime   for a in b.assignments if a.resource_id == rid)
        else:
            res_ass = [a for a in b.assignments if a.resource_id == rid]
            target_s = min(a.start_datetime for a in res_ass)
            target_e = max(a.end_datetime   for a in res_ass)
        policy = _resolve_policy_for_resource(db, rid)
        if not policy:
            new_segments.append({"resource_id": rid, "start_datetime": target_s, "end_datetime": target_e})
            continue
        unavs = db.query(ResourceUnavailability).filter(
            ResourceUnavailability.resource_id == rid,
            ResourceUnavailability.status == UnavailabilityStatus.approved,
        ).all()
        slots = split_booking_smart(target_s, target_e, policy, unavs)
        if not slots:
            raise ValueError(
                f"Risorsa #{rid}: il range richiesto non contiene orario lavorativo "
                f"(tutto fuori orario, weekend, ferie o festivi)."
            )
        for sl in slots:
            new_segments.append({"resource_id": rid, "start_datetime": sl.start, "end_datetime": sl.end})

    # Conflict check (escludendo gli assignment correnti del booking)
    existing_ids = [a.id for a in b.assignments]
    for seg in new_segments:
        q = db.query(BookingAssignment).join(Booking).filter(
            Booking.tenant_id == current_tenant_id(),
            Booking.status != BookingStatus.cancelled,
            BookingAssignment.resource_id == seg["resource_id"],
            BookingAssignment.start_datetime < seg["end_datetime"],
            BookingAssignment.end_datetime > seg["start_datetime"],
        )
        if existing_ids:
            q = q.filter(~BookingAssignment.id.in_(existing_ids))
        c = q.first()
        if c:
            raise ValueError(
                f"Conflitto risorsa #{seg['resource_id']} {seg['start_datetime']:%Y-%m-%d %H:%M}"
                f"–{seg['end_datetime']:%H:%M} (vs assignment #{c.id})"
            )

    # Replace-all atomico
    for old in list(b.assignments):
        db.delete(old)
    db.flush()
    for seg in new_segments:
        db.add(BookingAssignment(
            booking_id=b.id,
            resource_id=seg["resource_id"],
            start_datetime=seg["start_datetime"],
            end_datetime=seg["end_datetime"],
        ))
    # Aggiorna envelope booking
    b.start_datetime = min(seg["start_datetime"] for seg in new_segments)
    b.end_datetime   = max(seg["end_datetime"]   for seg in new_segments)
    # Il ricalcolo legge b.assignments: senza rilettura vedrebbe ancora
    # gli assignment appena eliminati.
    db.flush()
    db.expire(b, ["assignments"])

    # Recompute cost line + audit
    try:
        from app.services.cost_line_sync import recompute_for_booking
        recompute_for_booking(db, b)
    except Exception as _e:
        logger.warning(f"recompute_for_booking failed in propose_split_booking: {_e}")
    try:
        audit_booking_mutation(
            db, b,
            kind="ai_split",
            summary=f"AI split → {len(new_segments)} segmenti",
            payload={"segments": len(new_segments), "resources": resource_ids},
        )
    except Exception:
        pass
    return {
        "booking_id": b.id,
        "segments_count": len(new_segments),
        "resources_count": len(resource_ids),
        "new_start": b.start_datetime.isoformat(),
        "new_end": b.end_datetime.isoformat(),
    }


@ai_capability("propose_delete_booking")
def _h_propose_delete_booking(db: Session, data: dict) -> dict:
    """Cancella un booking (soft-delete via status=cancelled).

    Payload: {"booking_id": int, "reason"?: str}

    Soft-delete preserva audit + permette undo via cestino. Il backend
    `delete_booking` standard fa la stessa cosa + recompute cost line.
    """
    b = _resolve_booking_for_planning(db, data)
    reason = (data.get("reason") or "").strip() or None
    b.status = BookingStatus.cancelled
    from app.models import BookingState
    b.state = BookingState.cancelled  # v3.5.0-alpha.66.5.1
    if reason:
        existing = b.notes or ""
        b.notes = (existing + ("\n" if existing else "") + f"[AI cancel] {reason}").strip()
    # Recompute cost line (le ore done finiscono al netto)
    try:
        from app.services.cost_line_sync import recompute_for_booking
        recompute_for_booking(db, b)
    except Exception as _e:
        logger.warning(f"recompute_for_booking failed in propose_delete_booking: {_e}")
    # v3.5.0-alpha.51.1 fix A4: log audit (planning.delete_booking lo fa già)
    try:
        db.add(BookingChange(
            booking_id=b.id, kind="ai_delete",
            summary=f"AI cancel" + (f": {reason}" if reason else ""),
            payload={"reason": reason},
        ))
    except Exception:
        pass
    return {"booking_id": b.id, "status": "cancelled", "reason": reason}
