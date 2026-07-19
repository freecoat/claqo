"""Fase 4b (2026-07-19) — crea la tabella extra_billing_proposals se manca.
Idempotente: nessuna ALTER su tabelle esistenti, solo CREATE TABLE IF NOT
EXISTS via Base.metadata.create_all (pattern _auto_migrate_kdm_tables in
app/main.py)."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import inspect

from app.database import engine, create_tables
import app.models.models  # noqa: F401 — registra ExtraBillingProposal su Base.metadata


def main() -> None:
    insp = inspect(engine)
    if "extra_billing_proposals" in insp.get_table_names():
        print("[migrate_extra_billing_proposals] tabella gia' presente, nulla da fare.")
        return
    create_tables()
    insp = inspect(engine)
    assert "extra_billing_proposals" in insp.get_table_names(), \
        "creazione tabella extra_billing_proposals fallita"
    print("[migrate_extra_billing_proposals] tabella extra_billing_proposals creata.")


if __name__ == "__main__":
    main()
