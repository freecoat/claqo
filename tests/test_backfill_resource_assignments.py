"""v3.5.0-alpha.172.319 — backfill JobResourceAssignment all'avvio.

L'INSERT grezzo non valorizzava created_at (NOT NULL): falliva a ogni avvio
appena un booking citava una risorsa non assegnata al job.
"""
from sqlalchemy import text

from app.database import engine
from app.main import _backfill_resource_assignments


def _missing_pairs(conn):
    return conn.execute(text("""
        SELECT DISTINCT b.job_id, ba.resource_id
        FROM booking_assignments ba
        JOIN bookings b ON b.id = ba.booking_id
        WHERE b.job_id IS NOT NULL
          AND NOT EXISTS (
            SELECT 1 FROM job_resource_assignments j
            WHERE j.job_id = b.job_id AND j.resource_id = ba.resource_id)
    """)).fetchall()


def test_backfill_rebuilds_missing_assignment_with_created_at():
    with engine.begin() as conn:
        pair = conn.execute(text("""
            SELECT b.job_id, ba.resource_id
            FROM booking_assignments ba JOIN bookings b ON b.id = ba.booking_id
            WHERE b.job_id IS NOT NULL LIMIT 1
        """)).first()
        if pair is None:
            # DB senza booking: crea il minimo indispensabile
            job_id = conn.execute(text("SELECT id FROM jobs LIMIT 1")).scalar()
            res_id = conn.execute(text("SELECT id FROM resources LIMIT 1")).scalar()
            assert job_id and res_id, "servono almeno un job e una risorsa nel DB di test"
            conn.execute(text("""
                INSERT INTO bookings (tenant_id, job_id, start_datetime, end_datetime,
                                      status, kind, created_at)
                VALUES (1, :j, '2026-01-05 10:00:00', '2026-01-05 12:00:00',
                        'confirmed', 'project', '2026-01-01 00:00:00')
            """), {"j": job_id})
            bid = conn.execute(text("SELECT max(id) FROM bookings")).scalar()
            conn.execute(text("""
                INSERT INTO booking_assignments (booking_id, resource_id,
                                                 start_datetime, end_datetime)
                VALUES (:b, :r, '2026-01-05 10:00:00', '2026-01-05 12:00:00')
            """), {"b": bid, "r": res_id})
            pair = (job_id, res_id)
        job_id, res_id = pair
        conn.execute(text(
            "DELETE FROM job_resource_assignments WHERE job_id=:j AND resource_id=:r"),
            {"j": job_id, "r": res_id})
        assert (job_id, res_id) in [tuple(r) for r in _missing_pairs(conn)]

    _backfill_resource_assignments()

    with engine.begin() as conn:
        row = conn.execute(text(
            "SELECT created_at FROM job_resource_assignments WHERE job_id=:j AND resource_id=:r"),
            {"j": job_id, "r": res_id}).first()
        assert row is not None and row[0] is not None
        assert _missing_pairs(conn) == []
