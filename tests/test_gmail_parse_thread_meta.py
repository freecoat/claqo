"""`_parse_thread_meta`: funzione pura estratta da `_thread_headers`.

Serve al path batch (A1) e al path singolo per condividere UN solo codice di
normalizzazione (oggetto=primo msg, from/data=ultimo, unread/starred dalle label).
"""
import app.services.gmail as gmail


def _msg(subject, frm, date, labels=None):
    return {"payload": {"headers": [
        {"name": "Subject", "value": subject},
        {"name": "From", "value": frm},
        {"name": "Date", "value": date},
    ]}, "labelIds": labels or []}


def test_parse_meta_oggetto_primo_data_ultimo():
    res = {"id": "T1", "messages": [
        _msg("Consegna Netflix", "anna@a24.com", "Mon, 14 Jul 2026 10:00:00 +0200"),
        _msg("Re: Consegna Netflix", "bob@a24.com", "Tue, 15 Jul 2026 09:00:00 +0200", ["UNREAD"]),
    ]}
    m = gmail._parse_thread_meta(res)
    assert m["subject"] == "Consegna Netflix"
    assert m["from"] == "bob@a24.com"
    assert m["date"] == "Tue, 15 Jul 2026 09:00:00 +0200"
    assert m["message_count"] == 2
    assert m["msg_count"] == 2
    assert m["unread"] is True
    assert m["starred"] is False


def test_parse_meta_starred_da_qualsiasi_messaggio():
    res = {"messages": [_msg("x", "a@b.c", "Mon", ["STARRED"])]}
    m = gmail._parse_thread_meta(res)
    assert m["starred"] is True


def test_parse_meta_vuoto_ritorna_default():
    m = gmail._parse_thread_meta({"messages": []})
    assert m == dict(gmail._THREAD_META_EMPTY)
