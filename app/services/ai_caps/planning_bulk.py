"""Capability AI — booking ricorrenti e operazioni in blocco.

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
from app.services.ai_caps.planning import _assert_jcl_not_locked, _assert_no_blocking_slice  # noqa: E402


@ai_capability("propose_recurring_bookings")
def _h_propose_recurring_bookings(db: Session, data: dict) -> dict:
    """MUTATION. Crea una serie ricorrente di booking dal lunedì al venerdì
    (o regola custom). Atomic per occorrenza, conflict check on each.

    Payload: {
      "job_id": int,
      "job_cost_line_id"?: int,
      "resource_id": int,
      "rule": "DAILY" | "WEEKDAYS" | "WEEKENDS" | csv giorni "MON,WED,FRI",
      "start_date": "YYYY-MM-DD",
      "until_date": "YYYY-MM-DD",
      "start_time": "HH:MM",
      "end_time": "HH:MM",
      "title"?: str,
    }
    """
    from datetime import datetime as _dt, timedelta as _td, date as _d, time as _t
    from app.models import BookingKind
    DAYS = {"MON": 0, "TUE": 1, "WED": 2, "THU": 3, "FRI": 4, "SAT": 5, "SUN": 6}

    # v3.5.0-alpha.172.15 — Resolver job_id robusto:
    # Accetta job_id diretto OPPURE quote_id/quote_number/project_id (fallback)
    # per evitare allucinazione "Job #4" su number che è Quote/Project id.
    # v3.5.0-alpha.172.25 — Resolver esteso: se l'AI passa solo
    # job_cost_line_id (caso comune dopo che ha visto LAVORAZIONI DEI JOB nel
    # context), deriviamo job_id dalla JCL stessa. La JCL è univoca → 1 solo job.
    job_id = data.get("job_id")
    if not job_id:
        from app.models import Quote as _Q, Project as _P
        # Fallback 0: job_cost_line_id → JCL.job_id
        jcl_hint = data.get("job_cost_line_id")
        if jcl_hint:
            jcl_row = db.query(JobCostLine).filter(JobCostLine.id == int(jcl_hint)).first()
            if jcl_row and jcl_row.job_id:
                job_id = jcl_row.job_id
        # Fallback 1: quote_id
        qid = data.get("quote_id")
        if not job_id and qid:
            q = db.query(_Q).filter(_Q.id == int(qid)).first()
            if q and q.job:
                job_id = q.job.id
        # Fallback 2: quote_number
        if not job_id and data.get("quote_number"):
            q = db.query(_Q).filter(_Q.number == str(data["quote_number"])).first()
            if q and q.job:
                job_id = q.job.id
        # Fallback 3: project_id (prendi job approved più recente)
        if not job_id and data.get("project_id"):
            j = (db.query(Job)
                 .filter(Job.project_id == int(data["project_id"]),
                         Job.status.in_([JobStatus.approved, JobStatus.active]))
                 .order_by(Job.id.desc()).first())
            if j:
                job_id = j.id
        if not job_id:
            raise ValueError(
                "job non risolto. Passa job_cost_line_id (lavorazione), "
                "quote_id o project_id."
            )
    # v3.5.0-alpha.172.17 — Multi-resource: 1 booking con N assignments
    # invece di N booking separati (evita doppia rendicontazione CR).
    # Back-compat: accetta `resource_id` singolo OR `resource_ids` array.
    rids_in = data.get("resource_ids")
    if rids_in is None:
        rid_single = int(data.get("resource_id") or 0)
        rids = [rid_single] if rid_single else []
    else:
        if not isinstance(rids_in, list):
            raise ValueError("resource_ids deve essere un array")
        rids = [int(r) for r in rids_in if r]
    if not rids:
        raise ValueError("resource_id o resource_ids obbligatorio")
    start_d = _d.fromisoformat(data["start_date"])
    until_d = _d.fromisoformat(data["until_date"])
    start_t = _t.fromisoformat(data["start_time"])
    end_t = _t.fromisoformat(data["end_time"])
    if end_t <= start_t:
        raise ValueError("end_time deve essere > start_time (overnight non supportato)")
    rule = (data.get("rule") or "WEEKDAYS").upper().strip()
    if rule == "DAILY":
        days = set(range(7))
    elif rule == "WEEKDAYS":
        days = {0, 1, 2, 3, 4}
    elif rule == "WEEKENDS":
        days = {5, 6}
    else:
        days = {DAYS[d.strip()[:3].upper()] for d in rule.split(",") if d.strip()}
    if not days:
        raise ValueError(f"Regola ricorrenza non valida: {rule}")
    # v3.5.0-alpha.172.26 — Skip festività nazionali (default ON).
    # AI Copilot non aveva visibilità su 2 giugno / 25 aprile / ecc → creava
    # booking nel giorno festivo. Set `skip_holidays=False` per disattivare.
    skip_holidays = data.get("skip_holidays")
    if skip_holidays is None:
        skip_holidays = True
    holidays_set = set()
    if skip_holidays:
        try:
            # α.172.29 — usa effective holidays (include custom tenant + nazionali)
            from app.services.holidays_service import get_effective_holidays_range
            from app.context import current_tenant_id
            hol_map = get_effective_holidays_range(
                db, current_tenant_id(), start_d.year, until_d.year, resource_id=None,
            )
            holidays_set = set(hol_map.keys())
        except Exception:
            holidays_set = set()
    job = db.query(Job).filter(Job.id == int(job_id)).first()
    if not job:
        raise ValueError(f"Job #{job_id} non trovato")
    for _rid in rids:
        if not db.query(Resource).filter(Resource.id == _rid, Resource.tenant_id == current_tenant_id()).first():
            raise ValueError(f"Risorsa #{_rid} non trovata")

    # v3.5.0-alpha.172.17 — HARD-BLOCK booking project senza JCL.
    # I booking kind=project DEVONO essere associati a una lavorazione (JCL)
    # del job, altrimenti il cost report non li attribuisce e si crea "lavoro
    # fantasma". UI normale lo richiede già, AI bypassava il check.
    jcl_id = data.get("job_cost_line_id")
    if not jcl_id:
        raise ValueError(
            f"job_cost_line_id obbligatorio per booking kind=project. "
            f"Scegli una lavorazione del Job #{job.id} ({job.code}) dal context "
            f"(sezione JOB ATTIVI mostra le voci) o passa quote_line_id."
        )
    # Verifica JCL coerente col job
    _jcl = db.query(JobCostLine).filter(JobCostLine.id == int(jcl_id)).first()
    if not _jcl or _jcl.job_id != job.id:
        raise ValueError(
            f"JobCostLine #{jcl_id} non appartiene al Job #{job.id}. "
            f"Scegli una JCL del job corretto."
        )

    title = (data.get("title") or "").strip() or f"Ricorrente {rule.lower()}"

    # v3.5.0-alpha.172.74 — smart_split + overtime warning.
    # smart_split=True: ogni risorsa-giorno produce N slot (mattina+pomeriggio)
    # invece di 1 monolitico, sfruttando WorkingHoursPolicy.morning/afternoon.
    # Riusa split_booking_smart già testato dall'endpoint UI POST /api/bookings.
    smart_split = bool(data.get("smart_split") or False)

    # Pre-carica policy per ogni risorsa (per smart_split + warning OT).
    # v3.5.0-alpha.172.77 (Bundle B0) — usa _resolve_policy_for_resource (helper
    # condiviso col path manual UI POST /api/bookings): se la risorsa NON ha
    # working_hours_policy_id, fallback alla policy DEFAULT del tenant.
    # Prima del fix: il check `if r.working_hours_policy_id` saltava il fallback,
    # producendo policies_by_rid={}, smart_split silently no-op (1 slot monolitico
    # 9-18), daily_hours_effective=presence (9h) anziché slot policy (8h netti
    # con pausa), overtime_warning errato. Allineato a _h_propose_split_booking
    # che già usava lo stesso helper.
    policies_by_rid: dict = {}
    if smart_split:
        from app.routers.planning import _resolve_policy_for_resource
        for _rid in rids:
            pol = _resolve_policy_for_resource(db, _rid)
            if pol:
                policies_by_rid[_rid] = pol

    # Calcolo ore effettive standard per giorno (per overtime warning).
    # Senza smart_split: end - start (orario "presenza" continuativo).
    # Con smart_split: durata slot policy (al netto pausa pranzo).
    daily_hours_raw = (
        _dt.combine(_d.today(), end_t) - _dt.combine(_d.today(), start_t)
    ).total_seconds() / 3600.0
    daily_hours_effective = daily_hours_raw
    lunch_break_minutes: int = 0
    if smart_split and policies_by_rid:
        # Usa prima policy come riferimento per pausa "tipica"
        _ref_pol = next(iter(policies_by_rid.values()))
        if _ref_pol.morning_start and _ref_pol.morning_end:
            mor = (_dt.combine(_d.today(), _ref_pol.morning_end)
                   - _dt.combine(_d.today(), _ref_pol.morning_start)).total_seconds() / 3600.0
        else:
            mor = 0.0
        if _ref_pol.afternoon_start and _ref_pol.afternoon_end:
            aft = (_dt.combine(_d.today(), _ref_pol.afternoon_end)
                   - _dt.combine(_d.today(), _ref_pol.afternoon_start)).total_seconds() / 3600.0
            lunch_break_minutes = int(round((
                _dt.combine(_d.today(), _ref_pol.afternoon_start)
                - _dt.combine(_d.today(), _ref_pol.morning_end)
            ).total_seconds() / 60.0))
        else:
            aft = 0.0
        daily_hours_effective = mor + aft

    # Overtime warning: soglia 8h (CCNL standard). Calcolo informativo, NON blocca.
    overtime_threshold_hours = 8.0
    overtime_warning = None
    if daily_hours_effective > overtime_threshold_hours + 0.001:
        overtime_warning = {
            "daily_hours_effective": round(daily_hours_effective, 2),
            "daily_hours_presence": round(daily_hours_raw, 2),
            "lunch_break_minutes": lunch_break_minutes,
            "threshold_hours": overtime_threshold_hours,
            "excess_hours_per_day": round(daily_hours_effective - overtime_threshold_hours, 2),
            "smart_split_applied": smart_split,
            "message": (
                f"⚠️ Ore lavorate effettive {round(daily_hours_effective, 2)}h/giorno "
                f"> soglia standard {int(overtime_threshold_hours)}h → ogni giornata "
                f"genera {round(daily_hours_effective - overtime_threshold_hours, 2)}h "
                f"di straordinario. "
                + ("(pausa pranzo già sottratta)" if smart_split else
                   "Considera pausa pranzo (smart_split) oppure restringi l'orario.")
            ),
        }

    created = []
    skipped_conflict = []
    skipped_holiday = []
    cur_d = start_d
    while cur_d <= until_d:
        if cur_d.weekday() in days:
            # v3.5.0-alpha.172.26 — skip festività nazionali (Italian holidays)
            if cur_d in holidays_set:
                skipped_holiday.append(cur_d.isoformat())
                cur_d += _td(days=1)
                continue
            ns = _dt.combine(cur_d, start_t)
            ne = _dt.combine(cur_d, end_t)

            # v3.5.0-alpha.172.74 — costruisci assignments giornalieri.
            # Senza smart_split: 1 assignment/risorsa con range completo.
            # Con smart_split: N assignment/risorsa, uno per slot policy
            # (es. 9-13 + 14-18 con pausa 13-14).
            assignments_for_day: list[dict] = []  # [{rid, start, end}, ...]
            if smart_split:
                from app.services.working_hours import split_booking_smart as _split_smart
                for _rid in rids:
                    pol = policies_by_rid.get(_rid)
                    if not pol:
                        # Risorsa senza policy → slot intero (no split possibile)
                        assignments_for_day.append({"rid": _rid, "start": ns, "end": ne})
                        continue
                    slots = _split_smart(ns, ne, pol, unavailabilities=None)
                    if not slots:
                        # Range fuori orario policy → fallback slot intero
                        # (l'utente ha esplicitato 9-18, rispettiamo intento)
                        assignments_for_day.append({"rid": _rid, "start": ns, "end": ne})
                    else:
                        for sl in slots:
                            assignments_for_day.append({"rid": _rid, "start": sl.start, "end": sl.end})
            else:
                for _rid in rids:
                    assignments_for_day.append({"rid": _rid, "start": ns, "end": ne})

            # conflict check su tutti gli assignments del giorno (qualunque risorsa)
            conflict = db.query(BookingAssignment).join(Booking).filter(
                Booking.status != BookingStatus.cancelled,
                BookingAssignment.resource_id.in_(rids),
                BookingAssignment.start_datetime < ne,
                BookingAssignment.end_datetime > ns,
            ).first()
            if conflict:
                skipped_conflict.append(cur_d.isoformat())
                cur_d += _td(days=1)
                continue
            from app.models import BookingState as _BSt
            # 1 SOLO booking per occorrenza, con N assignments (1 o più per risorsa
            # se smart_split). Envelope = min(start)..max(end) di tutti gli assignments.
            env_start = min(a["start"] for a in assignments_for_day)
            env_end = max(a["end"] for a in assignments_for_day)
            b = Booking(
                tenant_id=current_tenant_id(), job_id=job.id,
                start_datetime=env_start, end_datetime=env_end,
                status=BookingStatus.confirmed, kind=BookingKind.project,
                job_cost_line_id=int(jcl_id),
                state=_BSt.confirmed,
                notes=title if title else None,
            )
            db.add(b); db.flush()
            for a in assignments_for_day:
                db.add(BookingAssignment(
                    booking_id=b.id, resource_id=a["rid"],
                    start_datetime=a["start"], end_datetime=a["end"],
                ))
            try:
                db.add(BookingChange(
                    booking_id=b.id, kind="ai_create_recurring",
                    summary=f"AI recurring create ({rule}, {cur_d}, {len(rids)} risorse"
                            + (f", smart_split×{len(assignments_for_day)}" if smart_split else "")
                            + ")",
                    payload={"rule": rule, "date": cur_d.isoformat(),
                             "resource_ids": rids, "smart_split": smart_split,
                             "assignments_count": len(assignments_for_day)},
                ))
            except Exception:
                pass
            created.append({"booking_id": b.id, "date": cur_d.isoformat(),
                            "assignments_count": len(assignments_for_day)})
        cur_d += _td(days=1)
    out = {
        "rule": rule, "start_date": start_d.isoformat(), "until_date": until_d.isoformat(),
        "created_count": len(created),
        "skipped_conflicts_count": len(skipped_conflict),
        "skipped_holidays_count": len(skipped_holiday),
        "created": created[:20],
        "skipped_conflicts": skipped_conflict[:20],
        "skipped_holidays": skipped_holiday[:20],
        "smart_split_applied": smart_split,
        "daily_hours_effective": round(daily_hours_effective, 2),
        "lunch_break_minutes": lunch_break_minutes,
    }
    if overtime_warning:
        out["overtime_warning"] = overtime_warning
    return out


@ai_capability("propose_bulk_move")
def _h_propose_bulk_move(db: Session, data: dict) -> dict:
    """MUTATION. Sposta N booking di un delta uniforme. Conflict check
    cross-batch (escludendo gli stessi booking della transazione).

    Payload: {"booking_ids": [int], "shift_minutes": int}
    """
    from datetime import timedelta as _td
    bids_raw = data.get("booking_ids") or []
    if not bids_raw or not isinstance(bids_raw, list):
        raise ValueError("booking_ids deve essere una lista non vuota")
    bids = [int(x) for x in bids_raw]
    sm = int(data.get("shift_minutes") or 0)
    if sm == 0:
        raise ValueError("shift_minutes = 0, niente da fare")

    bookings = db.query(Booking).filter(
        Booking.id.in_(bids),
        Booking.tenant_id == current_tenant_id(),
        Booking.status != BookingStatus.cancelled,
    ).all()
    if not bookings:
        raise ValueError("Nessun booking valido in booking_ids")

    # Verifica JCL non locked per ognuno + slice lock granulare
    for b in bookings:
        _assert_jcl_not_locked(db, b)
        _assert_no_blocking_slice(db, b)  # v3.5.0-alpha.59

    delta = _td(minutes=sm)
    aids_set = set()
    for b in bookings:
        for a in b.assignments:
            aids_set.add(a.id)

    # Conflict check escludendo aids della transazione
    for b in bookings:
        for a in b.assignments:
            ns = a.start_datetime + delta
            ne = a.end_datetime + delta
            c = db.query(BookingAssignment).join(Booking).filter(
                Booking.status != BookingStatus.cancelled,
                ~BookingAssignment.id.in_(aids_set),
                BookingAssignment.resource_id == a.resource_id,
                BookingAssignment.start_datetime < ne,
                BookingAssignment.end_datetime > ns,
            ).first()
            if c:
                raise ValueError(
                    f"Conflitto: booking #{b.id} su risorsa #{a.resource_id} "
                    f"({ns.strftime('%d/%m %H:%M')}→{ne.strftime('%H:%M')}) "
                    f"overlap con assignment #{c.id} (booking #{c.booking_id})"
                )

    # Applica
    for b in bookings:
        for a in b.assignments:
            a.start_datetime = a.start_datetime + delta
            a.end_datetime = a.end_datetime + delta
        b.start_datetime = min(a.start_datetime for a in b.assignments)
        b.end_datetime = max(a.end_datetime for a in b.assignments)
        try:
            from app.services.cost_line_sync import recompute_for_booking
            recompute_for_booking(db, b)
        except Exception as _e:
            logger.warning(f"recompute_for_booking failed in bulk_move: {_e}")
        try:
            db.add(BookingChange(
                booking_id=b.id, kind="ai_bulk_move",
                summary=f"AI bulk move ({sm:+d}min)",
                payload={"shift_minutes": sm},
            ))
        except Exception:
            pass

    return {
        "shifted_minutes": sm,
        "moved_count": len(bookings),
        "moved_booking_ids": [b.id for b in bookings],
    }


@ai_capability("propose_bulk_booking_status_change")
def _h_propose_bulk_booking_status_change(db: Session, data: dict) -> dict:
    """MUTATION. Cambia stato di N booking (BookingState canonico).
    Tipico: portare a 'done' la prima metà di una serie ricorrente.

    Selezione: `booking_ids` (lista esplicita) OPPURE `filter` (criteri
    job/project/resource + range date + current_state). Mutuamente esclusivi.

    Per-booking: skip se locked da slice billed o JCL in_batch (loggato come
    failed con motivo human-readable). I restanti procedono. Se new_state=done
    triggera recompute_for_booking (aggiorna maturato JCL).

    Payload: {
      "booking_ids"?: [int],
      "filter"?: {
         "job_id"?: int, "project_id"?: int, "resource_id"?: int,
         "date_from"?: "YYYY-MM-DD", "date_to"?: "YYYY-MM-DD",
         "current_state"?: "tentative|confirmed|in_progress|done|not_done"
      },
      "new_state": "tentative|confirmed|in_progress|done|not_done",
      "note"?: str
    }
    """
    from datetime import date as _d, datetime as _dt, time as _t
    from app.models import BookingState
    from app.services.booking_state import apply_state_to_booking, state_label

    # --- Validate new_state
    ns_raw = data.get("new_state")
    if not ns_raw:
        raise ValueError("new_state obbligatorio (tentative|confirmed|in_progress|done|not_done)")
    try:
        target_state = BookingState(str(ns_raw).strip().lower())
    except ValueError:
        raise ValueError(
            f"new_state non valido: {ns_raw!r}. Ammessi: tentative, confirmed, "
            f"in_progress, done, not_done."
        )
    if target_state == BookingState.cancelled:
        raise ValueError(
            "Per cancellare booking usa la capability dedicata (soft-delete), "
            "non propose_bulk_booking_status_change."
        )

    note = (data.get("note") or "").strip()
    if target_state == BookingState.not_done and not note:
        raise ValueError(
            "Per new_state='not_done' il parametro `note` è OBBLIGATORIO "
            "(motivo del non-fatto, va in audit + UI)."
        )

    # --- Resolve booking_ids (o via lista esplicita o via filter)
    bids_raw = data.get("booking_ids")
    filter_in = data.get("filter")
    if bids_raw and filter_in:
        raise ValueError("Passa `booking_ids` OPPURE `filter`, non entrambi.")
    if not bids_raw and not filter_in:
        raise ValueError("Passa `booking_ids` (lista) o `filter` (criteri).")

    q = db.query(Booking).filter(
        Booking.tenant_id == current_tenant_id(),
        Booking.status != BookingStatus.cancelled,
    )

    if bids_raw:
        if not isinstance(bids_raw, list) or not bids_raw:
            raise ValueError("booking_ids deve essere una lista non vuota")
        try:
            bids = [int(x) for x in bids_raw]
        except (TypeError, ValueError):
            raise ValueError("booking_ids: tutti gli elementi devono essere interi")
        if len(bids) > 200:
            raise ValueError(f"Limite 200 booking per chiamata superato ({len(bids)})")
        q = q.filter(Booking.id.in_(bids))
    else:
        # filter mode
        if not isinstance(filter_in, dict):
            raise ValueError("`filter` deve essere un oggetto")
        f_job = filter_in.get("job_id")
        f_project = filter_in.get("project_id")
        f_resource = filter_in.get("resource_id")
        f_from = filter_in.get("date_from")
        f_to = filter_in.get("date_to")
        f_state = filter_in.get("current_state")
        if not any([f_job, f_project, f_resource]):
            raise ValueError(
                "filter: almeno uno tra job_id, project_id, resource_id è "
                "obbligatorio (per sanity — evita match accidentale tenant-wide)."
            )
        if f_job:
            q = q.filter(Booking.job_id == int(f_job))
        if f_project:
            jids = [j.id for j in db.query(Job).filter(Job.project_id == int(f_project)).all()]
            if not jids:
                raise ValueError(f"Progetto #{f_project}: nessun job trovato")
            q = q.filter(Booking.job_id.in_(jids))
        if f_resource:
            try:
                rid = int(f_resource)
            except (TypeError, ValueError):
                raise ValueError(f"filter.resource_id non numerico: {f_resource!r}")
            booking_ids_for_res = [
                a.booking_id for a in
                db.query(BookingAssignment).filter(BookingAssignment.resource_id == rid).all()
            ]
            if not booking_ids_for_res:
                raise ValueError(f"Risorsa #{rid}: nessun booking trovato")
            q = q.filter(Booking.id.in_(booking_ids_for_res))
        if f_from:
            try:
                d_from = _d.fromisoformat(str(f_from))
            except Exception:
                raise ValueError(f"filter.date_from non valido: {f_from!r}")
            q = q.filter(Booking.start_datetime >= _dt.combine(d_from, _t(0, 0)))
        if f_to:
            try:
                d_to = _d.fromisoformat(str(f_to))
            except Exception:
                raise ValueError(f"filter.date_to non valido: {f_to!r}")
            q = q.filter(Booking.start_datetime <= _dt.combine(d_to, _t(23, 59, 59)))
        if f_state:
            try:
                cur_state_enum = BookingState(str(f_state).strip().lower())
            except ValueError:
                raise ValueError(
                    f"filter.current_state non valido: {f_state!r}. Ammessi: "
                    f"tentative, confirmed, in_progress, done, not_done."
                )
            q = q.filter(Booking.state == cur_state_enum)

    bookings = q.order_by(Booking.start_datetime.asc()).all()
    if not bookings:
        raise ValueError("Nessun booking matcha la selezione")
    if len(bookings) > 200:
        raise ValueError(
            f"Selezione produce {len(bookings)} booking — limite 200 per chiamata. "
            f"Restringi `filter` (es. aggiungi date_from/date_to)."
        )

    # --- Apply per booking: skip se locked, altrimenti cambia stato
    changed: list = []
    skipped_locked: list = []
    skipped_in_batch: list = []
    skipped_already: list = []
    target_value = target_state.value

    for b in bookings:
        if b.state == target_state:
            skipped_already.append({"booking_id": b.id, "reason": f"già {target_value}"})
            continue
        # Slice locked? (JCL billed/paid con periodo che copre questo booking)
        try:
            from app.services.billing_slice_guard import find_blocking_slice, slice_lock_message
            sl = find_blocking_slice(db, b)
            if sl is not None:
                skipped_locked.append({
                    "booking_id": b.id,
                    "reason": slice_lock_message(sl),
                })
                continue
        except Exception:
            pass
        # JCL in batch di approvazione?
        if b.job_cost_line_id:
            jcl = db.query(JobCostLine).filter(JobCostLine.id == b.job_cost_line_id).first()
            if jcl and jcl.billing_status == JCLBillingStatus.in_batch:
                skipped_in_batch.append({
                    "booking_id": b.id,
                    "reason": (
                        f"JCL #{jcl.id} in BillingBatch di approvazione — "
                        f"il manager deve approvare/annullare prima."
                    ),
                })
                continue

        old_state_str = b.state.value if hasattr(b.state, "value") else str(b.state)
        apply_state_to_booking(b, target_state)
        if target_state == BookingState.not_done:
            b.not_done_reason = note
        else:
            b.not_done_reason = None

        # Recompute maturato se done (vedi planning.bulk_edit pattern α.66.5.1)
        if target_state == BookingState.done and b.job_cost_line_id:
            try:
                from app.services.cost_line_sync import recompute_for_booking
                recompute_for_booking(db, b)
            except Exception as _e:
                logger.warning(f"recompute_for_booking failed in bulk_status #{b.id}: {_e}")

        # Audit log
        try:
            db.add(BookingChange(
                booking_id=b.id,
                kind="ai_bulk_status_change",
                summary=f"AI bulk status: {old_state_str} → {target_value}" + (f" ({note})" if note else ""),
                payload={"old_state": old_state_str, "new_state": target_value, "note": note or None},
            ))
        except Exception:
            pass

        changed.append({"booking_id": b.id, "old_state": old_state_str, "new_state": target_value})

    return {
        "new_state": target_value,
        "new_state_label": state_label(target_state),
        "selected_count": len(bookings),
        "changed_count": len(changed),
        "skipped_locked_count": len(skipped_locked),
        "skipped_in_batch_count": len(skipped_in_batch),
        "skipped_already_count": len(skipped_already),
        "changed": changed[:50],
        "skipped_locked": skipped_locked[:20],
        "skipped_in_batch": skipped_in_batch[:20],
        "skipped_already": skipped_already[:20],
    }


# ── v3.5.0-alpha.172.78 (Bundle A1+A2) — Bulk split + bulk delete ──
# Shared selection helper riusato da bulk_split + bulk_delete.
# Stessa semantica filter di propose_bulk_booking_status_change.
def _resolve_bookings_for_bulk(db: Session, data: dict) -> list:
    """Risolvi una lista di Booking da `booking_ids` OPPURE `filter`.

    Stesso contratto di propose_bulk_booking_status_change (per coerenza
    cross-capability). Limite hard 200 booking. Raise ValueError con
    messaggio human-readable per AI.
    """
    from datetime import date as _d, datetime as _dt, time as _t
    from app.models import BookingState
    bids_raw = data.get("booking_ids")
    filter_in = data.get("filter")
    if bids_raw and filter_in:
        raise ValueError("Passa `booking_ids` OPPURE `filter`, non entrambi.")
    if not bids_raw and not filter_in:
        raise ValueError("Passa `booking_ids` (lista) o `filter` (criteri).")

    q = db.query(Booking).filter(
        Booking.tenant_id == current_tenant_id(),
        Booking.status != BookingStatus.cancelled,
    )
    if bids_raw:
        if not isinstance(bids_raw, list) or not bids_raw:
            raise ValueError("booking_ids deve essere una lista non vuota")
        try:
            bids = [int(x) for x in bids_raw]
        except (TypeError, ValueError):
            raise ValueError("booking_ids: tutti gli elementi devono essere interi")
        if len(bids) > 200:
            raise ValueError(f"Limite 200 booking per chiamata superato ({len(bids)})")
        q = q.filter(Booking.id.in_(bids))
    else:
        if not isinstance(filter_in, dict):
            raise ValueError("`filter` deve essere un oggetto")
        f_job = filter_in.get("job_id")
        f_project = filter_in.get("project_id")
        f_resource = filter_in.get("resource_id")
        f_from = filter_in.get("date_from")
        f_to = filter_in.get("date_to")
        f_state = filter_in.get("current_state")
        if not any([f_job, f_project, f_resource]):
            raise ValueError(
                "filter: almeno uno tra job_id, project_id, resource_id è "
                "obbligatorio (evita match accidentale tenant-wide)."
            )
        if f_job:
            q = q.filter(Booking.job_id == int(f_job))
        if f_project:
            jids = [j.id for j in db.query(Job).filter(Job.project_id == int(f_project)).all()]
            if not jids:
                raise ValueError(f"Progetto #{f_project}: nessun job trovato")
            q = q.filter(Booking.job_id.in_(jids))
        if f_resource:
            try:
                rid = int(f_resource)
            except (TypeError, ValueError):
                raise ValueError(f"filter.resource_id non numerico: {f_resource!r}")
            booking_ids_for_res = [
                a.booking_id for a in
                db.query(BookingAssignment).filter(BookingAssignment.resource_id == rid).all()
            ]
            if not booking_ids_for_res:
                raise ValueError(f"Risorsa #{rid}: nessun booking trovato")
            q = q.filter(Booking.id.in_(booking_ids_for_res))
        if f_from:
            try:
                d_from = _d.fromisoformat(str(f_from))
            except Exception:
                raise ValueError(f"filter.date_from non valido: {f_from!r}")
            q = q.filter(Booking.start_datetime >= _dt.combine(d_from, _t(0, 0)))
        if f_to:
            try:
                d_to = _d.fromisoformat(str(f_to))
            except Exception:
                raise ValueError(f"filter.date_to non valido: {f_to!r}")
            q = q.filter(Booking.start_datetime <= _dt.combine(d_to, _t(23, 59, 59)))
        if f_state:
            try:
                cur_state_enum = BookingState(str(f_state).strip().lower())
            except ValueError:
                raise ValueError(
                    f"filter.current_state non valido: {f_state!r}. Ammessi: "
                    f"tentative, confirmed, in_progress, done, not_done."
                )
            q = q.filter(Booking.state == cur_state_enum)

    bookings = q.order_by(Booking.start_datetime.asc()).all()
    if not bookings:
        raise ValueError("Nessun booking matcha la selezione")
    if len(bookings) > 200:
        raise ValueError(
            f"Selezione produce {len(bookings)} booking — limite 200 per chiamata. "
            f"Restringi `filter` (es. aggiungi date_from/date_to)."
        )
    return bookings


@ai_capability("propose_bulk_split_booking")
def _h_propose_bulk_split_booking(db: Session, data: dict) -> dict:
    """MUTATION. Re-splitta N booking esistenti in singolo Apply.

    Utile dopo cambio WHP, festività aggiunte, o quando AI ha creato
    serie monolitica e l'utente vuole spezzare con pausa pranzo.

    Selezione: `booking_ids` OPPURE `filter` (stessa semantica di
    propose_bulk_booking_status_change). Per ogni booking applica la
    stessa logica di `propose_split_booking` (atomico per booking).

    Skip granulare: slice locked, JCL in_batch, assignment vuoti.
    Conflict per-booking → loggato come failed (i restanti procedono).

    Payload: {
      "booking_ids"?: [int],
      "filter"?: {...},
    }
    """
    from datetime import datetime as _dt
    from app.models import BookingAssignment, ResourceUnavailability, UnavailabilityStatus
    from app.services.working_hours import split_booking_smart
    from app.services.booking_mutate import audit_booking_mutation
    from app.routers.planning import _resolve_policy_for_resource
    from app.services.billing_slice_guard import find_blocking_slice, slice_lock_message

    bookings = _resolve_bookings_for_bulk(db, data)
    split_ok: list = []
    skipped_locked: list = []
    skipped_in_batch: list = []
    skipped_no_assign: list = []
    failed: list = []

    for b in bookings:
        # Skip slice locked
        try:
            sl = find_blocking_slice(db, b)
            if sl is not None:
                skipped_locked.append({"booking_id": b.id, "reason": slice_lock_message(sl)})
                continue
        except Exception:
            pass
        # Skip JCL in_batch
        if b.job_cost_line_id:
            jcl = db.query(JobCostLine).filter(JobCostLine.id == b.job_cost_line_id).first()
            if jcl and jcl.billing_status == JCLBillingStatus.in_batch:
                skipped_in_batch.append({
                    "booking_id": b.id,
                    "reason": f"JCL #{jcl.id} in BillingBatch di approvazione",
                })
                continue
        if not b.assignments:
            skipped_no_assign.append({"booking_id": b.id, "reason": "nessun assignment da splittare"})
            continue

        resource_ids = sorted({a.resource_id for a in b.assignments})
        new_segments: list = []
        try:
            for rid in resource_ids:
                res_ass = [a for a in b.assignments if a.resource_id == rid]
                target_s = min(a.start_datetime for a in res_ass)
                target_e = max(a.end_datetime for a in res_ass)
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
                    raise ValueError(f"Risorsa #{rid}: range fuori orario lavorativo")
                for sl_ in slots:
                    new_segments.append({"resource_id": rid, "start_datetime": sl_.start, "end_datetime": sl_.end})

            # Conflict check escludendo current assignments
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
                        f"Conflitto risorsa #{seg['resource_id']} "
                        f"{seg['start_datetime']:%Y-%m-%d %H:%M}–{seg['end_datetime']:%H:%M} "
                        f"(vs assignment #{c.id})"
                    )

            # Apply: replace-all
            for old in list(b.assignments):
                db.delete(old)
            db.flush()
            for seg in new_segments:
                db.add(BookingAssignment(
                    booking_id=b.id, resource_id=seg["resource_id"],
                    start_datetime=seg["start_datetime"], end_datetime=seg["end_datetime"],
                ))
            b.start_datetime = min(seg["start_datetime"] for seg in new_segments)
            b.end_datetime = max(seg["end_datetime"] for seg in new_segments)
            db.flush()
            db.expire(b, ["assignments"])  # il ricalcolo deve vedere i nuovi segmenti

            try:
                from app.services.cost_line_sync import recompute_for_booking
                recompute_for_booking(db, b)
            except Exception as _e:
                logger.warning(f"recompute_for_booking failed in bulk_split #{b.id}: {_e}")
            try:
                audit_booking_mutation(
                    db, b, kind="ai_bulk_split",
                    summary=f"AI bulk split → {len(new_segments)} segmenti",
                    payload={"segments": len(new_segments), "resources": resource_ids},
                )
            except Exception:
                pass

            split_ok.append({
                "booking_id": b.id,
                "segments_count": len(new_segments),
                "resources_count": len(resource_ids),
            })
        except ValueError as ve:
            failed.append({"booking_id": b.id, "reason": str(ve)})
        except Exception as exc:
            failed.append({"booking_id": b.id, "reason": f"errore inatteso: {exc}"})

    return {
        "selected_count": len(bookings),
        "split_count": len(split_ok),
        "skipped_locked_count": len(skipped_locked),
        "skipped_in_batch_count": len(skipped_in_batch),
        "skipped_no_assign_count": len(skipped_no_assign),
        "failed_count": len(failed),
        "split": split_ok[:50],
        "skipped_locked": skipped_locked[:20],
        "skipped_in_batch": skipped_in_batch[:20],
        "skipped_no_assign": skipped_no_assign[:20],
        "failed": failed[:20],
    }


@ai_capability("propose_bulk_delete_booking")
def _h_propose_bulk_delete_booking(db: Session, data: dict) -> dict:
    """MUTATION. Soft-delete N booking in singolo Apply (status=cancelled).

    Selezione: `booking_ids` OPPURE `filter` (stessa semantica di
    propose_bulk_booking_status_change). Soft-delete recuperabile da
    cestino. Recompute cost line per ognuno (i done escono dal maturato).

    Skip granulare: slice locked, JCL in_batch, già cancellati.

    Payload: {
      "booking_ids"?: [int],
      "filter"?: {...},
      "reason"?: str (motivo applicato a tutti)
    }
    """
    from app.models import BookingState
    from app.services.billing_slice_guard import find_blocking_slice, slice_lock_message

    bookings = _resolve_bookings_for_bulk(db, data)
    reason = (data.get("reason") or "").strip() or None
    cancelled: list = []
    skipped_locked: list = []
    skipped_in_batch: list = []

    for b in bookings:
        # Skip slice locked
        try:
            sl = find_blocking_slice(db, b)
            if sl is not None:
                skipped_locked.append({"booking_id": b.id, "reason": slice_lock_message(sl)})
                continue
        except Exception:
            pass
        # Skip JCL in_batch
        if b.job_cost_line_id:
            jcl = db.query(JobCostLine).filter(JobCostLine.id == b.job_cost_line_id).first()
            if jcl and jcl.billing_status == JCLBillingStatus.in_batch:
                skipped_in_batch.append({
                    "booking_id": b.id,
                    "reason": f"JCL #{jcl.id} in BillingBatch di approvazione",
                })
                continue

        b.status = BookingStatus.cancelled
        b.state = BookingState.cancelled
        if reason:
            existing = b.notes or ""
            b.notes = (existing + ("\n" if existing else "") + f"[AI bulk cancel] {reason}").strip()
        try:
            from app.services.cost_line_sync import recompute_for_booking
            recompute_for_booking(db, b)
        except Exception as _e:
            logger.warning(f"recompute_for_booking failed in bulk_delete #{b.id}: {_e}")
        try:
            db.add(BookingChange(
                booking_id=b.id, kind="ai_bulk_delete",
                summary=f"AI bulk cancel" + (f": {reason}" if reason else ""),
                payload={"reason": reason},
            ))
        except Exception:
            pass
        cancelled.append({"booking_id": b.id})

    return {
        "selected_count": len(bookings),
        "cancelled_count": len(cancelled),
        "skipped_locked_count": len(skipped_locked),
        "skipped_in_batch_count": len(skipped_in_batch),
        "cancelled": cancelled[:100],
        "skipped_locked": skipped_locked[:20],
        "skipped_in_batch": skipped_in_batch[:20],
        "reason": reason,
    }
