"""v3.5.0-alpha.172.266 — Migrazione A2: cache metadata thread Gmail.

Crea la tabella `mail_thread_cache` (metadata di visualizzazione dei thread /mail,
niente body/allegati) se mancante. Idempotente: tabella nuova, nessuna colonna
esistente da alterare. `create_all` la crea gia' per DB nuovi; qui esplicito per
DB esistenti (pattern migrate_documents.py / _create_join_tables).

Lanciabile standalone (`python scripts/migrate_mail_thread_cache.py`) o importabile
(`from scripts.migrate_mail_thread_cache import migrate`). Chiamato anche dal boot
(_auto_migrate_columns) per sicurezza zero-step.
"""
from __future__ import annotations
from sqlalchemy import inspect
from sqlalchemy.engine import Engine


def migrate(engine: Engine) -> dict:
    """Crea mail_thread_cache se non esiste. Idempotente. Ritorna un riepilogo."""
    from app.models.models import MailThreadCache
    insp = inspect(engine)
    if "mail_thread_cache" in insp.get_table_names():
        return {"tables_created": []}
    MailThreadCache.__table__.create(bind=engine)
    return {"tables_created": ["mail_thread_cache"]}


if __name__ == "__main__":
    import sys, os
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from app.database import engine  # type: ignore
    result = migrate(engine)
    print("[migrate_mail_thread_cache]", result)
