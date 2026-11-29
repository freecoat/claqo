"""α.172.330 — Catalogo modelli AI letto dai fornitori: aggiornamento, menu,
avvisi su modelli nuovi/dismessi, quirk dei parametri."""
from datetime import datetime
from types import SimpleNamespace as NS

import httpx
import pytest

from app.models.models import AIModelCatalog, Notification, User, UserAISettings
from app.services import ai_models_catalog as cat


def _fetch(models):
    def fn(client, api_key, base_url=None):
        return [dict(m) for m in models]
    return fn


def _m(mid, day, **kw):
    return {"model_id": mid, "released_at": datetime(2026, 1, day), **kw}


@pytest.fixture
def user(db):
    u = User(email="ai@test.local", full_name="AI", hashed_password="x", tenant_id=1)
    db.add(u)
    db.flush()
    return u


def test_family_and_dated():
    assert cat.family("claude-sonnet-4-6") == cat.family("claude-sonnet-5-5") == {"claude", "sonnet"}
    assert cat.family("gpt-4o-mini") != cat.family("gpt-4o")
    assert cat.family("llama3.1:70b") == {"llama3"} or cat.family("llama3.1:70b") == frozenset()
    assert cat.is_dated("claude-haiku-4-5-20251001")
    assert cat.is_dated("gpt-4o-2024-08-06")
    assert not cat.is_dated("claude-sonnet-5-5")


def test_first_refresh_no_notifications_then_new_and_retired(db, user):
    db.add(UserAISettings(user_id=user.id, provider="claude", model="claude-sonnet-4-6",
                          api_key_encrypted="x"))
    db.flush()
    r = cat.refresh(db, "claude", api_key="k", fetch=_fetch([
        _m("claude-sonnet-4-6", 1), _m("claude-opus-4-7", 2)]))
    assert r["ok"] and r["new"] == [] and r["retired"] == []
    assert db.query(Notification).count() == 0

    # esce Sonnet 5.5, sparisce Opus 4.7
    r = cat.refresh(db, "claude", api_key="k", fetch=_fetch([
        _m("claude-sonnet-4-6", 1), _m("claude-sonnet-5-5", 20, display_name="Claude Sonnet 5.5"),
        _m("claude-haiku-5-5", 21)]))
    assert set(r["new"]) == {"claude-sonnet-5-5", "claude-haiku-5-5"}
    assert r["retired"] == ["claude-opus-4-7"]
    notes = db.query(Notification).all()
    # solo la stessa famiglia di chi usa Sonnet 4.6: niente avviso su Haiku
    assert len(notes) == 1 and notes[0].kind == "ai_model_new"
    assert "Sonnet 5.5" in notes[0].title and notes[0].user_id == user.id


def test_saved_model_retired_gets_replacement(db, user):
    db.add(UserAISettings(user_id=user.id, provider="claude", model="claude-sonnet-4-6",
                          api_key_encrypted="x"))
    db.flush()
    cat.refresh(db, "claude", api_key="k", fetch=_fetch([
        _m("claude-sonnet-4-6", 1), _m("claude-sonnet-5-5", 2)]))
    cat.refresh(db, "claude", api_key="k", fetch=_fetch([_m("claude-sonnet-5-5", 2)]))
    n = db.query(Notification).filter(Notification.kind == "ai_model_retired").one()
    assert n.payload["suggested"] == "claude-sonnet-5-5"

    menu = cat.models_for(db, "claude", keep="claude-sonnet-4-6")
    assert menu["catalog"] is True
    ids = [m["id"] for m in menu["models"]]
    assert ids[0] == "claude-sonnet-5-5"          # elenco fisso, ancora attivo, prima
    last = menu["models"][-1]
    assert last["id"] == "claude-sonnet-4-6" and last["retired"] and last["suggested"] == "claude-sonnet-5-5"


def test_errors_and_empty_lists_do_not_touch_catalog(db):
    cat.refresh(db, "claude", api_key="k", fetch=_fetch([_m("claude-sonnet-5-5", 1)]))

    def boom(client, key, base_url=None):
        raise httpx.HTTPStatusError("401", request=None, response=None)
    assert cat.refresh(db, "claude", api_key="bad", fetch=boom)["ok"] is False
    assert cat.refresh(db, "claude", api_key="k", fetch=_fetch([]))["ok"] is False
    row = db.query(AIModelCatalog).filter_by(model_id="claude-sonnet-5-5").one()
    assert row.retired_at is None


def test_menu_falls_back_to_static_and_hides_dated(db):
    menu = cat.models_for(db, "claude")
    assert menu["catalog"] is False and menu["models"][0]["id"] == "claude-opus-5-5"
    cat.refresh(db, "claude", api_key="k", fetch=_fetch([
        _m("claude-opus-5-5", 3), _m("claude-haiku-4-5-20251001", 1), _m("claude-fable-5-2", 4)]))
    ids = [m["id"] for m in cat.models_for(db, "claude")["models"]]
    # lo snapshot datato non compare da solo; vale come alias di claude-haiku-4-5
    assert ids == ["claude-opus-5-5", "claude-haiku-4-5", "claude-fable-5-2"]


def test_alias_matches_dated_snapshot(db):
    # l'API Claude elenca Haiku 4.5 solo come snapshot datato
    cat.refresh(db, "claude", api_key="k", fetch=_fetch([
        _m("claude-sonnet-5-5", 3), _m("claude-haiku-4-5-20251001", 1)]))
    menu = cat.models_for(db, "claude", keep="claude-haiku-4-5")["models"]
    ids = [m["id"] for m in menu]
    assert "claude-haiku-4-5" in ids and "claude-haiku-4-5-20251001" not in ids
    assert not any(m["retired"] for m in menu)


def test_ollama_scoped_by_server(db):
    cat.refresh(db, "ollama", api_key=None, base_url="http://a:11434",
                fetch=_fetch([{"model_id": "llama3.1:8b"}]))
    cat.refresh(db, "ollama", api_key=None, base_url="http://b:11434",
                fetch=_fetch([{"model_id": "qwen2.5:32b"}]))
    a = [m["id"] for m in cat.models_for(db, "ollama", base_url="http://a:11434")["models"]]
    assert a == ["llama3.1:8b"]


def test_ollama_rejects_non_http_and_credentials(db):
    for bad in ("file:///etc/passwd", "gopher://x", "http://user:pw@host:11434", "ftp://h"):
        assert cat.refresh(db, "ollama", api_key=None, base_url=bad)["ok"] is False

    def handler(request):
        return httpx.Response(302, headers={"location": "http://169.254.169.254/"})
    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        with pytest.raises(httpx.HTTPStatusError):
            cat.fetch_ollama(c, None, "http://localhost:11434")


def test_fetch_claude_parses_models_api():
    def handler(request):
        assert request.headers["x-api-key"] == "k"
        return httpx.Response(200, json={"data": [{
            "id": "claude-opus-5-5", "display_name": "Claude Opus 5.5",
            "created_at": "2026-10-01T00:00:00Z", "max_input_tokens": 1000000, "max_tokens": 128000,
            "capabilities": {"thinking": {"types": {"adaptive": {"supported": True},
                                                    "enabled": {"supported": False}}}}}],
            "has_more": False})
    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        out = cat.fetch_claude(c, "k")
    assert out[0]["model_id"] == "claude-opus-5-5" and out[0]["max_output_tokens"] == 128000
    assert out[0]["released_at"] == datetime(2026, 10, 1)


def test_fetch_openai_keeps_chat_models_only():
    def handler(request):
        return httpx.Response(200, json={"data": [
            {"id": "gpt-5", "created": 1760000000}, {"id": "text-embedding-3-large"},
            {"id": "gpt-4o-realtime-preview"}, {"id": "o4-mini"}, {"id": "dall-e-3"}]})
    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        ids = [m["model_id"] for m in cat.fetch_openai(c, "k")]
    assert ids == ["gpt-5", "o4-mini"]


def test_claude_capabilities_from_catalog(monkeypatch):
    from app.services import ai_provider as ap
    caps = {"thinking": {"types": {"adaptive": {"supported": True}, "enabled": {"supported": False}}}}
    monkeypatch.setattr(cat, "model_info", lambda p, m: {"capabilities": caps, "quirks": {}}
                        if m == "claude-nuovo-6" else {"capabilities": {}, "quirks": {}})
    assert ap.claude_is_gen5("claude-nuovo-6")
    assert not ap.claude_accepts_sampling("claude-nuovo-6")
    assert ap.claude_accepts_sampling("claude-sonnet-4-6")


def test_claude_learns_no_sampling(monkeypatch):
    from app.services import ai_provider as ap
    learned = []
    monkeypatch.setattr(cat, "record_quirk", lambda p, m, k, v=True: learned.append((p, m, k)))

    class E(Exception):
        status_code = 400
    calls = []

    def create(**kw):
        calls.append(kw)
        if "temperature" in kw or "temperature" in (kw.get("extra_body") or {}):
            raise E("temperature: not supported for this model")
        return NS(content=[NS(type="text", text="ok")], stop_reason="end_turn")
    p = ap.ClaudeProvider.__new__(ap.ClaudeProvider)
    p.model = "claude-sonnet-4-6"
    p.client = NS(messages=NS(create=create))
    assert p.complete("s", "u", max_tokens=100, temperature=0.2) == "ok"
    assert "temperature" not in calls[-1] and "extra_body" not in calls[-1]
    assert learned == [("claude", "claude-sonnet-4-6", "no_sampling")]


def test_openai_adapts_max_completion_tokens(monkeypatch):
    from app.services import ai_provider as ap
    quirks = set()
    monkeypatch.setattr(cat, "record_quirk", lambda p, m, k, v=True: quirks.add(k))
    monkeypatch.setattr(cat, "has_quirk", lambda p, m, k: k in quirks)

    class E(Exception):
        status_code = 400
    calls = []

    def create(**kw):
        calls.append(dict(kw))
        if "max_tokens" in kw:
            raise E("Unsupported parameter: 'max_tokens'. Use 'max_completion_tokens' instead.")
        if "temperature" in kw:
            raise E("Unsupported value: 'temperature' does not support 0.3")
        return NS(choices=[NS(message=NS(content="ok"))])
    p = ap.OpenAIProvider.__new__(ap.OpenAIProvider)
    p.model = "gpt-5"
    p.client = NS(chat=NS(completions=NS(create=create)))
    assert p.complete("s", "u", max_tokens=100) == "ok"
    assert calls[-1].get("max_completion_tokens") == 100 and "temperature" not in calls[-1]
    assert quirks == {"max_completion_tokens", "no_sampling"}
    n = len(calls)
    assert p.complete("s", "u") == "ok"
    assert len(calls) == n + 1      # già adattato, nessun tentativo a vuoto
