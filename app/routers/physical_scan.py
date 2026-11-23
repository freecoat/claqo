"""Scanner QR in-app — porting Frame MAM, fase 4 (v3.5.0-alpha.172.316).

- GET /physical-assets/archive/api/resolve?code=…  testo letto dallo scanner
  (URL dell'etichetta, token, nome, volume, barcode, seriale, ID, codice
  location) → supporto o location.
- QR / etichetta delle location (da appendere all'ingresso della stanza) e
  pagina /physical-assets/scan/loc/{id} a cui puntano.
"""
from __future__ import annotations

import re
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.context import current_tenant_id
from app.database import get_db
from app.models import PhysicalAsset, PhysicalLocation
from app.services.physical_archive import get_location

router = APIRouter(prefix="/physical-assets", tags=["physical_scan"])

MAX_CODE = 500
_RE_LOC_URL = re.compile(r"/physical-assets/scan/loc/(\d+)")
_RE_ASSET_URL = re.compile(r"/physical-assets/scan/([A-Za-z0-9_\-]+)")
_RE_MAM_ASSET = re.compile(r"#/asset/([^?&#\s]+)")
_RE_MAM_LOC = re.compile(r"#/loc/([^?&#\s]+)")


def _asset_payload(db: Session, a: PhysicalAsset) -> dict:
    loc = get_location(db, a.location_id) if a.location_id else None
    return {
        "type": "asset", "id": a.id, "label": a.label, "volume": a.volume,
        "kind": a.kind.value if a.kind else None, "archive_status": a.archive_status,
        "location_id": a.location_id, "location_name": loc.name if loc else None,
        "project_id": a.project_id,
        "url": (f"/physical-assets/scan/{a.qr_code_token}" if a.qr_code_token
                else f"/physical-assets/?open={a.id}"),
    }


def _loc_payload(l: PhysicalLocation) -> dict:
    return {"type": "location", "id": l.id, "name": l.name, "code": l.code, "color": l.color,
            "is_active": l.is_active, "url": f"/physical-assets/board?loc={l.id}"}


def _assets(db: Session):
    return db.query(PhysicalAsset).filter(PhysicalAsset.tenant_id == current_tenant_id(),
                                          PhysicalAsset.deleted_at.is_(None))


def _location_by_text(db: Session, txt: str) -> Optional[PhysicalLocation]:
    q = db.query(PhysicalLocation).filter(PhysicalLocation.tenant_id == current_tenant_id())
    if txt.isdigit():
        hit = q.filter(PhysicalLocation.id == int(txt)).first()
        if hit:
            return hit
    hits = q.filter(or_(func.upper(PhysicalLocation.code) == txt.upper(),
                        func.lower(PhysicalLocation.name) == txt.lower())).all()
    return hits[0] if len(hits) == 1 else None


def resolve_code(db: Session, raw: str) -> dict:
    code = (raw or "").strip()
    if not code:
        raise HTTPException(400, "Codice vuoto")
    if len(code) > MAX_CODE:
        raise HTTPException(400, "Codice troppo lungo")

    m = _RE_LOC_URL.search(code)
    if m:
        l = get_location(db, int(m.group(1)))
        if not l:
            raise HTTPException(404, "Location non trovata")
        return _loc_payload(l)
    m = _RE_MAM_LOC.search(code)
    if m:
        l = _location_by_text(db, m.group(1))
        if not l:
            raise HTTPException(404, "Location non trovata")
        return _loc_payload(l)
    m = _RE_ASSET_URL.search(code)
    if m:
        a = _assets(db).filter(PhysicalAsset.qr_code_token == m.group(1)).first()
        if not a:
            raise HTTPException(404, "Supporto non trovato (etichetta di un altro archivio?)")
        return _asset_payload(db, a)
    m = _RE_MAM_ASSET.search(code)
    txt = m.group(1) if m else code

    a = _assets(db).filter(PhysicalAsset.qr_code_token == txt).first()
    if a:
        return _asset_payload(db, a)
    up = txt.upper()
    hits = _assets(db).filter(or_(
        func.upper(PhysicalAsset.label) == up, func.upper(PhysicalAsset.volume) == up,
        func.upper(PhysicalAsset.barcode) == up, func.upper(PhysicalAsset.serial_number) == up,
    )).limit(20).all()
    if len(hits) == 1:
        return _asset_payload(db, hits[0])
    if len(hits) > 1:
        raise HTTPException(409, "Più supporti con questo nome: " + ", ".join(h.label for h in hits[:8]))
    if txt.isdigit():
        a = _assets(db).filter(PhysicalAsset.id == int(txt)).first()
        if a:
            return _asset_payload(db, a)
    l = _location_by_text(db, txt) if not txt.isdigit() else None
    if l:
        return _loc_payload(l)
    raise HTTPException(404, f"Codice non riconosciuto: {txt[:80]}")


@router.get("/archive/api/resolve")
async def resolve(code: str, db: Session = Depends(get_db)):
    return resolve_code(db, code)


# ── QR delle location ────────────────────────────────────────

def _loc_or_404(db: Session, location_id: int) -> PhysicalLocation:
    l = get_location(db, location_id)
    if not l:
        raise HTTPException(404, "Location non trovata")
    return l


def _loc_scan_url(request: Request, l: PhysicalLocation) -> str:
    return f"{str(request.base_url).rstrip('/')}/physical-assets/scan/loc/{l.id}"


@router.get("/archive/api/locations/{location_id}/qr.png")
async def location_qr(location_id: int, request: Request, db: Session = Depends(get_db)):
    from app.services.asset_qr import generate_qr_png
    l = _loc_or_404(db, location_id)
    return Response(content=generate_qr_png(_loc_scan_url(request, l), size_px=300), media_type="image/png")


@router.get("/archive/api/locations/{location_id}/label.png")
async def location_label(location_id: int, request: Request, width_mm: float = 100, height_mm: float = 60,
                         db: Session = Depends(get_db)):
    from app.services.asset_qr import generate_label_png
    if not (20 <= width_mm <= 300 and 15 <= height_mm <= 300):
        raise HTTPException(400, "Dimensioni etichetta non valide")
    l = _loc_or_404(db, location_id)
    png = generate_label_png(scan_url=_loc_scan_url(request, l), asset_label=l.name,
                             asset_kind="LOCATION", barcode_value=l.code or str(l.id),
                             width_mm=width_mm, height_mm=height_mm)
    return Response(content=png, media_type="image/png")


@router.get("/scan/loc/{location_id:int}")
async def scan_location(location_id: int, request: Request, db: Session = Depends(get_db)):
    """QR della stanza letto con la fotocamera del telefono: apre la board
    sulla location (login richiesto)."""
    if not getattr(request.state, "current_user", None):
        return RedirectResponse(url=f"/auth/login?next=/physical-assets/scan/loc/{location_id}", status_code=302)
    _loc_or_404(db, location_id)
    return RedirectResponse(url=f"/physical-assets/board?loc={location_id}", status_code=302)
