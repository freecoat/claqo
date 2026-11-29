"""α.172.330 — ClaudeProvider sulla famiglia 5.5: niente temperature, blocchi
thinking conservati, testo letto per tipo di blocco, recupero dal 400 sui
blocchi thinking legati a un'altra conversazione."""
from types import SimpleNamespace as NS

import pytest

from app.services import ai_provider as ap
from anthropic.types import ThinkingBlock


class _Err(Exception):
    def __init__(self, msg, status=400):
        super().__init__(msg)
        self.status_code = status


class _Messages:
    def __init__(self, responses):
        self.calls = []
        self._responses = list(responses)

    def create(self, **kw):
        self.calls.append(kw)
        r = self._responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def _provider(model, responses):
    p = ap.ClaudeProvider.__new__(ap.ClaudeProvider)
    p.model = model
    p.client = NS(messages=_Messages(responses))
    return p


def _resp(*blocks, stop="end_turn"):
    return NS(content=list(blocks), stop_reason=stop,
              usage=NS(input_tokens=1, output_tokens=1,
                       cache_creation_input_tokens=0, cache_read_input_tokens=0))


def _thinking():
    return ThinkingBlock(type="thinking", thinking="", signature="sig-1")


def test_model_rules():
    assert ap.claude_is_gen5("claude-opus-5-5")
    assert ap.claude_is_gen5("anthropic.claude-haiku-5-5")
    assert not ap.claude_is_gen5("claude-sonnet-4-6")
    assert not ap.claude_accepts_sampling("claude-sonnet-5-5")
    assert not ap.claude_accepts_sampling("claude-opus-4-7")
    assert ap.claude_accepts_sampling("claude-sonnet-4-6")
    ids = [m["id"] for m in ap.PROVIDER_MODELS["claude"]]
    assert ids[:3] == ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"]
    for mid in ids:
        assert mid in ap.MODEL_PRICING_USD_PER_M_TOKENS


def test_complete_gen5_no_temperature_reads_text_after_thinking():
    p = _provider("claude-sonnet-5-5", [_resp(_thinking(), NS(type="text", text="ciao"))])
    assert p.complete("sys", "u", max_tokens=500, temperature=0.1) == "ciao"
    kw = p.client.messages.calls[0]
    assert "temperature" not in kw
    assert kw["max_tokens"] == 16000


def _temp(kw):
    return kw.get("temperature", (kw.get("extra_body") or {}).get("temperature"))


@pytest.mark.parametrize("sdk_has_temp", [True, False])
def test_complete_legacy_keeps_temperature(monkeypatch, sdk_has_temp):
    # SDK 0.x: parametro della firma; SDK 1.x: firma senza temperature → corpo.
    monkeypatch.setattr(ap, "_SDK_HAS_TEMPERATURE", sdk_has_temp)
    p = _provider("claude-sonnet-4-6", [_resp(NS(type="text", text="ok"))])
    assert p.complete("sys", "u", max_tokens=500, temperature=0.2) == "ok"
    kw = p.client.messages.calls[0]
    assert _temp(kw) == 0.2 and kw["max_tokens"] == 500
    assert ("temperature" in kw) is sdk_has_temp


def test_installed_sdk_signature_respected():
    """Con l'SDK installato, il kwarg top-level esiste solo se la firma lo prevede."""
    import inspect
    from anthropic.resources.messages import Messages
    assert ap._SDK_HAS_TEMPERATURE == ("temperature" in inspect.signature(Messages.create).parameters)


def test_tools_keep_thinking_blocks_and_binding():
    tu = NS(type="tool_use", id="toolu_1", name="query_projects", input={"q": "x"})
    p = _provider("claude-opus-5-5", [_resp(_thinking(), tu, stop="tool_use")])
    r = p.chat_with_tools([{"role": "user", "content": "ciao"}], "sys", [], max_tokens=8000)
    kw = p.client.messages.calls[0]
    assert "temperature" not in kw
    assert kw["extra_headers"]["anthropic-beta"] == ap.THINKING_BINDING_BETA
    assert kw["extra_body"]["thinking"]["block_binding"]["prefix_mismatch_behavior"] == "drop_block"
    blocks = r.raw_assistant_message["content"]
    assert blocks[0] == {"type": "thinking", "thinking": "", "signature": "sig-1"}
    assert blocks[1]["type"] == "tool_use"
    assert [t.name for t in r.tool_uses] == ["query_projects"]


def test_tools_legacy_has_no_beta():
    p = _provider("claude-sonnet-4-6", [_resp(NS(type="text", text="ok"))])
    p.chat_with_tools([{"role": "user", "content": "ciao"}], "sys", [])
    kw = p.client.messages.calls[0]
    assert "extra_headers" not in kw and _temp(kw) == 0.3


def test_recovery_strips_thinking_and_retries_once():
    history = [
        {"role": "user", "content": "a"},
        {"role": "assistant", "content": [{"type": "thinking", "thinking": "", "signature": "s"},
                                          {"type": "text", "text": "b"}]},
        {"role": "user", "content": "c"},
    ]
    err = _Err("messages.1.content.0: Invalid `signature` in `thinking` block. "
               "The block is bound to a different conversation.")
    p = _provider("claude-sonnet-5-5", [err, _resp(NS(type="text", text="ok"))])
    r = p.chat_with_tools(history, "sys", [])
    assert r.text == "ok"
    retry = p.client.messages.calls[1]
    assert "extra_headers" not in retry
    assert retry["messages"][1]["content"] == [{"type": "text", "text": "b"}]


def test_other_errors_are_not_swallowed():
    p = _provider("claude-sonnet-5-5", [_Err("overloaded", status=529)])
    with pytest.raises(_Err):
        p.chat_with_tools([{"role": "user", "content": "a"}], "sys", [])


def test_refusal_gives_readable_text():
    p = _provider("claude-haiku-5-5", [_resp(stop="refusal")])
    r = p.chat_with_tools([{"role": "user", "content": "a"}], "sys", [])
    assert r.text == ap.REFUSAL_TEXT
    assert r.raw_assistant_message["content"]


def test_openai_translation_skips_thinking():
    from app.services.openai_tools import to_openai_messages
    msgs = to_openai_messages([
        {"role": "user", "content": "a"},
        {"role": "assistant", "content": [{"type": "thinking", "thinking": "", "signature": "s"},
                                          {"type": "text", "text": "b"}]},
    ], "sys")
    assert all("signature" not in str(m) for m in msgs)
