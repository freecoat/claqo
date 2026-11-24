"""Postazione firma su tablet — porting Frame MAM, fase 8 (v3.5.0-alpha.172.319).

Due router:
- `router` (/physical-assets/sign-stations): gestione postazioni (admin) e
  richieste di firma dalla bolla (personale archivio);
- `public_router` (/public/sign-station): pagina del tablet e sue API,
  autenticate dal token di dispositivo nell'header X-Station-Token (il
  tablet non ha un account Claqo). /public/ è già in PUBLIC_PATHS.
La logica sta in app/services/sign_station.py.
"""
from __future__ import annotations

import json
import time
from collections import defaultdict, deque
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, Form, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from sqlalchemy.orm import Session

from app.context import current_tenant_id
from app.database import get_db
from app.models import SignRequest, SignStation
from app.routers.physical_assets import _require_admin, _require_perm
from app.services import sign_station as svc
from app.services.security import client_ip, log_event

router = APIRouter(prefix="/physical-assets/sign-stations", tags=["sign_station"])
public_router = APIRouter(prefix="/public/sign-station", tags=["sign_station_public"])

_STATIC = Path(__file__).resolve().parent.parent / "static"


def _tpl():
    from app.main import templates
    return templates


# ── Gestione postazioni (admin) ─────────────────────────────────────────

@router.get("/", response_class=HTMLResponse)
async def stations_page(request: Request):
    _require_admin(request)
    return _tpl().TemplateResponse("pages/sign_stations.html", {"request": request})


@router.get("/api/stations")
def list_stations(request: Request, all: int = 0, db: Session = Depends(get_db)):
    """Personale: postazioni abbinate e attive (per "Invia alla postazione").
    Admin con all=1: tutte, con stato abbinamento e notifiche."""
    tid = current_tenant_id()
    q = db.query(SignStation).filter(SignStation.tenant_id == tid)
    if all:
        _require_admin(request)
        rows = q.all()
    else:
        _require_perm(request)
        rows = q.filter(SignStation.is_active == True, SignStation.token_hash.isnot(None)).all()  # noqa: E712
    rows.sort(key=lambda s: (s.name or "").lower())
    return [svc.station_dict(s, admin=bool(all)) for s in rows]


@router.post("/api/stations")
def create_station(request: Request, name: str = Form(...), db: Session = Depends(get_db)):
    user = _require_admin(request)
    nm = (name or "").strip()[:120]
    if not nm:
        raise HTTPException(400, "Indica il nome della postazione")
    s = SignStation(tenant_id=current_tenant_id(), name=nm, created_by_user_id=getattr(user, "id", None))
    db.add(s)
    db.flush()
    code = svc.new_pair_code(s)
    db.commit()
    return {**svc.station_dict(s, admin=True), "pair_code": code}


@router.put("/api/stations/{station_id}")
def update_station(station_id: int, request: Request, name: Optional[str] = Form(None),
                   is_active: Optional[str] = Form(None), db: Session = Depends(get_db)):
    user = _require_admin(request)
    s = svc.get_station(db, current_tenant_id(), station_id)
    if name is not None and name.strip():
        s.name = name.strip()[:120]
    if is_active is not None:
        active = is_active.strip().lower() in ("1", "true", "on", "yes")
        if s.is_active and not active:
            # disattivazione: il tablet perde subito l'accesso
            s.token_hash = None
            s.pair_code_hash = None
            s.push_subscription = None
            for r in db.query(SignRequest).filter(SignRequest.station_id == s.id,
                                                  SignRequest.status == "pending").all():
                r.status = "cancelled"
            log_event(db, "sign_station_disabled", tenant_id=s.tenant_id, actor=user, request=request,
                      detail=f"postazione {s.id} «{s.name}»")
        s.is_active = active
    db.commit()
    return svc.station_dict(s, admin=True)


@router.post("/api/stations/{station_id}/pair-code")
def station_pair_code(station_id: int, request: Request, db: Session = Depends(get_db)):
    _require_admin(request)
    s = svc.get_station(db, current_tenant_id(), station_id)
    if not s.is_active:
        raise HTTPException(409, "Postazione disattivata: riattivala prima")
    code = svc.new_pair_code(s)
    db.commit()
    return {**svc.station_dict(s, admin=True), "pair_code": code}


@router.post("/api/stations/{station_id}/test")
def station_test_push(station_id: int, request: Request, db: Session = Depends(get_db)):
    _require_admin(request)
    s = svc.get_station(db, current_tenant_id(), station_id)
    ok = svc.send_push(db, s, {"title": "Claqo · Postazione firma", "body": "Notifica di prova",
                               "url": "/public/sign-station/", "tag": "claqo-sign-test"})
    db.commit()
    return {"ok": ok, "push_error": s.push_error}


# ── Richieste di firma (personale archivio, dalla bolla) ────────────────

@router.post("/api/requests")
def create_request(request: Request, note_id: int = Form(...), station_id: int = Form(...),
                   db: Session = Depends(get_db)):
    from app.services import delivery_notes as dn
    user = _require_perm(request)
    tid = current_tenant_id()
    n = dn.get_note(db, note_id)
    s = svc.get_station(db, tid, station_id)
    r = svc.create_request(db, n, s, user)
    db.commit()
    return svc.request_dict(r, s)


def _get_request(db: Session, rid: int) -> SignRequest:
    r = db.query(SignRequest).filter(SignRequest.id == rid,
                                     SignRequest.tenant_id == current_tenant_id()).first()
    if not r:
        raise HTTPException(404, "Richiesta non trovata")
    return r


@router.get("/api/requests/{rid}")
def get_request(rid: int, request: Request, db: Session = Depends(get_db)):
    _require_perm(request)
    r = _get_request(db, rid)
    return svc.request_dict(r, db.get(SignStation, r.station_id))


@router.get("/api/notes/{note_id}/pending")
def note_pending_request(note_id: int, request: Request, db: Session = Depends(get_db)):
    """Richiesta in attesa per la bolla (per ripristinare l'avviso dopo un ricarico)."""
    _require_perm(request)
    from app.services.clock import now_utc
    r = (db.query(SignRequest)
         .filter(SignRequest.note_id == note_id, SignRequest.tenant_id == current_tenant_id(),
                 SignRequest.status == "pending", SignRequest.expires_at > now_utc())
         .order_by(SignRequest.id.desc()).first())
    return svc.request_dict(r, db.get(SignStation, r.station_id)) if r else None


@router.post("/api/requests/{rid}/cancel")
def cancel_request(rid: int, request: Request, db: Session = Depends(get_db)):
    _require_perm(request)
    from app.services.clock import now_utc
    r = _get_request(db, rid)
    if r.status == "pending":
        r.status = "cancelled"
        r.closed_at = now_utc()
        db.commit()
    return svc.request_dict(r, db.get(SignStation, r.station_id))


# ── Tablet (pubblico, token di dispositivo) ─────────────────────────────

# Tentativi di abbinamento falliti per IP: 10 ogni 15 minuti.
_PAIR_FAILS: dict = defaultdict(deque)
_PAIR_LIMIT, _PAIR_WINDOW = 10, 15 * 60


def _pair_throttled(ip: str) -> bool:
    dq = _PAIR_FAILS[ip or "?"]
    now = time.monotonic()
    while dq and now - dq[0] > _PAIR_WINDOW:
        dq.popleft()
    return len(dq) >= _PAIR_LIMIT


def _req_tenant(request: Request) -> Optional[int]:
    return getattr(request.state, "tenant_id", None)


def _station(request: Request, db: Session, token: Optional[str]) -> SignStation:
    return svc.station_from_token(db, token, _req_tenant(request))


def _parse_sub(raw: Optional[str]) -> Optional[dict]:
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        raise HTTPException(400, "Sottoscrizione notifiche non valida")


@public_router.get("/", response_class=HTMLResponse)
async def station_page(request: Request):
    resp = _tpl().TemplateResponse("pages/sign_station.html", {"request": request})
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-Frame-Options"] = "DENY"
    return resp


@public_router.get("/sw.js")
async def station_sw():
    js = (_STATIC / "js" / "sign_station_sw.js").read_text(encoding="utf-8")
    return Response(js, media_type="application/javascript",
                    headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/public/sign-station/"})


@public_router.get("/manifest.webmanifest")
async def station_manifest():
    return JSONResponse({
        "name": "Claqo · Firma", "short_name": "Claqo Firma",
        "start_url": "/public/sign-station/", "scope": "/public/sign-station/",
        "display": "standalone", "background_color": "#0f172a", "theme_color": "#0f172a",
        "icons": [{"src": "/static/icons/icon-192.png", "sizes": "192x192", "type": "image/png"},
                  {"src": "/static/icons/icon-512.png", "sizes": "512x512", "type": "image/png"}],
    }, media_type="application/manifest+json")


@public_router.get("/api/vapid")
def station_vapid(db: Session = Depends(get_db)):
    key = svc.vapid_public_key(db)
    db.commit()   # prima volta: chiavi appena generate
    return {"public_key": key}


@public_router.post("/api/pair")
def station_pair(request: Request, code: str = Form(...), subscription: Optional[str] = Form(None),
                 db: Session = Depends(get_db)):
    ip = client_ip(request) or "?"
    if _pair_throttled(ip):
        raise HTTPException(429, "Troppi tentativi: riprova tra 15 minuti")
    try:
        s, token = svc.pair(db, _req_tenant(request), code, _parse_sub(subscription),
                            request.headers.get("user-agent"))
    except HTTPException as e:
        if e.status_code == 400:
            _PAIR_FAILS[ip].append(time.monotonic())
            db.rollback()
            log_event(db, "sign_station_pair_failed", tenant_id=_req_tenant(request) or current_tenant_id(),
                      request=request, detail="codice non valido o scaduto")
            db.commit()
        raise
    log_event(db, "sign_station_paired", tenant_id=s.tenant_id, request=request,
              detail=f"postazione {s.id} «{s.name}»")
    db.commit()
    return {"token": token, "station": svc.station_dict(s)}


@public_router.post("/api/subscription")
def station_subscription(request: Request, subscription: str = Form(...),
                         x_station_token: Optional[str] = Header(None), db: Session = Depends(get_db)):
    s = _station(request, db, x_station_token)
    svc.set_subscription(s, _parse_sub(subscription))
    db.commit()
    return svc.station_dict(s)


@public_router.get("/api/pending")
def station_pending(request: Request, x_station_token: Optional[str] = Header(None),
                    db: Session = Depends(get_db)):
    s = _station(request, db, x_station_token)
    r = svc.pending_for_station(db, s)
    out = {"station": svc.station_dict(s), "request": svc.station_view(db, r) if r else None}
    db.commit()   # last_seen
    return out


@public_router.post("/api/sign")
def station_sign(request: Request, request_id: int = Form(...), signer_name: str = Form(...),
                 image_png: str = Form(...), x_station_token: Optional[str] = Header(None),
                 db: Session = Depends(get_db)):
    s = _station(request, db, x_station_token)
    out = svc.sign_from_station(db, s, request_id, signer_name=signer_name, image_png=image_png,
                                device=request.headers.get("user-agent"), ip=client_ip(request))
    db.commit()
    return out
