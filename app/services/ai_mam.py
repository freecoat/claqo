"""Strumenti AI per l'archivio supporti (MAM) — α.172.341.

Letture: ricerca supporti con filtri d'archivio (location, progetto, stato,
posizione libreria/scaffale/scatola) e scheda completa di un supporto con gli
ultimi spostamenti e movimenti DDT. Scritture (sempre con conferma
dell'utente): nuovo supporto e spostamento fra location.

Riusa la logica dell'archivio (`physical_archive.record_location_move`,
numerazione automatica, token QR, notifiche) per comportarsi come la UI.
"""
from __future__ import annotations

from datetime import date
from typing import Optional

from sqlalchemy.orm import Session

from app.context import current_tenant_id
from app.models.models import (
    AssetMembership, AssetMovement, AssetOwnerType, Client, PhysicalAsset,
    PhysicalAssetKind, PhysicalAssetLocationMove, PhysicalAssetProjectChange,
    PhysicalLocation, Project,
)
from app.services.ai_capability_registry import ai_capability
from app.services.ai_lookup import _clamp, _norm, _rank, _status
from app.services.physical_archive import ARCHIVE_STATUSES, record_location_move

KINDS = [k.value for k in PhysicalAssetKind]
OWNER_TYPES = [o.value for o in AssetOwnerType]


def _s(v) -> Optional[str]:
    return str(v)[:19] if v else None


def _clean(v, n: int) -> Optional[str]:
    return (str(v).strip()[:n] or None) if v is not None else None


def _date(v) -> Optional[date]:
    if not v:
        return None
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        raise ValueError(f"Data non valida: {v!r} (usa AAAA-MM-GG)")


def _assets_q(db: Session):
    return db.query(PhysicalAsset).filter(
        PhysicalAsset.tenant_id == current_tenant_id(),
        PhysicalAsset.deleted_at.is_(None),
    )


def _locations(db: Session, *, active_only: bool = False) -> list[PhysicalLocation]:
    q = db.query(PhysicalLocation).filter(PhysicalLocation.tenant_id == current_tenant_id())
    if active_only:
        q = q.filter(PhysicalLocation.is_active == True)  # noqa: E712
    return q.order_by(PhysicalLocation.sort_order, PhysicalLocation.name).all()


def _find_location(db: Session, location_id=None, text: Optional[str] = None) -> PhysicalLocation:
    locs = _locations(db)
    if location_id:
        for loc in locs:
            if loc.id == int(location_id):
                return loc
        raise ValueError(f"Location #{location_id} non trovata")
    t = _norm(text).strip()
    if not t:
        raise ValueError("Indica la location (nome o codice)")
    exact = [l for l in locs if _norm(l.code) == t or _norm(l.name) == t]
    found = exact or _rank(locs, text, lambda l: f"{l.code or ''} {l.name}")[0]
    active = [l for l in found if l.is_active]
    found = active or found
    if not found:
        names = ", ".join(f"{l.code or '#' + str(l.id)} {l.name}" for l in locs if l.is_active) or "nessuna"
        raise ValueError(f"Location {text!r} non trovata. Location disponibili: {names}")
    if len(found) > 1:
        names = ", ".join(f"#{l.id} {l.name}" for l in found[:6])
        raise ValueError(f"Più location corrispondono a {text!r}: {names}. Indica location_id.")
    return found[0]


def _find_project(db: Session, project_id=None, text: Optional[str] = None) -> Optional[Project]:
    q = db.query(Project).filter(Project.tenant_id == current_tenant_id())
    if project_id:
        p = q.filter(Project.id == int(project_id)).first()
        if not p:
            raise ValueError(f"Progetto #{project_id} non trovato")
        return p
    if not (text or "").strip():
        return None
    found, _ = _rank(q.all(), text, lambda p: f"{p.code} {p.title}")
    if not found:
        raise ValueError(f"Progetto {text!r} non trovato (cercalo con search_projects)")
    if len(found) > 1:
        exact = [p for p in found if _norm(p.code) == _norm(text).strip()]
        if len(exact) == 1:
            return exact[0]
        names = ", ".join(f"#{p.id} {p.code} {p.title}" for p in found[:5])
        raise ValueError(f"Più progetti corrispondono a {text!r}: {names}. Indica project_id.")
    return found[0]


def _find_client(db: Session, client_id=None, text: Optional[str] = None) -> Optional[Client]:
    q = db.query(Client).filter(Client.tenant_id == current_tenant_id())
    if client_id:
        c = q.filter(Client.id == int(client_id)).first()
        if not c:
            raise ValueError(f"Cliente #{client_id} non trovato")
        return c
    if not (text or "").strip():
        return None
    found, _ = _rank(q.all(), text, lambda c: c.name or "")
    if not found:
        raise ValueError(f"Cliente {text!r} non trovato")
    if len(found) > 1:
        exact = [c for c in found if _norm(c.name) == _norm(text).strip()]
        if len(exact) == 1:
            return exact[0]
        names = ", ".join(f"#{c.id} {c.name}" for c in found[:5])
        raise ValueError(f"Più clienti corrispondono a {text!r}: {names}. Indica client_id.")
    return found[0]


def _asset_hay(a: PhysicalAsset) -> str:
    return " ".join(str(x) for x in (
        a.label, a.volume, a.serial_number, a.barcode, a.description, a.notes, a.master,
        a.library, a.shelf, a.box, a.location, a.owner_label, a.manufacturer,
        a.deposited_by, a.custodian_name,
    ) if x)


def _find_asset(db: Session, asset_id=None, text: Optional[str] = None) -> PhysicalAsset:
    q = _assets_q(db)
    if asset_id:
        a = q.filter(PhysicalAsset.id == int(asset_id)).first()
        if not a:
            raise ValueError(f"Supporto #{asset_id} non trovato")
        return a
    t = _norm(text).strip()
    if not t:
        raise ValueError("Indica il supporto (id, etichetta, volume, barcode o seriale)")
    rows = q.all()
    exact = [a for a in rows if t in (_norm(a.label), _norm(a.volume), _norm(a.barcode),
                                       _norm(a.serial_number), _norm(a.qr_code_token))]
    found = exact or _rank(rows, text, _asset_hay)[0]
    if not found:
        raise ValueError(f"Supporto {text!r} non trovato")
    if len(found) > 1:
        names = ", ".join(f"#{a.id} {a.label}" for a in found[:6])
        raise ValueError(f"Più supporti corrispondono a {text!r}: {names}. Indica l'id.")
    return found[0]


def _row(a: PhysicalAsset, locs: dict, projects: dict) -> dict:
    loc = locs.get(a.location_id)
    p = projects.get(a.project_id)
    pos = " / ".join(x for x in (a.library, a.shelf, a.box) if x)
    return {
        "id": a.id,
        "label": a.label,
        "volume": a.volume,
        "kind": _status(a.kind),
        "archive_status": a.archive_status or "in_archive",
        "location": (loc.name if loc else None) if a.location_id else ("fuori sede" if a.archive_status == "out" else "da assegnare"),
        "position": pos or None,
        "project": f"{p.code} {p.title}" if p else None,
        "project_id": a.project_id,
        "owner_type": _status(a.owner_type),
        "owner": a.owner_label,
        "capacity_gb": a.capacity_gb,
        "serial_number": a.serial_number,
        "barcode": a.barcode,
    }


def _maps(db: Session, assets: list) -> tuple[dict, dict]:
    locs = {l.id: l for l in _locations(db)}
    pids = {a.project_id for a in assets if a.project_id}
    projects = {p.id: p for p in db.query(Project).filter(Project.id.in_(pids)).all()} if pids else {}
    return locs, projects


# ── letture ──────────────────────────────────────────────────────────

@ai_capability("query_physical_assets", category="readonly")
def query_physical_assets(db: Session, data: dict, *, user=None) -> dict:
    """Cerca supporti dell'archivio. Il testo `q` cerca in etichetta, volume,
    seriale, barcode, descrizione, note, master e posizione."""
    q = _assets_q(db)
    if data.get("kind"):
        try:
            q = q.filter(PhysicalAsset.kind == PhysicalAssetKind(data["kind"]))
        except ValueError:
            raise ValueError(f"Tipo non valido: {data['kind']!r}. Valori: {', '.join(KINDS)}")
    if data.get("owner_type"):
        try:
            q = q.filter(PhysicalAsset.owner_type == AssetOwnerType(data["owner_type"]))
        except ValueError:
            raise ValueError(f"owner_type non valido. Valori: {', '.join(OWNER_TYPES)}")
    client = _find_client(db, data.get("client_id"), data.get("client"))
    if client:
        q = q.filter(PhysicalAsset.owner_client_id == client.id)
    project = _find_project(db, data.get("project_id"), data.get("project"))
    if project:
        q = q.filter(PhysicalAsset.project_id == project.id)
    st = (data.get("archive_status") or "").strip()
    if st:
        if st not in ARCHIVE_STATUSES:
            raise ValueError(f"archive_status non valido. Valori: {', '.join(ARCHIVE_STATUSES)}")
        q = q.filter(PhysicalAsset.archive_status == st)
    if data.get("unassigned"):
        q = q.filter(PhysicalAsset.location_id.is_(None), PhysicalAsset.archive_status != "out")
    elif data.get("location_id") or (data.get("location") or "").strip():
        loc = _find_location(db, data.get("location_id"), data.get("location"))
        q = q.filter(PhysicalAsset.location_id == loc.id)
    if data.get("logistics_status"):
        q = q.filter(PhysicalAsset.logistics_status == data["logistics_status"])
    rows = q.order_by(PhysicalAsset.created_at.desc(), PhysicalAsset.id.desc()).all()
    found, partial = _rank(rows, data.get("q"), _asset_hay)
    limit = _clamp(data.get("limit"), 30)
    shown = found[:limit]
    locs, projects = _maps(db, shown)
    by_status: dict[str, int] = {}
    for a in found:
        k = a.archive_status or "in_archive"
        by_status[k] = by_status.get(k, 0) + 1
    out = {
        "total": len(found),
        "shown": len(shown),
        "by_archive_status": by_status,
        "assets": [_row(a, locs, projects) for a in shown],
    }
    if partial:
        out["note"] = "Nessun supporto contiene tutte le parole: mostro quelli che ne contengono alcune."
    return out


@ai_capability("query_physical_asset_detail", category="readonly")
def query_physical_asset_detail(db: Session, data: dict, *, user=None) -> dict:
    """Scheda completa di un supporto: dati, dove si trova, contenuti,
    ultimi spostamenti interni, movimenti DDT e cambi di progetto."""
    a = _find_asset(db, data.get("physical_asset_id"), data.get("asset"))
    locs, projects = _maps(db, [a])
    out = _row(a, locs, projects)
    client = db.get(Client, a.owner_client_id) if a.owner_client_id else None
    out.update({
        "description": a.description,
        "manufacturer": a.manufacturer,
        "used_gb": a.used_gb,
        "condition": a.condition,
        "master": a.master,
        "color": a.color,
        "owner_client": client.name if client else None,
        "custodian": a.custodian_name,
        "deposited_by": a.deposited_by, "deposited_at": _s(a.deposited_at),
        "withdrawn_by": a.withdrawn_by, "withdrawn_at": _s(a.withdrawn_at),
        "logistics_status": a.logistics_status,
        "delivered_to": a.delivered_to, "delivered_at": _s(a.delivered_at),
        "last_verified_at": _s(a.last_verified_at),
        "next_verification_due": _s(a.next_verification_due),
        "notes": a.notes,
        "created_at": _s(a.created_at),
    })
    out["contents_count"] = db.query(AssetMembership).filter(
        AssetMembership.tenant_id == current_tenant_id(),
        AssetMembership.physical_asset_id == a.id,
        AssetMembership.removed_at.is_(None),
    ).count()
    moves = (db.query(PhysicalAssetLocationMove)
             .filter(PhysicalAssetLocationMove.tenant_id == current_tenant_id(),
                     PhysicalAssetLocationMove.physical_asset_id == a.id)
             .order_by(PhysicalAssetLocationMove.moved_at.desc()).limit(10).all())

    def _ln(i):
        return locs[i].name if i in locs else ("da assegnare" if i is None else f"#{i}")

    out["location_moves"] = [{
        "at": _s(m.moved_at), "from": _ln(m.from_location_id), "to": _ln(m.to_location_id),
        "via": m.via, "by": m.user_name, "note": m.note,
    } for m in moves]
    mov = (db.query(AssetMovement)
           .filter(AssetMovement.tenant_id == current_tenant_id(),
                   AssetMovement.physical_asset_id == a.id)
           .order_by(AssetMovement.created_at.desc()).limit(5).all())
    out["shipments"] = [{
        "ddt": m.delivery_note_number, "type": _status(m.movement_type),
        "from": m.from_party, "to": m.to_party, "carrier": m.carrier,
        "created_at": _s(m.created_at), "confirmed_at": _s(m.confirmed_at),
    } for m in mov]
    changes = (db.query(PhysicalAssetProjectChange)
               .filter(PhysicalAssetProjectChange.tenant_id == current_tenant_id(),
                       PhysicalAssetProjectChange.physical_asset_id == a.id)
               .order_by(PhysicalAssetProjectChange.changed_at.desc()).limit(5).all())
    out["project_changes"] = [{
        "at": _s(c.changed_at), "from_project_id": c.from_project_id,
        "to_project_id": c.to_project_id, "reason": c.reason, "by": c.user_name,
    } for c in changes]
    return out


@ai_capability("query_physical_locations", category="readonly")
def query_physical_locations(db: Session, data: dict, *, user=None) -> dict:
    """Location dell'archivio con il numero di supporti presenti."""
    from sqlalchemy import func
    counts = dict(db.query(PhysicalAsset.location_id, func.count(PhysicalAsset.id))
                  .filter(PhysicalAsset.tenant_id == current_tenant_id(),
                          PhysicalAsset.deleted_at.is_(None))
                  .group_by(PhysicalAsset.location_id).all())
    out_count = _assets_q(db).filter(PhysicalAsset.archive_status == "out").count()
    unassigned = _assets_q(db).filter(PhysicalAsset.location_id.is_(None),
                                      PhysicalAsset.archive_status != "out").count()
    return {
        "locations": [{
            "id": l.id, "code": l.code, "name": l.name, "kind": l.kind,
            "active": l.is_active, "assets": counts.get(l.id, 0),
        } for l in _locations(db)],
        "unassigned": unassigned,
        "out_of_house": out_count,
    }


# ── scritture (con conferma) ─────────────────────────────────────────

@ai_capability("propose_physical_asset", category="mutation")
def propose_physical_asset(db: Session, data: dict, *, user=None) -> dict:
    """Crea un supporto nell'archivio, come il modulo "Nuovo supporto"."""
    from app.services.asset_numbering import next_label
    from app.services.asset_qr import new_token

    kind = (data.get("kind") or "").strip().lower()
    if kind not in KINDS:
        raise ValueError(f"Tipo supporto non valido: {kind!r}. Valori: {', '.join(KINDS)}")
    st = (data.get("archive_status") or "in_archive").strip()
    if st not in ARCHIVE_STATUSES:
        raise ValueError(f"archive_status non valido. Valori: {', '.join(ARCHIVE_STATUSES)}")
    owner = (data.get("owner_type") or "").strip() or None
    client = _find_client(db, data.get("client_id"), data.get("client"))
    if owner and owner not in OWNER_TYPES:
        raise ValueError(f"owner_type non valido. Valori: {', '.join(OWNER_TYPES)}")
    if client and not owner:
        owner = "client"
    project = _find_project(db, data.get("project_id"), data.get("project"))
    loc = None
    if data.get("location_id") or (data.get("location") or "").strip():
        loc = _find_location(db, data.get("location_id"), data.get("location"))
        if not loc.is_active:
            raise ValueError(f"La location {loc.name} è disattivata")

    label = (data.get("label") or "").strip()
    if not label:
        label = next_label(db, kind, tenant_id=current_tenant_id()) or (data.get("volume") or "").strip()
    if not label:
        raise ValueError("Indica l'etichetta: per questo tipo non è configurata la numerazione automatica")
    a = PhysicalAsset(
        tenant_id=current_tenant_id(),
        kind=PhysicalAssetKind(kind),
        label=label[:255],
        description=_clean(data.get("description"), 4000),
        project_id=project.id if project else None,
        serial_number=_clean(data.get("serial_number"), 120),
        manufacturer=_clean(data.get("manufacturer"), 120),
        barcode=_clean(data.get("barcode"), 120),
        capacity_gb=float(data["capacity_gb"]) if data.get("capacity_gb") not in (None, "") else None,
        notes=_clean(data.get("notes"), 4000),
        owner_type=AssetOwnerType(owner or "internal"),
        owner_client_id=client.id if client else None,
        owner_label=_clean(data.get("owner_label") or (client.name if client else None), 255),
        qr_code_token=new_token(),
        logistics_status="in_storage",
        condition="unknown",
        archive_status=st,
        volume=_clean(data.get("volume"), 160),
        library=_clean(data.get("library"), 80),
        shelf=_clean(data.get("shelf"), 80),
        box=_clean(data.get("box"), 80),
        master=_clean(data.get("master"), 120),
        color=_clean(data.get("color"), 40),
        deposited_by=_clean(data.get("deposited_by"), 160),
        deposited_at=_date(data.get("deposited_at")),
        custodian_name=_clean(data.get("custodian_name"), 160),
    )
    db.add(a)
    db.flush()
    if loc:
        record_location_move(db, a, loc.id, via="manual", note="creazione (assistente)", user=user)
    return {
        "ok": True,
        "physical_asset_id": a.id,
        "label": a.label,
        "location": loc.name if loc else "da assegnare",
        "project": f"{project.code} {project.title}" if project else None,
        "url": "/physical-assets/",
        "message": f"Supporto {a.label} creato" + (f" in {loc.name}" if loc else " (location da assegnare)") + ".",
    }


@ai_capability("propose_asset_location_move", category="mutation")
def propose_asset_location_move(db: Session, data: dict, *, user=None) -> dict:
    """Sposta uno o più supporti in una location interna (o "da assegnare").
    I supporti fuori sede non si spostano: vanno prima fatti rientrare."""
    ids = [int(i) for i in (data.get("physical_asset_ids") or []) if str(i).strip()]
    names = [str(n) for n in (data.get("assets") or []) if str(n).strip()]
    if not ids and not names:
        raise ValueError("Indica i supporti da spostare (physical_asset_ids o assets)")
    if len(ids) + len(names) > 200:
        raise ValueError("Troppi supporti in una sola richiesta (max 200): usa la lavagna dell'archivio")
    assets = [_find_asset(db, i) for i in ids] + [_find_asset(db, text=n) for n in names]
    assets = list({a.id: a for a in assets}.values())
    loc = None
    if not data.get("unassigned"):
        loc = _find_location(db, data.get("location_id"), data.get("location"))
        if not loc.is_active:
            raise ValueError(f"La location {loc.name} è disattivata")
    moved, unchanged, skipped_out = [], [], []
    for a in assets:
        if (a.archive_status or "in_archive") == "out":
            skipped_out.append(a.label)
        elif record_location_move(db, a, loc.id if loc else None, via="manual",
                                  note=_clean(data.get("note"), 500) or "spostato dall'assistente", user=user):
            moved.append(a)
        else:
            unchanged.append(a.label)
    if moved:
        from app.services import archive_notify
        archive_notify.assets_moved(db, moved, loc.name if loc else None, getattr(user, "id", None))
    dest = loc.name if loc else "da assegnare"
    msg = f"{len(moved)} supporti spostati in {dest}." if len(moved) != 1 else f"{moved[0].label} spostato in {dest}."
    if skipped_out:
        msg += f" Fuori sede, non spostati: {', '.join(skipped_out)}."
    return {
        "ok": True,
        "moved": [a.label for a in moved],
        "unchanged": unchanged,
        "skipped_out": skipped_out,
        "location": dest,
        "message": msg,
    }


MAM_TOOL_NAMES = (
    "query_physical_assets", "query_physical_asset_detail", "query_physical_locations",
    "propose_physical_asset", "propose_asset_location_move",
)
