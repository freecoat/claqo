"""Integrazione PAWS fase B — migrazione identità di sync (docs/INTEGRAZIONE_PAWS.md).

Per ogni tabella del perimetro di sincronizzazione:
- aggiunge `uuid` (VARCHAR 36) + indice UNIQUE `ix_<tabella>_uuid` (stesso nome
  che genererebbe Base.metadata.create_all su DB nuovo);
- aggiunge `updated_at` dove manca, backfill da `created_at` se presente,
  altrimenti dal momento della migrazione;
- riempie gli `uuid` NULL con uuid4 (anche righe inserite via SQL grezzo dopo
  la migrazione: per questo gira a ogni boot, costa una SELECT per tabella).

Le tabelle nuove (api_keys, api_request_logs, external_links) arrivano da
create_tables(). Idempotente, non distruttivo.
"""
from __future__ import annotations

import uuid

from sqlalchemy import inspect, text

from app.services.clock import now_utc

# Ordine = livelli di dipendenza del perimetro (anagrafiche → costi/fatture).
SYNC_TABLES = (
    "departments", "resources", "clients", "suppliers",
    "price_categories", "price_items",
    "projects",
    "quotes", "quote_lines",
    "jobs", "job_cost_lines", "job_deliverables",
    "bookings", "booking_assignments", "timesheets",
    "supplier_invoices", "invoices", "invoice_lines",
    # Fase F (master Claqo → PAWS): personale, accessi, timbrature, ferie, orari
    "users", "roles", "time_punches", "resource_unavailabilities", "working_hours_policies",
)

_BATCH = 500


def migrate_sync_identity(engine) -> dict:
    """Ritorna {tabella: {"added": [...], "uuid_filled": n}} solo per le tabelle toccate."""
    report: dict = {}
    insp = inspect(engine)
    existing = set(insp.get_table_names())
    for table in SYNC_TABLES:
        if table not in existing:
            continue
        cols = {c["name"] for c in insp.get_columns(table)}
        added = []
        with engine.begin() as conn:
            if "uuid" not in cols:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN uuid VARCHAR(36)"))
                added.append("uuid")
            if "updated_at" not in cols:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN updated_at DATETIME"))
                if "created_at" in cols:
                    conn.execute(text(
                        f"UPDATE {table} SET updated_at = created_at WHERE updated_at IS NULL"))
                conn.execute(text(
                    f"UPDATE {table} SET updated_at = :now WHERE updated_at IS NULL"),
                    {"now": now_utc()})
                added.append("updated_at")
            conn.execute(text(
                f"CREATE UNIQUE INDEX IF NOT EXISTS ix_{table}_uuid ON {table} (uuid)"))
        filled = _fill_missing_uuids(engine, table)
        if added or filled:
            report[table] = {"added": added, "uuid_filled": filled}
    return report


_TENANT_INTEGRATION_COLS = (
    ("paws_integration_enabled", "BOOLEAN NOT NULL DEFAULT 0"),
    ("paws_integration_enabled_at", "DATETIME"),
    ("paws_integration_disabled_at", "DATETIME"),
)


def migrate_integration_switch(engine) -> list:
    """Interruttore integrazione PAWS su `tenants` (default: spenta).
    Ritorna le colonne aggiunte."""
    insp = inspect(engine)
    if "tenants" not in insp.get_table_names():
        return []
    cols = {c["name"] for c in insp.get_columns("tenants")}
    added = []
    with engine.begin() as conn:
        for name, ddl in _TENANT_INTEGRATION_COLS:
            if name not in cols:
                conn.execute(text(f"ALTER TABLE tenants ADD COLUMN {name} {ddl}"))
                added.append(name)
    return added


def _fill_missing_uuids(engine, table: str) -> int:
    with engine.begin() as conn:
        ids = [r[0] for r in conn.execute(text(f"SELECT id FROM {table} WHERE uuid IS NULL"))]
        for i in range(0, len(ids), _BATCH):
            conn.execute(
                text(f"UPDATE {table} SET uuid = :u WHERE id = :id"),
                [{"u": str(uuid.uuid4()), "id": rid} for rid in ids[i:i + _BATCH]],
            )
    return len(ids)
