"""Impostazioni → Processi (α.172.382, fase 3p).

Lettura: chi vede le impostazioni. Modifica: chi gestisce ruoli e permessi
(i processi decidono chi esegue cosa, come i permessi).
"""
from typing import Optional

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from sqlalchemy.orm import Session

from app.context import current_tenant_id
from app.database import get_db
from app.models import ProcessStepConfig, User
from app.services import processes as proc
from app.services.clock import now_utc
from app.services.rbac import ALL_PERMISSION_KEYS, PERMISSIONS, current_user, has_permission

router = APIRouter(prefix="/settings/api/processes", tags=["processes"])

_PERM_LABEL = {k: v[0] for cat in PERMISSIONS.values() for k, v in cat.items()}


def _can_view(user) -> bool:
    return (has_permission(user, "view_settings_global")
            or has_permission(user, "manage_settings_global")
            or has_permission(user, "manage_roles"))


def _tenant_users(db: Session) -> list[User]:
    return db.query(User).filter(
        User.tenant_id == current_tenant_id(), User.is_active == True,  # noqa: E712
    ).order_by(User.full_name).all()


def _step_dict(db: Session, p, s, users) -> dict:
    cfg = proc.step_settings(db, p.key, s.key)
    return {
        "key": s.key,
        "label": s.label,
        "permission": s.permission,
        "permission_label": _PERM_LABEL.get(s.permission, s.permission),
        "can_skip": s.can_skip,
        "enforced": s.enforced,
        "mandatory": cfg.mandatory,
        "executor_mode": cfg.mode,
        "executor_user_ids": cfg.executor_user_ids,
        "notify_executors": cfg.notify_executors,
        "notify_user_ids": cfg.notify_user_ids,
        "notify_email": cfg.notify_email,
        # chi ha il permesso del passaggio (per scegliere le persone)
        "eligible_user_ids": [u.id for u in users if has_permission(u, s.permission)],
    }


@router.get("")
async def list_processes(request: Request, db: Session = Depends(get_db)):
    user = current_user(request)
    if not _can_view(user):
        raise HTTPException(403, "Permesso negato")
    users = _tenant_users(db)
    from app.models import Tenant
    t = db.query(Tenant).filter(Tenant.id == current_tenant_id()).first()
    return {
        "general_manager_user_id": getattr(t, "general_manager_user_id", None),
        "can_edit": has_permission(user, "manage_roles"),
        "users": [{"id": u.id, "name": u.full_name or u.email} for u in users],
        "processes": [
            {"key": p.key, "label": p.label,
             "steps": [_step_dict(db, p, s, users) for s in p.steps]}
            for p in proc.PROCESSES
        ],
    }


@router.put("/general-manager")
async def set_general_manager(
    request: Request,
    user_id: int = Form(0),   # 0 = nessuno
    db: Session = Depends(get_db),
):
    """α.172.383 (3d) — general manager: sostituisce l'account manager assente
    quando manca il responsabile di reparto."""
    from app.models import Tenant
    user = current_user(request)
    if not has_permission(user, "manage_roles"):
        raise HTTPException(403, "Solo chi gestisce ruoli e permessi sceglie il general manager")
    if user_id and user_id not in {u.id for u in _tenant_users(db)}:
        raise HTTPException(400, "Il general manager deve essere un utente attivo di questo studio")
    t = db.query(Tenant).filter(Tenant.id == current_tenant_id()).first()
    t.general_manager_user_id = user_id or None
    db.commit()
    return {"general_manager_user_id": t.general_manager_user_id}


def _ids(csv: Optional[str]) -> list[int]:
    try:
        return sorted({int(x) for x in (csv or "").split(",") if x.strip()})
    except ValueError:
        raise HTTPException(400, "Elenco utenti non valido")


@router.put("/{process}/{step}")
async def update_step(
    process: str, step: str, request: Request,
    mandatory: bool = Form(True),
    executor_mode: str = Form(proc.EXECUTOR_PERMISSION),
    executor_user_ids: Optional[str] = Form(None),
    notify_executors: bool = Form(True),
    notify_user_ids: Optional[str] = Form(None),
    notify_email: bool = Form(True),
    db: Session = Depends(get_db),
):
    user = current_user(request)
    if not has_permission(user, "manage_roles"):
        raise HTTPException(403, "Solo chi gestisce ruoli e permessi modifica i processi")
    try:
        st = proc.get_step(process, step)
    except ValueError as e:
        raise HTTPException(404, str(e))
    if executor_mode not in proc.EXECUTOR_MODES:
        raise HTTPException(400, f"Esecutore non valido: {executor_mode}")
    if st.permission not in ALL_PERMISSION_KEYS:
        raise HTTPException(500, "Permesso del passaggio sconosciuto")

    users = {u.id: u for u in _tenant_users(db)}
    ex_ids = _ids(executor_user_ids)
    nt_ids = _ids(notify_user_ids)
    unknown = [i for i in ex_ids + nt_ids if i not in users]
    if unknown:
        raise HTTPException(400, "Alcune persone non sono utenti attivi di questo studio")
    if executor_mode == proc.EXECUTOR_NAMED:
        if not ex_ids:
            raise HTTPException(400, "Indica almeno una persona che esegue il passaggio")
        lacking = [users[i].full_name or users[i].email for i in ex_ids
                   if not has_permission(users[i], st.permission)]
        if lacking:
            raise HTTPException(400, f"Senza il permesso '{_PERM_LABEL.get(st.permission)}': "
                                     f"{', '.join(lacking)}. Daglielo in Admin → Utenti.")
    else:
        ex_ids = []

    row = proc._row(db, process, step)
    if row is None:
        row = ProcessStepConfig(tenant_id=current_tenant_id(), process=process, step=step)
        db.add(row)
    row.mandatory = bool(mandatory) if st.can_skip else True
    row.executor_mode = executor_mode
    row.executor_user_ids = ex_ids or None
    row.notify_executors = bool(notify_executors)
    row.notify_user_ids = nt_ids or None
    row.notify_email = bool(notify_email)
    row.updated_at = now_utc()
    row.updated_by_user_id = user.id
    db.commit()
    p = next(x for x in proc.PROCESSES if x.key == process)
    return _step_dict(db, p, st, list(users.values()))
