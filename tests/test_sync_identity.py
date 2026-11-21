"""Integrazione PAWS fase B — uuid/updated_at sul perimetro + external_links."""
import uuid as uuid_mod

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from app.models.models import Base, Tenant, Client, Department, ExternalLink
from app.services.sync_identity_migration import SYNC_TABLES, migrate_sync_identity


def test_all_sync_tables_have_uuid_and_updated_at():
    for table in SYNC_TABLES:
        cols = Base.metadata.tables[table].c
        assert "uuid" in cols, table
        assert "updated_at" in cols, table


def test_new_rows_get_uuid(db):
    db.add(Tenant(id=1, name="T", slug="t")); db.flush()
    c1 = Client(tenant_id=1, name="A")
    c2 = Client(tenant_id=1, name="B")
    db.add_all([c1, c2]); db.flush()
    assert uuid_mod.UUID(c1.uuid) and c1.uuid != c2.uuid


def test_updated_at_set_and_bumped(db):
    db.add(Tenant(id=1, name="T", slug="t")); db.flush()
    d = Department(tenant_id=1, name="DI", code="DI")
    db.add(d); db.flush()
    first = d.updated_at
    assert first is not None
    d.name = "DI/Video"
    db.flush()
    assert d.updated_at >= first


def test_external_link_uniqueness(db):
    db.add(Tenant(id=1, name="T", slug="t")); db.flush()
    db.add(ExternalLink(tenant_id=1, system="paws", entity_type="projects",
                        local_id=1, external_id="P-1"))
    db.flush()
    db.add(ExternalLink(tenant_id=1, system="paws", entity_type="projects",
                        local_id=2, external_id="P-1"))
    with pytest.raises(IntegrityError):
        db.flush()


def _legacy_engine(tmp_path):
    """DB 'vecchio': tabelle del perimetro senza uuid/updated_at."""
    e = create_engine(f"sqlite:///{(tmp_path / 'legacy.db').as_posix()}", future=True)
    with e.begin() as conn:
        conn.execute(text("CREATE TABLE departments (id INTEGER PRIMARY KEY, name TEXT, created_at DATETIME)"))
        conn.execute(text("CREATE TABLE quote_lines (id INTEGER PRIMARY KEY, description TEXT)"))
        conn.execute(text("INSERT INTO departments (id, name, created_at) VALUES "
                          "(1, 'DI', '2026-01-01 10:00:00'), (2, 'VFX', '2026-02-01 10:00:00')"))
        conn.execute(text("INSERT INTO quote_lines (id, description) VALUES (1, 'a'), (2, 'b'), (3, 'c')"))
    return e


def test_migration_adds_columns_backfills_and_is_idempotent(tmp_path):
    e = _legacy_engine(tmp_path)
    report = migrate_sync_identity(e)
    assert report["departments"] == {"added": ["uuid", "updated_at"], "uuid_filled": 2}
    assert report["quote_lines"]["uuid_filled"] == 3
    with e.connect() as conn:
        rows = conn.execute(text("SELECT uuid, updated_at, created_at FROM departments")).all()
        assert all(r.uuid for r in rows) and len({r.uuid for r in rows}) == 2
        assert all(r.updated_at == r.created_at for r in rows)
        assert conn.execute(text(
            "SELECT COUNT(*) FROM quote_lines WHERE updated_at IS NULL")).scalar() == 0
    idx = {i["name"]: i for i in inspect(e).get_indexes("departments")}
    assert idx["ix_departments_uuid"]["unique"]
    # Secondo giro: nulla da fare
    assert migrate_sync_identity(e) == {}
    # Riga inserita via SQL grezzo dopo la migrazione → riempita al giro successivo
    with e.begin() as conn:
        conn.execute(text("INSERT INTO departments (id, name) VALUES (3, 'Audio')"))
    assert migrate_sync_identity(e) == {"departments": {"added": [], "uuid_filled": 1}}
