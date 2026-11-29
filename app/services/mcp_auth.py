"""α.172.334 — Autenticazione del connettore MCP di Claqo.

Due modi di entrare, entrambi legati a un utente Claqo (stessi permessi):

1. **OAuth 2.1** per l'app Claude (connettore personalizzato su web, desktop e
   mobile; account personali Pro/Max e Team): registrazione dinamica del
   client (RFC 7591), login Claqo + consenso, codice con PKCE S256, token di
   accesso di 1 ora e refresh di 30 giorni ruotato a ogni uso. Il riuso di un
   refresh già usato revoca l'intera famiglia (furto del token).
2. **Token personale** ("pat") per l'estensione locale di Claude Desktop /
   Cowork, creato dall'utente in Impostazioni → Connettore Claude.

Prefisso dei token `mcp_`: diverso da `clq_` delle chiavi API di
integrazione, che il middleware gestisce a parte. Su DB solo SHA-256.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from datetime import timedelta
from typing import Optional
from urllib.parse import urlparse

from sqlalchemy.orm import Session

from app.config import settings
from app.models.models import McpAuthCode, McpOAuthClient, McpToken, User
from app.services.clock import now_utc

PREFIX = "mcp_"
ACCESS_TTL = timedelta(hours=1)
REFRESH_TTL = timedelta(days=30)
CODE_TTL = timedelta(minutes=10)
PAT_TTL_DAYS_DEFAULT = 90
PAT_MAX_PER_USER = 10


class OAuthError(Exception):
    """Errore OAuth con codice RFC 6749 (`invalid_grant`, ...)."""

    def __init__(self, error: str, description: str = "", status: int = 400):
        super().__init__(description or error)
        self.error, self.description, self.status = error, description, status


def _hash(v: str) -> str:
    return hashlib.sha256(v.encode()).hexdigest()


def _new_secret(kind: str) -> str:
    tag = {"pat": "p", "access": "a", "refresh": "r", "code": "c"}.get(kind, "x")
    return f"{PREFIX}{tag}_{secrets.token_urlsafe(32)}"


def bearer_token(authorization: Optional[str]) -> Optional[str]:
    if not authorization:
        return None
    scheme, _, value = authorization.strip().partition(" ")
    value = value.strip()
    if scheme.lower() != "bearer" or not value.startswith(PREFIX):
        return None
    return value


# ── token ─────────────────────────────────────────────────────────────

def _issue(db: Session, user: User, kind: str, *, ttl: Optional[timedelta], label=None,
           client_id=None, family_id=None, resource=None) -> tuple[str, McpToken]:
    plain = _new_secret(kind)
    row = McpToken(tenant_id=getattr(user, "tenant_id", 1) or 1, user_id=user.id, kind=kind,
                   token_hash=_hash(plain), token_prefix=plain[:12], label=label,
                   client_id=client_id, family_id=family_id, resource=resource,
                   expires_at=(now_utc() + ttl) if ttl else None)
    db.add(row)
    db.flush()
    return plain, row


def create_pat(db: Session, user: User, label: str, days: Optional[int] = PAT_TTL_DAYS_DEFAULT) -> tuple[str, McpToken]:
    active = db.query(McpToken).filter(McpToken.user_id == user.id, McpToken.kind == "pat",
                                       McpToken.revoked_at.is_(None)).count()
    if active >= PAT_MAX_PER_USER:
        raise ValueError(f"Massimo {PAT_MAX_PER_USER} token personali attivi: revocane uno.")
    days = max(1, min(int(days or PAT_TTL_DAYS_DEFAULT), 365))
    return _issue(db, user, "pat", ttl=timedelta(days=days), label=(label or "Claude Desktop")[:120])


def resolve_token(db: Session, plain: str, *, ip: Optional[str] = None) -> Optional[McpToken]:
    """Token valido (pat o access) per chiamare /mcp, altrimenti None."""
    row = db.query(McpToken).filter(McpToken.token_hash == _hash(plain)).first()
    if row is None or row.kind not in ("pat", "access") or row.revoked_at is not None:
        return None
    if row.expires_at and row.expires_at < now_utc():
        return None
    row.last_used_at, row.last_used_ip = now_utc(), (ip or "")[:64] or None
    return row


def list_user_tokens(db: Session, user: User) -> list[dict]:
    """Token personali attivi e app collegate via OAuth (una riga per famiglia)."""
    now = now_utc()
    out = []
    pats = db.query(McpToken).filter(McpToken.user_id == user.id, McpToken.kind == "pat",
                                     McpToken.revoked_at.is_(None)).order_by(McpToken.id.desc()).all()
    for t in pats:
        out.append({"id": t.id, "kind": "pat", "label": t.label, "prefix": t.token_prefix,
                    "created_at": t.created_at, "expires_at": t.expires_at,
                    "expired": bool(t.expires_at and t.expires_at < now),
                    "last_used_at": t.last_used_at})
    refresh = db.query(McpToken).filter(McpToken.user_id == user.id, McpToken.kind == "refresh",
                                        McpToken.revoked_at.is_(None), McpToken.used_at.is_(None),
                                        McpToken.expires_at > now).order_by(McpToken.id.desc()).all()
    names = {c.client_id: c.client_name for c in db.query(McpOAuthClient).filter(
        McpOAuthClient.client_id.in_([r.client_id for r in refresh] or [""])).all()}
    seen = set()
    for r in refresh:
        if r.family_id in seen:
            continue
        seen.add(r.family_id)
        last = (db.query(McpToken.last_used_at).filter(McpToken.family_id == r.family_id,
                                                         McpToken.kind == "access")
                .order_by(McpToken.last_used_at.desc()).first())
        out.append({"id": r.id, "kind": "oauth", "label": names.get(r.client_id) or "App Claude",
                    "prefix": None, "created_at": r.created_at, "expires_at": r.expires_at,
                    "expired": False, "last_used_at": last[0] if last else None})
    return out


def revoke_for_user(db: Session, user: User, token_id: int) -> bool:
    row = db.query(McpToken).filter(McpToken.id == token_id, McpToken.user_id == user.id).first()
    if row is None:
        return False
    now = now_utc()
    if row.family_id:
        for t in db.query(McpToken).filter(McpToken.family_id == row.family_id,
                                           McpToken.revoked_at.is_(None)).all():
            t.revoked_at = now
    else:
        row.revoked_at = now
    return True


# ── OAuth: client, codici, scambio ────────────────────────────────────

def _redirect_allowed(uri: str) -> bool:
    try:
        u = urlparse(uri)
    except Exception:
        return False
    if u.fragment or not u.hostname:
        return False
    host = u.hostname.lower()
    if host in ("localhost", "127.0.0.1"):
        return u.scheme in ("http", "https")
    allowed = [h.strip().lower() for h in (settings.mcp_redirect_hosts or "").split(",") if h.strip()]
    return u.scheme == "https" and any(host == h or host.endswith("." + h) for h in allowed)


def register_client(db: Session, meta: dict) -> dict:
    uris = meta.get("redirect_uris") or []
    if not isinstance(uris, list) or not uris or not all(isinstance(u, str) for u in uris):
        raise OAuthError("invalid_redirect_uri", "redirect_uris obbligatorio")
    bad = [u for u in uris if not _redirect_allowed(u)]
    if bad:
        raise OAuthError("invalid_redirect_uri", f"redirect non ammesso: {bad[0]}")
    method = meta.get("token_endpoint_auth_method") or "none"
    if method not in ("none", "client_secret_post", "client_secret_basic"):
        raise OAuthError("invalid_client_metadata", "token_endpoint_auth_method non supportato")
    client_id = "mcpc_" + secrets.token_urlsafe(16)
    secret = secrets.token_urlsafe(32) if method != "none" else None
    row = McpOAuthClient(client_id=client_id, client_secret_hash=_hash(secret) if secret else None,
                         client_name=(str(meta.get("client_name") or "") or None) and str(meta["client_name"])[:200],
                         redirect_uris=uris, auth_method=method)
    db.add(row)
    db.flush()
    out = {"client_id": client_id, "client_id_issued_at": int(now_utc().timestamp()),
           "redirect_uris": uris, "token_endpoint_auth_method": method,
           "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"]}
    if row.client_name:
        out["client_name"] = row.client_name
    if secret:
        out["client_secret"] = secret
        out["client_secret_expires_at"] = 0
    return out


def get_client(db: Session, client_id: Optional[str]) -> Optional[McpOAuthClient]:
    if not client_id:
        return None
    return db.query(McpOAuthClient).filter(McpOAuthClient.client_id == client_id).first()


def validate_authorize(db: Session, q: dict) -> McpOAuthClient:
    """Controlla i parametri di /oauth/authorize. Gli errori sul client o sul
    redirect NON vanno rimandati al redirect (potrebbe essere di un altro)."""
    client = get_client(db, q.get("client_id"))
    if client is None:
        raise OAuthError("invalid_client", "Client sconosciuto")
    if q.get("redirect_uri") not in (client.redirect_uris or []):
        raise OAuthError("invalid_request", "redirect_uri non registrato per questo client")
    if q.get("response_type") != "code":
        raise OAuthError("unsupported_response_type", "Solo response_type=code")
    if not q.get("code_challenge") or (q.get("code_challenge_method") or "") != "S256":
        raise OAuthError("invalid_request", "PKCE S256 obbligatorio")
    return client


def issue_code(db: Session, user: User, client: McpOAuthClient, q: dict) -> str:
    plain = _new_secret("code")
    db.add(McpAuthCode(code_hash=_hash(plain), client_id=client.client_id, user_id=user.id,
                       tenant_id=getattr(user, "tenant_id", 1) or 1,
                       redirect_uri=q["redirect_uri"], code_challenge=q["code_challenge"],
                       resource=(q.get("resource") or None), scope=(q.get("scope") or None),
                       expires_at=now_utc() + CODE_TTL))
    client.last_used_at = now_utc()
    db.flush()
    return plain


def _pkce_ok(verifier: str, challenge: str) -> bool:
    digest = hashlib.sha256((verifier or "").encode()).digest()
    calc = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
    return hmac.compare_digest(calc, challenge or "")


def _check_client_secret(client: McpOAuthClient, secret: Optional[str]) -> None:
    if client.auth_method == "none":
        return
    if not secret or not client.client_secret_hash or not hmac.compare_digest(_hash(secret), client.client_secret_hash):
        raise OAuthError("invalid_client", "Credenziali del client non valide", status=401)


def _token_response(db: Session, user: User, client_id: str, family: str, resource) -> dict:
    access, _ = _issue(db, user, "access", ttl=ACCESS_TTL, client_id=client_id, family_id=family,
                       resource=resource)
    refresh, _ = _issue(db, user, "refresh", ttl=REFRESH_TTL, client_id=client_id, family_id=family,
                        resource=resource)
    return {"access_token": access, "token_type": "Bearer", "expires_in": int(ACCESS_TTL.total_seconds()),
            "refresh_token": refresh, "scope": "claqo"}


def exchange(db: Session, form: dict, *, basic_auth: Optional[tuple[str, str]] = None) -> dict:
    """/oauth/token: authorization_code (con PKCE) o refresh_token (ruotato)."""
    client_id = form.get("client_id") or (basic_auth[0] if basic_auth else None)
    secret = form.get("client_secret") or (basic_auth[1] if basic_auth else None)
    client = get_client(db, client_id)
    if client is None:
        raise OAuthError("invalid_client", "Client sconosciuto", status=401)
    _check_client_secret(client, secret)
    grant = form.get("grant_type")
    now = now_utc()

    if grant == "authorization_code":
        code = db.query(McpAuthCode).filter(McpAuthCode.code_hash == _hash(form.get("code") or "")).first()
        if code is None or code.client_id != client.client_id:
            raise OAuthError("invalid_grant", "Codice non valido")
        if code.used_at is not None:
            # codice riusato: revoca ciò che ne è nato
            for t in db.query(McpToken).filter(McpToken.family_id == f"code:{code.id}").all():
                t.revoked_at = now
            raise OAuthError("invalid_grant", "Codice già usato")
        if code.expires_at < now:
            raise OAuthError("invalid_grant", "Codice scaduto")
        if form.get("redirect_uri") != code.redirect_uri:
            raise OAuthError("invalid_grant", "redirect_uri diverso da quello dell'autorizzazione")
        if not _pkce_ok(form.get("code_verifier") or "", code.code_challenge):
            raise OAuthError("invalid_grant", "PKCE non valido")
        code.used_at = now
        user = db.query(User).filter(User.id == code.user_id, User.is_active == True).first()  # noqa: E712
        if user is None:
            raise OAuthError("invalid_grant", "Utente non attivo")
        client.last_used_at = now
        return _token_response(db, user, client.client_id, f"code:{code.id}",
                               form.get("resource") or code.resource)

    if grant == "refresh_token":
        row = db.query(McpToken).filter(McpToken.token_hash == _hash(form.get("refresh_token") or ""),
                                        McpToken.kind == "refresh").first()
        if row is None or row.client_id != client.client_id or row.revoked_at is not None:
            raise OAuthError("invalid_grant", "Refresh token non valido")
        if row.used_at is not None:
            # riuso di un refresh già ruotato: probabile furto → revoca la famiglia
            for t in db.query(McpToken).filter(McpToken.family_id == row.family_id).all():
                t.revoked_at = now
            raise OAuthError("invalid_grant", "Refresh token già usato")
        if row.expires_at and row.expires_at < now:
            raise OAuthError("invalid_grant", "Refresh token scaduto")
        user = db.query(User).filter(User.id == row.user_id, User.is_active == True).first()  # noqa: E712
        if user is None:
            raise OAuthError("invalid_grant", "Utente non attivo")
        row.used_at = now
        client.last_used_at = now
        return _token_response(db, user, client.client_id, row.family_id, row.resource)

    raise OAuthError("unsupported_grant_type", "grant_type non supportato")


# ── consenso: firma del modulo (anti-CSRF) ────────────────────────────

def consent_signature(user_id: int, q: dict, ts: int) -> str:
    raw = "|".join([str(user_id), q.get("client_id") or "", q.get("redirect_uri") or "",
                    q.get("code_challenge") or "", q.get("state") or "", str(ts)])
    return hmac.new(settings.secret_key.encode(), raw.encode(), hashlib.sha256).hexdigest()


def consent_valid(user_id: int, q: dict, ts: int, sig: str) -> bool:
    if abs(int(now_utc().timestamp()) - int(ts)) > 600:
        return False
    return hmac.compare_digest(consent_signature(user_id, q, ts), sig or "")
