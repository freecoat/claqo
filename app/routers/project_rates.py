"""Tariffe concordate con i collaboratori esterni per un progetto (α.172.408)."""
from __future__ import annotations

import math
from typing import Optional

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from sqlalchemy.orm import Session

from app.context import current_tenant_id
from app.database import get_db
from app.models import Booking, BookingAssignment, Job, Project, ProjectResourceRate, Resource
from app.services import project_rates as _rates
from app.services.project_access import user_can_access_project
from app.services.rbac import current_user, has_permission

router = APIRouter(prefix="/projects/api", tags=["project-rates"])


def _guard(request: Request, db: Session, project_id: int, write: bool = False):
    user = current_user(request)
    need = ("view_finance", "edit_cost_lines") if write else ("view_finance",)
    if not all(has_permission(user, p) for p in need):
        raise HTTPException(403, "Permesso negato")
    p = db.query(Project).filter(Project.id == project_id, Project.tenant_id == current_tenant_id()).first()
    if p is None or not user_can_access_project(user, project_id, db):
        raise HTTPException(404, "Progetto non trovato")
    return user


def _resource(db: Session, resource_id: int) -> Resource:
    r = db.query(Resource).filter(Resource.id == resource_id,
                                  Resource.tenant_id == current_tenant_id()).first()
    if r is None:
        raise HTTPException(404, "Risorsa non trovata")
    return r


@router.get("/{project_id}/resource-rates")
async def list_rates(project_id: int, request: Request, db: Session = Depends(get_db)):
    """Collaboratori esterni del progetto (prenotati o con tariffa) e quelli aggiungibili."""
    user = _guard(request, db, project_id)
    rates = {r.resource_id: r for r in db.query(ProjectResourceRate).filter(
        ProjectResourceRate.project_id == project_id)}
    booked = {rid for (rid,) in db.query(BookingAssignment.resource_id)
              .join(Booking, Booking.id == BookingAssignment.booking_id)
              .join(Job, Job.id == Booking.job_id)
              .filter(Job.project_id == project_id).distinct()}
    rows = []
    for r in db.query(Resource).filter(Resource.tenant_id == current_tenant_id()).all():
        rate = rates.get(r.id)
        if rate is None and not (r.is_active and _rates.is_external(r)):
            continue
        rows.append({
            "resource_id": r.id, "name": r.name, "role": r.role,
            "on_project": r.id in booked,
            "standard_hourly": r.internal_cost_hourly,
            "basis": rate.basis if rate else None,
            "amount": rate.amount if rate else None,
            "hours_per_day": rate.hours_per_day if rate else None,
            "hourly": round(rate.hourly, 2) if rate else None,
            "flat_hours": rate.flat_hours if rate and rate.basis == "flat" else None,
            "note": rate.note if rate else None,
        })
    rows.sort(key=lambda x: (x["name"] or "").casefold())
    return {"rows": rows, "can_edit": has_permission(user, "edit_cost_lines")}


@router.put("/{project_id}/resource-rates/{resource_id}")
async def set_rate(project_id: int, resource_id: int, request: Request,
                   amount: float = Form(...), basis: str = Form("hour"),
                   hours_per_day: float = Form(8.0), note: Optional[str] = Form(None),
                   db: Session = Depends(get_db)):
    user = _guard(request, db, project_id, write=True)
    r = _resource(db, resource_id)
    if not _rates.is_external(r):
        raise HTTPException(400, "La tariffa per progetto vale solo per i collaboratori esterni")
    if basis not in ("hour", "day", "flat"):
        raise HTTPException(400, "Tariffa a ore, a giornata o a corpo")
    if not math.isfinite(amount) or not 0 <= amount <= 1000000:
        raise HTTPException(400, "Importo non valido")
    if not math.isfinite(hours_per_day) or not 1 <= hours_per_day <= 24:
        raise HTTPException(400, "Ore per giornata non valide")
    row = db.query(ProjectResourceRate).filter_by(project_id=project_id, resource_id=resource_id).first()
    if row is None:
        row = ProjectResourceRate(tenant_id=current_tenant_id(), project_id=project_id, resource_id=resource_id)
        db.add(row)
    row.amount, row.basis, row.hours_per_day = amount, basis, hours_per_day
    row.note = (note or "").strip() or None
    row.updated_by_user_id = user.id
    row.flat_hours = _rates._costed_hours(db, project_id, resource_id) if basis == "flat" else 0.0
    db.flush()
    n = _rates.recompute_project(db, project_id, resource_id)
    db.commit()
    return {"ok": True, "hourly": round(row.hourly, 2), "recomputed": n}


@router.delete("/{project_id}/resource-rates/{resource_id}")
async def delete_rate(project_id: int, resource_id: int, request: Request, db: Session = Depends(get_db)):
    _guard(request, db, project_id, write=True)
    row = db.query(ProjectResourceRate).filter_by(project_id=project_id, resource_id=resource_id).first()
    if row is None:
        raise HTTPException(404, "Nessuna tariffa per questo progetto")
    db.delete(row)
    db.flush()
    n = _rates.recompute_project(db, project_id, resource_id)
    db.commit()
    return {"ok": True, "recomputed": n}
