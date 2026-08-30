"""Post Monitor — service post_monitor: fasi derivate da booking/JCL esistenti.

DB in-memory. Costruisce Project/Job/Booking (con/senza JCL collegata, con/senza
notes) per verificare il matching keyword->fase e il calcolo stato/colore cella.
"""
import pytest
from datetime import datetime, timedelta

from app.services import post_monitor


def _project(db, *, code="PM-1", title="Progetto Test", shoot_start=None, shoot_end=None):
    from app.models import Client, Project
    cli = Client(tenant_id=1, name="ACME")
    db.add(cli); db.flush()
    prj = Project(
        tenant_id=1, code=code, title=title, client_id=cli.id,
        shoot_start=shoot_start, shoot_end=shoot_end,
    )
    db.add(prj); db.flush()
    return prj


def _job(db, prj, *, code="J-1"):
    from app.models import Job
    job = Job(tenant_id=1, code=code, title="Job " + code,
              project_id=prj.id, client_id=prj.client_id)
    db.add(job); db.flush()
    return job


def _jcl(db, job, *, desc):
    from app.models import JobCostLine
    jcl = JobCostLine(
        tenant_id=1, job_id=job.id, description=desc, unit="hr",
        quantity_quoted=1.0, unit_price=100.0,
    )
    db.add(jcl); db.flush()
    return jcl


def _booking(db, job, *, start, end, cost_line=None, notes=None,
             status=None, execution=None):
    from app.models import Booking, BookingStatus, BookingExecutionStatus
    if status is None:
        status = BookingStatus.confirmed
    if execution is None:
        execution = BookingExecutionStatus.planned
    b = Booking(
        tenant_id=1, job_id=job.id,
        job_cost_line_id=(cost_line.id if cost_line else None),
        start_datetime=start, end_datetime=end,
        status=status, execution_status=execution, notes=notes,
    )
    db.add(b); db.flush()
    db.refresh(b)
    return b


# ── _booking_phase: matching keyword da JCL.description o Booking.notes ──

def test_booking_phase_from_jcl_description(db):
    prj = _project(db)
    job = _job(db, prj)
    jcl = _jcl(db, job, desc="Color grading SDR")
    b = _booking(db, job, start=datetime(2026, 3, 1), end=datetime(2026, 3, 1, 8),
                 cost_line=jcl)
    assert post_monitor._booking_phase(b) == "color"


def test_booking_phase_from_notes_fallback(db):
    prj = _project(db)
    job = _job(db, prj)
    b = _booking(db, job, start=datetime(2026, 3, 1), end=datetime(2026, 3, 1, 8),
                 notes="Conforming\nnota libera qui")
    assert post_monitor._booking_phase(b) == "conform"


def test_booking_phase_no_match_returns_none(db):
    prj = _project(db)
    job = _job(db, prj)
    b = _booking(db, job, start=datetime(2026, 3, 1), end=datetime(2026, 3, 1, 8),
                 notes="Riunione produzione")
    assert post_monitor._booking_phase(b) is None


def test_booking_phase_priority_editing_before_conform(db):
    """Se il testo matcha piu' keyword, vince l'ordine editing->conform->vfx->color->audio_mix."""
    prj = _project(db)
    job = _job(db, prj)
    jcl = _jcl(db, job, desc="Editing e conform")
    b = _booking(db, job, start=datetime(2026, 3, 1), end=datetime(2026, 3, 1, 8),
                 cost_line=jcl)
    assert post_monitor._booking_phase(b) == "editing"
