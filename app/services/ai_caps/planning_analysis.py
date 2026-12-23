"""Capability AI — conflitti, slot liberi, ricorrenze.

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


# ── v3.5.0-alpha.54: Capability planning avanzate ──────────────────

@ai_capability("analyze_conflicts")
def _h_analyze_conflicts(db: Session, data: dict) -> dict:
    """READONLY. Trova conflitti orari nei booking di un periodo
    (default = prossimi 14 giorni) e suggerisce risoluzioni.

    Payload: {"days"?: int (default 14), "project_id"?: int, "department_id"?: int}
    """
    from datetime import datetime as _dt, timedelta as _td
    days = int(data.get("days") or 14)
    project_id = data.get("project_id")
    department_id = data.get("department_id")
    now = now_utc()
    end = now + _td(days=days)
    q = db.query(BookingAssignment).join(Booking).filter(
        Booking.tenant_id == current_tenant_id(),
        Booking.status != BookingStatus.cancelled,
        BookingAssignment.start_datetime < end,
        BookingAssignment.end_datetime > now,
    )
    if project_id:
        q = q.join(Job, Job.id == Booking.job_id).filter(Job.project_id == int(project_id))
    assignments = q.all()
    # Group by resource_id; ordina; trova overlap
    by_res: dict[int, list] = {}
    for a in assignments:
        by_res.setdefault(a.resource_id, []).append(a)
    conflicts = []
    for rid, lst in by_res.items():
        lst.sort(key=lambda x: x.start_datetime)
        # Coppie, non solo vicini: una prenotazione lunga può accavallarsi
        # anche con la terza o la quarta che segue.
        for i, cur in enumerate(lst):
            for nxt in lst[i + 1:]:
                if nxt.start_datetime >= cur.end_datetime:
                    break
                if department_id:
                    res = db.query(Resource).filter(Resource.id == rid, Resource.tenant_id == current_tenant_id()).first()
                    if not res or res.department_id != int(department_id):
                        continue
                res = db.query(Resource).filter(Resource.id == rid, Resource.tenant_id == current_tenant_id()).first()
                conflicts.append({
                    "resource_id": rid,
                    "resource_name": res.name if res else f"#{rid}",
                    "assignment_a_id": cur.id,
                    "booking_a_id": cur.booking_id,
                    "a_start": cur.start_datetime.isoformat(),
                    "a_end": cur.end_datetime.isoformat(),
                    "assignment_b_id": nxt.id,
                    "booking_b_id": nxt.booking_id,
                    "b_start": nxt.start_datetime.isoformat(),
                    "b_end": nxt.end_datetime.isoformat(),
                    "overlap_minutes": int((min(cur.end_datetime, nxt.end_datetime) - nxt.start_datetime).total_seconds() / 60),
                    "suggestion": (
                        f"Sposta booking #{nxt.booking_id} dopo {cur.end_datetime.strftime('%d/%m %H:%M')} "
                        f"oppure cambia risorsa, oppure split del booking #{cur.booking_id}."
                    ),
                })
    return {
        "period_start": now.isoformat(),
        "period_end": end.isoformat(),
        "scope_filter": {"project_id": project_id, "department_id": department_id},
        "conflicts_count": len(conflicts),
        "conflicts": conflicts[:50],  # cap per tener context piccolo
    }


@ai_capability("find_free_slots")
def _h_find_free_slots(db: Session, data: dict) -> dict:
    """READONLY. Cerca slot liberi per una risorsa (o reparto) in un periodo.

    Payload: {
      "resource_id"?: int (alternativa: department_id per cercare su tutte le risorse del reparto),
      "department_id"?: int,
      "duration_minutes": int (durata richiesta),
      "from_date"?: "YYYY-MM-DD" (default oggi),
      "days"?: int (default 7),
      "work_hours_start"?: "HH:MM" (default "09:00"),
      "work_hours_end"?: "HH:MM" (default "18:00"),
    }
    """
    from datetime import datetime as _dt, timedelta as _td, date as _d, time as _t
    duration_min = int(data.get("duration_minutes") or 0)
    if duration_min <= 0:
        raise ValueError("duration_minutes deve essere > 0")
    from_str = data.get("from_date")
    start_d = _d.fromisoformat(from_str) if from_str else _d.today()
    days = int(data.get("days") or 7)
    end_d = start_d + _td(days=days)
    wh_start = data.get("work_hours_start") or "09:00"
    wh_end = data.get("work_hours_end") or "18:00"
    h_s = _t.fromisoformat(wh_start)
    h_e = _t.fromisoformat(wh_end)
    # Risolvi risorse target
    rids: list[int] = []
    if data.get("resource_id"):
        rids = [int(data["resource_id"])]
    elif data.get("department_id"):
        ress = db.query(Resource).filter(
            Resource.department_id == int(data["department_id"]),
            Resource.is_active == True,  # noqa
        ).all()
        rids = [r.id for r in ress]
    else:
        raise ValueError("Specifica resource_id o department_id")
    if not rids:
        return {"slots": [], "reason": "no_resources_in_scope"}
    # Booking esistenti per le risorse target nell'intervallo
    busy_by_res: dict[int, list] = {rid: [] for rid in rids}
    rows = db.query(BookingAssignment).join(Booking).filter(
        Booking.tenant_id == current_tenant_id(),
        Booking.status != BookingStatus.cancelled,
        BookingAssignment.resource_id.in_(rids),
        BookingAssignment.start_datetime < _dt.combine(end_d, h_e),
        BookingAssignment.end_datetime > _dt.combine(start_d, h_s),
    ).all()
    for a in rows:
        busy_by_res.setdefault(a.resource_id, []).append((a.start_datetime, a.end_datetime))
    # Trova slot liberi: scan per giorno × risorsa, salta intervalli busy
    slots = []
    cap = 30  # cap output
    cur_d = start_d
    while cur_d < end_d and len(slots) < cap:
        if cur_d.weekday() >= 5:  # salta sab/dom default
            cur_d += _td(days=1)
            continue
        day_start = _dt.combine(cur_d, h_s)
        day_end = _dt.combine(cur_d, h_e)
        for rid in rids:
            busy = sorted([(s, e) for (s, e) in busy_by_res.get(rid, []) if e > day_start and s < day_end])
            cursor = day_start
            for (b_s, b_e) in busy:
                if b_s > cursor:
                    free_min = int((b_s - cursor).total_seconds() / 60)
                    if free_min >= duration_min:
                        slots.append({
                            "resource_id": rid,
                            "start": cursor.isoformat(),
                            "end": (cursor + _td(minutes=duration_min)).isoformat(),
                            "available_minutes": free_min,
                        })
                        if len(slots) >= cap:
                            break
                cursor = max(cursor, b_e)
            if cursor < day_end and len(slots) < cap:
                free_min = int((day_end - cursor).total_seconds() / 60)
                if free_min >= duration_min:
                    slots.append({
                        "resource_id": rid,
                        "start": cursor.isoformat(),
                        "end": (cursor + _td(minutes=duration_min)).isoformat(),
                        "available_minutes": free_min,
                    })
        cur_d += _td(days=1)
    return {
        "duration_minutes": duration_min,
        "from_date": start_d.isoformat(),
        "to_date": end_d.isoformat(),
        "scope": {"resource_ids": rids, "department_id": data.get("department_id")},
        "slots_count": len(slots),
        "slots": slots,
    }


@ai_capability("compute_recurring_date_range")
def _h_compute_recurring_date_range(db: Session, data: dict) -> dict:
    """READONLY. Calcola start_date+until_date esatti per N giorni lavorativi
    di una serie ricorrente, partendo da anchor_date in forward o backward.
    Festività italiane (e custom tenant) saltate dal conteggio se
    skip_holidays=true (default). Risolve il calcolo manuale che l'AI
    sbagliava su edge case (range che attraversano 2 festività).

    Payload: {
      "anchor_date": "YYYY-MM-DD",
      "working_days_count": int,
      "direction": "forward" | "backward" (default forward),
      "rule": "DAILY" | "WEEKDAYS" (default) | "WEEKENDS" | "MON,WED,FRI",
      "skip_holidays": bool (default true)
    }
    Response: {
      "start_date", "until_date",
      "direction", "rule",
      "working_days_count_requested",
      "working_days_count_actual",
      "calendar_days_count",
      "skipped_holidays": [{"date","name"}],
      "skipped_weekends_count"
    }
    """
    from datetime import date as _d, timedelta as _td
    DAYS = {"MON": 0, "TUE": 1, "WED": 2, "THU": 3, "FRI": 4, "SAT": 5, "SUN": 6}

    anchor_raw = data.get("anchor_date")
    if not anchor_raw:
        raise ValueError("anchor_date obbligatorio (YYYY-MM-DD)")
    try:
        anchor = _d.fromisoformat(str(anchor_raw))
    except Exception:
        raise ValueError(f"anchor_date non valido (atteso YYYY-MM-DD): {anchor_raw!r}")

    try:
        target_n = int(data.get("working_days_count") or 0)
    except (TypeError, ValueError):
        raise ValueError(f"working_days_count non numerico: {data.get('working_days_count')!r}")
    if target_n <= 0:
        raise ValueError("working_days_count deve essere > 0")
    if target_n > 5000:
        raise ValueError("working_days_count > 5000 non supportato (sanity cap)")

    direction = str(data.get("direction") or "forward").lower().strip()
    if direction not in ("forward", "backward"):
        raise ValueError(f"direction non valida: {direction!r} (atteso forward|backward)")

    rule = (data.get("rule") or "WEEKDAYS").upper().strip()
    if rule == "DAILY":
        days = set(range(7))
    elif rule == "WEEKDAYS":
        days = {0, 1, 2, 3, 4}
    elif rule == "WEEKENDS":
        days = {5, 6}
    else:
        try:
            days = {DAYS[d.strip()[:3].upper()] for d in rule.split(",") if d.strip()}
        except KeyError:
            raise ValueError(f"Regola ricorrenza non valida: {rule!r}")
    if not days:
        raise ValueError(f"Regola ricorrenza non valida: {rule!r}")

    skip_holidays = data.get("skip_holidays")
    if skip_holidays is None:
        skip_holidays = True

    # Pre-carica festività su range largo (anchor ± 4 anni) per coprire
    # working_days_count grandi (es. 1000 giorni ≈ 4 anni di lavorazione).
    holidays_map: dict = {}
    if skip_holidays:
        try:
            from app.services.holidays_service import get_effective_holidays_range
            from app.context import current_tenant_id
            from datetime import date as _d2
            year_lo = anchor.year - 4 if direction == "backward" else anchor.year
            year_hi = anchor.year if direction == "backward" else anchor.year + 4
            holidays_map = get_effective_holidays_range(
                db, current_tenant_id(), year_lo, year_hi, resource_id=None,
            )
        except Exception:
            holidays_map = {}
    holidays_set = set(holidays_map.keys())

    # Itera giorno per giorno finché non raggiungo target_n giorni validi.
    step = _td(days=1 if direction == "forward" else -1)
    cur = anchor
    collected: list = []        # date valide (giorni della rule, non-festivi)
    skipped_holidays: list = [] # [{date,name}]
    skipped_weekends = 0
    iter_cap = max(target_n * 30, 366)  # safety: ~30x per coprire festività dense

    iters = 0
    while len(collected) < target_n and iters < iter_cap:
        iters += 1
        weekday = cur.weekday()
        if weekday in days:
            if cur in holidays_set:
                skipped_holidays.append({
                    "date": cur.isoformat(),
                    "name": holidays_map.get(cur) or "Festività",
                })
            else:
                collected.append(cur)
        elif weekday in (5, 6) and weekday not in days:
            skipped_weekends += 1
        cur += step

    if len(collected) < target_n:
        raise ValueError(
            f"Iter cap raggiunto ({iter_cap}) prima di raccogliere {target_n} "
            f"giorni lavorativi. Range sospetto: anchor={anchor}, rule={rule}."
        )

    # collected è in ordine forward o backward — start/until sempre cronologici.
    sd = min(collected)
    ud = max(collected)
    cal_days = (ud - sd).days + 1

    # skipped_holidays in ordine cronologico per UX
    skipped_holidays.sort(key=lambda x: x["date"])

    return {
        "start_date": sd.isoformat(),
        "until_date": ud.isoformat(),
        "direction": direction,
        "rule": rule,
        "working_days_count_requested": target_n,
        "working_days_count_actual": len(collected),
        "calendar_days_count": cal_days,
        "skipped_holidays": skipped_holidays,
        "skipped_holidays_count": len(skipped_holidays),
        "skipped_weekends_count": skipped_weekends,
        "anchor_date": anchor.isoformat(),
    }


@ai_capability("check_recurring_booking_collisions")
def _h_check_recurring_booking_collisions(db: Session, data: dict) -> dict:
    """READONLY. Anticipa festività italiane + ferie/malattie risorse +
    booking esistenti che cadono nel range di una proposta ricorrente.

    Usato dall'AI PRIMA di proporre `propose_recurring_bookings`: se ritorna
    eventi (festività/ferie/conflitti), l'AI presenta la lista all'utente
    e chiede conferma esplicita ("saltiamo questi giorni?" / "cambiamo
    date?") invece di creare silenziosamente.

    Payload: stessa struttura di `propose_recurring_bookings` (resource_ids,
    rule, start_date, until_date, start_time, end_time). NON crea booking.

    Response:
    {
      "working_days_count": int,
      "holidays": [{"date": "YYYY-MM-DD", "name": "Festa della Repubblica"}],
      "unavailabilities": [{"resource_id", "resource_name", "kind",
                            "start_date", "end_date", "reason"}],
      "existing_conflicts": [{"date", "resource_id", "resource_name",
                              "booking_id"}],
      "weekend_count": int,
      "scope": {...}
    }
    """
    from datetime import datetime as _dt, timedelta as _td, date as _d, time as _t
    from app.models import (
        BookingStatus as _BS, BookingAssignment as _BA, Booking as _B,
        Resource as _R, ResourceUnavailability as _RU,
        UnavailabilityStatus as _US,
    )
    DAYS = {"MON": 0, "TUE": 1, "WED": 2, "THU": 3, "FRI": 4, "SAT": 5, "SUN": 6}
    # Parse resource_ids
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
    start_t = _t.fromisoformat(data.get("start_time") or "09:00")
    end_t = _t.fromisoformat(data.get("end_time") or "18:00")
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
    # Festività efficaci nel range (α.172.29 — include custom + per-resource scope)
    holidays_list: list[dict] = []
    try:
        from app.services.holidays_service import get_effective_holidays_range
        from app.context import current_tenant_id
        # Per multi-resource booking ricorrente, scope = tenant-wide
        # (festività comuni a tutte le risorse). Per-resource override gestito
        # in caller separato se serve.
        hol_map = get_effective_holidays_range(
            db, current_tenant_id(), start_d.year, until_d.year, resource_id=None,
        )
        for d_h, name in hol_map.items():
            if start_d <= d_h <= until_d and d_h.weekday() in days:
                holidays_list.append({"date": d_h.isoformat(), "name": name})
    except Exception:
        pass
    # Resource names lookup
    res_rows = db.query(_R).filter(_R.id.in_(rids)).all()
    res_name = {r.id: r.name for r in res_rows}
    # Indisponibilità approvate che intersecano [start_d, until_d]
    unav_rows = db.query(_RU).filter(
        _RU.resource_id.in_(rids),
        _RU.status == _US.approved,
        _RU.start_date <= until_d,
        _RU.end_date >= start_d,
    ).all()
    unavailabilities: list[dict] = []
    for u in unav_rows:
        unavailabilities.append({
            "resource_id": u.resource_id,
            "resource_name": res_name.get(u.resource_id, f"#{u.resource_id}"),
            "kind": u.kind.value if hasattr(u.kind, "value") else str(u.kind),
            "start_date": u.start_date.isoformat(),
            "end_date": u.end_date.isoformat(),
            "reason": u.reason or "",
        })
    # Booking esistenti su queste risorse nel range
    range_start = _dt.combine(start_d, _t(0, 0))
    range_end = _dt.combine(until_d, _t(23, 59))
    existing = db.query(_BA).join(_B).filter(
        _B.status != _BS.cancelled,
        _BA.resource_id.in_(rids),
        _BA.start_datetime < range_end,
        _BA.end_datetime > range_start,
    ).all()
    existing_conflicts: list[dict] = []
    for a in existing:
        cur = a.start_datetime.date()
        # Solo se cade in giorno della regola
        if cur.weekday() in days and start_d <= cur <= until_d:
            existing_conflicts.append({
                "date": cur.isoformat(),
                "resource_id": a.resource_id,
                "resource_name": res_name.get(a.resource_id, f"#{a.resource_id}"),
                "booking_id": a.booking_id,
            })
    # Working days totali (matching rule, esclusi holiday)
    cur = start_d
    working_days = 0
    weekend_count = 0
    holidays_set = {_d.fromisoformat(h["date"]) for h in holidays_list}
    while cur <= until_d:
        if cur.weekday() in days:
            if cur not in holidays_set:
                working_days += 1
        elif cur.weekday() in (5, 6):
            weekend_count += 1
        cur += _td(days=1)
    return {
        "working_days_count": working_days,
        "weekend_count": weekend_count,
        "holidays": holidays_list,
        "unavailabilities": unavailabilities,
        "existing_conflicts": existing_conflicts,
        "scope": {
            "resource_ids": rids,
            "start_date": start_d.isoformat(),
            "until_date": until_d.isoformat(),
            "rule": rule,
        },
    }
