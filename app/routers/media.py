"""Router Media Library (Fase A) — browser unificato read-only asset
digitali (Asset) + fisici (PhysicalAsset). Nessuna azione mutante: le
associazioni/azioni bulk arrivano nelle fasi B/C/D.

Gate RBAC: manage_assets (retrocompat edit_planning_all) via media_gate.
Tenant-scope + visibilità TPN sono applicati dentro media_library."""
import json
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Request, Form
from fastapi.responses import HTMLResponse, PlainTextResponse, Response
from sqlalchemy.orm import Session

from app.database import get_db
from app.services.media_gate import requires_manage_assets, user_can_media
from app.services.rbac import current_user_optional, has_permission
from app.services import media_library
from app.services import media_actions
from app.services import media_ingest
from app.services import extra_billing

router = APIRouter(prefix="/media", tags=["media"])
_Gate = Depends(requires_manage_assets())


def _require_login(request: Request):
    """v3.5.0-alpha.172.371 — la pagina Media sostituisce anche l'Asset
    Library (/dam), aperta a tutti gli utenti collegati: si vedono i file
    dei progetti accessibili (stesse regole TPN del DAM, applicate in
    media_library). Le azioni che modificano restano dietro _Gate."""
    user = current_user_optional(request)
    if not user:
        raise HTTPException(401, "Accesso richiesto")
    return user


_View = Depends(_require_login)


def _digital_only(filters: dict, user) -> dict:
    """I supporti fisici stanno in Archivio: Media elenca solo file.
    Le proposte dell'agente (proposed_state != confirmed) sono lavoro di chi
    gestisce i media: senza manage_assets il filtro viene tolto e il servizio
    torna al default (solo confermati)."""
    f = {k: v for k, v in filters.items() if k != "physical_kind"}
    if not user_can_media(user):
        f.pop("proposed_state", None)
    f["nature"] = "digital"
    return f


def _visible_items(db, user, items: list) -> list:
    """Solo file digitali; senza manage_assets solo quelli confermati."""
    out = [it for it in items if isinstance(it, dict) and it.get("nature") == "digital"]
    if user_can_media(user) or not out:
        return out
    from app.models.models import Asset, AssetProposedState
    ids = []
    for it in out:
        try:
            ids.append(int(it.get("id")))
        except (TypeError, ValueError):
            continue
    ok = {i for (i,) in db.query(Asset.id).filter(
        Asset.id.in_(ids), Asset.proposed_state == AssetProposedState.confirmed).all()} if ids else set()
    return [it for it in out if str(it.get("id")).isdigit() and int(it["id"]) in ok]

# Chiavi filtro accettate dalla API assets (whitelist: ignora il resto).
_FILTER_KEYS = ("nature", "project_id", "client_id", "job_id", "department_id",
                "asset_type", "physical_kind", "delivery_status", "proposed_state",
                "internal_archive", "delivered_external", "linked_to_delivery",
                "volume_id", "q", "checksum",
                "tech_resolution", "tech_codec", "tech_hdr", "tech_frame_rate",
                "section_label", "broadcaster", "content_state", "todo")


@router.get("", response_class=HTMLResponse)
@router.get("/", response_class=HTMLResponse)
async def media_page(request: Request, user=_View):
    from app.main import templates
    return templates.TemplateResponse(
        "pages/media_library.html",
        {"request": request, "active_page": "media",
         "can_manage": user_can_media(user),
         "can_upload": has_permission(user, "edit_planning_all")},
    )


@router.get("/api/assets")
async def media_assets(request: Request, user=_View, db: Session = Depends(get_db),
                       offset: int = 0, limit: int = 50, group_by: str = None):
    filters = _digital_only(
        {k: v for k, v in request.query_params.items() if k in _FILTER_KEYS and v}, user)
    return media_library.list_assets(db, user, filters, offset=offset, limit=limit, group_by=group_by)


@router.get("/api/filters")
async def media_filters(user=_View, db: Session = Depends(get_db)):
    return media_library.filter_options(db, user)


@router.get("/api/asset/{nature}/{asset_id}")
async def media_asset_detail(nature: str, asset_id: int, user=_View,
                             db: Session = Depends(get_db)):
    if nature != "digital":
        raise HTTPException(404, "natura non valida")
    d = media_library.asset_detail(db, user, nature, asset_id)
    if d is None or (not user_can_media(user)
                     and d.get("proposed_state") not in (None, "confirmed")):
        raise HTTPException(404, "Asset non trovato o non accessibile")
    return d


def _parse_items(raw: str):
    try:
        data = json.loads(raw or "[]")
    except (ValueError, TypeError):
        raise HTTPException(400, "items malformato (atteso JSON)")
    if not isinstance(data, list):
        raise HTTPException(400, "items deve essere una lista")
    return data


def _bool_or_none(v):
    if v in (None, ""):
        return None
    return v in ("1", "true", "True", "on", True)


@router.post("/api/associate")
async def media_associate(user=_Gate, db: Session = Depends(get_db),
                          deliverable_id: int = Form(...), items: str = Form(...),
                          reason: str = Form(None)):
    parsed = _parse_items(items)
    try:
        out = media_actions.associate(db, user, deliverable_id=deliverable_id,
                                      items=parsed, reason=reason or None)
        db.commit()
    except media_actions.MediaActionError as e:
        db.rollback()
        raise HTTPException(404, str(e))
    except Exception:
        db.rollback()
        raise
    return out


@router.post("/api/flags")
async def media_flags(user=_Gate, db: Session = Depends(get_db),
                      items: str = Form(...), internal_archive: str = Form(None),
                      delivered_external: str = Form(None)):
    parsed = _parse_items(items)
    try:
        out = media_actions.set_flags(db, user, parsed,
                                      internal_archive=_bool_or_none(internal_archive),
                                      delivered_external=_bool_or_none(delivered_external))
        db.commit()
    except Exception:
        db.rollback()
        raise
    return out


@router.post("/api/unlink")
async def media_unlink(user=_Gate, db: Session = Depends(get_db),
                       deliverable_id: int = Form(...), items: str = Form(...)):
    parsed = _parse_items(items)
    try:
        out = media_actions.unlink(db, user, deliverable_id=deliverable_id, items=parsed)
        db.commit()
    except media_actions.MediaActionError as e:
        db.rollback()
        raise HTTPException(404, str(e))
    except Exception:
        db.rollback()
        raise
    return out


@router.get("/api/export")
async def media_export(request: Request, user=_View, db: Session = Depends(get_db),
                       items: str = None):
    if items:
        parsed = _visible_items(db, user, _parse_items(items))
        csv_text = media_actions.export_manifest_csv(db, user, items=parsed)
    else:
        filters = _digital_only(
            {k: v for k, v in request.query_params.items() if k in _FILTER_KEYS and v}, user)
        csv_text = media_actions.export_manifest_csv(db, user, filters=filters)
    return PlainTextResponse(csv_text, media_type="text/csv",
                             headers={"Content-Disposition": "attachment; filename=media_export.csv"})


@router.get("/api/deliverables")
async def media_deliverables(user=_Gate, db: Session = Depends(get_db),
                             project_id: int = None, job_id: int = None, q: str = None):
    from app.models.models import JobDeliverable, Job, Project
    from app.context import current_tenant_id
    query = db.query(JobDeliverable).filter(
        JobDeliverable.tenant_id == current_tenant_id(),
        JobDeliverable.deleted_at.is_(None))
    if job_id:
        query = query.filter(JobDeliverable.job_id == job_id)
    if q:
        query = query.filter(JobDeliverable.name.like(f"%{q}%"))
    out = []
    for jd in query.order_by(JobDeliverable.id.desc()).limit(200).all():
        job = db.get(Job, jd.job_id) if jd.job_id else None
        if project_id and (not job or job.project_id != project_id):
            continue
        proj = db.get(Project, job.project_id) if (job and job.project_id) else None
        out.append({"id": jd.id, "name": jd.name,
                    "job": {"id": job.id, "code": job.code} if job else None,
                    "project": {"id": proj.id, "code": proj.code} if proj else None,
                    "status": getattr(jd.status, "value", None) or str(jd.status)})
    return out


@router.get("/api/browse")
async def media_browse(path: str = "", user=_Gate, db: Session = Depends(get_db)):
    try:
        return media_ingest.browse(db, user, path)
    except media_ingest.PathNotAllowedError as e:
        raise HTTPException(403, str(e))
    except media_ingest.PathNotFoundError as e:
        raise HTTPException(400, str(e))


@router.post("/api/ingest")
async def media_ingest_endpoint(
    user=_Gate, db: Session = Depends(get_db),
    deliverable_id: Optional[int] = Form(None), files: str = Form(...),
    compute_checksum: bool = Form(False), project_ids: str = Form(""),
):
    parsed = _parse_items(files)
    projects = _projects_for(db, user, project_ids)
    try:
        out = media_ingest.ingest(db, user, deliverable_id=deliverable_id,
                                  files=parsed, compute_checksum=compute_checksum,
                                  projects=projects)
        db.commit()
    except media_ingest.MediaIngestError as e:
        db.rollback()
        raise HTTPException(404, str(e))
    except media_ingest.PathNotAllowedError as e:
        db.rollback()
        raise HTTPException(403, str(e))
    except media_ingest.PathNotFoundError as e:
        db.rollback()
        raise HTTPException(400, str(e))
    except Exception:
        db.rollback()
        raise
    return out


# ── Fase 4b — nuova consegna + proposta extra ────────────────────────


@router.post("/api/deliverables")
async def media_create_deliverable(
    user=_Gate, db: Session = Depends(get_db),
    job_id: int = Form(...), name: str = Form(...), nature: str = Form("digital"),
    files: str = Form(...), compute_checksum: bool = Form(False),
    project_ids: str = Form(""),
):
    parsed = _parse_items(files)
    projects = _projects_for(db, user, project_ids)
    try:
        out = media_ingest.create_deliverable_and_ingest(
            db, user, job_id=job_id, name=name, nature=nature,
            files=parsed, compute_checksum=compute_checksum, projects=projects,
        )
        db.commit()
    except media_ingest.MediaIngestError as e:
        db.rollback()
        raise HTTPException(404, str(e))
    except media_ingest.PathNotAllowedError as e:
        db.rollback()
        raise HTTPException(403, str(e))
    except media_ingest.PathNotFoundError as e:
        db.rollback()
        raise HTTPException(400, str(e))
    except Exception:
        db.rollback()
        raise
    return out


def _serialize_proposal(p) -> dict:
    return {
        "id": p.id, "status": getattr(p.status, "value", None) or str(p.status),
        "job_id": p.job_id, "job_deliverable_id": p.job_deliverable_id,
        "note": p.note, "suggested_price_item_id": p.suggested_price_item_id,
    }


@router.post("/api/extra-proposals")
async def media_create_extra_proposal(
    user=_Gate, db: Session = Depends(get_db),
    job_id: int = Form(...), job_deliverable_id: int = Form(None),
    note: str = Form(None), suggested_price_item_id: int = Form(None),
):
    try:
        p = extra_billing.create_proposal(
            db, user, job_id=job_id, job_deliverable_id=job_deliverable_id,
            note=note, suggested_price_item_id=suggested_price_item_id,
        )
        db.commit()
    except extra_billing.ExtraBillingError as e:
        db.rollback()
        raise HTTPException(400, str(e))
    return _serialize_proposal(p)


# ── α.364 — progetti multipli, descrizione, report tipo YoYotta ──────

def _projects_for(db, user, raw: str):
    """Progetti del tenant tra gli id dati, solo se l'utente vi ha accesso (TPN)."""
    from app.context import current_tenant_id
    from app.services.watchfolders import parse_ids, tenant_projects
    from app.services.project_access import user_can_access_project
    from app.services.rbac import is_admin
    try:
        ids = parse_ids(raw)
    except ValueError as e:
        raise HTTPException(400, f"project_ids non valido: {e}")
    projects = tenant_projects(db, current_tenant_id(), ids)
    if len(projects) != len(set(ids)):
        raise HTTPException(404, "Progetto non trovato")
    for p in projects:
        if not is_admin(user) and not user_can_access_project(user, p.id, db):
            raise HTTPException(403, "Non hai accesso al progetto (TPN)")
    return projects


def _digital_for_edit(db, user, asset_id: int):
    from app.context import current_tenant_id
    from app.models.models import Asset
    a = db.query(Asset).filter(Asset.id == asset_id, Asset.tenant_id == current_tenant_id()).first()
    if a is None or not media_library._digital_accessible(a, user, db):
        raise HTTPException(404, "Asset non trovato o non accessibile")
    return a


@router.post("/api/asset/digital/{asset_id}/projects")
async def media_set_projects(asset_id: int, user=_Gate, db: Session = Depends(get_db),
                             project_ids: str = Form("")):
    """Sostituisce i progetti dell'asset; il primo diventa il principale."""
    from app.services.watchfolders import set_asset_projects
    from app.models.models import Project
    from app.services.project_access import accessible_project_ids
    from app.services.rbac import is_admin
    from app.services.watchfolders import asset_project_ids
    a = _digital_for_edit(db, user, asset_id)
    projects = _projects_for(db, user, project_ids)
    visible = [{"id": p.id, "code": p.code, "title": p.title} for p in projects]
    if not is_admin(user):
        # i collegamenti a progetti che l'utente non vede (TPN) non si toccano
        ok = accessible_project_ids(user, db)
        current = set(asset_project_ids(db, [a.id]).get(a.id) or [])
        if a.project_id:
            current.add(a.project_id)
        hidden = sorted(pid for pid in current if pid not in ok)
        if hidden:
            # il principale resta sempre uno dei progetti scelti (visibili);
            # senza progetti visibili l'asset finirebbe su uno nascosto
            if not projects:
                raise HTTPException(400, "L'asset è collegato anche a progetti che non vedi: lascia almeno un progetto")
            projects = projects + db.query(Project).filter(Project.id.in_(hidden)).order_by(Project.id).all()
    set_asset_projects(db, a, projects, replace=True)
    db.commit()
    return {"ok": True, "projects": visible}


@router.post("/api/asset/digital/{asset_id}/description")
async def media_set_description(asset_id: int, user=_Gate, db: Session = Depends(get_db),
                                description: str = Form("")):
    a = _digital_for_edit(db, user, asset_id)
    a.description = (description or "").strip()[:4000] or None
    db.commit()
    return {"ok": True}


# ── α.373 — copia online dopo LTO ed eliminazione (la scheda resta) ──

@router.post("/api/asset/digital/{asset_id}/online-copy")
async def media_online_copy(asset_id: int, user=_Gate, db: Session = Depends(get_db),
                            decision: str = Form(...)):
    """remove = registra che la copia online va tolta (solo in archivio);
    keep = la copia online resta. Claqo non cancella file."""
    from app.services import online_copy
    if decision not in ("remove", "keep"):
        raise HTTPException(400, "decision: remove o keep")
    a = _digital_for_edit(db, user, asset_id)
    try:
        online_copy.decide(db, a, remove=decision == "remove", user_id=getattr(user, "id", None))
    except ValueError as e:
        raise HTTPException(400, str(e))
    db.commit()
    return {"ok": True, "content_state": a.content_state.value}


def _require_delete_perm(user, *perms):
    """α.374 — l'eliminazione si decide per ruolo (Ruoli e permessi), non
    serve gestire i media: delete_assets chiede/segna fatta,
    approve_destruction approva."""
    if not any(has_permission(user, p) for p in perms):
        raise HTTPException(403, "Il tuo ruolo non può eliminare file")


@router.post("/api/asset/digital/{asset_id}/deletion")
async def media_request_deletion(asset_id: int, user=_View, db: Session = Depends(get_db),
                                 reason: str = Form("")):
    """Richiesta di eliminazione con motivo (doppia conferma, F6)."""
    from app.services.destruction import request_destruction
    from app.models.models import AssetContentState
    _require_delete_perm(user, "delete_assets")
    a = _digital_for_edit(db, user, asset_id)
    if a.content_state == AssetContentState.deleted:
        raise HTTPException(400, "Il file risulta già eliminato")
    try:
        req = request_destruction(db, asset=a, reason=reason, user_id=getattr(user, "id", None),
                                  tenant_id=a.tenant_id)
    except ValueError as e:
        raise HTTPException(400, str(e))
    db.commit()
    return {"ok": True, "id": req.id}


@router.post("/api/deletion/{rid}/{action}")
async def media_deletion_action(rid: int, action: str, user=_View, db: Session = Depends(get_db),
                                reason: str = Form("")):
    """approve (permesso approve_destruction, persona diversa dal richiedente),
    reject, done (cancellato a mano dallo storage), verify (lo controlla
    l'agente), cancel (richiedente o approvatore)."""
    from app.context import current_tenant_id
    from app.models.models import DestructionRequest
    from app.services import destruction
    req = db.get(DestructionRequest, rid)
    if req is None or req.tenant_id != current_tenant_id():
        raise HTTPException(404, "Richiesta non trovata")
    _require_delete_perm(user, "delete_assets", "approve_destruction")
    _digital_for_edit(db, user, req.asset_id)   # stesso accesso TPN della scheda
    uid = getattr(user, "id", None)
    try:
        if action in ("done", "verify") and not has_permission(user, "delete_assets"):
            raise HTTPException(403, "Il tuo ruolo non può segnare eliminazioni")
        if action == "approve":
            if not has_permission(user, "approve_destruction"):
                raise HTTPException(403, "Serve il permesso di approvare le eliminazioni")
            destruction.approve(db, req, user_id=uid)
        elif action == "reject":
            if not has_permission(user, "approve_destruction"):
                raise HTTPException(403, "Serve il permesso di approvare le eliminazioni")
            destruction.reject(db, req, user_id=uid, reason=(reason or "").strip() or None)
        elif action == "done":
            destruction.execute_manual(db, req, user_id=uid)
        elif action == "verify":
            destruction.enqueue_verify(db, req, user_id=uid)
        elif action == "cancel":
            destruction.transition(db, req, "cancelled", user_id=uid,
                                   is_admin=has_permission(user, "approve_destruction"))
        else:
            raise HTTPException(400, "azione non valida")
    except ValueError as e:
        raise HTTPException(400, str(e))
    db.commit()
    return {"ok": True, "status": req.status}


@router.get("/api/todo")
async def media_todo(user=_View, db: Session = Depends(get_db)):
    """Contatori per il banner "Da fare" (solo per chi gestisce i media)."""
    out = {"online": 0, "deletion": 0}
    keys = []
    if user_can_media(user):
        keys.append("online")
    if user_can_media(user) or has_permission(user, "delete_assets") \
            or has_permission(user, "approve_destruction"):
        keys.append("deletion")
    for key in keys:
        out[key] = media_library.list_assets(
            db, user, {"nature": "digital", "todo": key}, offset=0, limit=1)["total"]
    return out


@router.post("/api/report")
async def media_report_endpoint(request: Request, user=_View, db: Session = Depends(get_db),
                                format: str = Form("pdf"), items: str = Form(""),
                                filters: str = Form(""), columns: str = Form(""),
                                group: str = Form("none"), headers: str = Form(""),
                                labels: str = Form(""), subtitle: str = Form(""),
                                font: str = Form("")):
    """Report asset (CSV o PDF) dei selezionati o di tutto il filtro corrente."""
    from datetime import date
    from app.services import media_actions, media_report
    if format not in ("csv", "pdf"):
        raise HTTPException(400, "format: csv o pdf")
    from app.services.pdf_style import FONTS
    if font and font not in FONTS:
        raise HTTPException(400, "font non valido")
    if group not in media_report.GROUPS:
        raise HTTPException(400, "group non valido")
    cols = [c for c in (columns or "").split(",") if c] or list(media_report.DEFAULT_COLUMNS)
    bad = [c for c in cols if c not in media_report.COLUMNS]
    if bad:
        raise HTTPException(400, f"colonne non valide: {bad}")

    def _json(raw, kind):
        if not raw:
            return None
        try:
            v = json.loads(raw)
        except ValueError:
            raise HTTPException(400, f"{kind}: JSON non valido")
        return v

    hdrs = _json(headers, "headers")
    if hdrs is not None and (not isinstance(hdrs, list) or len(hdrs) != len(cols)):
        raise HTTPException(400, "headers: una etichetta per colonna")
    lab = _json(labels, "labels") or {}
    if items:
        rows = media_actions.collect_rows(db, user, items=_visible_items(db, user, _parse_items(items)))
    else:
        f = _json(filters, "filters") or {}
        f = {k: v for k, v in f.items() if k in _FILTER_KEYS and v} if isinstance(f, dict) else {}
        f = _digital_only(f, user)
        rows = media_actions.collect_rows(db, user, filters=f)
    if not rows:
        raise HTTPException(400, "nessun asset da esportare")
    data = media_report.build_rows(db, rows, user=user)
    stamp = date.today().isoformat()
    if format == "csv":
        csv_text = media_report.to_csv(data, cols, [str(h) for h in hdrs] if hdrs else None)
        return Response(csv_text.encode("utf-8"), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="report_asset_{stamp}.csv"'})
    from app.services.branding import get_branding
    brand = get_branding(db)
    pdf = media_report.to_pdf(data, cols, brand=brand, group=group,
                              headers=[str(h) for h in hdrs] if hdrs else None,
                              subtitle=(subtitle or "")[:300],
                              labels={k: str(v) for k, v in lab.items()} if isinstance(lab, dict) else None,
                              font=font or brand.get("pdf_font") or "helvetica")
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="report_asset_{stamp}.pdf"'})
