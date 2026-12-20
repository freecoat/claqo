"""Referente del progetto e suo sostituto (α.172.383, fase 3d).

Decisione di Matteo del 20/12: ogni progetto ha un account manager (o
referente). Se manca — non assegnato, utente disattivato, oppure assente
oggi per ferie/malattia/permesso approvati di giornata intera — se ne occupa
il suo diretto superiore: il responsabile del suo reparto (head of dept) e,
se anche lui manca o è lui stesso, il general manager (Impostazioni →
Processi). Un progetto senza account manager va direttamente al general
manager.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Optional

from sqlalchemy.orm import Session

from app.context import current_tenant_id
from app.models import (
    Department, Project, Resource, ResourceUnavailability, Tenant, UnavailabilityStatus, User,
)

ASSIGNED = "assigned"
SUB_UNASSIGNED = "unassigned"   # progetto senza account manager
SUB_INACTIVE = "inactive"       # account manager disattivato
SUB_ABSENT = "absent"           # account manager assente oggi
NOBODY = "nobody"               # né sostituto né general manager disponibili


@dataclass
class Referent:
    user: Optional[User]
    reason: str
    assigned: Optional[User] = None   # l'account manager indicato sul progetto

    @property
    def is_substitute(self) -> bool:
        return self.reason not in (ASSIGNED, NOBODY)


def _user(db: Session, uid: Optional[int]) -> Optional[User]:
    if not uid:
        return None
    return db.query(User).filter(User.id == uid, User.tenant_id == current_tenant_id()).first()


def is_absent(db: Session, user: User, day: Optional[date] = None) -> bool:
    """Assente per tutta la giornata: indisponibilità approvata senza orari."""
    day = day or date.today()
    res_ids = [r.id for r in db.query(Resource.id).filter(Resource.user_id == user.id).all()]
    if not res_ids:
        return False
    return db.query(ResourceUnavailability).filter(
        ResourceUnavailability.resource_id.in_(res_ids),
        ResourceUnavailability.status == UnavailabilityStatus.approved,
        ResourceUnavailability.start_date <= day,
        ResourceUnavailability.end_date >= day,
        ResourceUnavailability.start_time.is_(None),
    ).first() is not None


def available(db: Session, user: Optional[User], day: Optional[date] = None) -> bool:
    return bool(user and user.is_active and not is_absent(db, user, day))


def general_manager(db: Session) -> Optional[User]:
    t = db.query(Tenant).filter(Tenant.id == current_tenant_id()).first()
    return _user(db, getattr(t, "general_manager_user_id", None)) if t else None


def department_head(db: Session, user: User) -> Optional[User]:
    """Responsabile del reparto della persona (dalla sua scheda risorsa)."""
    res = db.query(Resource).filter(Resource.user_id == user.id,
                                    Resource.department_id.isnot(None)).first()
    if not res:
        return None
    dept = db.query(Department).filter(Department.id == res.department_id).first()
    return _user(db, dept.head_user_id) if dept else None


def superior(db: Session, user: User, day: Optional[date] = None) -> Optional[User]:
    """Diretto superiore disponibile: head of dept, poi general manager."""
    head = department_head(db, user)
    if head and head.id != user.id and available(db, head, day):
        return head
    gm = general_manager(db)
    if gm and gm.id != user.id and available(db, gm, day):
        return gm
    return None


def effective_referent(db: Session, project: Optional[Project],
                       day: Optional[date] = None) -> Referent:
    am = _user(db, getattr(project, "account_manager_user_id", None)) if project else None
    if am is None:
        gm = general_manager(db)
        if available(db, gm, day):
            return Referent(gm, SUB_UNASSIGNED)
        return Referent(None, NOBODY)
    if available(db, am, day):
        return Referent(am, ASSIGNED, am)
    reason = SUB_INACTIVE if not am.is_active else SUB_ABSENT
    sub = superior(db, am, day)
    return Referent(sub, reason if sub else NOBODY, am)


def candidates(db: Session) -> list[User]:
    """Chi può essere account manager: utenti attivi che approvano preventivi
    o validano cost report."""
    from app.services.rbac import has_any
    users = db.query(User).filter(
        User.tenant_id == current_tenant_id(), User.is_active == True,  # noqa: E712
    ).order_by(User.full_name).all()
    return [u for u in users if has_any(u, "approve_quotes", "validate_cost_report")]


def default_for(db: Session, *user_ids: Optional[int]) -> Optional[int]:
    """Primo fra gli id indicati che può essere account manager (α.172.385:
    progetti creati da acquisizioni e copilot). Nessuno: None (→ general manager)."""
    ok = {u.id for u in candidates(db)}
    for uid in user_ids:
        if uid and int(uid) in ok:
            return int(uid)
    return None


def referent_dict(db: Session, project: Optional[Project]) -> dict:
    r = effective_referent(db, project)
    return {
        "user_id": r.user.id if r.user else None,
        "name": (r.user.full_name or r.user.email) if r.user else None,
        "reason": r.reason,
        "assigned_name": (r.assigned.full_name or r.assigned.email) if r.assigned else None,
    }
