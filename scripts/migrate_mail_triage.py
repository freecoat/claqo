"""v3.5.0-alpha.172.353 — Migrazione EMAIL SIMPLE: tabella `mail_triage`.

Analisi AI dei thread Gmail per la vista Semplice di /mail. Idempotente:
tabella nuova, nessuna colonna esistente da alterare. `create_all` la crea già
sui DB nuovi; qui è esplicita per quelli esistenti. Chiamata anche dal boot
(_auto_migrate_columns).

Standalone: `python scripts/migrate_mail_triage.py`
"""
from __future__ import annotations
from sqlalchemy import inspect
from sqlalchemy.engine import Engine


def migrate(engine: Engine) -> dict:
    """Crea mail_triage se non esiste. Ritorna un riepilogo."""
    from app.models.models import MailTriage
    if "mail_triage" in inspect(engine).get_table_names():
        return {"tables_created": []}
    MailTriage.__table__.create(bind=engine)
    return {"tables_created": ["mail_triage"]}


if __name__ == "__main__":
    import sys, os
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from app.database import engine  # type: ignore
    print("[migrate_mail_triage]", migrate(engine))
