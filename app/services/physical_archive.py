"""Archivio supporti fisici — logica condivisa (porting Frame MAM, fase 1).

v3.5.0-alpha.172.313. Location interne, storico spostamenti, riassegnazione
del supporto a un altro progetto con motivo. Usata da
`app/routers/physical_assets.py` (scheda supporto) e
`app/routers/physical_archive.py` (board, location, storico, foto).
"""
from __future__ import annotations

import re
from typing import Optional

from sqlalchemy.orm import Session

from app.context import current_tenant_id
from app.models import (
    PhysicalAsset, PhysicalLocation, PhysicalAssetLocationMove,
    PhysicalAssetProjectChange,
)
from app.services.clock import now_utc

# Stato d'archivio del supporto (MAM: in_archivio / da_riconsegnare / in_uso / uscito)
ARCHIVE_STATUSES = ("in_archive", "to_return", "in_use", "out")
# Tipo di location (MAM: accoglienza / lavoro / archivio / tecnico / altro)
LOCATION_KINDS = ("reception", "workroom", "archive", "technical", "other")
# Come è avvenuto uno spostamento
MOVE_VIAS = ("manual", "scanner", "board", "bulk", "ingest", "outgest")

_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{3,8}$")


def safe_color(c: Optional[str], default: str = "#64748b") -> str:
    """Colore validato prima di finire in un attributo HTML/CSS."""
    return c if c and _COLOR_RE.match(c) else default


def user_label(user) -> Optional[str]:
    if not user:
        return None
    return (getattr(user, "full_name", None) or getattr(user, "email", None) or "")[:160] or None


def get_location(db: Session, location_id: Optional[int]) -> Optional[PhysicalLocation]:
    if not location_id:
        return None
    return db.query(PhysicalLocation).filter(
        PhysicalLocation.id == location_id,
        PhysicalLocation.tenant_id == current_tenant_id(),
    ).first()


def location_dict(loc: PhysicalLocation, count: Optional[int] = None) -> dict:
    d = {
        "id": loc.id,
        "code": loc.code,
        "name": loc.name,
        "kind": loc.kind,
        "color": safe_color(loc.color),
        "sort_order": loc.sort_order or 0,
        "is_active": bool(loc.is_active),
        "notes": loc.notes,
    }
    if count is not None:
        d["asset_count"] = count
    return d


def next_location_code(db: Session) -> str:
    """LOC01, LOC02… per tenant (il codice resta stabile anche se si rinomina)."""
    n = db.query(PhysicalLocation).filter(PhysicalLocation.tenant_id == current_tenant_id()).count()
    while True:
        n += 1
        code = f"LOC{n:02d}"
        exists = db.query(PhysicalLocation.id).filter(
            PhysicalLocation.tenant_id == current_tenant_id(),
            PhysicalLocation.code == code,
        ).first()
        if not exists:
            return code


def record_location_move(
    db: Session,
    asset: PhysicalAsset,
    to_location_id: Optional[int],
    *,
    via: str = "manual",
    note: Optional[str] = None,
    user=None,
) -> bool:
    """Sposta il supporto e registra lo spostamento. False se è già lì.

    `to_location_id=None` = da assegnare (o fuori sede, con via='outgest').
    Non fa commit: lo decide il chiamante.
    """
    to_id = to_location_id or None
    if (asset.location_id or None) == to_id and via != "outgest":
        return False
    db.add(PhysicalAssetLocationMove(
        tenant_id=asset.tenant_id,
        physical_asset_id=asset.id,
        from_location_id=asset.location_id,
        to_location_id=to_id,
        via=via if via in MOVE_VIAS else "manual",
        note=(note or "").strip() or None,
        moved_at=now_utc(),
        user_id=getattr(user, "id", None),
        user_name=user_label(user),
    ))
    asset.location_id = to_id
    return True


def record_project_change(
    db: Session,
    asset: PhysicalAsset,
    to_project_id: Optional[int],
    *,
    reason: Optional[str] = None,
    user=None,
) -> bool:
    """Riassegna il supporto a un altro progetto e lo registra. False se invariato."""
    to_id = to_project_id or None
    if (asset.project_id or None) == to_id:
        return False
    db.add(PhysicalAssetProjectChange(
        tenant_id=asset.tenant_id,
        physical_asset_id=asset.id,
        from_project_id=asset.project_id,
        to_project_id=to_id,
        reason=(reason or "").strip() or None,
        changed_at=now_utc(),
        user_id=getattr(user, "id", None),
        user_name=user_label(user),
    ))
    asset.project_id = to_id
    return True
