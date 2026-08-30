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
