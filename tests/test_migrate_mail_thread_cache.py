"""Migrazione idempotente per la cache metadata thread (A2)."""
from sqlalchemy import create_engine, inspect

from app.models.models import Base, MailThreadCache
from scripts.migrate_mail_thread_cache import migrate


def test_crea_tabella_e_idempotente():
    e = create_engine("sqlite:///:memory:", future=True)
    # NB: non usare create_all — la migrazione deve creare la tabella da sola.
    r1 = migrate(e)
    assert r1["tables_created"] == ["mail_thread_cache"]
    assert inspect(e).has_table("mail_thread_cache")
    # seconda esecuzione: no-op, nessun errore
    r2 = migrate(e)
    assert r2["tables_created"] == []


def test_colonne_attese_presenti():
    e = create_engine("sqlite:///:memory:", future=True)
    migrate(e)
    cols = {c["name"] for c in inspect(e).get_columns("mail_thread_cache")}
    for col in ("tenant_id", "user_id", "thread_id", "subject", "from_addr",
                "date_str", "snippet", "label_ids", "unread", "starred",
                "message_count", "history_id", "updated_at", "is_active"):
        assert col in cols, f"colonna mancante: {col}"


def test_model_registrato_su_base():
    assert MailThreadCache.__tablename__ == "mail_thread_cache"
    assert "mail_thread_cache" in Base.metadata.tables
