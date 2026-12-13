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
    from sqlalchemy import text
    from app.models.models import MailTodo, MailTriage
    insp = inspect(engine)
    created = []
    # α.172.370 (F4): to-do della posta
    if "mail_todos" not in insp.get_table_names():
        MailTodo.__table__.create(bind=engine)
        created.append("mail_todos")
    if "mail_triage" not in insp.get_table_names():
        MailTriage.__table__.create(bind=engine)
        return {"tables_created": ["mail_triage"] + created, "columns_added": []}
    # α.172.368 (EMAIL SIMPLE F3/F5): colonne nuove su tabelle esistenti
    have = {c["name"] for c in insp.get_columns("mail_triage")}
    added = []
    with engine.begin() as conn:
        for col, ddl in (("sender_tz_min", "INTEGER NULL"), ("label_ids", "JSON NULL")):
            if col not in have:
                conn.execute(text(f"ALTER TABLE mail_triage ADD COLUMN {col} {ddl}"))
                added.append(col)
    return {"tables_created": created, "columns_added": added}


if __name__ == "__main__":
    import sys, os
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from app.database import engine  # type: ignore
    print("[migrate_mail_triage]", migrate(engine))
