"""Integrazione PAWS fase A — chiavi API per sistemi esterni (docs/INTEGRAZIONE_PAWS.md).

Formato: `clq_<43 char urlsafe>`. Su DB solo sha256 + prefisso visibile
(primi 12 char) per riconoscerla in UI. Uso: header
`Authorization: Bearer clq_...`. La chiave agisce come l'utente collegato:
i permessi restano quelli del suo ruolo (RBAC esistente, nessun sistema
parallelo).
"""
from __future__ import annotations

import hashlib
import ipaddress
import secrets
from typing import Iterable, Optional, Tuple

from app.services.clock import now_utc

KEY_PREFIX = "clq_"
_VISIBLE_PREFIX_LEN = 12


def hash_api_key(plain: str) -> str:
    return hashlib.sha256(plain.encode("utf-8")).hexdigest()


def generate_api_key() -> Tuple[str, str, str]:
    """Ritorna (plain, prefisso visibile, sha256)."""
    plain = KEY_PREFIX + secrets.token_urlsafe(32)
    return plain, plain[:_VISIBLE_PREFIX_LEN], hash_api_key(plain)


def bearer_api_key(authorization: Optional[str]) -> Optional[str]:
    """Estrae la chiave da `Authorization: Bearer clq_...`. None se assente
    o se il bearer non è una chiave Claqo."""
    if not authorization:
        return None
    scheme, _, value = authorization.strip().partition(" ")
    value = value.strip()
    if scheme.lower() != "bearer" or not value.startswith(KEY_PREFIX):
        return None
    return value


def parse_allowed_ips(raw: Optional[str]) -> Optional[list]:
    """Testo libero (virgole/a capo) → lista IP/CIDR normalizzati.
    Vuoto → None (nessun vincolo). ValueError se una voce non è valida."""
    if not raw:
        return None
    out = []
    for part in raw.replace(",", "\n").splitlines():
        part = part.strip()
        if not part:
            continue
        out.append(str(ipaddress.ip_network(part, strict=False)))
    return out or None


def ip_allowed(allowed: Optional[Iterable[str]], ip: Optional[str]) -> bool:
    if not allowed:
        return True
    if not ip:
        return False
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    for net in allowed:
        try:
            if addr in ipaddress.ip_network(net, strict=False):
                return True
        except ValueError:
            continue
    return False


def key_rejection_reason(key, user, ip: Optional[str]) -> Optional[str]:
    """None se la chiave è utilizzabile, altrimenti il motivo (per log/diagnosi)."""
    if key is None:
        return "unknown"
    if not key.is_active:
        return "revoked"
    if key.expires_at is not None and key.expires_at <= now_utc():
        return "expired"
    if not ip_allowed(key.allowed_ips, ip):
        return "ip_not_allowed"
    if user is None or not user.is_active:
        return "user_inactive"
    if getattr(user, "tenant_id", None) not in (None, key.tenant_id):
        return "tenant_mismatch"
    return None


def is_api_path(path: str) -> bool:
    """Le chiavi API valgono solo sugli endpoint JSON, non sulle pagine HTML."""
    # "/projects/api" (lista) non ha lo slash finale: conta il segmento "api".
    return "/api/" in path or path.endswith("/api") or path == "/v1" or path.startswith("/v1/")
