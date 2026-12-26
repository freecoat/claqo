"""Passaggio automatico degli scaglioni (α.172.415).

Regola di Matteo del 26/12/2026: uno scaglione raggiunto passa da solo
all'amministrazione e al commerciale del progetto, senza un'approvazione.

`run` confronta gli scaglioni fatturabili adesso con quelli già passati
(`billing_step_passages`) e avvisa una volta sola. Se il momento viene tolto il
passaggio si cancella; se l'importo cresce (per esempio un altro preventivo
approvato) si avvisa di nuovo.
"""
from __future__ import annotations

from typing import Optional

from sqlalchemy.orm import Session, joinedload

from app.context import current_tenant_id
from app.models import BillingStepPassage, Project, User
from app.services import billing_steps as _steps
from app.services import processes as _proc
from app.services.clock import now_utc


def _due(o: dict) -> dict[str, float]:
    out: dict[str, float] = {}
    for c in o["clients"]:
        for s in c["steps"]:
            if s["state"] == "due":
                out[s["kind"]] = round(out.get(s["kind"], 0.0) + s["rest"], 2)
    return out


def run(db: Session, projects: Optional[list[Project]] = None) -> int:
    """Passa gli scaglioni appena raggiunti. Ritorna quanti. Non fa commit."""
    tid = current_tenant_id()
    if projects is None:
        projects = db.query(Project).options(joinedload(Project.client)).filter(Project.tenant_id == tid).all()
    data = _steps.overview(db, tid, projects)
    q = db.query(BillingStepPassage).filter(BillingStepPassage.tenant_id == tid)
    if len(projects) <= 50:
        q = q.filter(BillingStepPassage.project_id.in_([p.id for p in projects]))
    done = {(r.project_id, r.kind): r for r in q}
    n = 0
    for p in projects:
        o = data[p.id]
        due = _due(o)
        for kind in _steps.KINDS:
            row, amount = done.get((p.id, kind)), due.get(kind, 0.0)
            if row is not None and not o["moments"][kind]["reached"]:
                db.delete(row)
            elif amount > _steps.EPS and (row is None or amount > (row.amount or 0.0) + _steps.EPS):
                _pass(db, p, kind, amount, row)
                n += 1
    return n


def _pass(db: Session, p: Project, kind: str, amount: float, row: Optional[BillingStepPassage]) -> None:
    from app.services.notifications import notify
    who = p.title + (f" · {p.client.name}" if p.client else "")
    title, body = f"Scaglione da fatturare: {who}", f"{_steps.LABELS[kind]} · {amount:.2f} €"
    ids, _ = _proc.recipients(db, "invoice", "emit", p)
    referent = next(iter(_proc.referent_ids(db, p)), None)
    _proc.notify_step(db, "invoice", "emit", p, kind="billing_step_due", title=title, body=body,
                      link=f"/projects/{p.id}#steps", payload={"billing_step": kind})
    if referent and referent not in ids:
        notify(db, user_ids=[referent], kind="billing_step_due", title=title, body=body,
               link=f"/projects/{p.id}#steps", payload={"project_id": p.id, "billing_step": kind},
               tenant_id=current_tenant_id(), commit=False)
    if row is None:
        row = BillingStepPassage(tenant_id=current_tenant_id(), project_id=p.id, kind=kind)
        db.add(row)
    row.amount, row.passed_at, row.referent_user_id = amount, now_utc(), referent


def for_project(db: Session, project_id: int) -> dict[str, dict]:
    """{scaglione: quando è passato e a quale commerciale}."""
    rows = db.query(BillingStepPassage, User).outerjoin(User, User.id == BillingStepPassage.referent_user_id).filter(
        BillingStepPassage.project_id == project_id, BillingStepPassage.tenant_id == current_tenant_id())
    return {r.kind: {"on": r.passed_at.date().isoformat(), "referent": (u.full_name or u.email) if u else None}
            for r, u in rows}
