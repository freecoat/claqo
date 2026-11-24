"""Sicurezza TPN — porting Frame MAM, fase 6 (v3.5.0-alpha.172.318).

Copre: sessioni lato server (login, logout, token senza sessione, inattività,
durata massima, attività vs controlli in background), blocco password e 2FA,
codici 2FA non riusabili, 2FA obbligatoria per ruolo, amministrazione
(politica, sessioni, reimposta 2FA, revisione account CSV, registro),
disattivazione per inutilizzo, pulizia del registro, endpoint di creazione
utente non più pubblico.
"""
from datetime import timedelta

import pyotp
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.models import Role
from app.models.models import Base, SecurityEvent, Tenant, User, UserRole, UserSession
from app.services import security as sec
from app.services.auth import hash_password

PWD = "Segreta-123!"


@pytest.fixture
def env(monkeypatch, tmp_path):
    import app.database as database
    import app.main as main_mod
    from app.config import settings
    from app.database import get_db

    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False},
                           poolclass=StaticPool, future=True)
    Base.metadata.create_all(engine)
    # expire_on_commit=True come in produzione: il middleware fa commit sulla
    # sessione (attività) e l'utente non deve restare "scaduto" dopo il detach
    TS = sessionmaker(bind=engine, expire_on_commit=True, autoflush=False)
    monkeypatch.setattr(database, "engine", engine)
    monkeypatch.setattr(database, "SessionLocal", TS)
    monkeypatch.setattr(settings, "upload_dir", tmp_path)
    monkeypatch.setattr(settings, "session_enforcement", True)
    s = TS()
    s.add_all([Tenant(id=1, name="Frame", slug="t1", is_active=True),
               Tenant(id=2, name="Altro", slug="t2", is_active=True)])
    s.flush()
    r_admin = Role(tenant_id=1, code="sc_admin", name="Admin",
                   permissions=["manage_users", "manage_settings_global", "manage_assets"], is_system=True, is_active=True)
    r_op = Role(tenant_id=1, code="sc_op", name="Operatore", permissions=["assign_resources"],
                is_system=True, is_active=True)
    s.add_all([r_admin, r_op]); s.flush()
    hp = hash_password(PWD)
    admin = User(tenant_id=1, email="admin@t1.it", full_name="Anna Admin", hashed_password=hp,
                 role=UserRole.admin, role_id=r_admin.id, is_active=True)
    op = User(tenant_id=1, email="op@t1.it", full_name="Oscar Operatore", hashed_password=hp,
              role=UserRole.viewer, role_id=r_op.id, is_active=True)
    op2 = User(tenant_id=1, email="op2@t1.it", full_name="=CMD()", hashed_password=hp,
               role=UserRole.viewer, role_id=r_op.id, is_active=True)
    s.add_all([admin, op, op2]); s.commit()

    def _override():
        yield s

    main_mod.app.dependency_overrides[get_db] = _override
    try:
        yield {"app": main_mod.app, "s": s, "admin": admin.id, "op": op.id, "op2": op2.id,
               "r_admin": r_admin.id, "r_op": r_op.id}
    finally:
        main_mod.app.dependency_overrides.pop(get_db, None)
        s.close(); engine.dispose()


def _client(env):
    return TestClient(env["app"], follow_redirects=False)


def login(env, email, password=PWD, client=None):
    c = client or _client(env)
    r = c.post("/auth/login", data={"email": email, "password": password, "next": "/dashboard"})
    return c, r


def _events(env, kind):
    return env["s"].query(SecurityEvent).filter_by(kind=kind).all()


def _session(env, user_key):
    env["s"].expire_all()  # il middleware scrive con un'altra sessione DB
    return env["s"].query(UserSession).filter_by(user_id=env[user_key]).order_by(UserSession.id.desc()).first()


# ── Sessioni ────────────────────────────────────────────────

def test_login_creates_session_and_logout_revokes(env):
    c, r = login(env, "op@t1.it")
    assert r.status_code == 303 and r.headers["location"] == "/dashboard"
    from app.services.auth import decode_token
    tok = c.cookies.get("access_token")
    assert decode_token(tok)["sid"]
    s = _session(env, "op")
    assert s and s.method == "password" and s.revoked_at is None
    assert (s.expires_at - s.created_at) == timedelta(hours=12)
    assert len(_events(env, "login_ok")) == 1 and _events(env, "login_ok")[0].ip
    assert c.get("/notifications/api/unread-count").status_code == 200
    assert env["s"].get(User, env["op"]).last_login is not None

    c.get("/auth/logout")
    assert _session(env, "op").revoked_reason == "logout"
    c.cookies.set("access_token", tok)
    assert c.get("/notifications/api/unread-count").status_code == 401
    assert len(_events(env, "logout")) == 1


def test_token_without_session_rejected(env):
    from app.services.auth import create_access_token
    c = _client(env)
    c.cookies.set("access_token", create_access_token({"sub": "op@t1.it", "tid": 1}))
    assert c.get("/notifications/api/unread-count").status_code == 401
    r = c.get("/dashboard")
    assert r.status_code == 303 and r.headers["location"].startswith("/auth/login")


def test_idle_timeout(env):
    c, _ = login(env, "op@t1.it")
    s = _session(env, "op")
    s.last_activity_at = sec._now() - timedelta(minutes=31)
    env["s"].commit()
    r = c.get("/notifications/api/unread-count")
    assert r.status_code == 401 and r.json()["session_end"] == "idle"
    assert _session(env, "op").revoked_reason == "idle"
    assert len(_events(env, "session_idle")) == 1
    r = c.get("/dashboard")
    assert r.status_code == 303 and "reason=idle" in r.headers["location"]   # anche dopo: resta il motivo
    # pagina di login con il messaggio
    assert "inattività" in _client(env).get("/auth/login?reason=idle").text


def test_idle_redirect_has_reason_for_pages(env):
    c, _ = login(env, "op@t1.it")
    s = _session(env, "op")
    s.last_activity_at = sec._now() - timedelta(minutes=45)
    env["s"].commit()
    r = c.get("/dashboard")
    assert r.status_code == 303 and "reason=idle" in r.headers["location"]


def test_max_duration(env):
    c, _ = login(env, "op@t1.it")
    s = _session(env, "op")
    s.expires_at = sec._now() - timedelta(seconds=1)
    env["s"].commit()
    r = c.get("/notifications/api/unread-count")
    assert r.status_code == 401 and r.json()["session_end"] == "expired"


def test_background_reads_do_not_count_as_activity(env):
    assert sec.is_user_activity("GET", "/dashboard") is True
    assert sec.is_user_activity("POST", "/physical-assets/archive/api/move") is True
    assert sec.is_user_activity("GET", "/notifications/api/unread-count") is False
    assert sec.is_user_activity("GET", "/static/js/global.js") is False
    c, _ = login(env, "op@t1.it")
    s = _session(env, "op")
    old = sec._now() - timedelta(minutes=20)
    s.last_activity_at = old
    env["s"].commit()
    c.get("/notifications/api/unread-count")
    env["s"].refresh(s)
    assert s.last_activity_at == old
    st = c.get("/auth/api/session/status").json()
    assert st["enforced"] is True and 9 * 60 <= st["seconds_left"] <= 10 * 60 + 5
    j = c.post("/auth/api/session/activity").json()
    assert j["seconds_left"] >= 29 * 60
    env["s"].refresh(s)
    assert s.last_activity_at > old


# ── Blocchi e 2FA ───────────────────────────────────────────

def test_password_lockout(env):
    c = _client(env)
    for _ in range(sec.PWD_FAIL_LIMIT):
        _, r = login(env, "op@t1.it", "sbagliata", client=c)
        assert r.status_code == 401
    _, r = login(env, "op@t1.it", client=c)              # anche quella giusta
    assert r.status_code == 429 and "Troppi tentativi" in r.text
    assert len(_events(env, "login_failed")) == sec.PWD_FAIL_LIMIT
    assert len(_events(env, "login_locked")) == 1
    # l'altro utente non è bloccato
    _, r = login(env, "op2@t1.it")
    assert r.status_code == 303


def _enable_mfa(env, key) -> str:
    from app.services.mfa import setup_user_mfa
    u = env["s"].get(User, env[key])
    secret, _, _ = setup_user_mfa(u)
    u.mfa_enabled = True
    env["s"].commit()
    return secret


def test_mfa_login_lockout_and_no_reuse(env):
    secret = _enable_mfa(env, "op")
    c, r = login(env, "op@t1.it")
    assert r.status_code == 303 and r.headers["location"].startswith("/auth/mfa-challenge")
    assert _session(env, "op") is None                      # nessuna sessione prima del codice
    code = pyotp.TOTP(secret).now()
    r = c.post("/auth/mfa-verify", data={"otp": code, "next": "/dashboard"})
    assert r.status_code == 303 and r.headers["location"] == "/dashboard"
    s = _session(env, "op")
    assert s.mfa_verified and s.method == "password+2fa"
    from app.services.auth import decode_token
    assert decode_token(c.cookies.get("access_token"))["tid"] == 1   # prima mancava il tenant

    # stesso codice di nuovo: rifiutato
    c2, _ = login(env, "op@t1.it")
    r = c2.post("/auth/mfa-verify", data={"otp": code, "next": "/"})
    assert r.status_code == 401 and "già usato" in r.text
    # 5 errori → blocco
    for _ in range(sec.OTP_FAIL_LIMIT - 1):
        c2.post("/auth/mfa-verify", data={"otp": "000000", "next": "/"})
    r = c2.post("/auth/mfa-verify", data={"otp": pyotp.TOTP(secret).now(), "next": "/"})
    assert r.status_code == 429
    assert len(_events(env, "mfa_locked")) == 1


def test_role_requires_mfa(env):
    s = env["s"]
    s.get(Role, env["r_op"]).mfa_required = True
    s.commit()
    c, r = login(env, "op@t1.it")
    assert r.headers["location"].startswith("/auth/mfa-required")
    r = c.get("/notifications/api/unread-count")
    assert r.status_code == 403 and r.json()["mfa_required"] is True
    r = c.get("/dashboard")
    assert r.status_code == 303 and r.headers["location"].startswith("/auth/mfa-required")
    page = c.get("/auth/mfa-required?next=/dashboard")
    assert page.status_code == 200 and "mr-otp" in page.text
    # configurazione dalla pagina
    j = c.post("/auth/api/mfa/setup").json()
    assert j["secret"]
    assert c.post("/auth/api/mfa/verify-setup", data={"otp": "123456"}).status_code == 400
    r = c.post("/auth/api/mfa/verify-setup", data={"otp": pyotp.TOTP(j["secret"]).now()})
    assert r.status_code == 200, r.text
    assert c.get("/notifications/api/unread-count").status_code == 200
    u = s.get(User, env["op"])
    s.refresh(u)
    assert u.mfa_enabled is True
    # il ruolo la richiede: non si può disattivare
    assert c.post("/auth/api/mfa/disable", data={"otp": "000000"}).status_code == 400
    assert c.get("/auth/api/mfa/status").json()["mfa_required"] is True


def test_unverified_session_blocked_on_privileged_auth_endpoints(env):
    """/auth/ è pubblico: con 2FA obbligatoria non ancora verificata, gli
    endpoint privilegiati sotto /auth/ restano chiusi; setup e stato no."""
    env["s"].get(Role, env["r_admin"]).mfa_required = True
    env["s"].commit()
    ca, r = login(env, "admin@t1.it")
    assert r.headers["location"].startswith("/auth/mfa-required")
    data = {"email": "x2@evil.it", "full_name": "X", "password": "p", "role": "admin"}
    r = ca.post("/auth/api/users", data=data)
    assert r.status_code == 403 and r.json()["mfa_required"] is True
    assert env["s"].query(User).filter_by(email="x2@evil.it").first() is None
    assert ca.get("/auth/api/mfa/status").status_code == 200
    assert ca.get("/auth/api/session/status").status_code == 200
    assert ca.get("/auth/mfa-required").status_code == 200


def test_role_mfa_switched_on_after_login(env):
    secret = _enable_mfa(env, "admin")
    c, _ = login(env, "op@t1.it")             # op non ha 2FA
    env["s"].get(Role, env["r_op"]).mfa_required = True
    env["s"].commit()
    assert c.get("/notifications/api/unread-count").status_code == 403
    assert secret   # (l'admin non è coinvolto)


# ── Creazione utente non più pubblica ───────────────────────

def test_auth_users_endpoint_requires_manage_users(env):
    data = {"email": "x@evil.it", "full_name": "X", "password": "p", "role": "admin"}
    assert _client(env).post("/auth/api/users", data=data).status_code == 401
    c, _ = login(env, "op@t1.it")
    assert c.post("/auth/api/users", data=data).status_code == 403
    ca, _ = login(env, "admin@t1.it")
    r = ca.post("/auth/api/users", data=data)
    assert r.status_code == 200
    assert env["s"].query(User).filter_by(email="x@evil.it").one().tenant_id == 1


# ── Amministrazione ─────────────────────────────────────────

def test_admin_policy(env):
    ca, _ = login(env, "admin@t1.it")
    j = ca.get("/admin/security/api/policy").json()
    assert j["policy"]["idle_minutes"] == 30 and j["policy"]["session_hours"] == 12
    assert j["policy"]["inactive_days"] == 90 and j["policy"]["baseline_at"]
    assert {r["name"] for r in j["roles"]} == {"Admin", "Operatore"}
    assert ca.put("/admin/security/api/policy", data={"idle_minutes": "2"}).status_code == 400
    r = ca.put("/admin/security/api/policy", data={"idle_minutes": "45", "mfa_roles_json": f"[{env['r_op']}]"})
    assert r.status_code == 200 and r.json()["policy"]["idle_minutes"] == 45
    assert env["s"].get(Role, env["r_op"]).mfa_required is True
    assert _events(env, "policy_changed")[0].detail.startswith("idle_minutes=45")
    co, _ = login(env, "op2@t1.it")
    assert co.get("/admin/security/api/policy").status_code == 403
    assert co.get("/admin/security/").status_code in (303, 403)   # pagina: redirect/403, mai 200
    assert ca.get("/admin/security/").status_code == 200


def test_admin_sessions_reset_mfa_and_disable(env):
    ca, _ = login(env, "admin@t1.it")
    co, _ = login(env, "op@t1.it")
    rows = ca.get("/admin/security/api/sessions").json()
    assert {r["email"] for r in rows} == {"admin@t1.it", "op@t1.it"}
    assert [r["current"] for r in rows if r["email"] == "admin@t1.it"] == [True]
    sid = next(r["id"] for r in rows if r["email"] == "op@t1.it")
    assert ca.post(f"/admin/security/api/sessions/{sid}/revoke").status_code == 200
    r = co.get("/notifications/api/unread-count")
    assert r.status_code == 401 and r.json()["session_end"] == "admin"

    _enable_mfa(env, "op")
    co, _ = login(env, "op2@t1.it")
    assert ca.post(f"/admin/security/api/users/{env['op']}/reset-mfa").status_code == 200
    u = env["s"].get(User, env["op"])
    env["s"].refresh(u)
    assert u.mfa_enabled is False and u.mfa_secret_encrypted is None
    assert len(_events(env, "mfa_reset")) == 1
    # chiudi tutte le sessioni di op2
    assert ca.post(f"/admin/security/api/users/{env['op2']}/revoke-sessions").json()["revoked"] == 1
    assert co.get("/notifications/api/unread-count").status_code == 401
    # disattivazione dall'amministrazione utenti: sessioni chiuse
    co, _ = login(env, "op2@t1.it")
    assert ca.put(f"/admin/api/users/{env['op2']}", data={"is_active": "false"}).status_code == 200
    assert co.get("/notifications/api/unread-count").status_code == 401
    assert len(_events(env, "account_disabled")) == 1


def test_account_review_and_log(env):
    ca, _ = login(env, "admin@t1.it")
    login(env, "op@t1.it", "sbagliata")
    rows = ca.get("/admin/security/api/review").json()
    by = {r["email"]: r for r in rows}
    assert by["admin@t1.it"]["open_sessions"] == 1 and by["admin@t1.it"]["last_access"]
    assert "manage_users" in by["admin@t1.it"]["permissions"]
    r = ca.get("/admin/security/api/review.csv")
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    t = r.content.decode("utf-8-sig")
    assert "Revisione account" in t and "admin@t1.it" in t and "Verificato da" in t
    assert "'=CMD()" in t                                  # niente formule in Excel
    assert len(_events(env, "account_review_export")) == 1
    ev = ca.get("/admin/security/api/events?kind=login_failed").json()
    assert len(ev) == 1 and ev[0]["email"] == "op@t1.it"
    assert ca.get("/admin/security/api/events?kind=bogus").status_code == 400
    assert ca.get("/admin/security/api/events?q=op@t1").json()
    csv_ = ca.get("/admin/security/api/events.csv").content.decode("utf-8-sig")
    assert "login_failed" in csv_ and "op@t1.it" in csv_


# ── Account inutilizzati / pulizia ──────────────────────────

def test_disable_inactive_accounts(env):
    s = env["s"]
    old = sec._now() - timedelta(days=120)
    sec.set_policy(s, 1, {})
    t = s.get(Tenant, 1)
    t.security_policy = {**t.security_policy, "baseline_at": old.isoformat()}
    for k in ("admin", "op", "op2"):
        u = s.get(User, env[k]); u.created_at = old
    s.get(User, env["op2"]).last_login = sec._now() - timedelta(days=5)
    s.commit()
    ids = sec.disable_inactive_accounts(s, 1)
    assert ids == [env["op"]]                       # admin = ultimo amministratore, op2 recente
    assert s.get(User, env["op"]).is_active is False and s.get(User, env["admin"]).is_active is True
    assert len(_events(env, "account_inactive")) == 1
    # regola spenta
    s.get(User, env["op2"]).last_login = old
    sec.set_policy(s, 1, {"inactive_days": 0})
    s.commit()
    assert sec.disable_inactive_accounts(s, 1) == []


def test_new_policy_never_disables_on_deploy(env):
    s = env["s"]
    for k in ("op", "op2"):
        u = s.get(User, env[k]); u.created_at = sec._now() - timedelta(days=500); u.last_login = None
    s.commit()
    assert sec.disable_inactive_accounts(s, 1) == []   # baseline = oggi


def test_cleanup(env):
    s = env["s"]
    s.add(SecurityEvent(tenant_id=1, kind="login_ok", created_at=sec._now() - timedelta(days=400)))
    s.add(SecurityEvent(tenant_id=1, kind="login_ok", created_at=sec._now() - timedelta(days=10)))
    s.commit()
    assert sec.cleanup(s)["events"] == 1
    assert s.query(SecurityEvent).count() == 1


def test_security_page_and_idle_script(env):
    ca, _ = login(env, "admin@t1.it")
    t = ca.get("/admin/security/").text
    assert 'id="sc-tabs"' in t and "/static/js/session_idle.js" in t and 'href="/admin/security/"' in t
