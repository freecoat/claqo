"""Sincronizzazione directory Google Workspace (v3.5.0-alpha.172.321).

Copre: abbinamento (sub/email/alias), sospesi/archiviati/eliminati,
utenti non trovati lasciati attivi, esterni ignorati, ultimo admin
protetto, soglia in automatico, elenco vuoto, applicazione solo dei
confermati, firma JWT del service account, paginazione, API admin.
"""
import json
import urllib.parse

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.models import Role
from app.models.models import Base, SecurityEvent, Tenant, User, UserRole, UserSession
from app.services import google_directory as gd
from app.services import security as sec
from app.services.auth import hash_password

PWD = "Segreta-123!"


def _sa_json():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()).decode()
    sa = {"type": "service_account", "client_email": "sync@progetto.iam.gserviceaccount.com",
          "client_id": "1234567890", "private_key_id": "k1", "private_key": pem,
          "token_uri": "https://oauth2.googleapis.com/token"}
    return json.dumps(sa), key.public_key()


@pytest.fixture
def env(monkeypatch, tmp_path):
    import app.database as database
    import app.main as main_mod
    from app.config import settings
    from app.database import get_db

    monkeypatch.setenv("AI_KEY_ENCRYPTION_KEY", "test-key-directory-sync")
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
    r_admin = Role(tenant_id=1, code="d_admin", name="Admin",
                   permissions=["manage_users", "manage_settings_global"], is_system=True, is_active=True)
    r_op = Role(tenant_id=1, code="d_op", name="Operatore", permissions=["assign_resources"],
                is_system=True, is_active=True)
    s.add_all([r_admin, r_op]); s.flush()
    hp = hash_password(PWD)

    def mk(email, name, role, **kw):
        u = User(tenant_id=1, email=email, full_name=name, hashed_password=hp, is_active=True,
                 role=UserRole.admin if role is r_admin else UserRole.viewer, role_id=role.id, **kw)
        s.add(u)
        return u
    users = {
        "admin": mk("admin@frame.it", "Anna Admin", r_admin, google_sub="g-admin"),
        "ok": mk("ok@frame.it", "Olga", r_op, google_sub="g-ok"),
        "susp": mk("susp@frame.it", "Sara Sospesa", r_op),
        "arch": mk("arch@frame.it", "Aldo Archiviato", r_op),
        "gone": mk("gone@frame.it", "Gino Eliminato", r_op, google_sub="g-gone", google_email="gone@frame.it"),
        "tech": mk("paws@frame.it", "PAWS integrazione", r_op),
        "alias": mk("vecchia@frame.it", "Alice Alias", r_op),
        "ext": mk("ext@fornitore.it", "Esterno", r_op),
    }
    s.commit()
    sec.set_sso(s, 1, {"google_enabled": True, "google_domains": "frame.it"})
    s.commit()

    def _override():
        yield s

    main_mod.app.dependency_overrides[get_db] = _override
    try:
        yield {"app": main_mod.app, "s": s, **{k: u.id for k, u in users.items()}}
    finally:
        main_mod.app.dependency_overrides.pop(get_db, None)
        s.close(); engine.dispose()


DIRECTORY = [
    {"id": "g-admin", "primaryEmail": "admin@frame.it"},
    {"id": "g-ok", "primaryEmail": "olga.nuova@frame.it"},
    {"id": "g-s", "primaryEmail": "susp@frame.it", "suspended": True},
    {"id": "g-a", "primaryEmail": "arch@frame.it", "archived": True},
    {"id": "g-al", "primaryEmail": "alice@frame.it", "emails": [{"address": "vecchia@frame.it"}]},
]


def _by_email(p):
    return {r["email"]: r for r in p["rows"]}


def test_plan_rules(env):
    p = gd.plan(env["s"], 1, DIRECTORY)
    r = _by_email(p)
    assert r["susp@frame.it"]["status"] == "suspended" and r["susp@frame.it"]["action"] == "disable"
    assert r["arch@frame.it"]["status"] == "archived" and r["arch@frame.it"]["action"] == "disable"
    assert r["gone@frame.it"]["status"] == "deleted" and r["gone@frame.it"]["action"] == "disable"
    assert r["paws@frame.it"]["status"] == "not_found" and r["paws@frame.it"]["action"] == "none"
    assert r["vecchia@frame.it"]["status"] == "active"           # trovato tramite alias
    assert r["ok@frame.it"]["google_email"] == "olga.nuova@frame.it"  # trovato tramite sub
    assert "ext@fornitore.it" not in r                            # dominio esterno ignorato
    assert p["to_disable"] == 3 and p["matched"] == 5


def test_last_admin_never_disabled(env):
    p = gd.plan(env["s"], 1, [u for u in DIRECTORY if u["id"] != "g-admin"])
    a = _by_email(p)["admin@frame.it"]
    assert a["status"] == "deleted" and a["action"] == "none" and a["note"] == "last_admin"


def test_run_manual_applies_only_confirmed(env):
    s = env["s"]
    c = TestClient(env["app"], follow_redirects=False)
    c.post("/auth/login", data={"email": "susp@frame.it", "password": PWD, "next": "/dashboard"})
    res = gd.run(s, 1, automatic=False, only_ids={env["susp"], env["gone"]}, fetch=lambda db, tid: DIRECTORY)
    assert sorted(res["disabled_ids"]) == sorted([env["susp"], env["gone"]])
    s.expire_all()
    assert s.get(User, env["susp"]).is_active is False and s.get(User, env["arch"]).is_active is True
    sess = s.query(UserSession).filter_by(user_id=env["susp"]).one()
    assert sess.revoked_at is not None
    ev = s.query(SecurityEvent).filter_by(kind="account_disabled", user_id=env["susp"]).one()
    assert ev.method == "google-directory" and "sospeso" in ev.detail
    assert gd.get_config(s, 1)["last_run"]["disabled"] == 2
    assert c.get("/dashboard").status_code in (302, 303, 401)


def test_auto_threshold_and_empty(env):
    s = env["s"]
    # 8 da disattivare su 10 abbinati: oltre la soglia → nessuna modifica;
    # poi 3 su 10: entro la soglia (serve più di 3) → applica
    many = [u for u in DIRECTORY] + [{"id": f"x{i}", "primaryEmail": f"x{i}@frame.it"} for i in range(5)]
    for i in range(5):
        s.add(User(tenant_id=1, email=f"x{i}@frame.it", full_name=f"X{i}", hashed_password="x",
                   role=UserRole.viewer, is_active=True))
    s.commit()
    suspended_all = [{**u, "suspended": True} if u["id"].startswith("x") else u for u in many]
    res = gd.run(s, 1, automatic=True, fetch=lambda db, tid: suspended_all)
    assert res["blocked"] == "over_limit" and res["disabled"] == 0
    assert s.query(User).filter_by(is_active=False).count() == 0
    assert s.query(SecurityEvent).filter_by(kind="directory_sync").count() == 1
    res = gd.run(s, 1, automatic=True, fetch=lambda db, tid: [])
    assert res["blocked"] == "empty" and res["disabled"] == 0
    res = gd.run(s, 1, automatic=True, fetch=lambda db, tid: many)
    assert res["disabled"] == 3 and res["blocked"] is None


def test_run_error_recorded(env):
    def boom(db, tid):
        raise gd.DirectoryError("Google ha risposto 403: Not Authorized")
    with pytest.raises(gd.DirectoryError):
        gd.run(env["s"], 1, automatic=True, fetch=boom)
    lr = gd.get_config(env["s"], 1)["last_run"]
    assert lr["ok"] is False and "403" in lr["error"]


def test_access_token_signs_jwt(monkeypatch):
    sa_txt, pub = _sa_json()
    sa = gd.parse_service_account(sa_txt)
    seen = {}

    def fake(req):
        seen["url"] = req.full_url
        seen["form"] = urllib.parse.parse_qs(req.data.decode())
        return {"access_token": "tok"}
    monkeypatch.setattr(gd, "_http_json", fake)
    assert gd.access_token(sa, "it@frame.it") == "tok"
    claims = jwt.decode(seen["form"]["assertion"][0], pub, algorithms=["RS256"],
                        audience="https://oauth2.googleapis.com/token")
    assert claims["iss"] == sa["client_email"] and claims["sub"] == "it@frame.it" and claims["scope"] == gd.SCOPE
    assert seen["form"]["grant_type"] == ["urn:ietf:params:oauth:grant-type:jwt-bearer"]


def test_list_users_paginates(monkeypatch):
    pages = iter([{"users": [{"id": "1", "primaryEmail": "a@frame.it"}], "nextPageToken": "p2"},
                  {"users": [{"id": "2", "primaryEmail": "b@frame.it"}, {"id": "1", "primaryEmail": "a@frame.it"}]}])
    urls = []

    def fake(req):
        urls.append(req.full_url)
        assert req.headers["Authorization"] == "Bearer tok"
        return next(pages)
    monkeypatch.setattr(gd, "_http_json", fake)
    out = gd.list_users("tok", ["frame.it"])
    assert [u["id"] for u in out] == ["1", "2"] and "pageToken=p2" in urls[1] and "domain=frame.it" in urls[0]


@pytest.mark.parametrize("txt", ["non json", json.dumps({"type": "user"}),
                                 json.dumps({"type": "service_account", "client_email": "x"})])
def test_parse_service_account_rejects(txt):
    with pytest.raises(gd.DirectoryError):
        gd.parse_service_account(txt)


def test_token_uri_pinned_to_google(monkeypatch):
    sa_txt, _ = _sa_json()
    bad = {**json.loads(sa_txt), "token_uri": "http://169.254.169.254/x"}
    with pytest.raises(gd.DirectoryError):
        gd.parse_service_account(json.dumps(bad))
    # anche se un file vecchio lo contenesse, la richiesta va solo a Google
    seen = {}
    monkeypatch.setattr(gd, "_http_json", lambda req: seen.setdefault("url", req.full_url) and {"access_token": "t"})
    gd.access_token(bad, "it@frame.it")
    assert seen["url"] == gd.DEFAULT_TOKEN_URI


def test_admin_api(env, monkeypatch):
    s = env["s"]
    c = TestClient(env["app"], follow_redirects=False)
    c.post("/auth/login", data={"email": "admin@frame.it", "password": PWD, "next": "/dashboard"})
    d = c.get("/admin/security/api/directory").json()
    assert d["has_credentials"] is False and d["scope"] == gd.SCOPE
    # auto senza credenziali: rifiutato
    assert c.put("/admin/security/api/directory", data={"auto": "true", "admin_email": "it@frame.it"}).status_code == 400
    assert c.put("/admin/security/api/directory", files={"credentials": ("sa.json", b"{}", "application/json")},
                 data={"admin_email": "it@frame.it"}).status_code == 400
    sa_txt, _ = _sa_json()
    r = c.put("/admin/security/api/directory", files={"credentials": ("sa.json", sa_txt.encode(), "application/json")},
              data={"admin_email": "IT@frame.it", "auto": "true"})
    assert r.status_code == 200
    d = r.json()
    assert d["has_credentials"] and d["client_id"] == "1234567890" and d["admin_email"] == "it@frame.it" and d["auto"]
    assert "private_key" not in json.dumps(d)
    assert gd.auto_tenants(s) == [1]

    monkeypatch.setattr(gd, "fetch_directory", lambda db, tid: DIRECTORY)
    p = c.post("/admin/security/api/directory/preview").json()
    assert p["to_disable"] == 3
    s.expire_all()
    assert s.get(User, env["susp"]).is_active is True       # l'anteprima non cambia nulla
    r = c.post("/admin/security/api/directory/apply", data={"user_ids_json": json.dumps([env["arch"]])})
    assert r.status_code == 200 and r.json()["disabled_ids"] == [env["arch"]]
    s.expire_all()
    assert s.get(User, env["arch"]).is_active is False and s.get(User, env["susp"]).is_active is True

    r = c.put("/admin/security/api/directory", data={"remove_credentials": "true"})
    assert r.json()["has_credentials"] is False and r.json()["auto"] is False
    # operatore senza permessi
    c2 = TestClient(env["app"], follow_redirects=False)
    c2.post("/auth/login", data={"email": "ok@frame.it", "password": PWD, "next": "/dashboard"})
    assert c2.post("/admin/security/api/directory/preview").status_code == 403


# ── Ruoli dai gruppi Google (v3.5.0-alpha.172.324) ───────────

def _roles(env):
    return {r.code: r.id for r in env["s"].query(Role).all()}


def _with_groups(groups_by_id):
    return [{**u, "groups": groups_by_id.get(u["id"], [])} for u in DIRECTORY]


def test_group_rules_validation(env):
    s, ro = env["s"], _roles(env)
    with pytest.raises(gd.DirectoryError):
        gd.set_config(s, 1, group_roles=[{"group": "non-email", "role_id": ro["d_op"]}])
    with pytest.raises(gd.DirectoryError):
        gd.set_config(s, 1, group_roles=[{"group": "a@frame.it", "role_id": 99999}])
    with pytest.raises(gd.DirectoryError):
        gd.set_config(s, 1, group_roles=[{"group": "a@frame.it", "role_id": ro["d_op"]},
                                         {"group": "A@frame.it", "role_id": ro["d_admin"]}])
    cfg = gd.set_config(s, 1, group_roles=[{"group": " Admins@Frame.it ", "role_id": ro["d_admin"]},
                                           {"group": "", "role_id": None}])
    assert cfg["group_roles"] == [{"group": "admins@frame.it", "role_id": ro["d_admin"]}]
    assert gd.SCOPE_GROUPS in cfg["scope"]


def test_plan_role_changes_first_rule_wins(env):
    s, ro = env["s"], _roles(env)
    gd.set_config(s, 1, group_roles=[{"group": "admins@frame.it", "role_id": ro["d_admin"]},
                                     {"group": "staff@frame.it", "role_id": ro["d_op"]}])
    s.commit()
    p = gd.plan(s, 1, _with_groups({"g-ok": ["staff@frame.it", "admins@frame.it"],   # prima regola: admin
                                    "g-al": ["staff@frame.it"]}))                    # già operatore: nulla
    r = _by_email(p)
    assert r["ok@frame.it"]["role_to_id"] == ro["d_admin"] and r["ok@frame.it"]["role_group"] == "admins@frame.it"
    assert "role_to_id" not in r["vecchia@frame.it"]
    assert "role_to_id" not in r["susp@frame.it"]          # chi va disattivato non cambia ruolo
    assert p["role_changes"] == 1


def test_last_admin_not_demoted_by_groups(env):
    s, ro = env["s"], _roles(env)
    gd.set_config(s, 1, group_roles=[{"group": "staff@frame.it", "role_id": ro["d_op"]}])
    s.commit()
    p = gd.plan(s, 1, _with_groups({"g-admin": ["staff@frame.it"]}))
    a = _by_email(p)["admin@frame.it"]
    assert "role_to_id" not in a and a["role_note"] == "last_admin"


def test_apply_roles_only_confirmed_and_auto(env):
    s, ro = env["s"], _roles(env)
    gd.set_config(s, 1, group_roles=[{"group": "admins@frame.it", "role_id": ro["d_admin"]}])
    s.commit()
    dir_ = _with_groups({"g-ok": ["admins@frame.it"], "g-al": ["admins@frame.it"]})
    # manuale: nessun ruolo confermato → nessun cambio
    res = gd.run(s, 1, automatic=False, only_ids=set(), only_role_ids=set(), fetch=lambda db, t: dir_)
    assert res["roles_changed"] == 0
    res = gd.run(s, 1, automatic=False, only_ids=set(), only_role_ids={env["ok"]}, fetch=lambda db, t: dir_)
    s.expire_all()
    assert res["role_changed_ids"] == [env["ok"]] and s.get(User, env["ok"]).role_id == ro["d_admin"]
    assert s.get(User, env["alias"]).role_id == ro["d_op"]
    ev = s.query(SecurityEvent).filter_by(kind="role_changed", user_id=env["ok"]).one()
    assert "admins@frame.it" in ev.detail
    # automatico: applica gli altri cambi (entro la soglia)
    res = gd.run(s, 1, automatic=True, fetch=lambda db, t: dir_)
    s.expire_all()
    assert s.get(User, env["alias"]).role_id == ro["d_admin"]


def test_auto_role_changes_over_limit_blocked(env):
    s, ro = env["s"], _roles(env)
    gd.set_config(s, 1, group_roles=[{"group": "admins@frame.it", "role_id": ro["d_admin"]}])
    for i in range(5):
        s.add(User(tenant_id=1, email=f"y{i}@frame.it", full_name=f"Y{i}", hashed_password="x",
                   role=UserRole.viewer, role_id=ro["d_op"], is_active=True))
    s.commit()
    dir_ = [u for u in DIRECTORY if not u.get("suspended") and not u.get("archived")] + \
        [{"id": f"y{i}", "primaryEmail": f"y{i}@frame.it", "groups": ["admins@frame.it"]} for i in range(5)]
    res = gd.run(s, 1, automatic=True, fetch=lambda db, t: dir_)
    assert res["blocked"] == "over_limit" and res["roles_changed"] == 0


def test_fetch_attaches_groups(env, monkeypatch):
    s, ro = env["s"], _roles(env)
    sa_txt, _ = _sa_json()
    gd.save_service_account(s, 1, sa_txt)
    gd.set_config(s, 1, admin_email="it@frame.it",
                  group_roles=[{"group": "admins@frame.it", "role_id": ro["d_admin"]}])
    s.commit()
    seen = {}
    monkeypatch.setattr(gd, "access_token", lambda sa, adm, scopes=gd.SCOPE: seen.setdefault("scopes", scopes) and "tok")
    monkeypatch.setattr(gd, "list_users", lambda tok, doms: [dict(u) for u in DIRECTORY])
    monkeypatch.setattr(gd, "list_group_members", lambda tok, g: {"g-ok"})
    users = {u["id"]: u for u in gd.fetch_directory(s, 1)}
    assert users["g-ok"]["groups"] == ["admins@frame.it"] and users["g-s"]["groups"] == []
    assert gd.SCOPE_GROUPS in seen["scopes"]


def test_list_group_members_paginates(monkeypatch):
    pages = iter([{"members": [{"id": "1", "type": "USER"}, {"id": "g9", "type": "GROUP"}], "nextPageToken": "p2"},
                  {"members": [{"id": "2", "type": "USER"}]}])
    urls = []
    monkeypatch.setattr(gd, "_http_json", lambda req: (urls.append(req.full_url), next(pages))[1])
    assert gd.list_group_members("tok", "staff@frame.it") == {"1", "2"}
    assert "staff%40frame.it/members" in urls[0] and "includeDerivedMembership=true" in urls[0] and "pageToken=p2" in urls[1]


def test_api_group_roles_and_apply(env, monkeypatch):
    s, ro = env["s"], _roles(env)
    c = TestClient(env["app"], follow_redirects=False)
    c.post("/auth/login", data={"email": "admin@frame.it", "password": PWD, "next": "/dashboard"})
    rules = [{"group": "admins@frame.it", "role_id": ro["d_admin"]}]
    r = c.put("/admin/security/api/directory", data={"group_roles_json": json.dumps(rules)})
    assert r.status_code == 200 and r.json()["group_roles"] == rules
    assert c.put("/admin/security/api/directory", data={"group_roles_json": "{bad"}).status_code == 400
    monkeypatch.setattr(gd, "fetch_directory", lambda db, tid: _with_groups({"g-ok": ["admins@frame.it"]}))
    p = c.post("/admin/security/api/directory/preview").json()
    assert p["role_changes"] == 1
    r = c.post("/admin/security/api/directory/apply",
               data={"user_ids_json": "[]", "role_user_ids_json": json.dumps([env["ok"]])})
    assert r.status_code == 200 and r.json()["roles_changed"] == 1
    s.expire_all()
    assert s.get(User, env["ok"]).role_id == ro["d_admin"]
