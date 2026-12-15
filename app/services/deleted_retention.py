"""Storico dei file eliminati (v3.5.0-alpha.172.374).

Quando un file viene eliminato (richiesta F6 chiusa come `done`) la scheda
resta in Claqo come "Eliminato", con chi/quando/perché. Dopo N mesi
(default 6, impostabile per tenant; 0 = mai) Claqo cancella anche la scheda
e il suo storico: righe su progetti/tag/supporti, richieste di eliminazione,
log di accesso. I riferimenti da altre tabelle (consegne, job agente, QC,
ticket archivio...) restano ma senza collegamento al file.

Si cancellano SOLO le schede in stato `deleted`: un file "solo in archivio"
(copia su LTO) non scade mai. Dal disco Claqo toglie solo i file che ha
generato lui (miniatura, proxy di anteprima), mai il file originale.
"""
from __future__ import annotations

import calendar
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.config import settings
from app.models.models import (
    Asset, AssetContentState, DestructionRequest, Tenant,
)
from app.services.clock import now_utc

DEFAULT_MONTHS = 6
MAX_MONTHS = 120

# Storico del file: si cancella con la scheda. Le altre tabelle che puntano
# all'asset perdono solo il collegamento (colonna a NULL).
_DELETE_WITH_ASSET = {
    "asset_projects", "asset_tags", "asset_memberships",
    "asset_access_logs", "destruction_requests",
}


def months_for(db: Session, tenant_id: int) -> int:
    t = db.get(Tenant, tenant_id)
    v = getattr(t, "deleted_history_months", None) if t else None
    return DEFAULT_MONTHS if v is None else max(0, min(int(v), MAX_MONTHS))


def set_months(db: Session, tenant_id: int, months: int) -> int:
    t = db.get(Tenant, tenant_id)
    if t is None:
        raise ValueError("Tenant non trovato")
    months = int(months)
    if months < 0 or months > MAX_MONTHS:
        raise ValueError(f"Mesi tra 0 e {MAX_MONTHS}")
    t.deleted_history_months = months
    return months


def _add_months(d: datetime, months: int) -> datetime:
    # 6 mesi = 6 mesi di calendario (fine mese: ultimo giorno disponibile)
    y, m = divmod(d.month - 1 + months, 12)
    y += d.year
    m += 1
    day = min(d.day, calendar.monthrange(y, m)[1])
    return d.replace(year=y, month=m, day=day)


def deleted_on(db: Session, asset_id: int) -> Optional[datetime]:
    """Data dell'eliminazione: chiusura dell'ultima richiesta `done`."""
    return db.query(func.max(DestructionRequest.closed_at)).filter(
        DestructionRequest.asset_id == asset_id,
        DestructionRequest.status == "done",
    ).scalar()


def purge_on(db: Session, asset: Asset) -> Optional[datetime]:
    """Quando la scheda verrà cancellata (None = non scade)."""
    if asset.content_state != AssetContentState.deleted:
        return None
    months = months_for(db, asset.tenant_id)
    if months == 0:
        return None
    d = deleted_on(db, asset.id)
    return _add_months(d, months) if d else None


def expired_asset_ids(db: Session, tenant_id: int, now: Optional[datetime] = None) -> list[int]:
    months = months_for(db, tenant_id)
    if months == 0:
        return []
    now = now or now_utc()
    # ultima chiusura `done` per asset eliminato del tenant
    last_done = db.query(
        DestructionRequest.asset_id, func.max(DestructionRequest.closed_at).label("closed"),
    ).filter(
        DestructionRequest.tenant_id == tenant_id,
        DestructionRequest.status == "done",
        DestructionRequest.closed_at.isnot(None),
    ).group_by(DestructionRequest.asset_id).subquery()
    rows = db.query(Asset.id, last_done.c.closed).join(
        last_done, last_done.c.asset_id == Asset.id,
    ).filter(
        Asset.tenant_id == tenant_id,
        Asset.content_state == AssetContentState.deleted,
    ).all()
    return sorted(aid for aid, closed in rows if closed and _add_months(closed, months) <= now)


def _fk_columns_to_assets():
    from app.database import Base
    import app.models  # noqa: F401  (registra tutte le tabelle)
    out = []
    for t in Base.metadata.tables.values():
        for fk in t.foreign_keys:
            if fk.column.table.name == "assets" and fk.column.name == "id":
                out.append((t, fk.parent))
    return out


def _remove_generated_files(asset: Asset) -> None:
    """Miniatura e proxy li ha creati Claqo dentro uploads: si possono togliere."""
    base = Path(settings.upload_dir).resolve()
    for rel in (asset.thumbnail_path, getattr(asset, "preview_path", None)):
        if not rel:
            continue
        p = Path(rel)
        if not p.is_absolute():
            p = Path.cwd() / p
        try:
            p = p.resolve()
            if base in p.parents and p.is_file():
                p.unlink()
        except Exception:
            pass


def purge_asset(db: Session, asset: Asset) -> None:
    """Cancella scheda + storico. Il chiamante fa commit."""
    aid = asset.id
    for table, col in _fk_columns_to_assets():
        if table.name == "assets":
            db.execute(table.update().where(col == aid).values({col.name: None}))
        elif table.name in _DELETE_WITH_ASSET or not col.nullable:
            db.execute(table.delete().where(col == aid))
        else:
            db.execute(table.update().where(col == aid).values({col.name: None}))
    _remove_generated_files(asset)
    db.expunge(asset)
    db.execute(Asset.__table__.delete().where(Asset.__table__.c.id == aid))


def purge_expired(db: Session, tenant_id: Optional[int] = None,
                  now: Optional[datetime] = None) -> int:
    """Cancella le schede scadute (tutti i tenant se tenant_id è None)."""
    tids = [tenant_id] if tenant_id else [t.id for t in db.query(Tenant.id).all()]
    n = 0
    for tid in tids:
        for aid in expired_asset_ids(db, tid, now):
            a = db.get(Asset, aid)
            if a is not None and a.content_state == AssetContentState.deleted:
                purge_asset(db, a)
                n += 1
    db.flush()
    return n
