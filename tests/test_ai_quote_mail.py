"""α.172.346 — Preventivo da capitolato/email: abbinamento al listino in blocco
(sinonimi, ambigui, nessuna voce, prezzo già fatto al cliente, azienda) e
lettura della posta (solo casella dell'utente, testo, allegati, non collegato)."""
from datetime import date

import pytest

from app.context import reset_tenant_id, set_tenant_id
from app.models import models as m
from app.services import ai_mail, ai_quote_draft as qd


@pytest.fixture
def t1(monkeypatch):
    tok = set_tenant_id(1)
    monkeypatch.setattr(qd, "_flags", lambda user: (True, True))
    yield
    reset_tenant_id(tok)


def _tenant(db, tid):
    if not db.get(m.Tenant, tid):
        db.add(m.Tenant(id=tid, name=f"T{tid}", slug=f"t{tid}", default_currency="EUR")); db.flush()


def _item(db, cat, name, unit, price, kw=None, tid=1):
    it = m.PriceItem(tenant_id=tid, category_id=cat.id, name=name, unit=unit, price_list=price,
                     keywords=kw or [], is_active=True)
    db.add(it); db.flush()
    return it


def test_match_needs(db, t1):
    _tenant(db, 1); _tenant(db, 2)
    cat = m.PriceCategory(tenant_id=1, name="QMX Post"); db.add(cat); db.flush()
    cat2 = m.PriceCategory(tenant_id=2, name="Altro"); db.add(cat2); db.flush()
    color = _item(db, cat, "QMX Color correction HDR", "day", 1200, ["dolby vision"])
    _item(db, cat, "QMX Conform", "day", 600)
    dcp = _item(db, cat, "QMX DCP 2K", "pc", 450, ["dcp"])
    _item(db, cat, "QMX DCP 4K", "pc", 650, ["dcp"])
    sub = _item(db, cat, "QMX Sottotitoli", "min", 4, ["subtitles"])
    _item(db, cat2, "QMX Segreto grading", "day", 1, tid=2)
    c = m.Client(tenant_id=1, name="Qmx Films"); db.add(c); db.flush()
    p = m.Project(tenant_id=1, code="QMX1", title="Qmx", client_id=c.id); db.add(p); db.flush()
    q = m.Quote(tenant_id=1, number="Q-QMX-1", project_id=p.id, client_id=c.id, title="Vecchio",
                issue_date=date(2026, 5, 1)); db.add(q); db.flush()
    db.add(m.QuoteLine(quote_id=q.id, price_item_id=color.id, description="Color", quantity=5,
                       unit="day", unit_price=1000.0)); db.commit()

    out = qd.match_quote_needs(db, {"project": "QMX1", "needs": [
        {"text": "QMX grading HDR Dolby Vision", "quantity": 6, "unit": "day"},
        {"text": "QMX DCP", "quantity": 2},
        {"text": "QMX subtitles english"},
        {"text": "Restauro pellicola 35mm"},
    ]})
    n = out["needs"]
    assert out["client"]["name"] == "Qmx Films"
    assert n[0]["status"] == "match" and n[0]["candidates"][0]["price_item_id"] == color.id   # sinonimo grading→color
    assert n[0]["candidates"][0]["last_used_for_client"]["unit_price"] == 1000.0
    assert n[1]["status"] == "ambiguous"                                                     # 2K o 4K?
    assert {c_["price_item_id"] for c_ in n[1]["candidates"][:2]} >= {dcp.id}
    assert n[2]["candidates"][0]["price_item_id"] == sub.id
    assert n[3]["status"] == "none"
    assert "Segreto" not in str(out)                                                         # altra azienda
    assert out["recent_client_quotes"][0]["number"] == "Q-QMX-1"
    with pytest.raises(ValueError):
        qd.match_quote_needs(db, {"needs": []})


# ── posta ──

class _U:
    id = 7


def test_mail_requires_user_and_connection(db, monkeypatch):
    with pytest.raises(ValueError):
        ai_mail.search_mail(db, {"query": "x"})
    monkeypatch.setattr(ai_mail, "_token", lambda db, user: None)
    assert ai_mail.search_mail(db, {"query": "x"}, user=_U())["needs_connection"] is True


def test_mail_search_and_read(db, monkeypatch):
    from app.services import gmail
    monkeypatch.setattr(ai_mail, "_token", lambda db, user: "tok")
    seen = {}

    def fake_list(db_, uid, query=None, max_results=25, **kw):
        seen["uid"], seen["q"] = uid, query
        return {"threads": [{"id": "t1", "subject": "Capitolato Dove", "from": "prod@wild.it",
                             "date": "Mon", "message_count": 2, "snippet": "in allegato"}]}
    monkeypatch.setattr(gmail, "list_threads", fake_list)
    r = ai_mail.search_mail(db, {"query": "from:wild capitolato"}, user=_U())
    assert seen == {"uid": 7, "q": "from:wild capitolato"} and r["threads"][0]["thread_id"] == "t1"

    thread = {"id": "t1", "messages": [
        {"id": "m1", "from": "prod@wild.it", "subject": "Capitolato Dove", "body_text": "",
         "body_html": "<p>Ciao,<br>serve <b>DCP 2K</b> e color 5 giorni</p>",
         "attachments": [{"id": "a1", "filename": "Capitolato_Dove.csv", "size": 30, "mime_type": "text/csv"}]},
        {"id": "m2", "from": "noi@claqo.it", "subject": "Re: Capitolato Dove",
         "body_text": "Ricevuto\n\nIl giorno lun 1 dic prod@wild.it ha scritto:\n> serve DCP", "attachments": []},
    ]}
    monkeypatch.setattr(gmail, "get_thread", lambda db_, uid, tid: thread if (uid, tid) == (7, "t1") else None)
    monkeypatch.setattr(gmail, "get_attachment", lambda db_, uid, mid, aid: b"voce;qta\nDCP 2K;2\n")
    r = ai_mail.read_mail_thread(db, {"thread_id": "t1"}, user=_U())
    assert "DCP 2K" in r["messages"][0]["text"] and "<b>" not in r["messages"][0]["text"]
    assert r["messages"][1]["text"] == "Ricevuto"                     # citazione tolta
    assert r["messages"][0]["attachments"] == ["Capitolato_Dove.csv"] and "tip" in r
    r = ai_mail.read_mail_thread(db, {"thread_id": "t1", "attachment": "capitolato"}, user=_U())
    assert "DCP 2K" in r["attachment"]["text"]
    with pytest.raises(ValueError):
        ai_mail.read_mail_thread(db, {"thread_id": "t1", "attachment": "nonce"}, user=_U())
    with pytest.raises(ValueError):
        ai_mail.read_mail_thread(db, {"thread_id": "altro"}, user=_U())


def test_registered():
    import app.services.ai_assistant as aa
    from app.services import ai_permissions as ap
    from app.services.ai_tools import to_anthropic_tools
    names = {t["name"] for t in to_anthropic_tools()}
    for n in ("search_mail", "read_mail_thread", "match_quote_needs"):
        assert n in aa._ACTION_HANDLERS and n in names
    assert ap.required("match_quote_needs") == ("view_pricelist",)
    assert ap.required("search_mail") == ()
