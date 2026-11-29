"""α.172.335 — Motore unico: ogni chiamata AI misurata (registro costi per
funzione), errori dei fornitori tradotti in messaggi chiari."""
from types import SimpleNamespace as NS

import pytest

from app.services import ai_provider as ap
from app.services.ai_errors import classify, friendly


def _claude(responses, model="claude-sonnet-5-5"):
    p = ap.ClaudeProvider.__new__(ap.ClaudeProvider)
    p.model = model
    it = iter(responses)

    def create(**kw):
        r = next(it)
        if isinstance(r, Exception):
            raise r
        return r
    p.client = NS(messages=NS(create=create))
    return ap._meter_provider(p, "claude")


def _resp(text, inp=100, out=20, cr=0, cw=0):
    return NS(content=[NS(type="text", text=text)], stop_reason="end_turn",
              usage=NS(input_tokens=inp, output_tokens=out, cache_read_input_tokens=cr,
                       cache_creation_input_tokens=cw))


@pytest.fixture
def rows(monkeypatch):
    got = []
    monkeypatch.setattr(ap, "_enqueue_usage", got.append)
    return got


def test_complete_logged_with_task_and_cost(rows):
    p = _claude([_resp("ok", inp=1000, out=500)])
    p._usage_user_id, p._usage_tenant_id = 7, 1
    with ap.ai_task("mail_reply"):
        assert p.complete("s", "u") == "ok"
    assert len(rows) == 1
    r = rows[0]
    assert r["call_kind"] == "mail_reply" and r["user_id"] == 7 and r["provider"] == "claude"
    assert (r["input_tokens"], r["output_tokens"]) == (1000, 500)
    assert r["cost_usd"] == pytest.approx(1000 * 2 / 1e6 + 500 * 10 / 1e6)
    assert r["stop_reason"] == "end_turn"


def test_extract_json_counts_once_and_decorator(rows):
    p = _claude([_resp('{"a": 1}')])

    @ap.ai_task("supplier_invoice")
    def parse():
        return p.extract_json("s", "u")
    assert parse() == {"a": 1}
    assert len(rows) == 1 and rows[0]["call_kind"] == "supplier_invoice"


def test_errors_are_logged_and_reraised(rows):
    class Overloaded(Exception):
        status_code = 529
    p = _claude([Overloaded("Overloaded")])
    with pytest.raises(Overloaded):
        p.complete("s", "u")
    assert rows[0]["stop_reason"] == "error:Overloaded" and rows[0]["call_kind"] == "complete"


def test_claude_tool_loop_not_double_logged(rows):
    p = _claude([_resp("ciao")])
    p.chat_with_tools([{"role": "user", "content": "x"}], "s", [])
    assert rows == []          # la chat registra già da sé (ai_loop, usage_db)


def test_openai_compat_tool_loop_logged(rows):
    p = ap.DeepseekProvider.__new__(ap.DeepseekProvider)
    p.model = "deepseek-v4-pro"

    def post(payload):
        ap._note_usage(*ap._usage_from_openai({"prompt_tokens": 300, "completion_tokens": 40,
                                               "prompt_cache_hit_tokens": 100}))
        return {"choices": [{"message": {"content": "ok"}}]}
    p._post_chat = post
    ap._meter_provider(p, "deepseek")
    p.chat_with_tools([{"role": "user", "content": "x"}], "s", [], usage_user_id=3, usage_conversation_id=9)
    r = rows[0]
    assert r["call_kind"] == "chat_with_tools" and r["user_id"] == 3 and r["conversation_id"] == 9
    assert (r["input_tokens"], r["cache_read_tokens"], r["output_tokens"]) == (200, 100, 40)


@pytest.mark.parametrize("exc,kind", [
    (type("AuthenticationError", (Exception,), {"status_code": 401})("invalid x-api-key"), "auth"),
    (Exception("Your credit balance is too low to access the Anthropic API"), "credit"),
    (type("RateLimitError", (Exception,), {"status_code": 429})("rate limit"), "rate"),
    (type("E", (Exception,), {"status_code": 529})("Overloaded"), "overloaded"),
    (TimeoutError("timed out"), "timeout"),
    (Exception("prompt is too long: 250000 tokens > 200000 maximum"), "too_long"),
    (Exception("model_not_found"), "model"),
    (type("EgressLocked", (Exception,), {})("x"), "lockdown"),
])
def test_friendly_errors(exc, kind):
    assert classify(exc) == kind
    assert "Error code" not in friendly(exc)


def test_friendly_unknown_keeps_detail():
    assert friendly(ValueError("qualcosa"), "Errore AI") == "Errore AI: qualcosa"


def test_writer_thread_persists(monkeypatch):
    saved = []
    monkeypatch.setattr(ap, "_write_usage_row", lambda row, attempts=6: saved.append(row) or True)
    ap._enqueue_usage({"call_kind": "x"})
    ap.flush_usage_log(5)
    assert saved == [{"call_kind": "x"}]
