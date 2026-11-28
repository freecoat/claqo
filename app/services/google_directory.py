"""Sincronizzazione con la directory Google Workspace — v3.5.0-alpha.172.321.

Scopo (richiesta CIO, accessi centralizzati): un account sospeso, archiviato
o eliminato dall'IT in Google Workspace viene disattivato anche in Claqo,
con sessioni chiuse. Claqo non crea né riattiva utenti: la riattivazione
resta manuale.

Accesso alla directory: service account Google con delega a livello di
dominio, scope di sola lettura `admin.directory.user.readonly`, che agisce
per conto di un amministratore Workspace (email indicata in Sicurezza).
Il file JSON del service account è salvato cifrato (Fernet) in
`app_secrets`; il token si ottiene firmando un JWT RS256 (PyJWT +
cryptography, nessuna dipendenza nuova).

Regole di abbinamento (utenti Claqo attivi):
- collegato a Google (google_sub) → si cerca per id directory (= sub);
  se manca → "eliminato in Google" → da disattivare;
- non collegato, email in un dominio ammesso → si cerca per email/alias;
  sospeso o archiviato → da disattivare; non trovato → solo segnalato
  (può essere un utente tecnico, es. l'utente dell'integrazione PAWS).
- utenti con email fuori dai domini ammessi (collaboratori esterni) e
  amministratori di piattaforma: ignorati. Mai l'ultimo amministratore.

Sicurezze: directory vuota → nessuna modifica; in automatico, se le
disattivazioni superano la soglia (più di 3 e più del 20% degli utenti
abbinati) non si applica nulla e si segnala all'amministratore.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable, Optional

from sqlalchemy.orm import Session

from app.models import AppSecret, Tenant, User
from app.services import security as sec

SCOPE = "https://www.googleapis.com/auth/admin.directory.user.readonly"
# v3.5.0-alpha.172.324 — ruoli dai gruppi: serve anche la lettura dei gruppi
SCOPE_GROUPS = "https://www.googleapis.com/auth/admin.directory.group.readonly"
USERS_URL = "https://admin.googleapis.com/admin/directory/v1/users"
GROUP_MEMBERS_URL = "https://admin.googleapis.com/admin/directory/v1/groups/{}/members"
DEFAULT_TOKEN_URI = "https://oauth2.googleapis.com/token"
AUTO_LIMIT_ABS, AUTO_LIMIT_PCT = 3, 0.20


class DirectoryError(Exception):
    pass


def _secret_key(tid: int) -> str:
    return f"google_directory_sa:{tid}"


# ── Configurazione ───────────────────────────────────────────

def _cfg(db: Session, tid: int) -> dict:
    t = db.get(Tenant, tid)
    return dict(((t.security_policy or {}) if t else {}).get("directory") or {})


def _save_cfg(db: Session, tid: int, cfg: dict) -> None:
    t = db.get(Tenant, tid)
    t.security_policy = {**(t.security_policy or {}), "directory": cfg}
    db.flush()


def parse_service_account(text: str) -> dict:
    try:
        sa = json.loads(text)
    except (ValueError, TypeError):
        raise DirectoryError("Il file non è un JSON valido")
    if not isinstance(sa, dict) or sa.get("type") != "service_account":
        raise DirectoryError("Serve il file JSON di un service account Google (type = service_account)")
    for k in ("client_email", "private_key", "client_id"):
        if not sa.get(k):
            raise DirectoryError(f"Nel file manca '{k}'")
    if "PRIVATE KEY" not in sa["private_key"]:
        raise DirectoryError("Chiave privata non valida")
    # il token si chiede sempre a Google: un token_uri diverso nel file
    # farebbe partire la richiesta (con l'asserzione firmata) verso altri host
    if sa.get("token_uri") not in (None, "", DEFAULT_TOKEN_URI):
        raise DirectoryError(f"token_uri non ammesso: deve essere {DEFAULT_TOKEN_URI}")
    return sa


def load_service_account(db: Session, tid: int) -> Optional[dict]:
    from app.services.crypto import decrypt_secret
    row = db.get(AppSecret, _secret_key(tid))
    txt = decrypt_secret(row.value_enc) if row else None
    return json.loads(txt) if txt else None


def save_service_account(db: Session, tid: int, text: Optional[str]) -> None:
    """`text` None = rimuovi."""
    from app.services.crypto import encrypt_secret
    row = db.get(AppSecret, _secret_key(tid))
    if text is None:
        if row:
            db.delete(row)
        db.flush()
        return
    sa = parse_service_account(text)
    enc = encrypt_secret(json.dumps(sa))
    if row:
        row.value_enc = enc
    else:
        db.add(AppSecret(key=_secret_key(tid), value_enc=enc))
    db.flush()


def get_config(db: Session, tid: int) -> dict:
    cfg = _cfg(db, tid)
    sa = load_service_account(db, tid)
    return {
        "has_credentials": bool(sa),
        "client_email": sa.get("client_email") if sa else None,
        "client_id": sa.get("client_id") if sa else None,
        "admin_email": cfg.get("admin_email") or "",
        "auto": bool(cfg.get("auto")),
        "last_run": cfg.get("last_run"),
        "group_roles": cfg.get("group_roles") or [],
        "scope": _scopes(cfg),
    }


def _scopes(cfg: dict) -> str:
    return SCOPE + ("," + SCOPE_GROUPS if cfg.get("group_roles") else "")


def _clean_group_roles(db: Session, tid: int, rules) -> list:
    from app.models import Role
    if not isinstance(rules, list):
        raise DirectoryError("Regole gruppo → ruolo non valide")
    out, seen = [], set()
    for r in rules:
        g = str((r or {}).get("group") or "").strip().lower()
        if not g:
            continue
        if "@" not in g or " " in g:
            raise DirectoryError(f"Email del gruppo non valida: {g}")
        try:
            rid = int(r.get("role_id"))
        except (TypeError, ValueError):
            raise DirectoryError(f"Ruolo mancante per il gruppo {g}")
        role = db.query(Role).filter(Role.id == rid, Role.tenant_id == tid, Role.is_active == True).first()  # noqa: E712
        if not role:
            raise DirectoryError(f"Ruolo non trovato per il gruppo {g}")
        if g in seen:
            raise DirectoryError(f"Gruppo ripetuto: {g}")
        seen.add(g)
        out.append({"group": g, "role_id": rid})
    return out


def set_config(db: Session, tid: int, *, admin_email: Optional[str] = None, auto: Optional[bool] = None,
               group_roles: Optional[list] = None) -> dict:
    cfg = _cfg(db, tid)
    if group_roles is not None:
        cfg["group_roles"] = _clean_group_roles(db, tid, group_roles)
    if admin_email is not None:
        em = admin_email.strip().lower()
        if em and ("@" not in em or " " in em):
            raise DirectoryError("Email amministratore non valida")
        cfg["admin_email"] = em
    if auto is not None:
        cfg["auto"] = bool(auto)
    if cfg.get("auto") and not (cfg.get("admin_email") and load_service_account(db, tid)):
        raise DirectoryError("Per la sincronizzazione automatica servono file del service account ed email amministratore")
    _save_cfg(db, tid, cfg)
    return get_config(db, tid)


# ── Accesso alla directory ───────────────────────────────────

def _http_json(req: urllib.request.Request) -> dict:
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        try:
            body = json.loads(e.read().decode())
            err = body.get("error")
            msg = body.get("error_description") or (err.get("message") if isinstance(err, dict) else err)
        except Exception:
            msg = ""
        raise DirectoryError(f"Google ha risposto {e.code}: {msg or e.reason}")
    except urllib.error.URLError as e:
        raise DirectoryError(f"Google non raggiungibile: {e.reason}")


def access_token(sa: dict, admin_email: str, scopes: str = SCOPE) -> str:
    import jwt
    now = int(time.time())
    token_uri = DEFAULT_TOKEN_URI  # mai dal file caricato
    assertion = jwt.encode({"iss": sa["client_email"], "sub": admin_email, "scope": scopes.replace(",", " "),
                            "aud": token_uri, "iat": now, "exp": now + 3600},
                           sa["private_key"], algorithm="RS256",
                           headers={"kid": sa.get("private_key_id")} if sa.get("private_key_id") else None)
    body = urllib.parse.urlencode({"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                                   "assertion": assertion}).encode()
    res = _http_json(urllib.request.Request(token_uri, data=body, method="POST",
                                            headers={"Content-Type": "application/x-www-form-urlencoded"}))
    if not res.get("access_token"):
        raise DirectoryError("Token non ricevuto da Google")
    return res["access_token"]


def list_users(token: str, domains: list[str]) -> list[dict]:
    out, seen = [], set()
    for dom in domains:
        page = None
        while True:
            q = {"domain": dom, "maxResults": 500, "projection": "basic",
                 "fields": "nextPageToken,users(id,primaryEmail,emails,suspended,archived)"}
            if page:
                q["pageToken"] = page
            res = _http_json(urllib.request.Request(USERS_URL + "?" + urllib.parse.urlencode(q),
                                                    headers={"Authorization": f"Bearer {token}"}))
            for u in res.get("users") or []:
                if u.get("id") and u["id"] not in seen:
                    seen.add(u["id"])
                    out.append(u)
            page = res.get("nextPageToken")
            if not page:
                break
    return out


def list_group_members(token: str, group: str) -> set:
    """Id Google degli utenti nel gruppo, anche tramite gruppi annidati."""
    out, page = set(), None
    while True:
        q = {"maxResults": 200, "includeDerivedMembership": "true", "fields": "nextPageToken,members(id,type)"}
        if page:
            q["pageToken"] = page
        res = _http_json(urllib.request.Request(
            GROUP_MEMBERS_URL.format(urllib.parse.quote(group)) + "?" + urllib.parse.urlencode(q),
            headers={"Authorization": f"Bearer {token}"}))
        for m in res.get("members") or []:
            if m.get("type") == "USER" and m.get("id"):
                out.add(m["id"])
        page = res.get("nextPageToken")
        if not page:
            return out


def fetch_directory(db: Session, tid: int) -> list[dict]:
    sa = load_service_account(db, tid)
    cfg = _cfg(db, tid)
    domains = sec.get_sso(db, tid)["google_domains"]
    if not sa:
        raise DirectoryError("Carica il file del service account")
    if not cfg.get("admin_email"):
        raise DirectoryError("Indica l'email di un amministratore Google Workspace")
    if not domains:
        raise DirectoryError("Indica i domini Google Workspace in \"Accesso con Google\"")
    token = access_token(sa, cfg["admin_email"], _scopes(cfg))
    users = list_users(token, domains)
    rules = cfg.get("group_roles") or []
    if rules:
        member_of: dict = {}
        for r in rules:
            try:
                ids = list_group_members(token, r["group"])
            except DirectoryError as e:
                raise DirectoryError(f"Gruppo {r['group']}: {e}")
            for uid in ids:
                member_of.setdefault(uid, []).append(r["group"])
        for u in users:
            u["groups"] = member_of.get(u["id"], [])
    return users


# ── Confronto e applicazione ─────────────────────────────────

def plan(db: Session, tid: int, directory: list[dict]) -> dict:
    domains = set(sec.get_sso(db, tid)["google_domains"])
    by_id = {u["id"]: u for u in directory}
    by_email = {}
    for u in directory:
        for e in [u.get("primaryEmail")] + [x.get("address") for x in (u.get("emails") or [])]:
            if e:
                by_email[e.strip().lower()] = u
    rows, matched = [], 0
    users = db.query(User).filter(User.tenant_id == tid, User.is_active == True).all()  # noqa: E712
    for u in sorted(users, key=lambda x: (x.full_name or "").lower()):
        if getattr(u, "is_platform_admin", False):
            continue
        em = (u.email or "").lower()
        in_domain = em.rsplit("@", 1)[-1] in domains
        if not u.google_sub and not in_domain:
            continue
        g = by_id.get(u.google_sub) if u.google_sub else None
        if g is None and not u.google_sub:
            g = by_email.get(em)
        base = {"user_id": u.id, "name": u.full_name, "email": u.email,
                "google_email": (g or {}).get("primaryEmail") or u.google_email}
        if g is None:
            if u.google_sub:
                rows.append({**base, "status": "deleted", "action": "disable"})
            else:
                rows.append({**base, "status": "not_found", "action": "none"})
            continue
        matched += 1
        if g.get("suspended"):
            rows.append({**base, "status": "suspended", "action": "disable"})
        elif g.get("archived"):
            rows.append({**base, "status": "archived", "action": "disable"})
        else:
            rows.append({**base, "status": "active", "action": "none"})
    # mai l'ultimo amministratore attivo
    admins_active = sum(1 for u in users if sec._is_admin_user(u))
    ids = {u.id: u for u in users}
    for r in rows:
        if r["action"] == "disable" and sec._is_admin_user(ids[r["user_id"]]):
            if admins_active <= 1:
                r["action"], r["note"] = "none", "last_admin"
            else:
                admins_active -= 1
    # v3.5.0-alpha.172.324 — ruoli dai gruppi Google: vale la prima regola
    # (in ordine) di cui l'utente è membro; nessuna regola → ruolo invariato
    rules = _cfg(db, tid).get("group_roles") or []
    n_roles = 0
    if rules:
        from app.models import Role
        roles = {r.id: r for r in db.query(Role).filter(Role.tenant_id == tid).all()}
        by_email_dir = {(g.get("primaryEmail") or "").lower(): g for g in directory}
        for r in rows:
            if r["action"] != "none" or r["status"] != "active":
                continue
            u = ids[r["user_id"]]
            g = by_id.get(u.google_sub) if u.google_sub else None
            g = g or by_email.get((u.email or "").lower()) or by_email_dir.get((u.email or "").lower())
            groups = set((g or {}).get("groups") or [])
            target = next((x["role_id"] for x in rules if x["group"] in groups), None)
            if target is None or target == u.role_id or target not in roles:
                continue
            new_perms = set(roles[target].permissions or [])
            losing_admin = sec._is_admin_user(u) and not ({"manage_users", "manage_settings_global"} & new_perms)
            if losing_admin and admins_active <= 1:
                r["role_note"] = "last_admin"
                continue
            if losing_admin:
                admins_active -= 1
            r["role_from"] = roles[u.role_id].name if u.role_id in roles else None
            r["role_to"], r["role_to_id"], r["role_group"] = roles[target].name, target, \
                next(x["group"] for x in rules if x["group"] in groups)
            n_roles += 1
    n_dis = sum(1 for r in rows if r["action"] == "disable")
    lim = lambda n: n > AUTO_LIMIT_ABS and n > AUTO_LIMIT_PCT * max(1, matched)  # noqa: E731
    return {"rows": rows, "directory_users": len(directory), "matched": matched, "to_disable": n_dis,
            "role_changes": n_roles, "over_limit": lim(n_dis) or lim(n_roles)}


_STATUS_IT = {"deleted": "eliminato", "suspended": "sospeso", "archived": "archiviato"}


def apply_roles(db: Session, tid: int, p: dict, *, only_ids: Optional[set] = None, actor: Optional[User] = None,
                request=None) -> list[int]:
    from app.models import Role
    from app.routers.admin import _role_code_to_enum
    out = []
    for r in p["rows"]:
        if not r.get("role_to_id") or (only_ids is not None and r["user_id"] not in only_ids):
            continue
        u = db.get(User, r["user_id"])
        role = db.get(Role, r["role_to_id"])
        if not u or not u.is_active or u.tenant_id != tid or not role or role.tenant_id != tid:
            continue
        u.role_id, u.role = role.id, _role_code_to_enum(role.code)
        sec.log_event(db, "role_changed", tenant_id=tid, user=u, actor=actor, request=request,
                      method="google-directory",
                      detail=f"{r.get('role_from') or '—'} → {role.name} (gruppo {r.get('role_group')})")
        out.append(u.id)
    db.flush()
    return out


def apply(db: Session, tid: int, p: dict, *, only_ids: Optional[set] = None, actor: Optional[User] = None,
          request=None) -> list[int]:
    out = []
    for r in p["rows"]:
        if r["action"] != "disable" or (only_ids is not None and r["user_id"] not in only_ids):
            continue
        u = db.get(User, r["user_id"])
        if not u or not u.is_active or u.tenant_id != tid:
            continue
        u.is_active = False
        sec.revoke_user_sessions(db, u.id, "disabled")
        sec.log_event(db, "account_disabled", tenant_id=tid, user=u, actor=actor, request=request,
                      method="google-directory",
                      detail=f"account {_STATUS_IT.get(r['status'], r['status'])} in Google Workspace")
        out.append(u.id)
    db.flush()
    return out


def _record_run(db: Session, tid: int, summary: dict) -> None:
    cfg = _cfg(db, tid)
    cfg["last_run"] = {"at": sec._now().isoformat() + "Z", **summary}
    _save_cfg(db, tid, cfg)


def run(db: Session, tid: int, *, automatic: bool, only_ids: Optional[set] = None, actor: Optional[User] = None,
        request=None, fetch: Optional[Callable[[Session, int], list]] = None,
        only_role_ids: Optional[set] = None) -> dict:
    """Legge la directory, confronta e (se consentito) disattiva. Commit incluso."""
    try:
        directory = (fetch or fetch_directory)(db, tid)
    except DirectoryError as e:
        _record_run(db, tid, {"ok": False, "error": str(e), "automatic": automatic})
        sec.log_event(db, "directory_sync", tenant_id=tid, actor=actor, request=request,
                      method="google-directory", detail=f"errore: {e}"[:500])
        db.commit()
        raise
    p = plan(db, tid, directory)
    roles_changed = []
    if not directory:
        disabled, blocked = [], "empty"
    elif automatic and p["over_limit"]:
        disabled, blocked = [], "over_limit"
    else:
        disabled, blocked = apply(db, tid, p, only_ids=only_ids, actor=actor, request=request), None
        if automatic or only_role_ids:
            roles_changed = apply_roles(db, tid, p, only_ids=only_role_ids, actor=actor, request=request)
    summary = {"ok": True, "automatic": automatic, "directory_users": p["directory_users"],
               "matched": p["matched"], "to_disable": p["to_disable"], "disabled": len(disabled),
               "role_changes": p.get("role_changes", 0), "roles_changed": len(roles_changed),
               "blocked": blocked}
    _record_run(db, tid, summary)
    if disabled or roles_changed or blocked:
        sec.log_event(db, "directory_sync", tenant_id=tid, actor=actor, request=request,
                      method="google-directory",
                      detail=(f"disattivati {len(disabled)} · ruoli cambiati {len(roles_changed)}"
                              + (f" · bloccato: {blocked}" if blocked else ""))
                      + f" · utenti directory {p['directory_users']}")
    db.commit()
    return {**summary, "disabled_ids": disabled, "role_changed_ids": roles_changed}


def auto_tenants(db: Session) -> list[int]:
    out = []
    for t in db.query(Tenant).filter(Tenant.is_active == True).all():  # noqa: E712
        cfg = ((t.security_policy or {}).get("directory") or {})
        sso = ((t.security_policy or {}).get("sso") or {})
        if cfg.get("auto") and cfg.get("admin_email") and sso.get("google_domains"):
            out.append(t.id)
    return out
