"""`_gmail_batch`: costruzione richiesta multipart + I/O batch (A1).

Mocka `urllib.request.urlopen` (unico vero punto di rete sotto _gmail_batch) per
ispezionare il body multipart COSTRUITO e verificare la forma di invio, e per
restituire una risposta batch realistica da far parsare.
"""
import json
import re
import urllib.request

import app.services.gmail as gmail


class _FakeResp:
    def __init__(self, raw: bytes, boundary: str):
        self._raw = raw
        self.headers = {"Content-Type": f'multipart/mixed; boundary="{boundary}"'}

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _resp_envelope(boundary, statuses_bodies):
    body = ""
    for i, (status, jb) in enumerate(statuses_bodies, 1):
        body += (
            f"--{boundary}\r\n"
            "Content-Type: application/http\r\n"
            f"Content-ID: <response-item{i}>\r\n"
            "\r\n"
            f"HTTP/1.1 {status}\r\n"
            "Content-Type: application/json; charset=UTF-8\r\n"
            "\r\n"
            f"{jb}\r\n"
        )
    body += f"--{boundary}--\r\n"
    return body.encode()


def test_gmail_batch_costruisce_multipart_e_parsa(monkeypatch):
    captured = {}

    def _fake_urlopen(req, timeout=None):
        captured["url"] = req.full_url
        captured["method"] = req.method
        captured["data"] = req.data.decode()
        captured["headers"] = dict(req.headers)
        resp_b = "resp_boundary_xyz"
        return _FakeResp(_resp_envelope(resp_b, [("200 OK", '{"id":"T1"}'),
                                                 ("200 OK", '{"id":"T2"}')]), resp_b)

    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen)

    reqs = [
        {"method": "GET", "path": "/threads/T1", "params": {"format": "metadata"}},
        {"method": "POST", "path": "/threads/T2/modify", "body": {"addLabelIds": [], "removeLabelIds": ["UNREAD"]}},
    ]
    out = gmail._gmail_batch("TOK", reqs)

    # endpoint batch
    assert captured["url"] == "https://gmail.googleapis.com/batch/gmail/v1"
    assert captured["method"] == "POST"
    # una sola chiamata → risposta parsata in ordine
    assert [o["body"]["id"] for o in out] == ["T1", "T2"]
    assert all(o["status"] == 200 for o in out)

    body = captured["data"]
    # una parte per sotto-richiesta
    assert body.count("Content-Type: application/http") == 2
    # path assoluto /gmail/v1/users/me + params
    assert "GET /gmail/v1/users/me/threads/T1?format=metadata" in body
    assert "POST /gmail/v1/users/me/threads/T2/modify" in body
    # il body JSON della POST è incluso
    assert '"removeLabelIds": ["UNREAD"]' in body or '"removeLabelIds":["UNREAD"]' in body

    # un solo Authorization (sull'envelope esterno), e boundary coerente col Content-Type
    hdrs = {k.lower(): v for k, v in captured["headers"].items()}
    assert hdrs["authorization"] == "Bearer TOK"
    m = re.search(r"boundary=([^;\s]+)", hdrs["content-type"])
    assert m, "Content-Type deve dichiarare il boundary"
    sent_boundary = m.group(1).strip('"')
    assert ("--" + sent_boundary) in body
    assert body.rstrip().endswith("--" + sent_boundary + "--")


def test_gmail_batch_vuoto_nessuna_chiamata(monkeypatch):
    def _boom(*a, **k):
        raise AssertionError("nessuna chiamata di rete per lista vuota")
    monkeypatch.setattr(urllib.request, "urlopen", _boom)
    assert gmail._gmail_batch("TOK", []) == []
