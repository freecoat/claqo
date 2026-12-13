"""α.172.356 — Logo aziendale servito senza login.

Serve a pagine viste da chi non ha (ancora) una sessione Claqo: login,
portale cliente, stazione firma del tablet. /public/ è già escluso dal
middleware di autenticazione. Il logo compare comunque sui documenti
mandati ai clienti, quindi non è un dato riservato.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.database import get_db
from app.services.branding import LOGO_EXTS, get_branding, logo_dir

router = APIRouter(prefix="/public/branding", tags=["branding_public"])

_MEDIA = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}


@router.get("/{tenant_id}/logo")
def tenant_logo(tenant_id: int, db: Session = Depends(get_db)):
    p = get_branding(db, tenant_id).get("logo_path")
    if not p or p.suffix.lower() not in LOGO_EXTS:
        raise HTTPException(404, "Logo non presente")
    # Solo file dentro la cartella del tenant: un logo_path manomesso nel DB
    # non deve poter servire altri file del server.
    base = logo_dir(tenant_id).resolve()
    if base not in p.resolve().parents:
        raise HTTPException(404, "Logo non presente")
    return FileResponse(p, media_type=_MEDIA[p.suffix.lower()],
                        headers={"Cache-Control": "public, max-age=86400"})
