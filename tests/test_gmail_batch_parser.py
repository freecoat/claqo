"""Parser risposta batch Gmail (multipart/mixed) — A1.

Gmail `POST /batch/gmail/v1` risponde multipart/mixed: una parte per sotto-richiesta,
ognuna con `Content-Type: application/http` + una risposta HTTP completa (status line
+ header + riga vuota + JSON). Questi test costruiscono la forma REALE a mano (boundary,
CRLF, prefisso `response-` sul Content-ID) e verificano `_parse_batch_response`.

Nessuna rete: si testa SOLO il parser su bytes fissi.
"""
import app.services.gmail as gmail


def _part(content_id, status_line, json_body):
    """Una parte multipart nella forma reale di Gmail (CRLF ovunque)."""
    return (
        "Content-Type: application/http\r\n"
        f"Content-ID: <response-{content_id}>\r\n"
        "\r\n"
        f"{status_line}\r\n"
        "Content-Type: application/json; charset=UTF-8\r\n"
        "\r\n"
        f"{json_body}\r\n"
    )


def _envelope(boundary, parts):
    body = ""
    for p in parts:
        body += f"--{boundary}\r\n{p}"
    body += f"--{boundary}--\r\n"
    return body.encode("utf-8")


def test_parse_due_parti_ok_e_404_in_ordine():
    boundary = "batch_abc123"
    raw = _envelope(boundary, [
        _part("item1", "HTTP/1.1 200 OK", '{"id": "T1", "messages": [{"id": "M1"}]}'),
        _part("item2", "HTTP/1.1 404 Not Found",
              '{"error": {"code": 404, "message": "Requested entity was not found."}}'),
    ])
    out = gmail._parse_batch_response(raw, boundary)
    assert len(out) == 2
    assert out[0]["status"] == 200
    assert out[0]["body"]["id"] == "T1"
    assert out[1]["status"] == 404
    assert out[1]["body"]["error"]["code"] == 404


def test_parse_ordina_per_content_id_non_per_posizione():
    """Le parti possono arrivare fuori ordine: il match usa il Content-ID
    (response-itemN), non la posizione fisica nell'envelope."""
    boundary = "b2"
    raw = _envelope(boundary, [
        _part("item2", "HTTP/1.1 200 OK", '{"id": "SECONDO"}'),
        _part("item1", "HTTP/1.1 200 OK", '{"id": "PRIMO"}'),
    ])
    out = gmail._parse_batch_response(raw, boundary)
    # atteso riordinato secondo l'indice del Content-ID: item1 -> pos 0, item2 -> pos 1
    assert out[0]["body"]["id"] == "PRIMO"
    assert out[1]["body"]["id"] == "SECONDO"


def test_parse_body_vuoto_204():
    """POST /modify puo' rispondere 204 senza body: body -> {} non errore."""
    boundary = "b3"
    part = (
        "Content-Type: application/http\r\n"
        "Content-ID: <response-item1>\r\n"
        "\r\n"
        "HTTP/1.1 204 No Content\r\n"
        "\r\n"
    )
    raw = _envelope(boundary, [part])
    out = gmail._parse_batch_response(raw, boundary)
    assert len(out) == 1
    assert out[0]["status"] == 204
    assert out[0]["body"] == {}


def test_parse_status_letto_dalla_status_line_non_assunto_200():
    boundary = "b4"
    raw = _envelope(boundary, [
        _part("item1", "HTTP/1.1 403 Forbidden", '{"error": {"code": 403}}'),
    ])
    out = gmail._parse_batch_response(raw, boundary)
    assert out[0]["status"] == 403
