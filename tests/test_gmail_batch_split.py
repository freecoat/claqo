"""`_gmail_batch` spezza le richieste in chunk da 100 (limite Gmail Batch API)."""
import app.services.gmail as gmail


def test_split_150_in_due_chunk(monkeypatch):
    chunks = []

    def _fake_chunk(token, reqs):
        chunks.append(len(reqs))
        return [{"status": 200, "body": {"n": r["path"]}} for r in reqs]

    monkeypatch.setattr(gmail, "_gmail_batch_chunk", _fake_chunk)
    reqs = [{"method": "GET", "path": f"/threads/T{i}"} for i in range(150)]
    out = gmail._gmail_batch("TOK", reqs)

    assert chunks == [100, 50], "due chunk: 100 + 50"
    assert len(out) == 150, "risultati concatenati nell'ordine"
    assert out[0]["body"]["n"] == "/threads/T0"
    assert out[149]["body"]["n"] == "/threads/T149"


def test_esatto_100_un_solo_chunk(monkeypatch):
    chunks = []
    monkeypatch.setattr(gmail, "_gmail_batch_chunk",
                        lambda token, reqs: chunks.append(len(reqs)) or [])
    gmail._gmail_batch("TOK", [{"method": "GET", "path": f"/x{i}"} for i in range(100)])
    assert chunks == [100]
