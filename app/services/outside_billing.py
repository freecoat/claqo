"""Fatturato e incassato fuori da Claqo, riga per riga (α.172.413).

Gli scaglioni e i lotti segnati «già fatturato» non hanno una fattura in Claqo:
qui diventano righe con cliente, progetto, data, importo e incasso, così l'elenco
fatture, la cassa e i report li contano insieme alle fatture emesse da Claqo.

La data è quella scritta a mano; se manca si usa il giorno in cui il momento è
stato raggiunto e la riga è marcata `estimated`. Importi sempre senza IVA.
`paid` è None quando nessuno ha indicato quanto è stato incassato.
"""
from __future__ import annotations

from datetime import date
from typing import Iterable, Optional

from sqlalchemy.orm import Session

from app.models import BillingBatch, BillingBatchStatus, Project
from app.services import billing_steps as _steps
from app.services import invoice_client as _icl

EPS = 0.01


def _guess(moments: dict, label: Optional[str]) -> Optional[date]:
    """Giorno del momento che ha reso fatturabile lo scaglione; se non si sa, quello prima."""
    kind = next((k for k, name in _steps.LABELS.items() if name == label), "start")
    order = _steps.KINDS[:_steps.KINDS.index(kind) + 1]
    return next((moments[k]["on"] for k in reversed(order) if moments[k]["on"]), None)


def state(amount: float, paid: Optional[float]) -> str:
    if paid is None:
        return "unknown"
    return "paid" if paid >= amount - EPS else "partial" if paid > EPS else "unpaid"


def rows(db: Session, tenant_id: int, project_ids: Optional[Iterable[int]] = None,
         client_ids: Optional[Iterable[int]] = None, from_date: Optional[date] = None,
         to_date: Optional[date] = None) -> list[dict]:
    """Le righe, dalla più recente."""
    pids = list(project_ids) if project_ids else None
    steps = _steps.outside_steps(db, tenant_id, pids)
    q = db.query(BillingBatch).filter(BillingBatch.tenant_id == tenant_id,
                                      BillingBatch.status == BillingBatchStatus.billed_outside)
    batches = (q.filter(BillingBatch.project_id.in_(pids)) if pids else q).all()
    wanted = {ap.project_id for ap in steps} | {b.project_id for b in batches if b.project_id}
    if not wanted:
        return []
    projects = {p.id: p for p in db.query(Project).filter(Project.tenant_id == tenant_id) if p.id in wanted}
    undated = [projects[i] for i in {ap.project_id for ap in steps if not ap.outside_date} if i in projects]
    moments = {pid: o["moments"] for pid, o in _steps.overview(db, tenant_id, undated, money=False).items()}

    out = []
    for ap in steps:
        guess = None if ap.outside_date else _guess(moments[ap.project_id], ap.label) if ap.project_id in moments else None
        out.append({"id": f"step-{ap.id}", "project_id": ap.project_id, "client_id": _icl.advance_client_id(db, ap),
                    "date": ap.outside_date or guess or (ap.created_at.date() if ap.created_at else None),
                    "estimated": ap.outside_date is None, "label": ap.label, "reference": ap.notes,
                    "amount": round(ap.amount or 0.0, 2), "paid": ap.outside_paid})
    for b in batches:
        ends = [d for d in (b.period_end, b.created_at.date() if b.created_at else None) if d]
        out.append({"id": f"batch-{b.id}", "project_id": b.project_id,
                    "client_id": next(iter(_icl.batch_clients(db, [b])), None),
                    "date": min(ends) if ends else None, "estimated": True, "label": None, "reference": b.code,
                    "amount": round(b.total_approved or 0.0, 2), "paid": None})

    cids = set(client_ids) if client_ids else None
    names = _icl.client_names(db, {r["client_id"] for r in out if r["client_id"]})
    kept = []
    for r in out:
        if cids is not None and r["client_id"] not in cids:
            continue
        if (from_date or to_date) and r["date"] is None:
            continue
        if (from_date and r["date"] < from_date) or (to_date and r["date"] > to_date):
            continue
        p = projects.get(r["project_id"])
        r["client"] = names.get(r["client_id"])
        r["project"] = {"id": p.id, "code": p.code, "title": p.title} if p else None
        r["state"] = state(r["amount"], r["paid"])
        kept.append(r)
    kept.sort(key=lambda r: (r["date"] or date.min, r["id"]), reverse=True)
    return kept
