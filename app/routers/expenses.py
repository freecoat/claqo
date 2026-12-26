"""Note spese (α.172.408).

Ogni utente compila le proprie e le invia; l'amministrazione (permesso
`manage_expenses`, passaggi configurabili in Impostazioni → Processi) le
approva o le rimanda con un commento, poi registra il rimborso. Nessuno
approva la propria, salvo che sia l'unico a poterlo fare.
"""
from __future__ import annotations

import logging
import math
import uuid
from datetime import date
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse
from sqlalchemy.orm import Session

from app.config import settings
from app.context import current_tenant_id
from app.database import get_db
from app.models import ExpenseClaim, ExpenseItem, Project
from app.services import processes as _proc
from app.services.clock import now_utc
from app.services.copilot_attachments import _validate_magic_bytes
from app.services.project_access import accessible_project_ids, sees_all_projects, user_can_access_project
from app.services.rbac import current_user, has_permission

router = APIRouter(prefix="/expenses", tags=["expenses"])
logger = logging.getLogger(__name__)

CATEGORIES = ("travel", "transport", "meals", "lodging", "km", "materials", "other")
EDITABLE = ("draft", "returned")
RECEIPT_TYPES = {".pdf": "application/pdf", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                 ".png": "image/png", ".webp": "image/webp"}
MAX_RECEIPT = 10 * 1024 * 1024


def receipts_dir() -> Path:
    """Sotto uploads (così segue backup ed export), ma mai servita da /uploads."""
    d = Path(settings.upload_dir) / "expenses"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _tpl():
    from app.main import templates
    return templates


def _log(c: ExpenseClaim, kind: str, user, note: Optional[str] = None) -> None:
    c.history = (c.history or []) + [{
        "kind": kind, "user_id": user.id, "user": user.full_name or user.email,
        "at": now_utc().isoformat(), "note": note, "total": c.total}]


def _move(db: Session, c: ExpenseClaim, new: str) -> None:
    """Cambia stato solo se la nota è ancora quella inviata che abbiamo letto."""
    n = db.query(ExpenseClaim).filter(
        ExpenseClaim.id == c.id, ExpenseClaim.status == "submitted",
        ExpenseClaim.submitted_at == c.submitted_at,
    ).update({"status": new}, synchronize_session=False)
    if n != 1:
        db.rollback()
        raise HTTPException(409, "La nota spese è cambiata nel frattempo: ricaricala")
    c.status = new


def _is_admin_side(user) -> bool:
    return has_permission(user, "manage_expenses")


def _claim(db: Session, claim_id: int, user, own: bool = False) -> ExpenseClaim:
    """La nota se l'utente può vederla: la propria, oppure quelle inviate per
    chi le gestisce (le bozze altrui non si vedono). Altrimenti 404."""
    c = db.query(ExpenseClaim).filter(ExpenseClaim.id == claim_id,
                                      ExpenseClaim.tenant_id == current_tenant_id()).first()
    mine = c is not None and c.user_id == user.id
    if c is None or not (mine or (not own and _is_admin_side(user) and c.status != "draft")):
        raise HTTPException(404, "Nota spese non trovata")
    return c


def _editable(db: Session, claim_id: int, user) -> ExpenseClaim:
    c = _claim(db, claim_id, user, own=True)
    if c.status not in EDITABLE:
        raise HTTPException(400, "La nota spese è già stata inviata: non si modifica")
    return c


def _can_step(db: Session, user, step: str, c: ExpenseClaim) -> bool:
    if not _proc.can_execute(db, user, "expenses", step):
        return False
    if c.user_id != user.id:
        return True
    return all(u.id == user.id for u in _proc.executors(db, "expenses", step))


def _require_step(db: Session, user, step: str, c: ExpenseClaim) -> None:
    _proc.require(db, user, "expenses", step)
    if not _can_step(db, user, step, c):
        raise HTTPException(403, "Non puoi approvare o rimborsare la tua nota spese")


def _notify_owner(db: Session, c: ExpenseClaim, actor, kind: str, title: str, body: Optional[str] = None) -> None:
    from app.models import Notification
    if actor.id == c.user_id:
        return
    db.add(Notification(tenant_id=c.tenant_id, user_id=c.user_id, actor_user_id=actor.id, kind=kind,
                        severity="info", title=title[:255], body=body, link=f"/expenses#{c.id}",
                        payload={"expense_claim_id": c.id}))


def _dict(db: Session, c: ExpenseClaim, user, full: bool = False) -> dict:
    out = {
        "id": c.id, "code": c.code, "title": c.title, "status": c.status, "total": c.total,
        "user_id": c.user_id, "user_name": c.user.full_name or c.user.email,
        "items_count": len(c.items),
        "missing_receipts": sum(1 for i in c.items if not i.receipt_file and i.category != "km"),
        "submitted_at": c.submitted_at.isoformat() if c.submitted_at else None,
        "reimbursed_on": c.reimbursed_on.isoformat() if c.reimbursed_on else None,
        "created_at": c.created_at.isoformat() if c.created_at else None,
    }
    if full:
        mine = c.user_id == user.id
        out.update({
            "returned_note": c.returned_note, "payment_ref": c.payment_ref, "history": c.history or [],
            "items": [{
                "id": i.id, "date": i.item_date.isoformat(), "category": i.category,
                "description": i.description, "amount": i.amount, "km": i.km, "km_rate": i.km_rate,
                "project_id": i.project_id,
                "project": f"{i.project.code} · {i.project.title}" if i.project else None,
                "receipt": i.receipt_name,
            } for i in c.items],
            "actions": {
                "edit": mine and c.status in EDITABLE,
                "submit": mine and c.status in EDITABLE and bool(c.items),
                "withdraw": mine and c.status == "submitted",
                "approve": c.status == "submitted" and _can_step(db, user, "approve", c),
                "reimburse": c.status == "approved" and _can_step(db, user, "reimburse", c),
            },
        })
    return out


# ── Pagina ed elenco ─────────────────────────────────────────

@router.get("", response_class=HTMLResponse)
@router.get("/", response_class=HTMLResponse, include_in_schema=False)
async def expenses_page(request: Request):
    user = current_user(request)
    return _tpl().TemplateResponse("pages/expenses.html", {
        "request": request, "manages": _is_admin_side(user), "categories": CATEGORIES})


@router.get("/api")
async def list_claims(request: Request, scope: str = "mine", status: Optional[str] = None,
                      db: Session = Depends(get_db)):
    user = current_user(request)
    q = db.query(ExpenseClaim).filter(ExpenseClaim.tenant_id == current_tenant_id())
    if scope == "all":
        if not _is_admin_side(user):
            raise HTTPException(403, "Permesso negato")
        q = q.filter(ExpenseClaim.status != "draft")
    else:
        q = q.filter(ExpenseClaim.user_id == user.id)
    if status:
        q = q.filter(ExpenseClaim.status == status)
    return [_dict(db, c, user) for c in q.order_by(ExpenseClaim.created_at.desc(), ExpenseClaim.id.desc())]


@router.get("/api/projects")
async def project_options(request: Request, db: Session = Depends(get_db)):
    """Progetti a cui l'utente può legare una spesa: solo quelli che vede."""
    user = current_user(request)
    q = db.query(Project).filter(Project.tenant_id == current_tenant_id(), Project.deleted_at.is_(None))
    if not sees_all_projects(user):
        q = q.filter(Project.id.in_(accessible_project_ids(user, db)))
    return sorted(({"id": p.id, "label": f"{p.code} · {p.title}"} for p in q), key=lambda x: x["label"].casefold())


def _next_code(db: Session) -> str:
    prefix = f"NS-{date.today().year}-"
    nums = [int(tail) for (code,) in db.query(ExpenseClaim.code).filter(
        ExpenseClaim.tenant_id == current_tenant_id(), ExpenseClaim.code.like(prefix + "%"))
        if (tail := code[len(prefix):]).isdigit()]
    return f"{prefix}{max(nums, default=0) + 1:03d}"


@router.post("/api")
async def create_claim(request: Request, title: str = Form(...), db: Session = Depends(get_db)):
    user = current_user(request)
    title = title.strip()
    if not title:
        raise HTTPException(400, "Scrivi un titolo")
    c = ExpenseClaim(tenant_id=current_tenant_id(), code=_next_code(db), user_id=user.id,
                     title=title[:255], status="draft")
    db.add(c)
    db.commit()
    return _dict(db, c, user, full=True)


@router.get("/api/{claim_id}")
async def get_claim(claim_id: int, request: Request, db: Session = Depends(get_db)):
    user = current_user(request)
    return _dict(db, _claim(db, claim_id, user), user, full=True)


@router.put("/api/{claim_id}")
async def rename_claim(claim_id: int, request: Request, title: str = Form(...), db: Session = Depends(get_db)):
    user = current_user(request)
    c = _editable(db, claim_id, user)
    if not title.strip():
        raise HTTPException(400, "Scrivi un titolo")
    c.title = title.strip()[:255]
    db.commit()
    return _dict(db, c, user, full=True)


@router.delete("/api/{claim_id}")
async def delete_claim(claim_id: int, request: Request, db: Session = Depends(get_db)):
    """Si elimina solo una bozza mai inviata; il resto rimane come traccia."""
    user = current_user(request)
    c = _claim(db, claim_id, user, own=True)
    if c.status != "draft" or c.submitted_at:
        raise HTTPException(400, "Si elimina solo una nota spese mai inviata")
    files = [i.receipt_file for i in c.items if i.receipt_file]
    db.delete(c)
    db.commit()
    for f in files:
        (receipts_dir() / f).unlink(missing_ok=True)
    return {"ok": True}


# ── Voci ─────────────────────────────────────────────────────

def _fill_item(db: Session, user, i: ExpenseItem, item_date: date, category: str, description: str,
               amount: Optional[float], km: Optional[float], km_rate: Optional[float],
               project_id: Optional[int]) -> None:
    if category not in CATEGORIES:
        raise HTTPException(400, "Categoria non valida")
    if not description.strip():
        raise HTTPException(400, "Scrivi una descrizione")
    if item_date > date.today():
        raise HTTPException(400, "La data della spesa è nel futuro")
    if category == "km":
        if any(v is None or not math.isfinite(v) or v <= 0 for v in (km, km_rate)):
            raise HTTPException(400, "Indica chilometri e rimborso al chilometro")
        amount = round(km * km_rate, 2)
    else:
        km = km_rate = None
    if amount is None or not math.isfinite(amount) or not 0 < amount <= 1_000_000:
        raise HTTPException(400, "Importo non valido")
    if project_id and project_id != i.project_id:
        p = db.query(Project).filter(Project.id == project_id, Project.tenant_id == current_tenant_id(),
                                     Project.deleted_at.is_(None)).first()
        if p is None or not user_can_access_project(user, project_id, db):
            raise HTTPException(404, "Progetto non trovato")
    i.item_date, i.category, i.description = item_date, category, description.strip()[:255]
    i.amount, i.km, i.km_rate, i.project_id = round(amount, 2), km, km_rate, project_id or None


@router.post("/api/{claim_id}/items")
async def add_item(claim_id: int, request: Request, item_date: date = Form(...), category: str = Form(...),
                   description: str = Form(...), amount: Optional[float] = Form(None),
                   km: Optional[float] = Form(None), km_rate: Optional[float] = Form(None),
                   project_id: Optional[int] = Form(None), db: Session = Depends(get_db)):
    user = current_user(request)
    c = _editable(db, claim_id, user)
    i = ExpenseItem()
    _fill_item(db, user, i, item_date, category, description, amount, km, km_rate, project_id)
    c.items.append(i)
    db.commit()
    return {"id": i.id, "total": c.total}


def _item(c: ExpenseClaim, item_id: int) -> ExpenseItem:
    i = next((x for x in c.items if x.id == item_id), None)
    if i is None:
        raise HTTPException(404, "Voce non trovata")
    return i


@router.put("/api/{claim_id}/items/{item_id}")
async def edit_item(claim_id: int, item_id: int, request: Request, item_date: date = Form(...),
                    category: str = Form(...), description: str = Form(...),
                    amount: Optional[float] = Form(None), km: Optional[float] = Form(None),
                    km_rate: Optional[float] = Form(None), project_id: Optional[int] = Form(None),
                    db: Session = Depends(get_db)):
    user = current_user(request)
    c = _editable(db, claim_id, user)
    _fill_item(db, user, _item(c, item_id), item_date, category, description, amount, km, km_rate, project_id)
    db.commit()
    return {"id": item_id, "total": c.total}


@router.delete("/api/{claim_id}/items/{item_id}")
async def delete_item(claim_id: int, item_id: int, request: Request, db: Session = Depends(get_db)):
    c = _editable(db, claim_id, current_user(request))
    i = _item(c, item_id)
    f = i.receipt_file
    c.items.remove(i)
    db.commit()
    if f:
        (receipts_dir() / f).unlink(missing_ok=True)
    return {"ok": True, "total": c.total}


def _receipt_bytes(file: UploadFile) -> tuple[str, bytes]:
    ext = Path(file.filename or "").suffix.lower()
    if ext not in RECEIPT_TYPES:
        raise HTTPException(400, "Giustificativo in PDF, JPG, PNG o WEBP")
    data = file.file.read(MAX_RECEIPT + 1)
    if len(data) > MAX_RECEIPT:
        raise HTTPException(413, "File troppo grande (max 10 MB)")
    try:
        _validate_magic_bytes(ext, data)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return ext, data


@router.post("/api/{claim_id}/read-receipt")
def read_receipt(claim_id: int, request: Request, file: UploadFile = File(...), db: Session = Depends(get_db)):
    """Propone le voci leggendo una foto o un PDF. Non salva niente: conferma la persona.

    Funzione sincrona apposta: la risposta dell'IA richiede secondi e gira fuori dal ciclo principale."""
    from app.services import ai_errors, receipt_reader
    from app.services.ai_provider import get_provider_for_user
    user = current_user(request)
    _editable(db, claim_id, user)
    ext, data = _receipt_bytes(file)
    provider = get_provider_for_user(user.id, db)
    if provider is None:
        raise HTTPException(400, "IA non configurata: scegli un fornitore in Impostazioni → AI, oppure scrivi la spesa a mano")
    if not provider.supports_vision():
        raise HTTPException(400, "Il fornitore IA attivo non legge le immagini: scegli per esempio Claude in Impostazioni → AI")
    try:
        images = receipt_reader.to_images(ext, data)
    except receipt_reader.UnreadableFile as e:
        raise HTTPException(400, str(e))
    try:
        return {"items": receipt_reader.read(provider, images)}
    except Exception as e:
        logger.warning("Lettura scontrino non riuscita: %s", type(e).__name__)
        raise HTTPException(502, ai_errors.friendly(e, "Lettura non riuscita: scrivi la spesa a mano"))


@router.post("/api/{claim_id}/items/{item_id}/receipt")
def upload_receipt(claim_id: int, item_id: int, request: Request, file: UploadFile = File(...),
                   db: Session = Depends(get_db)):
    c = _editable(db, claim_id, current_user(request))
    i = _item(c, item_id)
    ext, data = _receipt_bytes(file)
    old, name = i.receipt_file, f"{uuid.uuid4().hex}{ext}"
    (receipts_dir() / name).write_bytes(data)
    i.receipt_file, i.receipt_name = name, Path(file.filename).name[:255]
    db.commit()
    if old:
        (receipts_dir() / old).unlink(missing_ok=True)
    return {"ok": True, "receipt": i.receipt_name}


@router.get("/api/{claim_id}/items/{item_id}/receipt")
async def get_receipt(claim_id: int, item_id: int, request: Request, db: Session = Depends(get_db)):
    i = _item(_claim(db, claim_id, current_user(request)), item_id)
    path = receipts_dir() / i.receipt_file if i.receipt_file else None
    if path is None or not path.is_file():
        raise HTTPException(404, "Giustificativo non trovato")
    return FileResponse(path, media_type=RECEIPT_TYPES.get(path.suffix, "application/octet-stream"),
                        filename=i.receipt_name, content_disposition_type="inline")


# ── Passaggi ─────────────────────────────────────────────────

@router.post("/api/{claim_id}/submit")
async def submit_claim(claim_id: int, request: Request, db: Session = Depends(get_db)):
    user = current_user(request)
    c = _editable(db, claim_id, user)
    if not c.items:
        raise HTTPException(400, "Aggiungi almeno una spesa")
    c.status, c.submitted_at, c.returned_note = "submitted", now_utc(), None
    _log(c, "submitted", user)
    _proc.notify_step(db, "expenses", "approve", None, kind="expense_submitted", actor_user_id=user.id,
                      title=f"Nota spese da approvare: {user.full_name or user.email}",
                      body=f"{c.code} · {c.title} · {c.total:.2f} €", link=f"/expenses#{c.id}")
    db.commit()
    return _dict(db, c, user, full=True)


@router.post("/api/{claim_id}/withdraw")
async def withdraw_claim(claim_id: int, request: Request, db: Session = Depends(get_db)):
    """Chi l'ha inviata la riprende per correggerla, finché non è approvata."""
    user = current_user(request)
    c = _claim(db, claim_id, user, own=True)
    if c.status != "submitted":
        raise HTTPException(400, "Si ritira solo una nota spese in attesa di approvazione")
    _move(db, c, "draft")
    _log(c, "withdrawn", user)
    db.commit()
    return _dict(db, c, user, full=True)


@router.post("/api/{claim_id}/approve")
async def approve_claim(claim_id: int, request: Request, revision: str = Form(""),
                        db: Session = Depends(get_db)):
    """`revision` è il submitted_at della nota che si è letta: se nel frattempo
    è stata ritirata, cambiata e rinviata, non si approva alla cieca."""
    user = current_user(request)
    c = _claim(db, claim_id, user)
    _require_step(db, user, "approve", c)
    if c.status != "submitted":
        raise HTTPException(400, "La nota spese non è in attesa di approvazione")
    if revision != c.submitted_at.isoformat():
        raise HTTPException(409, "La nota spese è cambiata nel frattempo: ricaricala")
    _move(db, c, "approved")
    c.approved_at, c.approved_by_user_id = now_utc(), user.id
    _log(c, "approved", user)
    _notify_owner(db, c, user, "expense_approved", f"Nota spese {c.code} approvata", f"{c.total:.2f} €")
    _proc.notify_step(db, "expenses", "reimburse", None, kind="expense_to_reimburse", actor_user_id=user.id,
                      title=f"Nota spese da rimborsare: {c.user.full_name or c.user.email}",
                      body=f"{c.code} · {c.total:.2f} €", link=f"/expenses#{c.id}")
    db.commit()
    return _dict(db, c, user, full=True)


@router.post("/api/{claim_id}/return")
async def return_claim(claim_id: int, request: Request, note: str = Form(...), db: Session = Depends(get_db)):
    user = current_user(request)
    c = _claim(db, claim_id, user)
    _require_step(db, user, "approve", c)
    note = note.strip()
    if not note:
        raise HTTPException(400, "Scrivi cosa va corretto")
    if c.status != "submitted":
        raise HTTPException(400, "La nota spese non è in attesa di approvazione")
    _move(db, c, "returned")
    c.returned_note = note
    _log(c, "returned", user, note)
    _notify_owner(db, c, user, "expense_returned", f"Nota spese {c.code} da correggere", note[:500])
    db.commit()
    return _dict(db, c, user, full=True)


@router.post("/api/{claim_id}/reimburse")
async def reimburse_claim(claim_id: int, request: Request, paid_on: date = Form(...),
                          payment_ref: Optional[str] = Form(None), db: Session = Depends(get_db)):
    user = current_user(request)
    c = _claim(db, claim_id, user)
    _require_step(db, user, "reimburse", c)
    if c.status != "approved":
        raise HTTPException(400, "Si rimborsa solo una nota spese approvata")
    c.status, c.reimbursed_on = "reimbursed", paid_on
    c.payment_ref = (payment_ref or "").strip()[:120] or None
    _log(c, "reimbursed", user, c.payment_ref)
    _notify_owner(db, c, user, "expense_reimbursed", f"Nota spese {c.code} rimborsata", f"{c.total:.2f} €")
    db.commit()
    return _dict(db, c, user, full=True)
