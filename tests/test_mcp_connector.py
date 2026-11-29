"""α.172.334 — Connettore MCP per Claude: server /mcp, OAuth 2.1 con PKCE,
token personali, permessi, estensione locale."""
import base64
import hashlib
import io
import json
import secrets
import zipfile
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.models.models import AIAction, Base, Client, McpToken, Role, Tenant, User, UserRole
from app.services import mcp_auth
from app.services.auth import create_access_token

REDIRECT = "https://claude.ai/api/mcp/auth_callback"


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
    s.add(Tenant(id=1, name="T", slug="t", is_active=True))
    s.flush()
    full = Role(tenant_id=1, code="manager", name="Mgr", is_system=True, is_active=True,
                permissions=["view_clients", "edit_clients", "view_projects", "view_pricelist",
                             "view_planning", "view_quotes"])
    none = Role(tenant_id=1, code="viewer", name="Viewer", is_system=True, is_active=True, permissions=[])
    s.add_all([full, none])
    s.flush()
    s.add(User(id=1, tenant_id=1, email="a@t.local", full_name="Anna", hashed_password="x",
               role=UserRole.manager, role_id=full.id, is_active=True))
    s.add(User(id=2, tenant_id=1, email="v@t.local", full_name="Vito", hashed_password="x",
               role=UserRole.viewer, role_id=none.id, is_active=True))
    s.add(Client(id=1, tenant_id=1, name="Wildside srl"))
    s.commit()
    main_mod.app.dependency_overrides[get_db] = lambda: s
    with TestClient(main_mod.app) as c:
        yield c, s
    main_mod.app.dependency_overrides.pop(get_db, None)


def _pat(s, uid=1):
    u = s.query(User).get(uid)
    plain, _ = mcp_auth.create_pat(s, u, "test")
    s.commit()
    return plain


def _rpc(c, token, method, params=None, mid=1):
    body = {"jsonrpc": "2.0", "method": method, "params": params or {}}
    if mid is not None:
        body["id"] = mid
    return c.post("/mcp", json=body, headers={"Authorization": f"Bearer {token}"})


def test_unauthorized_points_to_metadata(env):
    c, _ = env
    r = c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
    assert r.status_code == 401
    assert "resource_metadata=" in r.headers["www-authenticate"]
    meta = c.get("/.well-known/oauth-protected-resource").json()
    assert meta["resource"].endswith("/mcp")
    asm = c.get("/.well-known/oauth-authorization-server").json()
    assert asm["code_challenge_methods_supported"] == ["S256"]
    assert asm["registration_endpoint"].endswith("/oauth/register")
    assert c.get("/mcp").status_code == 405


def test_initialize_list_and_read(env):
    c, s = env
    tok = _pat(s)
    r = _rpc(c, tok, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                    "clientInfo": {"name": "t", "version": "1"}})
    res = r.json()["result"]
    assert res["protocolVersion"] == "2025-06-18" and res["serverInfo"]["name"] == "claqo"
    assert "Claqo" in res["instructions"]
    assert _rpc(c, tok, "notifications/initialized", mid=None).status_code == 202
    tools = {t["name"]: t for t in _rpc(c, tok, "tools/list").json()["result"]["tools"]}
    assert "search_clients" in tools and "web_search" not in tools
    assert tools["search_clients"]["annotations"]["readOnlyHint"] is True
    assert tools["propose_client"]["annotations"]["destructiveHint"] is True
    assert "propose_quote" not in tools          # serve edit_quotes
    out = _rpc(c, tok, "tools/call", {"name": "search_clients", "arguments": {"query": "wild"}}).json()
    assert out["result"]["isError"] is False
    assert json.loads(out["result"]["content"][0]["text"])["clients"][0]["name"] == "Wildside srl"


def test_mutation_applies_and_is_audited(env):
    c, s = env
    tok = _pat(s)
    out = _rpc(c, tok, "tools/call", {"name": "propose_client",
                                      "arguments": {"name": "Nuova Produzione srl"}}).json()
    assert out["result"]["isError"] is False, out
    assert s.query(Client).filter_by(name="Nuova Produzione srl").count() == 1
    act = s.query(AIAction).filter_by(action_type="propose_client").one()
    assert act.status == "applied" and act.tool_use_id == "mcp" and act.user_id == 1


def test_permissions_enforced(env):
    c, s = env
    tok = _pat(s, uid=2)
    names = [t["name"] for t in _rpc(c, tok, "tools/list").json()["result"]["tools"]]
    assert "search_clients" not in names and "propose_client" not in names
    out = _rpc(c, tok, "tools/call", {"name": "propose_client", "arguments": {"name": "X"}}).json()
    assert out["result"]["isError"] is True
    assert s.query(Client).filter_by(name="X").count() == 0
    assert _rpc(c, tok, "tools/call", {"name": "nope"}).json()["error"]["code"] == -32602
    assert _rpc(c, tok, "boh").json()["error"]["code"] == -32601


def test_revoked_expired_and_origin(env):
    c, s = env
    tok = _pat(s)
    assert c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
                  headers={"Authorization": f"Bearer {tok}", "Origin": "https://evil.example"}).status_code == 403
    row = s.query(McpToken).one()
    mcp_auth.revoke_for_user(s, s.query(User).get(1), row.id)
    s.commit()
    assert _rpc(c, tok, "ping").status_code == 401


def _pkce():
    v = secrets.token_urlsafe(40)
    ch = base64.urlsafe_b64encode(hashlib.sha256(v.encode()).digest()).rstrip(b"=").decode()
    return v, ch


def test_oauth_flow_with_pkce_and_refresh_rotation(env):
    c, s = env
    assert c.post("/oauth/register", json={"redirect_uris": ["https://evil.example/cb"]}).status_code == 400
    reg = c.post("/oauth/register", json={"redirect_uris": [REDIRECT], "client_name": "Claude",
                                          "token_endpoint_auth_method": "none"}).json()
    cid = reg["client_id"]
    verifier, challenge = _pkce()
    q = {"response_type": "code", "client_id": cid, "redirect_uri": REDIRECT, "state": "xyz",
         "code_challenge": challenge, "code_challenge_method": "S256", "resource": "http://testserver/mcp"}

    # senza login → pagina di login con ritorno in un solo parametro
    r = c.get("/oauth/authorize", params=q, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/auth/login?next=/oauth/authorize/resume?r=")
    resume = r.headers["location"].split("next=", 1)[1]
    back = c.get(resume, follow_redirects=False)
    assert back.headers["location"].startswith("/oauth/authorize?") and "client_id=" + cid in back.headers["location"]

    # loggato → consenso
    c.cookies.set("access_token", create_access_token({"sub": "a@t.local", "tid": 1}))
    page = c.get("/oauth/authorize", params=q)
    assert page.status_code == 200 and "Claude" in page.text and 'name="sig"' in page.text
    import re
    form = dict(re.findall(r'name="(\w+)" value="([^"]*)"', page.text))
    form["decision"] = "allow"
    form = {k: v.replace("&amp;", "&") for k, v in form.items()}
    r = c.post("/oauth/authorize", data=form, follow_redirects=False)
    assert r.status_code == 303
    loc = urlparse(r.headers["location"])
    assert f"{loc.scheme}://{loc.netloc}{loc.path}" == REDIRECT
    qs = parse_qs(loc.query)
    assert qs["state"] == ["xyz"]
    code = qs["code"][0]

    bad = c.post("/oauth/token", data={"grant_type": "authorization_code", "code": code, "client_id": cid,
                                       "redirect_uri": REDIRECT, "code_verifier": "sbagliato"})
    assert bad.status_code == 400 and bad.json()["error"] == "invalid_grant"
    tok = c.post("/oauth/token", data={"grant_type": "authorization_code", "code": code, "client_id": cid,
                                       "redirect_uri": REDIRECT, "code_verifier": verifier})
    # il primo tentativo sbagliato non ha consumato il codice
    assert tok.status_code == 200, tok.text
    t = tok.json()
    assert t["token_type"] == "Bearer" and t["access_token"].startswith("mcp_")
    assert _rpc(c, t["access_token"], "ping").json()["result"] == {}

    r1 = c.post("/oauth/token", data={"grant_type": "refresh_token", "client_id": cid,
                                      "refresh_token": t["refresh_token"]}).json()
    assert r1["access_token"] != t["access_token"]
    assert _rpc(c, r1["access_token"], "ping").status_code == 200
    # riuso del refresh vecchio → revoca tutta la famiglia
    assert c.post("/oauth/token", data={"grant_type": "refresh_token", "client_id": cid,
                                        "refresh_token": t["refresh_token"]}).status_code == 400
    assert _rpc(c, r1["access_token"], "ping").status_code == 401
    # riuso del codice → rifiutato
    again = c.post("/oauth/token", data={"grant_type": "authorization_code", "code": code, "client_id": cid,
                                         "redirect_uri": REDIRECT, "code_verifier": verifier})
    assert again.status_code == 400


def test_code_reuse_revokes_issued_tokens(env):
    c, s = env
    cid = c.post("/oauth/register", json={"redirect_uris": [REDIRECT]}).json()["client_id"]
    verifier, ch = _pkce()
    u = s.query(User).get(1)
    client = mcp_auth.get_client(s, cid)
    code = mcp_auth.issue_code(s, u, client, {"redirect_uri": REDIRECT, "code_challenge": ch})
    s.commit()
    data = {"grant_type": "authorization_code", "code": code, "client_id": cid,
            "redirect_uri": REDIRECT, "code_verifier": verifier}
    t = c.post("/oauth/token", data=data).json()
    assert _rpc(c, t["access_token"], "ping").status_code == 200
    assert c.post("/oauth/token", data=data).status_code == 400
    assert _rpc(c, t["access_token"], "ping").status_code == 401


def test_deny_returns_access_denied(env):
    c, s = env
    cid = c.post("/oauth/register", json={"redirect_uris": [REDIRECT]}).json()["client_id"]
    _, ch = _pkce()
    q = {"response_type": "code", "client_id": cid, "redirect_uri": REDIRECT, "state": "s1",
         "code_challenge": ch, "code_challenge_method": "S256"}
    c.cookies.set("access_token", create_access_token({"sub": "a@t.local", "tid": 1}))
    ts = 0
    r = c.post("/oauth/authorize", data={**q, "ts": ts, "sig": "x", "decision": "allow"}, follow_redirects=False)
    assert r.status_code == 400          # firma non valida → nessun codice
    page = c.get("/oauth/authorize", params={**q, "code_challenge_method": "plain"})
    assert page.status_code == 400       # solo S256


def test_settings_tokens_and_extension(env):
    c, s = env
    c.cookies.set("access_token", create_access_token({"sub": "a@t.local", "tid": 1}))
    info = c.get("/settings/api/mcp").json()
    assert info["mcp_url"].endswith("/mcp") and info["tokens"] == []
    new = c.post("/settings/api/mcp/tokens", data={"label": "Portatile"}).json()
    assert new["token"].startswith("mcp_p_")
    lst = c.get("/settings/api/mcp").json()["tokens"]
    assert lst[0]["label"] == "Portatile" and "token" not in lst[0]
    z = zipfile.ZipFile(io.BytesIO(c.get("/settings/api/mcp/extension.mcpb").content))
    names = set(z.namelist())
    assert {"manifest.json", "server/index.js"} <= names
    man = json.loads(z.read("manifest.json"))
    assert man["manifest_version"] == "0.3" and man["user_config"]["token"]["sensitive"] is True
    assert c.delete(f"/settings/api/mcp/tokens/{lst[0]['id']}").json()["ok"] is True
    assert _rpc(c, new["token"], "ping").status_code == 401
