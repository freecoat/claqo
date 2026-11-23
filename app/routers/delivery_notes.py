"""Bolle di entrata/uscita firmate — porting Frame MAM, fase 2.

v3.5.0-alpha.172.314. Pagine e API sotto /physical-assets/delivery-notes.
La logica (numerazione, movimenti, blocchi, sigillo, PDF) sta in
app/services/delivery_notes.py.
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.context import current_tenant_id
from app.database import get_db
from app.models import Client, DeliveryNote, PhysicalAssetKind, Project
from app.routers.physical_assets import _require_admin, _require_perm
from app.services import delivery_notes as svc
from app.services.clock import now_utc

router = APIRouter(prefix="/physical-assets/delivery-notes", tags=["delivery_notes"])


def _tpl():
    from app.main import templates
    return templates


# ── Pagine ───────────────────────────────────────────────────

@router.get("/", response_class=HTMLResponse)
async def notes_page(request: Request):
    return _tpl().TemplateResponse("pages/delivery_notes.html", {"request": request})


@router.get("/new", response_class=HTMLResponse)
async def new_note_page(request: Request):
    return _tpl().TemplateResponse(
        "pages/delivery_note_new.html",
        {"request": request, "kinds": [k.value for k in PhysicalAssetKind]},
    )


@router.get("/{note_id:int}", response_class=HTMLResponse)
async def note_page(note_id: int, request: Request):
    return _tpl().TemplateResponse("pages/delivery_note_detail.html",
                                   {"request": request, "note_id": note_id})


# ── API ──────────────────────────────────────────────────────

@router.get("/api")
async def list_notes(
    status: Optional[str] = None,
    direction: Optional[str] = None,
    client_id: Optional[int] = None,
    project_id: Optional[int] = None,
    q: Optional[str] = None,
    limit: int = 500,
    db: Session = Depends(get_db),
):
    qry = db.query(DeliveryNote).filter(DeliveryNote.tenant_id == current_tenant_id())
    if status == "to_sign":
        qry = qry.filter(DeliveryNote.is_signed == False, DeliveryNote.is_cancelled == False)  # noqa: E712
    elif status == "signed":
        qry = qry.filter(DeliveryNote.is_signed == True)  # noqa: E712
    elif status == "cancelled":
        qry = qry.filter(DeliveryNote.is_cancelled == True)  # noqa: E712
    elif status:
        raise HTTPException(400, f"Filtro stato non valido: {status}")
    if direction:
        if direction not in ("in", "out"):
            raise HTTPException(400, f"direction non valida: {direction}")
        qry = qry.filter(DeliveryNote.direction == direction)
    if client_id:
        qry = qry.filter(DeliveryNote.client_id == client_id)
    if project_id:
        qry = qry.filter(DeliveryNote.project_id == project_id)
    if q:
        like = f"%{q}%"
        cids = [c for (c,) in db.query(Client.id).filter(
            Client.tenant_id == current_tenant_id(), Client.name.ilike(like)).all()]
        conds = [DeliveryNote.number.ilike(like), DeliveryNote.referent.ilike(like),
                 DeliveryNote.po.ilike(like), DeliveryNote.notes.ilike(like)]
        if cids:
            conds.append(DeliveryNote.client_id.in_(cids))
        qry = qry.filter(or_(*conds))
    notes = qry.order_by(DeliveryNote.note_date.desc(), DeliveryNote.id.desc()).limit(min(limit, 2000)).all()
    return [svc.note_dict(db, n, full=False) for n in notes]


@router.get("/api/counts")
async def note_counts(db: Session = Depends(get_db)):
    """Contatori per le tab (da firmare / firmate / annullate)."""
    base = db.query(func.count(DeliveryNote.id)).filter(DeliveryNote.tenant_id == current_tenant_id())
    return {
        "all": base.scalar() or 0,
        "to_sign": base.filter(DeliveryNote.is_signed == False, DeliveryNote.is_cancelled == False).scalar() or 0,  # noqa: E712
        "signed": base.filter(DeliveryNote.is_signed == True).scalar() or 0,  # noqa: E712
        "cancelled": base.filter(DeliveryNote.is_cancelled == True).scalar() or 0,  # noqa: E712
    }


@router.get("/api/client-address/{client_id}")
async def client_address(client_id: int, db: Session = Depends(get_db)):
    c = db.query(Client).filter(Client.id == client_id, Client.tenant_id == current_tenant_id()).first()
    if not c:
        raise HTTPException(404, "Cliente non trovato")
    return svc.client_address(c)


def _parse_dt(s: Optional[str]) -> datetime:
    if not s:
        return now_utc().replace(microsecond=0)
    try:
        return datetime.fromisoformat(s.replace("Z", "")).replace(microsecond=0, tzinfo=None)
    except ValueError:
        raise HTTPException(400, f"Data non valida: {s!r}")


def _parse_json(raw: Optional[str], what: str, default):
    if not raw:
        return default
    try:
        return json.loads(raw)
    except ValueError:
        raise HTTPException(400, f"{what}: JSON non valido")


@router.post("/api")
async def create_note(
    request: Request,
    direction: str = Form(...),
    client_id: int = Form(...),
    project_id: Optional[int] = Form(None),
    note_date: Optional[str] = Form(None),
    referent: Optional[str] = Form(None),
    po: Optional[str] = Form(None),
    notes: Optional[str] = Form(None),
    recipient_json: Optional[str] = Form(None),
    lines_json: str = Form(...),
    intake_location_id: Optional[int] = Form(None),
    db: Session = Depends(get_db),
):
    user = _require_perm(request)
    lines = _parse_json(lines_json, "Righe", [])
    if not isinstance(lines, list):
        raise HTTPException(400, "Righe: atteso un elenco")
    recipient = _parse_json(recipient_json, "Destinatario", None)
    note = svc.create_note(
        db, direction=direction, client_id=client_id, project_id=project_id or None,
        note_date=_parse_dt(note_date), referent=referent, po=po, notes=notes,
        recipient=recipient if isinstance(recipient, dict) else None, lines=lines,
        intake_location_id=intake_location_id or None, user=user,
    )
    db.flush()
    from app.services import archive_notify
    archive_notify.note_created(db, svc.get_note(db, note.id), getattr(user, "id", None))
    db.commit()
    return svc.note_dict(db, svc.get_note(db, note.id))


@router.get("/api/{note_id}")
async def get_note(note_id: int, db: Session = Depends(get_db)):
    return svc.note_dict(db, svc.get_note(db, note_id))


@router.put("/api/{note_id}")
async def update_note(
    note_id: int,
    request: Request,
    referent: Optional[str] = Form(None),
    po: Optional[str] = Form(None),
    notes: Optional[str] = Form(None),
    recipient_json: Optional[str] = Form(None),
    db: Session = Depends(get_db),
):
    """Intestazione modificabile solo prima della prima firma."""
    _require_perm(request)
    n = svc.get_note(db, note_id)
    svc.assert_editable(n)
    if referent is not None:
        n.referent = referent.strip()[:160] or None
    if po is not None:
        n.po = po.strip()[:120] or None
    if notes is not None:
        n.notes = notes.strip() or None
    if recipient_json is not None:
        rec = _parse_json(recipient_json, "Destinatario", {})
        if not isinstance(rec, dict):
            raise HTTPException(400, "Destinatario: atteso un oggetto")
        old_name = (n.recipient or {}).get("name") or ""
        new = {k: str(rec.get(k) or "")[:300] for k in ("name", "address", "zip_city", "country", "attn")}
        new["name"] = new["name"] or old_name
        n.recipient = new
    db.commit()
    return svc.note_dict(db, svc.get_note(db, note_id))


@router.post("/api/{note_id}/sign")
async def sign_note(
    note_id: int,
    request: Request,
    party: str = Form(...),
    signer_name: str = Form(...),
    image_png: str = Form(...),
    db: Session = Depends(get_db),
):
    user = _require_perm(request)
    n = svc.get_note(db, note_id)
    fwd = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
    ip = fwd or (request.client.host if request.client else None)
    svc.sign(db, n, party=party, signer_name=signer_name, image_png=image_png, user=user,
             device=request.headers.get("user-agent"), ip=ip)
    if n.is_signed:  # seconda firma: bolla sigillata
        from app.services import archive_notify
        archive_notify.note_signed(db, n, getattr(user, "id", None))
    db.commit()
    return svc.note_dict(db, svc.get_note(db, note_id))


@router.post("/api/{note_id}/cancel")
async def cancel_note(
    note_id: int,
    request: Request,
    reason: str = Form(...),
    db: Session = Depends(get_db),
):
    # Solo amministratori dell'archivio (MAM: "Annulla bolla" solo admin).
    user = _require_admin(request)
    n = svc.get_note(db, note_id)
    svc.cancel(db, n, reason=reason, user=user)
    db.commit()
    return svc.note_dict(db, svc.get_note(db, note_id))


@router.get("/api/{note_id}/verify")
async def verify_note(note_id: int, db: Session = Depends(get_db)):
    return svc.verify(svc.get_note(db, note_id))


@router.get("/api/{note_id}/pdf")
async def note_pdf(note_id: int, db: Session = Depends(get_db)):
    n = svc.get_note(db, note_id)
    pdf = svc.render_pdf(db, n)
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in n.number)
    return Response(content=pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="bolla_{safe}.pdf"'})
