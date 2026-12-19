"""Riallinea lo stato straordinario dei booking esistenti (α.172.378, fase 3b).

Prima dell'α.172.378:
- la pausa pranzo (fra fine mattina e inizio pomeriggio) contava come fuori
  orario, quindi un booking 9–18 spostato in planning finiva "straordinario in
  attesa" anche se era una giornata normale;
- lo straordinario veniva segnalato solo spostando un booking in planning, non
  creandolo o modificandolo: molti booking fuori orario sono rimasti "none".

Ora le ore fuori orario si fatturano solo con straordinario approvato. Questo
servizio:
- porta a "none" i booking pending che non hanno ore fuori orario;
- porta a "pending" i booking "none" che ne hanno (senza notifiche: l'elenco
  serve a chi approva);
- con apply, ricalcola le righe job dei booking svolti toccati.
I booking "approved" e "rejected" non cambiano.
"""
from __future__ import annotations

from sqlalchemy.orm import Session, selectinload

from app.models import Booking, BookingAssignment, BookingExecutionStatus, BookingOvertimeStatus, BookingStatus
from app.services.cost_line_sync import booking_outside_hours, recompute_for_booking


def recheck_overtime(db: Session, apply: bool = False) -> dict:
    rows = (
        db.query(Booking)
        .options(selectinload(Booking.assignments).selectinload(BookingAssignment.resource))
        .filter(Booking.status != BookingStatus.cancelled)
        .all()
    )
    to_none, to_pending = [], []
    for b in rows:
        st = b.overtime_status
        if st not in (BookingOvertimeStatus.none, BookingOvertimeStatus.pending, None):
            continue
        outside = booking_outside_hours(db, b)
        item = {
            "booking_id": b.id, "job_id": b.job_id,
            "start": b.start_datetime.isoformat() if b.start_datetime else None,
            "end": b.end_datetime.isoformat() if b.end_datetime else None,
            "outside_hours": round(outside, 2),
            "done": b.execution_status == BookingExecutionStatus.done,
        }
        if st == BookingOvertimeStatus.pending and outside <= 1e-6:
            to_none.append(item)
            if apply:
                b.overtime_status = BookingOvertimeStatus.none
        elif st in (BookingOvertimeStatus.none, None) and outside > 1e-6:
            to_pending.append(item)
            if apply:
                b.overtime_status = BookingOvertimeStatus.pending
    recomputed = 0
    if apply:
        db.flush()
        # le ore fatturabili dei booking svolti cambiano (pausa tolta, fuori
        # orario non approvato escluso): ricalcolo tutte le righe con booking svolti
        seen = set()
        for b in rows:
            if b.execution_status == BookingExecutionStatus.done and b.job_cost_line_id \
                    and b.job_cost_line_id not in seen:
                seen.add(b.job_cost_line_id)
                if recompute_for_booking(db, b) is not None:
                    recomputed += 1
    return {
        "checked": len(rows),
        "pending_to_none": to_none,
        "none_to_pending": to_pending,
        "cost_lines_recomputed": recomputed,
        "applied": apply,
    }
