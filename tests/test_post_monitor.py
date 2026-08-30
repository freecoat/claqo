"""Post Monitor — service post_monitor: fasi derivate da booking/JCL esistenti.

DB in-memory. Costruisce Project/Job/Booking (con/senza JCL collegata, con/senza
notes) per verificare il matching keyword->fase e il calcolo stato/colore cella.
"""
import pytest
from datetime import date, datetime, timedelta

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


def test_booking_phase_montaggio_audio_is_audio_mix(db):
    """'Montaggio audio' (e varianti dialoghi/suono) e' lavorazione audio,
    non deve essere rubata dalla keyword generica 'montaggio' di editing."""
    prj = _project(db)
    job = _job(db, prj)
    jcl = _jcl(db, job, desc="Montaggio audio")
    b = _booking(db, job, start=datetime(2026, 3, 1), end=datetime(2026, 3, 1, 8),
                 cost_line=jcl)
    assert post_monitor._booking_phase(b) == "audio_mix"


def test_booking_phase_plain_montaggio_is_still_editing(db):
    """Regressione: 'Montaggio' semplice (senza qualificatore audio) resta
    editing (montaggio video)."""
    prj = _project(db)
    job = _job(db, prj)
    jcl = _jcl(db, job, desc="Montaggio")
    b = _booking(db, job, start=datetime(2026, 3, 1), end=datetime(2026, 3, 1, 8),
                 cost_line=jcl)
    assert post_monitor._booking_phase(b) == "editing"


def test_booking_phase_priority_editing_before_conform(db):
    """Se il testo matcha piu' keyword, vince l'ordine editing->conform->vfx->color->audio_mix."""
    prj = _project(db)
    job = _job(db, prj)
    jcl = _jcl(db, job, desc="Editing e conform")
    b = _booking(db, job, start=datetime(2026, 3, 1), end=datetime(2026, 3, 1, 8),
                 cost_line=jcl)
    assert post_monitor._booking_phase(b) == "editing"


# ── _phase_status: stato aggregato da lista di eventi (start, end, is_done) ──

def test_phase_status_empty_no_events():
    result = post_monitor._phase_status([], today=date(2026, 6, 1))
    assert result == {"status": "empty", "start": None, "end": None, "count": 0}


def test_phase_status_planned_all_future():
    events = [(date(2026, 7, 1), date(2026, 7, 5), False)]
    result = post_monitor._phase_status(events, today=date(2026, 6, 1))
    assert result["status"] == "planned"
    assert result["start"] == "2026-07-01"
    assert result["end"] == "2026-07-05"
    assert result["count"] == 1


def test_phase_status_in_progress_overdue_not_done():
    """Tutti non-done ma min_date <= oggi -> in corso (non 'pianificata' per
    sempre se qualcuno dimentica di marcare done)."""
    events = [(date(2026, 5, 1), date(2026, 5, 5), False)]
    result = post_monitor._phase_status(events, today=date(2026, 6, 1))
    assert result["status"] == "in_progress"


def test_phase_status_in_progress_mixed_done():
    events = [
        (date(2026, 5, 1), date(2026, 5, 3), True),
        (date(2026, 5, 4), date(2026, 5, 6), False),
    ]
    result = post_monitor._phase_status(events, today=date(2026, 6, 1))
    assert result["status"] == "in_progress"
    assert result["start"] == "2026-05-01"
    assert result["end"] == "2026-05-06"
    assert result["count"] == 2


def test_phase_status_done_all_done():
    events = [
        (date(2026, 3, 1), date(2026, 3, 3), True),
        (date(2026, 3, 4), date(2026, 3, 6), True),
    ]
    result = post_monitor._phase_status(events, today=date(2026, 6, 1))
    assert result["status"] == "done"


# ── grid_metrics: griglia progetti x fasi ──
from app.context import set_tenant_id


def test_grid_metrics_riprese_from_project_dates(db):
    set_tenant_id(1)
    prj = _project(db, code="PM-2", shoot_start=date(2026, 1, 1), shoot_end=date(2026, 1, 10))
    grid = post_monitor.grid_metrics(db)
    row = next(p for p in grid["projects"] if p["code"] == "PM-2")
    assert row["cells"]["riprese"]["status"] == "done"  # entrambe passate rispetto a "oggi" reale
    assert row["cells"]["editing"]["status"] == "empty"  # nessun booking


def test_grid_metrics_phase_from_bookings(db):
    set_tenant_id(1)
    prj = _project(db, code="PM-3")
    job = _job(db, prj)
    jcl = _jcl(db, job, desc="Color grading HDR")
    _booking(db, job, start=datetime(2026, 3, 1), end=datetime(2026, 3, 1, 8),
             cost_line=jcl, execution=None)
    grid = post_monitor.grid_metrics(db)
    row = next(p for p in grid["projects"] if p["code"] == "PM-3")
    assert row["cells"]["color"]["count"] == 1
    assert row["cells"]["vfx"]["status"] == "empty"


def test_grid_metrics_excludes_deleted_projects(db):
    from app.models import Project
    set_tenant_id(1)
    prj = _project(db, code="PM-4")
    prj.deleted_at = datetime.utcnow()
    db.flush()
    grid = post_monitor.grid_metrics(db)
    assert not any(p["code"] == "PM-4" for p in grid["projects"])


def test_grid_metrics_cancelled_booking_excluded(db):
    from app.models import BookingStatus
    set_tenant_id(1)
    prj = _project(db, code="PM-5")
    job = _job(db, prj)
    jcl = _jcl(db, job, desc="VFX compositing")
    _booking(db, job, start=datetime(2026, 3, 1), end=datetime(2026, 3, 1, 8),
             cost_line=jcl, status=BookingStatus.cancelled)
    grid = post_monitor.grid_metrics(db)
    row = next(p for p in grid["projects"] if p["code"] == "PM-5")
    assert row["cells"]["vfx"]["status"] == "empty"
