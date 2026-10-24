"""Cleanup violazioni FK: dry-run, apply con cascata, guardie."""
import sqlite3

import pytest

from scripts import cleanup_fk_violations as cln


@pytest.fixture
def dbfile(tmp_path):
    p = tmp_path / "copy.db"
    con = sqlite3.connect(p)
    con.executescript("""
        CREATE TABLE projects (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE kdm_requests (id INTEGER PRIMARY KEY,
            project_id INTEGER REFERENCES projects(id));
        CREATE TABLE kdm_request_links (id INTEGER PRIMARY KEY,
            kdm_request_id INTEGER REFERENCES kdm_requests(id));
        INSERT INTO projects (id, name) VALUES (1, 'ok');
        INSERT INTO kdm_requests (id, project_id) VALUES (10, 1), (11, 99);
        INSERT INTO kdm_request_links (id, kdm_request_id) VALUES (100, 10), (101, 11), (102, 12);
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


def test_dry_run_reports_without_writing(dbfile):
    report = cln.migrate(dbfile, apply=False)
    assert report["before"]["total"] == 2
    assert _rows(dbfile, "SELECT COUNT(*) FROM kdm_requests") == [(2,)]


def test_apply_removes_orphans_and_cascades(dbfile, tmp_path):
    report = cln.migrate(dbfile, apply=True, backup=tmp_path / "pre.db")
    assert report["after"]["total"] == 0
    assert _rows(dbfile, "SELECT id FROM kdm_requests") == [(10,)]
    # link 101 orfano perché il padre 11 è stato rimosso; 102 già orfano
    assert _rows(dbfile, "SELECT id FROM kdm_request_links") == [(100,)]
    assert (tmp_path / "pre.db").exists()


def test_apply_requires_backup(dbfile):
    with pytest.raises(ValueError):
        cln.migrate(dbfile, apply=True, backup=None)


def test_real_db_guard(monkeypatch, dbfile, tmp_path):
    monkeypatch.setattr(cln, "REAL_DB", dbfile)
    with pytest.raises(PermissionError):
        cln.migrate(dbfile, apply=True, backup=tmp_path / "b.db")
