"""Accesso con Google (OpenID Connect) — v3.5.0-alpha.172.320.

Usa lo stesso client OAuth Google di calendario/Gmail
(GOOGLE_OAUTH_CLIENT_ID / GOOGLE_OAUTH_CLIENT_SECRET) con un redirect
dedicato: {OAUTH_REDIRECT_BASE_URL}/auth/google/callback, da aggiungere fra
gli "URI di reindirizzamento autorizzati" in Google Cloud Console.

Scope minimi (openid email profile): nessun accesso a posta, Drive o
calendario. Quelli restano opt-in dal profilo (app/routers/oauth.py).

Sicurezza:
- `state` firmato HMAC con scadenza (10 min) e legato al browser: contiene
  l'hash di un valore casuale salvato in un cookie httponly. Un link di
  login preparato da altri non funziona nel browser della vittima.
- id_token ricevuto direttamente dal token endpoint Google via HTTPS
  (OIDC Core §3.1.3.7: in questo caso la firma non va riverificata);
  si controllano comunque iss, aud, exp, email_verified e dominio (`hd`).
- Si entra solo con un utente Claqo già esistente e attivo: nessuna
  creazione automatica (personale e accessi li gestisce Claqo).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
import urllib.parse
from typing import Optional

from app.config import settings
from app.services import oauth_providers as oauth

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
ISSUERS = ("https://accounts.google.com", "accounts.google.com")
SCOPES = "openid email profile"
STATE_TTL = 600
BIND_COOKIE = "g_login_bind"


class GoogleLoginError(Exception):
    """`code` è una chiave breve mostrata sulla pagina di login."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(detail or code)
        self.code = code
        self.detail = detail


def is_configured() -> bool:
    return oauth.is_configured("google")


def redirect_uri() -> str:
    return f"{oauth._redirect_base_url()}/auth/google/callback"


def _sign(b64: str) -> str:
    return hmac.new((settings.secret_key or "").encode(), b64.encode(), hashlib.sha256).hexdigest()


def _bind_hash(bind: str) -> str:
    return hashlib.sha256(("g-login:" + bind).encode()).hexdigest()[:32]


def make_state(*, purpose: str, tenant_id: int, next_url: str = "/dashboard",
               user_id: Optional[int] = None) -> tuple[str, str]:
    """Ritorna (state, bind): `bind` va nel cookie BIND_COOKIE."""
    bind = secrets.token_urlsafe(24)
    payload = {"p": purpose, "t": tenant_id, "n": next_url, "u": user_id,
               "b": _bind_hash(bind), "e": int(time.time()) + STATE_TTL}
    b64 = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode()).rstrip(b"=").decode()
    return f"{b64}.{_sign(b64)}", bind


def verify_state(state: Optional[str], bind: Optional[str]) -> dict:
    if not state or "." not in state or not bind:
        raise GoogleLoginError("state")
    b64, _, sig = state.partition(".")
    if not hmac.compare_digest(sig, _sign(b64)):
        raise GoogleLoginError("state")
    try:
        data = json.loads(base64.urlsafe_b64decode((b64 + "=" * (-len(b64) % 4)).encode()).decode())
    except Exception:
        raise GoogleLoginError("state")
    if int(data.get("e", 0)) < int(time.time()):
        raise GoogleLoginError("expired")
    if not hmac.compare_digest(str(data.get("b", "")), _bind_hash(bind)):
        raise GoogleLoginError("state")
    if data.get("p") not in ("login", "link"):
        raise GoogleLoginError("state")
    return data


def authorization_url(state: str, *, domains: list[str], login_hint: Optional[str] = None) -> str:
    params = {
        "client_id": os.getenv("GOOGLE_OAUTH_CLIENT_ID", ""),
        "redirect_uri": redirect_uri(),
        "response_type": "code",
        "scope": SCOPES,
        "state": state,
        "prompt": "select_account",
    }
    # `hd` filtra la scelta account sul dominio aziendale (solo un aiuto
    # per l'utente: il controllo vero è sul claim hd dell'id_token).
    if len(domains) == 1:
        params["hd"] = domains[0]
    if login_hint:
        params["login_hint"] = login_hint
    return AUTH_URL + "?" + urllib.parse.urlencode(params)


def exchange_code(code: str) -> dict:
    return oauth._http_post(TOKEN_URL, {
        "client_id": os.getenv("GOOGLE_OAUTH_CLIENT_ID", ""),
        "client_secret": os.getenv("GOOGLE_OAUTH_CLIENT_SECRET", ""),
        "code": code,
        "redirect_uri": redirect_uri(),
        "grant_type": "authorization_code",
    })


def _jwt_claims(id_token: str) -> dict:
    try:
        part = id_token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode((part + "=" * (-len(part) % 4)).encode()).decode())
    except Exception:
        raise GoogleLoginError("token")


def identity_from_token_response(tok: dict, *, domains: list[str]) -> dict:
    """Valida l'id_token e ritorna {sub, email, name, hd}."""
    if not isinstance(tok, dict) or not tok.get("id_token"):
        raise GoogleLoginError("token", str(tok.get("error_description") or tok.get("error") or "")
                               if isinstance(tok, dict) else "")
    c = _jwt_claims(tok["id_token"])
    if c.get("iss") not in ISSUERS:
        raise GoogleLoginError("token", "iss")
    aud = c.get("aud")
    cid = os.getenv("GOOGLE_OAUTH_CLIENT_ID", "")
    if not cid or (aud != cid and not (isinstance(aud, list) and cid in aud)):
        raise GoogleLoginError("token", "aud")
    if int(c.get("exp", 0)) < int(time.time()):
        raise GoogleLoginError("token", "exp")
    sub, email = str(c.get("sub") or ""), str(c.get("email") or "").strip().lower()
    if not sub or not email or c.get("email_verified") not in (True, "true"):
        raise GoogleLoginError("unverified")
    hd = str(c.get("hd") or "").lower()
    # Account Workspace: hd (dominio dell'organizzazione) e dominio
    # dell'email entrambi fra quelli ammessi (i domini secondari vanno
    # elencati anch'essi). Un Gmail personale non ha hd e non entra.
    if not hd or hd not in domains or email.rsplit("@", 1)[-1] not in domains:
        raise GoogleLoginError("domain", hd or email.rsplit("@", 1)[-1])
    return {"sub": sub[:64], "email": email[:255], "name": str(c.get("name") or "")[:255], "hd": hd}
