"""Accesso con Google — v3.5.0-alpha.172.320.

- GET  /auth/google/login     → Google (scelta account) → /auth/google/callback
- GET  /auth/google/link      → collega l'account Google dell'utente collegato
- GET  /auth/google/callback  → login o collegamento
- GET  /auth/google/api/status, POST /auth/google/api/unlink (profilo)

Regole e verifiche in app/services/google_login.py; politica per tenant
(attivo, domini, password solo admin, 2FA delegata a Google) in
app/services/security.py (get_sso / set_sso).
"""
from __future__ import annotations

import logging
from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.config import settings
from app.context import current_tenant_id
from app.database import get_db
from app.models import User
from app.routers.auth import MFA_PENDING_COOKIE, MFA_PENDING_MAX_AGE, _safe_next, _start_session
from app.services import google_login as gl
from app.services import security as sec
from app.services.auth import create_access_token
from app.services.clock import now_utc
from app.services.rbac import current_user

log = logging.getLogger(__name__)
router = APIRouter(prefix="/auth/google", tags=["auth"])


def _tid(request: Request) -> int:
    return getattr(request.state, "tenant_id", None) or current_tenant_id()


def _secure() -> bool:
    return settings.app_env == "production"


def _to_login(code: str, next_url: str = "/dashboard") -> RedirectResponse:
    resp = RedirectResponse(url=f"/auth/login?gerr={quote(code)}&next={quote(_safe_next(next_url), safe='/')}",
                            status_code=303)
    resp.delete_cookie(gl.BIND_COOKIE, path="/auth/google")
    return resp


def _to_settings(param: str) -> RedirectResponse:
    resp = RedirectResponse(url=f"/settings?{param}#mfa", status_code=303)
    resp.delete_cookie(gl.BIND_COOKIE, path="/auth/google")
    return resp


def _with_bind(resp: RedirectResponse, bind: str) -> RedirectResponse:
    resp.set_cookie(gl.BIND_COOKIE, bind, httponly=True, max_age=gl.STATE_TTL, samesite="lax",
                    secure=_secure(), path="/auth/google")
    return resp


def _naive_now():
    return now_utc().replace(tzinfo=None, microsecond=0)


@router.get("/login")
async def google_login_start(request: Request, next_url: str = Query("/dashboard", alias="next"),
                             db: Session = Depends(get_db)):
    tid = _tid(request)
    sso = sec.get_sso(db, tid)
    if not sso["google_enabled"] or not gl.is_configured():
        return _to_login("disabled", next_url)
    state, bind = gl.make_state(purpose="login", tenant_id=tid, next_url=_safe_next(next_url))
    return _with_bind(RedirectResponse(gl.authorization_url(state, domains=sso["google_domains"]),
                                       status_code=303), bind)


@router.get("/link")
async def google_link_start(request: Request, db: Session = Depends(get_db)):
    user = getattr(request.state, "current_user", None)
    if not user:
        return RedirectResponse(url="/auth/login?next=/settings", status_code=303)
    sso = sec.get_sso(db, user.tenant_id)
    if not sso["google_enabled"] or not gl.is_configured():
        return _to_settings("gerr=disabled")
    state, bind = gl.make_state(purpose="link", tenant_id=user.tenant_id, user_id=user.id,
                                next_url="/settings")
    return _with_bind(RedirectResponse(
        gl.authorization_url(state, domains=sso["google_domains"], login_hint=user.email),
        status_code=303), bind)


def _deny(db: Session, request: Request, tid: int, code: str, *, email: Optional[str] = None,
          user: Optional[User] = None, detail: str = "") -> None:
    sec.log_event(db, "login_google_denied", tenant_id=tid, user=user, email=email, request=request,
                  method="google", detail=(f"{code}: {detail}" if detail else code)[:500])
    db.commit()


@router.get("/callback")
async def google_callback(request: Request, code: Optional[str] = None, state: Optional[str] = None,
                          error: Optional[str] = None, db: Session = Depends(get_db)):
    try:
        data = gl.verify_state(state, request.cookies.get(gl.BIND_COOKIE))
    except gl.GoogleLoginError as e:
        return _to_login(e.code)
    purpose, tid, next_url = data["p"], int(data["t"]), _safe_next(data.get("n") or "/dashboard")
    back = (lambda c: _to_settings(f"gerr={c}")) if purpose == "link" else (lambda c: _to_login(c, next_url))
    request_tid = getattr(request.state, "tenant_id", None)
    if request_tid is not None and request_tid != tid:
        return back("state")
    if error or not code:
        return back("cancelled")
    sso = sec.get_sso(db, tid)
    if not sso["google_enabled"] or not gl.is_configured():
        return back("disabled")
    try:
        ident = gl.identity_from_token_response(gl.exchange_code(code), domains=sso["google_domains"])
    except gl.GoogleLoginError as e:
        _deny(db, request, tid, e.code, detail=e.detail)
        return back(e.code)
    except Exception as e:  # rete, risposta non JSON, ...
        log.warning("google login: scambio codice fallito: %s", e)
        return back("exchange")

    if purpose == "link":
        return _link(db, request, data, ident)

    # ── Accesso ──
    user = db.query(User).filter(User.tenant_id == tid, User.google_sub == ident["sub"]).first()
    if not user:
        cand = db.query(User).filter(User.tenant_id == tid, func.lower(User.email) == ident["email"]).first()
        if cand and cand.google_sub and cand.google_sub != ident["sub"]:
            _deny(db, request, tid, "other_account", email=ident["email"], user=cand)
            return back("other_account")
        if cand:
            cand.google_sub, cand.google_email, cand.google_linked_at = ident["sub"], ident["email"], _naive_now()
            sec.log_event(db, "google_linked", tenant_id=tid, user=cand, email=ident["email"], request=request,
                          method="google", detail="collegato al primo accesso (stessa email)")
        user = cand
    if not user:
        _deny(db, request, tid, "no_user", email=ident["email"])
        return back("no_user")
    if not user.is_active:
        _deny(db, request, tid, "disabled_account", email=ident["email"], user=user)
        return back("disabled_account")
    user.google_email = ident["email"]

    mfa = bool(sso["google_counts_as_2fa"])
    if not mfa and user.mfa_enabled:
        # 2FA Claqo anche dopo Google: stesso passaggio intermedio del login con password
        db.commit()
        pending = create_access_token({"sub": user.email, "tid": user.tenant_id, "mfa_pending": True,
                                       "m": "google"})
        resp = RedirectResponse(url=f"/auth/mfa-challenge?next={quote(next_url, safe='/')}", status_code=303)
        resp.set_cookie(key=MFA_PENDING_COOKIE, value=pending, httponly=True, max_age=MFA_PENDING_MAX_AGE,
                        samesite="lax", secure=_secure())
        resp.delete_cookie(gl.BIND_COOKIE, path="/auth/google")
        return resp
    resp = _start_session(db, request, user, next_url, method="google", mfa=mfa)
    resp.delete_cookie(gl.BIND_COOKIE, path="/auth/google")
    return resp


def _link(db: Session, request: Request, data: dict, ident: dict) -> RedirectResponse:
    me = getattr(request.state, "current_user", None)
    if not me or me.id != data.get("u") or me.tenant_id != int(data["t"]):
        return _to_settings("gerr=state")
    other = db.query(User).filter(User.tenant_id == me.tenant_id, User.google_sub == ident["sub"],
                                  User.id != me.id).first()
    if other:
        _deny(db, request, me.tenant_id, "already_linked", email=ident["email"], user=me,
              detail=f"già collegato a utente {other.id}")
        return _to_settings("gerr=already_linked")
    u = db.get(User, me.id)
    u.google_sub, u.google_email, u.google_linked_at = ident["sub"], ident["email"], _naive_now()
    sec.log_event(db, "google_linked", tenant_id=u.tenant_id, user=u, email=ident["email"], request=request,
                  method="google", detail="collegato dal profilo")
    db.commit()
    return _to_settings("google=linked")


@router.get("/api/status")
async def google_status(db: Session = Depends(get_db), user: User = Depends(current_user)):
    sso = sec.get_sso(db, user.tenant_id)
    u = db.get(User, user.id)
    return {
        "enabled": bool(sso["google_enabled"] and gl.is_configured()),
        "domains": sso["google_domains"],
        "linked": bool(u.google_sub),
        "google_email": u.google_email if u.google_sub else None,
        "linked_at": u.google_linked_at.isoformat() + "Z" if u.google_sub and u.google_linked_at else None,
        "password_allowed": sec.password_login_allowed(db, u),
    }


@router.post("/api/unlink")
async def google_unlink(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    u = db.get(User, user.id)
    if u.google_sub:
        sec.log_event(db, "google_unlinked", tenant_id=u.tenant_id, user=u, email=u.google_email,
                      request=request, method="google", detail="scollegato dal profilo")
    u.google_sub = u.google_email = u.google_linked_at = None
    db.commit()
    return {"ok": True}
