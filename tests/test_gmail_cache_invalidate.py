"""A2 invalidazione: dopo un'azione riuscita la cache riflette il nuovo stato
SENZA una chiamata Gmail extra. Solo le azioni riuscite toccano la cache."""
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
                         scopes="https://www.googleapis.com/auth/gmail.modify",
                         expires_at=now_utc() + timedelta(hours=1)))
    s.commit()
    return s


def _seed(s, tid, unread=False, starred=False):
    s.add(MailThreadCache(tenant_id=1, user_id=1, thread_id=tid, subject="x",
                          from_addr="a@b.c", date_str="Mon", snippet="", unread=unread,
                          starred=starred, message_count=1, is_active=True))
    s.commit()


def test_read_azzera_unread_in_cache(monkeypatch):
    s = _session(); _seed(s, "T1", unread=True)
    monkeypatch.setattr(gmail, "_gmail_batch",
                        lambda token, requests: [{"status": 200, "body": {}} for _ in requests])
    out = gmail.apply_action(s, 1, ["T1"], "read")
    assert out == {"ok": 1, "failed": 0}
    row = s.query(MailThreadCache).filter_by(thread_id="T1").one()
    assert row.unread is False


def test_star_imposta_starred(monkeypatch):
    s = _session(); _seed(s, "T1", starred=False)
    monkeypatch.setattr(gmail, "_gmail_batch",
                        lambda token, requests: [{"status": 200, "body": {}} for _ in requests])
    gmail.apply_action(s, 1, ["T1"], "star")
    assert s.query(MailThreadCache).filter_by(thread_id="T1").one().starred is True


def test_sottorichiesta_fallita_non_tocca_cache(monkeypatch):
    s = _session(); _seed(s, "T1", unread=True)
    monkeypatch.setattr(gmail, "_gmail_batch",
                        lambda token, requests: [{"status": 404, "body": {}} for _ in requests])
    out = gmail.apply_action(s, 1, ["T1"], "read")
    assert out == {"ok": 0, "failed": 1}
    assert s.query(MailThreadCache).filter_by(thread_id="T1").one().unread is True  # invariato


def test_azione_senza_flag_cache_nessun_crash(monkeypatch):
    """archive non ha un flag di display in cache → nessun errore, riga intatta."""
    s = _session(); _seed(s, "T1", unread=True)
    monkeypatch.setattr(gmail, "_gmail_batch",
                        lambda token, requests: [{"status": 200, "body": {}} for _ in requests])
    out = gmail.apply_action(s, 1, ["T1"], "archive")
    assert out == {"ok": 1, "failed": 0}
    assert s.query(MailThreadCache).filter_by(thread_id="T1").one().unread is True
