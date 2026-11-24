"""Pytest fixtures globali per test Bundle L.

DB in-memory SQLite per test isolato. Ricreato per ogni test.
Tenant fixture id=1 default (allineato a CURRENT_TENANT).

v3.5.0-alpha.172.292 — Isolamento dal DB reale:
prima i test API che usano `TestClient(app)` / `SessionLocal()` scrivevano
direttamente su `mediaflow.db` (artefatti KDM/cinema/progetti). Ora la suite
lavora su una copia temporanea del DB, creata con la backup API SQLite prima
di importare `app`.
"""
import os
import shutil
import sqlite3
import tempfile
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, Session

_ROOT = Path(__file__).resolve().parent.parent
_REAL_DB = _ROOT / "mediaflow.db"
_TMP_DIR = Path(tempfile.mkdtemp(prefix="claqo_pytest_"))
_TEST_DB = _TMP_DIR / "mediaflow_test.db"

if _REAL_DB.exists():
    try:
        _src = sqlite3.connect(f"file:{_REAL_DB.as_posix()}?mode=ro", uri=True)
        _dst = sqlite3.connect(_TEST_DB)
        try:
            _src.backup(_dst)
        finally:
            _dst.close()
            _src.close()
    except Exception as exc:  # pragma: no cover - difensivo
        shutil.rmtree(_TMP_DIR, ignore_errors=True)
        raise RuntimeError(
            f"Impossibile creare il DB di test isolato da {_REAL_DB}: {exc}"
        ) from exc

# Deve essere impostato PRIMA di importare app.config/app.database: l'engine
# globale e SessionLocal useranno la copia, mai il DB reale.
os.environ["DATABASE_URL"] = f"sqlite:///{_TEST_DB.as_posix()}"
# v3.5.0-alpha.172.318 — i test creano i token con create_access_token (senza
# sessione lato server): il controllo sessioni si accende solo nei test della
# sicurezza (tests/test_security_tpn.py).
os.environ["SESSION_ENFORCEMENT"] = "0"

from app.models.models import Base  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def _cleanup_test_database():
    """Alla fine della sessione chiude l'engine e rimuove la copia temporanea.

    All'inizio avvia una volta l'app sulla copia: il lifespan esegue tutte le
    auto-migrazioni. Alcuni test usano SessionLocal senza avviare l'app; se il
    DB reale non è stato riaperto dal server dopo un cambio di schema, la copia
    ne resterebbe priva (es. colonne α.172.302/303)."""
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app):
        pass
    yield
    try:
        from app.database import engine
        engine.dispose()
    except Exception:
        pass
    shutil.rmtree(_TMP_DIR, ignore_errors=True)


@pytest.fixture
def db() -> Session:
    """SQLite in-memory + schema fresh per test."""
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


@pytest.fixture
def tenant_id() -> int:
    """Tenant fixture per test (allineato a CURRENT_TENANT=1)."""
    return 1
