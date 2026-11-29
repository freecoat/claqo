"""α.172.334 — Connettore MCP per Claude: endpoint /mcp, OAuth e gestione token.

- POST /mcp                                   server MCP (Bearer mcp_…)
- GET  /.well-known/oauth-protected-resource  metadati della risorsa (RFC 9728)
- GET  /.well-known/oauth-authorization-server metadati OAuth (RFC 8414)
- POST /oauth/register                        registrazione client (RFC 7591)
- GET/POST /oauth/authorize                   login Claqo + consenso
- POST /oauth/token                           codici e refresh
- /settings/api/mcp/*                         token personali, app collegate, estensione .mcpb

/mcp, /oauth/ e /.well-known/ sono fuori dal middleware di login (auth propria).
"""
from __future__ import annotations

import base64
import binascii
import io
import json
import zipfile
from pathlib import Path
from typing import Optional
from urllib.parse import urlencode, urlparse

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from sqlalchemy.orm import Session, joinedload

from app.config import settings
from app.database import get_db
from app.models.models import User
from app.services import mcp_auth
from app.services.clock import now_utc

router = APIRouter(tags=["mcp"])
settings_router = APIRouter(prefix="/settings/api/mcp", tags=["mcp"])

EXTENSION_DIR = Path(__file__).resolve().parent.parent.parent / "tools" / "mcpb" / "claqo-local"
_NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}


def base_url(request: Request) -> str:
    if settings.public_base_url:
        return settings.public_base_url.rstrip("/")
    return str(request.base_url).rstrip("/")


def _version() -> str:
    from app.main import app
    return app.version


def _client_ip(request: Request) -> Optional[str]:
    return request.client.host if request.client else None


# ── /mcp ──────────────────────────────────────────────────────────────

def _unauth(request: Request, why: str = "invalid_token") -> JSONResponse:
    meta = f"{base_url(request)}/.well-known/oauth-protected-resource"
    return JSONResponse({"error": why, "error_description": "Serve un token Claqo valido"},
                        status_code=401,
                        headers={"WWW-Authenticate": f'Bearer error="{why}", resource_metadata="{meta}"'})


def _origin_ok(request: Request) -> bool:
    """Difesa DNS-rebinding: un Origin di browser deve essere Claqo stesso o
    localhost. I client MCP (app Claude, estensione) non mandano Origin."""
    origin = request.headers.get("origin")
    if not origin:
        return True
    host = (urlparse(origin).hostname or "").lower()
    own = {(urlparse(base_url(request)).hostname or "").lower(), (request.url.hostname or "").lower()}
    return host in own or host in ("localhost", "127.0.0.1")


@router.post("/mcp")
async def mcp_endpoint(request: Request, db: Session = Depends(get_db)):
    if not _origin_ok(request):
        return JSONResponse({"error": "origin non ammessa"}, status_code=403)
    plain = mcp_auth.bearer_token(request.headers.get("authorization"))
    if not plain:
        return _unauth(request, "invalid_request")
    tok = mcp_auth.resolve_token(db, plain, ip=_client_ip(request))
    if tok is None:
        return _unauth(request)
    req_tid = getattr(request.state, "tenant_id", None)
    if req_tid is not None and tok.tenant_id != req_tid:
        return _unauth(request)
    user = (db.query(User).options(joinedload(User.role_obj))
            .filter(User.id == tok.user_id, User.is_active == True).first())  # noqa: E712
    if user is None:
        return _unauth(request)
    db.commit()   # last_used_at

    try:
        body = json.loads(await request.body() or b"null")
    except ValueError:
        return JSONResponse({"jsonrpc": "2.0", "id": None,
                             "error": {"code": -32700, "message": "JSON non valido"}}, status_code=400)

    from app.context import reset_tenant_id, set_tenant_id
    from app.services.mcp_server import handle
    ctx = set_tenant_id(tok.tenant_id)
    try:
        if isinstance(body, list):
            out = [r for r in (handle(db, user, m, server_version=_version()) for m in body) if r is not None]
            if not out:
                return Response(status_code=202)
            return JSONResponse(out)
        res = handle(db, user, body, server_version=_version())
    finally:
        reset_tenant_id(ctx)
    if res is None:
        return Response(status_code=202)
    return JSONResponse(res)


@router.get("/mcp")
@router.delete("/mcp")
async def mcp_no_stream():
    # niente stream SSE né sessioni: solo POST
    return Response(status_code=405, headers={"Allow": "POST"})


# ── metadati OAuth ────────────────────────────────────────────────────

@router.get("/.well-known/oauth-protected-resource")
@router.get("/.well-known/oauth-protected-resource/mcp")
async def protected_resource(request: Request):
    b = base_url(request)
    return JSONResponse({"resource": f"{b}/mcp", "authorization_servers": [b],
                         "bearer_methods_supported": ["header"], "resource_name": "Claqo",
                         "scopes_supported": ["claqo"]})


@router.get("/.well-known/oauth-authorization-server")
@router.get("/.well-known/oauth-authorization-server/mcp")
async def authorization_server(request: Request):
    b = base_url(request)
    return JSONResponse({
        "issuer": b,
        "authorization_endpoint": f"{b}/oauth/authorize",
        "token_endpoint": f"{b}/oauth/token",
        "registration_endpoint": f"{b}/oauth/register",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["none", "client_secret_post", "client_secret_basic"],
        "scopes_supported": ["claqo"],
    })


@router.post("/oauth/register")
async def oauth_register(request: Request, db: Session = Depends(get_db)):
    try:
        meta = await request.json()
    except ValueError:
        return JSONResponse({"error": "invalid_client_metadata"}, status_code=400)
    try:
        out = mcp_auth.register_client(db, meta if isinstance(meta, dict) else {})
    except mcp_auth.OAuthError as e:
        return JSONResponse({"error": e.error, "error_description": e.description}, status_code=400)
    db.commit()
    return JSONResponse(out, status_code=201, headers=_NO_STORE)


# ── autorizzazione (login Claqo + consenso) ──────────────────────────

_AUTH_KEYS = ("response_type", "client_id", "redirect_uri", "code_challenge", "code_challenge_method",
              "state", "scope", "resource")


def _auth_query(src) -> dict:
    return {k: src.get(k) for k in _AUTH_KEYS if src.get(k) is not None}


def _session_user(request: Request):
    """(utente, deve_fare_2FA) dal cookie di sessione Claqo."""
    from app.main import _resolve_user_from_token
    from app.services.security import role_requires_mfa
    user, info, _ = _resolve_user_from_token(request.cookies.get("access_token"), "GET", "/oauth/authorize")
    if user is None:
        return None, False
    req_tid = getattr(request.state, "tenant_id", None)
    if req_tid is not None and getattr(user, "tenant_id", None) not in (None, req_tid):
        return None, False
    need_mfa = info is not None and not info["mfa_verified"] and role_requires_mfa(user)
    return user, need_mfa


def _resume_path(q: dict) -> str:
    raw = base64.urlsafe_b64encode(urlencode(q).encode()).rstrip(b"=").decode()
    return f"/oauth/authorize/resume?r={raw}"


def _error_page(request: Request, message_key: str, status: int = 400) -> HTMLResponse:
    from app.main import templates
    return templates.TemplateResponse("pages/mcp_consent.html",
                                      {"request": request, "error_key": message_key, "app_version": _version()},
                                      status_code=status)


def _redirect_with(uri: str, params: dict) -> RedirectResponse:
    sep = "&" if urlparse(uri).query else "?"
    return RedirectResponse(uri + sep + urlencode({k: v for k, v in params.items() if v is not None}),
                            status_code=303)


@router.get("/oauth/authorize/resume")
async def oauth_authorize_resume(r: str = ""):
    try:
        qs = base64.urlsafe_b64decode(r + "=" * (-len(r) % 4)).decode()
    except (binascii.Error, UnicodeDecodeError):
        raise HTTPException(400, "Parametro non valido")
    return RedirectResponse(f"/oauth/authorize?{qs}", status_code=303)


@router.get("/oauth/authorize", response_class=HTMLResponse)
async def oauth_authorize(request: Request, db: Session = Depends(get_db)):
    q = _auth_query(request.query_params)
    try:
        client = mcp_auth.validate_authorize(db, q)
    except mcp_auth.OAuthError:
        return _error_page(request, "mcp.err_client")
    user, need_mfa = _session_user(request)
    if user is None:
        return RedirectResponse(f"/auth/login?next={_resume_path(q)}", status_code=303)
    if need_mfa:
        return RedirectResponse(f"/auth/mfa-required?next={_resume_path(q)}", status_code=303)
    from app.main import templates
    ts = int(now_utc().timestamp())
    return templates.TemplateResponse("pages/mcp_consent.html", {
        "request": request, "q": q, "ts": ts, "sig": mcp_auth.consent_signature(user.id, q, ts),
        "client_name": client.client_name or "Claude",
        "redirect_host": urlparse(q["redirect_uri"]).hostname,
        "user": user, "app_version": _version(),
    })


@router.post("/oauth/authorize")
async def oauth_authorize_post(request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    q = _auth_query(form)
    try:
        client = mcp_auth.validate_authorize(db, q)
    except mcp_auth.OAuthError:
        return _error_page(request, "mcp.err_client")
    user, need_mfa = _session_user(request)
    if user is None or need_mfa:
        return RedirectResponse(f"/auth/login?next={_resume_path(q)}", status_code=303)
    try:
        ts = int(form.get("ts") or 0)
    except ValueError:
        ts = 0
    if not mcp_auth.consent_valid(user.id, q, ts, form.get("sig") or ""):
        return _error_page(request, "mcp.err_expired")
    if form.get("decision") != "allow":
        return _redirect_with(q["redirect_uri"], {"error": "access_denied", "state": q.get("state")})
    code = mcp_auth.issue_code(db, user, client, q)
    from app.services.security import log_event
    log_event(db, "mcp_oauth_consent", tenant_id=user.tenant_id, user=user, request=request,
              detail=f"client={client.client_name or client.client_id}")
    db.commit()
    return _redirect_with(q["redirect_uri"], {"code": code, "state": q.get("state"),
                                              "iss": base_url(request)})


@router.post("/oauth/token")
async def oauth_token(request: Request, db: Session = Depends(get_db)):
    form = dict(await request.form())
    basic = None
    auth = request.headers.get("authorization") or ""
    if auth.lower().startswith("basic "):
        try:
            cid, _, sec = base64.b64decode(auth[6:]).decode().partition(":")
            basic = (cid, sec)
        except (binascii.Error, UnicodeDecodeError):
            basic = None
    try:
        out = mcp_auth.exchange(db, form, basic_auth=basic)
    except mcp_auth.OAuthError as e:
        db.commit()   # le revoche per riuso devono restare
        return JSONResponse({"error": e.error, "error_description": e.description},
                            status_code=e.status, headers=_NO_STORE)
    db.commit()
    return JSONResponse(out, headers=_NO_STORE)


# ── impostazioni: token personali, app collegate, estensione ─────────

def _me(request: Request, db: Session) -> User:
    u = getattr(request.state, "current_user", None)
    if u is None:
        raise HTTPException(401, "Non autenticato")
    return db.query(User).filter(User.id == u.id).first()


@settings_router.get("")
async def mcp_settings(request: Request, db: Session = Depends(get_db)):
    me = _me(request, db)
    b = base_url(request)
    return {"mcp_url": f"{b}/mcp", "public_base_url": settings.public_base_url,
            "https": b.startswith("https://"),
            "local_url": str(request.base_url).rstrip("/"),
            "tokens": mcp_auth.list_user_tokens(db, me)}


@settings_router.post("/tokens")
async def mcp_create_token(request: Request, label: str = Form("Claude Desktop"),
                           days: int = Form(mcp_auth.PAT_TTL_DAYS_DEFAULT), db: Session = Depends(get_db)):
    me = _me(request, db)
    try:
        plain, row = mcp_auth.create_pat(db, me, label, days)
    except ValueError as e:
        raise HTTPException(400, str(e))
    from app.services.security import log_event
    log_event(db, "mcp_token_created", tenant_id=me.tenant_id, user=me, request=request,
              detail=f"label={row.label}")
    db.commit()
    return {"token": plain, "id": row.id, "expires_at": row.expires_at}


@settings_router.delete("/tokens/{token_id}")
async def mcp_revoke_token(token_id: int, request: Request, db: Session = Depends(get_db)):
    me = _me(request, db)
    if not mcp_auth.revoke_for_user(db, me, token_id):
        raise HTTPException(404, "Token non trovato")
    from app.services.security import log_event
    log_event(db, "mcp_token_revoked", tenant_id=me.tenant_id, user=me, request=request,
              detail=f"id={token_id}")
    db.commit()
    return {"ok": True}


@settings_router.get("/extension.mcpb")
async def mcp_extension(request: Request, db: Session = Depends(get_db)):
    """Pacchetto dell'estensione locale per Claude Desktop / Cowork, con
    l'indirizzo di questo Claqo già proposto come predefinito."""
    _me(request, db)
    manifest = json.loads((EXTENSION_DIR / "manifest.json").read_text(encoding="utf-8"))
    manifest["version"] = _version().split("-")[0]
    manifest["user_config"]["claqo_url"]["default"] = str(request.base_url).rstrip("/")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        for f in sorted((EXTENSION_DIR / "server").rglob("*")):
            if f.is_file():
                z.write(f, f"server/{f.relative_to(EXTENSION_DIR / 'server').as_posix()}")
        icon = EXTENSION_DIR / "icon.png"
        if icon.exists():
            z.write(icon, "icon.png")
    return Response(buf.getvalue(), media_type="application/zip",
                    headers={"Content-Disposition": 'attachment; filename="claqo.mcpb"', **_NO_STORE})
