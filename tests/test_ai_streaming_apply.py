"""Pannello AI: seguito in streaming dopo Applica / Rifiuta (v3.5.0-alpha.172.369).

Primo turno: il modello propone un cliente (azione da approvare). Dopo
Applica (o Rifiuta) il loop riprende e il seguito arriva come eventi SSE:
`applied` subito, poi turn/delta, infine `done` con la stessa risposta
dell'endpoint classico.
"""
import json

from app.models import models as m
from app.services.ai_provider import ToolUse, ToolUseResponse
from tests.test_ai_streaming import _events, _user  # noqa: F401
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool


class _ProposeThenTalk:
    """Turno 1: propone il cliente. Dopo la risposta all'azione: testo a pezzi."""

    def supports_tools(self):
        return True

    def chat_with_tools(self, messages, system, tools, *, on_text=None, **kw):
        last = messages[-1]
        is_resume = isinstance(last.get("content"), list) and any(
            isinstance(b, dict) and b.get("type") == "tool_result" for b in last["content"])
        if not is_resume:
            tu = ToolUse(id="tu1", name="propose_client", input={"name": "Wildside"})
            return ToolUseResponse(text="Propongo il cliente.", tool_uses=[tu], stop_reason="tool_use",
                                   raw_assistant_message={"role": "assistant", "content": [
                                       {"type": "text", "text": "Propongo il cliente."},
                                       {"type": "tool_use", "id": "tu1", "name": "propose_client",
                                        "input": {"name": "Wildside"}}]})
        rejected = "rejected_by_user" in json.dumps(last["content"])
        parts = ("Va bene, ", "niente cliente.") if rejected else ("Cliente creato, ", "procedo.")
        for p in parts:
            if on_text:
                on_text(p)
        text = "".join(parts)
        return ToolUseResponse(text=text, raw_assistant_message={"role": "assistant", "content": text})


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
    _user(s, ["view_clients", "edit_clients"])
    s.commit()

    def _override():
        yield s
    main_mod.app.dependency_overrides[get_db] = _override
    monkeypatch.setattr(ai_router, "get_provider_for_user", lambda uid, db: _ProposeThenTalk())
    tok = create_access_token({"sub": "u@x.it", "tid": 1})
    client = TestClient(main_mod.app, headers={"Cookie": f"access_token={tok}"})
    try:
        yield {"c": client, "s": s, "TS": TS}
    finally:
        main_mod.app.dependency_overrides.pop(get_db, None)
        s.close()


def _propose(api) -> int:
    r = api["c"].post("/ai/api/chat", json={"messages": [{"role": "user", "content": "crea Wildside"}]})
    acts = r.json()["actions"]
    assert len(acts) == 1 and acts[0]["action_type"] == "propose_client"
    return acts[0]["id"]


def test_apply_stream_sends_applied_then_continuation(api):
    aid = _propose(api)
    r = api["c"].post(f"/ai/api/actions/{aid}/apply/stream")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    evs = _events(r.text)
    assert [e["type"] for e in evs] == ["applied", "turn", "delta", "delta", "done"]
    assert evs[0]["ok"] is True and evs[0]["status"] == "applied"
    res = evs[-1]["result"]
    assert res["ok"] is True and res["status"] == "applied"
    assert res["continuation"]["text"] == "Cliente creato, procedo."
    s2 = api["TS"]()
    assert s2.query(m.Client).filter(m.Client.name == "Wildside").count() == 1
    assert s2.get(m.AIAction, aid).status == "applied"
    s2.close()


def test_reject_stream_sends_continuation(api):
    aid = _propose(api)
    evs = _events(api["c"].post(f"/ai/api/actions/{aid}/reject/stream").text)
    assert [e["type"] for e in evs] == ["applied", "turn", "delta", "delta", "done"]
    assert evs[0]["status"] == "rejected"
    assert evs[-1]["result"]["continuation"]["text"] == "Va bene, niente cliente."
    s2 = api["TS"]()
    assert s2.query(m.Client).count() == 0
    s2.close()


def test_apply_stream_twice_errors_as_done(api):
    aid = _propose(api)
    api["c"].post(f"/ai/api/actions/{aid}/apply/stream")
    evs = _events(api["c"].post(f"/ai/api/actions/{aid}/apply/stream").text)
    assert [e["type"] for e in evs] == ["done"]
    assert evs[0]["result"]["error"] == "http_error" and evs[0]["result"]["status"] == 400


def test_apply_stream_other_user_forbidden(api):
    aid = _propose(api)
    s = api["s"]
    act = s.get(m.AIAction, aid)
    act.user_id = act.user_id + 999
    s.commit()
    evs = _events(api["c"].post(f"/ai/api/actions/{aid}/apply/stream").text)
    assert evs[-1]["result"]["status"] == 403


def test_classic_apply_unchanged(api):
    aid = _propose(api)
    res = api["c"].post(f"/ai/api/actions/{aid}/apply").json()
    assert res["ok"] is True and res["continuation"]["text"] == "Cliente creato, procedo."


def test_copilot_uses_stream_endpoints():
    from pathlib import Path
    js = (Path(__file__).resolve().parent.parent / "app/static/js/copilot.js").read_text(encoding="utf-8")
    assert "/${kind}/stream" in js and "\"apply\", (ev)" in js and "\"reject\", () =>" in js
    assert "'cpa.cont_stopped'" in (Path(__file__).resolve().parent.parent / "app/static/js/i18n.js").read_text(encoding="utf-8")
