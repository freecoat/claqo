"""Integrazione PAWS fasi A+B (docs/INTEGRAZIONE_PAWS.md) — migrazione esplicita.

- crea api_keys, api_request_logs, external_links (create_all, solo mancanti);
- aggiunge uuid + updated_at alle tabelle del perimetro di sync e assegna
  gli uuid mancanti.

Idempotente, non distruttivo. Gira comunque anche al boot (lifespan):
questo script serve per eseguirla a server spento, con output leggibile.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.database import engine, create_tables
from app.services.sync_identity_migration import migrate_sync_identity, migrate_integration_switch


def main() -> None:
    create_tables()
    for col in migrate_integration_switch(engine):
        print(f"[migrate_sync_identity] tenants.{col} aggiunta (integrazione PAWS spenta)")
    report = migrate_sync_identity(engine)
    if not report:
        print("[migrate_sync_identity] tutto già allineato, nulla da fare.")
        return
    for table, info in report.items():
        print(f"[migrate_sync_identity] {table}: colonne {info['added'] or '-'}, "
              f"uuid assegnati {info['uuid_filled']}")


if __name__ == "__main__":
    main()
