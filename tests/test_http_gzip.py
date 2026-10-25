"""Compressione HTTP — v3.5.0-alpha.172.294.

Prima non c'era alcun middleware di compressione: ogni risposta (JS da
480 KB, payload planning da 1,17 MB) viaggiava in chiaro. Questi test
fissano il comportamento: gzip quando il client lo accetta e la risposta
supera minimum_size, niente gzip quando il client non lo accetta.
"""
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.testclient import TestClient

from app.main import app


def _gzip_middleware():
    for mw in app.user_middleware:
        if mw.cls is GZipMiddleware:
            return mw
    return None


def test_gzip_middleware_is_registered():
    mw = _gzip_middleware()
    assert mw is not None, "GZipMiddleware non registrato su app"


def test_gzip_minimum_size_is_1kb():
    """Sotto il KB la CPU della compressione non si ripaga."""
    mw = _gzip_middleware()
    kwargs = dict(mw.kwargs) if getattr(mw, "kwargs", None) else {}
    assert kwargs.get("minimum_size") == 1024


def test_large_response_is_gzipped_when_accepted():
    c = TestClient(app)
    r = c.get("/static/js/i18n.js", headers={"accept-encoding": "gzip"})
    assert r.status_code == 200
    assert r.headers.get("content-encoding") == "gzip"


def test_response_is_plain_when_client_does_not_accept_gzip():
    c = TestClient(app)
    r = c.get("/static/js/i18n.js", headers={"accept-encoding": "identity"})
    assert r.status_code == 200
    assert "content-encoding" not in r.headers


def test_small_response_is_not_gzipped():
    """/health è ben sotto 1 KB: deve restare non compresso."""
    c = TestClient(app)
    r = c.get("/health", headers={"accept-encoding": "gzip"})
    assert r.status_code == 200
    assert "content-encoding" not in r.headers
    assert r.json()["status"] == "ok"
