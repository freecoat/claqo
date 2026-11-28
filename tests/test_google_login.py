"""Accesso con Google (v3.5.0-alpha.172.320).

Copre: politica SSO (domini obbligatori, password solo admin, reset se
spento), state legato al browser, validazione id_token (iss/aud/exp/
email_verified/dominio), login con collegamento automatico per email,
utente inesistente/disattivato, account Google diverso, 2FA delegata o
richiesta dopo Google, password riservata agli admin, collegamento dal
profilo, scollegamento, pagina di login.
"""
import base64
import json
import time

import pyotp
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.models import Role
from app.models.models import Base, SecurityEvent, Tenant, User, UserRole, UserSession
from app.services import google_login as gl
from app.services import security as sec
from app.services.auth import hash_password

PWD = "Segreta-123!"
CID = "test-client.apps.googleusercontent.com"


def _id_token(**over):
    claims = {"iss": "https://accounts.google.com", "aud": CID, "exp": int(time.time()) + 600,
              "sub": "g-111", "email": "op@frame.it", "email_verified": True, "hd": "frame.it", "name": "Op"}
    claims.update(over)
    enc = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()
    return f"{enc({'alg': 'RS256'})}.{enc(claims)}.sig"


@pytest.fixture
def env(monkeypatch, tmp_path):
    import app.database as database
    import app.main as main_mod
    from app.config import settings
    from app.database import get_db

    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", CID)
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_SECRET", "secret")
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False},
                           poolclass=StaticPool, future=True)
    Base.metadata.create_all(engine)
    TS = sessionmaker(bind=engine, expire_on_commit=True, autoflush=False)
    monkeypatch.setattr(database, "engine", engine)
    monkeypatch.setattr(database, "SessionLocal", TS)
    monkeypatch.setattr(settings, "upload_dir", tmp_path)
    monkeypatch.setattr(settings, "session_enforcement", True)
    s = TS()
    s.add(Tenant(id=1, name="Frame", slug="t1", is_active=True)); s.flush()
    r_admin = Role(tenant_id=1, code="g_admin", name="Admin",
                   permissions=["manage_users", "manage_settings_global"], is_system=True, is_active=True)
    r_op = Role(tenant_id=1, code="g_op", name="Operatore", permissions=["assign_resources"],
                is_system=True, is_active=True)
    s.add_all([r_admin, r_op]); s.flush()
    hp = hash_password(PWD)
    admin = User(tenant_id=1, email="admin@frame.it", full_name="Anna", hashed_password=hp,
                 role=UserRole.admin, role_id=r_admin.id, is_active=True)
    op = User(tenant_id=1, email="op@frame.it", full_name="Oscar", hashed_password=hp,
              role=UserRole.viewer, role_id=r_op.id, is_active=True)
    off = User(tenant_id=1, email="off@frame.it", full_name="Off", hashed_password=hp,
               role=UserRole.viewer, role_id=r_op.id, is_active=False)
    s.add_all([admin, op, off]); s.commit()

    tokens = {"resp": {"id_token": _id_token()}}
    monkeypatch.setattr(gl, "exchange_code", lambda code: tokens["resp"])

    def _override():
        yield s

    main_mod.app.dependency_overrides[get_db] = _override
    try:
        yield {"app": main_mod.app, "s": s, "admin": admin.id, "op": op.id, "r_op": r_op.id, "tokens": tokens}
    finally:
        main_mod.app.dependency_overrides.pop(get_db, None)
        s.close(); engine.dispose()


def _client(env):
    return TestClient(env["app"], follow_redirects=False)


def _enable(env, **kw):
    sec.set_sso(env["s"], 1, {"google_enabled": True, "google_domains": "frame.it", **kw})
    env["s"].commit()


def _google(env, c=None, path="/auth/google/login?next=/projects"):
    c = c or _client(env)
    r = c.get(path)
    assert r.status_code == 303 and r.headers["location"].startswith(gl.AUTH_URL), r.headers.get("location")
    from urllib.parse import parse_qs, urlparse
    q = parse_qs(urlparse(r.headers["location"]).query)
    assert q["scope"] == ["openid email profile"]
    r2 = c.get("/auth/google/callback", params={"code": "abc", "state": q["state"][0]})
    return c, r2


def _events(env, kind):
    env["s"].expire_all()
    return env["s"].query(SecurityEvent).filter_by(kind=kind).all()


def _user(env, key):
    env["s"].expire_all()
    return env["s"].get(User, env[key])


# ── Politica ─────────────────────────────────────────────────

def test_policy_requires_domains_and_resets_password_when_off(env):
    s = env["s"]
    with pytest.raises(ValueError):
        sec.set_sso(s, 1, {"google_enabled": True})
    with pytest.raises(ValueError):
        sec.set_sso(s, 1, {"google_enabled": True, "google_domains": "not a domain!"})
    out = sec.set_sso(s, 1, {"google_enabled": True, "google_domains": "@Frame.it, frame-post.it frame.it",
                             "password_login": "admins"})
    assert out["google_domains"] == ["frame.it", "frame-post.it"] and out["password_login"] == "admins"
    # la politica di sessione non cancella la parte SSO
    sec.set_policy(s, 1, {"idle_minutes": 20})
    assert sec.get_sso(s, 1)["password_login"] == "admins"
    assert sec.set_sso(s, 1, {"google_enabled": False})["password_login"] == "all"


def test_disabled_by_default(env):
    c = _client(env)
    r = c.get("/auth/google/login")
    assert r.status_code == 303 and "gerr=disabled" in r.headers["location"]
    assert "google-login-btn" not in c.get("/auth/login").text


# ── id_token ─────────────────────────────────────────────────

@pytest.mark.parametrize("over,code", [
    ({"iss": "https://evil.example"}, "token"),
    ({"aud": "altro-client"}, "token"),
    ({"exp": int(time.time()) - 10}, "token"),
    ({"email_verified": False}, "unverified"),
    ({"hd": None, "email": "op@gmail.com"}, "domain"),
    ({"hd": "altra.it", "email": "op@altra.it"}, "domain"),
    ({"hd": "frame.it", "email": "op@altra.it"}, "domain"),
])
def test_identity_rejects(monkeypatch, over, code):
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", CID)
    with pytest.raises(gl.GoogleLoginError) as e:
        gl.identity_from_token_response({"id_token": _id_token(**over)}, domains=["frame.it"])
    assert e.value.code == code


def test_identity_ok_lowercases(monkeypatch):
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", CID)
    ident = gl.identity_from_token_response({"id_token": _id_token(email="Op@Frame.it")}, domains=["frame.it"])
    assert ident == {"sub": "g-111", "email": "op@frame.it", "name": "Op", "hd": "frame.it"}


# ── State ────────────────────────────────────────────────────

def test_state_bound_to_browser(env):
    _enable(env)
    c = _client(env)
    r = c.get("/auth/google/login")
    from urllib.parse import parse_qs, urlparse
    state = parse_qs(urlparse(r.headers["location"]).query)["state"][0]
    # altro browser (senza cookie): rifiutato
    r2 = _client(env).get("/auth/google/callback", params={"code": "x", "state": state})
    assert r2.status_code == 303 and "gerr=state" in r2.headers["location"]
    # state manomesso
    r3 = c.get("/auth/google/callback", params={"code": "x", "state": state[:-2] + "00"})
    assert "gerr=state" in r3.headers["location"]


# ── Login ────────────────────────────────────────────────────

def test_login_links_by_email_and_opens_session(env):
    _enable(env)
    c, r = _google(env)
    assert r.status_code == 303 and r.headers["location"] == "/projects"
    u = _user(env, "op")
    assert u.google_sub == "g-111" and u.google_email == "op@frame.it" and u.google_linked_at
    s = env["s"].query(UserSession).filter_by(user_id=u.id).one()
    assert s.method == "google" and s.mfa_verified is True
    assert _events(env, "google_linked") and _events(env, "login_ok")
    assert c.get("/dashboard").status_code == 200


def test_login_by_sub_after_email_change(env):
    _enable(env, google_domains="frame.it, frame-post.it")
    _google(env)
    env["tokens"]["resp"] = {"id_token": _id_token(email="oscar@frame-post.it")}
    c, r = _google(env)
    assert r.headers["location"] == "/projects"
    assert _user(env, "op").google_email == "oscar@frame-post.it"


def test_login_unknown_and_disabled_users(env):
    _enable(env)
    env["tokens"]["resp"] = {"id_token": _id_token(sub="g-999", email="nessuno@frame.it")}
    _, r = _google(env)
    assert "gerr=no_user" in r.headers["location"]
    env["tokens"]["resp"] = {"id_token": _id_token(sub="g-998", email="off@frame.it")}
    _, r = _google(env)
    assert "gerr=disabled_account" in r.headers["location"]
    assert len(_events(env, "login_google_denied")) == 2
    assert env["s"].query(User).count() == 3  # nessun utente creato


def test_login_other_google_account_for_same_email(env):
    _enable(env)
    _google(env)
    env["tokens"]["resp"] = {"id_token": _id_token(sub="g-222")}
    _, r = _google(env)
    assert "gerr=other_account" in r.headers["location"]


def test_wrong_domain_logged(env):
    _enable(env)
    env["tokens"]["resp"] = {"id_token": _id_token(hd=None, email="op@gmail.com")}
    _, r = _google(env)
    assert "gerr=domain" in r.headers["location"]
    assert _events(env, "login_google_denied")[0].detail.startswith("domain")


def test_claqo_2fa_after_google_when_not_delegated(env):
    _enable(env, google_counts_as_2fa=False)
    secret = pyotp.random_base32()
    from app.services.mfa import encrypt_secret
    u = _user(env, "op")
    u.mfa_secret_encrypted, u.mfa_enabled = encrypt_secret(secret), True
    env["s"].commit()
    c, r = _google(env)
    assert r.headers["location"].startswith("/auth/mfa-challenge")
    r2 = c.post("/auth/mfa-verify", data={"otp": pyotp.TOTP(secret).now(), "next": "/projects"})
    assert r2.status_code == 303 and r2.headers["location"] == "/projects"
    env["s"].expire_all()
    s = env["s"].query(UserSession).filter_by(user_id=env["op"]).one()
    assert s.method == "google+2fa" and s.mfa_verified


def test_role_mfa_satisfied_by_google(env):
    _enable(env)
    r = env["s"].get(Role, env["r_op"]); r.mfa_required = True; env["s"].commit()
    c, resp = _google(env)
    assert resp.headers["location"] == "/projects"
    assert c.get("/dashboard").status_code == 200


# ── Password solo admin ──────────────────────────────────────

def test_password_only_for_admins(env):
    _enable(env, password_login="admins")
    c = _client(env)
    r = c.post("/auth/login", data={"email": "op@frame.it", "password": PWD, "next": "/dashboard"})
    assert r.status_code == 403 and "auth.google_only" in r.text
    r = c.post("/auth/login", data={"email": "admin@frame.it", "password": PWD, "next": "/dashboard"})
    assert r.status_code == 303
    page = _client(env).get("/auth/login").text
    assert "google-login-btn" in page and "pwd-box" in page


# ── Profilo e admin ──────────────────────────────────────────

def test_link_from_profile_and_unlink(env):
    _enable(env)
    c = _client(env)
    c.post("/auth/login", data={"email": "admin@frame.it", "password": PWD, "next": "/dashboard"})
    assert c.get("/auth/google/api/status").json()["linked"] is False
    env["tokens"]["resp"] = {"id_token": _id_token(sub="g-admin", email="admin@frame.it")}
    _, r = _google(env, c, "/auth/google/link")
    assert r.headers["location"] == "/settings?google=linked#mfa"
    st = c.get("/auth/google/api/status").json()
    assert st["linked"] and st["google_email"] == "admin@frame.it"
    # lo stesso account Google non può essere collegato a un secondo utente
    c2 = _client(env)
    c2.post("/auth/login", data={"email": "op@frame.it", "password": PWD, "next": "/dashboard"})
    _, r = _google(env, c2, "/auth/google/link")
    assert "gerr=already_linked" in r.headers["location"]
    assert c.post("/auth/google/api/unlink").json()["ok"]
    assert _user(env, "admin").google_sub is None
    assert _events(env, "google_unlinked")


def test_link_requires_login(env):
    _enable(env)
    r = _client(env).get("/auth/google/link")
    assert r.status_code == 303 and r.headers["location"].startswith("/auth/login")


def test_admin_sso_api(env):
    c = _client(env)
    c.post("/auth/login", data={"email": "admin@frame.it", "password": PWD, "next": "/dashboard"})
    d = c.get("/admin/security/api/sso").json()
    assert d["configured"] and d["redirect_uri"].endswith("/auth/google/callback") and not d["sso"]["google_enabled"]
    r = c.put("/admin/security/api/sso", data={"google_enabled": "true", "google_domains": ""})
    assert r.status_code == 400
    r = c.put("/admin/security/api/sso", data={"google_enabled": "true", "google_domains": "frame.it",
                                               "password_login": "admins", "google_counts_as_2fa": "false"})
    assert r.status_code == 200 and r.json()["sso"]["password_login"] == "admins"
    assert any("Accesso con Google" in (e.detail or "") for e in _events(env, "policy_changed"))
    _google(env)  # collega op
    review = c.get("/admin/security/api/review").json()
    assert next(x for x in review if x["email"] == "op@frame.it")["google_email"] == "op@frame.it"
    assert c.post(f"/admin/security/api/users/{env['op']}/unlink-google").json()["ok"]
    assert _user(env, "op").google_sub is None
    # operatore senza permessi
    c2 = _client(env)
    _google(env, c2)
    assert c2.get("/admin/security/api/sso").status_code == 403
