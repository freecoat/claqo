"""Fase dei progetti e fatturazione a scaglioni (α.172.411).

Regola di Matteo del 26/12/2026: 30% a inizio riprese, 40% a color finita, 30%
a fine progetto. La fase di un progetto è l'ultimo momento raggiunto; lo stesso
momento rende fatturabile lo scaglione.

Tutto si calcola dai dati: in `project_billing_steps` finiscono solo le
correzioni fatte a mano (momento raggiunto o no, percentuale diversa).

- inizio: data di inizio riprese passata, oppure prima lavorazione svolta;
- color: almeno una sessione di color svolta, nessuna ancora in calendario e
  almeno metà delle ore quotate fatte; oppure una consegna già uscita;
- fine: progetto completato. Il momento dopo comprende sempre quelli prima.

Importi: preventivi approvati, al netto degli sconti e senza IVA, separati per
cliente perché la fattura va al cliente del preventivo. Quanto è già fatturato
(fatture di Claqo, lotti e scaglioni fatturati con un altro programma) copre gli
scaglioni nell'ordine. Gli extra restano al cost report; quelli in una quotazione a
consuntivo (α.172.415) si fatturano per intero e si contano a parte.
"""
from __future__ import annotations

import re
from datetime import date, datetime
from typing import Iterable, Optional

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.models import (
    AdvancePayment, AdvancePaymentStatus, BillingBatch, BillingBatchStatus, Booking, BookingState,
    DeliverableStatus, Invoice, InvoiceStatus, Job, JobCostLine, JobStatus, JobDeliverable, Project,
    ProjectBillingStep, ProjectStatus, Quote, QuoteStatus,
)
from app.services import invoice_client as _icl

KINDS = ("start", "color", "end")
DEFAULT_PCT = {"start": 30.0, "color": 40.0, "end": 30.0}
PHASES = ("todo", "work", "delivery", "done")   # da iniziare, in lavorazione, color finita, concluso
LABELS = {"start": "Inizio riprese", "color": "Color finita", "end": "Fine progetto"}
EPS = 0.01

_COLOR = re.compile(r"\bcolou?r|grading", re.I)
_NOT_COLOR = re.compile(r"dail|giornalier|pre[- ]?colou?r|trim ?pass|assistant|assistente", re.I)
_CLOSED = (ProjectStatus.completed, ProjectStatus.archived)


def _is_color(text: Optional[str]) -> bool:
    return bool(text and _COLOR.search(text) and not _NOT_COLOR.search(text))


def _label(notes: Optional[str], line: Optional[str]) -> str:
    """Di che lavoro si tratta: la voce collegata, altrimenti la prima riga della nota."""
    return line or (notes or "").split("\n", 1)[0]


def _signals(db: Session, tenant_id: int, ids: Optional[list[int]], now: datetime) -> dict[int, dict]:
    """Per progetto: prima lavorazione svolta, sessioni di color passate e future, consegne uscite."""
    out: dict[int, dict] = {}

    def at(pid: int) -> dict:
        return out.setdefault(pid, {"first": None, "color_past": [], "color_future": None,
                                    "quoted": 0.0, "done": 0.0, "delivered": 0})

    def scoped(q):
        q = q.filter(Job.tenant_id == tenant_id)
        return q.filter(Job.project_id.in_(ids)) if ids is not None else q

    live = or_(Booking.state.is_(None), Booking.state.notin_((BookingState.cancelled, BookingState.not_done)))
    for pid, first in scoped(db.query(Job.project_id, func.min(Booking.start_datetime))
                             .join(Booking, Booking.job_id == Job.id)
                             .filter(live, Booking.start_datetime <= now)).group_by(Job.project_id):
        at(pid)["first"] = first.date() if first else None
    # prima un filtro largo nel database, poi la regola esatta
    maybe = or_(*(func.lower(c).like(p) for c in (Booking.notes, JobCostLine.description)
                  for p in ("%color%", "%colour%", "%grading%")))
    for pid, start, notes, line in scoped(
            db.query(Job.project_id, Booking.start_datetime, func.substr(Booking.notes, 1, 120), JobCostLine.description)
            .join(Booking, Booking.job_id == Job.id)
            .outerjoin(JobCostLine, JobCostLine.id == Booking.job_cost_line_id).filter(live, maybe)):
        if not start or not _is_color(_label(notes, line)):
            continue
        s = at(pid)
        if start <= now:
            s["color_past"].append(start.date())
        else:
            s["color_future"] = min(s["color_future"] or start.date(), start.date())
    for pid, desc, quoted, done, accrued in scoped(
            db.query(Job.project_id, JobCostLine.description, JobCostLine.quantity_quoted,
                     JobCostLine.quantity_actual, JobCostLine.total_accrued)
            .join(JobCostLine, JobCostLine.job_id == Job.id)):
        s = at(pid)
        s["worked"] = s.get("worked") or (accrued or 0.0) > EPS
        if _is_color(desc):
            s["quoted"] += quoted or 0.0
            s["done"] += done or 0.0
    out_states = (DeliverableStatus.delivered, DeliverableStatus.closed)
    for pid, n in scoped(db.query(Job.project_id, func.count(JobDeliverable.id))
                         .join(JobDeliverable, JobDeliverable.job_id == Job.id)
                         .filter(JobDeliverable.status.in_(out_states))).group_by(Job.project_id):
        at(pid)["delivered"] = n
    return out


def _moments(p: Project, s: dict, rows: dict[str, ProjectBillingStep], today: date) -> dict[str, dict]:
    """I tre momenti: raggiunto o no, quando, e se lo ha deciso una persona."""
    first, past = s.get("first"), sorted(s.get("color_past") or [])
    started = bool(first or s.get("worked") or (p.shoot_start and p.shoot_start <= today))
    enough = not s.get("quoted") or s.get("done", 0.0) >= s["quoted"] / 2
    no_more = not s.get("color_future")
    color_done = no_more and ((bool(past) and enough) or bool(s.get("delivered")))
    closed = p.status in _CLOSED or p.finance_status == "closed"
    auto = {"start": (started, p.shoot_start if p.shoot_start and p.shoot_start <= today else first),
            "color": (color_done, past[-1] if past and color_done else None),
            "end": (closed, p.finance_closed_at.date() if p.finance_closed_at else None)}
    out = {}
    for kind in KINDS:
        row = rows.get(kind)
        manual = row is not None and row.reached is not None
        reached, on = (row.reached, row.reached_on) if manual else auto[kind]
        out[kind] = {"reached": bool(reached), "on": on if reached else None, "manual": manual}
    # il momento dopo comprende quelli prima, salvo un «no» scritto a mano
    for earlier, later in (("color", "end"), ("start", "color")):
        if out[later]["reached"] and not out[earlier]["reached"] and not out[earlier]["manual"]:
            out[earlier].update(reached=True, on=None)
    return out


def _phase(moments: dict[str, dict]) -> str:
    for kind, name in (("end", "done"), ("color", "delivery"), ("start", "work")):
        if moments[kind]["reached"]:
            return name
    return "todo"


def _agreed(db: Session, tenant_id: int, ids: Optional[list[int]], extras: bool = False) -> dict[int, dict[int, float]]:
    """Preventivi approvati, in valuta base: {progetto: {cliente: importo}}. Con `extras`
    solo le quotazioni a consuntivo di extra, che non entrano negli scaglioni."""
    q = db.query(Quote.project_id, Quote.client_id, Quote.total_after_discount, Quote.fx_rate_to_base).filter(
        Quote.tenant_id == tenant_id, Quote.status == QuoteStatus.approved, Quote.is_extras.is_(extras),
        or_(Quote.is_phantom.is_(None), Quote.is_phantom.is_(False)))
    if ids is not None:
        q = q.filter(Quote.project_id.in_(ids))
    out: dict[int, dict[int, float]] = {}
    for pid, cid, total, fx in q:
        if pid and total:
            by = out.setdefault(pid, {})
            by[cid] = by.get(cid, 0.0) + total * (fx or 1.0)
    return out


def _extras_batches(db: Session, tenant_id: int) -> list[BillingBatch]:
    """Lotti nati da una quotazione a consuntivo, già fatturati in Claqo o fuori."""
    return db.query(BillingBatch).filter(
        BillingBatch.tenant_id == tenant_id, BillingBatch.extras_quote_id.isnot(None),
        or_(BillingBatch.invoice_id.isnot(None), BillingBatch.status == BillingBatchStatus.billed_outside)).all()


def _billed(db: Session, tenant_id: int, ids: Optional[list[int]], extras: list[BillingBatch]) -> dict[int, dict[int, float]]:
    """Già fatturato, IVA e quotazioni a consuntivo escluse: {progetto: {cliente: importo}}."""
    apart: dict[int, float] = {}
    for b in extras:
        apart[b.invoice_id] = apart.get(b.invoice_id, 0.0) + (b.total_approved or 0.0)
    out: dict[int, dict[int, float]] = {}

    def add(pid, cid, amount):
        if pid and amount and (ids is None or pid in wanted):
            by = out.setdefault(pid, {})
            by[cid] = by.get(cid, 0.0) + amount

    wanted = set(ids or ())
    by_batch = dict(db.query(BillingBatch.invoice_id, BillingBatch.project_id).filter(
        BillingBatch.tenant_id == tenant_id, BillingBatch.invoice_id.isnot(None)))
    for inv in db.query(Invoice).filter(Invoice.tenant_id == tenant_id, Invoice.status != InvoiceStatus.cancelled,
                                        # la nota di credito annulla la sua fattura, che qui già non si conta
                                        or_(Invoice.doc_type.is_(None), Invoice.doc_type != "TD04")):
        pid = inv.project_id or by_batch.get(inv.id)
        if not pid and (inv.job_id or inv.quote_id):
            pid = (db.query(Job.project_id).filter(Job.id == inv.job_id).scalar() if inv.job_id
                   else db.query(Quote.project_id).filter(Quote.id == inv.quote_id).scalar())
        add(pid, inv.client_id, max(0.0, abs(inv.subtotal or 0.0) - apart.get(inv.id, 0.0)))
    outside = db.query(BillingBatch).filter(BillingBatch.tenant_id == tenant_id,
                                            BillingBatch.status == BillingBatchStatus.billed_outside,
                                            BillingBatch.extras_quote_id.is_(None))
    if ids is not None:
        outside = outside.filter(BillingBatch.project_id.in_(ids))
    for b in outside:
        add(b.project_id, next(iter(_icl.batch_clients(db, [b])), None), b.total_approved)
    for ap in outside_steps(db, tenant_id, ids):
        add(ap.project_id, _icl.advance_client_id(db, ap), ap.amount)
    return out


def _paid(db: Session, tenant_id: int, ids: Optional[list[int]]) -> dict[int, float]:
    """Incassato, IVA esclusa, dove è noto: dei lotti fatturati altrove non si sa, quindi non compaiono."""
    out: dict[int, float] = {}
    for ap in outside_steps(db, tenant_id, ids):
        if ap.outside_paid is not None:
            out[ap.project_id] = out.get(ap.project_id, 0.0) + ap.outside_paid
    q = db.query(Invoice.project_id, Invoice.amount_paid, Invoice.subtotal, Invoice.total).filter(
        Invoice.tenant_id == tenant_id, Invoice.status != InvoiceStatus.cancelled, Invoice.amount_paid > 0,
        or_(Invoice.doc_type.is_(None), Invoice.doc_type != "TD04"), Invoice.project_id.isnot(None))
    for pid, paid, net, gross in q.filter(Invoice.project_id.in_(ids)) if ids is not None else q:
        out[pid] = out.get(pid, 0.0) + paid * ((net or 0.0) / gross if gross else 1.0)
    return out


def work(db: Session, tenant_id: int, ids: Optional[list[int]] = None) -> dict[int, dict[str, float]]:
    """Dal cost report, in valuta base: {progetto: {quoted, done, expected}}.

    `expected` è il complessivo a fine lavori: quanto fatto, extra compresi, più quanto resta del preventivo."""
    out: dict[int, dict[str, float]] = {}

    def add(pid, fx, quoted, done, expected):
        o = out.setdefault(pid, {"quoted": 0.0, "done": 0.0, "expected": 0.0})
        for k, v in (("quoted", quoted), ("done", done), ("expected", expected)):
            o[k] += (v or 0.0) * (fx or 1.0)

    def scoped(q):
        q = q.outerjoin(Quote, Quote.id == Job.quote_id).filter(
            Job.tenant_id == tenant_id, Job.project_id.isnot(None), Job.status != JobStatus.cancelled)
        return q.filter(Job.project_id.in_(ids)) if ids is not None else q

    for row in scoped(db.query(Job.project_id, Quote.fx_rate_to_base, func.sum(JobCostLine.total_quoted),
                               func.sum(JobCostLine.total_accrued), func.sum(JobCostLine.total_expected))
                      .join(JobCostLine, JobCostLine.job_id == Job.id)).group_by(Job.project_id, Quote.fx_rate_to_base):
        add(*row)
    for pid, fx, quoted, done, status in scoped(
            db.query(Job.project_id, Quote.fx_rate_to_base, JobDeliverable.total_quoted,
                     JobDeliverable.total_accrued, JobDeliverable.billing_status)
            .join(JobDeliverable, JobDeliverable.job_id == Job.id)).filter(JobDeliverable.deleted_at.is_(None)):
        lost = getattr(status, "value", status) == "lost"      # persa: resta solo quanto già fatto
        add(pid, fx, quoted, done, done if lost else max(quoted or 0.0, done or 0.0))
    return out


def outside_steps(db: Session, tenant_id: int, ids: Optional[Iterable[int]] = None) -> list[AdvancePayment]:
    """Scaglioni fatturati con un altro programma: acconti senza fattura di Claqo."""
    q = db.query(AdvancePayment).filter(
        AdvancePayment.tenant_id == tenant_id, AdvancePayment.invoice_id.is_(None),
        AdvancePayment.status.in_((AdvancePaymentStatus.open, AdvancePaymentStatus.consumed)))
    if ids is not None:
        q = q.filter(AdvancePayment.project_id.in_(list(ids)))
    return q.order_by(AdvancePayment.id).all()


def _split(total: float, pct: dict[str, float]) -> dict[str, float]:
    """Importi degli scaglioni: l'ultimo prende il resto, così la somma torna sempre."""
    out, left = {}, round(total, 2)
    for kind in KINDS[:-1]:
        out[kind] = round(total * pct[kind] / 100, 2)
        left = round(left - out[kind], 2)
    out[KINDS[-1]] = left
    return out


def overview(db: Session, tenant_id: int, projects: list[Project], today: Optional[date] = None,
             money: bool = True, now: Optional[datetime] = None) -> dict[int, dict]:
    """{id progetto: {phase, moments, pct, clients: [{client_id, agreed, billed, due, steps}], agreed, billed, due}}."""
    now = now or datetime.now()
    today = today or now.date()
    # con tanti progetti conviene leggere tutto il tenant che elencare gli id
    ids = [p.id for p in projects] if len(projects) <= 50 else None
    if not projects:
        return {}
    signals = _signals(db, tenant_id, ids, now)
    rows: dict[int, dict[str, ProjectBillingStep]] = {}
    q = db.query(ProjectBillingStep).filter(ProjectBillingStep.tenant_id == tenant_id)
    for r in q.filter(ProjectBillingStep.project_id.in_(ids)) if ids is not None else q:
        rows.setdefault(r.project_id, {})[r.kind] = r
    agreed = _agreed(db, tenant_id, ids) if money else {}
    extras = _extras_batches(db, tenant_id) if money else []
    billed = _billed(db, tenant_id, ids, extras) if money else {}
    paid = _paid(db, tenant_id, ids) if money else {}
    extra_agreed = _agreed(db, tenant_id, ids, extras=True) if money else {}
    extra_billed: dict[int, float] = {}
    for b in extras:
        extra_billed[b.project_id] = extra_billed.get(b.project_id, 0.0) + (b.total_approved or 0.0)
    out = {}
    for p in projects:
        mine = rows.get(p.id, {})
        moments = _moments(p, signals.get(p.id, {}), mine, today)
        pct = {k: mine[k].pct if k in mine and mine[k].pct is not None else DEFAULT_PCT[k] for k in KINDS}
        clients = []
        for cid, total in sorted(agreed.get(p.id, {}).items(), key=lambda x: -x[1]):
            clients.append(_client_steps(cid, total, billed.get(p.id, {}).get(cid, 0.0), pct, moments))
        out[p.id] = {"phase": _phase(moments), "moments": moments, "pct": pct, "clients": clients,
                     "paid": round(paid[p.id], 2) if p.id in paid else None,
                     "extras": {"agreed": round(sum(extra_agreed.get(p.id, {}).values()), 2),
                                "billed": round(extra_billed.get(p.id, 0.0), 2)},
                     **{k: round(sum(c[k] for c in clients), 2) for k in ("agreed", "billed", "due")}}
    return out


def _client_steps(cid: int, total: float, billed: float, pct: dict, moments: dict) -> dict:
    left, steps, due = billed, [], 0.0
    for kind, amount in _split(total, pct).items():
        covered = round(min(max(left, 0.0), amount), 2)
        left = round(left - covered, 2)
        rest = round(amount - covered, 2)
        state = ("billed" if rest <= EPS and amount > EPS
                 else "due" if moments[kind]["reached"] and rest > EPS
                 else "later")
        due += rest if state == "due" else 0.0
        steps.append({"kind": kind, "amount": amount, "billed": covered, "rest": rest, "state": state})
    return {"client_id": cid, "agreed": round(total, 2), "billed": round(billed, 2), "due": round(due, 2), "steps": steps}
