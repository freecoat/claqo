"""Ricerca rapida globale (Ctrl+K), α.172.396.

Un solo endpoint per aprire qualsiasi cosa: progetti, job, quotazioni,
clienti, fatture, supporti. Ogni gruppo richiede lo stesso permesso della sua
pagina; ciò che appartiene a un progetto segue la visibilità dei progetti.
Nessun importo nelle risposte.
"""
from fastapi import APIRouter, Depends
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.context import current_tenant_id
from app.database import get_db
from app.models import Client, Invoice, Job, PhysicalAsset, Project, Quote, User
from app.services.archive_notify import is_staff
from app.services.archive_search import _ilike_any, _visible_projects
from app.services.rbac import can_view_finance, current_user

router = APIRouter(prefix="/api/quick-search", tags=["search"])

MIN_CHARS = 2
PER_GROUP = 6


@router.get("")
async def quick_search(q: str = "", db: Session = Depends(get_db), user: User = Depends(current_user)):
    q = q.strip()[:80]
    if len(q) < MIN_CHARS:
        return {"groups": []}
    tid = current_tenant_id()
    visible = _visible_projects(db, user)      # None = tutti
    finance = can_view_finance(user)
    groups = []

    def scoped(qry, col):
        """Limita ai progetti visibili; le righe senza progetto solo a chi li vede tutti."""
        return qry if visible is None else qry.filter(col.in_(visible or {0}))

    def add(kind, rows):
        if rows:
            groups.append({"kind": kind, "rows": rows})

    def row(title, sub, url):
        return {"title": title or "", "sub": sub or "", "url": url}

    projects = scoped(
        db.query(Project, Client.name).outerjoin(Client, Client.id == Project.client_id)
        .filter(Project.tenant_id == tid, Project.deleted_at.is_(None),
                _ilike_any([Project.code, Project.title, Client.name], q)), Project.id,
    ).order_by(Project.id.desc()).limit(PER_GROUP).all()
    add("projects", [row(p.title, f"{p.code}, {client}" if client else p.code, f"/projects/{p.id}")
                     for p, client in projects])

    jobs = scoped(
        db.query(Job).join(Project, Project.id == Job.project_id)
        .filter(Job.tenant_id == tid, Project.deleted_at.is_(None), _ilike_any([Job.code, Job.title], q)),
        Job.project_id,
    ).order_by(Job.id.desc()).limit(PER_GROUP).all()
    add("jobs", [row(j.title, j.code, f"/jobs/{j.id}") for j in jobs])

    if finance:
        quotes = scoped(
            db.query(Quote).filter(Quote.tenant_id == tid, Quote.deleted_at.is_(None),
                                   _ilike_any([Quote.number, Quote.title], q)), Quote.project_id,
        ).order_by(Quote.id.desc()).limit(PER_GROUP).all()
        add("quotes", [row(x.title, x.number, f"/quotes#{x.id}") for x in quotes])

        clients = (db.query(Client).filter(Client.tenant_id == tid, _ilike_any([Client.name, Client.vat_number], q))
                   .order_by(Client.name).limit(PER_GROUP).all())
        add("clients", [row(c.name, c.city, f"/clients/{c.id}/works") for c in clients])

        invoices = scoped(
            db.query(Invoice).filter(Invoice.tenant_id == tid, _ilike_any([Invoice.number], q)),
            Invoice.project_id,
        ).order_by(Invoice.id.desc()).limit(PER_GROUP).all()
        add("invoices", [row(i.number, i.client.name if i.client else "", f"/finance#invoice-{i.id}")
                         for i in invoices])

    items = db.query(PhysicalAsset).filter(
        PhysicalAsset.tenant_id == tid, PhysicalAsset.deleted_at.is_(None),
        _ilike_any([PhysicalAsset.label, PhysicalAsset.volume, PhysicalAsset.serial_number], q))
    if visible is not None and not is_staff(user):
        # stessa regola di archive_notify.can_follow: lo staff dell'archivio vede
        # tutto, gli altri i supporti dei propri progetti o senza progetto
        items = items.filter(or_(PhysicalAsset.project_id.is_(None),
                                 PhysicalAsset.project_id.in_(visible or {0})))
    items = items.order_by(PhysicalAsset.id.desc()).limit(PER_GROUP).all()
    add("items", [row(a.volume or a.label, a.label if a.volume else a.serial_number, f"/physical-assets/{a.id}")
                  for a in items])
    return {"groups": groups}
