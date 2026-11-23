"""Registro copie (YoYotta / MHL / manuale) — porting Frame MAM, fase 3.

v3.5.0-alpha.172.315. Pagina e API sotto /physical-assets/copies.
Parsing e abbinamenti in app/services/physical_copies.py.
"""
from __future__ import annotations

from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.context import current_tenant_id
from app.database import get_db
from app.models import PhysicalAsset, PhysicalCopy, Project
from app.routers.physical_assets import _require_perm
from app.services import physical_copies as svc
from app.services.clock import now_utc

router = APIRouter(prefix="/physical-assets/copies", tags=["physical_copies"])


def _tpl():
    from app.main import templates
    return templates


@router.get("/", response_class=HTMLResponse)
async def copies_page(request: Request):
    return _tpl().TemplateResponse("pages/physical_copies.html", {"request": request})


# ── Lettura ──────────────────────────────────────────────────

@router.get("/api")
async def list_copies(
    q: Optional[str] = None,
    asset_id: Optional[int] = None,
    project_id: Optional[int] = None,
    verification: Optional[str] = None,
    limit: int = 1000,
    db: Session = Depends(get_db),
):
    tid = current_tenant_id()
    qry = db.query(PhysicalCopy).filter(PhysicalCopy.tenant_id == tid, PhysicalCopy.deleted_at.is_(None))
    if asset_id:
        qry = qry.filter(or_(PhysicalCopy.source_asset_id == asset_id, PhysicalCopy.dest_asset_id == asset_id))
    if project_id:
        qry = qry.filter(PhysicalCopy.project_id == project_id)
    if verification == "error":
        qry = qry.filter(PhysicalCopy.verification == "error")
    elif verification == "unlinked":
        qry = qry.filter(PhysicalCopy.source_asset_id.is_(None), PhysicalCopy.dest_asset_id.is_(None))
    elif verification:
        raise HTTPException(400, f"Filtro non valido: {verification}")
    if q:
        like = f"%{q.strip()}%"
        conds = [getattr(PhysicalCopy, f).ilike(like) for f in
                 ("job_name", "source", "destination", "project_label", "production_label",
                  "notes", "operator", "report_name")]
        pids = [p for (p,) in db.query(Project.id).filter(
            Project.tenant_id == tid, or_(Project.code.ilike(like), Project.title.ilike(like))).all()]
        if pids:
            conds.append(PhysicalCopy.project_id.in_(pids))
        qry = qry.filter(or_(*conds))
    rows = qry.order_by(PhysicalCopy.copied_at.desc().nullslast(), PhysicalCopy.id.desc()) \
        .limit(max(1, min(limit, 5000))).all()
    return svc.copies_to_dicts(db, tid, rows)


@router.get("/api/counts")
async def copy_counts(db: Session = Depends(get_db)):
    base = db.query(PhysicalCopy.id).filter(PhysicalCopy.tenant_id == current_tenant_id(),
                                            PhysicalCopy.deleted_at.is_(None))
    return {
        "all": base.count(),
        "error": base.filter(PhysicalCopy.verification == "error").count(),
        "unlinked": base.filter(PhysicalCopy.source_asset_id.is_(None),
                                PhysicalCopy.dest_asset_id.is_(None)).count(),
    }


# ── Import ───────────────────────────────────────────────────

@router.post("/api/import")
async def import_reports(
    request: Request,
    files: List[UploadFile] = File(...),
    mtimes: Optional[str] = Form(None),  # CSV di timestamp ms (lastModified), stesso ordine dei file
    db: Session = Depends(get_db),
):
    """Importa report CSV / MHL (anche molti, anche una cartella intera).
    I report già importati (stesso contenuto) vengono saltati."""
    user = _require_perm(request)
    tid = current_tenant_id()
    mt = (mtimes or "").split(",")
    matcher = svc.AssetMatcher(db, tid)
    seen: set[str] = set()
    res = {"copies": 0, "linked": 0, "files_listed": 0, "skipped": 0, "bad": 0, "details": []}
    new_ids: list[int] = []
    for i, f in enumerate(files):
        name = (f.filename or f"report_{i + 1}").replace("\\", "/").rsplit("/", 1)[-1]
        data = await f.read(svc.MAX_REPORT_BYTES + 1)
        if not data or len(data) > svc.MAX_REPORT_BYTES:
            res["bad"] += 1
            res["details"].append({"file": name, "status": "bad", "error": "vuoto o troppo grande"})
            continue
        sha = svc.report_hash(data)
        if sha in seen or svc.already_imported(db, tid, sha):
            res["skipped"] += 1
            res["details"].append({"file": name, "status": "skipped"})
            continue
        mtime = None
        try:
            if i < len(mt) and mt[i].strip():
                mtime = datetime.utcfromtimestamp(int(mt[i]) / 1000).replace(microsecond=0)
        except (ValueError, OverflowError, OSError):
            mtime = None
        parsed = svc.parse_report(name, data, mtime=mtime)
        if not parsed:
            res["bad"] += 1
            res["details"].append({"file": name, "status": "bad", "error": "formato non riconosciuto"})
            continue
        seen.add(sha)
        st = svc.save_parsed(db, tid, parsed, sha=sha, matcher=matcher, user_id=user.id if user else None)
        for k in ("copies", "linked", "files_listed"):
            res[k] += st[k]
        new_ids.extend(st["ids"])
        res["details"].append({"file": name, "status": "ok", "copies": st["copies"], "linked": st["linked"]})
    _notify_errors(db, tid, new_ids, user)
    db.commit()
    return res


def _notify_errors(db: Session, tid: int, ids: list[int], user) -> None:
    """v3.5.0-alpha.172.317 — notifica "copie con errore" (porting MAM, fase 5)."""
    if not ids:
        return
    from app.services import archive_notify
    rows = db.query(PhysicalCopy).filter(PhysicalCopy.id.in_(ids), PhysicalCopy.verification == "error").all()
    archive_notify.copies_with_error(db, tid, rows, getattr(user, "id", None))


@router.post("/api/paste")
async def import_pasted(request: Request, text: str = Form(...), db: Session = Depends(get_db)):
    """Tabella copiata dal sito YoYotta (una riga = una copia)."""
    user = _require_perm(request)
    tid = current_tenant_id()
    data = (text or "").encode("utf-8")
    if not data.strip():
        raise HTTPException(400, "Niente da importare")
    sha = svc.report_hash(data)
    if svc.already_imported(db, tid, sha):
        return {"copies": 0, "linked": 0, "skipped": 1}
    parsed = svc.parse_report(f"incolla_{now_utc():%Y%m%d-%H%M}", data, pasted=True)
    if not parsed:
        raise HTTPException(400, "Non riesco a leggere la tabella incollata (servono le intestazioni)")
    st = svc.save_parsed(db, tid, parsed, sha=sha, matcher=svc.AssetMatcher(db, tid),
                         user_id=user.id if user else None)
    _notify_errors(db, tid, st["ids"], user)
    db.commit()
    return {"copies": st["copies"], "linked": st["linked"], "skipped": 0}


# ── Copia manuale / modifica ─────────────────────────────────

def _copy_or_404(db: Session, copy_id: int) -> PhysicalCopy:
    c = db.query(PhysicalCopy).filter(PhysicalCopy.id == copy_id, PhysicalCopy.tenant_id == current_tenant_id(),
                                      PhysicalCopy.deleted_at.is_(None)).first()
    if not c:
        raise HTTPException(404, "Copia non trovata")
    return c


def _check_asset(db: Session, aid: Optional[int]) -> Optional[int]:
    if not aid:
        return None
    ok = db.query(PhysicalAsset.id).filter(PhysicalAsset.id == aid, PhysicalAsset.tenant_id == current_tenant_id(),
                                           PhysicalAsset.deleted_at.is_(None)).first()
    if not ok:
        raise HTTPException(400, f"Supporto #{aid} non trovato")
    return aid


def _check_project(db: Session, pid: Optional[int]) -> Optional[int]:
    if not pid:
        return None
    if not db.query(Project.id).filter(Project.id == pid, Project.tenant_id == current_tenant_id()).first():
        raise HTTPException(400, f"Progetto #{pid} non trovato")
    return pid


def _apply_form(db: Session, c: PhysicalCopy, f: dict) -> None:
    if f.get("copied_at") is not None:
        c.copied_at = svc.parse_any_date(f["copied_at"]) if f["copied_at"].strip() else None
        if f["copied_at"].strip() and c.copied_at is None:
            raise HTTPException(400, "Data non valida")
    for k, n in (("job_name", 255), ("source", None), ("destination", None), ("checksum_types", 80),
                 ("operator", 160), ("notes", None)):
        if f.get(k) is not None:
            v = f[k].strip()
            c.__setattr__(k, (v[:n] if n else v) or None)
    if f.get("verification") is not None:
        c.verification = svc.normalize_verification(f["verification"])
    if f.get("file_count") is not None:
        v = f["file_count"].strip()
        c.file_count = int(float(v)) if v else None
    if f.get("size_gb") is not None:
        v = f["size_gb"].strip().replace(",", ".")
        c.size_gb = float(v) if v else None
    if f.get("project_id") is not None:
        c.project_id = _check_project(db, int(f["project_id"]) if f["project_id"].strip() else None)
    matcher = None
    for side in ("source", "dest"):
        raw = f.get(f"{side}_asset_id")
        if raw is None:
            continue
        if raw.strip() == "auto":
            matcher = matcher or svc.AssetMatcher(db, current_tenant_id())
            o = {"source": c.source, "destination": c.destination}
            svc.link_assets(o, matcher)
            setattr(c, f"{side}_asset_id", o[f"{side}_asset_id"])
        else:
            setattr(c, f"{side}_asset_id", _check_asset(db, int(raw) if raw.strip() else None))


_FORM_KEYS = ("copied_at", "job_name", "project_id", "source", "destination", "source_asset_id",
              "dest_asset_id", "file_count", "size_gb", "checksum_types", "verification", "operator", "notes")


async def _form_dict(request: Request) -> dict:
    form = await request.form()
    return {k: str(form[k]) for k in _FORM_KEYS if k in form}


@router.post("/api")
async def create_copy(request: Request, db: Session = Depends(get_db)):
    user = _require_perm(request)
    f = await _form_dict(request)
    if not any((f.get(k) or "").strip() for k in ("job_name", "source", "destination")):
        raise HTTPException(400, "Indicare almeno job, sorgente o destinazione")
    c = PhysicalCopy(tenant_id=current_tenant_id(), origin="manual",
                     created_by_user_id=user.id if user else None,
                     operator=(user.full_name if user else None))
    f.setdefault("source_asset_id", "auto")
    f.setdefault("dest_asset_id", "auto")
    try:
        _apply_form(db, c, f)
    except ValueError:
        raise HTTPException(400, "Valore numerico non valido")
    if not c.project_id:
        c.project_id = svc.resolve_project(db, current_tenant_id(), {
            "dest_asset_id": c.dest_asset_id, "source_asset_id": c.source_asset_id})
    db.add(c); db.flush()
    _notify_errors(db, current_tenant_id(), [c.id], user)
    db.commit()
    return svc.copies_to_dicts(db, current_tenant_id(), [c])[0]


@router.put("/api/{copy_id:int}")
async def update_copy(copy_id: int, request: Request, db: Session = Depends(get_db)):
    user = _require_perm(request)
    c = _copy_or_404(db, copy_id)
    was_error = c.verification == "error"
    try:
        _apply_form(db, c, await _form_dict(request))
    except ValueError:
        raise HTTPException(400, "Valore numerico non valido")
    if c.verification == "error" and not was_error:
        db.flush()
        _notify_errors(db, current_tenant_id(), [c.id], user)
    db.commit()
    return svc.copies_to_dicts(db, current_tenant_id(), [c])[0]


@router.delete("/api/{copy_id:int}")
async def delete_copy(copy_id: int, request: Request, db: Session = Depends(get_db)):
    """Soft delete. Un report eliminato può essere reimportato."""
    _require_perm(request)
    c = _copy_or_404(db, copy_id)
    c.deleted_at = now_utc()
    db.commit()
    return {"ok": True}


@router.post("/api/relink")
async def relink_all(request: Request, db: Session = Depends(get_db)):
    """Ricollega ai supporti le copie ancora scollegate (es. dopo aver creato
    le schede mancanti)."""
    _require_perm(request)
    tid = current_tenant_id()
    matcher = svc.AssetMatcher(db, tid)
    rows = db.query(PhysicalCopy).filter(
        PhysicalCopy.tenant_id == tid, PhysicalCopy.deleted_at.is_(None),
        or_(PhysicalCopy.source_asset_id.is_(None), PhysicalCopy.dest_asset_id.is_(None))).all()
    n = 0
    for c in rows:
        o = {"source": c.source, "destination": c.destination}
        svc.link_assets(o, matcher)
        changed = False
        if not c.dest_asset_id and o["dest_asset_id"] and o["dest_asset_id"] != c.source_asset_id:
            c.dest_asset_id = o["dest_asset_id"]; changed = True
        if not c.source_asset_id and o["source_asset_id"] and o["source_asset_id"] != c.dest_asset_id:
            c.source_asset_id = o["source_asset_id"]; changed = True
        if changed:
            n += 1
            if not c.project_id:
                c.project_id = svc.resolve_project(db, tid, {"project_label": c.project_label,
                                                             "dest_asset_id": c.dest_asset_id,
                                                             "source_asset_id": c.source_asset_id})
    db.commit()
    return {"relinked": n}
