"""Integrazione PAWS fase A — chiavi API (docs/INTEGRAZIONE_PAWS.md)."""
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.models.models import (
    Base, User, Role, Tenant, UserRole, ApiKey, ApiRequestLog,
)
from app.services.api_keys import (
    generate_api_key, hash_api_key, bearer_api_key, parse_allowed_ips, ip_allowed,
)
from app.services.auth import create_access_token
from app.services.clock import now_utc


# ── Unit ──────────────────────────────────────────────────────

def test_generate_key_format_and_hash():
    plain, prefix, h = generate_api_key()
    assert plain.startswith("clq_") and len(plain) > 40
    assert plain.startswith(prefix) and len(prefix) == 12
    assert h == hash_api_key(plain) and len(h) == 64
    assert generate_api_key()[0] != plain


def test_bearer_extraction():
    assert bearer_api_key("Bearer clq_abc") == "clq_abc"
    assert bearer_api_key("bearer   clq_abc ") == "clq_abc"
    assert bearer_api_key("Bearer eyJhbGciOi") is None  # JWT, non chiave Claqo
    assert bearer_api_key("Basic clq_abc") is None
    assert bearer_api_key(None) is None


def test_is_api_path():
    from app.services.api_keys import is_api_path
    assert is_api_path("/projects/api")
    assert is_api_path("/projects/api/12")
    assert is_api_path("/v1/projects")
    assert not is_api_path("/projects")
    assert not is_api_path("/apiary")


def test_allowed_ips_parse_and_match():
    ips = parse_allowed_ips("192.168.1.20\n10.0.0.0/24, ")
    assert ips == ["192.168.1.20/32", "10.0.0.0/24"]
    assert parse_allowed_ips("  ") is None
    with pytest.raises(ValueError):
        parse_allowed_ips("non-un-ip")
    assert ip_allowed(ips, "10.0.0.77")
    assert ip_allowed(ips, "192.168.1.20")
    assert not ip_allowed(ips, "192.168.1.21")
    assert not ip_allowed(ips, None)
    assert ip_allowed(None, "1.2.3.4")


# ── HTTP ──────────────────────────────────────────────────────

@pytest.fixture
def env(monkeypatch):
    import app.database as database
    import app.main as main_mod
    from app.database import get_db
    e = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False},
                      poolclass=StaticPool, future=True)
    Base.metadata.create_all(e)
    S = sessionmaker(bind=e, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(database, "engine", e)
    monkeypatch.setattr(database, "SessionLocal", S)
    s = S()
    s.add(Tenant(id=1, name="T", slug="t", is_active=True)); s.flush()
    admin_role = Role(tenant_id=1, code="admin", name="Admin",
                      permissions=["manage_api_keys", "manage_users"],
                      is_system=True, is_active=True)
    paws_role = Role(tenant_id=1, code="paws", name="Integrazione PAWS",
                     permissions=["view_acquisitions"], is_system=False, is_active=True)
    s.add_all([admin_role, paws_role]); s.flush()
    s.add(User(id=1, tenant_id=1, email="admin@t.local", full_name="Admin",
               hashed_password="x", role=UserRole.admin, role_id=admin_role.id, is_active=True))
    s.add(User(id=2, tenant_id=1, email="paws@t.local", full_name="PAWS integrazione",
               hashed_password="x", role=UserRole.viewer, role_id=paws_role.id, is_active=True))
    s.commit()
    main_mod.app.dependency_overrides[get_db] = lambda: s
    tok = create_access_token({"sub": "admin@t.local", "tid": 1})
    with TestClient(main_mod.app) as c:
        yield c, s, {"Cookie": f"access_token={tok}"}
    main_mod.app.dependency_overrides.pop(get_db, None)


def _create_key(c, admin, **extra):
    r = c.post("/admin/api/api-keys", headers=admin,
               data={"name": "PAWS", "user_id": "2", **extra})
    assert r.status_code == 200, r.text
    return r.json()


def _bearer(plain):
    return {"Authorization": f"Bearer {plain}"}


def test_create_key_returns_plain_once_and_stores_hash(env):
    c, s, admin = env
    res = _create_key(c, admin)
    plain = res["key"]
    k = s.get(ApiKey, res["id"])
    assert k.key_hash == hash_api_key(plain)
    assert plain not in (k.key_prefix, k.key_hash)
    listed = c.get("/admin/api/api-keys", headers=admin).json()
    assert listed[0]["key_prefix"] == plain[:12]
    assert "key" not in listed[0]


def test_key_authenticates_api_with_linked_user_permissions(env):
    c, s, admin = env
    plain = _create_key(c, admin)["key"]
    r = c.get("/acquisitions/api/summary", headers=_bearer(plain))
    assert r.status_code == 200, r.text
    log = s.query(ApiRequestLog).one()
    assert (log.method, log.path, log.status_code) == ("GET", "/acquisitions/api/summary", 200)
    assert s.get(ApiKey, log.api_key_id).last_used_at is not None


def test_key_respects_role_permissions(env):
    c, _, admin = env
    plain = _create_key(c, admin)["key"]
    # Il ruolo PAWS non ha manage_users
    assert c.get("/admin/api/users", headers=_bearer(plain)).status_code == 403


def test_invalid_key_is_401_json_no_cookie_fallback(env):
    c, _, admin = env
    r = c.get("/acquisitions/api/summary", headers={**admin, **_bearer("clq_falsa")})
    assert r.status_code == 401
    assert r.json()["detail"] == "Chiave API non valida"


def test_key_not_valid_on_html_pages(env):
    c, _, admin = env
    plain = _create_key(c, admin)["key"]
    r = c.get("/acquisitions", headers=_bearer(plain), follow_redirects=False)
    assert r.status_code == 403


def test_key_cannot_manage_api_keys_even_as_admin(env):
    c, s, admin = env
    # Chiave collegata all'admin (che ha manage_api_keys): comunque bloccata
    r = c.post("/admin/api/api-keys", headers=admin, data={"name": "root", "user_id": "1"})
    plain = r.json()["key"]
    r = c.post("/admin/api/api-keys", headers=_bearer(plain),
               data={"name": "altra", "user_id": "1"})
    assert r.status_code == 403
    assert s.query(ApiKey).count() == 1


def test_revoke_and_rotate(env):
    c, _, admin = env
    res = _create_key(c, admin)
    old = res["key"]
    new = c.post(f"/admin/api/api-keys/{res['id']}/rotate", headers=admin).json()["key"]
    assert new != old
    assert c.get("/acquisitions/api/summary", headers=_bearer(old)).status_code == 401
    assert c.get("/acquisitions/api/summary", headers=_bearer(new)).status_code == 200
    c.post(f"/admin/api/api-keys/{res['id']}/revoke", headers=admin)
    assert c.get("/acquisitions/api/summary", headers=_bearer(new)).status_code == 401


def test_expired_key_rejected(env):
    c, s, admin = env
    res = _create_key(c, admin)
    k = s.get(ApiKey, res["id"])
    k.expires_at = now_utc() - timedelta(minutes=1)
    s.commit()
    assert c.get("/acquisitions/api/summary", headers=_bearer(res["key"])).status_code == 401


def test_ip_allowlist_enforced(env):
    c, _, admin = env
    plain = _create_key(c, admin, allowed_ips="10.0.0.0/8")["key"]
    # TestClient si presenta come host "testclient": fuori allowlist
    assert c.get("/acquisitions/api/summary", headers=_bearer(plain)).status_code == 401


def test_inactive_user_disables_key(env):
    c, s, admin = env
    plain = _create_key(c, admin)["key"]
    s.get(User, 2).is_active = False
    s.commit()
    assert c.get("/acquisitions/api/summary", headers=_bearer(plain)).status_code == 401


def test_no_escalation_when_minting_keys(env):
    """Chi ha solo manage_api_keys non può creare/rigenerare chiavi per
    utenti con permessi superiori (es. admin)."""
    c, s, admin = env
    mgr_role = Role(tenant_id=1, code="keymgr", name="Gestore chiavi",
                    permissions=["manage_api_keys", "view_acquisitions"],
                    is_system=False, is_active=True)
    s.add(mgr_role); s.flush()
    s.add(User(id=3, tenant_id=1, email="mgr@t.local", full_name="Mgr",
               hashed_password="x", role=UserRole.manager, role_id=mgr_role.id, is_active=True))
    s.commit()
    mgr = {"Cookie": f"access_token={create_access_token({'sub': 'mgr@t.local', 'tid': 1})}"}
    # Verso admin: negato
    r = c.post("/admin/api/api-keys", headers=mgr, data={"name": "x", "user_id": "1"})
    assert r.status_code == 403
    # Verso utente PAWS (permessi ⊆ propri): ok
    r = c.post("/admin/api/api-keys", headers=mgr, data={"name": "paws", "user_id": "2"})
    assert r.status_code == 200, r.text
    # Rigenerare una chiave dell'admin: negato
    admin_key = c.post("/admin/api/api-keys", headers=admin,
                       data={"name": "root", "user_id": "1"}).json()
    r = c.post(f"/admin/api/api-keys/{admin_key['id']}/rotate", headers=mgr)
    assert r.status_code == 403


def test_create_validation(env):
    c, _, admin = env
    assert c.post("/admin/api/api-keys", headers=admin,
                  data={"name": "x", "user_id": "2", "allowed_ips": "boh"}).status_code == 400
    assert c.post("/admin/api/api-keys", headers=admin,
                  data={"name": "x", "user_id": "99"}).status_code == 404
    assert c.post("/admin/api/api-keys", headers=admin,
                  data={"name": "x", "user_id": "2",
                        "expires_at": "2000-01-01T00:00:00"}).status_code == 400


def test_api_keys_page_renders(env):
    c, _, admin = env
    r = c.get("/admin/api-keys", headers=admin)
    assert r.status_code == 200
    assert "admin_api_keys" in r.text or "Chiavi API" in r.text
