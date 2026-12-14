"""v3.5.0-alpha.172.373 — Copia online dopo l'archiviazione su LTO.

Matteo 14/12/2026: quando un file finisce su LTO, Claqo PROPONE di togliere
la copia online e l'utente conferma. Claqo non cancella nulla: registra la
decisione (content_state=archived_only); la cancellazione dallo storage la
fa chi gestisce i dischi, e il controllo delle cartelle (passo 4) verifica.

La proposta nasce alla chiusura del ticket di archiviazione
(ArchiveTicket.online_copy = "pending") e si chiude con "removed" o "kept".
"""
from __future__ import annotations

from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.models import (
    ArchiveTicket, Asset, AssetContentState, AssetMembership, PhysicalAsset, User,
)
from app.services.archive_tickets import _active_lto_membership
from app.services.clock import now_utc

PENDING, REMOVED, KEPT = "pending", "removed", "kept"


def checksum_status(asset: Asset, membership: Optional[AssetMembership]) -> str:
    """match / mismatch / unknown tra il file online e la copia sul nastro."""
    a = (asset.checksum_xxhash or "").strip().lower()
    m = ((membership.checksum if membership else None) or "").strip().lower()
    if not a or not m:
        return "unknown"
    return "match" if a == m else "mismatch"


def pending_ticket(db: Session, asset_id: int, tenant_id: int) -> Optional[ArchiveTicket]:
    return db.execute(
        select(ArchiveTicket).where(
            ArchiveTicket.tenant_id == tenant_id,
            ArchiveTicket.asset_id == asset_id,
            ArchiveTicket.kind == "archive",
            ArchiveTicket.status == "done",
            ArchiveTicket.online_copy == PENDING,
        ).order_by(ArchiveTicket.closed_at.desc(), ArchiveTicket.id.desc())
    ).scalars().first()


def pending_asset_ids(tenant_id: int):
    """Subquery: file con una proposta aperta (per il filtro "Da fare")."""
    return select(ArchiveTicket.asset_id).where(
        ArchiveTicket.tenant_id == tenant_id,
        ArchiveTicket.kind == "archive",
        ArchiveTicket.status == "done",
        ArchiveTicket.online_copy == PENDING,
        ArchiveTicket.asset_id.isnot(None),
    )


def proposal(db: Session, asset: Asset) -> Optional[dict]:
    """La proposta da mostrare nella scheda file, o None."""
    if asset.content_state != AssetContentState.online:
        return None
    t = pending_ticket(db, asset.id, asset.tenant_id)
    if t is None:
        return None
    m = _active_lto_membership(db, asset.id, tenant_id=asset.tenant_id)
    pa = db.get(PhysicalAsset, m.physical_asset_id) if m else None
    ck = checksum_status(asset, m)
    return {
        "ticket_id": t.id,
        "archived_at": t.closed_at.isoformat() + "Z" if t.closed_at else None,
        "tape": {"id": pa.id, "label": pa.label, "volume": pa.volume} if pa else None,
        "checksum": ck,
        # senza nastro o con checksum diverso non si toglie la copia online
        "can_remove": pa is not None and ck != "mismatch",
    }


def decide(db: Session, asset: Asset, *, remove: bool, user_id: Optional[int]) -> ArchiveTicket:
    """Registra la decisione. Non fa commit.

    Raises:
        ValueError: nessuna proposta aperta, nastro assente o checksum diverso.
    """
    t = pending_ticket(db, asset.id, asset.tenant_id)
    if t is None or asset.content_state != AssetContentState.online:
        raise ValueError("Nessuna proposta aperta per questo file.")
    if remove:
        m = _active_lto_membership(db, asset.id, tenant_id=asset.tenant_id)
        if m is None:
            raise ValueError("Il file non risulta più su un LTO: la copia online resta.")
        if checksum_status(asset, m) == "mismatch":
            raise ValueError("Il checksum del nastro non coincide con quello del file: "
                             "la copia online resta finché non si verifica l'archiviazione.")
        asset.content_state = AssetContentState.archived_only
        t.online_copy = REMOVED
    else:
        t.online_copy = KEPT
    t.online_decided_by_user_id = user_id
    t.online_decided_at = now_utc()
    db.flush()
    return t


def last_decision(db: Session, asset: Asset) -> Optional[dict]:
    """Ultima decisione presa (per la scheda: chi e quando)."""
    t = db.execute(
        select(ArchiveTicket).where(
            ArchiveTicket.tenant_id == asset.tenant_id,
            ArchiveTicket.asset_id == asset.id,
            ArchiveTicket.online_copy.in_((REMOVED, KEPT)),
        ).order_by(ArchiveTicket.online_decided_at.desc())
    ).scalars().first()
    if t is None:
        return None
    u = db.get(User, t.online_decided_by_user_id) if t.online_decided_by_user_id else None
    return {
        "decision": t.online_copy,
        "at": t.online_decided_at.isoformat() + "Z" if t.online_decided_at else None,
        "by": u.full_name if u else None,
    }
