"""Ricerca unica dell'archivio — v3.5.0-alpha.172.359.

Una query, quattro gruppi di risultati sempre distinti per tipo:
supporti fisici, file digitali, bolle di consegna, progetti. Ogni gruppo
rispetta le stesse regole di visibilità della pagina da cui proviene:
- supporti e bolle: come gli elenchi /physical-assets e /delivery-notes
  (tutto il tenant);
- file digitali: solo con il permesso Media Library, con la visibilità
  per progetto di `media_library._digital_query`;
- progetti: admin tutti, altrimenti quelli accessibili all'utente.
"""
from __future__ import annotations

from typing import Optional

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.context import current_tenant_id
from app.models import (
    Client, DeliveryNote, PhysicalAsset, PhysicalLocation, Project,
)

GROUPS = ("items", "files", "notes", "projects")
PREVIEW = 6      # righe per gruppo nella vista "Tutto"
FULL = 100       # righe quando si filtra un solo tipo


def _like(q: str) -> str:
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _iso(d):
    return d.isoformat() if d else None


def _ilike_any(cols, q):
    pat = _like(q)
    return or_(*[func.lower(c).like(pat.lower(), escape="\\") for c in cols])


def _visible_projects(db: Session, user) -> Optional[set]:
    """None = nessun limite (admin); altrimenti l'insieme dei progetti visibili."""
    from app.services.rbac import is_admin
    from app.services.project_access import accessible_project_ids
    if is_admin(user):
        return None
    return accessible_project_ids(user, db)


def _project_map(db: Session, ids) -> dict:
    ids = {i for i in ids if i}
    if not ids:
        return {}
    return {p.id: p for p in db.query(Project).filter(
        Project.tenant_id == current_tenant_id(), Project.id.in_(ids)).all()}


# ── Supporti fisici ─────────────────────────────────────────

def _items(db, q, f, limit):
    tid = current_tenant_id()
    qry = (db.query(PhysicalAsset)
           .outerjoin(Project, Project.id == PhysicalAsset.project_id)
           .filter(PhysicalAsset.tenant_id == tid, PhysicalAsset.deleted_at.is_(None)))
    if q:
        qry = qry.filter(_ilike_any([
            PhysicalAsset.label, PhysicalAsset.volume, PhysicalAsset.serial_number,
            PhysicalAsset.barcode, PhysicalAsset.location, PhysicalAsset.shelf,
            PhysicalAsset.box, PhysicalAsset.master, PhysicalAsset.notes,
            PhysicalAsset.description, Project.code, Project.title,
        ], q))
    if f.get("project_id"):
        qry = qry.filter(PhysicalAsset.project_id == int(f["project_id"]))
    if f.get("kind"):
        qry = qry.filter(PhysicalAsset.kind == f["kind"])
    if f.get("status"):
        qry = qry.filter(PhysicalAsset.archive_status == f["status"])
    total = qry.count()
    rows = qry.order_by(PhysicalAsset.updated_at.desc(), PhysicalAsset.id.desc()).limit(limit).all()
    projs = _project_map(db, [a.project_id for a in rows])
    loc_ids = {a.location_id for a in rows if a.location_id}
    locs = {loc.id: loc for loc in db.query(PhysicalLocation).filter(
        PhysicalLocation.tenant_id == tid, PhysicalLocation.id.in_(loc_ids or {0})).all()}
    out = []
    for a in rows:
        p, loc = projs.get(a.project_id), locs.get(a.location_id)
        out.append({
            "id": a.id,
            "title": a.volume or a.label,
            "code": a.label if a.volume else None,
            "kind": getattr(a.kind, "value", a.kind),
            "status": a.archive_status,
            "project": p.code or p.title if p else None,
            "location": loc.name if loc else None,
            "location_color": loc.color if loc else None,
            "shelf": " · ".join(x for x in (a.shelf, a.box) if x) or None,
            "url": f"/physical-assets/?open={a.id}",
        })
    return total, out


# ── File digitali ───────────────────────────────────────────

def _files(db, user, q, f, limit):
    from app.services.media_gate import user_can_media
    from app.services import media_library
    if not user_can_media(user):
        return None, []
    filt = {"q": q} if q else {}
    if f.get("project_id"):
        filt["project_id"] = f["project_id"]
    if f.get("asset_type"):
        filt["asset_type"] = f["asset_type"]
    qry = media_library._digital_query(db, user, filt)
    from app.models import Asset
    total = qry.count()
    rows = qry.order_by(Asset.created_at.desc(), Asset.id.desc()).limit(limit).all()
    projs = _project_map(db, [a.project_id for a in rows])
    out = []
    for a in rows:
        p = projs.get(a.project_id)
        name = a.original_name or a.filename or f"asset-{a.id}"
        out.append({
            "id": a.id,
            "title": name,
            "asset_type": getattr(a.asset_type, "value", a.asset_type),
            "project": p.code or p.title if p else None,
            "size": a.file_size,
            "date": _iso(a.created_at),
            "url": None,   # composto dal client (serve l'encoding del nome)
        })
    return total, out


# ── Bolle di consegna ───────────────────────────────────────

def _notes(db, q, f, limit):
    tid = current_tenant_id()
    qry = (db.query(DeliveryNote)
           .outerjoin(Client, Client.id == DeliveryNote.client_id)
           .outerjoin(Project, Project.id == DeliveryNote.project_id)
           .filter(DeliveryNote.tenant_id == tid))
    if q:
        qry = qry.filter(_ilike_any([
            DeliveryNote.number, DeliveryNote.referent, DeliveryNote.po, DeliveryNote.notes,
            Client.name, Project.code, Project.title,
        ], q))
    if f.get("project_id"):
        qry = qry.filter(DeliveryNote.project_id == int(f["project_id"]))
    if f.get("direction") in ("in", "out"):
        qry = qry.filter(DeliveryNote.direction == f["direction"])
    if f.get("signed") == "no":
        qry = qry.filter(DeliveryNote.is_signed == False, DeliveryNote.is_cancelled == False)  # noqa: E712
    elif f.get("signed") == "yes":
        qry = qry.filter(DeliveryNote.is_signed == True)  # noqa: E712
    total = qry.count()
    rows = qry.order_by(DeliveryNote.note_date.desc(), DeliveryNote.id.desc()).limit(limit).all()
    projs = _project_map(db, [n.project_id for n in rows])
    cli_ids = {n.client_id for n in rows if n.client_id}
    clients = {c.id: c.name for c in db.query(Client).filter(
        Client.tenant_id == tid, Client.id.in_(cli_ids or {0})).all()}
    out = []
    for n in rows:
        p = projs.get(n.project_id)
        out.append({
            "id": n.id,
            "title": n.number,
            "direction": n.direction,
            "date": _iso(n.note_date),
            "client": clients.get(n.client_id),
            "project": p.code or p.title if p else None,
            "signed": bool(n.is_signed),
            "cancelled": bool(n.is_cancelled),
            "url": f"/physical-assets/delivery-notes/{n.id}",
        })
    return total, out


# ── Progetti ────────────────────────────────────────────────

def _projects(db, user, q, f, limit):
    tid = current_tenant_id()
    qry = (db.query(Project).outerjoin(Client, Client.id == Project.client_id)
           .filter(Project.tenant_id == tid))
    visible = _visible_projects(db, user)
    if visible is not None:
        qry = qry.filter(Project.id.in_(visible or {0}))
    if q:
        qry = qry.filter(_ilike_any([Project.code, Project.title, Client.name], q))
    if f.get("project_id"):
        qry = qry.filter(Project.id == int(f["project_id"]))
    total = qry.count()
    rows = qry.order_by(func.lower(Project.code), Project.id).limit(limit).all()
    ids = [p.id for p in rows]
    counts = dict(db.query(PhysicalAsset.project_id, func.count(PhysicalAsset.id)).filter(
        PhysicalAsset.tenant_id == tid, PhysicalAsset.deleted_at.is_(None),
        PhysicalAsset.project_id.in_(ids or [0])).group_by(PhysicalAsset.project_id).all())
    cli_ids = {p.client_id for p in rows if p.client_id}
    clients = {c.id: c.name for c in db.query(Client).filter(
        Client.tenant_id == tid, Client.id.in_(cli_ids or {0})).all()}
    return total, [{
        "id": p.id,
        "title": p.title,
        "code": p.code,
        "client": clients.get(p.client_id),
        "items": counts.get(p.id, 0),
        "url": f"/projects/{p.id}",
    } for p in rows]


def search(db: Session, user, q: str, group: Optional[str] = None, filters: Optional[dict] = None) -> dict:
    """Esegue la ricerca. `group` limita a un solo tipo (più righe)."""
    q = (q or "").strip()[:120]
    f = filters or {}
    group = group if group in GROUPS else None
    out = {"q": q, "group": group, "groups": {}}
    # i totali servono sempre (schede per tipo); le righe solo dove si guardano
    for g in GROUPS:
        limit = FULL if g == group else (PREVIEW if group is None else 0)
        if g == "items":
            total, rows = _items(db, q, f, limit)
        elif g == "files":
            total, rows = _files(db, user, q, f, limit)
            if total is None:       # niente permesso Media Library: gruppo assente
                continue
        elif g == "notes":
            total, rows = _notes(db, q, f, limit)
        else:
            total, rows = _projects(db, user, q, f, limit)
        out["groups"][g] = {"total": total, "rows": rows}
    return out
