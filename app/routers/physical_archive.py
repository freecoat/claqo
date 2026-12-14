"""Archivio supporti fisici — board location, spostamenti, storico, foto.

v3.5.0-alpha.172.313 — porting di Frame MAM, fase 1. Completa il router
`physical_assets.py` (scheda supporto, DDT, contenuti) con:

- location interne (CRUD, soft delete) e board a colonne;
- "Sposta" singolo o multiplo, con storico (via manuale/board/blocco/scanner);
- riassegnazione a un altro progetto con motivo obbligatorio;
- storico unificato del supporto (location, progetti, DDT, foto, verifiche);
- foto del supporto.

I percorsi API stanno sotto /physical-assets/archive/api/… per non collidere
con /physical-assets/api/{asset_id} del router principale.
"""
from __future__ import annotations

import mimetypes
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.config import settings
from app.context import current_tenant_id
from app.database import get_db
from app.models import (
    AssetMovement, PhysicalAsset, PhysicalAssetKind, PhysicalAssetLocationMove,
    PhysicalAssetPhoto, PhysicalAssetProjectChange, PhysicalLocation, Project,
)
from app.routers.physical_assets import _require_admin, _require_perm
from app.services.clock import now_utc
from app.services.physical_archive import (
    ARCHIVE_STATUSES, LOCATION_KINDS, MOVE_VIAS, get_location, location_dict,
    next_location_code, record_location_move, record_project_change, safe_color,
    user_label,
)

router = APIRouter(prefix="/physical-assets", tags=["physical_archive"])

PHOTO_MIME = {"image/jpeg", "image/png", "image/webp", "image/heic", "image/heif"}


def _tpl():
    from app.main import templates
    return templates


def _asset_or_404(db: Session, asset_id: int) -> PhysicalAsset:
    a = db.query(PhysicalAsset).filter(
        PhysicalAsset.id == asset_id,
        PhysicalAsset.tenant_id == current_tenant_id(),
    ).first()
    if not a:
        raise HTTPException(404, "Asset fisico non trovato")
    return a


# ── Home archivio (v3.5.0-alpha.172.358, interfaccia stile Frame MAM) ──

ON_SITE = ("in_archive", "to_return", "in_use")   # supporti fisicamente in sede


@router.get("/home", response_class=HTMLResponse)
async def archive_home_page(request: Request):
    return _tpl().TemplateResponse("pages/archive_home.html", {"request": request})


@router.get("/labels", response_class=HTMLResponse)
async def archive_labels_page(request: Request):
    """v3.5.0-alpha.172.361 — coda etichette QR (come "Etichette QR" del MAM)."""
    from app.services.asset_qr import qr_base_url
    return _tpl().TemplateResponse("pages/archive_labels.html", {
        "request": request,
        "qr_base": qr_base_url(request),
        "qr_public": bool((settings.public_base_url or "").strip()),
    })


@router.get("/{asset_id:int}", response_class=HTMLResponse)
async def archive_item_page(asset_id: int, request: Request, db: Session = Depends(get_db)):
    """v3.5.0-alpha.172.361 — scheda supporto a pagina intera (come il MAM).
    I dati arrivano dalle API esistenti; qui si verifica solo che il supporto
    esista nel tenant, per dare un 404 vero."""
    a = db.query(PhysicalAsset.id, PhysicalAsset.label).filter(
        PhysicalAsset.id == asset_id,
        PhysicalAsset.tenant_id == current_tenant_id(),
    ).first()
    if not a:
        raise HTTPException(404, "Supporto non trovato")
    try:
        _require_perm(request)
        can_edit = True
    except HTTPException:
        can_edit = False
    return _tpl().TemplateResponse("pages/archive_item.html", {
        "request": request, "asset_id": a.id, "asset_label": a.label, "can_edit": can_edit,
        "kinds": [k.value for k in PhysicalAssetKind],
    })


@router.get("/search", response_class=HTMLResponse)
async def archive_search_page(request: Request):
    return _tpl().TemplateResponse("pages/archive_search.html", {
        "request": request,
        "kinds": [k.value for k in PhysicalAssetKind],
        "statuses": list(ARCHIVE_STATUSES),
    })


@router.get("/archive/api/search")
async def archive_search(request: Request, q: str = "", group: Optional[str] = None,
                         db: Session = Depends(get_db)):
    """Ricerca unica: supporti, file digitali, bolle, progetti (v3.5.0-alpha.172.359)."""
    from app.services.archive_search import search
    from app.services.rbac import current_user_optional
    keys = ("project_id", "kind", "status", "asset_type", "direction", "signed")
    f = {k: v for k, v in request.query_params.items() if k in keys and v}
    if f.get("project_id") and not str(f["project_id"]).isdigit():
        raise HTTPException(400, "project_id non valido")
    return search(db, current_user_optional(request), q, group, f)


@router.get("/archive/api/search/options")
async def archive_search_options(request: Request, db: Session = Depends(get_db)):
    """Valori per i filtri della ricerca: progetti visibili e tipi di file."""
    from app.models import Asset
    from app.services.archive_search import _visible_projects
    from app.services.media_gate import user_can_media
    from app.services.rbac import current_user_optional
    user = current_user_optional(request)
    tid = current_tenant_id()
    qp = db.query(Project).filter(Project.tenant_id == tid)
    visible = _visible_projects(db, user)
    if visible is not None:
        qp = qp.filter(Project.id.in_(visible or {0}))
    projects = [{"id": p.id, "label": f"{p.code} — {p.title}" if p.code else p.title}
                for p in qp.all()]
    projects.sort(key=lambda x: (x["label"] or "").lower())
    types = []
    if user_can_media(user):
        types = sorted({getattr(t, "value", t) for (t,) in db.query(Asset.asset_type).filter(
            Asset.tenant_id == tid).distinct().all() if t})
    return {"projects": projects, "asset_types": types}


def _asset_name(a: Optional[PhysicalAsset]) -> Optional[str]:
    if a is None:
        return None
    return a.volume or a.label


@router.get("/archive/api/home")
async def archive_home_data(db: Session = Depends(get_db)):
    """Numeri chiave, ultimi movimenti e attività recente dell'archivio."""
    from app.models import DeliveryNote
    tid = current_tenant_id()
    live = db.query(PhysicalAsset).filter(PhysicalAsset.tenant_id == tid, PhysicalAsset.deleted_at.is_(None))

    in_archive = live.filter(PhysicalAsset.archive_status == "in_archive").count()
    by_kind = (db.query(PhysicalAsset.kind, func.count(PhysicalAsset.id))
               .filter(PhysicalAsset.tenant_id == tid, PhysicalAsset.deleted_at.is_(None),
                       PhysicalAsset.archive_status == "in_archive")
               .group_by(PhysicalAsset.kind).order_by(func.count(PhysicalAsset.id).desc()).limit(3).all())
    to_return = live.filter(PhysicalAsset.archive_status == "to_return").count()
    unassigned = live.filter(PhysicalAsset.archive_status.in_(ON_SITE),
                             PhysicalAsset.location_id.is_(None)).count()
    notes = db.query(DeliveryNote).filter(DeliveryNote.tenant_id == tid, DeliveryNote.is_cancelled == False)  # noqa: E712
    notes_to_sign = notes.filter(DeliveryNote.is_signed == False).count()  # noqa: E712
    since = now_utc() - timedelta(days=30)
    moves_30d = db.query(AssetMovement).filter(AssetMovement.tenant_id == tid,
                                               AssetMovement.movement_date >= since).count()

    # Ultimi movimenti di ingresso/uscita (registro I/O)
    mv_rows = (db.query(AssetMovement).filter(AssetMovement.tenant_id == tid)
               .order_by(AssetMovement.movement_date.desc(), AssetMovement.id.desc()).limit(8).all())
    asset_ids = {m.physical_asset_id for m in mv_rows if m.physical_asset_id}

    # Attività recente: spostamenti in sede, cambi progetto, bolle create/firmate
    loc_moves = (db.query(PhysicalAssetLocationMove).filter(PhysicalAssetLocationMove.tenant_id == tid)
                 .order_by(PhysicalAssetLocationMove.moved_at.desc()).limit(10).all())
    proj_changes = (db.query(PhysicalAssetProjectChange).filter(PhysicalAssetProjectChange.tenant_id == tid)
                    .order_by(PhysicalAssetProjectChange.changed_at.desc()).limit(10).all())
    recent_notes = notes.order_by(DeliveryNote.created_at.desc()).limit(10).all()
    asset_ids |= {x.physical_asset_id for x in loc_moves} | {x.physical_asset_id for x in proj_changes}
    assets = {a.id: a for a in db.query(PhysicalAsset).filter(
        PhysicalAsset.tenant_id == tid, PhysicalAsset.id.in_(asset_ids or {0})).all()}
    loc_ids = {x.from_location_id for x in loc_moves} | {x.to_location_id for x in loc_moves}
    locs = {loc.id: loc.name for loc in db.query(PhysicalLocation).filter(
        PhysicalLocation.tenant_id == tid, PhysicalLocation.id.in_({i for i in loc_ids if i} or {0})).all()}
    proj_ids = {x.to_project_id for x in proj_changes if x.to_project_id}
    projs = {p.id: (p.code or p.title) for p in db.query(Project).filter(
        Project.tenant_id == tid, Project.id.in_(proj_ids or {0})).all()}

    def iso(d):
        return d.isoformat() if d else None

    movements = [{
        "id": m.id,
        "type": getattr(m.movement_type, "value", m.movement_type),
        "date": iso(m.movement_date),
        "asset_id": m.physical_asset_id,
        "asset": (_asset_name(assets.get(m.physical_asset_id)) or (m.contents_description or "")[:120]
                  or m.delivery_note_number or None),
        "party": (m.to_party if getattr(m.movement_type, "value", "") in ("outgest", "return_to_client")
                  else m.from_party) or None,
        "note_number": m.delivery_note_number,
        "confirmed": bool(m.confirmed_at),
    } for m in mv_rows]

    activity = [{
        "kind": "move", "at": iso(x.moved_at), "who": x.user_name,
        "asset_id": x.physical_asset_id, "asset": _asset_name(assets.get(x.physical_asset_id)),
        "from": locs.get(x.from_location_id), "to": locs.get(x.to_location_id),
    } for x in loc_moves] + [{
        "kind": "project", "at": iso(x.changed_at), "who": x.user_name,
        "asset_id": x.physical_asset_id, "asset": _asset_name(assets.get(x.physical_asset_id)),
        "to": projs.get(x.to_project_id),
    } for x in proj_changes]
    for n in recent_notes:
        activity.append({"kind": "note_created", "at": iso(n.created_at), "who": n.operator_name,
                         "note_id": n.id, "number": n.number, "direction": n.direction})
        if n.is_signed and n.signed_at:
            activity.append({"kind": "note_signed", "at": iso(n.signed_at), "who": None,
                             "note_id": n.id, "number": n.number, "direction": n.direction})
    activity.sort(key=lambda e: e["at"] or "", reverse=True)

    return {
        "kpis": {
            "in_archive": in_archive,
            "by_kind": [{"kind": getattr(k, "value", k), "n": n} for k, n in by_kind],
            "to_return": to_return,
            "unassigned": unassigned,
            "notes_to_sign": notes_to_sign,
            "notes_total": notes.count(),
            "movements_30d": moves_30d,
        },
        "movements": movements,
        "activity": activity[:10],
    }


# ── Pagina board ─────────────────────────────────────────────

@router.get("/board", response_class=HTMLResponse)
async def physical_board_page(request: Request):
    return _tpl().TemplateResponse(
        "pages/physical_assets_board.html",
        {"request": request, "kinds": [k.value for k in PhysicalAssetKind]},
    )


@router.get("/archive/api/board")
async def board_data(db: Session = Depends(get_db)):
    """Supporti in sede (non usciti, non nel cestino) + location attive."""
    tid = current_tenant_id()
    locs = db.query(PhysicalLocation).filter(
        PhysicalLocation.tenant_id == tid, PhysicalLocation.is_active == True,  # noqa: E712
    ).order_by(PhysicalLocation.sort_order, func.lower(PhysicalLocation.name)).all()
    rows = db.query(PhysicalAsset).filter(
        PhysicalAsset.tenant_id == tid,
        PhysicalAsset.deleted_at.is_(None),
        PhysicalAsset.archive_status != "out",
    ).all()
    pids = {a.project_id for a in rows if a.project_id}
    pmap = {p.id: p for p in db.query(Project).filter(
        Project.id.in_(pids), Project.tenant_id == tid).all()} if pids else {}
    active_ids = {l.id for l in locs}
    assets = []
    for a in rows:
        p = pmap.get(a.project_id)
        assets.append({
            "id": a.id,
            "label": a.label,
            "volume": a.volume,
            "kind": a.kind.value if a.kind else None,
            "shelf": a.shelf,
            "library": a.library,
            "custodian_name": a.custodian_name,
            "archive_status": a.archive_status or "in_archive",
            "project_code": p.code if p else None,
            "project_title": p.title if p else None,
            # una location disattivata finisce fra "da assegnare" sulla board
            "location_id": a.location_id if a.location_id in active_ids else None,
        })
    return {"locations": [location_dict(l) for l in locs], "assets": assets}


# ── Location interne ─────────────────────────────────────────

@router.get("/archive/api/locations")
async def list_locations(include_inactive: bool = False, db: Session = Depends(get_db)):
    tid = current_tenant_id()
    q = db.query(PhysicalLocation).filter(PhysicalLocation.tenant_id == tid)
    if not include_inactive:
        q = q.filter(PhysicalLocation.is_active == True)  # noqa: E712
    locs = q.order_by(PhysicalLocation.sort_order, func.lower(PhysicalLocation.name)).all()
    counts = dict(db.query(PhysicalAsset.location_id, func.count(PhysicalAsset.id)).filter(
        PhysicalAsset.tenant_id == tid,
        PhysicalAsset.deleted_at.is_(None),
        PhysicalAsset.archive_status != "out",
        PhysicalAsset.location_id.is_not(None),
    ).group_by(PhysicalAsset.location_id).all())
    return [location_dict(l, counts.get(l.id, 0)) for l in locs]


def _validate_location_fields(name: Optional[str], kind: Optional[str]):
    if name is not None and not name.strip():
        raise HTTPException(400, "Nome della location obbligatorio")
    if kind is not None and kind not in LOCATION_KINDS:
        raise HTTPException(400, f"Tipo di location non valido: {kind}")


@router.post("/archive/api/locations")
async def create_location(
    request: Request,
    name: str = Form(...),
    kind: str = Form("workroom"),
    color: Optional[str] = Form(None),
    sort_order: Optional[int] = Form(None),
    notes: Optional[str] = Form(None),
    db: Session = Depends(get_db),
):
    _require_admin(request)
    _validate_location_fields(name, kind)
    tid = current_tenant_id()
    dup = db.query(PhysicalLocation.id).filter(
        PhysicalLocation.tenant_id == tid,
        func.lower(PhysicalLocation.name) == name.strip().lower(),
    ).first()
    if dup:
        raise HTTPException(409, f"Esiste già una location «{name.strip()}»")
    if sort_order is None:
        sort_order = (db.query(func.max(PhysicalLocation.sort_order)).filter(
            PhysicalLocation.tenant_id == tid).scalar() or 0) + 10
    loc = PhysicalLocation(
        tenant_id=tid, code=next_location_code(db), name=name.strip()[:120], kind=kind,
        color=safe_color(color, "#2563eb"), sort_order=sort_order,
        notes=(notes or "").strip() or None, is_active=True,
    )
    db.add(loc); db.commit(); db.refresh(loc)
    return location_dict(loc, 0)


@router.put("/archive/api/locations/{location_id}")
async def update_location(
    location_id: int,
    request: Request,
    name: Optional[str] = Form(None),
    kind: Optional[str] = Form(None),
    color: Optional[str] = Form(None),
    sort_order: Optional[int] = Form(None),
    notes: Optional[str] = Form(None),
    is_active: Optional[bool] = Form(None),
    db: Session = Depends(get_db),
):
    _require_admin(request)
    loc = get_location(db, location_id)
    if not loc:
        raise HTTPException(404, "Location non trovata")
    _validate_location_fields(name, kind)
    if name is not None:
        dup = db.query(PhysicalLocation.id).filter(
            PhysicalLocation.tenant_id == loc.tenant_id,
            PhysicalLocation.id != loc.id,
            func.lower(PhysicalLocation.name) == name.strip().lower(),
        ).first()
        if dup:
            raise HTTPException(409, f"Esiste già una location «{name.strip()}»")
        loc.name = name.strip()[:120]
    if kind is not None:
        loc.kind = kind
    if color is not None:
        loc.color = safe_color(color, loc.color or "#2563eb")
    if sort_order is not None:
        loc.sort_order = sort_order
    if notes is not None:
        loc.notes = notes.strip() or None
    if is_active is not None:
        loc.is_active = is_active
    db.commit(); db.refresh(loc)
    return location_dict(loc)


@router.delete("/archive/api/locations/{location_id}")
async def deactivate_location(location_id: int, request: Request, db: Session = Depends(get_db)):
    """Soft delete: i supporti restano collegati (sulla board vanno fra
    "da assegnare" finché non si riattiva o li si sposta)."""
    _require_admin(request)
    loc = get_location(db, location_id)
    if not loc:
        raise HTTPException(404, "Location non trovata")
    loc.is_active = False
    db.commit()
    return {"ok": True, "id": location_id}


# ── Spostamenti ──────────────────────────────────────────────

def _parse_ids(raw: str) -> list[int]:
    try:
        ids = [int(x) for x in (raw or "").replace(";", ",").split(",") if x.strip()]
    except ValueError:
        raise HTTPException(400, "asset_ids non validi")
    if not ids:
        raise HTTPException(400, "Nessun supporto indicato")
    if len(ids) > 5000:
        raise HTTPException(400, "Troppi supporti in una sola operazione (max 5000)")
    return list(dict.fromkeys(ids))


@router.post("/archive/api/move")
async def move_assets(
    request: Request,
    asset_ids: str = Form(...),
    location_id: Optional[int] = Form(None),
    note: Optional[str] = Form(None),
    via: str = Form("manual"),
    db: Session = Depends(get_db),
):
    """Sposta uno o più supporti. `location_id` vuoto/0 = da assegnare.
    I supporti usciti (fuori sede) non si spostano: vanno prima fatti rientrare."""
    user = _require_perm(request)
    if via not in MOVE_VIAS or via in ("ingest", "outgest"):
        raise HTTPException(400, f"via non valida: {via}")
    if location_id and not get_location(db, location_id):
        raise HTTPException(400, "Location non trovata")
    ids = _parse_ids(asset_ids)
    assets = db.query(PhysicalAsset).filter(
        PhysicalAsset.tenant_id == current_tenant_id(),
        PhysicalAsset.id.in_(ids),
        PhysicalAsset.deleted_at.is_(None),
    ).all()
    moved, skipped_out, unchanged = 0, [], 0
    moved_assets = []
    for a in assets:
        if (a.archive_status or "in_archive") == "out":
            skipped_out.append(a.label)
            continue
        if record_location_move(db, a, location_id or None, via=via, note=note, user=user):
            moved += 1
            moved_assets.append(a)
        else:
            unchanged += 1
    # v3.5.0-alpha.172.317 — notifica a chi segue i supporti / progetti / produzioni
    if moved_assets:
        from app.services import archive_notify
        loc = get_location(db, location_id) if location_id else None
        archive_notify.assets_moved(db, moved_assets, loc.name if loc else None, getattr(user, "id", None))
    db.commit()
    return {
        "moved": moved,
        "unchanged": unchanged,
        "skipped_out": skipped_out,
        "not_found": len(ids) - len(assets),
    }


@router.post("/archive/api/{asset_id}/reassign-project")
async def reassign_project(
    asset_id: int,
    request: Request,
    project_id: Optional[int] = Form(None),
    reason: str = Form(...),
    db: Session = Depends(get_db),
):
    """Riassegna il supporto a un altro progetto (0/vuoto = nessuno). Motivo obbligatorio."""
    user = _require_perm(request)
    if not (reason or "").strip():
        raise HTTPException(400, "Indica il motivo della riassegnazione")
    a = _asset_or_404(db, asset_id)
    if project_id:
        p = db.query(Project.id).filter(
            Project.id == project_id, Project.tenant_id == current_tenant_id()).first()
        if not p:
            raise HTTPException(400, "Progetto non trovato")
    changed = record_project_change(db, a, project_id or None, reason=reason, user=user)
    if changed:
        from app.services.project_access import log_asset_access
        from app.models import AssetAccessAction
        log_asset_access(db, user=user, action=AssetAccessAction.update,
                         project_id=project_id or None, request=request,
                         extra=f"physical_asset_id={a.id} riassegnato a project_id={project_id or None}: {reason.strip()[:200]}",
                         commit=False)
    db.commit()
    return {"ok": True, "changed": changed, "project_id": a.project_id}


# ── Storico unificato ────────────────────────────────────────

_VIA_LABEL = {"manual": "manuale", "scanner": "con scanner", "board": "dalla board",
              "bulk": "in blocco", "ingest": "all'ingresso", "outgest": "in uscita"}


def _iso(v) -> Optional[str]:
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.isoformat() + ("" if v.tzinfo else "Z")
    return v.isoformat()


def _contents_events(db: Session, pa_id: int, tid: int) -> list[dict]:
    """File messi o tolti dal supporto. Un catalogo LTO porta migliaia di
    file nello stesso momento: si raggruppano per giorno e per persona."""
    from app.models import Asset, AssetMembership, User
    rows = db.query(AssetMembership, Asset.original_name).outerjoin(
        Asset, Asset.id == AssetMembership.asset_id,
    ).filter(
        AssetMembership.tenant_id == tid,
        AssetMembership.physical_asset_id == pa_id,
    ).all()
    uids = {m.added_by_user_id for m, _ in rows} | {m.removed_by_user_id for m, _ in rows}
    uids.discard(None)
    names = {u.id: u.full_name for u in db.query(User).filter(User.id.in_(uids)).all()} if uids else {}
    groups: dict = {}
    for m, name in rows:
        label = name or (m.path_on_media or "").rstrip("/").split("/")[-1] or "file"
        for kind, ts, uid in (("added", m.added_at, m.added_by_user_id),
                              ("removed", m.removed_at, m.removed_by_user_id)):
            if not ts:
                continue
            g = groups.setdefault((kind, ts.date(), uid), {"ts": ts, "names": []})
            g["ts"] = max(g["ts"], ts)
            g["names"].append(label)
    ev = []
    for (kind, _day, uid), g in groups.items():
        n = len(g["names"])
        verb = "aggiunto" if kind == "added" else "tolto"
        title = (f"File {verb}: {g['names'][0]}" if n == 1
                 else f"{n} file {'aggiunti' if kind == 'added' else 'tolti'}")
        detail = names.get(uid) or ""
        if n > 1:
            sample = ", ".join(g["names"][:3]) + ("…" if n > 3 else "")
            detail = " · ".join(x for x in (detail, sample) if x)
        ev.append({"ts": _iso(g["ts"]), "kind": "contents", "title": title, "detail": detail})
    return ev


@router.get("/archive/api/{asset_id}/history")
async def asset_history(asset_id: int, db: Session = Depends(get_db)):
    a = _asset_or_404(db, asset_id)
    tid = current_tenant_id()
    moves = db.query(PhysicalAssetLocationMove).filter(
        PhysicalAssetLocationMove.tenant_id == tid,
        PhysicalAssetLocationMove.physical_asset_id == a.id).all()
    changes = db.query(PhysicalAssetProjectChange).filter(
        PhysicalAssetProjectChange.tenant_id == tid,
        PhysicalAssetProjectChange.physical_asset_id == a.id).all()
    movements = db.query(AssetMovement).filter(
        AssetMovement.tenant_id == tid, AssetMovement.physical_asset_id == a.id).all()
    photos = db.query(PhysicalAssetPhoto).filter(
        PhysicalAssetPhoto.tenant_id == tid, PhysicalAssetPhoto.physical_asset_id == a.id).all()

    # v3.5.0-alpha.172.314 — DDT con bolla firmabile: link dallo storico
    from app.models import DeliveryNote
    dn_numbers = {mv.delivery_note_number for mv in movements if mv.delivery_note_number}
    dn_map = {d.number: d.id for d in db.query(DeliveryNote).filter(
        DeliveryNote.tenant_id == tid, DeliveryNote.number.in_(dn_numbers)).all()} if dn_numbers else {}
    loc_ids = {m.from_location_id for m in moves} | {m.to_location_id for m in moves}
    loc_ids.discard(None)
    locs = {l.id: l for l in db.query(PhysicalLocation).filter(
        PhysicalLocation.id.in_(loc_ids), PhysicalLocation.tenant_id == tid).all()} if loc_ids else {}
    proj_ids = {c.from_project_id for c in changes} | {c.to_project_id for c in changes}
    proj_ids.discard(None)
    projs = {p.id: p for p in db.query(Project).filter(
        Project.id.in_(proj_ids), Project.tenant_id == tid).all()} if proj_ids else {}

    def lname(lid, out=False):
        if lid is None:
            return "fuori sede" if out else "da assegnare"
        l = locs.get(lid)
        return l.name if l else f"location #{lid}"

    def pname(pid):
        if pid is None:
            return "nessun progetto"
        p = projs.get(pid)
        return f"{p.code} — {p.title}" if p else f"progetto #{pid}"

    ev = []
    for m in moves:
        out = m.via == "outgest"
        ev.append({"ts": _iso(m.moved_at), "kind": "location",
                   "title": (f"Uscito da {lname(m.from_location_id)}" if out
                             else f"Spostato: {lname(m.from_location_id)} → {lname(m.to_location_id)}"),
                   "detail": " · ".join(x for x in (m.user_name, m.note, _VIA_LABEL.get(m.via)) if x)})
    for c in changes:
        ev.append({"ts": _iso(c.changed_at), "kind": "project",
                   "title": f"Progetto: {pname(c.from_project_id)} → {pname(c.to_project_id)}",
                   "detail": " · ".join(x for x in (c.user_name, c.reason) if x)})
    for mv in movements:
        mt = mv.movement_type.value if mv.movement_type else ""
        inbound = mt in ("ingest", "return_from_client")
        ev.append({"ts": _iso(mv.movement_date), "kind": "movement",
                   "title": f"{'Ingresso' if inbound else 'Uscita' if mt in ('outgest', 'return_to_client') else 'Movimento'}"
                            f"{' · DDT ' + mv.delivery_note_number if mv.delivery_note_number else ''}",
                   "detail": " · ".join(x for x in (mv.from_party if inbound else mv.to_party,
                                                     mv.contents_description) if x),
                   "movement_id": mv.id,
                   "delivery_note_id": dn_map.get(mv.delivery_note_number)})
        if mv.confirmed_at:
            ev.append({"ts": _iso(mv.confirmed_at), "kind": "movement",
                       "title": f"Confermato DDT {mv.delivery_note_number or ''}".strip(),
                       "detail": mv.confirmed_by_name or ""})
    for ph in photos:
        ev.append({"ts": _iso(ph.taken_at), "kind": "photo", "title": "Foto aggiunta",
                   "detail": " · ".join(x for x in (ph.author_name, ph.note) if x),
                   "photo_id": ph.id})
    # v3.5.0-alpha.172.315 — copie (YoYotta / MHL / manuali) da/verso il supporto
    from app.models import PhysicalCopy
    copies = db.query(PhysicalCopy).filter(
        PhysicalCopy.tenant_id == tid, PhysicalCopy.deleted_at.is_(None),
        or_(PhysicalCopy.source_asset_id == a.id, PhysicalCopy.dest_asset_id == a.id)).all()
    for cp in copies:
        is_dest = cp.dest_asset_id == a.id
        other = cp.source if is_dest else cp.destination
        # copied_at è ora locale del report (naive, senza "Z"); created_at è UTC
        ev.append({"ts": cp.copied_at.isoformat() if cp.copied_at else _iso(cp.created_at), "kind": "copy",
                   "title": (f"Copia ricevuta da {other}" if is_dest else f"Copiato su {other}") if other
                            else ("Copia ricevuta" if is_dest else "Copia effettuata"),
                   "detail": " · ".join(x for x in (
                       cp.job_name, f"{cp.file_count} file" if cp.file_count else None,
                       f"{cp.size_gb:g} GB" if cp.size_gb else None,
                       "ERRORE di verifica" if cp.verification == "error" else None, cp.operator) if x),
                   "copy_id": cp.id})
    ev.extend(_contents_events(db, a.id, tid))
    if a.deposited_at:
        ev.append({"ts": _iso(a.deposited_at), "kind": "movement", "title": "Deposito in archivio",
                   "detail": f"depositato da {a.deposited_by}" if a.deposited_by else ""})
    if a.withdrawn_at:
        ev.append({"ts": _iso(a.withdrawn_at), "kind": "movement", "title": "Ritiro / riconsegna",
                   "detail": a.withdrawn_by or ""})
    if a.last_verified_at:
        ev.append({"ts": _iso(a.last_verified_at), "kind": "verify", "title": "Verifica integrità",
                   "detail": a.condition or ""})
    if a.created_at:
        ev.append({"ts": _iso(a.created_at), "kind": "created", "title": "Supporto registrato", "detail": ""})
    ev.sort(key=lambda e: e["ts"] or "", reverse=True)
    return ev


# ── Foto ─────────────────────────────────────────────────────

def _photo_dir(asset_id: int) -> Path:
    return settings.upload_dir / f"t{current_tenant_id()}" / "physical_photos" / str(asset_id)


def _photo_dict(p: PhysicalAssetPhoto) -> dict:
    return {
        "id": p.id,
        "physical_asset_id": p.physical_asset_id,
        "movement_id": p.movement_id,
        "url": f"/physical-assets/archive/api/photos/{p.id}/file",
        "original_name": p.original_name,
        "file_size": p.file_size,
        "note": p.note,
        "taken_at": _iso(p.taken_at),
        "author_name": p.author_name,
    }


@router.get("/archive/api/{asset_id}/photos")
async def list_photos(asset_id: int, db: Session = Depends(get_db)):
    a = _asset_or_404(db, asset_id)
    rows = db.query(PhysicalAssetPhoto).filter(
        PhysicalAssetPhoto.tenant_id == current_tenant_id(),
        PhysicalAssetPhoto.physical_asset_id == a.id,
    ).order_by(PhysicalAssetPhoto.taken_at.desc()).all()
    return [_photo_dict(p) for p in rows]


@router.post("/archive/api/{asset_id}/photos")
async def upload_photos(
    asset_id: int,
    request: Request,
    files: list[UploadFile] = File(...),
    note: Optional[str] = Form(None),
    movement_id: Optional[int] = Form(None),
    db: Session = Depends(get_db),
):
    user = _require_perm(request)
    a = _asset_or_404(db, asset_id)
    if movement_id:
        mv = db.query(AssetMovement.id).filter(
            AssetMovement.id == movement_id, AssetMovement.tenant_id == current_tenant_id(),
            AssetMovement.physical_asset_id == a.id).first()
        if not mv:
            raise HTTPException(400, "Movimento non trovato per questo supporto")
    max_bytes = int(settings.max_upload_mb) * 1024 * 1024
    dest = _photo_dir(a.id)
    out = []
    for f in files:
        mime = (f.content_type or mimetypes.guess_type(f.filename or "")[0] or "").lower()
        if mime not in PHOTO_MIME:
            raise HTTPException(400, f"«{f.filename}» non è una foto (JPEG, PNG, WebP, HEIC)")
        data = await f.read()
        if not data:
            raise HTTPException(400, f"«{f.filename}» è vuoto")
        if len(data) > max_bytes:
            raise HTTPException(413, f"«{f.filename}» supera {settings.max_upload_mb} MB")
        dest.mkdir(parents=True, exist_ok=True)
        ext = (Path(f.filename or "").suffix.lower() or mimetypes.guess_extension(mime) or ".jpg")[:8]
        path = dest / f"{now_utc().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}{ext}"
        path.write_bytes(data)
        p = PhysicalAssetPhoto(
            tenant_id=a.tenant_id, physical_asset_id=a.id, movement_id=movement_id or None,
            file_path=str(path), original_name=(f.filename or "")[:255] or None, mime_type=mime,
            file_size=len(data), note=(note or "").strip() or None, taken_at=now_utc(),
            author_user_id=getattr(user, "id", None), author_name=user_label(user),
        )
        db.add(p); db.flush()
        out.append(p)
    db.commit()
    return [_photo_dict(p) for p in out]


def _photo_or_404(db: Session, photo_id: int) -> PhysicalAssetPhoto:
    p = db.query(PhysicalAssetPhoto).filter(
        PhysicalAssetPhoto.id == photo_id,
        PhysicalAssetPhoto.tenant_id == current_tenant_id(),
    ).first()
    if not p:
        raise HTTPException(404, "Foto non trovata")
    return p


@router.get("/archive/api/photos/{photo_id}/file")
async def photo_file(photo_id: int, db: Session = Depends(get_db)):
    p = _photo_or_404(db, photo_id)
    path = Path(p.file_path)
    if not path.is_file():
        raise HTTPException(404, "File della foto mancante")
    return FileResponse(str(path), media_type=p.mime_type or "image/jpeg")


@router.delete("/archive/api/photos/{photo_id}")
async def delete_photo(photo_id: int, request: Request, db: Session = Depends(get_db)):
    _require_perm(request)
    p = _photo_or_404(db, photo_id)
    path = Path(p.file_path)
    db.delete(p)
    db.commit()
    try:
        if path.is_file():
            path.unlink()
    except OSError:
        pass  # il record è già sparito: un file orfano non blocca l'utente
    return {"ok": True, "id": photo_id}


# ── Export PDF dell'elenco supporti (v3.5.0-alpha.172.362) ──

EXPORT_MAX = 5000


@router.post("/archive/api/export.pdf")
async def export_assets_pdf(
    ids: str = Form(...),                 # id separati da virgola, nell'ordine dell'elenco
    columns: str = Form(...),             # chiavi colonna separate da virgola
    headers: Optional[str] = Form(None),  # JSON: intestazioni tradotte, stesso ordine
    photos: bool = Form(False),
    subtitle: Optional[str] = Form(None),
    labels: Optional[str] = Form(None),   # JSON: {text, status, kind} tradotti
    db: Session = Depends(get_db),
):
    import json
    from fastapi.responses import Response
    from app.routers.physical_assets import _attach_projects, _serialize
    from app.services.archive_pdf import COLUMNS, render_assets_pdf
    from app.services.branding import get_branding

    try:
        id_list = [int(v) for v in ids.split(",") if v.strip()]
    except ValueError:
        raise HTTPException(400, "Elenco supporti non valido")
    if not id_list:
        raise HTTPException(400, "Nessun supporto da esportare")
    if len(id_list) > EXPORT_MAX:
        raise HTTPException(400, f"Troppi supporti (massimo {EXPORT_MAX}): restringi i filtri")
    keys = [k.strip() for k in columns.split(",") if k.strip()]
    bad = [k for k in keys if k not in COLUMNS]
    if bad or not keys:
        raise HTTPException(400, f"Colonne non valide: {', '.join(bad) or '—'}")
    try:
        hdr = json.loads(headers) if headers else []
        lab = json.loads(labels) if labels else None
    except json.JSONDecodeError:
        raise HTTPException(400, "Etichette non valide")
    if not isinstance(hdr, list):
        hdr = []
    cols = [(k, str(hdr[i]) if i < len(hdr) and hdr[i] else k) for i, k in enumerate(keys)]

    found = {a.id: a for a in db.query(PhysicalAsset).filter(
        PhysicalAsset.tenant_id == current_tenant_id(),
        PhysicalAsset.id.in_(id_list)).all()}
    order = [i for i in dict.fromkeys(id_list) if i in found]   # ordine dell'elenco, senza doppioni
    rows = _attach_projects(db, [_serialize(found[i]) for i in order])

    photo_map = None
    if photos and order:
        photo_map = {}
        for p in db.query(PhysicalAssetPhoto).filter(
                PhysicalAssetPhoto.tenant_id == current_tenant_id(),
                PhysicalAssetPhoto.physical_asset_id.in_(order)).order_by(PhysicalAssetPhoto.taken_at).all():
            photo_map.setdefault(p.physical_asset_id, []).append({"path": p.file_path, "note": p.note})

    pdf = render_assets_pdf(rows, cols, photos=photo_map, brand=get_branding(db),
                            subtitle=(subtitle or "")[:500], label_overrides=lab if isinstance(lab, dict) else None)
    name = f"archivio_supporti_{now_utc().strftime('%Y-%m-%d')}.pdf"
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


# Esportati per i test / per altri router.
__all__ = ["router", "ARCHIVE_STATUSES"]
