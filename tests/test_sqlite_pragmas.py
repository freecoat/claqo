"""Hardening SQLite: FK enforcement e busy_timeout sulle connessioni applicative."""
import pytest
from sqlalchemy import text

from app.database import engine


@pytest.mark.skipif(engine.dialect.name != "sqlite", reason="solo SQLite")
def test_foreign_keys_enforced_and_busy_timeout_set():
    with engine.connect() as conn:
        assert conn.execute(text("PRAGMA foreign_keys")).scalar() == 1
        assert conn.execute(text("PRAGMA busy_timeout")).scalar() == 10000


@pytest.mark.skipif(engine.dialect.name != "sqlite", reason="solo SQLite")
def test_orphan_child_insert_is_rejected():
    with engine.connect() as conn:
        conn.execute(text("CREATE TEMP TABLE _fk_p (id INTEGER PRIMARY KEY)"))
        conn.execute(text(
            "CREATE TEMP TABLE _fk_c (id INTEGER PRIMARY KEY, "
            "pid INTEGER REFERENCES _fk_p(id))"))
        with pytest.raises(Exception):
            conn.execute(text("INSERT INTO _fk_c (id, pid) VALUES (1, 999)"))
        conn.rollback()
