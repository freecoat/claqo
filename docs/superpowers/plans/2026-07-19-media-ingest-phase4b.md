# Media Library — Fase 4b: Nuova consegna da /media + Proposta extra billing — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) o superpowers:executing-plans per eseguire questo piano task-by-task. Steps con checkbox (`- [ ]`) per il tracking.
>
> Spec di riferimento: `docs/superpowers/specs/2026-07-19-media-ingest-phase4b-design.md`. Leggerla PRIMA di eseguire — contiene le decisioni bloccate, il rationale delle scelte architetturali e lo scope escluso (YAGNI). Non re-discutere le decisioni lì scritte.

**Goal:** Estendere il flusso ingest di `/media` (Fase 4a) con due capacità: (1) creare una **nuova** `JobDeliverable` (invece di scegliere tra quelle esistenti) con i file selezionati già associati, nata reale da subito (`status=planned`); (2) segnalare un **extra da fatturare** — nota + eventuale voce di listino suggerita, MAI un importo — che finisce in una coda pull (`ExtraBillingProposal`) rivista da finance nel Cost Report, che prezza e applica (→ `JobCostLine(is_extra=True)`) o rifiuta.

**Architecture:** Nuova tabella `extra_billing_proposals` + enum `ExtraProposalStatus` in `app/models/models.py`. Nuovo servizio `app/services/extra_billing.py` (create/list/apply/reject, indipendente da `AIAction` — tabella dedicata, vedi spec §"Perché un servizio nuovo"). Estensione di `app/services/media_ingest.py` con `create_deliverable_and_ingest()` (crea `JobDeliverable` + ingest in una transazione, replica minimale della logica di `jobs.py:create_deliverable` con gate `manage_assets` invece di planning — vedi spec §"Perché non riusare..."). Due endpoint nuovi in `app/routers/media.py` (gate `manage_assets`), tre endpoint nuovi in `app/routers/finance.py` (gate `view_finance`, via `can_view_finance()`). UI: toggle "Nuova consegna"/"Segnala extra" nel modal ingest esistente (`media_ingest.js`/`media_library.html`) + sezione "Proposte extra" nel dettaglio job del Cost Report (`cost_report.html`, script inline).

**Tech Stack:** FastAPI + SQLAlchemy 2.0 (`Mapped[...]`), Jinja2 + vanilla JS (no framework), pytest + `StaticPool` in-memory SQLite, Playwright MCP per smoke E2E browser reale.

## Global Constraints

- Tenant filter: ogni query parte da `tenant_id == current_tenant_id()` (import da `app.context`).
- RBAC: endpoint `/media/api/*` dietro `Depends(requires_manage_assets())` (`app/services/media_gate.py`, invariato); endpoint `/finance/api/extra-proposals*` dietro `can_view_finance(current_user_optional(request))`, stesso pattern di `add_cost_line` (`app/routers/jobs.py:371`).
- Form-based API: POST accettano `Form(...)`, non JSON body.
- i18n 5 lingue: ogni stringa UI nuova in `app/static/js/i18n.js` (chiavi `media.ingest.*` per Blocco B, `extra.*` per Blocco C) + `data-i18n`, stesso commit del task che la introduce.
- Cache-buster: `app_version` in `app/main.py` (riga 2441 al momento della stesura di questo piano: `3.5.0-alpha.172.271`). Bump a ogni checkpoint di blocco.
- TDD: test fallito prima del codice, poi implementazione minima, poi verde.
- Soft delete: non applicabile a `ExtraBillingProposal` (stati terminali `applied`/`rejected`, mai cancellata — audit).
- Niente onclick inline con path grezzi filesystem: `data-*` + event delegation (invariato da Fase 4a).
- Niente importo nella `ExtraBillingProposal`: qualunque campo numerico di prezzo/quantità vive SOLO nella `JobCostLine` creata all'apply — se durante l'esecuzione emerge la tentazione di aggiungere `suggested_price` alla proposta, è uno scope-creep: fermarsi.

## File Structure

- Modify: `app/models/models.py` — enum `ExtraProposalStatus` + classe `ExtraBillingProposal`.
- Create: `scripts/migrate_extra_billing_proposals.py` — migrazione idempotente standalone.
- Modify: `app/main.py` — `_auto_migrate_extra_billing()` + chiamata in `lifespan()`; bump versione a fine blocco.
- Modify: `strumenti.bat`, `strumenti.sh` — voce menu `W`.
- Create: `app/services/extra_billing.py` — create/list/apply/reject proposta.
- Create: `tests/test_extra_billing_proposals.py` — test service.
- Modify: `app/services/media_ingest.py` — `create_deliverable_and_ingest()`.
- Modify: `tests/test_media_ingest.py` — test della nuova funzione.
- Modify: `app/routers/media.py` — `POST /api/deliverables`, `POST /api/extra-proposals`.
- Modify: `tests/test_media_api.py` — test dei 2 nuovi endpoint.
- Modify: `app/routers/finance.py` — `GET/POST /api/extra-proposals*` (list, apply, reject).
- Create: `tests/test_finance_extra_proposals.py` — test dei 3 nuovi endpoint.
- Modify: `app/static/js/i18n.js` — chiavi `media.ingest.newDeliv.*`, `media.ingest.extra.*`, `extra.*` (5 lingue).
- Modify: `app/templates/pages/media_library.html` — toggle nel modal ingest.
- Modify: `app/static/js/media_ingest.js` — wiring toggle + submit.
- Modify: `app/templates/pages/cost_report.html` — sezione "Proposte extra" (markup + script inline nel `{% block scripts %}` esistente).

---

## Blocco A — Backend (modello + migrazione + servizi + router)

### Task 1: Modello `ExtraBillingProposal` + enum `ExtraProposalStatus`

**Files:**
- Modify: `app/models/models.py`

**Interfaces:**
- Produces: `class ExtraProposalStatus(str, enum.Enum)` con valori `proposed`, `applied`, `rejected`; `class ExtraBillingProposal(Base)` con `__tablename__ = "extra_billing_proposals"` e i campi definiti nella spec §"Data model".

Nessun test automatico dedicato per la sola definizione ORM (verificata indirettamente dai test del Task 3). Verifica manuale di sintassi.

- [ ] **Step 1: Aggiungi l'enum**

```python
# app/models/models.py — subito dopo class JCLBillingStatus (riga 417),
# stesso raggruppamento enum in testa al file.

class ExtraProposalStatus(str, enum.Enum):
    """Fase 4b — coda extra billing. Terminale su applied/rejected: per
    correggere una proposta chiusa se ne rifiuta una e se ne ricrea una
    nuova (nessun supersede, vedi spec design 2026-07-19)."""
    proposed = "proposed"
    applied = "applied"
    rejected = "rejected"
```

- [ ] **Step 2: Aggiungi il modello**

```python
# app/models/models.py — dopo class AnomalyEntry (riga 4438), fine del file.

class ExtraBillingProposal(Base):
    """Fase 4b (spec 2026-07-19) — coda "segnala extra da fatturare"
    dall'operatore Media Library. L'operatore MAI mette un prezzo: nota +
    eventuale voce di listino suggerita. Finance prezza e applica (crea
    JobCostLine is_extra=True) o rifiuta con motivo. Stati terminali,
    nessun supersede."""
    __tablename__ = "extra_billing_proposals"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id"), index=True)
    job_deliverable_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("job_deliverables.id"), nullable=True, index=True
    )
    proposed_by_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    suggested_price_item_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("price_items.id"), nullable=True
    )
    status: Mapped[ExtraProposalStatus] = mapped_column(
        SAEnum(ExtraProposalStatus), default=ExtraProposalStatus.proposed, index=True
    )
    applied_cost_line_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("job_cost_lines.id"), nullable=True
    )
    reviewed_by_user_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id"), nullable=True
    )
    reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    reviewed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
```

- [ ] **Step 3: Verifica sintassi + import**

Run: `.venv/Scripts/python.exe -c "from app.models.models import ExtraBillingProposal, ExtraProposalStatus; print('ok')"`
Expected: `ok`

- [ ] **Step 4: Commit**

```
feat(media): extra billing Fase 4b — modello ExtraBillingProposal

Coda "segnala extra" dall'operatore Media Library: nota + voce
suggerita, MAI un prezzo. Finance prezza/applica/rifiuta. Tabella
dedicata (non AIAction, non accoppiata al copilot).
```

---

### Task 2: Migrazione — script standalone + auto-migrate boot + voce strumenti

**Files:**
- Create: `scripts/migrate_extra_billing_proposals.py`
- Modify: `app/main.py`
- Modify: `strumenti.bat`, `strumenti.sh`

**Interfaces:**
- Consumes: `ExtraBillingProposal` (Task 1).
- Produces: `_auto_migrate_extra_billing()` in `app/main.py`, chiamata in `lifespan()`; script CLI idempotente.

- [ ] **Step 1: Script di migrazione standalone**

```python
# scripts/migrate_extra_billing_proposals.py
"""Fase 4b (2026-07-19) — crea la tabella extra_billing_proposals se manca.
Idempotente: nessuna ALTER su tabelle esistenti, solo CREATE TABLE IF NOT
EXISTS via Base.metadata.create_all (pattern scripts/migrate_ai_per_user.py
per le tabelle nuove, analogo a _auto_migrate_kdm_tables in app/main.py)."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import inspect

from app.database import engine, create_tables


def main() -> None:
    insp = inspect(engine)
    if "extra_billing_proposals" in insp.get_table_names():
        print("[migrate_extra_billing_proposals] tabella già presente, nulla da fare.")
        return
    create_tables()
    insp = inspect(engine)
    assert "extra_billing_proposals" in insp.get_table_names(), \
        "creazione tabella extra_billing_proposals fallita"
    print("[migrate_extra_billing_proposals] tabella extra_billing_proposals creata.")


if __name__ == "__main__":
    main()
```

- [ ] **Step 2: Run manuale per verificare idempotenza**

Run: `.venv/Scripts/python.exe scripts/migrate_extra_billing_proposals.py`
Expected: `tabella extra_billing_proposals creata.` (prima run) — poi ri-eseguito: `tabella già presente, nulla da fare.` (seconda run, stesso comando).

- [ ] **Step 3: Auto-migrate al boot**

```python
# app/main.py — dopo _auto_migrate_kdm_tables() (riga 1802), stesso pattern.

def _auto_migrate_extra_billing():
    """Crea extra_billing_proposals (v3.5.0-alpha.172.272, Fase 4b) se mancante.
    Idempotente: nessuna ALTER, solo tabella nuova."""
    from app.database import create_tables
    from sqlalchemy import inspect as _inspect
    from app.database import engine
    insp = _inspect(engine)
    if "extra_billing_proposals" not in set(insp.get_table_names()):
        create_tables()
```

```python
# app/main.py — dentro lifespan(), accanto alla chiamata a
# _auto_migrate_kdm_tables() (riga 2054), stesso blocco try/except pattern.
    try:
        _auto_migrate_extra_billing()
    except Exception as e:
        print(f"[lifespan] _auto_migrate_extra_billing failed: {e}")
```

- [ ] **Step 4: Verifica boot pulito**

Run: `.venv/Scripts/python.exe -c "from app.main import app; print('boot ok')"`
Expected: `boot ok`, nessuna eccezione stampata da `_auto_migrate_extra_billing`.

- [ ] **Step 5: Voce menu `strumenti.bat`/`strumenti.sh`**

```bat
:: strumenti.bat — aggiungere alla lista comandi (dopo [V] Migra mail thread cache)
echo  [W] Migra database esistente (extra billing proposals, Fase 4b Media) [v3.5.0-alpha.172]
```

```bat
:: strumenti.bat — aggiungere al blocco dispatch (dopo la riga "V")
if /i "%scelta%"=="W" goto migrate_extra_billing
```

```bat
:: strumenti.bat — nuova label, stesso pattern delle altre :migrate_*
:migrate_extra_billing
echo.
echo ===============================================
echo  Migrazione: Extra Billing Proposals (Fase 4b)
echo ===============================================
echo.
set /p conferma="Procedo con la migrazione? (s/n): "
if /i not "%conferma%"=="s" goto menu
python scripts\migrate_extra_billing_proposals.py
pause
goto menu
```

Replicare lo stesso blocco (voce menu + case + funzione) in `strumenti.sh` seguendo il pattern bash esistente per `migrate_mail_thread_cache`.

- [ ] **Step 6: Commit**

```
feat(media): extra billing Fase 4b — migrazione tabella + auto-migrate boot

scripts/migrate_extra_billing_proposals.py idempotente (pattern KDM),
auto-migrate in lifespan() per chi pull-a senza lanciare lo script
manuale, voce [W] in strumenti.bat/sh.
```

---

### Task 3: `extra_billing.py` — `create_proposal()`

**Files:**
- Create: `app/services/extra_billing.py`
- Test: `tests/test_extra_billing_proposals.py`

**Interfaces:**
- Produces: `class ExtraBillingError(Exception)`, `create_proposal(db: Session, user, *, job_id: int, job_deliverable_id: Optional[int], note: Optional[str], suggested_price_item_id: Optional[int]) -> ExtraBillingProposal`. NON committa (commit lasciato al router).

- [ ] **Step 1: Write the failing test**

```python
# tests/test_extra_billing_proposals.py
"""Fase 4b — coda ExtraBillingProposal: create/list/apply/reject.
Service `extra_billing`."""
from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.models.models import (
    Base, Tenant, Client, Project, Job, User, UserRole,
    JobDeliverable, DeliverableStatus, DeliverableNature,
    PriceCategory, PriceItem, JobCostLine, ExtraBillingProposal, ExtraProposalStatus,
)
from app.services import extra_billing


def _session():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)()


@pytest.fixture
def ctx():
    db = _session()
    db.add(Tenant(id=1, name="Tenant 1", slug="t1"))
    db.add(Tenant(id=2, name="Tenant 2", slug="t2"))
    db.flush()

    operator = User(id=1, tenant_id=1, email="op@t.local", full_name="Operatore",
                    hashed_password="x", role=UserRole.staff, is_active=True)
    finance_user = User(id=2, tenant_id=1, email="fin@t.local", full_name="Finance",
                        hashed_password="x", role=UserRole.manager, is_active=True)
    db.add_all([operator, finance_user])

    client = Client(tenant_id=1, name="Cliente Uno")
    db.add(client)
    db.flush()
    project = Project(tenant_id=1, code="PRJ001", title="Progetto Uno", client_id=client.id)
    db.add(project)
    db.flush()
    job = Job(tenant_id=1, code="J001", title="Job Uno", project_id=project.id)
    job_other_tenant = Job(tenant_id=2, code="J999", title="Job tenant 2", project_id=project.id)
    db.add_all([job, job_other_tenant])
    db.flush()
    jd = JobDeliverable(tenant_id=1, job_id=job.id, name="DCP 2K",
                        nature=DeliverableNature.digital, status=DeliverableStatus.planned)
    db.add(jd)
    db.flush()

    cat = PriceCategory(tenant_id=1, name="Video")
    db.add(cat)
    db.flush()
    price_item = PriceItem(tenant_id=1, category_id=cat.id, name="Upres 4K",
                           unit="pc", price_list=100.0)
    db.add(price_item)
    db.commit()

    return {"db": db, "operator": operator, "finance_user": finance_user,
            "job": job, "job_other_tenant": job_other_tenant,
            "deliverable": jd, "price_item": price_item}


def test_create_proposal_with_note_only(ctx):
    p = extra_billing.create_proposal(
        ctx["db"], ctx["operator"], job_id=ctx["job"].id,
        job_deliverable_id=ctx["deliverable"].id,
        note="Cliente ha chiesto un secondo master, non tracciato in planning",
        suggested_price_item_id=None,
    )
    assert p.status == ExtraProposalStatus.proposed
    assert p.tenant_id == 1
    assert p.proposed_by_user_id == ctx["operator"].id
    assert p.job_deliverable_id == ctx["deliverable"].id
    assert p.applied_cost_line_id is None
    assert p.reviewed_at is None


def test_create_proposal_with_suggested_item_only(ctx):
    p = extra_billing.create_proposal(
        ctx["db"], ctx["operator"], job_id=ctx["job"].id,
        job_deliverable_id=None, note=None,
        suggested_price_item_id=ctx["price_item"].id,
    )
    assert p.suggested_price_item_id == ctx["price_item"].id
    assert p.job_deliverable_id is None


def test_create_proposal_empty_raises(ctx):
    with pytest.raises(extra_billing.ExtraBillingError):
        extra_billing.create_proposal(
            ctx["db"], ctx["operator"], job_id=ctx["job"].id,
            job_deliverable_id=None, note=None, suggested_price_item_id=None,
        )


def test_create_proposal_job_not_found_raises(ctx):
    with pytest.raises(extra_billing.ExtraBillingError):
        extra_billing.create_proposal(
            ctx["db"], ctx["operator"], job_id=999999,
            job_deliverable_id=None, note="nota", suggested_price_item_id=None,
        )


def test_create_proposal_other_tenant_job_raises(ctx):
    with pytest.raises(extra_billing.ExtraBillingError):
        extra_billing.create_proposal(
            ctx["db"], ctx["operator"], job_id=ctx["job_other_tenant"].id,
            job_deliverable_id=None, note="nota", suggested_price_item_id=None,
        )
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/Scripts/python.exe -m pytest tests/test_extra_billing_proposals.py -k create_proposal -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'app.services.extra_billing'`

- [ ] **Step 3: Write minimal implementation**

```python
# app/services/extra_billing.py
"""Fase 4b (spec 2026-07-19) — coda ExtraBillingProposal: l'operatore
segnala (nota + eventuale voce di listino suggerita, MAI un prezzo),
finance prezza e applica (crea JobCostLine is_extra=True) o rifiuta con
motivo. Stati terminali (applied/rejected): nessun supersede, per
correggere si rifiuta e si ricrea (vedi spec design)."""
from __future__ import annotations

from typing import Optional

from sqlalchemy.orm import Session

from app.context import current_tenant_id
from app.models.models import (
    ExtraBillingProposal, ExtraProposalStatus, Job, JobDeliverable,
)


class ExtraBillingError(Exception):
    """Errore applicativo: job/deliverable non trovato, dati mancanti,
    proposta non più in stato 'proposed' (404/400 nel router)."""


def _get_job(db: Session, job_id: int) -> Job:
    job = db.query(Job).filter(
        Job.id == job_id, Job.tenant_id == current_tenant_id()
    ).first()
    if job is None:
        raise ExtraBillingError(f"Job #{job_id} non trovato")
    return job


def create_proposal(db: Session, user, *, job_id: int,
                    job_deliverable_id: Optional[int],
                    note: Optional[str],
                    suggested_price_item_id: Optional[int]) -> ExtraBillingProposal:
    """Crea una proposta extra. Almeno uno tra `note` e
    `suggested_price_item_id` deve essere valorizzato (una proposta senza
    nota né voce suggerita non comunica nulla a finance). NON committa."""
    tid = current_tenant_id()
    job = _get_job(db, job_id)

    note = (note or "").strip() or None
    if note is None and suggested_price_item_id is None:
        raise ExtraBillingError("La proposta deve avere una nota o una voce di listino suggerita")

    if job_deliverable_id is not None:
        jd = db.query(JobDeliverable).filter(
            JobDeliverable.id == job_deliverable_id,
            JobDeliverable.tenant_id == tid,
            JobDeliverable.deleted_at.is_(None),
        ).first()
        if jd is None:
            raise ExtraBillingError(f"Consegna #{job_deliverable_id} non trovata")

    proposal = ExtraBillingProposal(
        tenant_id=tid,
        job_id=job.id,
        job_deliverable_id=job_deliverable_id,
        proposed_by_user_id=user.id,
        note=note,
        suggested_price_item_id=suggested_price_item_id,
        status=ExtraProposalStatus.proposed,
    )
    db.add(proposal)
    db.flush()
    return proposal
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/Scripts/python.exe -m pytest tests/test_extra_billing_proposals.py -k create_proposal -v`
Expected: PASS (5 passed)

- [ ] **Step 5: Commit**

```
feat(media): extra billing Fase 4b — service create_proposal()

Nessun importo nella proposta: solo nota + voce suggerita opzionale.
Job/deliverable devono esistere nel tenant corrente.
```

---

### Task 4: `extra_billing.py` — `apply_proposal()`

**Files:**
- Modify: `app/services/extra_billing.py`
- Test: `tests/test_extra_billing_proposals.py`

**Interfaces:**
- Consumes: `ExtraBillingError`, `ExtraBillingProposal`, `ExtraProposalStatus` (Task 3).
- Produces: `apply_proposal(db: Session, user, *, proposal_id: int, quantity: float, unit: str, unit_price: float) -> JobCostLine` — crea una `JobCostLine` coerente con `add_cost_line` (`is_extra=True`, `quote_line_id=None`, `quantity_quoted=0`, `total_quoted=0`, `total_expected=quantity*unit_price`), aggiorna la proposta (`status=applied`, `applied_cost_line_id`, `reviewed_by_user_id`, `reviewed_at`). NON committa.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_extra_billing_proposals.py — aggiungere in fondo al file
from app.models.models import JCLBillingStatus


def _proposed(ctx, **kw):
    defaults = dict(job_id=ctx["job"].id, job_deliverable_id=ctx["deliverable"].id,
                    note="nota extra", suggested_price_item_id=None)
    defaults.update(kw)
    return extra_billing.create_proposal(ctx["db"], ctx["operator"], **defaults)


def test_apply_proposal_creates_cost_line(ctx):
    p = _proposed(ctx)
    ctx["db"].commit()

    jcl = extra_billing.apply_proposal(
        ctx["db"], ctx["finance_user"], proposal_id=p.id,
        quantity=2.0, unit="pc", unit_price=150.0,
    )
    ctx["db"].commit()

    assert jcl.job_id == ctx["job"].id
    assert jcl.is_extra is True
    assert jcl.quote_line_id is None
    assert jcl.quantity_quoted == 0.0
    assert jcl.quantity_actual == 0.0
    assert jcl.unit == "pc"
    assert jcl.unit_price == 150.0
    assert jcl.total_quoted == 0.0
    assert jcl.total_expected == 300.0
    assert jcl.billing_status == JCLBillingStatus.not_billed

    ctx["db"].refresh(p)
    assert p.status == ExtraProposalStatus.applied
    assert p.applied_cost_line_id == jcl.id
    assert p.reviewed_by_user_id == ctx["finance_user"].id
    assert p.reviewed_at is not None


def test_apply_proposal_not_found_raises(ctx):
    with pytest.raises(extra_billing.ExtraBillingError):
        extra_billing.apply_proposal(ctx["db"], ctx["finance_user"], proposal_id=999999,
                                     quantity=1.0, unit="pc", unit_price=10.0)


def test_apply_proposal_already_applied_raises(ctx):
    p = _proposed(ctx)
    ctx["db"].commit()
    extra_billing.apply_proposal(ctx["db"], ctx["finance_user"], proposal_id=p.id,
                                 quantity=1.0, unit="pc", unit_price=10.0)
    ctx["db"].commit()
    with pytest.raises(extra_billing.ExtraBillingError):
        extra_billing.apply_proposal(ctx["db"], ctx["finance_user"], proposal_id=p.id,
                                     quantity=1.0, unit="pc", unit_price=10.0)


def test_apply_proposal_invalid_quantity_raises(ctx):
    p = _proposed(ctx)
    ctx["db"].commit()
    with pytest.raises(extra_billing.ExtraBillingError):
        extra_billing.apply_proposal(ctx["db"], ctx["finance_user"], proposal_id=p.id,
                                     quantity=0.0, unit="pc", unit_price=10.0)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/Scripts/python.exe -m pytest tests/test_extra_billing_proposals.py -k apply_proposal -v`
Expected: FAIL with `AttributeError: module 'app.services.extra_billing' has no attribute 'apply_proposal'`

- [ ] **Step 3: Write minimal implementation**

```python
# app/services/extra_billing.py — aggiungere import in testa
from app.models.models import JobCostLine
from app.context import now_utc  # se non già importato altrove nel modulo; altrimenti
# from app.models.models import now_utc  — verificare quale import espone now_utc nel progetto
# (stesso helper usato da JobDeliverable.created_at default, app/models/models.py)

# app/services/extra_billing.py — aggiungere dopo create_proposal()

def _get_proposal_for_review(db: Session, proposal_id: int) -> ExtraBillingProposal:
    p = db.query(ExtraBillingProposal).filter(
        ExtraBillingProposal.id == proposal_id,
        ExtraBillingProposal.tenant_id == current_tenant_id(),
        ExtraBillingProposal.status == ExtraProposalStatus.proposed,
    ).first()
    if p is None:
        raise ExtraBillingError(f"Proposta #{proposal_id} non trovata o già gestita")
    return p


def apply_proposal(db: Session, user, *, proposal_id: int,
                   quantity: float, unit: str, unit_price: float) -> JobCostLine:
    """Prezza e applica una proposta: crea una JobCostLine extra coerente
    con add_cost_line (jobs.py:354) e chiude la proposta. NON committa."""
    if quantity <= 0:
        raise ExtraBillingError("quantity deve essere > 0")

    p = _get_proposal_for_review(db, proposal_id)
    total = quantity * unit_price
    line = JobCostLine(
        job_id=p.job_id,
        description=(p.note or "Extra da proposta Media Library")[:255],
        quantity_quoted=0.0,
        quantity_actual=0.0,
        unit=unit,
        unit_price=unit_price,
        total_quoted=0.0,
        total_expected=total,
        is_billable=True,
        is_extra=True,
        quote_line_id=None,
    )
    db.add(line)
    db.flush()

    p.status = ExtraProposalStatus.applied
    p.applied_cost_line_id = line.id
    p.reviewed_by_user_id = user.id
    p.reviewed_at = now_utc()
    db.flush()
    return line
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/Scripts/python.exe -m pytest tests/test_extra_billing_proposals.py -k apply_proposal -v`
Expected: PASS (4 passed). Verificare l'import corretto di `now_utc` (grep `def now_utc` in `app/models/models.py` o `app/context.py` prima di scrivere — il piano 4a usa `now_utc` come default column già importato nel modulo models, in `extra_billing.py` va importato esplicitamente da dove è definito).

- [ ] **Step 5: Commit**

```
feat(media): extra billing Fase 4b — service apply_proposal()

JobCostLine coerente con add_cost_line esistente: is_extra=True,
quote_line_id=None, quantity_quoted=0, total_quoted=0. Proposta
diventa terminale (applied), 404 se già gestita.
```

---

### Task 5: `extra_billing.py` — `reject_proposal()` + `list_proposals()`

**Files:**
- Modify: `app/services/extra_billing.py`
- Test: `tests/test_extra_billing_proposals.py`

**Interfaces:**
- Consumes: `_get_proposal_for_review` (Task 4).
- Produces: `reject_proposal(db: Session, user, *, proposal_id: int, reason: str) -> ExtraBillingProposal`; `list_proposals(db: Session, *, job_id: Optional[int] = None, status: Optional[str] = None) -> list[ExtraBillingProposal]` (ordinata per `created_at desc`, tenant-scoped).

- [ ] **Step 1: Write the failing test**

```python
# tests/test_extra_billing_proposals.py — aggiungere in fondo al file

def test_reject_proposal_sets_terminal_state(ctx):
    p = _proposed(ctx)
    ctx["db"].commit()

    rejected = extra_billing.reject_proposal(
        ctx["db"], ctx["finance_user"], proposal_id=p.id,
        reason="Voce già inclusa nel preventivo originale",
    )
    ctx["db"].commit()

    assert rejected.status == ExtraProposalStatus.rejected
    assert rejected.reason == "Voce già inclusa nel preventivo originale"
    assert rejected.reviewed_by_user_id == ctx["finance_user"].id
    assert rejected.reviewed_at is not None
    assert rejected.applied_cost_line_id is None


def test_reject_proposal_empty_reason_raises(ctx):
    p = _proposed(ctx)
    ctx["db"].commit()
    with pytest.raises(extra_billing.ExtraBillingError):
        extra_billing.reject_proposal(ctx["db"], ctx["finance_user"],
                                      proposal_id=p.id, reason="  ")


def test_reject_proposal_already_rejected_raises(ctx):
    p = _proposed(ctx)
    ctx["db"].commit()
    extra_billing.reject_proposal(ctx["db"], ctx["finance_user"],
                                  proposal_id=p.id, reason="motivo")
    ctx["db"].commit()
    with pytest.raises(extra_billing.ExtraBillingError):
        extra_billing.reject_proposal(ctx["db"], ctx["finance_user"],
                                      proposal_id=p.id, reason="motivo 2")


def test_list_proposals_scoped_and_filterable(ctx):
    p1 = _proposed(ctx, note="Prima")
    p2 = _proposed(ctx, note="Seconda")
    ctx["db"].commit()
    extra_billing.reject_proposal(ctx["db"], ctx["finance_user"],
                                  proposal_id=p2.id, reason="no")
    ctx["db"].commit()

    all_ = extra_billing.list_proposals(ctx["db"])
    assert len(all_) == 2
    assert all_[0].id == p2.id  # created_at desc

    only_proposed = extra_billing.list_proposals(ctx["db"], status="proposed")
    assert [p.id for p in only_proposed] == [p1.id]

    by_job = extra_billing.list_proposals(ctx["db"], job_id=ctx["job"].id)
    assert len(by_job) == 2
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/Scripts/python.exe -m pytest tests/test_extra_billing_proposals.py -k "reject_proposal or list_proposals" -v`
Expected: FAIL with `AttributeError` (funzioni non definite)

- [ ] **Step 3: Write minimal implementation**

```python
# app/services/extra_billing.py — aggiungere dopo apply_proposal()

def reject_proposal(db: Session, user, *, proposal_id: int,
                    reason: str) -> ExtraBillingProposal:
    """Rifiuta una proposta con motivo obbligatorio. NON committa."""
    reason = (reason or "").strip()
    if not reason:
        raise ExtraBillingError("reason è obbligatorio per il rifiuto")

    p = _get_proposal_for_review(db, proposal_id)
    p.status = ExtraProposalStatus.rejected
    p.reason = reason
    p.reviewed_by_user_id = user.id
    p.reviewed_at = now_utc()
    db.flush()
    return p


def list_proposals(db: Session, *, job_id: Optional[int] = None,
                   status: Optional[str] = None) -> list[ExtraBillingProposal]:
    """Coda per il Cost Report — tenant-scoped, ordinata created_at desc."""
    q = db.query(ExtraBillingProposal).filter(
        ExtraBillingProposal.tenant_id == current_tenant_id()
    )
    if job_id is not None:
        q = q.filter(ExtraBillingProposal.job_id == job_id)
    if status:
        try:
            status_enum = ExtraProposalStatus(status)
        except ValueError:
            raise ExtraBillingError(f"status non valido: {status}")
        q = q.filter(ExtraBillingProposal.status == status_enum)
    return q.order_by(ExtraBillingProposal.created_at.desc()).all()
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/Scripts/python.exe -m pytest tests/test_extra_billing_proposals.py -v`
Expected: PASS (tutti i test del file verdi)

- [ ] **Step 5: Commit**

```
feat(media): extra billing Fase 4b — service reject_proposal() + list_proposals()

Chiude il servizio: reject terminale con motivo obbligatorio, list
tenant-scoped filtrabile per job/status per la coda del Cost Report.
```

---

### Task 6: `media_ingest.py` — `create_deliverable_and_ingest()`

**Files:**
- Modify: `app/services/media_ingest.py`
- Test: `tests/test_media_ingest.py`

**Interfaces:**
- Consumes: `_validate_path`, `ingest`-internals (Fase 4a), `MediaIngestError`.
- Produces: `create_deliverable_and_ingest(db: Session, user, *, job_id: int, name: str, nature: str, files: list[dict], compute_checksum: bool) -> dict` con shape `{"deliverable_id": int, "created": int, "linked": int, "skipped_duplicates": int}`. Crea la `JobDeliverable` e chiama la stessa pipeline di ingest di Fase 4a **nella stessa funzione** (nessuno stato intermedio: se l'ingest fallisce, la funzione propaga l'eccezione e il chiamante fa rollback anche della `JobDeliverable`, che quindi non viene mai committata). NON committa.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_media_ingest.py — aggiungere in fondo al file
from app.models.models import DeliverableNature as _DN  # già importato in testa, alias solo se serve


def test_create_deliverable_and_ingest_happy_path(ctx):
    f = ctx["vol_root"] / "new_master.mov"
    f.write_bytes(b"bytes")

    out = media_ingest.create_deliverable_and_ingest(
        ctx["db"], ctx["admin"], job_id=ctx["job"].id,
        name="Master aggiuntivo IT", nature="digital",
        files=[{"path": str(f)}], compute_checksum=False,
    )
    assert out["created"] == 1
    assert out["linked"] == 1
    assert out["skipped_duplicates"] == 0

    from app.models.models import JobDeliverable, DeliverableStatus
    jd = ctx["db"].query(JobDeliverable).filter(JobDeliverable.id == out["deliverable_id"]).first()
    assert jd is not None
    assert jd.name == "Master aggiuntivo IT"
    assert jd.status == DeliverableStatus.planned
    assert jd.nature == DeliverableNature.digital
    assert jd.job_id == ctx["job"].id
    assert jd.digital_asset_id is not None


def test_create_deliverable_and_ingest_bad_path_no_orphan_deliverable(ctx):
    outside = ctx["tmp_path"] / "outside.mov"
    outside.write_bytes(b"x")
    from app.models.models import JobDeliverable
    before = ctx["db"].query(JobDeliverable).count()

    with pytest.raises(media_ingest.PathNotAllowedError):
        media_ingest.create_deliverable_and_ingest(
            ctx["db"], ctx["admin"], job_id=ctx["job"].id,
            name="Test", nature="digital",
            files=[{"path": str(outside)}], compute_checksum=False,
        )
    ctx["db"].rollback()  # simula il rollback che farebbe il router
    after = ctx["db"].query(JobDeliverable).count()
    assert after == before  # nessuna JobDeliverable orfana residua


def test_create_deliverable_and_ingest_invalid_nature_raises(ctx):
    f = ctx["vol_root"] / "a.mov"
    f.write_bytes(b"x")
    with pytest.raises(media_ingest.MediaIngestError):
        media_ingest.create_deliverable_and_ingest(
            ctx["db"], ctx["admin"], job_id=ctx["job"].id,
            name="Test", nature="not-a-nature",
            files=[{"path": str(f)}], compute_checksum=False,
        )


def test_create_deliverable_and_ingest_job_not_found_raises(ctx):
    f = ctx["vol_root"] / "a.mov"
    f.write_bytes(b"x")
    with pytest.raises(media_ingest.MediaIngestError):
        media_ingest.create_deliverable_and_ingest(
            ctx["db"], ctx["admin"], job_id=999999,
            name="Test", nature="digital",
            files=[{"path": str(f)}], compute_checksum=False,
        )
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/Scripts/python.exe -m pytest tests/test_media_ingest.py -k create_deliverable_and_ingest -v`
Expected: FAIL with `AttributeError: module 'app.services.media_ingest' has no attribute 'create_deliverable_and_ingest'`

- [ ] **Step 3: Write minimal implementation**

```python
# app/services/media_ingest.py — import aggiuntivo in testa
from app.models.models import DeliverableNature, DeliverableStatus, JobDeliverable as _JobDeliverable
# (JobDeliverable già importato in Fase 4a per _get_deliverable_for_ingest; verificare
#  che l'import esistente copra anche DeliverableNature/DeliverableStatus, altrimenti aggiungerli)

# app/services/media_ingest.py — aggiungere dopo ingest()

def create_deliverable_and_ingest(db: Session, user, *, job_id: int, name: str,
                                  nature: str, files: list[dict],
                                  compute_checksum: bool) -> dict:
    """Crea una JobDeliverable nuova (status=planned) e associa i file
    selezionati nella STESSA funzione di ingest() (Fase 4a). Nessuno stato
    intermedio: se un file fallisce validazione, la JobDeliverable creata
    qui va in rollback insieme (responsabilità del chiamante/router, come
    per ingest() — questa funzione non committa mai)."""
    tid = current_tenant_id()
    job = db.query(Job).filter(
        Job.id == job_id, Job.tenant_id == tid
    ).first()
    if job is None:
        raise MediaIngestError(f"Job #{job_id} non trovato")

    try:
        nature_enum = DeliverableNature(nature)
    except ValueError:
        raise MediaIngestError(f"nature invalida: {nature}")

    jd = JobDeliverable(
        tenant_id=tid,
        job_id=job.id,
        name=(name or "").strip()[:255] or "Consegna senza nome",
        nature=nature_enum,
        status=DeliverableStatus.planned,
    )
    db.add(jd)
    db.flush()

    result = ingest(db, user, deliverable_id=jd.id, files=files,
                    compute_checksum=compute_checksum)
    return result
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/Scripts/python.exe -m pytest tests/test_media_ingest.py -v`
Expected: PASS (tutti i test del file, Fase 4a + 4b, verdi)

- [ ] **Step 5: Commit**

```
feat(media): extra billing Fase 4b — service create_deliverable_and_ingest()

Crea JobDeliverable(status=planned) + riusa la pipeline ingest() di
Fase 4a nella stessa funzione: nessuno stato intermedio, il rollback
del chiamante annulla anche la consegna se l'ingest fallisce.
```

---

### Task 7: Router `media.py` — `POST /media/api/deliverables`

**Files:**
- Modify: `app/routers/media.py`
- Test: `tests/test_media_api.py`

**Interfaces:**
- Consumes: `media_ingest.create_deliverable_and_ingest`, `media_ingest.MediaIngestError`, `media_ingest.PathNotAllowedError`, `media_ingest.PathNotFoundError` (Task 6), `_parse_items` (esistente).
- Produces: `POST /media/api/deliverables` (Form: `job_id`, `name`, `nature`, `files` JSON string, `compute_checksum`) → 200 `{"deliverable_id","created","linked","skipped_duplicates"}`; 404 se job non trovato; 400 se nature invalida o path file non trovato; 403 se path fuori whitelist.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_media_api.py — aggiungere in fondo al file

def test_create_deliverable_ok(client, monkeypatch):
    c, s = client
    import app.routers.media as m
    monkeypatch.setattr(m.media_ingest, "create_deliverable_and_ingest",
                        lambda db, u, **k: {"deliverable_id": 42, "created": 1,
                                            "linked": 1, "skipped_duplicates": 0})
    r = c.post("/media/api/deliverables", data={
        "job_id": "1", "name": "Master extra", "nature": "digital",
        "files": '[{"path":"/vol/a.mov"}]', "compute_checksum": "false",
    })
    assert r.status_code == 200
    assert r.json()["deliverable_id"] == 42


def test_create_deliverable_job_not_found_404(client, monkeypatch):
    c, s = client
    import app.routers.media as m
    def _raise(db, u, **k):
        raise m.media_ingest.MediaIngestError("Job non trovato")
    monkeypatch.setattr(m.media_ingest, "create_deliverable_and_ingest", _raise)
    r = c.post("/media/api/deliverables", data={
        "job_id": "999", "name": "X", "nature": "digital",
        "files": '[{"path":"/vol/a.mov"}]', "compute_checksum": "false",
    })
    assert r.status_code == 404


def test_create_deliverable_path_outside_whitelist_403(client, monkeypatch):
    c, s = client
    import app.routers.media as m
    def _raise(db, u, **k):
        raise m.media_ingest.PathNotAllowedError("nope")
    monkeypatch.setattr(m.media_ingest, "create_deliverable_and_ingest", _raise)
    r = c.post("/media/api/deliverables", data={
        "job_id": "1", "name": "X", "nature": "digital",
        "files": '[{"path":"/etc/passwd"}]', "compute_checksum": "false",
    })
    assert r.status_code == 403


def test_create_deliverable_denied_viewer(client):
    c, s = client
    vc = _viewer_client(s)
    r = vc.post("/media/api/deliverables", data={
        "job_id": "1", "name": "X", "nature": "digital",
        "files": "[]", "compute_checksum": "false",
    })
    assert r.status_code == 403
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/Scripts/python.exe -m pytest tests/test_media_api.py -k create_deliverable -v`
Expected: FAIL with `404 Not Found` (endpoint non esiste) sul primo assert

- [ ] **Step 3: Write minimal implementation**

```python
# app/routers/media.py — nuovo endpoint, dopo media_ingest_endpoint()

@router.post("/api/deliverables")
async def media_create_deliverable(
    user=_Gate, db: Session = Depends(get_db),
    job_id: int = Form(...), name: str = Form(...), nature: str = Form("digital"),
    files: str = Form(...), compute_checksum: bool = Form(False),
):
    parsed = _parse_items(files)
    try:
        out = media_ingest.create_deliverable_and_ingest(
            db, user, job_id=job_id, name=name, nature=nature,
            files=parsed, compute_checksum=compute_checksum,
        )
        db.commit()
    except media_ingest.MediaIngestError as e:
        db.rollback()
        raise HTTPException(404, str(e))
    except media_ingest.PathNotAllowedError as e:
        db.rollback()
        raise HTTPException(403, str(e))
    except media_ingest.PathNotFoundError as e:
        db.rollback()
        raise HTTPException(400, str(e))
    except Exception:
        db.rollback()
        raise
    return out
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/Scripts/python.exe -m pytest tests/test_media_api.py -k create_deliverable -v`
Expected: PASS (4 passed)

- [ ] **Step 5: Commit**

```
feat(media): extra billing Fase 4b — router POST /media/api/deliverables

Errore MediaIngestError->404 include "nature invalida" (400 sarebbe
più corretto semanticamente ma manteniamo coerenza con l'unica
eccezione applicativa del service — vedi nota test nature invalida
sotto Task 6, verificare in review se serve distinguere 400/404).
```

> **Nota per l'esecutore**: `create_deliverable_and_ingest` solleva `MediaIngestError` sia per "job non trovato" (semanticamente 404) sia per "nature invalida" (semanticamente 400). Il Task 6 li unifica sotto la stessa eccezione per semplicità del service; il router li mappa entrambi a 404 come scritto sopra. Se in review questo sembra sbagliato (un client che manda una nature invalida riceve 404 invece di 400), è un miglioramento legittimo da fare qui: separare le due condizioni in eccezioni distinte (`MediaIngestError` per non-trovato, riuso di un nuovo `ValueError`-derivato per validazione) — non è bloccante per la Fase 4b, annotarlo come follow-up se non lo si sistema subito.

---

### Task 8: Router `media.py` — `POST /media/api/extra-proposals`

**Files:**
- Modify: `app/routers/media.py`
- Test: `tests/test_media_api.py`

**Interfaces:**
- Consumes: `extra_billing.create_proposal`, `extra_billing.ExtraBillingError` (Task 3).
- Produces: `POST /media/api/extra-proposals` (Form: `job_id`, `job_deliverable_id` opzionale, `note` opzionale, `suggested_price_item_id` opzionale) → 200 rappresentazione proposta; 400/404 su `ExtraBillingError` (distinzione by message pattern non necessaria: il service solleva sempre la stessa eccezione per "non trovato" e per "vuota" — il router usa 400 uniformemente perché è un errore di input utente in entrambi i casi, non uno stato di sistema mancante come in `MediaIngestError`).

- [ ] **Step 1: Write the failing test**

```python
# tests/test_media_api.py — aggiungere in fondo al file

def test_create_extra_proposal_ok(client, monkeypatch):
    c, s = client
    import app.routers.media as m
    from app.services import extra_billing as _eb

    class _FakeProposal:
        id = 7
        status = "proposed"
        job_id = 1
        job_deliverable_id = None
        note = "nota"
        suggested_price_item_id = None

    monkeypatch.setattr(m, "extra_billing", _eb)
    monkeypatch.setattr(_eb, "create_proposal", lambda db, u, **k: _FakeProposal())
    r = c.post("/media/api/extra-proposals", data={
        "job_id": "1", "note": "Cliente ha chiesto un extra",
    })
    assert r.status_code == 200
    assert r.json()["id"] == 7


def test_create_extra_proposal_empty_400(client, monkeypatch):
    c, s = client
    import app.routers.media as m
    from app.services import extra_billing as _eb
    def _raise(db, u, **k):
        raise _eb.ExtraBillingError("vuota")
    monkeypatch.setattr(m, "extra_billing", _eb)
    monkeypatch.setattr(_eb, "create_proposal", _raise)
    r = c.post("/media/api/extra-proposals", data={"job_id": "1"})
    assert r.status_code == 400


def test_create_extra_proposal_denied_viewer(client):
    c, s = client
    vc = _viewer_client(s)
    r = vc.post("/media/api/extra-proposals", data={"job_id": "1", "note": "x"})
    assert r.status_code == 403
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/Scripts/python.exe -m pytest tests/test_media_api.py -k create_extra_proposal -v`
Expected: FAIL with `404 Not Found` (endpoint non esiste)

- [ ] **Step 3: Write minimal implementation**

```python
# app/routers/media.py — import in testa al file
from app.services import extra_billing

# app/routers/media.py — nuovo endpoint, dopo media_create_deliverable()

def _serialize_proposal(p) -> dict:
    return {
        "id": p.id, "status": getattr(p.status, "value", None) or str(p.status),
        "job_id": p.job_id, "job_deliverable_id": p.job_deliverable_id,
        "note": p.note, "suggested_price_item_id": p.suggested_price_item_id,
    }


@router.post("/api/extra-proposals")
async def media_create_extra_proposal(
    user=_Gate, db: Session = Depends(get_db),
    job_id: int = Form(...), job_deliverable_id: int = Form(None),
    note: str = Form(None), suggested_price_item_id: int = Form(None),
):
    try:
        p = extra_billing.create_proposal(
            db, user, job_id=job_id, job_deliverable_id=job_deliverable_id,
            note=note, suggested_price_item_id=suggested_price_item_id,
        )
        db.commit()
    except extra_billing.ExtraBillingError as e:
        db.rollback()
        raise HTTPException(400, str(e))
    return _serialize_proposal(p)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/Scripts/python.exe -m pytest tests/test_media_api.py -v`
Expected: PASS (tutti i test del file, incl. Fase 4a, verdi — nessuna regressione)

- [ ] **Step 5: Commit**

```
feat(media): extra billing Fase 4b — router POST /media/api/extra-proposals

Chiude il lato /media: creazione consegna+ingest e segnalazione extra
entrambe dietro manage_assets. Nessun importo accettato lato operatore.
```

---

### Task 9: Router `finance.py` — `GET/POST /finance/api/extra-proposals*`

**Files:**
- Modify: `app/routers/finance.py`
- Test: `tests/test_finance_extra_proposals.py`

**Interfaces:**
- Consumes: `extra_billing.list_proposals`, `extra_billing.apply_proposal`, `extra_billing.reject_proposal`, `extra_billing.ExtraBillingError` (Task 3-5).
- Produces: `GET /finance/api/extra-proposals?job_id=&status=` → lista; `POST /finance/api/extra-proposals/{id}/apply` (Form: `quantity`, `unit`, `unit_price`) → `JobCostLine` serializzata (riuso `_line_dict` se accessibile, altrimenti serializzazione minima inline); `POST /finance/api/extra-proposals/{id}/reject` (Form: `reason`) → proposta serializzata. Gate: `can_view_finance(current_user_optional(request))`, stesso pattern di `add_cost_line` (jobs.py:371) — NON `Depends(requires_permission(...))` perché il progetto usa entrambi gli stili nello stesso router (`RequireEditInvoices` come dependency vs check inline in `add_cost_line`); qui si segue il pattern inline perché il gate dipende da un permesso già esposto come helper (`can_view_finance`) coerente col resto del flusso extra/JCL.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_finance_extra_proposals.py
"""Fase 4b — router finance.py: GET/POST /finance/api/extra-proposals*.
Pattern JWT-cookie + monkeypatch SessionLocal, replica tests/test_media_api.py."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.main import app
from app.database import get_db, Base
from app.models.models import (
    Tenant, Client, Project, Job, User, UserRole,
    PriceCategory, PriceItem, ExtraBillingProposal, ExtraProposalStatus,
)


@pytest.fixture
def client():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(engine)
    TestingSessionLocal = sessionmaker(bind=engine, expire_on_commit=False)

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    s = TestingSessionLocal()
    s.add(Tenant(id=1, name="T1", slug="t1"))
    s.flush()
    admin = User(id=1, tenant_id=1, email="admin@t.local", full_name="Admin",
                hashed_password="x", role=UserRole.admin, is_active=True)
    viewer = User(id=2, tenant_id=1, email="viewer@t.local", full_name="Viewer",
                 hashed_password="x", role=UserRole.viewer, is_active=True)
    s.add_all([admin, viewer])
    client_ = Client(tenant_id=1, name="Cliente")
    s.add(client_)
    s.flush()
    project = Project(tenant_id=1, code="P1", title="Progetto", client_id=client_.id)
    s.add(project)
    s.flush()
    job = Job(tenant_id=1, code="J1", title="Job", project_id=project.id)
    s.add(job)
    s.commit()

    from app.services.auth import create_access_token  # riusare l'helper JWT esistente nel progetto;
    # se il nome differisce, allinearsi a quello usato in tests/test_media_api.py per il fixture client.
    c = TestClient(app)
    token = create_access_token({"sub": str(admin.id)})
    c.cookies.set("access_token", token)
    yield c, s, job
    app.dependency_overrides.clear()


def _viewer_client(s, job):
    from app.services.auth import create_access_token
    c = TestClient(app)
    token = create_access_token({"sub": "2"})
    c.cookies.set("access_token", token)
    return c


def test_list_extra_proposals(client):
    c, s, job = client
    s.add(ExtraBillingProposal(tenant_id=1, job_id=job.id, proposed_by_user_id=1,
                               note="nota", status=ExtraProposalStatus.proposed))
    s.commit()
    r = c.get("/finance/api/extra-proposals")
    assert r.status_code == 200
    assert len(r.json()) == 1


def test_apply_extra_proposal(client):
    c, s, job = client
    p = ExtraBillingProposal(tenant_id=1, job_id=job.id, proposed_by_user_id=1,
                             note="nota", status=ExtraProposalStatus.proposed)
    s.add(p)
    s.commit()
    r = c.post(f"/finance/api/extra-proposals/{p.id}/apply", data={
        "quantity": "2", "unit": "pc", "unit_price": "100",
    })
    assert r.status_code == 200
    assert r.json()["total_expected"] == 200.0


def test_apply_extra_proposal_already_applied_404(client):
    c, s, job = client
    p = ExtraBillingProposal(tenant_id=1, job_id=job.id, proposed_by_user_id=1,
                             note="nota", status=ExtraProposalStatus.applied)
    s.add(p)
    s.commit()
    r = c.post(f"/finance/api/extra-proposals/{p.id}/apply", data={
        "quantity": "1", "unit": "pc", "unit_price": "10",
    })
    assert r.status_code == 404


def test_reject_extra_proposal(client):
    c, s, job = client
    p = ExtraBillingProposal(tenant_id=1, job_id=job.id, proposed_by_user_id=1,
                             note="nota", status=ExtraProposalStatus.proposed)
    s.add(p)
    s.commit()
    r = c.post(f"/finance/api/extra-proposals/{p.id}/reject", data={"reason": "no budget"})
    assert r.status_code == 200
    assert r.json()["status"] == "rejected"


def test_reject_extra_proposal_no_reason_400(client):
    c, s, job = client
    p = ExtraBillingProposal(tenant_id=1, job_id=job.id, proposed_by_user_id=1,
                             note="nota", status=ExtraProposalStatus.proposed)
    s.add(p)
    s.commit()
    r = c.post(f"/finance/api/extra-proposals/{p.id}/reject", data={"reason": ""})
    assert r.status_code == 400


def test_apply_extra_proposal_denied_no_finance(client):
    c, s, job = client
    vc = _viewer_client(s, job)
    p = ExtraBillingProposal(tenant_id=1, job_id=job.id, proposed_by_user_id=1,
                             note="nota", status=ExtraProposalStatus.proposed)
    s.add(p)
    s.commit()
    r = vc.post(f"/finance/api/extra-proposals/{p.id}/apply", data={
        "quantity": "1", "unit": "pc", "unit_price": "10",
    })
    assert r.status_code == 403
```

**Nota per l'esecutore**: verificare PRIMA di scrivere il file definitivo quale sia l'helper reale per generare un JWT di test nel progetto (`tests/test_media_api.py` e `tests/test_media_ingest.py` lo usano già — leggere l'inizio di `tests/test_media_api.py` per il fixture `client` esatto, inclusi nome del modulo auth e nome del cookie, e replicarlo 1:1 invece di indovinare `app.services.auth.create_access_token`/`"access_token"` come sopra). Il nome dell'helper JWT non è stato verificato in questa fase di design — è l'unico punto di questo piano con un dettaglio da confermare leggendo il codice reale prima di scrivere il test.

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/Scripts/python.exe -m pytest tests/test_finance_extra_proposals.py -v`
Expected: FAIL — `404 Not Found` sui primi assert (endpoint non esistono ancora), o errore di import/fixture da correggere prima (vedi nota sopra).

- [ ] **Step 3: Write minimal implementation**

```python
# app/routers/finance.py — import in testa al file
from app.services import extra_billing
from app.services.rbac import can_view_finance, current_user_optional

# app/routers/finance.py — nuovi endpoint, in fondo al file (dopo send_invoice_email)

def _proposal_dict(p) -> dict:
    return {
        "id": p.id, "status": getattr(p.status, "value", None) or str(p.status),
        "job_id": p.job_id, "job_deliverable_id": p.job_deliverable_id,
        "note": p.note, "suggested_price_item_id": p.suggested_price_item_id,
        "proposed_by_user_id": p.proposed_by_user_id,
        "applied_cost_line_id": p.applied_cost_line_id,
        "reviewed_by_user_id": p.reviewed_by_user_id,
        "reason": p.reason,
        "created_at": str(p.created_at) if p.created_at else None,
        "reviewed_at": str(p.reviewed_at) if p.reviewed_at else None,
    }


@router.get("/api/extra-proposals")
async def list_extra_proposals(
    request: Request, job_id: Optional[int] = None, status: Optional[str] = None,
    db: Session = Depends(get_db),
):
    if not can_view_finance(current_user_optional(request)):
        raise HTTPException(403, "Permesso negato (richiede view_finance)")
    try:
        rows = extra_billing.list_proposals(db, job_id=job_id, status=status)
    except extra_billing.ExtraBillingError as e:
        raise HTTPException(400, str(e))
    return [_proposal_dict(p) for p in rows]


@router.post("/api/extra-proposals/{proposal_id}/apply")
async def apply_extra_proposal(
    proposal_id: int, request: Request,
    quantity: float = Form(...), unit: str = Form("pc"), unit_price: float = Form(0.0),
    db: Session = Depends(get_db),
):
    if not can_view_finance(current_user_optional(request)):
        raise HTTPException(403, "Permesso negato (richiede view_finance)")
    user = current_user_optional(request)
    try:
        jcl = extra_billing.apply_proposal(
            db, user, proposal_id=proposal_id, quantity=quantity,
            unit=unit, unit_price=unit_price,
        )
        db.commit()
    except extra_billing.ExtraBillingError as e:
        db.rollback()
        msg = str(e)
        code = 404 if "non trovata" in msg else 400
        raise HTTPException(code, msg)
    db.refresh(jcl)
    return {
        "id": jcl.id, "job_id": jcl.job_id, "description": jcl.description,
        "quantity_quoted": jcl.quantity_quoted, "unit": jcl.unit,
        "unit_price": jcl.unit_price, "total_quoted": jcl.total_quoted,
        "total_expected": jcl.total_expected, "is_extra": jcl.is_extra,
    }


@router.post("/api/extra-proposals/{proposal_id}/reject")
async def reject_extra_proposal(
    proposal_id: int, request: Request,
    reason: str = Form(...), db: Session = Depends(get_db),
):
    if not can_view_finance(current_user_optional(request)):
        raise HTTPException(403, "Permesso negato (richiede view_finance)")
    user = current_user_optional(request)
    try:
        p = extra_billing.reject_proposal(db, user, proposal_id=proposal_id, reason=reason)
        db.commit()
    except extra_billing.ExtraBillingError as e:
        db.rollback()
        msg = str(e)
        code = 404 if "non trovata" in msg else 400
        raise HTTPException(code, msg)
    return _proposal_dict(p)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/Scripts/python.exe -m pytest tests/test_finance_extra_proposals.py -v`
Expected: PASS (tutti i test del file)

Run anche l'intera suite Media + Finance per non-regressione: `.venv/Scripts/python.exe -m pytest tests/test_media_ingest.py tests/test_media_api.py tests/test_extra_billing_proposals.py tests/test_finance_extra_proposals.py -v`
Expected: tutti verdi.

- [ ] **Step 5: Commit**

```
feat(media): extra billing Fase 4b — router GET/POST /finance/api/extra-proposals*

Chiude il Blocco A: list/apply/reject dietro view_finance (stesso
gate di add_cost_line). apply crea una JobCostLine identica a quella
di un extra manuale; la proposta diventa terminale in entrambi i casi.
```

---

### Checkpoint Blocco A — cache-buster + smoke

- [ ] **Step 1: Bump versione in `app/main.py`**

```python
# da: app = FastAPI(title="Claqo", version="3.5.0-alpha.172.271", lifespan=lifespan)
# a:
app = FastAPI(title="Claqo", version="3.5.0-alpha.172.272", lifespan=lifespan)
```

- [ ] **Step 2: Regressione pytest completa dell'area toccata**

Run: `.venv/Scripts/python.exe -m pytest tests/test_media_ingest.py tests/test_media_api.py tests/test_media_library.py tests/test_extra_billing_proposals.py tests/test_finance_extra_proposals.py -v`
Expected: tutti verdi.

- [ ] **Step 3: Relaunch uvicorn no-reload, 127.0.0.1**

Uccidere processi uvicorn precedenti (`feedback_uvicorn_reload_orphans_smoke`).
Run: `.venv/Scripts/python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000` (background, NO `--reload`)
Expected: boot pulito, log `[lifespan]` senza errori da `_auto_migrate_extra_billing`.

- [ ] **Step 4: Smoke backend via browser (nessuna UI nuova ancora)**

Con Playwright MCP: naviga a `http://127.0.0.1:8000/media`, login admin, `browser_console_messages` vuoto. Poi via `browser_evaluate`:

```js
const r = await fetch('/finance/api/extra-proposals', {credentials: 'include'});
const j = await r.json();
// atteso: array (vuoto se nessuna proposta esistente sul DB di test/dev)
```

Expected: `r.status === 200`, `Array.isArray(j)`.

- [ ] **Step 5: Commit versione**

```
chore(media): bump v3.5.0-alpha.172.272 — cache-buster fine blocco backend extra billing
```

---

## Blocco B — Frontend Media (toggle nuova consegna + proposta extra)

### Task 10: i18n — chiavi `media.ingest.newDeliv.*` e `media.ingest.extra.*` (5 lingue)

**Files:**
- Modify: `app/static/js/i18n.js`

**Interfaces:**
- Produces: chiavi lette da `mfT('media.ingest.newDeliv.*')`/`mfT('media.ingest.extra.*')` in `media_ingest.js` (Task 12) e nel markup (Task 11).

- [ ] **Step 1: Verifica pattern esistente**

Run: `grep -n "media.ingest.pickDeliverable" app/static/js/i18n.js` (o ricerca equivalente) per confermare il punto di inserimento accanto alle chiavi `media.ingest.*` di Fase 4a.

- [ ] **Step 2: Aggiungi le chiavi**

```javascript
// app/static/js/i18n.js — subito dopo il blocco 'media.ingest.*' di Fase 4a

'media.ingest.mode.existing':  {it: 'Consegna esistente', en: 'Existing deliverable', fr: 'Livraison existante', de: 'Bestehende Lieferung', es: 'Entrega existente'},
'media.ingest.mode.new':       {it: 'Nuova consegna', en: 'New deliverable', fr: 'Nouvelle livraison', de: 'Neue Lieferung', es: 'Nueva entrega'},
'media.ingest.newDeliv.job':   {it: 'Job', en: 'Job', fr: 'Job', de: 'Job', es: 'Job'},
'media.ingest.newDeliv.name':  {it: 'Nome consegna', en: 'Deliverable name', fr: 'Nom de la livraison', de: 'Name der Lieferung', es: 'Nombre de la entrega'},
'media.ingest.newDeliv.nature':{it: 'Natura', en: 'Nature', fr: 'Nature', de: 'Art', es: 'Naturaleza'},
'media.ingest.newDeliv.nature.digital': {it: 'Digitale', en: 'Digital', fr: 'Numérique', de: 'Digital', es: 'Digital'},
'media.ingest.newDeliv.nature.physical':{it: 'Fisica', en: 'Physical', fr: 'Physique', de: 'Physisch', es: 'Física'},
'media.ingest.newDeliv.pickJob':{it: 'Seleziona un job', en: 'Select a job', fr: 'Sélectionnez un job', de: 'Job auswählen', es: 'Selecciona un job'},
'media.ingest.newDeliv.nameRequired':{it: 'Il nome della consegna è obbligatorio', en: 'Deliverable name is required', fr: 'Le nom de la livraison est obligatoire', de: 'Name der Lieferung ist erforderlich', es: 'El nombre de la entrega es obligatorio'},
'media.ingest.extra.toggle':   {it: 'Segnala extra da fatturare', en: 'Flag billable extra', fr: 'Signaler un extra facturable', de: 'Abrechenbaren Extra melden', es: 'Señalar extra facturable'},
'media.ingest.extra.note':     {it: 'Nota per finance (cosa è successo, cosa è stato chiesto)', en: 'Note for finance (what happened, what was requested)', fr: 'Note pour la finance (ce qui s\'est passé, ce qui a été demandé)', de: 'Notiz für Finance (was passiert ist, was angefragt wurde)', es: 'Nota para finanzas (qué pasó, qué se pidió)'},
'media.ingest.extra.priceItem':{it: 'Voce di listino suggerita (opzionale)', en: 'Suggested price list item (optional)', fr: 'Article de tarif suggéré (facultatif)', de: 'Vorgeschlagene Preislistenposition (optional)', es: 'Artículo de tarifa sugerido (opcional)'},
'media.ingest.extra.emptyError':{it: 'Scrivi una nota o seleziona una voce di listino', en: 'Write a note or select a price list item', fr: 'Écrivez une note ou sélectionnez un article', de: 'Notiz schreiben oder Preisposition auswählen', es: 'Escribe una nota o selecciona un artículo'},
'media.ingest.extra.done':     {it: 'Extra segnalato: finance lo rivedrà nel Cost Report', en: 'Extra flagged: finance will review it in the Cost Report', fr: 'Extra signalé : la finance le vérifiera dans le Cost Report', de: 'Extra gemeldet: Finance prüft es im Cost Report', es: 'Extra señalado: finanzas lo revisará en el Cost Report'},
'media.ingest.extra.error':    {it: 'Errore durante la segnalazione extra', en: 'Error flagging extra', fr: 'Erreur lors du signalement de l\'extra', de: 'Fehler beim Melden des Extras', es: 'Error al señalar el extra'},
```

- [ ] **Step 3: Verifica sintassi JS valida**

Run: `node --check app/static/js/i18n.js`
Expected: nessun output (0 = sintassi valida)

- [ ] **Step 4: Commit**

```
feat(media): extra billing Fase 4b — chiavi i18n media.ingest.newDeliv/extra.* (5 lingue)
```

---

### Task 11: Markup — toggle "Nuova consegna" + blocco "Segnala extra" nel modal ingest

**Files:**
- Modify: `app/templates/pages/media_library.html`

**Interfaces:**
- Consumes: chiavi `media.ingest.newDeliv.*`, `media.ingest.extra.*` (Task 10), DOM ids del modal esistente (Task 8 Fase 4a: `media-ingest-modal`, `media-ingest-deliverable`, ecc.).
- Produces: nuovi DOM ids consumati da `media_ingest.js` (Task 12): `media-ingest-mode-existing`, `media-ingest-mode-new`, `media-ingest-newdeliv-block`, `media-ingest-newdeliv-job`, `media-ingest-newdeliv-name`, `media-ingest-newdeliv-nature`, `media-ingest-extra-toggle`, `media-ingest-extra-block`, `media-ingest-extra-note`, `media-ingest-extra-priceitem`.

- [ ] **Step 1: Toggle modalità (radio) sopra il picker progetto/consegna esistente**

```html
<!-- app/templates/pages/media_library.html — dentro #media-ingest-modal,
     appena sopra il blocco "width:280px" con progetto/ricerca/consegna
     (Fase 4a). Sostituisce quel blocco con due varianti mostrate via toggle. -->
<div style="width:280px;flex-shrink:0;">
  <div style="display:flex;gap:12px;margin-bottom:10px;">
    <label class="text-sm"><input type="radio" name="media-ingest-mode" id="media-ingest-mode-existing"
           checked onchange="mfMediaIngestModeChange()"> <span data-i18n="media.ingest.mode.existing">Consegna esistente</span></label>
    <label class="text-sm"><input type="radio" name="media-ingest-mode" id="media-ingest-mode-new"
           onchange="mfMediaIngestModeChange()"> <span data-i18n="media.ingest.mode.new">Nuova consegna</span></label>
  </div>

  <!-- Variante A: consegna esistente (markup Fase 4a, invariato) -->
  <div id="media-ingest-existing-block">
    <label class="text-sm" data-i18n="media.fltProject">Progetto</label>
    <select id="media-ingest-project" class="form-select" onchange="mfMediaIngestLoadDeliv()"><option value=""></option></select>
    <label class="text-sm" data-i18n="media.assocSearch">Cerca consegna</label>
    <input type="text" id="media-ingest-search" class="form-input" oninput="mfMediaIngestSearchDebounced()">
    <label class="text-sm" data-i18n="media.assocDeliverable">Consegna</label>
    <select id="media-ingest-deliverable" class="form-select"><option value=""></option></select>
  </div>

  <!-- Variante B: nuova consegna (Fase 4b) -->
  <div id="media-ingest-newdeliv-block" style="display:none;">
    <label class="text-sm" data-i18n="media.ingest.newDeliv.job">Job</label>
    <select id="media-ingest-newdeliv-job" class="form-select"><option value=""></option></select>
    <label class="text-sm" data-i18n="media.ingest.newDeliv.name">Nome consegna</label>
    <input type="text" id="media-ingest-newdeliv-name" class="form-input" maxlength="255">
    <label class="text-sm" data-i18n="media.ingest.newDeliv.nature">Natura</label>
    <select id="media-ingest-newdeliv-nature" class="form-select">
      <option value="digital" data-i18n="media.ingest.newDeliv.nature.digital">Digitale</option>
      <option value="physical" data-i18n="media.ingest.newDeliv.nature.physical">Fisica</option>
    </select>
  </div>

  <!-- Segnala extra: disponibile in ENTRAMBE le modalità (una consegna
       esistente può generare un extra tanto quanto una nuova). -->
  <div style="margin-top:14px;border-top:1px solid var(--border-1,#333);padding-top:10px;">
    <label class="text-sm" style="display:flex;align-items:center;gap:6px;">
      <input type="checkbox" id="media-ingest-extra-toggle" onchange="mfMediaIngestExtraToggle()">
      <span data-i18n="media.ingest.extra.toggle">Segnala extra da fatturare</span>
    </label>
    <div id="media-ingest-extra-block" style="display:none;margin-top:8px;">
      <label class="text-sm" data-i18n="media.ingest.extra.note">Nota per finance</label>
      <textarea id="media-ingest-extra-note" class="form-input" rows="3"></textarea>
      <label class="text-sm" data-i18n="media.ingest.extra.priceItem">Voce di listino suggerita (opzionale)</label>
      <select id="media-ingest-extra-priceitem" class="form-select"><option value=""></option></select>
    </div>
  </div>
</div>
```

- [ ] **Step 2: Verifica manuale — nessun test automatico per template Jinja puro**

Run: `.venv/Scripts/python.exe -c "from jinja2 import Environment, FileSystemLoader; e = Environment(loader=FileSystemLoader('app/templates')); e.get_template('pages/media_library.html'); print('ok')"`
Expected: `ok`

- [ ] **Step 3: Commit**

```
feat(media): extra billing Fase 4b — markup toggle nuova consegna + segnala extra

Wiring JS nel prossimo task — nessuna funzione onclick ancora
definita per i nuovi controlli (script tag già presente da Fase 4a,
media_ingest.js aggiornato nel task successivo).
```

---

### Task 12: `media_ingest.js` — wiring toggle, submit consegna+extra

**Files:**
- Modify: `app/static/js/media_ingest.js`

**Interfaces:**
- Consumes: DOM ids Task 11, `api()`, `openModal()`, `closeModal()`, `escapeHtml()`, `mfT()`, `toast()`, endpoint `POST /media/api/deliverables`, `POST /media/api/extra-proposals`, `GET /media/api/filters` (per popolare job — verificare che ritorni anche `jobs`; se `filter_options` di Fase A espone solo `projects`, aggiungere una chiamata a un endpoint jobs esistente, es. `GET /jobs/api` filtrato per progetto, coerente con altri picker del progetto già presenti in altre pagine — verificare il pattern reale in `media_library.js`/altrove prima di scrivere la funzione definitiva).
- Produces: `mfMediaIngestModeChange()`, `mfMediaIngestExtraToggle()`; **modifica** `mfMediaIngestConfirm()` esistente (Fase 4a) per ramificare su modalità esistente/nuova e per inviare la proposta extra se il toggle è attivo, in sequenza dopo l'ingest/creazione consegna (due chiamate distinte: prima ingest, poi extra-proposal con il `deliverable_id` appena ottenuto — se la seconda fallisce, la prima resta valida: la proposta extra è un passo indipendente, non transazionale con l'ingest, coerente con "l'extra è un segnale, non blocca l'operazione principale").

- [ ] **Step 1: Nessun test automatico JS — verifica via smoke Playwright a fine blocco. Estendi il file esistente.**

```javascript
// app/static/js/media_ingest.js — aggiungere in fondo al file

function mfMediaIngestModeChange() {
  const isNew = document.getElementById('media-ingest-mode-new').checked;
  document.getElementById('media-ingest-existing-block').style.display = isNew ? 'none' : '';
  document.getElementById('media-ingest-newdeliv-block').style.display = isNew ? '' : 'none';
}

function mfMediaIngestExtraToggle() {
  const on = document.getElementById('media-ingest-extra-toggle').checked;
  document.getElementById('media-ingest-extra-block').style.display = on ? '' : 'none';
}

async function _mfMediaIngestSubmitExisting() {
  const did = document.getElementById('media-ingest-deliverable').value;
  if (!did) { toast(mfT('media.ingest.pickDeliverable'), 'error'); return null; }
  if (!_mediaIngestSelected.size) { toast(mfT('media.ingest.selectFileFirst'), 'error'); return null; }

  const fd = new FormData();
  fd.append('deliverable_id', did);
  fd.append('files', JSON.stringify(Array.from(_mediaIngestSelected.values()).map(f => ({path: f.path}))));
  fd.append('compute_checksum', document.getElementById('media-ingest-checksum').checked ? 'true' : 'false');
  const out = await api('POST', '/media/api/ingest', fd);
  return {deliverable_id: parseInt(did, 10), out};
}

async function _mfMediaIngestSubmitNew() {
  const jobId = document.getElementById('media-ingest-newdeliv-job').value;
  const name = document.getElementById('media-ingest-newdeliv-name').value.trim();
  const nature = document.getElementById('media-ingest-newdeliv-nature').value;
  if (!jobId) { toast(mfT('media.ingest.newDeliv.pickJob'), 'error'); return null; }
  if (!name) { toast(mfT('media.ingest.newDeliv.nameRequired'), 'error'); return null; }
  if (!_mediaIngestSelected.size) { toast(mfT('media.ingest.selectFileFirst'), 'error'); return null; }

  const fd = new FormData();
  fd.append('job_id', jobId);
  fd.append('name', name);
  fd.append('nature', nature);
  fd.append('files', JSON.stringify(Array.from(_mediaIngestSelected.values()).map(f => ({path: f.path}))));
  fd.append('compute_checksum', document.getElementById('media-ingest-checksum').checked ? 'true' : 'false');
  const out = await api('POST', '/media/api/deliverables', fd);
  return {deliverable_id: out.deliverable_id, out};
}

async function _mfMediaIngestMaybeSubmitExtra(jobId, deliverableId) {
  if (!document.getElementById('media-ingest-extra-toggle').checked) return;
  const note = document.getElementById('media-ingest-extra-note').value.trim();
  const priceItemId = document.getElementById('media-ingest-extra-priceitem').value;
  if (!note && !priceItemId) { toast(mfT('media.ingest.extra.emptyError'), 'error'); return; }

  const fd = new FormData();
  fd.append('job_id', jobId);
  if (deliverableId) fd.append('job_deliverable_id', deliverableId);
  if (note) fd.append('note', note);
  if (priceItemId) fd.append('suggested_price_item_id', priceItemId);
  try {
    await api('POST', '/media/api/extra-proposals', fd);
    toast(mfT('media.ingest.extra.done'), 'success');
  } catch (e) {
    console.error('extra proposal', e);
    toast(mfT('media.ingest.extra.error'), 'error');
  }
}

// Sovrascrive mfMediaIngestConfirm() di Fase 4a: ora ramifica su modalità.
async function mfMediaIngestConfirm() {
  const isNew = document.getElementById('media-ingest-mode-new').checked;
  let result;
  try {
    result = isNew ? await _mfMediaIngestSubmitNew() : await _mfMediaIngestSubmitExisting();
  } catch (e) {
    console.error('ingest confirm', e);
    toast(mfT('media.ingest.error'), 'error');
    return;
  }
  if (!result) return;  // validazione fallita, toast già mostrato

  toast(mfT('media.ingest.done')
    .replace('{c}', result.out.created).replace('{s}', result.out.skipped_duplicates)
    .replace('{l}', result.out.linked), 'success');

  const jobId = isNew
    ? document.getElementById('media-ingest-newdeliv-job').value
    : document.getElementById('media-ingest-deliverable').selectedOptions[0]?.dataset.jobId;
  await _mfMediaIngestMaybeSubmitExtra(jobId, result.deliverable_id);

  closeModal('media-ingest-modal');
  if (typeof mfMediaLoad === 'function') mfMediaLoad(true);
}
```

**Nota per l'esecutore**: `jobId` nel ramo "consegna esistente" legge `dataset.jobId` da un attributo `data-job-id` che `mfMediaIngestLoadDeliv()` (Fase 4a) non imposta oggi sulle `<option>` — aggiungere `data-job-id="${d.job ? d.job.id : ''}"` alla generazione delle option in `mfMediaIngestLoadDeliv()` come parte di questo task (piccola estensione della funzione esistente, non una riscrittura). Se il job non è risolvibile per una proposta extra su consegna esistente, il campo `job_deliverable_id` basta comunque per il service (Task 3 non richiede `job_id` esplicito se si sceglie di far risalire il job da `job_deliverable_id` sul lato server — **verificare in review se è più robusto derivare `job_id` server-side da `job_deliverable_id` quando fornito**, evitando questa dipendenza da un data-attribute lato client. Se si adotta questa strada, il service `create_proposal` va esteso per rendere `job_id` opzionale quando `job_deliverable_id` è presente, risolvendo il job dalla consegna — annotare la decisione presa nel commit).

- [ ] **Step 2: Estendi `mfMediaIngestLoadDeliv()` esistente con `data-job-id` + popola il picker job per la modalità nuova**

```javascript
// app/static/js/media_ingest.js — dentro mfMediaIngestLoadDeliv() (Fase 4a),
// modificare la riga di generazione option per includere data-job-id:
  sel.innerHTML = '<option value=""></option>' + list.map(d =>
    `<option value="${d.id}" data-job-id="${d.job ? d.job.id : ''}">${escapeHtml((d.project ? d.project.code + ' · ' : '') + d.name + ' [' + d.status + ']')}</option>`).join('');

// mfMediaIngestOpen() (Fase 4a) — aggiungere il popolamento del picker job
// per la modalità "nuova consegna", verificando quale endpoint jobs esistente
// esporre la lista (job attivi del tenant) — pattern da confermare con Grep
// su altri picker "job" nel progetto prima di scrivere la chiamata reale.
```

- [ ] **Step 3: Verifica sintassi JS valida**

Run: `node --check app/static/js/media_ingest.js`
Expected: nessun output

- [ ] **Step 4: Commit**

```
feat(media): extra billing Fase 4b — media_ingest.js toggle nuova consegna + extra

mfMediaIngestConfirm() ramifica su modalità esistente/nuova; la
segnalazione extra è un passo indipendente non-transazionale dopo
l'ingest/creazione (fallire l'extra non invalida l'ingest riuscito).
```

---

### Task 13: Checkpoint Blocco B — cache-buster + smoke E2E completo

**Files:**
- Modify: `app/main.py`

- [ ] **Step 1: Bump versione**

```python
# da: version="3.5.0-alpha.172.272"  a:
app = FastAPI(title="Claqo", version="3.5.0-alpha.172.273", lifespan=lifespan)
```

- [ ] **Step 2: Regressione pytest completa**

Run: `.venv/Scripts/python.exe -m pytest tests/test_media_ingest.py tests/test_media_api.py tests/test_media_library.py tests/test_extra_billing_proposals.py tests/test_finance_extra_proposals.py -v`
Expected: tutti verdi.

- [ ] **Step 3: Relaunch uvicorn no-reload, 127.0.0.1**

Uccidere processi precedenti. Run: `.venv/Scripts/python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000` (background). **Template modificato in questo blocco: il restart è obbligatorio prima dello smoke** (`feedback_template_change_needs_restart` — Jinja su OneDrive non ricarica a runtime).

- [ ] **Step 4: Smoke Playwright — flusso "nuova consegna + extra" completo**

Con Playwright MCP:

1. Naviga a `/media`, login admin. `browser_console_messages` vuoto.
2. Click `+ Aggiungi asset` → modal si apre.
3. Seleziona un volume, naviga, seleziona 1+ file.
4. Click radio "Nuova consegna" → il blocco progetto/consegna esistente scompare, appare job/nome/natura.
5. Seleziona un job, scrivi un nome consegna, lascia natura=digitale.
6. Spunta "Segnala extra da fatturare" → appare il blocco nota/voce suggerita. Scrivi una nota.
7. Click "Aggiungi e associa" → verifica `POST /media/api/deliverables` → 200 (`browser_network_requests`), poi `POST /media/api/extra-proposals` → 200, due toast di successo in sequenza, modal si chiude.
8. Verifica in `/jobs/{id}` (planning del job scelto) che la nuova `JobDeliverable` compaia con lo stato "Pianificata" e il file associato.
9. `browser_console_messages` finale: zero errori JS.

Expected: tutti gli step passano. Annotare nel report eventuali gap di setup (nessun job/StorageVolume disponibile sul DB di test — non bloccante per il codice, come già annotato in Fase 4a).

- [ ] **Step 5: Commit**

```
chore(media): bump v3.5.0-alpha.172.273 — cache-buster fine Blocco B extra billing

Toggle nuova consegna + segnala extra nel modal ingest. Smoke E2E
browser reale verde. Blocco C (UI Cost Report) prossimo.
```

---

## Blocco C — Finance UI (coda "Proposte extra" nel Cost Report)

### Task 14: i18n — chiavi `extra.*` per la sezione Cost Report (5 lingue)

**Files:**
- Modify: `app/static/js/i18n.js`

**Interfaces:**
- Produces: chiavi lette dallo script inline di `cost_report.html` (Task 16).

- [ ] **Step 1: Aggiungi le chiavi**

```javascript
// app/static/js/i18n.js — nuovo blocco 'extra.*' (sezione Cost Report, distinta
// da 'media.ingest.extra.*' che è lato operatore/modal)

'extra.section.title':    {it: 'Proposte extra', en: 'Extra proposals', fr: 'Propositions extra', de: 'Extra-Vorschläge', es: 'Propuestas extra'},
'extra.section.empty':    {it: 'Nessuna proposta extra in attesa.', en: 'No pending extra proposals.', fr: 'Aucune proposition extra en attente.', de: 'Keine ausstehenden Extra-Vorschläge.', es: 'Ninguna propuesta extra pendiente.'},
'extra.col.note':         {it: 'Nota', en: 'Note', fr: 'Note', de: 'Notiz', es: 'Nota'},
'extra.col.proposedBy':   {it: 'Proposta da', en: 'Proposed by', fr: 'Proposé par', de: 'Vorgeschlagen von', es: 'Propuesto por'},
'extra.col.date':         {it: 'Data', en: 'Date', fr: 'Date', de: 'Datum', es: 'Fecha'},
'extra.col.suggestedItem':{it: 'Voce suggerita', en: 'Suggested item', fr: 'Article suggéré', de: 'Vorgeschlagene Position', es: 'Artículo sugerido'},
'extra.action.apply':     {it: 'Applica', en: 'Apply', fr: 'Appliquer', de: 'Anwenden', es: 'Aplicar'},
'extra.action.reject':    {it: 'Rifiuta', en: 'Reject', fr: 'Rejeter', de: 'Ablehnen', es: 'Rechazar'},
'extra.apply.title':      {it: 'Applica proposta extra', en: 'Apply extra proposal', fr: 'Appliquer la proposition extra', de: 'Extra-Vorschlag anwenden', es: 'Aplicar propuesta extra'},
'extra.apply.quantity':   {it: 'Quantità', en: 'Quantity', fr: 'Quantité', de: 'Menge', es: 'Cantidad'},
'extra.apply.unit':       {it: 'Unità', en: 'Unit', fr: 'Unité', de: 'Einheit', es: 'Unidad'},
'extra.apply.unitPrice':  {it: 'Prezzo unitario', en: 'Unit price', fr: 'Prix unitaire', de: 'Einzelpreis', es: 'Precio unitario'},
'extra.apply.confirm':    {it: 'Conferma applica', en: 'Confirm apply', fr: 'Confirmer', de: 'Bestätigen', es: 'Confirmar'},
'extra.apply.done':       {it: 'Extra applicato: riga costo creata nel job', en: 'Extra applied: cost line created on the job', fr: 'Extra appliqué : ligne de coût créée', de: 'Extra angewendet: Kostenzeile erstellt', es: 'Extra aplicado: línea de coste creada'},
'extra.reject.title':     {it: 'Rifiuta proposta extra', en: 'Reject extra proposal', fr: 'Rejeter la proposition extra', de: 'Extra-Vorschlag ablehnen', es: 'Rechazar propuesta extra'},
'extra.reject.reason':    {it: 'Motivo del rifiuto', en: 'Rejection reason', fr: 'Motif du rejet', de: 'Ablehnungsgrund', es: 'Motivo del rechazo'},
'extra.reject.reasonRequired': {it: 'Il motivo è obbligatorio', en: 'Reason is required', fr: 'Le motif est obligatoire', de: 'Grund ist erforderlich', es: 'El motivo es obligatorio'},
'extra.reject.confirm':   {it: 'Conferma rifiuto', en: 'Confirm reject', fr: 'Confirmer le rejet', de: 'Ablehnung bestätigen', es: 'Confirmar rechazo'},
'extra.reject.done':      {it: 'Proposta rifiutata', en: 'Proposal rejected', fr: 'Proposition rejetée', de: 'Vorschlag abgelehnt', es: 'Propuesta rechazada'},
'extra.error':            {it: 'Errore nella gestione della proposta extra', en: 'Error handling the extra proposal', fr: 'Erreur lors du traitement de la proposition', de: 'Fehler bei der Bearbeitung des Extra-Vorschlags', es: 'Error al gestionar la propuesta extra'},
```

- [ ] **Step 2: Verifica sintassi**

Run: `node --check app/static/js/i18n.js`
Expected: nessun output

- [ ] **Step 3: Commit**

```
feat(media): extra billing Fase 4b — chiavi i18n extra.* (Cost Report, 5 lingue)
```

---

### Task 15: Markup — sezione "Proposte extra" nel dettaglio job del Cost Report

**Files:**
- Modify: `app/templates/pages/cost_report.html`

**Interfaces:**
- Consumes: chiavi `extra.*` (Task 14).
- Produces: DOM ids consumati dallo script inline (Task 16): `extra-proposals-card`, `extra-proposals-table`, `extra-apply-modal`, `extra-apply-quantity`, `extra-apply-unit`, `extra-apply-unitprice`, `extra-reject-modal`, `extra-reject-reason`.

- [ ] **Step 1: Sezione nel dettaglio job, accanto a `deliverables-card` (riga ~201)**

```html
<!-- app/templates/pages/cost_report.html — dopo la chiusura di #deliverables-card
     (cercare il tag di chiusura corrispondente all'apertura a riga 201),
     stesso livello di annidamento nel dettaglio job. -->
<div class="card mb-4" id="extra-proposals-card" style="display:none;">
  <div class="card-header" style="display:flex;justify-content:space-between;align-items:center;">
    <strong data-i18n="extra.section.title">Proposte extra</strong>
  </div>
  <div class="table-wrap">
    <table class="mf-sortable">
      <thead>
        <tr>
          <th data-i18n="extra.col.note">Nota</th>
          <th data-i18n="extra.col.suggestedItem">Voce suggerita</th>
          <th data-i18n="extra.col.proposedBy">Proposta da</th>
          <th data-i18n="extra.col.date">Data</th>
          <th style="width:180px;"></th>
        </tr>
      </thead>
      <tbody id="extra-proposals-table"></tbody>
    </table>
  </div>
  <div id="extra-proposals-empty" class="text-sm text-muted" style="padding:14px;display:none;" data-i18n="extra.section.empty">Nessuna proposta extra in attesa.</div>
</div>

<!-- Modal Applica -->
<div id="extra-apply-modal" class="modal-overlay">
  <div class="modal" style="max-width:420px;">
    <div class="modal-header">
      <strong data-i18n="extra.apply.title">Applica proposta extra</strong>
      <button class="btn btn-ghost btn-icon" onclick="closeModal('extra-apply-modal')">✕</button>
    </div>
    <div class="modal-body">
      <label class="text-sm" data-i18n="extra.apply.quantity">Quantità</label>
      <input type="number" id="extra-apply-quantity" class="form-input" min="0.01" step="0.01" value="1">
      <label class="text-sm" data-i18n="extra.apply.unit">Unità</label>
      <input type="text" id="extra-apply-unit" class="form-input" value="pc">
      <label class="text-sm" data-i18n="extra.apply.unitPrice">Prezzo unitario</label>
      <input type="number" id="extra-apply-unitprice" class="form-input" min="0" step="0.01" value="0">
    </div>
    <div class="modal-footer">
      <button class="btn btn-secondary" onclick="closeModal('extra-apply-modal')" data-i18n="media.cancel">Annulla</button>
      <button class="btn btn-primary" onclick="mfExtraApplyConfirm()" data-i18n="extra.apply.confirm">Conferma applica</button>
    </div>
  </div>
</div>

<!-- Modal Rifiuta -->
<div id="extra-reject-modal" class="modal-overlay">
  <div class="modal" style="max-width:420px;">
    <div class="modal-header">
      <strong data-i18n="extra.reject.title">Rifiuta proposta extra</strong>
      <button class="btn btn-ghost btn-icon" onclick="closeModal('extra-reject-modal')">✕</button>
    </div>
    <div class="modal-body">
      <label class="text-sm" data-i18n="extra.reject.reason">Motivo del rifiuto</label>
      <textarea id="extra-reject-reason" class="form-input" rows="3"></textarea>
    </div>
    <div class="modal-footer">
      <button class="btn btn-secondary" onclick="closeModal('extra-reject-modal')" data-i18n="media.cancel">Annulla</button>
      <button class="btn btn-primary" onclick="mfExtraRejectConfirm()" data-i18n="extra.reject.confirm">Conferma rifiuto</button>
    </div>
  </div>
</div>
```

- [ ] **Step 2: Verifica manuale template Jinja**

Run: `.venv/Scripts/python.exe -c "from jinja2 import Environment, FileSystemLoader; e = Environment(loader=FileSystemLoader('app/templates')); e.get_template('pages/cost_report.html'); print('ok')"`
Expected: `ok`

- [ ] **Step 3: Commit**

```
feat(media): extra billing Fase 4b — markup sezione Proposte extra nel Cost Report

Card nel dettaglio job (accanto a deliverables-card) + modal
applica/rifiuta. Wiring JS nel prossimo task.
```

---

### Task 16: Script inline — caricamento coda, applica, rifiuta

**Files:**
- Modify: `app/templates/pages/cost_report.html` (dentro `{% block scripts %}`, riga 492)

**Interfaces:**
- Consumes: DOM ids Task 15, `api()`, `openModal()`, `closeModal()`, `escapeHtml()`, `mfT()`, `toast()`, endpoint `GET /finance/api/extra-proposals?job_id=`, `POST /finance/api/extra-proposals/{id}/apply`, `POST /finance/api/extra-proposals/{id}/reject`. Va agganciato al caricamento del dettaglio job esistente — cercare la funzione che oggi popola `deliverables-card` (`loadCrDetail`/equivalente, da confermare col nome reale leggendo il file) e aggiungere la chiamata `loadExtraProposals(currentJobId)` nello stesso punto.
- Produces: `loadExtraProposals(jobId)`, `mfExtraOpenApply(proposalId)`, `mfExtraApplyConfirm()`, `mfExtraOpenReject(proposalId)`, `mfExtraRejectConfirm()`.

- [ ] **Step 1: Nessun test automatico JS — verifica via smoke Playwright a fine blocco. Estendi lo script inline esistente.**

```javascript
// app/templates/pages/cost_report.html — dentro {% block scripts %},
// aggiungere in fondo allo script esistente.

let _extraPendingId = null;

async function loadExtraProposals(jobId) {
  if (!jobId) return;
  let rows = [];
  try {
    rows = await api('GET', '/finance/api/extra-proposals?job_id=' + jobId + '&status=proposed');
  } catch (e) {
    console.error('extra proposals load', e);
    return;
  }
  const card = document.getElementById('extra-proposals-card');
  const tbody = document.getElementById('extra-proposals-table');
  const empty = document.getElementById('extra-proposals-empty');
  card.style.display = '';
  if (!rows.length) {
    tbody.innerHTML = '';
    empty.style.display = '';
    return;
  }
  empty.style.display = 'none';
  tbody.innerHTML = rows.map(p => `
    <tr>
      <td>${escapeHtml(p.note || '—')}</td>
      <td>${p.suggested_price_item_id ? '#' + p.suggested_price_item_id : '—'}</td>
      <td>${p.proposed_by_user_id ?? '—'}</td>
      <td>${p.created_at ? escapeHtml(p.created_at.slice(0, 10)) : '—'}</td>
      <td style="text-align:right;">
        <button class="btn btn-primary btn-sm extra-apply-btn" data-id="${p.id}" data-i18n="extra.action.apply">Applica</button>
        <button class="btn btn-secondary btn-sm extra-reject-btn" data-id="${p.id}" data-i18n="extra.action.reject">Rifiuta</button>
      </td>
    </tr>`).join('');

  tbody.querySelectorAll('.extra-apply-btn').forEach(b =>
    b.addEventListener('click', () => mfExtraOpenApply(parseInt(b.dataset.id, 10))));
  tbody.querySelectorAll('.extra-reject-btn').forEach(b =>
    b.addEventListener('click', () => mfExtraOpenReject(parseInt(b.dataset.id, 10))));
}

function mfExtraOpenApply(proposalId) {
  _extraPendingId = proposalId;
  document.getElementById('extra-apply-quantity').value = '1';
  document.getElementById('extra-apply-unit').value = 'pc';
  document.getElementById('extra-apply-unitprice').value = '0';
  openModal('extra-apply-modal');
}

async function mfExtraApplyConfirm() {
  const quantity = document.getElementById('extra-apply-quantity').value;
  const unit = document.getElementById('extra-apply-unit').value.trim() || 'pc';
  const unitPrice = document.getElementById('extra-apply-unitprice').value;
  const fd = new FormData();
  fd.append('quantity', quantity);
  fd.append('unit', unit);
  fd.append('unit_price', unitPrice);
  try {
    await api('POST', `/finance/api/extra-proposals/${_extraPendingId}/apply`, fd);
    toast(mfT('extra.apply.done'), 'success');
    closeModal('extra-apply-modal');
    await loadExtraProposals(currentJobId);
    if (typeof loadCrDetail === 'function') loadCrDetail(currentJobId);  // refresh cost lines — nome funzione da confermare col codice reale
  } catch (e) {
    console.error('extra apply', e);
    toast(mfT('extra.error'), 'error');
  }
}

function mfExtraOpenReject(proposalId) {
  _extraPendingId = proposalId;
  document.getElementById('extra-reject-reason').value = '';
  openModal('extra-reject-modal');
}

async function mfExtraRejectConfirm() {
  const reason = document.getElementById('extra-reject-reason').value.trim();
  if (!reason) { toast(mfT('extra.reject.reasonRequired'), 'error'); return; }
  const fd = new FormData();
  fd.append('reason', reason);
  try {
    await api('POST', `/finance/api/extra-proposals/${_extraPendingId}/reject`, fd);
    toast(mfT('extra.reject.done'), 'success');
    closeModal('extra-reject-modal');
    await loadExtraProposals(currentJobId);
  } catch (e) {
    console.error('extra reject', e);
    toast(mfT('extra.error'), 'error');
  }
}
```

**Nota per l'esecutore**: `currentJobId` è già una variabile globale del file (riga 494, `let currentJobId = null;`) — riusarla, non ridichiararla. Il nome esatto della funzione di refresh cost-lines dopo l'apply (sopra ipotizzato `loadCrDetail`) va confermato leggendo la funzione reale che valorizza `currentReport`/popola la tabella cost-lines al click su una riga della lista cost report — cercarla con `grep -n "currentJobId = " app/templates/pages/cost_report.html` prima di scrivere la chiamata definitiva, e agganciare `loadExtraProposals(currentJobId)` nello stesso punto in cui oggi si popola `deliverables-card`.

- [ ] **Step 2: Verifica sintassi — estrai lo script inline e controlla**

Run (esempio, adattare all'output reale del template): `.venv/Scripts/python.exe -c "
from jinja2 import Environment, FileSystemLoader
e = Environment(loader=FileSystemLoader('app/templates'))
src, *_ = e.loader.get_source(e, 'pages/cost_report.html')
print('ok' if '{% block scripts %}' in src else 'MISSING BLOCK')
"`
Expected: `ok` (verifica minima — la sintassi JS effettiva va controllata visivamente/in browser, essendo dentro un blocco Jinja misto a JS)

- [ ] **Step 3: Commit**

```
feat(media): extra billing Fase 4b — script Cost Report: coda, applica, rifiuta

loadExtraProposals() agganciata al caricamento del dettaglio job
esistente. Applica/Rifiuta seguono lo stesso ciclo modal→confirm→
reload delle altre azioni della pagina.
```

---

### Task 17: Checkpoint Blocco C — cache-buster + smoke E2E finale end-to-end

**Files:**
- Modify: `app/main.py`

- [ ] **Step 1: Bump versione**

```python
app = FastAPI(title="Claqo", version="3.5.0-alpha.172.274", lifespan=lifespan)
```

- [ ] **Step 2: Regressione pytest completa**

Run: `.venv/Scripts/python.exe -m pytest tests/ -v -k "media or extra_billing or finance"`
Expected: tutti verdi, nessuna regressione sulle suite Media/Finance esistenti.

Run anche la suite completa per sicurezza: `.venv/Scripts/python.exe -m pytest tests/ -q`
Expected: nessun fallimento nuovo rispetto al baseline pre-Fase-4b.

- [ ] **Step 3: Relaunch uvicorn no-reload, 127.0.0.1**

Uccidere processi precedenti. Run: `.venv/Scripts/python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000` (background). Template `cost_report.html` modificato in questo blocco → restart obbligatorio prima dello smoke.

- [ ] **Step 4: Smoke Playwright — ciclo completo operatore→finance**

Con Playwright MCP:

1. Ripeti il flusso "nuova consegna + segnala extra" del Task 13 (o riusa una proposta già creata in un run precedente).
2. Naviga a `/cost_report`, apri il dettaglio del job usato al punto 1.
3. Verifica che la card "Proposte extra" (`#extra-proposals-card`) sia visibile e mostri la proposta appena creata (nota leggibile).
4. Click "Applica" → modal si apre → compila quantità/unità/prezzo → conferma → verifica `POST /finance/api/extra-proposals/{id}/apply` → 200, toast successo, la riga sparisce dalla coda (status non più `proposed`).
5. Verifica che la nuova `JobCostLine` compaia nella tabella cost-lines del job (is_extra, importo coerente con quantità×prezzo inseriti).
6. Ripeti dal punto 1 con una seconda proposta, questa volta click "Rifiuta" → compila motivo → conferma → verifica `POST /finance/api/extra-proposals/{id}/reject` → 200, la riga sparisce dalla coda, NESSUNA `JobCostLine` creata.
7. `browser_console_messages` finale su entrambe le pagine (`/media` e `/cost_report`): zero errori JS.

Expected: tutti gli step passano. Se un ruolo `accounting` è disponibile nel seed, ripetere il punto 4 loggato come accounting per confermare che veda/applichi la coda (ha `view_finance` ma non `manage_assets` — non deve vedere il bottone "+ Aggiungi asset" in `/media`, ma deve vedere/applicare la coda in Cost Report).

- [ ] **Step 5: Commit**

```
chore(media): bump v3.5.0-alpha.172.274 — cache-buster fine Fase 4b

Chiude Fase 4b: nuova consegna da /media (reale da subito, status
planned) + coda proposte extra (operatore segnala, finance prezza/
applica/rifiuta). Smoke E2E ciclo completo operatore→finance verde.
```

---

## Note per l'esecutore

- **Punti da confermare col codice reale prima di scrivere il codice finale** (segnalati inline nei task sopra, non bloccanti per l'esecuzione ma da NON indovinare):
  1. Task 9: nome esatto dell'helper JWT di test e nome del cookie di sessione (leggere l'inizio di `tests/test_media_api.py` per il fixture `client` reale).
  2. Task 12: quale endpoint espone la lista job per popolare `#media-ingest-newdeliv-job` (cercare pattern picker "job" già esistenti in altre pagine).
  3. Task 12: se derivare `job_id` per la proposta extra su consegna esistente da un `data-job-id` lato client o risolverlo server-side da `job_deliverable_id` (preferibile — meno stato duplicato lato client; se scelto, estendere `create_proposal` per rendere `job_id` opzionale quando `job_deliverable_id` è presente).
  4. Task 16: nome esatto della funzione che ricarica il dettaglio cost-lines del job dopo una mutazione (`grep -n "currentJobId = " app/templates/pages/cost_report.html`).
  5. Task 7: se separare "job non trovato" (404) da "nature invalida" (400) in `MediaIngestError` — attualmente unificati, annotato come possibile follow-up.
- **Non toccare `JCLBilledSlice` / logica di billing batch**: l'unico punto di contatto è la creazione della `JobCostLine` in `apply_proposal` — da lì in poi il flusso esistente (batch, fattura, slice) prende il sopravvento senza modifiche.
- **Non aggiungere un campo prezzo/importo a `ExtraBillingProposal`**: se durante l'esecuzione sembra comodo (es. per precompilare il form apply dal listino), il precompilamento va fatto **lato JS/UI** leggendo `PriceItem.price_list` al volo quando `suggested_price_item_id` è presente — MAI persistendo un importo sulla proposta stessa (romperebbe l'invariante "l'operatore non prezza").
- Se al momento dello smoke Matteo non ha ancora `StorageVolume`/job di test disponibili, annotarlo come precondizione mancante, non bloccante per il codice (stesso trattamento di Fase 4a).
