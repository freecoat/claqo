"""Post Monitor — GLOBAL POST CALENDAR: stato avanzamento generico progetti.

Sostituisce la compilazione manuale di POST MONITOR.xlsx (tab GLOBAL POST
CALENDAR). Righe = progetti, colonne = 6 fasi macro, cella = intervallo date +
stato colore, tutto derivato da Job/Booking/JobCostLine esistenti — nessun
campo manuale nuovo, nessuna migrazione.

Design deciso con Matteo il 2026-08-30 (vedi
docs/superpowers/specs/2026-08-30-post-monitor-design.md):
- AGREEMENT omesso (nessun equivalente dati oggi).
- Riprese usa Project.shoot_start/shoot_end diretti (non booking).
- Le altre 5 fasi derivano dal booking via keyword-match sulla "lavorazione"
  (JobCostLine.description se agganciata, altrimenti prima riga di
  Booking.notes — stesso principio di _tlLavorazioneLabel in planning.html,
  qui reimplementato lato server per il rendering server-side della griglia).
- Un booking matcha AL PIU' UNA fase (ordine fisso sotto), mai due, per non
  fare double-count nello stesso booking su piu' colonne.
"""
from datetime import date, datetime
from typing import Optional

PHASES = ["riprese", "editing", "conform", "vfx", "color", "audio_mix"]

# Ordine di match intenzionale: se una lavorazione contiene piu' keyword
# (raro ma possibile, es. "editing e conform"), vince la prima in quest'ordine.
_PHASE_KEYWORDS = [
    ("editing", ("editing", "montaggio")),
    ("conform", ("conform",)),
    ("vfx", ("vfx",)),
    ("color", ("color", "grading")),
    ("audio_mix", ("mix", "doppiaggio", "premix")),
]

# "Montaggio" da solo e' editing video (vince editing nell'ordine sopra), ma
# qualificato come lavorazione audio ("Montaggio audio/dialoghi/suono") va
# classificato audio_mix. Controllato PRIMA del loop ordinato sotto, cosi'
# non serve toccare le keyword di editing (che devono restare intatte per
# non rompere il "montaggio" video semplice).
_AUDIO_MONTAGGIO_PHRASES = ("montaggio audio", "montaggio dialoghi", "montaggio suono")


def _lavorazione_label(booking) -> str:
    """Testo lavorazione del booking: JCL.description se agganciata,
    altrimenti prima riga di Booking.notes (pattern gia' stabilito da
    scripts/fix_booking_notes_label.py: prima riga = label pulita)."""
    cost_line = getattr(booking, "cost_line", None)
    if cost_line is not None and getattr(cost_line, "description", None):
        return cost_line.description
    notes = getattr(booking, "notes", None) or ""
    return notes.split("\n")[0].strip()


def _booking_phase(booking) -> Optional[str]:
    """Fase macro del booking, o None se nessuna keyword matcha."""
    label = _lavorazione_label(booking).lower()
    if not label:
        return None
    if any(phrase in label for phrase in _AUDIO_MONTAGGIO_PHRASES):
        return "audio_mix"
    for phase, keywords in _PHASE_KEYWORDS:
        if any(kw in label for kw in keywords):
            return phase
    return None


def _phase_status(events: list, *, today: Optional[date] = None) -> dict:
    """Stato aggregato di una fase da una lista di eventi (start, end, is_done).

    - empty: nessun evento.
    - planned: tutti non-done E min(start) > oggi (nulla ancora iniziato).
    - in_progress: tutti gli altri casi non-empty/non-done-completo (mix
      done/non-done, o tutti non-done ma gia' iniziati/in ritardo, o oggi
      dentro il range).
    - done: tutti gli eventi hanno is_done=True.
    """
    if today is None:
        today = date.today()
    if not events:
        return {"status": "empty", "start": None, "end": None, "count": 0}

    starts = [e[0] for e in events]
    ends = [e[1] for e in events]
    all_done = all(e[2] for e in events)
    none_done = not any(e[2] for e in events)
    min_start = min(starts)
    max_end = max(ends)

    if all_done:
        status = "done"
    elif none_done and min_start > today:
        status = "planned"
    else:
        status = "in_progress"

    return {
        "status": status,
        "start": min_start.isoformat(),
        "end": max_end.isoformat(),
        "count": len(events),
    }


def grid_metrics(db) -> dict:
    """Griglia progetti (righe) x 6 fasi macro (colonne) per /post-monitor.

    Tenant-scoped (current_tenant_id()), progetti non cestinati, ordinati
    per titolo (coerente con sal_metrics.matrix_metrics). Nessuna
    migrazione: tutto derivato da Project/Job/Booking/JobCostLine esistenti.
    """
    from sqlalchemy.orm import joinedload
    from app.models import Project, Job, Booking, BookingStatus
    from app.context import current_tenant_id

    tid = current_tenant_id()
    today = date.today()

    projects = (
        db.query(Project)
        .options(
            joinedload(Project.client),
            joinedload(Project.jobs).joinedload(Job.bookings).joinedload(Booking.cost_line),
        )
        .filter(Project.tenant_id == tid, Project.deleted_at.is_(None))
        .order_by(Project.title)
        .all()
    )

    rows = []
    for prj in projects:
        events_by_phase = {p: [] for p in PHASES if p != "riprese"}
        for job in (prj.jobs or []):
            for b in (job.bookings or []):
                if b.status == BookingStatus.cancelled:
                    continue
                phase = _booking_phase(b)
                if phase is None:
                    continue
                is_done = (b.execution_status is not None
                           and b.execution_status.value == "done")
                events_by_phase[phase].append(
                    (b.start_datetime.date(), b.end_datetime.date(), is_done)
                )

        cells = {"riprese": _riprese_status(prj, today=today)}
        for phase in PHASES:
            if phase == "riprese":
                continue
            cells[phase] = _phase_status(events_by_phase[phase], today=today)

        rows.append({
            "id": prj.id,
            "code": prj.code,
            "title": prj.title,
            "client_id": prj.client_id,
            "client": prj.client.name if prj.client else None,
            "cells": cells,
        })

    return {"phases": PHASES, "projects": rows}


def _riprese_status(project, *, today: Optional[date] = None) -> dict:
    """Stato fase Riprese da Project.shoot_start/shoot_end diretti (nessun
    booking coinvolto). Stessa quadripartizione di _phase_status ma senza
    execution_status: solo confronto con oggi."""
    if today is None:
        today = date.today()
    start = getattr(project, "shoot_start", None)
    end = getattr(project, "shoot_end", None)
    if start is None and end is None:
        return {"status": "empty", "start": None, "end": None, "count": 0}
    s = start.date() if isinstance(start, datetime) else start
    e = end.date() if isinstance(end, datetime) else end
    if e is not None and e < today:
        status = "done"
    elif s is not None and s > today:
        status = "planned"
    else:
        status = "in_progress"
    return {
        "status": status,
        "start": s.isoformat() if s else None,
        "end": e.isoformat() if e else None,
        "count": 1,
    }
