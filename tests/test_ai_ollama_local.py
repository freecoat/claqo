"""Ollama locale: finestra di contesto, JSON vincolato, lotti ridotti nell'analisi posta."""
import httpx

from app.services import ai_provider, mail_triage as mt
from app.services.ai_provider import OllamaProvider, ProviderConfig
from tests.test_mail_triage import FakeProvider, env  # noqa: F401  (fixture)


class _Resp:
    def __init__(self, data):
        self._d = data

    def raise_for_status(self):
        pass

    def json(self):
        return self._d


def _capture(monkeypatch, content):
    sent = {}

    class _Client:
        def __init__(self, timeout=None):
            sent["timeout"] = timeout

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def post(self, url, json=None):
            sent["url"], sent["body"] = url, json
            return _Resp({"message": {"content": content}, "prompt_eval_count": 10, "eval_count": 5})
    monkeypatch.setattr(httpx, "Client", _Client)
    return sent


def _prov():
    return OllamaProvider(ProviderConfig(provider="ollama", model="gemma4:e4b",
                                         base_url="http://localhost:11434"))


def test_ollama_manda_num_ctx_e_timeout(monkeypatch):
    sent = _capture(monkeypatch, "ciao")
    p = _prov()
    assert p.complete("sys", "user") == "ciao"
    opts = sent["body"]["options"]
    assert opts["num_ctx"] >= 16384
    assert "format" not in sent["body"]
    assert sent["timeout"] >= 600
    p.chat([{"role": "user", "content": "x"}])
    assert sent["body"]["options"]["num_ctx"] >= 16384


def test_ollama_extract_json_usa_format_json(monkeypatch):
    sent = _capture(monkeypatch, '{"threads": []}')
    p = _prov()
    assert p.extract_json("sys", "user") == {"threads": []}
    assert sent["body"]["format"] == "json"
    assert sent["body"]["options"]["temperature"] == 0.1


def test_ollama_extract_json_errore_leggibile(monkeypatch):
    _capture(monkeypatch, "non è json")
    p = _prov()
    assert p.extract_json("sys", "user") is None
    assert p.last_extract_diag["stage"] == "parse"


def test_ollama_contato_nel_registro_costi(monkeypatch):
    """Il wrapper del registro costi non deve rompere il parametro json_mode."""
    _capture(monkeypatch, '{"a": 1}')
    p = ai_provider.build_provider(ProviderConfig(provider="ollama", model="gemma4:e4b",
                                                  base_url="http://localhost:11434"))
    assert p.is_local is True
    assert p.extract_json("sys", "user") == {"a": 1}


def test_triage_lotti_ridotti_con_modello_locale(env, monkeypatch):
    s, state = env["s"], env["state"]
    local = FakeProvider()
    local.is_local = True
    state["prov"] = local
    monkeypatch.setattr(mt, "AI_BATCH_LOCAL", 1)
    res = mt.run_for_user(s, 1)
    assert res["ok"] and res["analyzed"] == 2
    assert local.calls == 2          # un thread per chiamata
    # provider remoto: stesso lavoro in una chiamata sola
    remote = FakeProvider()
    state["prov"] = remote
    mt.run_for_user(s, 1, force=True)
    assert remote.calls == 1
