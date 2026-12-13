"""Pannello AI passo 2: risposte progressive (v3.5.0-alpha.172.357).

Copre: ricomposizione dello stream OpenAI-compatibile (testo e argomenti degli
strumenti a pezzi), streaming DeepSeek via httpx, streaming Claude
(messages.stream), eventi del loop (turn/tool/delta), endpoint SSE
/ai/api/chat/stream con la stessa risposta finale di /ai/api/chat.
"""
import json
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.models import Role
from app.models import models as m
from app.services import ai_provider as ap
from app.services.ai_provider import ToolUse, ToolUseResponse, assemble_openai_stream


def _sse(*chunks) -> list[str]:
    lines = []
    for c in chunks:
        lines += [f"data: {json.dumps(c)}", ""]
    return lines + ["data: [DONE]", ""]


def test_assemble_openai_stream_text_and_tool_calls():
    got = []
    lines = _sse(
        {"choices": [{"delta": {"role": "assistant", "content": "Cerco "}}]},
        {"choices": [{"delta": {"content": "nel listino"}}]},
        {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "c1", "type": "function",
                                                "function": {"name": "search_pricelist", "arguments": '{"q"'}}]}}]},
        {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": ': "grading"}'}}]}}]},
        {"choices": [{"delta": {"tool_calls": [{"index": 1, "id": "c2",
                                                "function": {"name": "search_clients", "arguments": "{}"},
                                                "extra_content": {"google": {"thought_signature": "x"}}}]}}]},
        {"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 4}},
    )
    msg, usage = assemble_openai_stream(lines, got.append)
    assert got == ["Cerco ", "nel listino"]
    assert msg["content"] == "Cerco nel listino"
    assert [c["id"] for c in msg["tool_calls"]] == ["c1", "c2"]
    assert msg["tool_calls"][0]["function"] == {"name": "search_pricelist", "arguments": '{"q": "grading"}'}
    assert msg["tool_calls"][1]["extra_content"] == {"google": {"thought_signature": "x"}}
    assert usage == {"prompt_tokens": 10, "completion_tokens": 4}


def test_deepseek_streams_over_http(monkeypatch):
    seen = {}
    body = "\n".join(_sse(
        {"choices": [{"delta": {"content": "Ciao "}}]},
        {"choices": [{"delta": {"content": "Matteo"}}]},
    ))

    def handler(req: httpx.Request):
        seen["json"] = json.loads(req.content)
        seen["url"] = str(req.url)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body.encode())

    real = httpx.Client
    monkeypatch.setattr(ap.httpx, "Client", lambda timeout=None, **kw: real(transport=httpx.MockTransport(handler)))
    prov = ap.DeepseekProvider(ap.ProviderConfig(provider="deepseek", api_key="k", model="deepseek-v4-flash"))
    pieces = []
    resp = prov.chat_with_tools([{"role": "user", "content": "ciao"}], "sys", [], on_text=pieces.append)
    assert pieces == ["Ciao ", "Matteo"] and resp.text == "Ciao Matteo" and not resp.tool_uses
    assert seen["json"]["stream"] is True and seen["json"]["stream_options"] == {"include_usage": True}
    assert seen["url"].endswith("/chat/completions")


def test_openai_compat_without_stream_target_falls_back(monkeypatch):
    """Provider senza endpoint di streaming: risposta intera, on_text la riceve una volta."""
    class P(ap.OpenAICompatToolsMixin):
        model = "x"

        def _post_chat(self, payload):
            assert "stream" not in payload
            return {"choices": [{"message": {"content": "tutto insieme"}}]}

    pieces = []
    resp = P().chat_with_tools([{"role": "user", "content": "x"}], "sys", [], on_text=pieces.append)
    assert pieces == ["tutto insieme"] and resp.text == "tutto insieme"


class _FakeStream:
    def __init__(self, final):
        self.final = final

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def __iter__(self):
        yield SimpleNamespace(type="message_start")
        yield SimpleNamespace(type="text", text="Ecco ")
        yield SimpleNamespace(type="text", text="fatto")

    def get_final_message(self):
        return self.final


def test_claude_streams_with_messages_stream():
    final = SimpleNamespace(
        content=[SimpleNamespace(type="text", text="Ecco fatto")],
        stop_reason="end_turn",
        usage=SimpleNamespace(input_tokens=5, output_tokens=2, cache_read_input_tokens=0,
                              cache_creation_input_tokens=0))
    calls = {}

    class Msgs:
        def stream(self, **kw):
            calls["stream"] = kw
            return _FakeStream(final)

        def create(self, **kw):
            raise AssertionError("con on_text si usa lo streaming")

    prov = object.__new__(ap.ClaudeProvider)
    prov.client = SimpleNamespace(messages=Msgs())
    prov.model = "claude-sonnet-4-6"
    pieces = []
    resp = prov.chat_with_tools([{"role": "user", "content": "x"}], "sys", [], on_text=pieces.append)
    assert pieces == ["Ecco ", "fatto"] and resp.text == "Ecco fatto"
    assert calls["stream"]["model"] == "claude-sonnet-4-6"


class _StreamingFake:
    """Primo giro: commento + strumento di lettura; secondo giro: risposta."""

    def __init__(self):
        self.turn = 0

    def supports_tools(self):
        return True

    def chat_with_tools(self, messages, system, tools, *, on_text=None, **kw):
        self.turn += 1
        if self.turn == 1:
            if on_text:
                on_text("Cerco…")
            tu = ToolUse(id="t1", name="search_pricelist", input={"query": "grading"})
            return ToolUseResponse(text="Cerco…", tool_uses=[tu], stop_reason="tool_use",
                                   raw_assistant_message={"role": "assistant", "content": [
                                       {"type": "tool_use", "id": "t1", "name": "search_pricelist",
                                        "input": {"query": "grading"}}]})
        for p in ("Nessuna ", "voce trovata."):
            if on_text:
                on_text(p)
        return ToolUseResponse(text="Nessuna voce trovata.",
                               raw_assistant_message={"role": "assistant", "content": "Nessuna voce trovata."})


def _user(db, perms, tid=1):
    if not db.get(m.Tenant, tid):
        db.add(m.Tenant(id=tid, name=f"T{tid}", slug=f"t{tid}", default_currency="EUR"))
        db.flush()
    r = Role(tenant_id=tid, code="r1", name="r1", permissions=perms, is_system=True, is_active=True)
    db.add(r)
    db.flush()
    u = m.User(tenant_id=tid, email="u@x.it", full_name="U", hashed_password="x",
               role=m.UserRole.staff, role_id=r.id, is_active=True)
    db.add(u)
    db.flush()
    return u


def test_advance_loop_emits_turn_tool_delta(db):
    from app.services.ai_loop import advance_loop
    u = _user(db, ["view_pricelist"])
    conv = m.AIConversation(user_id=u.id)
    db.add(conv)
    db.flush()
    events = []
    out = advance_loop(db, conv, _StreamingFake(), "sys", user_message="grading?", on_event=events.append)
    assert out["done"] is True and out["text"] == "Nessuna voce trovata."
    kinds = [(e["type"], e.get("name") or e.get("text") or e.get("n")) for e in events]
    assert kinds == [("turn", 0), ("delta", "Cerco…"), ("tool", "search_pricelist"),
                     ("turn", 1), ("delta", "Nessuna "), ("delta", "voce trovata.")]
    assert events[2]["detail"] == "grading"


def test_tool_detail_short_text_only():
    from app.services.ai_loop import _tool_detail
    assert _tool_detail(ToolUse(id="a", name="x", input={"query": "  color\n grading "})) == "color grading"
    assert _tool_detail(ToolUse(id="a", name="x", input={"keywords": ["dcp", "kdm"]})) == "dcp, kdm"
    assert _tool_detail(ToolUse(id="a", name="x", input={"project_id": 4})) == ""
    assert _tool_detail(ToolUse(id="a", name="x", input={"q": "x" * 80})).endswith("…")


def test_advance_loop_without_on_event_does_not_pass_on_text(db):
    from app.services.ai_loop import advance_loop

    class Strict(_StreamingFake):
        def chat_with_tools(self, messages, system, tools, **kw):
            assert "on_text" not in kw
            return super().chat_with_tools(messages, system, tools, **kw)

    u = _user(db, ["view_pricelist"])
    conv = m.AIConversation(user_id=u.id)
    db.add(conv)
    db.flush()
    assert advance_loop(db, conv, Strict(), "sys", user_message="x")["done"] is True


@pytest.fixture
def api(monkeypatch):
    import app.database as database
    import app.main as main_mod
    import app.routers.ai as ai_router
    from app.database import get_db
    from app.services.auth import create_access_token

    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False},
                           poolclass=StaticPool, future=True)
    m.Base.metadata.create_all(engine)
    TS = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(database, "engine", engine)
    monkeypatch.setattr(database, "SessionLocal", TS)
    s = TS()
    _user(s, ["view_pricelist"])
    s.commit()

    def _override():
        yield s
    main_mod.app.dependency_overrides[get_db] = _override
    monkeypatch.setattr(ai_router, "get_provider_for_user", lambda uid, db: _StreamingFake())
    tok = create_access_token({"sub": "u@x.it", "tid": 1})
    client = TestClient(main_mod.app, headers={"Cookie": f"access_token={tok}"})
    try:
        yield {"c": client, "s": s, "TS": TS}
    finally:
        main_mod.app.dependency_overrides.pop(get_db, None)
        s.close()


def _events(text: str) -> list[dict]:
    out = []
    for frame in text.split("\n\n"):
        frame = frame.strip()
        if frame.startswith("data:"):
            out.append(json.loads(frame[5:].strip()))
    return out


def test_chat_stream_endpoint_sends_steps_then_done(api):
    r = api["c"].post("/ai/api/chat/stream", json={"messages": [{"role": "user", "content": "grading?"}]})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    evs = _events(r.text)
    assert [e["type"] for e in evs] == ["turn", "delta", "tool", "turn", "delta", "delta", "done"]
    res = evs[-1]["result"]
    assert res["reply"] == "Nessuna voce trovata." and res["error"] is None and res["conversation_id"]
    # Turno salvato nella conversazione come con /api/chat
    s2 = api["TS"]()
    msgs = s2.query(m.AIMessage).filter(m.AIMessage.conversation_id == res["conversation_id"]).all()
    assert [x.role for x in msgs] == ["user", "assistant"]
    s2.close()


def test_chat_stream_endpoint_errors_arrive_as_done(api):
    r = api["c"].post("/ai/api/chat/stream", json={"messages": []})
    evs = _events(r.text)
    assert evs[-1]["type"] == "done"
    assert evs[-1]["result"]["error"] == "http_error" and evs[-1]["result"]["status"] == 400


def test_classic_chat_endpoint_unchanged(api):
    r = api["c"].post("/ai/api/chat", json={"messages": [{"role": "user", "content": "grading?"}]})
    assert r.status_code == 200 and r.json()["reply"] == "Nessuna voce trovata."


def test_streaming_i18n_keys_in_five_languages():
    from pathlib import Path
    src = (Path(__file__).resolve().parent.parent / "app/static/js/i18n.js").read_text(encoding="utf-8")
    for key in ("cpa.step_generic", "cpa.stream_cut", "cpa.step.search_pricelist", "cpa.step.web_search"):
        line = next(ln for ln in src.splitlines() if f"'{key}'" in ln)
        for lang in ("it:", "en:", "fr:", "de:", "es:"):
            assert lang in line, (key, lang)
    js = (Path(__file__).resolve().parent.parent / "app/static/js/copilot.js").read_text(encoding="utf-8")
    assert "/ai/api/chat/stream" in js and "cp-live" in js
