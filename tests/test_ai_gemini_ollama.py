"""α.172.336 — Gemini sul loop strumenti (endpoint compatibile OpenAI, thought
signature conservata), vecchio percorso ```action``` tolto, indirizzo dei
server AI (Ollama ecc.) scelto solo dall'amministratore."""
import pytest

from app.models import Role
from app.models import models as m
from app.services import ai_provider as ap
from app.services.auth import hash_password

SIG = {"google": {"thought_signature": "abc=="}}
TOOL = {"name": "search_clients", "description": "d",
        "input_schema": {"type": "object", "additionalProperties": False,
                         "properties": {"q": {"type": "string", "default": ""}}}}


def _gemini(responses, captured):
    p = ap.GeminiProvider(ap.ProviderConfig(provider="gemini", api_key="k", model="gemini-3-pro-preview"))
    it = iter(responses)

    class _Resp:
        def __init__(self, data): self._d = data
        def raise_for_status(self): pass
        def json(self): return self._d

    class _Client:
        def __init__(self, *a, **kw): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def post(self, url, headers=None, json=None):
            captured.append({"url": url, "headers": headers, "json": json})
            return _Resp(next(it))
    return p, _Client


def _call_resp():
    return {"choices": [{"message": {"content": "", "tool_calls": [{
        "id": "c1", "type": "function", "extra_content": SIG,
        "function": {"name": "search_clients", "arguments": "{\"q\": \"rai\"}"}}]}}],
        "usage": {"prompt_tokens": 50, "completion_tokens": 10}}


def test_gemini_tools_roundtrip_keeps_signature(monkeypatch):
    captured = []
    p, client = _gemini([_call_resp(), {"choices": [{"message": {"content": "fatto"}}]}], captured)
    monkeypatch.setattr(ap.httpx, "Client", client)
    assert p.supports_tools() and p.supports_vision()

    msgs = [{"role": "user", "content": "cerca rai"}]
    r1 = p.chat_with_tools(msgs, "SYS", [TOOL], max_tokens=100)
    assert r1.tool_uses[0].name == "search_clients" and r1.tool_uses[0].input == {"q": "rai"}
    body = captured[0]["json"]
    assert captured[0]["url"].endswith("/v1beta/openai/chat/completions")
    assert captured[0]["headers"]["Authorization"] == "Bearer k"
    assert body["max_tokens"] >= 4096                      # ragionamento non tronca la risposta
    params = body["tools"][0]["function"]["parameters"]
    assert "additionalProperties" not in params and "default" not in params["properties"]["q"]

    msgs += [r1.raw_assistant_message,
             {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "c1", "content": "[]"}]}]
    r2 = p.chat_with_tools(msgs, "SYS", [TOOL])
    assert r2.text == "fatto"
    sent = [mm for mm in captured[1]["json"]["messages"] if mm.get("tool_calls")][0]
    assert sent["tool_calls"][0]["extra_content"] == SIG


def test_signature_not_sent_to_other_providers():
    from app.services.openai_tools import to_openai_messages
    hist = [{"role": "assistant", "content": [{"type": "tool_use", "id": "c1", "name": "x",
                                               "input": {}, "extra_content": SIG}]}]
    assert "extra_content" not in to_openai_messages(hist, None)[0]["tool_calls"][0]
    clean = ap._without_foreign_fields(hist)
    assert "extra_content" not in clean[0]["content"][0]
    assert "extra_content" in hist[0]["content"][0]         # originale intatto


def test_build_system_prompt_has_no_legacy_branch():
    p = ap  # noqa
    from app.services.ai_assistant import build_system_prompt
    import app.services.ai_assistant as aa
    assert not hasattr(aa, "chat_with_assistant")
    assert build_system_prompt(None, use_tools=False) == build_system_prompt(None, use_tools=True)


def _user(db, email, perms):
    if not db.get(m.Tenant, 1):
        db.add(m.Tenant(id=1, name="T1", slug="t1", default_currency="EUR")); db.flush()
    r = Role(tenant_id=1, code="r_" + email.split("@")[0], name=email, permissions=perms,
             is_system=True, is_active=True)
    db.add(r); db.flush()
    u = m.User(tenant_id=1, email=email, full_name=email, hashed_password=hash_password("Segreta-123!"),
               role=m.UserRole.staff, role_id=r.id, is_active=True)
    db.add(u); db.flush()
    return u


from tests.test_mcp_connector import env  # noqa: E402,F401  (fixture app + DB in memoria)


def test_settings_save_rejects_base_url_for_non_admin(env):
    from app.services.auth import create_access_token
    c, s = env
    c.cookies.set("access_token", create_access_token({"sub": "a@t.local", "tid": 1}))
    r = c.post("/settings/api/ai/save", data={"provider": "ollama", "base_url": "http://169.254.169.254"})
    assert r.status_code == 403                      # non admin: impostazioni AI chiuse
    role = s.query(Role).filter(Role.code == "manager").one()
    role.permissions = [*role.permissions, "manage_roles"]
    s.commit()
    r = c.post("/settings/api/ai/save", data={"provider": "ollama", "base_url": "http://gpu.lan:11434"})
    assert r.status_code == 200, r.text
    prov = next(p for p in c.get("/settings/api/ai").json()["providers"] if p["id"] == "ollama")
    assert prov["can_set_base_url"] is True and prov["config"]["base_url"] == "http://gpu.lan:11434"


def test_base_url_only_for_admin(db):
    staff = _user(db, "staff@x.it", ["view_planning"])
    admin = _user(db, "boss@x.it", ["manage_roles"])
    for u in (staff, admin):
        db.add(m.UserAISettings(user_id=u.id, provider="ollama", model="llama3",
                                base_url="http://10.0.0.5:11434"))
        u.active_ai_provider = "ollama"
    db.flush()
    assert not ap.can_set_base_url(staff) and ap.can_set_base_url(admin)
    assert ap._user_config(staff.id, db).base_url is None          # usa l'indirizzo predefinito
    assert ap._user_config(admin.id, db).base_url == "http://10.0.0.5:11434"
