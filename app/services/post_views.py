"""Post Monitor v2 — F5: viste Sale, Personale, Audio (v3.5.0-alpha.172.328).

Le tre viste del vecchio file di agosto (`POST MONITOR.xlsx`), ricavate dai
dati di Claqo invece che scritte a mano:

- **Sale**: per sala (risorsa di tipo studio) e semestre — giorni utili
  (lun-ven meno festivi), lavorati (giorni con prenotazioni di progetto),
  festivi lavorati (sabato, domenica, festivi con prenotazioni), manutenzione
  (prenotazioni di manutenzione o indisponibilità approvate della sala, nei
  giorni utili non lavorati), persi (giorni utili già passati né lavorati né
  in manutenzione), liberi (giorni utili da oggi in poi ancora liberi).
- **Personale**: persona × settimana → progetti (dalle prenotazioni), più
  lavori interni e assenze approvate.
- **Audio**: progetti con fasi audio (reparto "A" del catalogo) nel periodo:
  sale usate e turni per sala, inizio/fine mix, produzione, regia, mixer.

Prenotazioni contate: non annullate e non "non svolte".
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Optional

from sqlalchemy.orm import Session

from app.services.post_board import Catalog, _days, booking_label, monday

_PERSON_TYPES = ("person_internal", "person_freelance", "person")
_INTERNAL_LABEL = {"internal_maintenance": "Manutenzione", "internal_research": "R&D",
                   "internal_training": "Formazione"}
_ABSENCE_LABEL = {"vacation": "Ferie", "sick": "Malattia", "holiday": "Festività", "permit_rol": "Permesso",
                  "recovery": "Recupero", "other": "Assenza"}


def _val(v):
    return v.value if hasattr(v, "value") else v


def _assignments(db: Session, tid: int, resource_ids: list, lo: date, hi: date):
    """(assignment, booking, project_id) delle risorse nel periodo [lo, hi]."""
    from sqlalchemy.orm import joinedload
    from app.models import Booking, BookingAssignment, BookingStatus, BookingState, Job
    if not resource_ids:
        return []
    start = datetime.combine(lo, datetime.min.time())
    end = datetime.combine(hi + timedelta(days=1), datetime.min.time())
    q = (db.query(BookingAssignment, Booking, Job.project_id)
         .join(Booking, Booking.id == BookingAssignment.booking_id)
         .outerjoin(Job, (Job.id == Booking.job_id) & (Job.tenant_id == tid))
         .options(joinedload(Booking.cost_line))
         .filter(Booking.tenant_id == tid, BookingAssignment.resource_id.in_(resource_ids),
                 Booking.status != BookingStatus.cancelled,
                 Booking.state.notin_([BookingState.cancelled, BookingState.not_done]),
                 BookingAssignment.start_datetime < end, BookingAssignment.end_datetime > start))
    return q.all()


def _absences(db: Session, tid: int, resource_ids: list, lo: date, hi: date):
    from app.models import Resource, ResourceUnavailability, UnavailabilityStatus
    if not resource_ids:
        return []
    return (db.query(ResourceUnavailability)
            .join(Resource, Resource.id == ResourceUnavailability.resource_id)
            .filter(Resource.tenant_id == tid, ResourceUnavailability.resource_id.in_(resource_ids),
                    ResourceUnavailability.status == UnavailabilityStatus.approved,
                    ResourceUnavailability.start_date <= hi, ResourceUnavailability.end_date >= lo).all())


def phase_of(cat: Catalog, label: str) -> Optional[str]:
    """Fase di una prenotazione: mappa della lavagna; se l'etichetta non è in
    mappa, la prima parola se è il nome di una fase ("Mix 5.1" → MIX).
    Le etichette escluse dalla mappa restano senza fase."""
    ph, why = cat.map_label(label)
    if ph or why != "unmapped" or not label:
        return ph
    toks = cat.parse(label.split("/")[0])
    return toks[0].get("phase") if toks else None


def _dept_names(db: Session, tid: int) -> dict:
    from app.models import Department
    return {d.id: d.name for d in db.query(Department).filter(Department.tenant_id == tid).all()}


def _resources(db: Session, tid: int, types) -> list:
    from app.models import Resource, ResourceType
    return (db.query(Resource).filter(Resource.tenant_id == tid, Resource.is_active == True,  # noqa: E712
                                      Resource.type.in_([ResourceType(t) for t in types])).all())


def _sort_key(dept_names: dict):
    return lambda r: ((dept_names.get(r.department_id) or "~").lower(), (r.name or "").lower())


# ── Sale ─────────────────────────────────────────────────────

def _semesters(year: int):
    return [("H1", date(year, 1, 1), date(year, 6, 30)), ("H2", date(year, 7, 1), date(year, 12, 31))]


def rooms(db: Session, tid: int, year: int, *, today: Optional[date] = None) -> dict:
    from app.services.holidays_service import get_effective_holidays
    today = today or date.today()
    lo, hi = date(year, 1, 1), date(year, 12, 31)
    holidays = get_effective_holidays(db, tid, year)
    dept = _dept_names(db, tid)
    studios = sorted(_resources(db, tid, ("studio",)), key=_sort_key(dept))
    ids = [r.id for r in studios]
    worked = defaultdict(set)
    maint = defaultdict(set)
    for a, b, _pid in _assignments(db, tid, ids, lo, hi):
        target = maint if _val(b.kind) == "internal_maintenance" else worked
        if _val(b.kind) in ("internal_research", "internal_training"):
            target = worked
        target[a.resource_id].update(_days(a.start_datetime, a.end_datetime, lo, hi))
    for u in _absences(db, tid, ids, lo, hi):
        if _val(u.kind) == "holiday":
            continue
        d = max(u.start_date, lo)
        while d <= min(u.end_date, hi):
            maint[u.resource_id].add(d)
            d += timedelta(days=1)
    rows = []
    for r in studios:
        sems = {}
        for key, s, e in _semesters(year):
            useful, hol = set(), 0
            d = s
            while d <= e:
                if d.weekday() < 5:
                    if d in holidays:
                        hol += 1
                    else:
                        useful.add(d)
                d += timedelta(days=1)
            w = {d for d in worked[r.id] if s <= d <= e}
            work_useful = w & useful
            m = (maint[r.id] & useful) - w
            free = useful - w - m
            sems[key] = {
                "useful": len(useful), "worked": len(work_useful), "holiday_worked": len(w - useful),
                "holidays": hol, "maintenance": len(m),
                "lost": sum(1 for d in free if d < today), "free": sum(1 for d in free if d >= today),
                "occupancy": round(100 * len(work_useful) / len(useful)) if useful else 0,
            }
        rows.append({"id": r.id, "name": r.name, "department": dept.get(r.department_id), "role": r.role,
                     "semesters": sems})
    return {"year": year, "rooms": rows,
            "holidays": sorted(({"date": d.isoformat(), "name": n} for d, n in holidays.items()),
                               key=lambda x: x["date"])}


# ── Personale ────────────────────────────────────────────────

def people(db: Session, tid: int, w_from: date, w_to: date) -> dict:
    from app.models import Project
    w_from, w_to = monday(w_from), monday(w_to)
    if w_to < w_from:
        w_from, w_to = w_to, w_from
    if (w_to - w_from).days > 7 * 60:
        w_to = w_from + timedelta(days=7 * 60)
    hi = w_to + timedelta(days=6)
    weeks = []
    w = w_from
    while w <= w_to:
        weeks.append(w)
        w += timedelta(days=7)
    cat = Catalog(db, tid)
    dept = _dept_names(db, tid)
    persons = sorted(_resources(db, tid, _PERSON_TYPES), key=_sort_key(dept))
    ids = [r.id for r in persons]
    # rid → week → key → {label, kind, days, color, project_id}
    grid = defaultdict(lambda: defaultdict(dict))
    rows_q = _assignments(db, tid, ids, w_from, hi)
    pids = {pid for _a, _b, pid in rows_q if pid}
    projects = {p.id: p for p in db.query(Project).filter(Project.tenant_id == tid, Project.id.in_(pids)).all()} \
        if pids else {}
    for a, b, pid in rows_q:
        kind = _val(b.kind)
        if pid and pid in projects:
            p = projects[pid]
            key, label, typ = f"p{pid}", p.title or p.code, "project"
        elif kind in _INTERNAL_LABEL:
            key, label, typ, p = kind, _INTERNAL_LABEL[kind], "internal", None
        else:
            continue
        ph = phase_of(cat, booking_label(b)) if p else None
        color = cat.by_name[ph].color if ph else None
        for d in _days(a.start_datetime, a.end_datetime, w_from, hi):
            wk = monday(d)
            it = grid[a.resource_id][wk].setdefault(key, {"label": label, "kind": typ, "days": set(),
                                                         "project_id": pid if p else None, "code": p.code if p else None,
                                                         "phases": defaultdict(int)})
            it["days"].add(d)
            if ph:
                it["phases"][ph] += 1
    for u in _absences(db, tid, ids, w_from, hi):
        k = _val(u.kind)
        d = max(u.start_date, w_from)
        while d <= min(u.end_date, hi):
            if d.weekday() < 5:
                it = grid[u.resource_id][monday(d)].setdefault(
                    "abs_" + k, {"label": _ABSENCE_LABEL.get(k, "Assenza"), "kind": "absence", "days": set(),
                                 "project_id": None, "code": None, "phases": {}})
                it["days"].add(d)
            d += timedelta(days=1)
    out_rows = []
    for r in persons:
        cells = {}
        for wk, items in grid.get(r.id, {}).items():
            lst = []
            for it in items.values():
                main = max(it["phases"].items(), key=lambda x: x[1])[0] if it["phases"] else None
                lst.append({"label": it["label"], "kind": it["kind"], "days": len(it["days"]),
                            "project_id": it["project_id"], "code": it["code"], "phase": main,
                            "color": cat.by_name[main].color if main else None})
            lst.sort(key=lambda x: ({"project": 0, "internal": 1, "absence": 2}[x["kind"]], -x["days"],
                                    (x["label"] or "").lower()))
            cells[wk.isoformat()] = lst
        out_rows.append({"id": r.id, "name": r.name, "role": r.role, "department": dept.get(r.department_id),
                         "freelance": _val(r.type) == "person_freelance", "cells": cells,
                         "active": bool(cells)})
    return {"weeks": [w.isoformat() for w in weeks], "today_week": monday(date.today()).isoformat(),
            "people": out_rows}


# ── Audio ────────────────────────────────────────────────────

def audio(db: Session, tid: int, d_from: date, d_to: date) -> dict:
    from sqlalchemy.orm import joinedload
    from app.models import Booking, BookingAssignment, BookingStatus, BookingState, Job, PostBoardCell, Project
    from app.services.post_sheet import people_by_project
    if d_to < d_from:
        d_from, d_to = d_to, d_from
    if (d_to - d_from).days > 800:
        d_to = d_from + timedelta(days=800)
    cat = Catalog(db, tid)
    audio_phases = {p.name for p in cat.phases if (p.department or "").upper() == "A"}
    start = datetime.combine(d_from, datetime.min.time())
    end = datetime.combine(d_to + timedelta(days=1), datetime.min.time())
    q = (db.query(Booking, Job.project_id).join(Job, Job.id == Booking.job_id)
         .options(joinedload(Booking.cost_line),
                  joinedload(Booking.assignments).joinedload(BookingAssignment.resource))
         .filter(Booking.tenant_id == tid, Job.tenant_id == tid, Booking.status != BookingStatus.cancelled,
                 Booking.state.notin_([BookingState.cancelled, BookingState.not_done]),
                 Booking.start_datetime < end, Booking.end_datetime > start))
    data = defaultdict(lambda: {"mix": set(), "phases": defaultdict(set), "rooms": defaultdict(set),
                                "people": defaultdict(set)})
    for b, pid in q.all():
        ph = phase_of(cat, booking_label(b))
        if ph not in audio_phases:
            continue
        rec = data[pid]
        for a in b.assignments:
            ds = set(_days(a.start_datetime, a.end_datetime, d_from, d_to))
            if not ds:
                continue
            rec["phases"][ph] |= ds
            if ph == "MIX":
                rec["mix"] |= ds
            res = a.resource
            if res is None or res.tenant_id != tid:
                continue
            if _val(res.type) == "studio":
                rec["rooms"][res.name] |= ds
            elif _val(res.type) in _PERSON_TYPES:
                rec["people"][res.name] |= ds
    # celle scritte a mano con fasi audio (progetti senza prenotazioni audio)
    manual_mix = defaultdict(list)
    for c in db.query(PostBoardCell).filter(PostBoardCell.tenant_id == tid,
                                            PostBoardCell.week_start >= monday(d_from),
                                            PostBoardCell.week_start <= d_to).all():
        phs = {t.get("phase") for t in cat.parse(c.text) if not t.get("forecast")}
        if phs & audio_phases:
            manual_mix[c.project_id].append((c.week_start, "MIX" in phs))
    pids = set(data) | set(manual_mix)
    projects = {p.id: p for p in db.query(Project).options(joinedload(Project.client))
                .filter(Project.tenant_id == tid, Project.id.in_(pids), Project.deleted_at.is_(None)).all()} \
        if pids else {}
    people_sheet = people_by_project(db, tid, list(projects))
    rows = []
    for pid, p in projects.items():
        rec = data.get(pid)
        mix_days = sorted(rec["mix"]) if rec else []
        all_days = sorted(set().union(*rec["phases"].values())) if rec and rec["phases"] else []
        src = "booking"
        if not all_days and manual_mix.get(pid):
            src = "board"
            wk = sorted(w for w, _ in manual_mix[pid])
            mx = sorted(w for w, is_mix in manual_mix[pid] if is_mix)
            all_days = [wk[0], wk[-1] + timedelta(days=4)]
            mix_days = [mx[0], mx[-1] + timedelta(days=4)] if mx else []
        span = mix_days or all_days
        roles = people_sheet.get(pid, {})
        mixers = [x["label"] for x in roles.get("mixer", [])] or (sorted(rec["people"]) if rec else [])
        rows.append({
            "project_id": pid, "code": p.code, "title": p.title,
            "project_type": _val(p.project_type), "client": p.client.name if p.client else None,
            "director": p.director, "mixer": mixers[:4], "post_spv": [x["label"] for x in roles.get("post_spv", [])],
            "mix_start": span[0].isoformat() if span else None, "mix_end": span[-1].isoformat() if span else None,
            "only_mix": bool(mix_days), "source": src,
            "rooms": {k: len(v) for k, v in sorted(rec["rooms"].items())} if rec else {},
            "phases": {k: len(v) for k, v in rec["phases"].items()} if rec else {},
        })
    rows.sort(key=lambda r: (r["mix_start"] or "9999", (r["title"] or "").lower()))
    room_names = sorted({k for r in rows for k in r["rooms"]})
    totals = {k: sum(r["rooms"].get(k, 0) for r in rows) for k in room_names}
    return {"from": d_from.isoformat(), "to": d_to.isoformat(), "rooms": room_names, "totals": totals,
            "projects": rows, "phases": sorted(audio_phases, key=lambda n: cat.order.get(n, 999))}
