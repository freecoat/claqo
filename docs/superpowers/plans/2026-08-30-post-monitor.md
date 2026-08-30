# Post Monitor (GLOBAL POST CALENDAR) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a read-only page (`/post-monitor`) showing, for every active project, the
derived status of 6 macro-phases (Riprese/Editing/Conform/VFX/Color/Audio Mix) as a colored
grid — replacing Matteo's manually-maintained `POST MONITOR.xlsx` GLOBAL POST CALENDAR tab.

**Architecture:** New pure service module (`app/services/post_monitor.py`) computes the grid
from existing `Project`/`Job`/`Booking`/`JobCostLine` data — no new tables, no manual input.
New router (`app/routers/post_monitor.py`) exposes the page + a JSON API, mirroring the
existing `/finance/sal` pattern exactly (same `_tpl()` helper, same tenant-scoping via
`current_tenant_id()`). New template (`pages/post_monitor.html`) renders a table client-side
from the JSON, same as `sal.html` does for its project rows.

**Tech Stack:** FastAPI + SQLAlchemy 2.0 (existing), Jinja2 template extending `base.html`,
vanilla JS (`api()` helper from `global.js`), pytest for the service unit tests.

**Spec:** `docs/superpowers/specs/2026-08-30-post-monitor-design.md`

## Global Constraints

- Tenant filter: every query in the service starts from `Project.tenant_id ==
  current_tenant_id()` (read via `app.context.current_tenant_id()` inside the function, not
  hardcoded).
- No DB migration: all data comes from `Project`, `Job`, `Booking`, `JobCostLine` — no new
  columns/tables.
- Projects included: `Project.deleted_at IS NULL`, ordered by `Project.title`.
- A booking matches **at most one** phase (first match wins, in this fixed order: editing →
  conform → vfx → color → audio_mix) — no double-counting a booking across phases.
- i18n: every new user-facing string gets a `data-i18n` key + 5-language entry
  (`it/en/fr/de/es`) in `app/static/js/i18n.js`, same commit as the template that uses it.
- Form-based API is N/A here (read-only GET endpoints only, no POST/PUT in this plan).
- RBAC gate: `requires_permission("view_planning")` on both the page route and the API route
  (permission already exists in `app/services/rbac.py`).

---

## File Structure

- **Create** `app/services/post_monitor.py` — `grid_metrics(db) -> dict`, pure/read-only,
  no side effects. Mirrors `app/services/sal_metrics.py` conventions (module docstring with
  design decisions, small focused functions).
- **Create** `tests/test_post_monitor.py` — unit tests for `grid_metrics`, following the
  fixture/helper pattern in `tests/test_sal_metrics.py`.
- **Create** `app/routers/post_monitor.py` — `router = APIRouter(prefix="/post-monitor",
  tags=["post_monitor"])` with `GET ""` (page) and `GET "/api/grid"` (JSON).
- **Modify** `app/main.py` — import + `app.include_router(post_monitor.router)`.
- **Create** `app/templates/pages/post_monitor.html` — table rendered from `/post-monitor/api/grid`.
- **Modify** `app/templates/base.html` — new nav item in the Operations section.
- **Modify** `app/static/js/i18n.js` — new keys for nav item + column headers + status labels.

---

### Task 1: `grid_metrics` — phase keyword matching + per-cell status (core logic)

**Files:**
- Create: `app/services/post_monitor.py`
- Test: `tests/test_post_monitor.py`

**Interfaces:**
- Consumes: `app.models.Project`, `Job`, `Booking`, `BookingStatus`, `BookingExecutionStatus`,
  `JobCostLine` (all already defined). `Booking.cost_line` relationship (→ `JobCostLine` or
  `None`), `Booking.job_id`, `Booking.notes`, `Booking.start_datetime`/`end_datetime`,
  `Booking.status`, `Booking.execution_status`. `Project.shoot_start`/`shoot_end`.
- Produces: `PHASES = ["riprese", "editing", "conform", "vfx", "color", "audio_mix"]` (module
  constant), `_booking_phase(booking) -> Optional[str]`, `_phase_status(events) -> dict` with
  keys `status` (`"empty"|"planned"|"in_progress"|"done"`), `start` (ISO date str or `None`),
  `end` (ISO date str or `None`), `count` (int). `grid_metrics(db) -> dict` with keys
  `phases` (list[str]) and `projects` (list[dict], each `{id, code, title, client, cells}` where
  `cells` is `{phase_name: cell_dict}`).

- [ ] **Step 1: Write the failing tests for `_booking_phase`**

```python
# tests/test_post_monitor.py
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
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_post_monitor.py -v`
Expected: FAIL with `AttributeError: module 'app.services.post_monitor' has no attribute
'_booking_phase'` (module doesn't exist yet).

- [ ] **Step 3: Write minimal implementation of phase matching**

```python
# app/services/post_monitor.py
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
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_post_monitor.py -v`
Expected: PASS (4 tests)

- [ ] **Step 5: Commit**

```bash
git add app/services/post_monitor.py tests/test_post_monitor.py
git commit -m "feat(post-monitor): booking->fase keyword matching"
```

---

### Task 2: `_phase_status` — stato/colore cella da lista di eventi

**Files:**
- Modify: `app/services/post_monitor.py`
- Test: `tests/test_post_monitor.py`

**Interfaces:**
- Consumes: nothing new from other tasks.
- Produces: `_phase_status(events: list[tuple[date, date, bool]], *, today: date = None) ->
  dict`. Each event tuple is `(start_date, end_date, is_done)`. Returns
  `{"status": str, "start": str|None, "end": str|None, "count": int}`. This function is the
  single source of truth for the 4-state logic in the spec — Task 3 builds the `events` list
  from real bookings/project dates and calls this.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_post_monitor.py (append)
from datetime import date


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
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_post_monitor.py -v -k phase_status`
Expected: FAIL with `AttributeError: ... has no attribute '_phase_status'`

- [ ] **Step 3: Write minimal implementation**

```python
# app/services/post_monitor.py (append)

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
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_post_monitor.py -v`
Expected: PASS (9 tests total)

- [ ] **Step 5: Commit**

```bash
git add app/services/post_monitor.py tests/test_post_monitor.py
git commit -m "feat(post-monitor): stato/colore cella da eventi fase"
```

---

### Task 3: `grid_metrics` — assembla la griglia progetti × fasi

**Files:**
- Modify: `app/services/post_monitor.py`
- Test: `tests/test_post_monitor.py`

**Interfaces:**
- Consumes: `_booking_phase(booking)` (Task 1), `_phase_status(events, today=...)` (Task 2).
- Produces: `grid_metrics(db: Session) -> dict` with `{"phases": PHASES, "projects": [...]}`
  — this is what the router (Task 4) calls directly.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_post_monitor.py (append)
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
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_post_monitor.py -v -k grid_metrics`
Expected: FAIL with `AttributeError: ... has no attribute 'grid_metrics'`

- [ ] **Step 3: Write minimal implementation**

```python
# app/services/post_monitor.py (append)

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
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_post_monitor.py -v`
Expected: PASS (13 tests total)

- [ ] **Step 5: Commit**

```bash
git add app/services/post_monitor.py tests/test_post_monitor.py
git commit -m "feat(post-monitor): grid_metrics assembla progetti x fasi"
```

---

### Task 4: Router + registrazione in main.py

**Files:**
- Create: `app/routers/post_monitor.py`
- Modify: `app/main.py:11-40` (import), `app/main.py:2860` area (include_router, accanto a
  `app.include_router(finance.router)`)

**Interfaces:**
- Consumes: `post_monitor.grid_metrics(db)` (Task 3).
- Produces: `GET /post-monitor` (HTML page), `GET /post-monitor/api/grid` (JSON) — Task 5's
  template calls the JSON endpoint via `api('GET', '/post-monitor/api/grid')`.

- [ ] **Step 1: Write the router**

```python
# app/routers/post_monitor.py
"""Router Post Monitor — vista sola lettura stato avanzamento generico progetti
(GLOBAL POST CALENDAR). Vedi app/services/post_monitor.py per la logica."""
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app.database import get_db
from app.services.rbac import requires_permission
from app.services import post_monitor as post_monitor_service

router = APIRouter(prefix="/post-monitor", tags=["post_monitor"])

RequireViewPlanning = Depends(requires_permission("view_planning"))


def _tpl():
    from app.main import templates
    return templates


@router.get("/", response_class=HTMLResponse, dependencies=[RequireViewPlanning])
async def post_monitor_page(request: Request, db: Session = Depends(get_db)):
    """Pagina Post Monitor. Read-only, dati calcolati via /api/grid lato client."""
    return _tpl().TemplateResponse("pages/post_monitor.html", {"request": request})


@router.get("/api/grid", dependencies=[RequireViewPlanning])
async def post_monitor_grid(db: Session = Depends(get_db)):
    """Griglia progetti x fasi. Vedi post_monitor.grid_metrics per il formato."""
    return post_monitor_service.grid_metrics(db)
```

- [ ] **Step 2: Register the router in `app/main.py`**

In the import block starting at `app/main.py:11` (`from app.routers import (`), add
`post_monitor,` to the list (alphabetically near `planning`, e.g. right after the
`planning_unavailabilities,` line at `app/main.py:18`, with a comment):

```python
    planning_diag, planning_unavailabilities,
    post_monitor,  # v3.5.0-alpha.172.279 — GLOBAL POST CALENDAR, stato avanzamento generico
```

Near `app/main.py:2860` (`app.include_router(finance.router)`), add on the next line:

```python
app.include_router(post_monitor.router)
```

- [ ] **Step 3: Verify the app boots**

Run: `".venv/Scripts/python.exe" -c "from app.main import app; print('ok')"`
Expected: prints `ok`, no import errors.

- [ ] **Step 4: Commit**

```bash
git add app/routers/post_monitor.py app/main.py
git commit -m "feat(post-monitor): router pagina + API grid"
```

---

### Task 5: Template pagina + rendering griglia

**Files:**
- Create: `app/templates/pages/post_monitor.html`
- Modify: `app/static/js/i18n.js` (nuove chiavi)
- Modify: `app/templates/base.html` (voce menu)

**Interfaces:**
- Consumes: `GET /post-monitor/api/grid` (Task 4) returning `{"phases": [...], "projects":
  [{"id", "code", "title", "client", "cells": {phase: {"status","start","end","count"}}}]}`.
  `api()` helper from `global.js` (`api('GET', url)` returns parsed JSON body).
- Produces: nothing consumed by later tasks (this is the last task).

- [ ] **Step 1: Add i18n keys**

In `app/static/js/i18n.js`, in the `window.MF_I18N` object, add near the other `nav.*` entries
(after `nav.hours` around line 46):

```js
  'nav.post_monitor':        {it: 'Post Monitor',      en: 'Post Monitor',     fr: 'Post Monitor',     de: 'Post Monitor',    es: 'Post Monitor'},
```

Add a new block (anywhere after the nav section, e.g. right before a `// ──` section divider):

```js
  // ── Post Monitor (GLOBAL POST CALENDAR) ───────────
  'post_monitor.title':          {it: 'Post Monitor — Stato avanzamento progetti', en: 'Post Monitor — Project Status', fr: 'Post Monitor — État des projets', de: 'Post Monitor — Projektstatus', es: 'Post Monitor — Estado de proyectos'},
  'post_monitor.col.project':    {it: 'Progetto',   en: 'Project',   fr: 'Projet',     de: 'Projekt',     es: 'Proyecto'},
  'post_monitor.col.client':     {it: 'Cliente',    en: 'Client',    fr: 'Client',     de: 'Kunde',       es: 'Cliente'},
  'post_monitor.phase.riprese':    {it: 'Riprese',    en: 'Shooting',  fr: 'Tournage',   de: 'Dreharbeiten', es: 'Rodaje'},
  'post_monitor.phase.editing':    {it: 'Editing',    en: 'Editing',   fr: 'Montage',    de: 'Schnitt',     es: 'Edición'},
  'post_monitor.phase.conform':    {it: 'Conform',    en: 'Conform',   fr: 'Conform',    de: 'Conform',     es: 'Conform'},
  'post_monitor.phase.vfx':        {it: 'VFX',        en: 'VFX',       fr: 'VFX',        de: 'VFX',         es: 'VFX'},
  'post_monitor.phase.color':      {it: 'Color',      en: 'Color',     fr: 'Étalonnage', de: 'Color',       es: 'Color'},
  'post_monitor.phase.audio_mix':  {it: 'Audio Mix',  en: 'Audio Mix', fr: 'Mixage',     de: 'Audiomischung', es: 'Mezcla de audio'},
  'post_monitor.status.empty':       {it: '—',            en: '—',            fr: '—',            de: '—',            es: '—'},
  'post_monitor.status.planned':     {it: 'Pianificata',  en: 'Planned',      fr: 'Planifiée',    de: 'Geplant',      es: 'Planificada'},
  'post_monitor.status.in_progress': {it: 'In corso',     en: 'In progress',  fr: 'En cours',     de: 'Läuft',        es: 'En curso'},
  'post_monitor.status.done':        {it: 'Completata',   en: 'Done',         fr: 'Terminée',     de: 'Abgeschlossen', es: 'Completada'},
```

- [ ] **Step 2: Add the nav item in `base.html`**

In `app/templates/base.html`, right after the `/planning` nav item (after line 102's closing
`</a>`, before the `{% if can_assign_resources(_user) %}` block at line 103):

```html
        <a href="/post-monitor" data-nav-id="post_monitor" class="nav-item {% if active_page == 'post_monitor' %}active{% endif %}">
          <span class="nav-icon"><i data-lucide="layout-grid"></i></span> <span data-i18n="nav.post_monitor">Post Monitor</span>
        </a>
```

- [ ] **Step 3: Write the template**

```html
<!-- app/templates/pages/post_monitor.html -->
{% extends "base.html" %}
{% set active_page = "post_monitor" %}

{% block title %}Post Monitor — Claqo{% endblock %}
{% block topbar_title %}<span data-i18n="post_monitor.title">Post Monitor — Stato avanzamento progetti</span>{% endblock %}

{% block content %}
<div class="card">
  <div class="table-wrap">
    <table id="pm-table">
      <thead>
        <tr>
          <th data-i18n="post_monitor.col.project">Progetto</th>
          <th data-i18n="post_monitor.col.client">Cliente</th>
          <th data-i18n="post_monitor.phase.riprese">Riprese</th>
          <th data-i18n="post_monitor.phase.editing">Editing</th>
          <th data-i18n="post_monitor.phase.conform">Conform</th>
          <th data-i18n="post_monitor.phase.vfx">VFX</th>
          <th data-i18n="post_monitor.phase.color">Color</th>
          <th data-i18n="post_monitor.phase.audio_mix">Audio Mix</th>
        </tr>
      </thead>
      <tbody id="pm-tbody"></tbody>
    </table>
  </div>
</div>
{% endblock %}

{% block scripts %}
<script>
const PM_PHASES = ["riprese", "editing", "conform", "vfx", "color", "audio_mix"];
const PM_STATUS_COLOR = {
  empty: "transparent",
  planned: "rgba(150,150,150,0.25)",
  in_progress: "rgba(98,114,245,0.35)",
  done: "rgba(46,160,67,0.35)",
};

function pmStatusLabel(status) {
  // mfT() gia' esistente in i18n.js: legge mf_lang da localStorage e
  // traduce la key, fallback 'it' poi key letterale.
  return mfT("post_monitor.status." + status);
}

async function pmLoad() {
  const data = await api("GET", "/post-monitor/api/grid");
  const tbody = document.getElementById("pm-tbody");
  tbody.innerHTML = "";
  (data.projects || []).forEach(prj => {
    const tr = document.createElement("tr");
    tr.innerHTML = `<td>${escapeHtml(prj.title)}</td><td>${escapeHtml(prj.client || "")}</td>`;
    PM_PHASES.forEach(phase => {
      const cell = prj.cells[phase] || {status: "empty", start: null, end: null, count: 0};
      const td = document.createElement("td");
      td.style.background = PM_STATUS_COLOR[cell.status] || "transparent";
      td.title = cell.start
        ? `${pmStatusLabel(cell.status)}: ${cell.start} → ${cell.end} (${cell.count})`
        : pmStatusLabel(cell.status);
      td.textContent = cell.start ? `${cell.start} → ${cell.end}` : "—";
      tr.appendChild(td);
    });
    tbody.appendChild(tr);
  });
}
document.addEventListener("DOMContentLoaded", pmLoad);
</script>
{% endblock %}
```

- [ ] **Step 4: Manual verification (no automated browser test in this plan)**

Run the app (`".venv/Scripts/python.exe" run.py`), log in, navigate to `/post-monitor`. Confirm:
table renders with real projects, cells show date ranges or "—", nav item highlights active,
switching language (topbar flag) changes column headers/status text.

- [ ] **Step 5: Commit**

```bash
git add app/templates/pages/post_monitor.html app/templates/base.html app/static/js/i18n.js
git commit -m "feat(post-monitor): pagina griglia + nav + i18n"
```

---

### Task 6: Version bump + CHANGELOG + STATO

**Files:**
- Modify: `app/main.py` (version string, wherever `v3.5.0-alpha.172.278` or similar currently
  appears — grep for it first)
- Modify: `CHANGELOG.md`
- Modify: `docs/STATO.md`

**Interfaces:** None — bookkeeping only.

- [ ] **Step 1: Find and bump the version string**

Run: `grep -rn "172.278\|alpha.172" app/main.py app/config.py | head -5` to locate the current
version constant, bump the patch number to `172.279`.

- [ ] **Step 2: Add CHANGELOG entry**

Prepend to `CHANGELOG.md` (top of file, matching existing entry format): new version line with
"Post Monitor: nuova vista `/post-monitor` (GLOBAL POST CALENDAR) — griglia progetti x 6 fasi
macro (Riprese/Editing/Conform/VFX/Color/Audio Mix), stato derivato da Job/Booking/JobCostLine
esistenti, nessun campo manuale nuovo."

- [ ] **Step 3: Update STATO.md**

Update the "in corso" / "prossimo step" sections per the project convention (read the current
content first, don't blindly overwrite).

- [ ] **Step 4: Run full test suite**

Run: `".venv/Scripts/python.exe" -m pytest tests/ -q`
Expected: all tests pass (existing suite + the 13 new `test_post_monitor.py` tests).

- [ ] **Step 5: Commit**

```bash
git add app/main.py CHANGELOG.md docs/STATO.md
git commit -m "chore(post-monitor): bump v3.5.0-alpha.172.279 + changelog"
```
