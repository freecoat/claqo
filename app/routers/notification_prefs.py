"""Pagina Notifiche (elenco + preferenze), "Segui" — porting Frame MAM, fase 5.

v3.5.0-alpha.172.317. Logica in app/services/archive_notify.py.
"""
from __future__ import annotations

import json
from typing import Optional

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app.context import current_tenant_id
from app.database import get_db
from app.models import NotificationPreference
from app.services import archive_notify as svc
from app.services.rbac import current_user, has_permission

router = APIRouter(prefix="/notifications", tags=["notification_prefs"])


def _tpl():
    from app.main import templates
    return templates


@router.get("/", response_class=HTMLResponse)
async def notifications_page(request: Request):
    return _tpl().TemplateResponse("pages/notifications.html", {"request": request})


@router.get("/api/preferences")
async def get_preferences(request: Request, db: Session = Depends(get_db)):
    user = current_user(request)
    pref = svc.get_pref(db, user)
    staff = svc.is_staff(user)
    types = []
    for k in svc.kinds_for(user):
        title, desc, staff_only = svc.KINDS[k]
        cfg = svc.channel_cfg(pref, k, staff=staff)
        types.append({"kind": k, "title": title, "description": desc, "staff_only": staff_only, **cfg})
    return {
        "staff": staff,
        "types": types,
        "only_followed": bool(pref.only_followed) if pref else False,
        "follows": svc.follows_list(db, user, current_tenant_id()),
        "email_configured": svc.smtp_configured(),
        "has_email": bool(user.email),
    }


@router.put("/api/preferences")
async def save_preferences(
    request: Request,
    types_json: Optional[str] = Form(None),
    only_followed: Optional[bool] = Form(None),
    db: Session = Depends(get_db),
):
    user = current_user(request)
    # prima la validazione, poi le scritture (niente oggetti a metà in sessione)
    raw: dict = {}
    if types_json is not None:
        try:
            raw = json.loads(types_json)
        except ValueError:
            raise HTTPException(400, "types_json non valido")
        if not isinstance(raw, dict):
            raise HTTPException(400, "types_json: atteso un oggetto")
        allowed = set(svc.kinds_for(user))
        for k, v in raw.items():
            if k not in allowed:
                raise HTTPException(400, f"Tipo di notifica non valido: {k}")
            if not isinstance(v, dict):
                raise HTTPException(400, f"{k}: atteso un oggetto")
            for ch, val in v.items():
                if ch not in svc.CHANNELS:
                    raise HTTPException(400, f"{k}: canale non valido: {ch}")
                if not isinstance(val, bool):
                    raise HTTPException(400, f"{k}.{ch}: atteso true/false")
    pref = svc.get_pref(db, user)
    if not pref:
        pref = NotificationPreference(tenant_id=current_tenant_id(), user_id=user.id, types={})
        db.add(pref)
    if raw:
        cur = dict(pref.types or {})
        for k, v in raw.items():
            cur[k] = {**(cur.get(k) or {}), **v}
        pref.types = cur  # nuovo dict: SQLAlchemy vede la modifica del JSON
    if only_followed is not None:
        pref.only_followed = bool(only_followed)
    db.commit()
    return await get_preferences(request, db)


# ── Segui ────────────────────────────────────────────────────

def _check_type(target_type: str):
    if target_type not in svc.FOLLOW_TYPES:
        raise HTTPException(400, f"Tipo non valido: {target_type}")


@router.get("/api/follow")
async def follow_state(request: Request, type: str, id: int, db: Session = Depends(get_db)):
    user = current_user(request)
    _check_type(type)
    return {"type": type, "id": id, "following": svc.is_following(db, user, type, id)}


@router.post("/api/follow")
async def follow_set(
    request: Request,
    type: str = Form(...),
    id: int = Form(...),
    on: bool = Form(...),
    db: Session = Depends(get_db),
):
    user = current_user(request)
    _check_type(type)
    try:
        state = svc.set_follow(db, user, current_tenant_id(), type, id, on)
    except LookupError:
        raise HTTPException(404, "Elemento non trovato")
    db.commit()
    return {"type": type, "id": id, "following": state}


@router.post("/api/email-digest/run")
async def run_digest(request: Request, db: Session = Depends(get_db)):
    """Invia subito le email riassuntive in coda (amministratori)."""
    user = current_user(request)
    if not has_permission(user, "manage_settings_global"):
        raise HTTPException(403, "Permesso 'manage_settings_global' richiesto")
    return svc.send_email_digests(db)
