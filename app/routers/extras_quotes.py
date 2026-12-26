"""Quotazione a consuntivo dagli extra di un progetto (α.172.415)."""
from __future__ import annotations

import json
import math

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import JobCostLine
from app.routers.cost_report_flow import _open
from app.services import extras_quote as _xq
from app.services import invoice_client as _icl
from app.services import processes as _proc
from app.services.account_manager import referent_dict
from app.services.rbac import has_permission

router = APIRouter(prefix="/projects/api", tags=["extras-quotes"])


def _can_create(db: Session, user, project) -> bool:
    """Il commerciale del progetto: scrive preventivi e valida i suoi cost report."""
    return has_permission(user, "edit_quotes") and _proc.can_execute(db, user, "cost_report", "validate", project)


@router.get("/{project_id}/extras")
async def project_extras(project_id: int, request: Request, db: Session = Depends(get_db)):
    user, project = _open(request, db, project_id, read_only=True)
    items = _xq.available(db, project_id)
    names = _icl.client_names(db, {i["client_id"] for i in items if i["client_id"]})
    return {
        "can_create": _can_create(db, user, project),
        "account": referent_dict(db, project)["name"],
        "items": [{"key": i["key"], "description": i["description"], "job": i["job"].code, "amount": i["amount"],
                   "client_id": i["client_id"], "client": names.get(i["client_id"], ""), "batches": i["batches"],
                   "whole": not isinstance(i["row"], JobCostLine) or bool(i["row"].is_extra)
                   or not (i["row"].total_quoted or 0.0)} for i in items],
        "quotes": _xq.quotes_of(db, project_id),
    }


@router.post("/{project_id}/extras-quote")
async def create_extras_quote(project_id: int, request: Request, items: str = Form(...),
                              db: Session = Depends(get_db)):
    """`items`: JSON `[{key, expected}]`; `expected` è l'importo che chi sceglie aveva davanti."""
    user, project = _open(request, db, project_id)
    if not _can_create(db, user, project):
        raise HTTPException(403, "La quotazione a consuntivo la prepara il commerciale del progetto")
    try:
        rows = json.loads(items)
        choices = {str(r["key"]): float(r["expected"]) for r in rows}
        if len(choices) != len(rows) or not all(math.isfinite(v) for v in choices.values()):
            raise ValueError
    except (ValueError, TypeError, KeyError):
        raise HTTPException(400, "Scelte non valide: ricarica la pagina") from None
    if not choices:
        raise HTTPException(400, "Scegli almeno un extra")
    q = _xq.create(db, project, choices, user)
    db.commit()
    return {"id": q.id, "number": q.number, "total": q.total_after_discount}
