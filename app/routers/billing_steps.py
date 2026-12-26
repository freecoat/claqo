"""Scaglioni di fatturazione dei progetti: 30% inizio, 40% color finita, 30% fine (α.172.411)."""
from __future__ import annotations

from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from sqlalchemy.orm import Session, joinedload

from app.context import current_tenant_id
from app.database import get_db
from app.models import AdvancePayment, AdvancePaymentStatus, Project, ProjectBillingStep, User
from app.services import billing_steps as _steps
from app.services import invoice_client as _icl
from app.services import step_passages as _passages
from app.services.project_access import accessible_project_ids, sees_all_projects, user_can_access_project
from app.services.rbac import current_user, has_permission

router = APIRouter(prefix="/finance/api/steps", tags=["billing-steps"])


def _open(request: Request, db: Session, project_id: int, need: str) -> tuple[User, Project]:
    user = current_user(request)
    if not has_permission(user, "view_finance") or not has_permission(user, need):
        raise HTTPException(403, "Permesso negato")
    p = db.query(Project).filter(Project.id == project_id, Project.tenant_id == current_tenant_id()).first()
    # l'amministrazione fattura tutti i progetti, anche quelli su cui non lavora
    if p is None or not (user_can_access_project(user, project_id, db) or has_permission(user, "view_invoices")):
        raise HTTPException(404, "Progetto non trovato")
    return user, p


def _pass_on(db: Session, p: Project) -> None:
    """Salva e, se la correzione rende fatturabile uno scaglione, lo passa subito."""
    db.flush()
    _passages.run(db, [p])
    db.commit()


def _kind(value: str) -> str:
    if value not in _steps.KINDS:
        raise HTTPException(400, "Scaglione non valido")
    return value


def _json(db: Session, o: dict) -> dict:
    names = _icl.client_names(db, {c["client_id"] for c in o["clients"]})
    return {**o,
            "moments": {k: {**m, "on": m["on"].isoformat() if m["on"] else None} for k, m in o["moments"].items()},
            "clients": [{**c, "client": names.get(c["client_id"], "")} for c in o["clients"]]}


def _detail(db: Session, user: User, p: Project) -> dict:
    out = _json(db, _steps.overview(db, current_tenant_id(), [p])[p.id])
    out["outside"] = [{"id": ap.id, "client_id": _icl.advance_client_id(db, ap), "label": ap.label,
                       "amount": ap.amount, "paid": ap.outside_paid, "reference": ap.notes,
                       "date": ap.outside_date.isoformat() if ap.outside_date else None, "used": ap.status != AdvancePaymentStatus.open
                       or (ap.balance_remaining or 0.0) < (ap.amount or 0.0) - 0.01}
                      for ap in _steps.outside_steps(db, current_tenant_id(), [p.id])]
    out["passed"] = _passages.for_project(db, p.id)
    out["can_edit"] = has_permission(user, "edit_projects")
    out["can_bill"] = has_permission(user, "emit_invoices")
    return out


@router.get("")
async def list_steps(request: Request, db: Session = Depends(get_db)):
    """Tutti i progetti con un preventivo o con del lavoro: concordato, complessivo a fine
    lavori, già fatturato, incassato e quanto è fatturabile adesso."""
    user = current_user(request)
    if not has_permission(user, "view_finance"):
        raise HTTPException(403, "Permesso negato")
    q = db.query(Project).options(joinedload(Project.client)).filter(Project.tenant_id == current_tenant_id())
    if not (sees_all_projects(user) or has_permission(user, "view_invoices")):
        q = q.filter(Project.id.in_(accessible_project_ids(user, db) or [-1]))
    projects = q.all()
    data = _steps.overview(db, current_tenant_id(), projects)
    work = _steps.work(db, current_tenant_id())
    names = dict(db.query(User.id, User.full_name).filter(User.tenant_id == current_tenant_id()))
    empty = {"quoted": 0.0, "done": 0.0, "expected": 0.0}
    rows = []
    for p in projects:
        o, w = data[p.id], work.get(p.id, empty)
        # il preventivo può avere voci non ancora entrate in lavorazione: valgono quanto quotato
        diff = round(w["expected"] - w["quoted"], 2)
        if o["agreed"] > 0 or w["expected"] > 0.01 or o["billed"] > 0 or o["extras"]["agreed"] > 0:
            rows.append({"id": p.id, "code": p.code, "title": p.title, "client_id": p.client_id,
                         "client": p.client.name if p.client else "", **_json(db, o),
                         "account": names.get(p.account_manager_user_id) or "",
                         "done": round(w["done"], 2), "diff": diff, "overall": round(o["agreed"] + diff, 2)})
    rows.sort(key=lambda r: (-r["due"], (r["title"] or "").casefold()))
    return {"rows": rows, "totals": {k: round(sum(r[k] for r in rows), 2) for k in ("agreed", "billed", "due", "done", "diff", "overall")}
            | {"paid": round(sum(r["paid"] or 0.0 for r in rows), 2)},
            "can_bill": has_permission(user, "emit_invoices")}


@router.get("/{project_id}")
async def project_steps(project_id: int, request: Request, db: Session = Depends(get_db)):
    user, p = _open(request, db, project_id, "view_finance")
    return _detail(db, user, p)


@router.put("/{project_id}/plan")
async def set_plan(project_id: int, request: Request, start: float = Form(...), color: float = Form(...),
                   end: float = Form(...), db: Session = Depends(get_db)):
    """Percentuali diverse per un progetto: la somma deve fare 100."""
    user, p = _open(request, db, project_id, "edit_projects")
    pct = {"start": start, "color": color, "end": end}
    if not all(0 <= v <= 100 for v in pct.values()) or abs(sum(pct.values()) - 100) > 0.001:
        raise HTTPException(400, "Le tre percentuali devono fare 100")
    for kind, value in pct.items():
        row = _row(db, p, kind)
        row.pct = None if value == _steps.DEFAULT_PCT[kind] else value
        row.updated_by_user_id = user.id
    _pass_on(db, p)
    return _detail(db, user, p)


@router.put("/{project_id}/{kind}")
async def set_moment(project_id: int, kind: str, request: Request, reached: str = Form(...),
                     on: Optional[date] = Form(None), db: Session = Depends(get_db)):
    """Corregge a mano un momento: yes, no, oppure auto per tornare al calcolo."""
    user, p = _open(request, db, project_id, "edit_projects")
    if reached not in ("yes", "no", "auto"):
        raise HTTPException(400, "reached: yes, no oppure auto")
    row = _row(db, p, _kind(kind))
    row.reached = {"yes": True, "no": False, "auto": None}[reached]
    row.reached_on = on if reached == "yes" else None
    row.updated_by_user_id = user.id
    _pass_on(db, p)
    return _detail(db, user, p)


@router.post("/{project_id}/{kind}/billed-outside")
async def billed_outside(project_id: int, kind: str, request: Request, client_id: int = Form(...),
                         reference: str = Form(...), paid: Optional[float] = Form(None),
                         on: Optional[date] = Form(None), db: Session = Depends(get_db)):
    """Lo scaglione è già in una fattura fatta con un altro programma. Claqo non crea
    fatture: registra un acconto, che si scala dal saldo del progetto."""
    user, p = _open(request, db, project_id, "emit_invoices")
    reference = reference.strip()
    if not reference:
        raise HTTPException(400, "Indica il numero della fattura o un riferimento")
    o = _steps.overview(db, current_tenant_id(), [p])[p.id]
    client = next((c for c in o["clients"] if c["client_id"] == client_id), None)
    step = next((s for s in client["steps"] if s["kind"] == _kind(kind)), None) if client else None
    if step is None:
        raise HTTPException(404, "Nessun preventivo approvato per questo cliente")
    if step["state"] != "due":
        raise HTTPException(409, "Questo scaglione è già fatturato oppure non è ancora raggiunto")
    _check_paid(paid, step["rest"])
    db.add(AdvancePayment(
        tenant_id=current_tenant_id(), project_id=p.id, client_id=client_id, invoice_id=None, amount=step["rest"],
        outside_paid=paid, outside_date=_check_date(on),
        balance_remaining=step["rest"], status=AdvancePaymentStatus.open, label=_steps.LABELS[kind],
        notes=reference, created_by_user_id=user.id))
    db.commit()
    return _detail(db, user, p)


def _check_date(on: Optional[date]) -> Optional[date]:
    if on is not None and not date(2000, 1, 1) <= on <= date.today():
        raise HTTPException(400, "La data della fattura non può essere nel futuro")
    return on


def _check_paid(paid: Optional[float], amount: float) -> None:
    if paid is not None and not 0 <= paid <= amount + 0.01:
        raise HTTPException(400, "L'incassato va da zero all'importo dello scaglione")


@router.put("/{project_id}/outside/{advance_id}")
async def edit_outside(project_id: int, advance_id: int, request: Request, reference: str = Form(...),
                       paid: Optional[float] = Form(None), on: Optional[date] = Form(None),
                       db: Session = Depends(get_db)):
    """Numero e data della fattura, e quanto è stato incassato."""
    user, p = _open(request, db, project_id, "emit_invoices")
    ap = _outside(db, p, advance_id)
    if ap.status == AdvancePaymentStatus.cancelled:
        raise HTTPException(409, "Scaglione annullato")
    if not reference.strip():
        raise HTTPException(400, "Indica il numero della fattura o un riferimento")
    _check_paid(paid, ap.amount or 0.0)
    ap.notes, ap.outside_paid, ap.outside_date = reference.strip(), paid, _check_date(on)
    db.commit()
    return _detail(db, user, p)


def _outside(db: Session, p: Project, advance_id: int) -> AdvancePayment:
    ap = db.query(AdvancePayment).filter(
        AdvancePayment.id == advance_id, AdvancePayment.project_id == p.id, AdvancePayment.invoice_id.is_(None),
        AdvancePayment.tenant_id == current_tenant_id()).first()
    if ap is None:
        raise HTTPException(404, "Scaglione non trovato")
    return ap


@router.delete("/{project_id}/outside/{advance_id}")
async def undo_outside(project_id: int, advance_id: int, request: Request, db: Session = Depends(get_db)):
    user, p = _open(request, db, project_id, "emit_invoices")
    ap = _outside(db, p, advance_id)
    if ap.status != AdvancePaymentStatus.open or (ap.balance_remaining or 0.0) < (ap.amount or 0.0) - 0.01:
        raise HTTPException(409, "Già scalato da una fattura: annulla prima quella")
    ap.status = AdvancePaymentStatus.cancelled
    db.commit()
    return _detail(db, user, p)


def _row(db: Session, p: Project, kind: str) -> ProjectBillingStep:
    row = db.query(ProjectBillingStep).filter(ProjectBillingStep.project_id == p.id,
                                              ProjectBillingStep.kind == kind).first()
    if row is None:
        row = ProjectBillingStep(tenant_id=current_tenant_id(), project_id=p.id, kind=kind)
        db.add(row)
    return row
