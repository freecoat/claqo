"""Storico del cost report di periodo (α.172.384, fase 3d).

Ogni passaggio e ogni rettifica di un lotto di fatturazione lascia una riga:
chi, quando, cosa. Le rettifiche che riducono l'importo (sconto, perso, non
riscosso) restano qui anche se poi vengono cambiate di nuovo: la LossEntry
riflette solo l'ultimo valore, lo storico conserva tutti i passaggi.
"""
from __future__ import annotations

from typing import Optional

from sqlalchemy.orm import Session

from app.models import BillingBatch, BillingBatchEvent, User

SUBMITTED = "submitted"       # il producer invia il cost report
LINE_EDITED = "line_edited"   # rettifica di importo (con motivo)
LINE_DEFERRED = "line_deferred"
LINE_REFERRED = "line_referred"
EXTRA_LOST = "extra_lost"     # extra segnati persi: non vanno in fattura
EXTRA_QUOTED = "extra_quoted"  # extra portato in una quotazione a consuntivo
LINE_LOST = "line_lost"       # riga intera segnata persa
BILLED_OUTSIDE = "billed_outside"  # già fatturato fuori da Claqo
CLOSED = "closed"             # validato con importo zero: chiuso senza fattura
VALIDATED = "validated"       # l'account manager valida = lotto approvato
RETURNED = "returned"         # rimandato al producer con commento
CANCELLED = "cancelled"
INVOICED = "invoiced"


def log(db: Session, batch: BillingBatch, kind: str, user: Optional[User] = None,
        note: Optional[str] = None, **detail) -> BillingBatchEvent:
    ev = BillingBatchEvent(
        tenant_id=batch.tenant_id, batch_id=batch.id, kind=kind,
        user_id=user.id if user else None, note=(note or None),
        detail=detail or None,
    )
    db.add(ev)
    return ev


def events_for(db: Session, batch_id: int) -> list[dict]:
    rows = (db.query(BillingBatchEvent).filter(BillingBatchEvent.batch_id == batch_id)
            .order_by(BillingBatchEvent.created_at, BillingBatchEvent.id).all())
    names = {}
    uids = {r.user_id for r in rows if r.user_id}
    if uids:
        names = {u.id: (u.full_name or u.email) for u in db.query(User).filter(User.id.in_(uids)).all()}
    return [{
        "kind": r.kind,
        "user_name": names.get(r.user_id),
        "at": r.created_at.isoformat() if r.created_at else None,
        "note": r.note,
        "detail": r.detail or {},
    } for r in rows]
