"""Sicurezza TPN — porting Frame MAM, fase 6 (v3.5.0-alpha.172.318).

- Sessioni lato server (UserSession): il JWT porta `sid`. Una sessione vale
  finché non è revocata, non supera la durata massima (12 h) e l'utente non
  resta inattivo oltre il limite (30 min). "Attività" = pagine aperte, azioni
  (POST/PUT/DELETE) e il ping del pulsante "Resta collegato": i controlli
  automatici in background (campanella, refresh) non la allungano.
- 2FA obbligatoria per ruolo (Role.mfa_required): finché la sessione non ha
  passato la verifica, l'utente vede solo la configurazione/verifica.
- Blocchi: 5 codici 2FA errati → 5 minuti; 10 password errate → 15 minuti
  (per email). Un codice TOTP non vale due volte.
- Registro accessi (SecurityEvent), conservato 13 mesi.
- Account inutilizzati da N giorni (90) disattivati, contando dall'ultimo
  accesso o dall'attivazione della regola; mai l'ultimo amministratore.
"""
from __future__ import annotations

import csv
import io
import secrets
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models import Role, SecurityEvent, Tenant, User, UserSession
from app.services.clock import now_utc

DEFAULT_POLICY = {"idle_minutes": 30, "session_hours": 12, "inactive_days": 90}
LIMITS = {"idle_minutes": (5, 24 * 60), "session_hours": (1, 72), "inactive_days": (0, 3650)}
OTP_FAIL_LIMIT, OTP_LOCK_MINUTES = 5, 5
PWD_FAIL_LIMIT, PWD_LOCK_MINUTES = 10, 15
LOG_RETENTION_DAYS = 396          # 13 mesi
ACTIVITY_WRITE_EVERY = timedelta(seconds=30)
SEEN_WRITE_EVERY = timedelta(seconds=60)

EVENT_KINDS = ("login_ok", "login_failed", "login_locked", "mfa_ok", "mfa_failed", "mfa_locked",
               "mfa_enabled", "mfa_disabled", "mfa_reset", "logout", "session_revoked",
               "session_expired", "session_idle", "account_disabled", "account_inactive",
               "password_reset", "account_review_export", "policy_changed",
               # v3.5.0-alpha.172.319 — postazione firma (tablet)
               "sign_station_paired", "sign_station_pair_failed", "sign_station_disabled",
               # v3.5.0-alpha.172.320 — accesso con Google
               "google_linked", "google_unlinked", "login_google_denied",
               # v3.5.0-alpha.172.321 — sincronizzazione directory Google
               "directory_sync",
               # v3.5.0-alpha.172.324 — ruolo cambiato dai gruppi Google
               "role_changed")


def _naive(dt: datetime) -> datetime:
    return dt.replace(tzinfo=None) if dt and dt.tzinfo else dt


def _now() -> datetime:
    return _naive(now_utc()).replace(microsecond=0)


# ── Politica ─────────────────────────────────────────────────

def get_policy(db: Session, tid: int) -> dict:
    t = db.get(Tenant, tid)
    pol = dict(DEFAULT_POLICY)
    stored = (t.security_policy or {}) if t else {}
    for k in DEFAULT_POLICY:
        if isinstance(stored.get(k), int):
            pol[k] = stored[k]
    pol["baseline_at"] = stored.get("baseline_at")
    if t and not pol["baseline_at"]:
        # prima lettura: data da cui contare l'inattività degli account
        pol["baseline_at"] = _now().isoformat()
        t.security_policy = {**stored, "baseline_at": pol["baseline_at"]}
        db.flush()
    return pol


def set_policy(db: Session, tid: int, values: dict) -> dict:
    t = db.get(Tenant, tid)
    cur = dict(t.security_policy or {})
    for k, v in values.items():
        if k not in DEFAULT_POLICY:
            raise ValueError(f"Parametro sconosciuto: {k}")
        lo, hi = LIMITS[k]
        if not isinstance(v, int) or not lo <= v <= hi:
            raise ValueError(f"{k}: valore fra {lo} e {hi}")
        cur[k] = v
    t.security_policy = cur
    db.flush()
    return get_policy(db, tid)


# ── Accesso con Google (v3.5.0-alpha.172.320) ────────────────
#
# Salvato in Tenant.security_policy["sso"]:
# - google_enabled: pulsante "Accedi con Google" attivo
# - google_domains: domini Google Workspace ammessi (obbligatori se attivo)
# - password_login: "all" = password per tutti; "admins" = solo gli
#   amministratori (accesso di emergenza), gli altri entrano con Google
# - google_counts_as_2fa: la verifica in due passaggi la fa Google
#   (da imporre in Google Workspace); se False chi ha la 2FA Claqo la
#   inserisce anche dopo Google

DEFAULT_SSO = {"google_enabled": False, "google_domains": [], "password_login": "all",
               "google_counts_as_2fa": True}


def _clean_domain(d: str) -> str:
    d = (d or "").strip().lower().lstrip("@")
    return d if d and "." in d and all(c.isalnum() or c in ".-" for c in d) else ""


def get_sso(db: Session, tid: int) -> dict:
    t = db.get(Tenant, tid)
    stored = ((t.security_policy or {}) if t else {}).get("sso") or {}
    out = dict(DEFAULT_SSO)
    if isinstance(stored.get("google_enabled"), bool):
        out["google_enabled"] = stored["google_enabled"]
    if isinstance(stored.get("google_domains"), list):
        out["google_domains"] = [d for d in (_clean_domain(x) for x in stored["google_domains"]) if d]
    if stored.get("password_login") in ("all", "admins"):
        out["password_login"] = stored["password_login"]
    if isinstance(stored.get("google_counts_as_2fa"), bool):
        out["google_counts_as_2fa"] = stored["google_counts_as_2fa"]
    return out


def set_sso(db: Session, tid: int, values: dict) -> dict:
    cur = get_sso(db, tid)
    if "google_domains" in values:
        raw = values["google_domains"]
        items = raw if isinstance(raw, list) else str(raw or "").replace(";", ",").replace(" ", ",").split(",")
        doms = []
        for x in items:
            if not str(x).strip():
                continue
            d = _clean_domain(str(x))
            if not d:
                raise ValueError(f"Dominio non valido: {x}")
            if d not in doms:
                doms.append(d)
        cur["google_domains"] = doms
    for k in ("google_enabled", "google_counts_as_2fa"):
        if k in values:
            cur[k] = bool(values[k])
    if "password_login" in values:
        if values["password_login"] not in ("all", "admins"):
            raise ValueError("password_login: 'all' oppure 'admins'")
        cur["password_login"] = values["password_login"]
    if cur["google_enabled"] and not cur["google_domains"]:
        raise ValueError("Indica almeno un dominio Google Workspace ammesso")
    if not cur["google_enabled"]:
        cur["password_login"] = "all"  # senza Google nessuno deve restare chiuso fuori
    t = db.get(Tenant, tid)
    t.security_policy = {**(t.security_policy or {}), "sso": cur}
    db.flush()
    return cur


def password_login_allowed(db: Session, user: User) -> bool:
    """Con "solo Google" la password resta solo agli amministratori
    (accesso di emergenza se Google non risponde o è configurato male)."""
    sso = get_sso(db, user.tenant_id)
    if not sso["google_enabled"] or sso["password_login"] == "all":
        return True
    return _is_admin_user(user)


def role_requires_mfa(user: User) -> bool:
    r = getattr(user, "role_obj", None)
    return bool(r and r.is_active and r.mfa_required)


# ── Registro ─────────────────────────────────────────────────

def client_ip(request) -> Optional[str]:
    """IP del client. v3.5.0-alpha.172.322 (pentest): mai dall'header
    X-Forwarded-For grezzo (lo scrive chiunque): request.client.host, che
    uvicorn ricava da X-Forwarded-For solo se la connessione arriva da un
    proxy fidato (FORWARDED_ALLOW_IPS, default 127.0.0.1 = cloudflared/nginx
    locale), prendendo l'ultimo indirizzo non fidato."""
    if request is None:
        return None
    try:
        return ((request.client.host if request.client else None) or "")[:64] or None
    except Exception:
        return None


def log_event(db: Session, kind: str, *, tenant_id: int, user: Optional[User] = None,
              email: Optional[str] = None, request=None, method: Optional[str] = None,
              detail: Optional[str] = None, actor: Optional[User] = None) -> SecurityEvent:
    ev = SecurityEvent(
        tenant_id=tenant_id, user_id=getattr(user, "id", None),
        email=(email or getattr(user, "email", None) or "")[:255] or None, kind=kind,
        ip=client_ip(request), method=method, detail=detail,
        user_agent=((request.headers.get("user-agent") or "")[:255] or None) if request is not None else None,
        actor_user_id=getattr(actor, "id", None),
    )
    db.add(ev)
    return ev


def _recent(db: Session, tid: int, kinds: tuple, since: datetime, **flt) -> int:
    q = db.query(func.count(SecurityEvent.id)).filter(
        SecurityEvent.tenant_id == tid, SecurityEvent.kind.in_(kinds), SecurityEvent.created_at >= since)
    for k, v in flt.items():
        q = q.filter(getattr(SecurityEvent, k) == v)
    return q.scalar() or 0


def _locked(db: Session, tid: int, fail_kind: str, ok_kind: str, limit: int, minutes: int, **flt) -> bool:
    """Bloccato se negli ultimi `minutes` ci sono almeno `limit` errori dopo
    l'ultimo successo."""
    since = _now() - timedelta(minutes=minutes)
    last_ok = db.query(func.max(SecurityEvent.created_at)).filter(
        SecurityEvent.tenant_id == tid, SecurityEvent.kind == ok_kind,
        *[getattr(SecurityEvent, k) == v for k, v in flt.items()]).scalar()
    if last_ok and last_ok > since:
        since = last_ok
    return _recent(db, tid, (fail_kind,), since, **flt) >= limit


def password_locked(db: Session, tid: int, email: str) -> bool:
    return _locked(db, tid, "login_failed", "login_ok", PWD_FAIL_LIMIT, PWD_LOCK_MINUTES, email=email.lower())


def otp_locked(db: Session, tid: int, user: User) -> bool:
    return _locked(db, tid, "mfa_failed", "mfa_ok", OTP_FAIL_LIMIT, OTP_LOCK_MINUTES, user_id=user.id)


# ── TOTP senza riuso ─────────────────────────────────────────

def verify_otp_once(user: User, code: str) -> bool:
    """Come mfa.verify_user_otp, ma rifiuta un codice (intervallo TOTP) già
    usato. Aggiorna user.mfa_last_step (il chiamante fa commit)."""
    import pyotp
    from app.services.mfa import decrypt_user_secret
    secret = decrypt_user_secret(user)
    code = (code or "").strip().replace(" ", "")
    if not secret or not code.isdigit() or len(code) != 6:
        return False
    import time
    totp = pyotp.TOTP(secret)
    # time.time(): un datetime "naive" in UTC con .timestamp() verrebbe letto come ora locale
    now_step = int(time.time()) // totp.interval
    # dalla finestra più vecchia alla più nuova (deriva di ±1 intervallo)
    for step in (now_step - 1, now_step, now_step + 1):
        if totp.at(step * totp.interval) == code:
            if user.mfa_last_step is not None and step <= user.mfa_last_step:
                return False
            user.mfa_last_step = step
            return True
    return False


# ── Sessioni ─────────────────────────────────────────────────

def open_session(db: Session, user: User, request, *, method: str, mfa_verified: bool) -> UserSession:
    pol = get_policy(db, user.tenant_id)
    now = _now()
    s = UserSession(
        sid=secrets.token_urlsafe(32), tenant_id=user.tenant_id, user_id=user.id, method=method,
        mfa_verified=mfa_verified, ip=client_ip(request),
        user_agent=((request.headers.get("user-agent") or "")[:255] or None) if request is not None else None,
        created_at=now, expires_at=now + timedelta(hours=pol["session_hours"]),
        last_seen_at=now, last_activity_at=now,
    )
    db.add(s)
    user.last_login = now
    db.flush()
    return s


def session_token(user: User, s: UserSession) -> str:
    from app.services.auth import create_access_token
    exp = s.expires_at - _now()
    return create_access_token({"sub": user.email, "tid": user.tenant_id, "sid": s.sid},
                               expires_delta=max(exp, timedelta(minutes=1)))


def revoke(db: Session, s: UserSession, reason: str) -> None:
    if s.revoked_at is None:
        s.revoked_at = _now()
        s.revoked_reason = reason


def revoke_user_sessions(db: Session, user_id: int, reason: str, *, except_sid: Optional[str] = None) -> int:
    n = 0
    for s in db.query(UserSession).filter(UserSession.user_id == user_id, UserSession.revoked_at.is_(None)).all():
        if except_sid and s.sid == except_sid:
            continue
        revoke(db, s, reason)
        n += 1
    return n


def is_user_activity(method: str, path: str) -> bool:
    """Pagine aperte e azioni contano come attività; le letture via API
    (polling della campanella, refresh automatici) no."""
    if method in ("POST", "PUT", "PATCH", "DELETE"):
        return True
    return method == "GET" and "/api/" not in path and not path.startswith("/static/")


def check_session(db: Session, user: User, sid: Optional[str], *, method: str, path: str) -> tuple:
    """Ritorna (session|None, motivo_rifiuto|None). Aggiorna last_seen /
    last_activity (con commit). Scadenza e inattività revocano la sessione e
    finiscono nel registro."""
    if not sid:
        return None, "no_session"
    s = db.query(UserSession).filter(UserSession.sid == sid).first()
    if not s or s.user_id != user.id:
        return None, "unknown"
    if s.revoked_at is not None:
        return None, s.revoked_reason or "revoked"
    pol = get_policy(db, s.tenant_id)
    now = _now()
    reason = None
    if now >= s.expires_at:
        reason, kind = "expired", "session_expired"
    elif now - s.last_activity_at > timedelta(minutes=pol["idle_minutes"]):
        reason, kind = "idle", "session_idle"
    if reason:
        revoke(db, s, reason)
        log_event(db, kind, tenant_id=s.tenant_id, user=user, method=s.method, detail=f"sessione {s.id}")
        db.commit()
        return None, reason
    dirty = False
    if now - s.last_seen_at >= SEEN_WRITE_EVERY:
        s.last_seen_at = now
        dirty = True
    if is_user_activity(method, path) and now - s.last_activity_at >= ACTIVITY_WRITE_EVERY:
        s.last_activity_at = now
        dirty = True
    if dirty:
        db.commit()
    return s, None


def session_status(db: Session, s: UserSession) -> dict:
    pol = get_policy(db, s.tenant_id)
    now = _now()
    idle_left = pol["idle_minutes"] * 60 - (now - s.last_activity_at).total_seconds()
    hard_left = (s.expires_at - now).total_seconds()
    return {"idle_minutes": pol["idle_minutes"], "seconds_left": int(max(0, min(idle_left, hard_left))),
            "expires_in": int(max(0, hard_left)), "mfa_verified": s.mfa_verified}


def touch_activity(db: Session, s: UserSession) -> None:
    s.last_activity_at = s.last_seen_at = _now()
    db.commit()


def session_dict(s: UserSession, users: dict) -> dict:
    u = users.get(s.user_id)
    return {"id": s.id, "user_id": s.user_id, "user_name": u.full_name if u else None,
            "email": u.email if u else None, "method": s.method, "mfa_verified": s.mfa_verified,
            "ip": s.ip, "user_agent": s.user_agent,
            "created_at": s.created_at.isoformat() + "Z", "last_seen_at": s.last_seen_at.isoformat() + "Z",
            "last_activity_at": s.last_activity_at.isoformat() + "Z", "expires_at": s.expires_at.isoformat() + "Z"}


def active_sessions(db: Session, tid: int) -> list[UserSession]:
    now = _now()
    return db.query(UserSession).filter(UserSession.tenant_id == tid, UserSession.revoked_at.is_(None),
                                        UserSession.expires_at > now).order_by(UserSession.last_seen_at.desc()).all()


# ── Account inutilizzati ─────────────────────────────────────

def _is_admin_user(u: User) -> bool:
    from app.services.rbac import has_permission
    return has_permission(u, "manage_users") or has_permission(u, "manage_settings_global")


def last_access(db: Session, u: User) -> Optional[datetime]:
    last_sess = db.query(func.max(UserSession.last_seen_at)).filter(UserSession.user_id == u.id).scalar()
    vals = [v for v in (u.last_login, last_sess) if v]
    return max(vals) if vals else None


def disable_inactive_accounts(db: Session, tid: int) -> list[int]:
    """Disattiva gli account senza accessi da `inactive_days` (0 = regola
    spenta), contando dall'ultimo accesso o dalla data di attivazione della
    regola. Non disattiva mai l'ultimo amministratore attivo. Commit incluso."""
    pol = get_policy(db, tid)
    days = pol["inactive_days"]
    if not days:
        db.commit()
        return []
    baseline = datetime.fromisoformat(pol["baseline_at"])
    cutoff = _now() - timedelta(days=days)
    users = db.query(User).filter(User.tenant_id == tid, User.is_active == True).all()  # noqa: E712
    admins_active = sum(1 for u in users if _is_admin_user(u))
    out = []
    for u in users:
        if getattr(u, "is_platform_admin", False):
            continue
        ref = max([v for v in (last_access(db, u), baseline, u.created_at) if v])
        if ref >= cutoff:
            continue
        if _is_admin_user(u):
            if admins_active <= 1:
                continue
            admins_active -= 1
        u.is_active = False
        revoke_user_sessions(db, u.id, "disabled")
        log_event(db, "account_inactive", tenant_id=tid, user=u,
                  detail=f"nessun accesso da oltre {days} giorni (ultimo: {ref:%d/%m/%Y})")
        out.append(u.id)
    db.commit()
    return out


def cleanup(db: Session) -> dict:
    """Registro oltre 13 mesi e sessioni chiuse da oltre 30 giorni."""
    now = _now()
    ev = db.query(SecurityEvent).filter(SecurityEvent.created_at < now - timedelta(days=LOG_RETENTION_DAYS)) \
        .delete(synchronize_session=False)
    old = now - timedelta(days=30)
    ss = db.query(UserSession).filter(
        ((UserSession.revoked_at.isnot(None)) & (UserSession.revoked_at < old)) | (UserSession.expires_at < old)
    ).delete(synchronize_session=False)
    db.commit()
    return {"events": ev, "sessions": ss}


# ── Revisione degli account ──────────────────────────────────

def account_review(db: Session, tid: int) -> list[dict]:
    from app.services.rbac import _user_permissions
    pol = get_policy(db, tid)
    rows = []
    users = db.query(User).filter(User.tenant_id == tid).order_by(func.lower(User.full_name)).all()
    for u in users:
        r = u.role_obj
        la = last_access(db, u)
        rows.append({
            "id": u.id, "name": u.full_name, "email": u.email, "active": bool(u.is_active),
            "role": r.name if r else (u.role.value if u.role else ""),
            "mfa_required": bool(r and r.mfa_required), "mfa_enabled": bool(u.mfa_enabled),
            "google_email": u.google_email if u.google_sub else None,
            "last_access": la.isoformat() + "Z" if la else None,
            "inactive_days": (_now() - la).days if la else None,
            "permissions": sorted(_user_permissions(u)),
            "extra_permissions": sorted(u.extra_permissions or []),
            "open_sessions": db.query(func.count(UserSession.id)).filter(
                UserSession.user_id == u.id, UserSession.revoked_at.is_(None),
                UserSession.expires_at > _now()).scalar() or 0,
            "created_at": u.created_at.isoformat() + "Z" if u.created_at else None,
        })
    return rows


def account_review_csv(rows: list[dict], tenant_name: str) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow([f"Revisione account — {tenant_name} — {_now():%d/%m/%Y %H:%M} UTC"])
    w.writerow(["Nome", "Email", "Attivo", "Ruolo", "2FA obbligatoria", "2FA attiva", "Ultimo accesso",
                "Giorni senza accesso", "Sessioni aperte", "Permessi extra", "Permessi effettivi", "Creato il", "Account Google"])

    def safe(v):  # niente formule in Excel
        s = "" if v is None else str(v)
        return "'" + s if s[:1] in ("=", "+", "-", "@") else s
    for r in rows:
        w.writerow([safe(x) for x in (
            r["name"], r["email"], "sì" if r["active"] else "no", r["role"],
            "sì" if r["mfa_required"] else "no", "sì" if r["mfa_enabled"] else "no",
            (r["last_access"] or "")[:16].replace("T", " "), r["inactive_days"] if r["inactive_days"] is not None else "",
            r["open_sessions"], ", ".join(r["extra_permissions"]), ", ".join(r["permissions"]),
            (r["created_at"] or "")[:10], r.get("google_email") or "")])
    w.writerow([])
    w.writerow(["Verificato da (nome, firma, data):", "", "", ""])
    return "﻿" + buf.getvalue()


def event_dict(e: SecurityEvent) -> dict:
    return {"id": e.id, "kind": e.kind, "user_id": e.user_id, "email": e.email, "ip": e.ip,
            "user_agent": e.user_agent, "method": e.method, "detail": e.detail,
            "actor_user_id": e.actor_user_id, "created_at": e.created_at.isoformat() + "Z"}
