"""Processi dello studio configurabili (α.172.382, fase 3p).

Decisione di Matteo del 20/12: i processi (preventivo, cost report, fattura)
si definiscono a monte in Impostazioni → Processi. Claqo propone i passaggi
di ogni processo; per ogni passaggio lo studio sceglie:

- se è obbligatorio (solo per i passaggi che si possono saltare);
- chi lo esegue: chi ha il permesso del passaggio, oppure solo alcune persone
  (che devono comunque avere il permesso), oppure l'account manager del
  progetto (se il progetto non ne ha uno: chi ha il permesso);
- chi viene avvisato: gli esecutori, più eventuali persone, e se anche
  per email.

Il registro dei passaggi è nel codice; nel database (`process_step_configs`)
c'è solo la configurazione scelta dallo studio. Senza riga = valori proposti.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from sqlalchemy.orm import Session

from app.context import current_tenant_id
from app.models import ProcessStepConfig, Project, User
from app.services import rbac as _rbac

EXECUTOR_PERMISSION = "permission"      # chi ha il permesso
EXECUTOR_NAMED = "named"                # solo le persone indicate (con il permesso)
EXECUTOR_PROJECT_AM = "project_am"      # l'account manager del progetto
EXECUTOR_MODES = (EXECUTOR_PERMISSION, EXECUTOR_NAMED, EXECUTOR_PROJECT_AM)


@dataclass(frozen=True)
class Step:
    key: str
    label: str
    permission: str
    can_skip: bool = False          # lo studio può renderlo facoltativo
    default_mode: str = EXECUTOR_PERMISSION
    enforced: bool = True           # False = configurabile, applicato dalla 3d


@dataclass(frozen=True)
class Process:
    key: str
    label: str
    steps: tuple = field(default_factory=tuple)


PROCESSES: tuple[Process, ...] = (
    Process("quote", "Preventivo", (
        Step("approve", "Approvazione del preventivo (avvia le lavorazioni)", "approve_quotes",
             default_mode=EXECUTOR_PROJECT_AM),
    )),
    # α.172.384 (3d): il cost report di periodo è il lotto di fatturazione.
    # La validazione dell'account manager è l'approvazione del lotto.
    Process("cost_report", "Cost report", (
        Step("submit", "Il producer valida le lavorazioni e invia il cost report",
             "submit_cost_report"),
        Step("validate", "Validazione del cost report (approva il lotto: rettifiche o rimando al producer)",
             "validate_cost_report", can_skip=True, default_mode=EXECUTOR_PROJECT_AM),
    )),
    Process("invoice", "Fattura", (
        Step("emit", "Emissione della fattura", "emit_invoices"),
        Step("send", "Invio al cliente", "edit_invoices"),
        Step("payment", "Registrazione degli incassi", "edit_invoices"),
    )),
    # α.172.408
    Process("expenses", "Nota spese", (
        Step("approve", "Approvazione della nota spese (o rimando a chi l'ha inviata)", "manage_expenses"),
        Step("reimburse", "Registrazione del rimborso", "manage_expenses"),
    )),
)

_STEPS: dict[tuple[str, str], Step] = {(p.key, s.key): s for p in PROCESSES for s in p.steps}


def get_step(process: str, step: str) -> Step:
    try:
        return _STEPS[(process, step)]
    except KeyError:
        raise ValueError(f"Passaggio sconosciuto: {process}.{step}")


@dataclass
class StepSettings:
    process: str
    step: str
    mandatory: bool
    mode: str
    executor_user_ids: list[int]
    notify_executors: bool
    notify_user_ids: list[int]
    notify_email: bool


def _row(db: Session, process: str, step: str, tenant_id: Optional[int] = None):
    tid = tenant_id if tenant_id is not None else current_tenant_id()
    return db.query(ProcessStepConfig).filter(
        ProcessStepConfig.tenant_id == tid,
        ProcessStepConfig.process == process,
        ProcessStepConfig.step == step,
    ).first()


def step_settings(db: Session, process: str, step: str) -> StepSettings:
    st = get_step(process, step)
    r = _row(db, process, step)
    if r is None:
        return StepSettings(process, step, True, st.default_mode, [], True, [], True)
    mode = r.executor_mode if r.executor_mode in EXECUTOR_MODES else st.default_mode
    return StepSettings(
        process, step,
        mandatory=bool(r.mandatory) if st.can_skip else True,
        mode=mode,
        executor_user_ids=[int(x) for x in (r.executor_user_ids or [])],
        notify_executors=bool(r.notify_executors),
        notify_user_ids=[int(x) for x in (r.notify_user_ids or [])],
        notify_email=bool(r.notify_email),
    )


def is_mandatory(db: Session, process: str, step: str) -> bool:
    return step_settings(db, process, step).mandatory


def can_execute(db: Session, user: Optional[User], process: str, step: str,
                project: Optional[Project] = None) -> bool:
    """Il permesso del passaggio serve sempre; la configurazione può solo
    restringere a persone precise o all'account manager del progetto."""
    if not user:
        return False
    st = get_step(process, step)
    if not _rbac.has_permission(user, st.permission):
        return False
    cfg = step_settings(db, process, step)
    if cfg.mode == EXECUTOR_NAMED:
        return user.id in cfg.executor_user_ids
    if cfg.mode == EXECUTOR_PROJECT_AM:
        # α.172.383 (3d): account manager del progetto o, se manca, il suo
        # diretto superiore (head of dept, poi general manager). Se non c'è
        # nessuno disponibile: chi ha il permesso.
        from app.services.account_manager import effective_referent
        ref = effective_referent(db, project)
        return ref.user is None or ref.user.id == user.id
    return True


def executors(db: Session, process: str, step: str,
              project: Optional[Project] = None) -> list[User]:
    """Utenti attivi del tenant che possono eseguire il passaggio."""
    users = db.query(User).filter(
        User.tenant_id == current_tenant_id(), User.is_active == True,  # noqa: E712
    ).all()
    return [u for u in users if can_execute(db, u, process, step, project)]


def recipients(db: Session, process: str, step: str,
               project: Optional[Project] = None,
               exclude_user_id: Optional[int] = None) -> tuple[list[int], bool]:
    """(id utenti da avvisare, anche via email?) per un passaggio in attesa."""
    cfg = step_settings(db, process, step)
    ids: list[int] = []
    if cfg.notify_executors:
        ids += [u.id for u in executors(db, process, step, project)]
    if cfg.notify_user_ids:
        valid = {u.id for u in db.query(User.id).filter(
            User.tenant_id == current_tenant_id(), User.is_active == True,  # noqa: E712
            User.id.in_(cfg.notify_user_ids)).all()}
        ids += [i for i in cfg.notify_user_ids if i in valid]
    out = sorted({i for i in ids if i != exclude_user_id})
    return out, cfg.notify_email


def notify_step(db: Session, process: str, step: str, project: Optional[Project], *,
                title: str, body: Optional[str] = None, link: Optional[str] = None,
                kind: str, actor_user_id: Optional[int] = None,
                extra_user_ids: tuple = (), severity: str = "info",
                payload: Optional[dict] = None, commit: bool = False) -> int:
    """α.172.384 (3d) — avvisa chi deve eseguire il passaggio (campanella e,
    se il passaggio lo prevede, email riassuntiva). Non solleva mai."""
    from app.models import Notification
    try:
        ids, email = recipients(db, process, step, project, exclude_user_id=actor_user_id)
        extra = {int(i) for i in extra_user_ids if i and i != actor_user_id}
        ids = sorted(set(ids) | extra)
        if project is not None and process != "invoice":
            # α.172.385: avvisi con nome del progetto solo a chi può vederlo.
            # Le fatture no: la contabilità lavora su tutti i lotti da Finanza
            # (view_finance) senza vedere i progetti.
            from app.services.project_access import user_can_access_project
            users = {u.id: u for u in db.query(User).filter(User.id.in_(ids)).all()} if ids else {}
            ids = [i for i in ids if i in users
                   and user_can_access_project(users[i], project.id, db)]
        for uid in ids:
            db.add(Notification(
                tenant_id=current_tenant_id(), user_id=uid, actor_user_id=actor_user_id,
                kind=kind, severity=severity, title=title[:255], body=body, link=link,
                payload={**(payload or {}), "process": process, "step": step,
                         "project_id": project.id if project is not None else None},
                email_pending=bool(email),
            ))
        if commit:
            db.commit()
        return len(ids)
    except Exception:  # pragma: no cover — un avviso non blocca il flusso
        import logging
        logging.getLogger(__name__).exception("notify_step %s.%s", process, step)
        return 0


def referent_ids(db: Session, project: Optional[Project]) -> tuple:
    """L'account manager del progetto o chi lo sostituisce (per gli avvisi)."""
    if project is None:
        return ()
    from app.services.account_manager import effective_referent
    ref = effective_referent(db, project)
    return (ref.user.id,) if ref.user else ()


def invoice_project(db: Session, invoice) -> Optional[Project]:
    """Progetto di una fattura: job, fattura di chiusura, acconto o lotti."""
    from app.models import AdvancePayment, BillingBatch, Job
    pid = None
    if getattr(invoice, "job_id", None):
        job = db.query(Job).filter(Job.id == invoice.job_id).first()
        pid = job.project_id if job else None
    pid = pid or getattr(invoice, "closing_project_id", None)
    if not pid:
        ap = db.query(AdvancePayment).filter(AdvancePayment.invoice_id == invoice.id).first()
        pid = ap.project_id if ap else None
    if not pid:
        b = db.query(BillingBatch).filter(BillingBatch.invoice_id == invoice.id).first()
        pid = b.project_id if b else None
    return db.query(Project).filter(Project.id == pid).first() if pid else None


def require(db: Session, user: Optional[User], process: str, step: str,
            project: Optional[Project] = None) -> None:
    """403 se l'utente non può eseguire il passaggio."""
    from fastapi import HTTPException
    if can_execute(db, user, process, step, project):
        return
    st = get_step(process, step)
    if user is not None and _rbac.has_permission(user, st.permission):
        raise HTTPException(403, f"Questo passaggio ({st.label.lower()}) è assegnato ad altre persone "
                                 f"in Impostazioni → Processi")
    raise HTTPException(403, f"Permesso richiesto per: {st.label.lower()}")
