"""Migrazione QuickTime canonico: dry-run, apply, idempotenza, guardie."""
import sqlite3

import pytest

from scripts import migrate_quicktime_canonical as mig


@pytest.fixture
def dbfile(tmp_path):
    p = tmp_path / "copy.db"
    con = sqlite3.connect(p)
    con.executescript("""
        CREATE TABLE delivery_containers (
            id INTEGER PRIMARY KEY, tenant_id INTEGER, name TEXT, extension TEXT,
            op_pattern TEXT, is_image_sequence INTEGER DEFAULT 0, media_kind TEXT,
            description TEXT, is_preset_global INTEGER DEFAULT 0,
            is_active INTEGER DEFAULT 1, sort_order INTEGER DEFAULT 0,
            created_at TEXT, updated_at TEXT);
        CREATE TABLE delivery_items (
            id INTEGER PRIMARY KEY, container_id INTEGER REFERENCES delivery_containers(id),
            name TEXT);
        INSERT INTO delivery_containers (id, tenant_id, name, extension, is_preset_global, is_active)
            VALUES (2, NULL, 'MXF OP1a', 'mxf', 1, 1),
                   (23, 1, 'QuickTime', 'mov', 0, 1);
        INSERT INTO delivery_items (id, container_id, name) VALUES
            (1, 1, 'orfano A'), (2, 1, 'orfano B'), (3, 23, 'custom'), (4, 2, 'mxf');
    """)
    con.commit()
    con.close()
    return p


def _rows(p, sql):
    con = sqlite3.connect(p)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def test_dry_run_does_not_write(dbfile):
    before = _rows(dbfile, "SELECT * FROM delivery_containers ORDER BY id")
    report = mig.migrate(dbfile, apply=False)
    assert report["mode"] == "DRY-RUN"
    assert report["plan"]["items_total"] == 3
    assert report["plan"]["canonical_existing_id"] is None
    assert _rows(dbfile, "SELECT * FROM delivery_containers ORDER BY id") == before


def test_apply_creates_canonical_remaps_and_deactivates_duplicate(dbfile, tmp_path):
    backup = tmp_path / "pre.db"
    report = mig.migrate(dbfile, apply=True, backup=backup)
    canon = report["canonical_id"]
    assert backup.exists()
    assert report["items_remapped"] == 3

    canon_row = _rows(dbfile, f"SELECT tenant_id, name, extension, media_kind, is_preset_global, is_active "
                              f"FROM delivery_containers WHERE id={canon}")[0]
    assert canon_row == (None, "QuickTime", ".mov", "mixed", 1, 1)

    assert _rows(dbfile, "SELECT container_id FROM delivery_items ORDER BY id") == [
        (canon,), (canon,), (canon,), (2,)]
    assert _rows(dbfile, "SELECT is_active FROM delivery_containers WHERE id=23") == [(0,)]


def test_second_apply_is_idempotent(dbfile, tmp_path):
    mig.migrate(dbfile, apply=True, backup=tmp_path / "b1.db")
    report = mig.migrate(dbfile, apply=True, backup=tmp_path / "b2.db")
    assert report["plan"]["items_total"] == 0
    assert report["items_remapped"] == 0
    count = _rows(dbfile, "SELECT COUNT(*) FROM delivery_containers WHERE tenant_id IS NULL AND name='QuickTime'")
    assert count == [(1,)]


def test_apply_requires_backup(dbfile):
    with pytest.raises(ValueError):
        mig.migrate(dbfile, apply=True, backup=None)


def test_real_db_guard(monkeypatch, dbfile, tmp_path):
    monkeypatch.setattr(mig, "REAL_DB", dbfile)
    with pytest.raises(PermissionError):
        mig.migrate(dbfile, apply=True, backup=tmp_path / "b.db")


def test_refuses_when_id_is_not_quicktime(tmp_path):
    p = tmp_path / "x.db"
    con = sqlite3.connect(p)
    con.executescript("""
        CREATE TABLE delivery_containers (id INTEGER PRIMARY KEY, tenant_id INTEGER, name TEXT,
            extension TEXT, op_pattern TEXT, is_image_sequence INTEGER DEFAULT 0, media_kind TEXT,
            description TEXT, is_preset_global INTEGER DEFAULT 0, is_active INTEGER DEFAULT 1,
            sort_order INTEGER DEFAULT 0, created_at TEXT, updated_at TEXT);
        CREATE TABLE delivery_items (id INTEGER PRIMARY KEY, container_id INTEGER, name TEXT);
        INSERT INTO delivery_containers (id, name, extension) VALUES (1, 'MP4', 'mp4');
    """)
    con.commit()
    con.close()
    with pytest.raises(RuntimeError):
        mig.migrate(p, apply=False)
