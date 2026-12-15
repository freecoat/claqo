"""Router admin export/import dati (v3.5.0-alpha.34).

Solo admin (RBAC `is_admin`). Espone:
- GET  /settings/admin/data/export       — restituisce ZIP con tutto + opt-in
- POST /settings/admin/data/import       — riceve ZIP, fa restore
- GET  /settings/admin/data/excel/listino       — solo Excel listino
- GET  /settings/admin/data/excel/quotazioni    — solo Excel quotazioni
"""
from __future__ import annotations

import io
import tempfile
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, Form, HTTPException, Request, UploadFile, File
from fastapi.responses import Response, JSONResponse
from sqlalchemy.orm import Session

from app.database import get_db
from app.services.rbac import current_user_optional, is_admin
from app.services.data_export import (
    build_export_zip, _build_listino_xlsx, _build_quotazioni_xlsx,
)
from app.services.data_import import restore_from_zip


router = APIRouter(prefix="/settings/admin/data", tags=["admin-data"])


def _require_admin(request: Request):
    user = current_user_optional(request)
    if not is_admin(user):
        raise HTTPException(403, "Solo admin può accedere a questa funzione.")
    return user


def _app_version() -> str:
    try:
        from app.main import app as _app
        return _app.version
    except Exception:
        return "?"


@router.get("/export")
async def export_all(
    request: Request,
    include_env: bool = False,
    include_uploads: bool = False,
    include_trash: bool = False,
    include_memory: bool = True,
    include_listino_snapshots: bool = True,
    password: Optional[str] = None,
    db: Session = Depends(get_db),
):
    """Genera l'archivio ZIP completo. Tutti i flag sono query params così
    l'utente può anche richiamare l'URL con i parametri (es. cron backup
    via wget). Per il form UI usiamo gli stessi parametri."""
    _require_admin(request)
    pwd = (password or "").strip() or None
    data, fname = build_export_zip(
        db,
        include_env=include_env,
        include_uploads=include_uploads,
        include_trash=include_trash,
        include_memory=include_memory,
        include_listino_snapshots=include_listino_snapshots,
        password=pwd,
        app_version=_app_version(),
    )
    return Response(
        content=data,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@router.get("/excel/listino")
async def export_listino(request: Request, db: Session = Depends(get_db)):
    """Solo Excel listino (no DB, no zip)."""
    _require_admin(request)
    with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as tmp:
        tmp_path = Path(tmp.name)
    try:
        _build_listino_xlsx(db, tmp_path)
        data = tmp_path.read_bytes()
    finally:
        try:
            tmp_path.unlink()
        except Exception:
            pass
    from datetime import datetime
    fname = f"claqo-listino-{datetime.now():%Y%m%d-%H%M%S}.xlsx"
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@router.get("/excel/quotazioni")
async def export_quotazioni(request: Request, db: Session = Depends(get_db)):
    """Solo Excel quotazioni."""
    _require_admin(request)
    with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as tmp:
        tmp_path = Path(tmp.name)
    try:
        _build_quotazioni_xlsx(db, tmp_path)
        data = tmp_path.read_bytes()
    finally:
        try:
            tmp_path.unlink()
        except Exception:
            pass
    from datetime import datetime
    fname = f"claqo-quotazioni-{datetime.now():%Y%m%d-%H%M%S}.xlsx"
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


# ── v3.5.0-alpha.172.374 — storico dei file eliminati ─────────────

@router.get("/retention")
async def get_retention(request: Request, db: Session = Depends(get_db)):
    from app.context import current_tenant_id
    from app.services.deleted_retention import months_for
    _require_admin(request)
    return {"months": months_for(db, current_tenant_id())}


@router.post("/retention")
async def set_retention(request: Request, months: int = Form(...),
                        db: Session = Depends(get_db)):
    from app.context import current_tenant_id
    from app.services.deleted_retention import set_months
    _require_admin(request)
    try:
        m = set_months(db, current_tenant_id(), months)
    except ValueError as e:
        raise HTTPException(400, str(e))
    db.commit()
    return {"ok": True, "months": m}


# ── v3.5.0-alpha.172.375 — backup automatico ──────────────────────

def _backup_state():
    from app.services import backup
    cfg = backup.load_config()
    return {"config": cfg, "dest_abs": str(backup.dest_path(cfg)),
            "status": backup.load_status(), "backups": backup.list_backups(cfg)[:30]}


@router.get("/backup")
async def get_backup(request: Request):
    _require_admin(request)
    return _backup_state()


@router.post("/backup")
async def set_backup(
    request: Request,
    enabled: bool = Form(False),
    dest_dir: str = Form(""),
    hour: int = Form(3),
    keep_daily: int = Form(14),
    keep_monthly: int = Form(12),
    include_uploads: bool = Form(False),
    include_env: bool = Form(False),
):
    from app.services import backup
    _require_admin(request)
    try:
        backup.save_config(enabled=enabled, dest_dir=dest_dir, hour=hour, keep_daily=keep_daily,
                           keep_monthly=keep_monthly, include_uploads=include_uploads,
                           include_env=include_env)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return _backup_state()


@router.post("/backup/run")
async def run_backup_now(request: Request):
    import asyncio
    from app.services import backup
    _require_admin(request)
    try:
        res = await asyncio.to_thread(backup.run_backup, None, None, _app_version())
    except Exception as e:
        raise HTTPException(500, f"Backup non riuscito: {e}")
    out = _backup_state()
    out["result"] = res
    return out


@router.post("/import")
async def import_zip(
    request: Request,
    file: UploadFile = File(...),
    password: Optional[str] = Form(None),
    restore_env: bool = Form(False),
    restore_uploads: bool = Form(False),
    restore_memory: bool = Form(True),
):
    """Restore da ZIP. ATTENZIONE: sostituisce il DB corrente. Backup auto."""
    _require_admin(request)
    if not file or not file.filename:
        raise HTTPException(400, "File mancante")
    payload = await file.read()
    if not payload:
        raise HTTPException(400, "File vuoto")
    pwd = (password or "").strip() or None
    try:
        summary = restore_from_zip(
            payload,
            password=pwd,
            restore_env=restore_env,
            restore_uploads=restore_uploads,
            restore_memory=restore_memory,
            current_app_version=_app_version(),
        )
    except ValueError as e:
        raise HTTPException(400, str(e))
    except RuntimeError as e:
        raise HTTPException(500, str(e))
    return JSONResponse(summary)
