"""Router autenticazione — login, logout, profilo utente, MFA TOTP (v3.5.0-alpha.70.4).

v3.5.0-alpha.172.318 — sicurezza TPN (porting Frame MAM, fase 6): sessioni
lato server revocabili, blocco dopo troppi tentativi, codici 2FA non
riusabili, 2FA obbligatoria per ruolo, registro accessi. Logica in
app/services/security.py.
"""
from fastapi import APIRouter, Depends, HTTPException, Request, Form, Query
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session
from app.database import get_db
from app.services.auth import authenticate_user, create_access_token, hash_password
from app.services import security as sec
from app.services.rbac import current_user, has_permission
from app.models import User, UserRole, UserSession
from app.config import settings
import base64

router = APIRouter(prefix="/auth", tags=["auth"])


# v3.5.0-alpha.70.4 — token "pending MFA" temporaneo per il flow 2-step.
# Cookie short-lived (10 min) usato per identificare l'user che ha già
# superato la password ma deve ancora fornire OTP. Mai contiene token
# di accesso completo.
MFA_PENDING_COOKIE = "mfa_pending"
MFA_PENDING_MAX_AGE = 10 * 60

_REASON_MSG = {
    "idle": "Sessione chiusa per inattività: accedi di nuovo.",
    "expired": "Sessione scaduta: accedi di nuovo.",
    "admin": "Sessione chiusa dall'amministratore.",
    "disabled": "Account disattivato.",
    "password": "Password reimpostata: accedi di nuovo.",
}


def _safe_next(next_url: str) -> str:
    # v3.5.0-alpha.172.322 (pentest) — solo percorsi interni: niente //host,
    # /\host (alcuni browser lo leggono come //host), caratteri di controllo
    n = (next_url or "/dashboard").strip()
    if not n.startswith("/") or n[1:2] in ("/", "\\") or "\\" in n \
            or any(ord(c) < 32 or ord(c) == 127 for c in n):
        return "/dashboard"
    return n


def _set_session_cookie(resp, token: str, hours: int):
    resp.set_cookie(
        key="access_token", value=token, httponly=True, max_age=hours * 3600,
        samesite="lax", secure=(settings.app_env == "production"),  # α.172.172 — HTTPS-only in prod
    )


def _db_user(db: Session, user: User) -> User:
    """L'utente di request.state viene da un'altra sessione DB: per
    modificarlo va ricaricato in quella della richiesta."""
    u = db.get(User, user.id)
    if not u:
        raise HTTPException(401, "Utente non trovato")
    return u


def _start_session(db: Session, request: Request, user: User, target: str, *, method: str, mfa: bool):
    s = sec.open_session(db, user, request, method=method, mfa_verified=mfa)
    sec.log_event(db, "login_ok", tenant_id=user.tenant_id, user=user, email=user.email.lower(),
                  request=request, method=method)
    pol = sec.get_policy(db, user.tenant_id)
    db.commit()
    # ruolo con 2FA obbligatoria ma 2FA non ancora configurata → configurazione
    if sec.role_requires_mfa(user) and not mfa:
        target = f"/auth/mfa-required?next={target}"
    resp = RedirectResponse(url=target, status_code=303)
    _set_session_cookie(resp, sec.session_token(user, s), pol["session_hours"])
    resp.delete_cookie(MFA_PENDING_COOKIE)
    return resp


# v3.5.0-alpha.172.320 — esiti dell'accesso con Google (?gerr=…), tradotti
# lato client con la chiave auth.gerr.<codice>
_GERR_MSG = {
    "disabled": "L'accesso con Google non è attivo.",
    "cancelled": "Accesso con Google annullato.",
    "state": "Richiesta non valida: riprova dalla pagina di accesso.",
    "expired": "Richiesta scaduta: riprova.",
    "exchange": "Google non ha risposto: riprova fra poco.",
    "token": "Risposta di Google non valida: riprova.",
    "unverified": "L'email dell'account Google non è verificata.",
    "domain": "Usa l'account Google aziendale.",
    "no_user": "Nessun utente Claqo con questa email: chiedi all'amministratore.",
    "disabled_account": "Account disattivato.",
    "other_account": "Questo utente è collegato a un altro account Google.",
    "already_linked": "Questo account Google è già collegato a un altro utente.",
}


def login_context(db: Session, request: Request) -> dict:
    from app.context import current_tenant_id
    from app.services import google_login as gl
    tid = getattr(request.state, "tenant_id", None) or current_tenant_id()
    sso = sec.get_sso(db, tid)
    google = bool(sso["google_enabled"] and gl.is_configured())
    return {"google_login": google, "password_admin_only": google and sso["password_login"] == "admins"}


@router.get("/login", response_class=HTMLResponse)
async def login_page(request: Request, next_url: str = Query("/dashboard", alias="next"),
                     reason: str = Query(""), gerr: str = Query(""), db: Session = Depends(get_db)):
    from app.main import templates
    ctx = {"request": request, "next": next_url, "info": _REASON_MSG.get(reason), **login_context(db, request)}
    if gerr in _GERR_MSG:
        ctx.update(error=_GERR_MSG[gerr], error_key=f"auth.gerr.{gerr}")
    return templates.TemplateResponse("pages/login.html", ctx)


@router.post("/login")
async def login(
    request: Request,
    email: str = Form(...),
    password: str = Form(...),
    db: Session = Depends(get_db),
):
    from app.main import templates
    # Leggiamo `next` direttamente dal form: in FastAPI usare Form(alias="next")
    # con un parametro Python rinominato non sempre funziona se il nome desiderato
    # collide con un builtin. Il path è pochi byte di body, lo prendiamo a mano.
    form = await request.form()
    next_url = (form.get("next") or "/dashboard").strip()
    from app.context import current_tenant_id
    request_tid = getattr(request.state, "tenant_id", None)
    log_tid = request_tid or current_tenant_id()
    em = (email or "").strip().lower()

    def fail(msg: str, code: int = 401, key: str = ""):
        return templates.TemplateResponse(
            "pages/login.html",
            {"request": request, "error": msg, "error_key": key, "next": next_url, "email": email,
             **login_context(db, request)}, status_code=code)

    # v3.5.0-alpha.172.318 — troppi tentativi falliti: blocco temporaneo
    if sec.password_locked(db, log_tid, em):
        sec.log_event(db, "login_locked", tenant_id=log_tid, email=em, request=request, method="password")
        db.commit()
        return fail(f"Troppi tentativi falliti: riprova fra {sec.PWD_LOCK_MINUTES} minuti.", 429)

    # v3.5.0-alpha.101 R-MT1 — Scope autenticazione al tenant corrente
    user = authenticate_user(db, email, password, tenant_id=request_tid)
    if not user or not user.is_active:
        sec.log_event(db, "login_failed", tenant_id=log_tid, user=user, email=em, request=request,
                      method="password", detail="account disattivato" if user else None)
        db.commit()
        return fail("Email o password non corretti")
    # v3.5.0-alpha.172.320 — "solo Google": password riservata agli amministratori
    if not sec.password_login_allowed(db, user):
        sec.log_event(db, "login_failed", tenant_id=log_tid, user=user, email=em, request=request,
                      method="password", detail="password disattivata: accesso solo con Google")
        db.commit()
        return fail("Accedi con il tuo account Google aziendale.", 403, "auth.google_only")
    target = _safe_next(next_url)
    # v3.5.0-alpha.70.4 — MFA TOTP gate: password OK → step intermedio con
    # cookie "mfa_pending" (short-lived). Niente access_token finché OTP OK.
    if user.mfa_enabled:
        pending_token = create_access_token({
            "sub": user.email, "tid": user.tenant_id, "mfa_pending": True,
        })
        resp = RedirectResponse(url=f"/auth/mfa-challenge?next={target}", status_code=303)
        resp.set_cookie(
            key=MFA_PENDING_COOKIE, value=pending_token, httponly=True,
            max_age=MFA_PENDING_MAX_AGE, samesite="lax",
            secure=(settings.app_env == "production"),
        )
        return resp
    return _start_session(db, request, user, target, method="password", mfa=False)


# ── MFA TOTP (v3.5.0-alpha.70.4) ──────────────────────────────────────

def _resolve_mfa_pending_user(request: Request, db: Session) -> User:
    """Decodifica cookie mfa_pending e ritorna l'user. 401 se invalido."""
    from app.services.auth import decode_token
    token = request.cookies.get(MFA_PENDING_COOKIE)
    if not token:
        raise HTTPException(401, "Nessun pending MFA")
    payload = decode_token(token)
    if not payload or not payload.get("mfa_pending") or not payload.get("sub"):
        raise HTTPException(401, "Token MFA pending invalido")
    q = db.query(User).filter(User.email == payload["sub"], User.is_active == True)  # noqa: E712
    if payload.get("tid") is not None:
        q = q.filter(User.tenant_id == int(payload["tid"]))
    user = q.first()
    if not user:
        raise HTTPException(401, "User non trovato")
    return user


@router.get("/mfa-challenge", response_class=HTMLResponse)
async def mfa_challenge_page(
    request: Request,
    next_url: str = Query("/dashboard", alias="next"),
    db: Session = Depends(get_db),
):
    from app.main import templates
    try:
        user = _resolve_mfa_pending_user(request, db)
    except HTTPException:
        return RedirectResponse(url="/auth/login", status_code=303)
    return templates.TemplateResponse(
        "pages/mfa_challenge.html",
        {"request": request, "next": next_url, "email": user.email},
    )


@router.post("/mfa-verify")
async def mfa_verify(
    request: Request,
    otp: str = Form(...),
    db: Session = Depends(get_db),
):
    from app.main import templates
    form = await request.form()
    next_url = (form.get("next") or "/dashboard").strip()
    try:
        user = _resolve_mfa_pending_user(request, db)
    except HTTPException:
        return RedirectResponse(url="/auth/login", status_code=303)

    def again(msg: str, code: int = 401):
        return templates.TemplateResponse(
            "pages/mfa_challenge.html",
            {"request": request, "next": next_url, "email": user.email, "error": msg}, status_code=code)

    if sec.otp_locked(db, user.tenant_id, user):
        sec.log_event(db, "mfa_locked", tenant_id=user.tenant_id, user=user, request=request, method="2fa")
        db.commit()
        return again(f"Troppi codici errati: riprova fra {sec.OTP_LOCK_MINUTES} minuti.", 429)
    if not sec.verify_otp_once(user, otp):
        sec.log_event(db, "mfa_failed", tenant_id=user.tenant_id, user=user, request=request, method="2fa")
        db.commit()
        return again("Codice non valido o già usato")
    sec.log_event(db, "mfa_ok", tenant_id=user.tenant_id, user=user, request=request, method="2fa")
    # v3.5.0-alpha.172.320 — primo passaggio fatto con Google o con password
    from app.services.auth import decode_token
    first = (decode_token(request.cookies.get(MFA_PENDING_COOKIE) or "") or {}).get("m")
    method = "google+2fa" if first == "google" else "password+2fa"
    return _start_session(db, request, user, _safe_next(next_url), method=method, mfa=True)


@router.get("/mfa-required", response_class=HTMLResponse)
async def mfa_required_page(request: Request, next_url: str = Query("/dashboard", alias="next")):
    """Ruolo con 2FA obbligatoria: configurazione (o verifica) prima di
    poter usare Claqo."""
    from app.main import templates
    user = getattr(request.state, "current_user", None)
    if not user:
        return RedirectResponse(url="/auth/login", status_code=303)
    return templates.TemplateResponse("pages/mfa_required.html", {
        "request": request, "next": _safe_next(next_url), "email": user.email,
        "mfa_enabled": bool(user.mfa_enabled)})


def _current_session(request: Request, db: Session):
    sid = getattr(request.state, "session_sid", None)
    return db.query(UserSession).filter(UserSession.sid == sid).first() if sid else None


@router.post("/api/mfa/verify-session")
async def mfa_verify_session(request: Request, otp: str = Form(...), db: Session = Depends(get_db),
                             user: User = Depends(current_user)):
    """2FA già configurata ma sessione non ancora verificata (es. il ruolo è
    diventato "2FA obbligatoria" dopo il login): verifica il codice."""
    u = _db_user(db, user)
    s = _current_session(request, db)
    if not s:
        raise HTTPException(401, "Sessione non trovata")
    if sec.otp_locked(db, u.tenant_id, u):
        sec.log_event(db, "mfa_locked", tenant_id=u.tenant_id, user=u, request=request, method="2fa")
        db.commit()
        raise HTTPException(429, f"Troppi codici errati: riprova fra {sec.OTP_LOCK_MINUTES} minuti")
    if not sec.verify_otp_once(u, otp):
        sec.log_event(db, "mfa_failed", tenant_id=u.tenant_id, user=u, request=request, method="2fa")
        db.commit()
        raise HTTPException(400, "Codice non valido o già usato")
    s.mfa_verified = True
    s.method = "password+2fa"
    sec.log_event(db, "mfa_ok", tenant_id=u.tenant_id, user=u, request=request, method="2fa")
    db.commit()
    return {"ok": True}


@router.get("/api/mfa/status")
async def mfa_status(request: Request, user: User = Depends(current_user)):
    return {
        "mfa_enabled": bool(user.mfa_enabled),
        "mfa_enabled_at": (
            str(user.mfa_enabled_at)[:19] if user.mfa_enabled_at else None
        ),
        "has_pending_secret": bool(
            user.mfa_secret_encrypted and not user.mfa_enabled
        ),
        "mfa_required": sec.role_requires_mfa(user),
    }


@router.post("/api/mfa/setup")
async def mfa_setup(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    """Genera nuovo secret + QR. Salva encrypted ma mfa_enabled=False
    finché verify-setup non riesce. Se già enabled, 409 (disabilita prima)."""
    u = _db_user(db, user)
    if u.mfa_enabled:
        raise HTTPException(409, "MFA già attivo. Disattivalo prima per rigenerare.")
    from app.services.mfa import setup_user_mfa
    secret, png_bytes, uri = setup_user_mfa(u)
    u.mfa_last_step = None
    db.commit()
    return {
        "secret": secret,  # mostrato all'utente per fallback manuale
        "qr_png_base64": base64.b64encode(png_bytes).decode("ascii"),
        "provisioning_uri": uri,
    }


@router.post("/api/mfa/verify-setup")
async def mfa_verify_setup(
    request: Request,
    otp: str = Form(...),
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    """Verifica primo OTP. Se OK → mfa_enabled=True e la sessione corrente
    risulta verificata (sblocca i ruoli con 2FA obbligatoria)."""
    u = _db_user(db, user)
    if u.mfa_enabled:
        return {"ok": True, "already_enabled": True}
    if sec.otp_locked(db, u.tenant_id, u):
        raise HTTPException(429, f"Troppi codici errati: riprova fra {sec.OTP_LOCK_MINUTES} minuti")
    if not u.mfa_secret_encrypted or not sec.verify_otp_once(u, otp):
        sec.log_event(db, "mfa_failed", tenant_id=u.tenant_id, user=u, request=request, method="2fa-setup")
        db.commit()
        raise HTTPException(400, "Codice OTP non valido")
    from app.services.clock import now_utc
    u.mfa_enabled = True
    u.mfa_enabled_at = now_utc()
    s = _current_session(request, db)
    if s:
        s.mfa_verified = True
        s.method = "password+2fa"
    sec.log_event(db, "mfa_enabled", tenant_id=u.tenant_id, user=u, request=request)
    db.commit()
    return {"ok": True, "mfa_enabled": True}


@router.post("/api/mfa/disable")
async def mfa_disable(
    request: Request,
    otp: str = Form(...),
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    """Disabilita MFA. Richiede OTP attivo per conferma. Non consentito se
    il ruolo la richiede."""
    u = _db_user(db, user)
    if not u.mfa_enabled:
        return {"ok": True, "not_enabled": True}
    if sec.role_requires_mfa(u):
        raise HTTPException(400, "Il tuo ruolo richiede la verifica in due passaggi")
    from app.services.mfa import disable_mfa as _disable
    if not _disable(u, otp):
        raise HTTPException(400, "Codice OTP non valido")
    sec.log_event(db, "mfa_disabled", tenant_id=u.tenant_id, user=u, request=request)
    db.commit()
    return {"ok": True, "mfa_enabled": False}


# ── Sessione: stato e "Resta collegato" ──────────────────────

@router.get("/api/session/status")
async def session_status(request: Request, db: Session = Depends(get_db),
                         user: User = Depends(current_user)):
    s = _current_session(request, db)
    if not s:
        return {"enforced": False}
    return {"enforced": True, **sec.session_status(db, s)}


@router.post("/api/session/activity")
async def session_activity(request: Request, db: Session = Depends(get_db),
                           user: User = Depends(current_user)):
    s = _current_session(request, db)
    if s:
        sec.touch_activity(db, s)
        return {"ok": True, **sec.session_status(db, s)}
    return {"ok": True, "enforced": False}


@router.get("/logout")
async def logout(request: Request, db: Session = Depends(get_db)):
    # v3.5.0-alpha.172.322 (pentest) — un sito esterno non può chiudere la
    # sessione con un link (CSRF): il browser segnala la provenienza
    if (request.headers.get("sec-fetch-site") or "").lower() == "cross-site":
        return RedirectResponse(url="/dashboard", status_code=303)
    s = _current_session(request, db)
    user = getattr(request.state, "current_user", None)
    if s:
        sec.revoke(db, s, "logout")
    if user:
        sec.log_event(db, "logout", tenant_id=user.tenant_id, user=user, request=request)
    db.commit()
    resp = RedirectResponse(url="/auth/login", status_code=303)
    resp.delete_cookie("access_token")
    return resp


# ── API JSON ──────────────────────────────────────────────────────────

@router.post("/api/users", tags=["users"])
async def create_user(
    email: str = Form(...),
    full_name: str = Form(...),
    password: str = Form(...),
    role: UserRole = Form(UserRole.staff),
    db: Session = Depends(get_db),
    me: User = Depends(current_user),
):
    # v3.5.0-alpha.172.318 — era raggiungibile senza login (/auth/ è pubblico):
    # chiunque poteva creare un utente, anche admin. Ora serve manage_users.
    if not has_permission(me, "manage_users"):
        raise HTTPException(403, "Permesso 'manage_users' richiesto")
    existing = db.query(User).filter(User.email == email).first()
    if existing:
        raise HTTPException(status_code=400, detail="Email già registrata")
    user = User(
        tenant_id=me.tenant_id,
        email=email,
        full_name=full_name,
        hashed_password=hash_password(password),
        role=role,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return {"id": user.id, "email": user.email, "role": user.role}
