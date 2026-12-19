"""Media Library — serializer unificato Asset (digitale) + PhysicalAsset (fisico).
Read-only (Fase A). Tenant-scoped + visibilità TPN. Righe omogenee per il browser.

Task 2: asset digitali (Asset).
Task 3: PhysicalAsset (fisico) fuso nello stesso elenco, ordinato per
created_at DESC, con paginazione best-effort cross-natura. department/
delivery_status/linked_to_delivery arrivano in Task 4 (join deliverable)."""
from __future__ import annotations
from datetime import datetime
from typing import Optional
from sqlalchemy import or_, func
from sqlalchemy.orm import Session
from app.models.models import (
    Asset, AssetType, AssetProposedState, PhysicalAsset, PhysicalAssetKind,
    Project, Client, Job,
    DeliverableAsset, JobDeliverable, DeliverableStatus, PriceItem, Department,
    DeliveryTemplate, AssetContentState, AssetMembership,
)
from app.context import current_tenant_id
from app.services.project_access import sees_all_projects, sees_internal_queue
from app.services.project_access import accessible_project_ids


# Filtri validi solo per una natura: se presenti restringono l'elenco a quella
# natura (una riga fisica non ha asset_type/proposed_state/tech; una digitale
# non ha physical_kind).
_DIGITAL_ONLY_FILTERS = ("asset_type", "proposed_state",
                         "tech_resolution", "tech_codec", "tech_hdr", "tech_frame_rate", "todo")
_PHYSICAL_ONLY_FILTERS = ("physical_kind",)

CONTENT_STATES = tuple(s.value for s in AssetContentState)


def media_counts(db: Session, asset_ids: list[int]) -> dict[int, int]:
    """Quanti supporti contengono oggi ciascun asset (membership attive)."""
    if not asset_ids:
        return {}
    rows = db.query(AssetMembership.asset_id, func.count(AssetMembership.id)).join(
        PhysicalAsset, PhysicalAsset.id == AssetMembership.physical_asset_id,
    ).filter(
        AssetMembership.tenant_id == current_tenant_id(),
        AssetMembership.asset_id.in_(asset_ids),
        AssetMembership.removed_at.is_(None),
        PhysicalAsset.deleted_at.is_(None),   # supporto nel cestino: non conta
    ).group_by(AssetMembership.asset_id).all()
    return {aid: n for aid, n in rows}


def asset_supports(db: Session, asset_id: int) -> list[dict]:
    """Supporti fisici su cui il file sta o è stato (storico AssetMembership).
    Prima quelli dove il file c'è ancora, poi i più recenti."""
    rows = db.query(AssetMembership, PhysicalAsset).join(
        PhysicalAsset, PhysicalAsset.id == AssetMembership.physical_asset_id,
    ).filter(
        AssetMembership.tenant_id == current_tenant_id(),
        AssetMembership.asset_id == asset_id,
        PhysicalAsset.deleted_at.is_(None),
    ).all()
    out = [{
        "membership_id": m.id,
        "physical_asset_id": pa.id,
        "label": pa.label,
        "volume": pa.volume,
        "kind": pa.kind.value if pa.kind else None,
        "archive_status": pa.archive_status,
        "path_on_media": m.path_on_media,
        "added_at": m.added_at.isoformat() if m.added_at else None,
        "removed_at": m.removed_at.isoformat() if m.removed_at else None,
        "present": m.removed_at is None,
    } for m, pa in rows]
    present = sorted([r for r in out if r["present"]], key=lambda r: r["added_at"] or "", reverse=True)
    past = sorted([r for r in out if not r["present"]], key=lambda r: r["removed_at"] or "", reverse=True)
    return present + past


def removal_info(db: Session, asset: Asset, user) -> Optional[dict]:
    """Richiesta di eliminazione aperta, o l'ultima eseguita (chi, quando,
    perché). La scheda del file resta sempre: Claqo registra, non cancella."""
    from app.models.models import DestructionRequest, User
    from app.services.rbac import has_permission
    reqs = db.query(DestructionRequest).filter(
        DestructionRequest.tenant_id == current_tenant_id(),
        DestructionRequest.asset_id == asset.id,
        DestructionRequest.status.in_(("requested", "approved", "done")),
    ).order_by(DestructionRequest.id.desc()).all()
    if not reqs:
        return None
    open_ = [r for r in reqs if r.status in ("requested", "approved")]
    r = open_[0] if open_ else reqs[0]
    uids = {r.requested_by_user_id, r.approved_by_user_id, r.closed_by_user_id} - {None}
    names = {u.id: u.full_name for u in db.query(User).filter(User.id.in_(uids)).all()} if uids else {}
    iso = lambda v: v.isoformat() + "Z" if v else None
    uid = getattr(user, "id", None)
    return {
        "id": r.id,
        "status": r.status,
        "reason": r.reason,
        "requested_by": names.get(r.requested_by_user_id),
        "approved_by": names.get(r.approved_by_user_id),
        "closed_by": names.get(r.closed_by_user_id),
        "created_at": iso(r.created_at),
        "closed_at": iso(r.closed_at),
        "method": r.executed_method,
        # doppia conferma: approva chi ha il permesso e non è il richiedente
        "can_approve": r.status == "requested" and has_permission(user, "approve_destruction")
                       and uid is not None and uid != r.requested_by_user_id,
        "can_cancel": r.status in ("requested", "approved")
                      and (uid == r.requested_by_user_id or has_permission(user, "approve_destruction")),
        "can_done": r.status == "approved" and has_permission(user, "delete_assets"),
        "can_verify": r.status == "approved" and bool(asset.storage_volume_id and asset.rel_path)
                      and has_permission(user, "delete_assets"),
    }


def _tech_from_json(tech_specs_json) -> Optional[dict]:
    """Adatta lo shape reale prodotto da app/services/tech_specs_extractor
    (ffprobe_extractor.py / pillow_extractor.py):
        {"tool", "extracted_at", "container": {...}|None,
         "video": {"width","height","framerate","codec","pixel_format",...}|None,
         "audio": [{"codec","channels","sample_rate",...}, ...], "errors": [...]}
    Niente campo HDR/color_transfer estratto oggi -> "hdr" resta sempre None."""
    if not isinstance(tech_specs_json, dict):
        return None
    video = tech_specs_json.get("video") or {}
    audio_list = tech_specs_json.get("audio") or []
    width = video.get("width")
    height = video.get("height")
    resolution = f"{width}x{height}" if width and height else None
    codec = video.get("codec") or (audio_list[0].get("codec") if audio_list else None)
    frame_rate = video.get("framerate")
    if resolution is None and codec is None and frame_rate is None and not audio_list:
        return None
    return {"resolution": resolution, "codec": codec, "hdr": None, "frame_rate": frame_rate}


def row_from_asset(a: Asset, *, project=None, client=None) -> dict:
    return {
        "nature": "digital", "id": a.id,
        "name": a.original_name or a.filename or f"asset-{a.id}",
        "asset_type": getattr(a.asset_type, "value", None) or (a.asset_type and str(a.asset_type)),
        "physical_kind": None,
        "project": {"id": project.id, "code": project.code, "title": project.title} if project else None,
        "client": {"id": client.id, "name": client.name} if client else None,
        "department": None,          # Task 4
        "delivery_status": None,     # Task 4
        "linked_to_delivery": False, # Task 4
        "section_label": None,       # Fase 1 redesign
        "broadcaster": None,         # Fase 1 redesign
        "proposed_state": getattr(a.proposed_state, "value", None),
        # v3.5.0-alpha.172.371 — dove vive il contenuto (online / solo su
        # archivio / eliminato) + numero di supporti che lo contengono oggi.
        "content_state": getattr(a.content_state, "value", None) or "online",
        "media_count": 0,
        "flags": {"internal_archive": bool(a.is_internal_archive),
                  "delivered_external": bool(a.is_delivered_external)},
        "storage": {"volume_id": a.storage_volume_id,
                    "volume_name": None,  # opzionale (join volume) — rinviabile
                    "path": a.rel_path or a.file_path},
        "checksum": a.checksum_xxhash,
        "size_bytes": a.file_size,
        "tech": _tech_from_json(a.tech_specs_json),
        "created_at": a.created_at.isoformat() if a.created_at else None,
    }


def _visible_project_filter(q, user, db):
    """Applica la visibilità TPN come dam.py: admin vede tutto; altrimenti
    progetti accessibili + coda interna (project_id NULL) solo propria."""
    # accessible_project_ids dà già tutti i progetti a chi ha access_all_projects;
    # la coda interna (project_id NULL) resta ad admin/manager e all'uploader.
    if sees_internal_queue(user):
        return q
    proj_ids = accessible_project_ids(user, db)
    filters = []
    if proj_ids:
        filters.append(Asset.project_id.in_(proj_ids))
    if user:
        filters.append((Asset.project_id.is_(None)) & (Asset.uploaded_by == user.id))
    return q.filter(or_(*filters)) if filters else q.filter(Asset.id < 0)


def _digital_query(db, user, f: dict):
    q = db.query(Asset).filter(
        Asset.tenant_id == current_tenant_id(),
        Asset.parent_asset_id.is_(None),
    )
    # proposte agent: default solo confirmed
    ps = f.get("proposed_state")
    if ps:
        q = q.filter(Asset.proposed_state == AssetProposedState(ps))
    else:
        q = q.filter(Asset.proposed_state == AssetProposedState.confirmed)
    # v3.5.0-alpha.172.371 — stato del contenuto. Default: gli eliminati
    # restano fuori (la scheda c'è, ma si vede solo chiedendola).
    cs = f.get("content_state")
    if cs in CONTENT_STATES:
        q = q.filter(Asset.content_state == AssetContentState(cs))
    elif cs != "all":
        q = q.filter(Asset.content_state != AssetContentState.deleted)
    # v3.5.0-alpha.172.373 — "Da fare": copia online da decidere dopo LTO,
    # eliminazioni in corso (richieste da approvare o da completare)
    todo = f.get("todo")
    if todo == "online":
        from app.services.online_copy import pending_asset_ids
        q = q.filter(Asset.id.in_(pending_asset_ids(current_tenant_id())),
                     Asset.content_state == AssetContentState.online)
    elif todo == "deletion":
        from app.models.models import DestructionRequest
        q = q.filter(Asset.id.in_(
            db.query(DestructionRequest.asset_id).filter(
                DestructionRequest.tenant_id == current_tenant_id(),
                DestructionRequest.status.in_(("requested", "approved")))))
    if f.get("project_id"):
        q = q.filter(Asset.project_id == int(f["project_id"]))
    if f.get("job_id"):
        q = q.filter(Asset.job_id == int(f["job_id"]))
    if f.get("asset_type"):
        q = q.filter(Asset.asset_type == f["asset_type"])
    if f.get("internal_archive") in ("1", "true", True):
        q = q.filter(Asset.is_internal_archive.is_(True))
    if f.get("delivered_external") in ("1", "true", True):
        q = q.filter(Asset.is_delivered_external.is_(True))
    if f.get("checksum"):
        q = q.filter(Asset.checksum_xxhash.like(f["checksum"] + "%"))
    if f.get("q"):
        like = f"%{f['q']}%"
        q = q.filter(or_(Asset.original_name.like(like), Asset.filename.like(like),
                         Asset.rel_path.like(like), Asset.file_path.like(like)))
    # Tech-specs: shape reale nidificato (video/audio) — vedi _tech_from_json.
    if f.get("tech_codec"):
        q = q.filter(func.json_extract(Asset.tech_specs_json, "$.video.codec") == f["tech_codec"])
    if f.get("tech_frame_rate"):
        q = q.filter(func.json_extract(Asset.tech_specs_json, "$.video.framerate") == f["tech_frame_rate"])
    if f.get("tech_hdr"):
        q = q.filter(func.json_extract(Asset.tech_specs_json, "$.video.color_transfer") == f["tech_hdr"])
    if f.get("tech_resolution"):
        w, _, h = str(f["tech_resolution"]).partition("x")
        if w.isdigit() and h.isdigit():
            q = q.filter(
                func.json_extract(Asset.tech_specs_json, "$.video.width") == int(w),
                func.json_extract(Asset.tech_specs_json, "$.video.height") == int(h),
            )
    q = _visible_project_filter(q, user, db)
    return q


def _delivery_info(db, *, asset_id=None, physical_asset_id=None):
    """Interroga il pivot DeliverableAsset → JobDeliverable per capire se
    l'asset è linkato a una consegna, qual è lo stato (o "multi" se
    divergono), a quale reparto appartiene (via PriceItem.department_id),
    e — Fase 1 redesign — quale section_label/broadcaster ha la consegna
    (best-effort: se più link divergono, si prende il primo trovato, stesso
    criterio già usato per department).
    Ritorna (linked: bool, status: str|None, department: dict|None,
             section_label: str|None, broadcaster: str|None)."""
    col = (DeliverableAsset.asset_id == asset_id) if asset_id \
        else (DeliverableAsset.physical_asset_id == physical_asset_id)
    links = db.query(DeliverableAsset).filter(col).all()
    if not links:
        return False, None, None, None, None
    statuses, dept, section_label, broadcaster = set(), None, None, None
    for ln in links:
        jd = db.get(JobDeliverable, ln.job_deliverable_id)
        if not jd:
            continue
        statuses.add(getattr(jd.status, "value", None) or (jd.status and str(jd.status)))
        if dept is None and jd.price_item_id:
            pi = db.get(PriceItem, jd.price_item_id)
            if pi and getattr(pi, "department_id", None):
                d = db.get(Department, pi.department_id)
                if d:
                    dept = {"id": d.id, "name": d.name}
        if section_label is None and jd.section_label:
            section_label = jd.section_label
        if broadcaster is None and jd.delivery_template_id:
            tmpl = db.get(DeliveryTemplate, jd.delivery_template_id)
            if tmpl and tmpl.broadcaster:
                broadcaster = tmpl.broadcaster
    statuses.discard(None)
    status = next(iter(statuses)) if len(statuses) == 1 else ("multi" if statuses else None)
    return True, status, dept, section_label, broadcaster


def row_from_physical(pa: PhysicalAsset, *, project=None, client=None) -> dict:
    return {
        "nature": "physical", "id": pa.id,
        "name": pa.label or pa.serial_number or f"physical-{pa.id}",
        "asset_type": None,
        "physical_kind": getattr(pa.kind, "value", None) or (pa.kind and str(pa.kind)),
        "project": {"id": project.id, "code": project.code, "title": project.title} if project else None,
        "client": {"id": client.id, "name": client.name} if client else None,
        "department": None,          # Task 4
        "delivery_status": None,     # Task 4
        "linked_to_delivery": False, # Task 4
        "section_label": None,       # Fase 1 redesign
        "broadcaster": None,         # Fase 1 redesign
        "proposed_state": None,
        "flags": {"internal_archive": bool(pa.is_internal_archive),
                  "delivered_external": bool(pa.is_delivered_external)},
        "storage": {"volume_id": None, "volume_name": None, "path": pa.location},
        "checksum": pa.checksum_xxhash or pa.checksum_md5,
        "size_bytes": int(pa.capacity_gb * (1024 ** 3)) if pa.capacity_gb else None,
        "tech": None,
        "created_at": pa.created_at.isoformat() if pa.created_at else None,
    }


def _physical_query(db, user, f: dict):
    q = db.query(PhysicalAsset).filter(
        PhysicalAsset.tenant_id == current_tenant_id(),
        PhysicalAsset.deleted_at.is_(None),
    )
    if f.get("project_id"):
        q = q.filter(PhysicalAsset.project_id == int(f["project_id"]))
    if f.get("job_id"):
        q = q.filter(PhysicalAsset.job_id == int(f["job_id"]))
    if f.get("physical_kind"):
        q = q.filter(PhysicalAsset.kind == f["physical_kind"])
    if f.get("internal_archive") in ("1", "true", True):
        q = q.filter(PhysicalAsset.is_internal_archive.is_(True))
    if f.get("delivered_external") in ("1", "true", True):
        q = q.filter(PhysicalAsset.is_delivered_external.is_(True))
    if f.get("checksum"):
        q = q.filter(or_(PhysicalAsset.checksum_xxhash.like(f["checksum"] + "%"),
                         PhysicalAsset.checksum_md5.like(f["checksum"] + "%")))
    if f.get("q"):
        like = f"%{f['q']}%"
        q = q.filter(or_(PhysicalAsset.label.like(like),
                         PhysicalAsset.serial_number.like(like),
                         PhysicalAsset.location.like(like)))
    # visibilità TPN: chi vede tutti i progetti tutto; altrimenti solo progetti accessibili.
    if not sees_all_projects(user):
        proj_ids = accessible_project_ids(user, db)
        q = (q.filter(PhysicalAsset.project_id.in_(proj_ids))
             if proj_ids else q.filter(PhysicalAsset.id < 0))
    return q


def _group_key_label(r: dict, group_by: str):
    if group_by == "project":
        return (r["project"]["id"], r["project"]["code"] or r["project"]["title"]) if r["project"] else (None, "—")
    if group_by == "client":
        return (r["client"]["id"], r["client"]["name"]) if r["client"] else (None, "—")
    if group_by == "section_label":
        v = r.get("section_label")
        return (v, v) if v else (None, "—")
    if group_by == "broadcaster":
        v = r.get("broadcaster")
        return (v, v) if v else (None, "—")
    return (None, "—")


def list_assets(db: Session, user, filters: dict, *, offset: int = 0, limit: int = 50,
                group_by: Optional[str] = None) -> dict:
    """Fonde asset digitali (Asset) e fisici (PhysicalAsset) in un unico elenco
    ordinato per created_at DESC. Paginazione best-effort cross-natura: si
    materializzano fino a offset+limit righe per natura, poi si fonde e si
    taglia la finestra. `total` = conteggio combinato reale delle due nature.

    `group_by` (Fase 2 redesign): se valorizzato ("project"|"client"|
    "section_label"|"broadcaster"), forza la materializzazione completa del
    filtro (come i filtri derivati) e ritorna anche `groups`: conteggio +
    size totale per gruppo calcolati sull'INTERO risultato filtrato, non
    sulla sola pagina caricata. Le righe della pagina restano ordinate in
    modo che righe dello stesso gruppo siano contigue."""
    f = filters or {}
    limit = max(1, min(200, int(limit)))
    nature = f.get("nature")
    total = 0
    built: list[tuple] = []

    # Un filtro esclusivo di una natura restringe l'elenco a quella natura,
    # anche senza `nature` esplicito (es. asset_type è solo digitale).
    digital_only = any(f.get(k) for k in _DIGITAL_ONLY_FILTERS)
    physical_only = any(f.get(k) for k in _PHYSICAL_ONLY_FILTERS)
    want_digital = nature in (None, "", "digital") and not physical_only
    want_physical = nature in (None, "", "physical") and not digital_only

    # Filtri derivati (calcolati sulla riga, non SQL): quando presenti si
    # materializza senza il taglio offset+limit per non perdere righe valide.
    derived = any(f.get(k) for k in ("linked_to_delivery", "delivery_status", "department_id",
                                      "section_label", "broadcaster"))
    group_by = group_by if group_by in ("project", "client", "section_label", "broadcaster") else None
    fetch = None if (derived or group_by) else (offset + limit)

    if want_digital:
        dq = _digital_query(db, user, f)
        total += dq.count()
        aq = dq.order_by(Asset.created_at.desc())
        if fetch is not None:
            aq = aq.limit(fetch)
        for a in aq.all():
            project = db.get(Project, a.project_id) if a.project_id else None
            client = db.get(Client, project.client_id) if (project and project.client_id) else None
            row = row_from_asset(a, project=project, client=client)
            (row["linked_to_delivery"], row["delivery_status"], row["department"],
             row["section_label"], row["broadcaster"]) = _delivery_info(db, asset_id=a.id)
            built.append((a.created_at, row))

    if want_physical:
        pq = _physical_query(db, user, f)
        total += pq.count()
        pqq = pq.order_by(PhysicalAsset.created_at.desc())
        if fetch is not None:
            pqq = pqq.limit(fetch)
        for pa in pqq.all():
            project = db.get(Project, pa.project_id) if pa.project_id else None
            client = db.get(Client, project.client_id) if (project and project.client_id) else None
            row = row_from_physical(pa, project=project, client=client)
            (row["linked_to_delivery"], row["delivery_status"], row["department"],
             row["section_label"], row["broadcaster"]) = _delivery_info(db, physical_asset_id=pa.id)
            built.append((pa.created_at, row))

    if derived:
        def _keep(r):
            ld = f.get("linked_to_delivery")
            if ld == "yes" and not r["linked_to_delivery"]:
                return False
            if ld == "no" and r["linked_to_delivery"]:
                return False
            if f.get("delivery_status") and r["delivery_status"] != f["delivery_status"]:
                return False
            if f.get("department_id") and (
                    not r["department"] or r["department"]["id"] != int(f["department_id"])):
                return False
            if f.get("section_label") and r.get("section_label") != f["section_label"]:
                return False
            if f.get("broadcaster") and r.get("broadcaster") != f["broadcaster"]:
                return False
            return True
        built = [(ts, r) for ts, r in built if _keep(r)]

    groups = None
    if group_by:
        groups_map: dict = {}
        for _, r in built:
            key, label = _group_key_label(r, group_by)
            g = groups_map.setdefault(key, {"key": key, "label": label, "count": 0, "size_bytes_total": 0})
            g["count"] += 1
            g["size_bytes_total"] += r["size_bytes"] or 0
        groups = sorted(groups_map.values(), key=lambda g: (g["label"] or "").lower())
        # Righe contigue per gruppo: raggruppa nell'ordine di `groups`
        # (alfabetico per label), e dentro ogni chunk ordina per created_at DESC
        # come nella vista non raggruppata.
        grouped_chunks: dict = {}
        for ts, r in built:
            grouped_chunks.setdefault(_group_key_label(r, group_by)[1], []).append((ts, r))
        built = []
        for g in groups:
            chunk = grouped_chunks.get(g["label"], [])
            chunk.sort(key=lambda t: (t[0] or datetime.min), reverse=True)
            built.extend(chunk)
    else:
        built.sort(key=lambda t: (t[0] or datetime.min), reverse=True)

    page = [r for _, r in built[offset:offset + limit]]
    counts = media_counts(db, [r["id"] for r in page if r["nature"] == "digital"])
    for r in page:
        if r["nature"] == "digital":
            r["media_count"] = counts.get(r["id"], 0)
    next_offset = offset + limit if (offset + limit) < len(built) else None
    return {"rows": page, "total": total, "next_offset": next_offset, "groups": groups}


# ── Task 5 — opzioni filtri + dettaglio ────────────────────────────────────

def filter_options(db: Session, user) -> dict:
    """Valori distinti reali per popolare i dropdown dei filtri. Scoped al
    tenant + visibilità TPN (progetti/clienti/job accessibili)."""
    tid = current_tenant_id()
    admin = sees_all_projects(user)
    if admin:
        projects = db.query(Project).filter(Project.tenant_id == tid).all()
    else:
        ids = accessible_project_ids(user, db)
        projects = (db.query(Project).filter(Project.tenant_id == tid, Project.id.in_(ids)).all()
                    if ids else [])
    proj_out = sorted(
        [{"id": p.id, "code": p.code, "title": p.title} for p in projects],
        key=lambda x: (x["code"] or "").lower())

    if admin:
        clients = db.query(Client).filter(Client.tenant_id == tid).all()
    else:
        cids = {p.client_id for p in projects if p.client_id}
        clients = (db.query(Client).filter(Client.tenant_id == tid, Client.id.in_(cids)).all()
                   if cids else [])
    cli_out = sorted([{"id": c.id, "name": c.name} for c in clients],
                     key=lambda x: (x["name"] or "").lower())

    jq = db.query(Job).filter(Job.tenant_id == tid)
    if not admin:
        pids = [p["id"] for p in proj_out]
        jq = jq.filter(Job.project_id.in_(pids)) if pids else jq.filter(Job.id < 0)
    jobs_out = sorted([{"id": j.id, "code": j.code, "title": j.title} for j in jq.all()],
                      key=lambda x: (x["code"] or "").lower())

    depts = db.query(Department).filter(Department.tenant_id == tid).all()
    dept_out = sorted([{"id": d.id, "name": d.name} for d in depts],
                      key=lambda x: (x["name"] or "").lower())

    tech_rows = db.query(
        func.json_extract(Asset.tech_specs_json, "$.video.width"),
        func.json_extract(Asset.tech_specs_json, "$.video.height"),
        func.json_extract(Asset.tech_specs_json, "$.video.codec"),
        func.json_extract(Asset.tech_specs_json, "$.video.framerate"),
        func.json_extract(Asset.tech_specs_json, "$.video.color_transfer"),
    ).filter(Asset.tenant_id == tid, Asset.tech_specs_json.isnot(None)).all()
    resolutions, codecs, frame_rates, hdrs = set(), set(), set(), set()
    for w, h, codec, fr, hdr in tech_rows:
        if w and h:
            resolutions.add(f"{w}x{h}")
        if codec:
            codecs.add(codec)
        if fr:
            frame_rates.add(str(fr))
        if hdr:
            hdrs.add(hdr)

    sl_rows = (db.query(JobDeliverable.section_label)
               .filter(JobDeliverable.tenant_id == tid,
                       JobDeliverable.section_label.isnot(None),
                       JobDeliverable.deleted_at.is_(None))
               .distinct().all())
    section_labels = sorted({r[0] for r in sl_rows if r[0]})

    bc_rows = (db.query(DeliveryTemplate.broadcaster)
               .join(JobDeliverable, JobDeliverable.delivery_template_id == DeliveryTemplate.id)
               .filter(JobDeliverable.tenant_id == tid,
                       DeliveryTemplate.broadcaster.isnot(None),
                       JobDeliverable.deleted_at.is_(None))
               .distinct().all())
    broadcasters = sorted({r[0] for r in bc_rows if r[0]})

    return {
        "projects": proj_out, "clients": cli_out, "jobs": jobs_out, "departments": dept_out,
        "asset_types": [e.value for e in AssetType],
        "physical_kinds": [e.value for e in PhysicalAssetKind],
        "delivery_statuses": [e.value for e in DeliverableStatus],
        "tech": {"resolution": sorted(resolutions), "codec": sorted(codecs),
                 "hdr": sorted(hdrs), "frame_rate": sorted(frame_rates)},
        "section_labels": section_labels,
        "broadcasters": broadcasters,
    }


def _deliverables_list(db, *, asset_id=None, physical_asset_id=None) -> list:
    col = (DeliverableAsset.asset_id == asset_id) if asset_id \
        else (DeliverableAsset.physical_asset_id == physical_asset_id)
    out = []
    for ln in db.query(DeliverableAsset).filter(col).all():
        jd = db.get(JobDeliverable, ln.job_deliverable_id)
        if not jd:
            continue
        broadcaster = None
        if jd.delivery_template_id:
            tmpl = db.get(DeliveryTemplate, jd.delivery_template_id)
            broadcaster = tmpl.broadcaster if tmpl else None
        out.append({"id": jd.id, "job": jd.name,
                    "status": getattr(jd.status, "value", None) or str(jd.status),
                    "source": ln.source,
                    "superseded": ln.superseded_at is not None,
                    "section_label": jd.section_label,
                    "broadcaster": broadcaster})
    return out


def _digital_accessible(a: Asset, user, db) -> bool:
    if a.project_id is None:
        return sees_internal_queue(user) or (bool(user) and a.uploaded_by == user.id)
    if sees_all_projects(user):
        return True
    return a.project_id in accessible_project_ids(user, db)


def _physical_accessible(pa: PhysicalAsset, user, db) -> bool:
    if sees_all_projects(user):
        return True
    return bool(pa.project_id) and pa.project_id in accessible_project_ids(user, db)


def asset_detail(db: Session, user, nature: str, asset_id: int) -> Optional[dict]:
    """Riga unificata + campi estesi (tech_specs_json completo, deliverables,
    memberships, history). None se inesistente o non accessibile."""
    tid = current_tenant_id()
    if nature == "digital":
        a = db.query(Asset).filter(Asset.id == asset_id, Asset.tenant_id == tid).first()
        if not a or not _digital_accessible(a, user, db):
            return None
        project = db.get(Project, a.project_id) if a.project_id else None
        client = db.get(Client, project.client_id) if (project and project.client_id) else None
        row = row_from_asset(a, project=project, client=client)
        (row["linked_to_delivery"], row["delivery_status"], row["department"],
         row["section_label"], row["broadcaster"]) = _delivery_info(db, asset_id=a.id)
        row["tech_specs_json"] = a.tech_specs_json
        row["media_count"] = media_counts(db, [a.id]).get(a.id, 0)
        # Scaricabile solo se Claqo ha il file (caricato qui), non i file
        # registrati sullo storage via agente (rel_path su un volume).
        row["downloadable"] = bool(a.file_path) and not a.storage_volume_id \
            and row["content_state"] == "online"
        row["deliverables"] = _deliverables_list(db, asset_id=a.id)
        # α.364 — scheda leggibile: tutti i progetti, descrizione, percorso completo
        from app.services.watchfolders import asset_project_ids
        pids = asset_project_ids(db, [a.id]).get(a.id) or []
        if a.project_id:
            pids = [a.project_id] + [p for p in pids if p != a.project_id]
        if not sees_all_projects(user):
            ok = accessible_project_ids(user, db)
            pids = [p for p in pids if p in ok]
        projs = {p.id: p for p in db.query(Project).filter(Project.id.in_(pids)).all()} if pids else {}
        row["projects"] = [{"id": p.id, "code": p.code, "title": p.title}
                           for p in (projs.get(i) for i in pids) if p]
        row["description"] = a.description or ""
        row["file_path"] = a.file_path or ""
        row["rel_path"] = a.rel_path or ""
        row["mime_type"] = a.mime_type or ""
        row["registered_via"] = getattr(a, "registered_via", None) or ""
        if a.storage_volume_id:
            from app.models.models import StorageVolume
            v = db.get(StorageVolume, a.storage_volume_id)
            row["storage"]["volume_name"] = v.name if v else None
        row["supports"] = asset_supports(db, a.id)
        # α.373 — ciclo di vita: proposta copia online dopo LTO, eliminazione
        from app.services import online_copy
        row["online_proposal"] = online_copy.proposal(db, a)
        row["online_decision"] = online_copy.last_decision(db, a)
        row["removal"] = removal_info(db, a, user)
        # α.374 — chi può eliminare lo decide il ruolo; scheda eliminata a scadenza
        from app.services.rbac import has_permission
        from app.services.deleted_retention import purge_on
        row["can_delete"] = has_permission(user, "delete_assets")
        po = purge_on(db, a)
        row["purge_on"] = po.isoformat() + "Z" if po else None
        row["history"] = []       # audit log asset: fase successiva
        return row
    if nature == "physical":
        pa = db.query(PhysicalAsset).filter(
            PhysicalAsset.id == asset_id, PhysicalAsset.tenant_id == tid,
            PhysicalAsset.deleted_at.is_(None)).first()
        if not pa or not _physical_accessible(pa, user, db):
            return None
        project = db.get(Project, pa.project_id) if pa.project_id else None
        client = db.get(Client, project.client_id) if (project and project.client_id) else None
        row = row_from_physical(pa, project=project, client=client)
        (row["linked_to_delivery"], row["delivery_status"], row["department"],
         row["section_label"], row["broadcaster"]) = _delivery_info(db, physical_asset_id=pa.id)
        row["tech_specs_json"] = None
        row["deliverables"] = _deliverables_list(db, physical_asset_id=pa.id)
        row["projects"] = [row["project"]] if row.get("project") else []
        row["description"] = getattr(pa, "description", None) or ""
        row["sheet_url"] = f"/physical-assets/{pa.id}"
        row["memberships"] = []
        row["history"] = []
        return row
    return None
