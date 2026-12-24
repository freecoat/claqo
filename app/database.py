"""
Claqo — sessione database (SQLAlchemy 2.0 async-ready).
Supporta SQLite per sviluppo locale e PostgreSQL per produzione.
"""
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker, DeclarativeBase
from app.config import settings

# Nota: per semplicità usiamo il motore sincrono con SQLite.
# Per passare ad async + PostgreSQL basta sostituire con
# create_async_engine e AsyncSession.
# max_overflow=-1: nessun tetto alle connessioni. Le rotte sono `async` ma usano il
# DB in modo sincrono: con il tetto predefinito (15), alla 16ª richiesta insieme il
# loop restava fermo 30 s ad aspettare una connessione che nessuno poteva liberare.
engine = create_engine(
    str(settings.database_url),
    pool_size=10, max_overflow=-1,
    connect_args={"check_same_thread": False} if "sqlite" in str(settings.database_url) else {},
    echo=(settings.app_env == "development"),
)

if engine.dialect.name == "sqlite":
    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_connection, _record):
        # FK enforcement: SQLite le ignora di default. busy_timeout evita
        # "database is locked" immediati con più richieste concorrenti.
        cur = dbapi_connection.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA busy_timeout=10000")
        cur.close()

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


class Base(DeclarativeBase):
    """Base class per tutti i modelli ORM."""
    pass


def get_db():
    """Dependency injection: fornisce una sessione DB per ogni request."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def create_tables():
    """Crea tutte le tabelle al primo avvio (dev only — usa Alembic in produzione).

    v3.5.0-alpha.21: forza l'import di app.models PRIMA di create_all() così
    che tutti i modelli siano registrati in Base.metadata.tables. Senza questo
    import, una nuova tabella aggiunta in models.py non viene creata se nessun
    router ha importato il suo modello prima del lifespan startup.
    """
    import app.models  # noqa: F401  (registra i modelli nella metadata)
    Base.metadata.create_all(bind=engine)
