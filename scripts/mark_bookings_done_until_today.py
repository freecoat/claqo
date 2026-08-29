"""
Marca come 'done' tutti i booking dei job importati (Planning PME 29 ago 2026)
con start_datetime <= oggi. Serve a Matteo per testare cost report ed extra
billing con dati reali maturati.
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from datetime import date, datetime

JOB_CODES = [
    "FUME26-J008", "ART25-J009", "KTCE25-J010", "KTCE25-J020", "SCZ26Mad_MM-J011",
    "PP_IIF25-J012", "ISIDE26-J013", "SOPRAV25-J014", "DELF26-J015",
    "NUPM25-J016", "OCEAN25-J017", "ALBERI23-J018", "DOVE26-J019",
]

if __name__ == "__main__":
    from app.database import SessionLocal
    from app.models import Job, Booking, BookingState
    from app.services.booking_state import apply_state_to_booking
    from app.services.cost_line_sync import recompute_for_booking

    db = SessionLocal()
    today = date(2026, 8, 29)
    try:
        jobs = db.query(Job).filter(Job.code.in_(JOB_CODES)).all()
        job_ids = [j.id for j in jobs]
        bookings = db.query(Booking).filter(
            Booking.job_id.in_(job_ids),
            Booking.state != BookingState.cancelled,
        ).all()
        n = 0
        for b in bookings:
            if b.start_datetime and b.start_datetime.date() <= today:
                apply_state_to_booking(b, BookingState.done)
                try:
                    recompute_for_booking(db, b)
                except Exception as e:
                    print(f"  [warn] recompute booking {b.id} failed: {e}")
                n += 1
        db.commit()
        print(f"{n} booking marcati 'done' su {len(bookings)} totali nei job importati.")
    finally:
        db.close()
