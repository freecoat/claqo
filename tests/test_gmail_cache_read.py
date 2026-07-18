"""A2 read-through cache in list_threads: cache hit = 0 fetch metadata;
reconcile solo i thread nuovi via batch."""
from datetime import timedelta
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.models.models import Base, Tenant, User, UserRole, UserOAuthToken, MailThreadCache
from app.services.clock import now_utc
from app.services import gmail


def _session():
    e = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False},
                      poolclass=StaticPool, future=True)
    Base.metadata.create_all(e)
    s = sessionmaker(bind=e, expire_on_commit=False, future=True)()
    s.add(Tenant(id=1, name="T", slug="t", is_active=True))
    s.add(User(id=1, tenant_id=1, email="a@t.local", full_name="A", hashed_password="x",
               role=UserRole.manager, is_active=True))
    s.add(UserOAuthToken(user_id=1, provider="google", access_token="tok",
                         scopes="https://www.googleapis.com/auth/gmail.readonly",
                         expires_at=now_utc() + timedelta(hours=1)))
    s.commit()
    return s


def _seed_cache(s, tid, subject, frm, unread=False):
    s.add(MailThreadCache(tenant_id=1, user_id=1, thread_id=tid, subject=subject,
                          from_addr=frm, date_str="Mon", snippet="", unread=unread,
                          starred=False, message_count=1, is_active=True))
    s.commit()


def test_cache_hit_nessun_batch(monkeypatch):
    """Tutti gli id già in cache → _gmail_batch NON chiamato, dati dalla cache."""
    s = _session()
    _seed_cache(s, "T1", "Oggetto cache", "anna@a24.com", unread=True)
    monkeypatch.setattr(gmail, "_gmail_request", lambda m, p, t, params=None, body=None:
                        {"threads": [{"id": "T1", "snippet": "corpo fresco"}]})
    def _no_batch(token, requests):
        raise AssertionError("cache hit: nessuna chiamata batch attesa")
    monkeypatch.setattr(gmail, "_gmail_batch", _no_batch)

    out = gmail.list_threads(s, 1)
    t = out["threads"][0]
    assert t["subject"] == "Oggetto cache"      # dalla cache
    assert t["from"] == "anna@a24.com"
    assert t["unread"] is True
    assert t["snippet"] == "corpo fresco"       # snippet sempre fresco da /threads


def test_reconcile_solo_i_nuovi(monkeypatch):
    """2 in cache + 1 nuovo → batch con ESATTAMENTE 1 sotto-richiesta; il nuovo
    viene scritto in cache."""
    s = _session()
    _seed_cache(s, "T1", "Vecchio 1", "a@a.com")
    _seed_cache(s, "T2", "Vecchio 2", "b@b.com")
    monkeypatch.setattr(gmail, "_gmail_request", lambda m, p, t, params=None, body=None:
                        {"threads": [{"id": "T1", "snippet": "s1"},
                                     {"id": "T2", "snippet": "s2"},
                                     {"id": "T3", "snippet": "s3"}]})
    seen = {}
    def _batch(token, requests):
        seen["reqs"] = requests
        return [{"status": 200, "body": {"messages": [{"labelIds": [], "payload": {"headers": [
            {"name": "Subject", "value": "Nuovo T3"},
            {"name": "From", "value": "c@c.com"}, {"name": "Date", "value": "Tue"}]}}]}}
                for _ in requests]
    monkeypatch.setattr(gmail, "_gmail_batch", _batch)

    out = gmail.list_threads(s, 1)
    assert len(seen["reqs"]) == 1, "solo il thread nuovo va nel batch"
    assert seen["reqs"][0]["path"].endswith("/threads/T3")
    subjects = {t["id"]: t["subject"] for t in out["threads"]}
    assert subjects == {"T1": "Vecchio 1", "T2": "Vecchio 2", "T3": "Nuovo T3"}
    # T3 ora persistito
    row = s.query(MailThreadCache).filter_by(thread_id="T3").one()
    assert row.subject == "Nuovo T3"
    assert row.from_addr == "c@c.com"


def test_ordine_segue_gmail_non_la_cache(monkeypatch):
    s = _session()
    _seed_cache(s, "T2", "B", "b@b.com")
    _seed_cache(s, "T1", "A", "a@a.com")
    monkeypatch.setattr(gmail, "_gmail_request", lambda m, p, t, params=None, body=None:
                        {"threads": [{"id": "T1", "snippet": "s1"}, {"id": "T2", "snippet": "s2"}]})
    monkeypatch.setattr(gmail, "_gmail_batch",
                        lambda token, requests: [])  # nessun nuovo
    out = gmail.list_threads(s, 1)
    assert [t["id"] for t in out["threads"]] == ["T1", "T2"], "ordine di Gmail"
