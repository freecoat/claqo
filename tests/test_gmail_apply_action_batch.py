"""`apply_action` via batch (A1): 1 chiamata batch invece di N sequenziali,
token risolto UNA sola volta (fix B2)."""
import app.services.gmail as gmail


def _setup(monkeypatch, batch_result=None, token="tok"):
    counters = {"token": 0, "batch": 0, "reqs": None}

    def _get_token(db, uid, prov):
        counters["token"] += 1
        return token

    def _batch(tok, requests):
        counters["batch"] += 1
        counters["reqs"] = requests
        if batch_result is not None:
            return batch_result
        return [{"status": 200, "body": {}} for _ in requests]

    monkeypatch.setattr(gmail, "get_valid_access_token", _get_token)
    monkeypatch.setattr(gmail, "_gmail_batch", _batch)
    return counters


def test_token_risolto_una_sola_volta_e_un_solo_batch(monkeypatch):
    c = _setup(monkeypatch)
    out = gmail.apply_action(None, 1, ["T1", "T2", "T3"], "read")
    assert c["token"] == 1, "token hoisted: una sola risoluzione per l'intera azione"
    assert c["batch"] == 1, "una sola chiamata batch"
    assert len(c["reqs"]) == 3
    assert out == {"ok": 3, "failed": 0}


def test_read_mappa_remove_unread(monkeypatch):
    c = _setup(monkeypatch)
    gmail.apply_action(None, 1, ["T1"], "read")
    r = c["reqs"][0]
    assert r["path"].endswith("/threads/T1/modify")
    assert r["body"]["removeLabelIds"] == ["UNREAD"]
    assert r["body"]["addLabelIds"] == []


def test_trash_usa_verbo_dedicato(monkeypatch):
    c = _setup(monkeypatch)
    gmail.apply_action(None, 1, ["T1"], "trash")
    assert c["reqs"][0]["path"].endswith("/threads/T1/trash")


def test_move_senza_label_id_fallisce_senza_consumare_slot(monkeypatch):
    """label_id mancante per 'move': quel thread è failed locale, NON entra nel
    batch (preserva il comportamento pre-batch L527-528)."""
    c = _setup(monkeypatch)
    out = gmail.apply_action(None, 1, ["T1", "T2"], "move", label_id=None)
    assert c["reqs"] == [] or c["batch"] == 0, "nessuna sotto-richiesta valida"
    assert out == {"ok": 0, "failed": 2}


def test_fallimento_parziale_per_sottorichiesta(monkeypatch):
    c = _setup(monkeypatch, batch_result=[
        {"status": 200, "body": {}},
        {"status": 404, "body": {"error": {"code": 404}}},
    ])
    out = gmail.apply_action(None, 1, ["T1", "T2"], "archive")
    assert out == {"ok": 1, "failed": 1}


def test_senza_token_tutti_failed_nessun_batch(monkeypatch):
    c = _setup(monkeypatch, token=None)
    out = gmail.apply_action(None, 1, ["T1", "T2"], "read")
    assert out == {"ok": 0, "failed": 2}
    assert c["batch"] == 0


def test_lista_vuota_nessun_token_nessun_batch(monkeypatch):
    c = _setup(monkeypatch)
    out = gmail.apply_action(None, 1, [], "read")
    assert out == {"ok": 0, "failed": 0}
    assert c["token"] == 0 and c["batch"] == 0
