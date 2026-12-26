"""Quotazione a consuntivo fatta solo di extra (α.172.415).

Regola di Matteo del 26/12/2026: i consuntivi si calcolano sempre durante il
progetto; il commerciale può scegliere di chiedere al cliente gli extra con una
quotazione a consuntivo.

È un preventivo normale (`Quote.is_extras`): si scrive, si sconta, si stampa e
si invia come gli altri. Cambia cosa c'è dietro: ogni riga copre un extra già
nel cost report (`QuoteLine.extra_jcl_id` oppure `extra_deliverable_id`) per
l'importo `extra_amount`.

- bozza o inviata: gli extra sono impegnati, il cost report non li propone più;
- approvata: nessun job nuovo. Nasce un lotto già validato, che l'amministrazione
  trova tra quelli da fatturare; lo sconto concesso è registrato come perso;
- rifiutata, scaduta o cancellata: gli extra tornano da decidere.

Non entra negli scaglioni 30/40/30: gli extra si fatturano per intero.
Da non confondere con `Quote.is_phantom`, il consuntivo di un lavoro prenotato
senza alcun preventivo.
"""
from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from typing import Iterable, Optional

from fastapi import HTTPException
from sqlalchemy import func, or_
from sqlalchemy.orm import Session, joinedload

from app.context import current_tenant_id
from app.models import (
    BillingBatch, BillingBatchLine, BillingBatchStatus, DeliverableBillingStatus, JCLBillingStatus, Job,
    JobCostLine, JobDeliverable, JobStatus, LossEntry, LossReason, Project, Quote, QuoteLine, QuoteStatus, User,
)
from app.services import processes
from app.services.clock import now_utc
from app.services.quote_pricing import effective_line_total, effective_unit_price

ACTIVE = (QuoteStatus.draft, QuoteStatus.sent)
EPS = 0.02


# ── quanto è impegnato, quanto è approvato ───────────────────

def _covering(db: Session, *cols, statuses):
    return (db.query(*cols).select_from(QuoteLine).join(Quote, Quote.id == QuoteLine.quote_id)
            .filter(Quote.is_extras.is_(True), Quote.deleted_at.is_(None), Quote.status.in_(statuses)))


def reserved(db: Session, jcl_ids: Iterable[int], skip_quote_id: Optional[int] = None) -> dict[int, float]:
    """Extra impegnati in una quotazione non ancora approvata: {voce: importo}."""
    ids = list(jcl_ids)
    if not ids:
        return {}
    q = _covering(db, QuoteLine.extra_jcl_id, func.sum(QuoteLine.extra_amount), statuses=ACTIVE).filter(
        QuoteLine.extra_jcl_id.in_(ids))
    if skip_quote_id:
        q = q.filter(Quote.id != skip_quote_id)
    return {i: round(a or 0.0, 2) for i, a in q.group_by(QuoteLine.extra_jcl_id)}


def reserved_deliverables(db: Session):
    """Sottoquery: consegne impegnate in una quotazione non ancora approvata."""
    return _covering(db, QuoteLine.extra_deliverable_id, statuses=ACTIVE).filter(
        QuoteLine.extra_deliverable_id.isnot(None))


def covered(db: Session, *, jcl_id: Optional[int] = None, deliverable_id: Optional[int] = None) -> float:
    """Extra approvati dal cliente: da qui in poi valgono come quotati."""
    q = _covering(db, func.coalesce(func.sum(QuoteLine.extra_amount), 0.0),
                  statuses=(QuoteStatus.approved,)).filter(QuoteLine.is_optional.is_(False))
    q = q.filter(QuoteLine.extra_jcl_id == jcl_id) if jcl_id else q.filter(
        QuoteLine.extra_deliverable_id == deliverable_id)
    return float(q.scalar() or 0.0)


# ── extra disponibili ────────────────────────────────────────

def _beyond(db: Session, row, amount: float) -> float:
    from app.services.cost_report_flow import within_quote
    return round(amount - within_quote(db, row, amount), 2) if amount > EPS else 0.0


def _jobs(db: Session, project_id: int) -> dict[int, Job]:
    jobs = (db.query(Job).outerjoin(Quote, Quote.id == Job.quote_id)
            .filter(Job.project_id == project_id, Job.tenant_id == current_tenant_id(),
                    Job.status != JobStatus.cancelled,
                    # il lavoro senza preventivo ha già il suo consuntivo da promuovere
                    or_(Quote.id.is_(None), Quote.is_phantom.is_(None), Quote.is_phantom.is_(False))))
    return {j.id: j for j in jobs}


def available(db: Session, project_id: int) -> list[dict]:
    """Extra del progetto da portare in quotazione: quelli liberi e quelli in un
    cost report ancora da validare. Chi è già validato o rettificato resta dov'è."""
    from app.routers.write_offs import _advance_paid
    from app.services import batch_line_billing as _blb
    from app.services import batch_overruns as _bov
    from app.services.billing_slice_guard import closed_bulk
    jobs = _jobs(db, project_id)
    if not jobs:
        return []
    lines = db.query(JobCostLine).filter(
        JobCostLine.job_id.in_(jobs), JobCostLine.is_billable.is_(True), JobCostLine.total_accrued > 0,
        JobCostLine.billing_status != JCLBillingStatus.lost).all()
    ids = [ln.id for ln in lines]
    closed = closed_bulk(db, ids)
    paid = _advance_paid(db, ids) if ids else {}
    waiting: dict[int, float] = {}
    parts: dict[str, list] = {}
    for bl in (db.query(BillingBatchLine).join(BillingBatch, BillingBatch.id == BillingBatchLine.batch_id)
               .filter(BillingBatch.project_id == project_id, BillingBatch.status.in_(_bov.OPEN))):
        jid = bl.job_cost_line_id
        if jid:
            waiting[jid] = waiting.get(jid, 0.0) + (bl.total_approved or 0.0)
        untouched = abs((bl.total_proposed or 0.0) - (bl.total_approved or 0.0)) <= 0.005
        if bl.batch.status == BillingBatchStatus.draft and untouched:
            over = round((bl.total_approved or 0.0) - _bov.quoted_part(db, bl), 2)
            if over > EPS:
                parts.setdefault(f"l{jid}" if jid else f"d{bl.job_deliverable_id}", []).append((bl, over))
    out = []

    def add(key, row, name, free):
        mine = parts.get(key, [])
        amount = round(free + sum(a for _, a in mine), 2)
        if amount > EPS:
            job = jobs[row.job_id]
            out.append({"key": key, "row": row, "job": job, "client_id": job.client_id, "description": name,
                        "amount": amount, "parts": mine, "batches": sorted({bl.batch.code for bl, _ in mine})})

    for ln in lines:
        left = round((ln.total_accrued or 0.0) - closed.get(ln.id, 0.0) - paid.get(ln.id, 0.0)
                     - waiting.get(ln.id, 0.0), 2)
        add(f"l{ln.id}", ln, ln.description, _beyond(db, ln, left))
    # una consegna si fattura in un colpo solo: qui entra solo se è extra per intero
    free = {jd.id: jd for jd in _blb.deliverable_candidates(db, project_id)}
    held = {bl.job_deliverable_id for k, v in parts.items() if k[0] == "d" for bl, _ in v}
    for jd in db.query(JobDeliverable).filter(JobDeliverable.job_id.in_(jobs),
                                              JobDeliverable.id.in_([*free, *held])):
        whole = _blb.deliverable_billable_now(jd)
        over = _beyond(db, jd, whole) if jd.id in free else sum(a for _, a in parts[f"d{jd.id}"])
        if abs(over - whole) <= EPS:
            add(f"d{jd.id}", jd, jd.name, whole if jd.id in free else 0.0)
    out.sort(key=lambda i: ((i["job"].code or "").casefold(), -i["amount"], (i["description"] or "").casefold()))
    return out


# ── creazione ────────────────────────────────────────────────

def _priced(row, amount: float) -> tuple[float, str, float]:
    """Quantità, unità e prezzo che danno esattamente `amount`; altrimenti a corpo."""
    price = round((getattr(row, "overrun_unit_price", None) if not getattr(row, "is_extra", False) else None)
                  or row.unit_price or 0.0, 4)
    if price > 0:
        qty = round(amount / price, 2)
        if qty > 0 and abs(qty * price - amount) < 0.005:
            return qty, row.unit or "flat", price
    return 1.0, "flat", amount


def _take_from_batches(db: Session, items: list[dict], number: str, user: User) -> None:
    """Toglie gli extra scelti dai cost report ancora da validare. La parte quotata resta lì."""
    from app.routers import billing as _billing
    from app.services import batch_events as _bev
    touched = {}
    for it in items:
        for bl, over in it["parts"]:
            batch, keep = bl.batch, round((bl.total_approved or 0.0) - over, 2)
            touched[batch.id] = batch
            _bev.log(db, batch, _bev.EXTRA_QUOTED, user, note=number, line_id=bl.id,
                     description=(bl.description or "")[:200], amount=over)
            if keep > 0.005:
                bl.total_proposed = bl.total_approved = keep
            else:
                _billing._defer_line(db, batch, bl, user)
    db.flush()
    for batch in touched.values():
        db.expire(batch, ["lines"])
        _billing._recompute_batch_totals(batch)
        if not batch.lines:
            batch.status = BillingBatchStatus.cancelled
            _bev.log(db, batch, _bev.CANCELLED, user, note=number)


def create(db: Session, project: Project, choices: dict[str, float], user: User) -> Quote:
    """`choices`: {chiave: importo visto da chi sceglie}. Se nel frattempo è cambiato, 409."""
    from app.models import Client
    from app.routers.quotes import _line_category, _next_quote_number_progressive, _recalc_quote
    items = [i for i in available(db, project.id) if i["key"] in choices]
    if len(items) != len(choices) or any(abs(i["amount"] - choices[i["key"]]) > 0.01 for i in items):
        raise HTTPException(409, "Qualche extra è cambiato nel frattempo: ricarica e ricontrolla")
    if len({i["client_id"] for i in items}) > 1:
        raise HTTPException(400, "Gli extra scelti sono di clienti diversi: serve una quotazione per ciascuno")
    origin = [i["job"].quote for i in items if i["job"].quote is not None]
    money = {(q.currency or "EUR", q.fx_rate_to_base or 1.0) for q in origin}
    if len(money) > 1:
        raise HTTPException(400, "Gli extra scelti sono in valute diverse: serve una quotazione per ciascuna")
    src = origin[0] if origin else None
    client = db.get(Client, items[0]["client_id"] or project.client_id)
    if client is None:
        raise HTTPException(400, "Progetto senza cliente: assegnalo prima di fare una quotazione")
    q = Quote(
        tenant_id=current_tenant_id(), number=_next_quote_number_progressive(db, project=project, client=client),
        project_id=project.id, client_id=client.id, is_extras=True, status=QuoteStatus.draft,
        title=f"Quotazione a consuntivo: {project.title}"[:255], issue_date=date.today(),
        vat_rate=src.vat_rate if src else 22.0,
        currency=src.currency if src else "EUR", fx_rate_to_base=src.fx_rate_to_base if src else 1.0,
        fx_rate_fixed_at=src.fx_rate_fixed_at if src else None)
    db.add(q)
    db.flush()
    for n, it in enumerate(items, 1):
        row = it["row"]
        is_line = isinstance(row, JobCostLine)
        qty, unit, price = _priced(row, it["amount"])
        origin_line = db.get(QuoteLine, row.quote_line_id) if row.quote_line_id else None
        db.add(QuoteLine(
            quote_id=q.id, section="A", position=f"A.{n}", sort_order=n, description=(it["description"] or "Extra")[:255],
            quantity=qty, unit=unit, unit_price=price, price_item_id=getattr(row, "price_item_id", None),
            category_override=_line_category(origin_line) if origin_line else None, is_deliverable=not is_line,
            extra_jcl_id=row.id if is_line else None, extra_deliverable_id=None if is_line else row.id,
            extra_amount=it["amount"]))
    _take_from_batches(db, items, q.number, user)
    db.flush()
    db.refresh(q)
    _recalc_quote(q)
    return q


# ── passaggi di stato ────────────────────────────────────────

def _check(db: Session, q: Quote) -> list[tuple[QuoteLine, float]]:
    """Le righe sono tutte extra, non chiedono più del consuntivo e l'extra c'è ancora."""
    rows = []
    for ln in q.lines:
        if ln.is_optional:
            continue
        net = effective_line_total(ln, q)
        if not (ln.extra_jcl_id or ln.extra_deliverable_id):
            raise HTTPException(400, f"«{ln.description}» non è un extra del cost report: in una quotazione a "
                                     "consuntivo ci sono solo extra. Toglila o mettila in un preventivo normale.")
        if net > (ln.extra_amount or 0.0) + 0.01:
            raise HTTPException(400, f"«{ln.description}»: {net:.2f} supera il consuntivo ({ln.extra_amount:.2f}). "
                                     "Puoi scontare un extra, non aumentarlo.")
        if net <= 0.005:
            raise HTTPException(400, f"«{ln.description}» vale zero: togli la riga, l'extra torna da decidere")
        rows.append((ln, round(min(net, ln.extra_amount or 0.0), 2)))
    if not rows:
        raise HTTPException(400, "Nessun extra in questa quotazione")
    _check_backed(db, q, [ln for ln, _ in rows])
    return rows


def _check_backed(db: Session, q: Quote, lines: list[QuoteLine]) -> None:
    from app.routers.write_offs import _advance_paid
    from app.services import batch_overruns as _bov
    from app.services.billing_slice_guard import closed_bulk
    ids = [ln.extra_jcl_id for ln in lines if ln.extra_jcl_id]
    closed = closed_bulk(db, ids, with_reserved=False)
    others, paid = reserved(db, ids, skip_quote_id=q.id), _advance_paid(db, ids) if ids else {}
    waiting = dict(db.query(BillingBatchLine.job_cost_line_id, func.sum(BillingBatchLine.total_approved))
                   .join(BillingBatch, BillingBatch.id == BillingBatchLine.batch_id)
                   .filter(BillingBatchLine.job_cost_line_id.in_(ids), BillingBatch.status.in_(_bov.OPEN))
                   .group_by(BillingBatchLine.job_cost_line_id)) if ids else {}
    seen = set()
    for ln in lines:
        key = (ln.extra_jcl_id, ln.extra_deliverable_id)
        ok = key not in seen
        seen.add(key)
        if ok and ln.extra_jcl_id:
            jcl = db.get(JobCostLine, ln.extra_jcl_id)
            left = round((jcl.total_accrued or 0.0) - closed.get(jcl.id, 0.0) - paid.get(jcl.id, 0.0)
                         - (waiting.get(jcl.id) or 0.0) - others.get(jcl.id, 0.0), 2) if jcl else 0.0
            ok = jcl is not None and jcl.billing_status != JCLBillingStatus.lost and (
                _beyond(db, jcl, left) >= (ln.extra_amount or 0.0) - EPS)
        elif ok:
            from app.services.batch_line_billing import deliverable_billable_now
            jd = db.get(JobDeliverable, ln.extra_deliverable_id)
            busy = _covering(db, QuoteLine.id, statuses=ACTIVE).filter(
                QuoteLine.extra_deliverable_id == ln.extra_deliverable_id, Quote.id != q.id).first()
            ok = (jd is not None and jd.deleted_at is None and busy is None
                  and jd.billing_status == DeliverableBillingStatus.not_billed
                  and abs(deliverable_billable_now(jd) - (ln.extra_amount or 0.0)) <= EPS)
        if not ok:
            raise HTTPException(409, f"«{ln.description}»: il consuntivo è cambiato dopo la quotazione. "
                                     "Togli la riga e riprendi l'extra dal progetto.")


def batch_of(db: Session, q: Quote) -> Optional[BillingBatch]:
    return db.query(BillingBatch).options(joinedload(BillingBatch.lines)).filter(
        BillingBatch.extras_quote_id == q.id, BillingBatch.status != BillingBatchStatus.cancelled).first()


def change_status(db: Session, q: Quote, new: QuoteStatus, user: User) -> Optional[BillingBatch]:
    """Cambia stato alla quotazione. Approvata: lotto pronto per l'amministrazione."""
    if new == q.status:
        return None
    if QuoteStatus.approved in (new, q.status):
        # crea o annulla un lotto validato: serve chi valida i cost report di questo progetto
        processes.require(db, user, "cost_report", "validate", q.project)
    if new == QuoteStatus.superseded:
        raise HTTPException(400, "Una quotazione a consuntivo non ha versioni: rifiutala e creane un'altra")
    if q.status == QuoteStatus.approved:
        _reopen(db, q, user)
        q.status = QuoteStatus.sent      # di nuovo impegnati, non più quotati
        db.flush()
    if new == QuoteStatus.approved:
        batch = _approve(db, q, _check(db, q), user)
    else:
        batch = None
        if new == QuoteStatus.sent:
            _check(db, q)
        elif new == QuoteStatus.draft and q.status not in ACTIVE:
            _check_backed(db, q, [ln for ln in q.lines if ln.extra_jcl_id or ln.extra_deliverable_id])
    q.status = new
    return batch


def _approve(db: Session, q: Quote, rows: list[tuple[QuoteLine, float]], user: User) -> BillingBatch:
    from app.routers import billing as _billing
    from app.routers.cost_report_flow import _new_batch
    from app.services import batch_events as _bev
    from app.services import batch_line_billing as _blb
    sources = {ln.id: db.get(JobCostLine, ln.extra_jcl_id) if ln.extra_jcl_id
               else db.get(JobDeliverable, ln.extra_deliverable_id) for ln, _ in rows}
    batch = _new_batch(db, q.project, user, f"Quotazione a consuntivo {q.number}", list(sources.values()))
    batch.extras_quote_id = q.id
    for ln, net in rows:
        row, cover = sources[ln.id], round(ln.extra_amount or 0.0, 2)
        if ln.extra_jcl_id:
            bl = BillingBatchLine(batch_id=batch.id, job_cost_line_id=row.id, is_extra=bool(row.is_extra))
            db.add(bl)
            if row.billing_status == JCLBillingStatus.not_billed:
                row.billing_status, row.billing_batch_id = JCLBillingStatus.in_batch, batch.id
        else:
            bl = _blb.add_deliverable_line(db, batch, row)
        bl.description, bl.quantity, bl.unit = ln.description, ln.quantity, ln.unit
        bl.unit_price = effective_unit_price(ln, q)
        bl.total_proposed, bl.total_approved = cover, net
        db.flush()
        if cover - net > 0.005:
            db.add(LossEntry(
                tenant_id=current_tenant_id(), project_id=q.project_id, job_cost_line_id=ln.extra_jcl_id,
                billing_batch_line_id=bl.id, amount=round(cover - net, 2), reason=LossReason.manager_discount,
                notes=f"Sconto nella quotazione a consuntivo {q.number}", created_by_user_id=user.id))
    db.flush()
    db.expire(batch, ["lines"])
    _billing._recompute_batch_totals(batch)
    batch.status = BillingBatchStatus.approved
    batch.approved_by_user_id, batch.approved_at = user.id, now_utc()
    _bev.log(db, batch, _bev.VALIDATED, user, note=q.number, proposed=batch.total_proposed,
             approved=batch.total_approved, lost=batch.total_lost)
    _billing._notify_batch(
        db, batch, "invoice", "emit", kind="extras_quote_approved",
        title=f"Quotazione a consuntivo approvata, da fatturare: {_billing._who(q.project)}",
        body=f"{q.number} · {batch.total_approved:.2f} €", actor=user)
    return batch


def _reopen(db: Session, q: Quote, user: User) -> None:
    """Toglie l'approvazione: il lotto si annulla, se non è già in una fattura."""
    from app.routers import billing as _billing
    from app.services import batch_events as _bev
    from app.services import batch_overruns as _bov
    batch = batch_of(db, q)
    if batch is None:
        return
    if batch.status != BillingBatchStatus.approved or batch.invoice_id:
        raise HTTPException(409, f"Extra già fatturati nel lotto {batch.code}: annulla prima la fattura")
    _billing._release_batch_lines(db, batch)
    batch.status = BillingBatchStatus.cancelled
    batch.extras_quote_id = None
    _bev.log(db, batch, _bev.CANCELLED, user, note=q.number)
    db.flush()
    # la parte quotata della stessa voce può essere in un altro lotto aperto
    for bl in batch.lines:
        other = bl.job_cost_line_id and (
            db.query(BillingBatchLine).join(BillingBatch, BillingBatch.id == BillingBatchLine.batch_id)
            .filter(BillingBatchLine.job_cost_line_id == bl.job_cost_line_id,
                    BillingBatch.status.in_(_bov.OPEN)).first())
        if other and bl.job_cost_line.billing_status == JCLBillingStatus.not_billed:
            bl.job_cost_line.billing_status, bl.job_cost_line.billing_batch_id = JCLBillingStatus.in_batch, other.batch_id


def quotes_of(db: Session, project_id: int) -> list[dict]:
    """Quotazioni a consuntivo del progetto, dalla più recente."""
    rows = db.query(Quote).filter(
        Quote.project_id == project_id, Quote.tenant_id == current_tenant_id(), Quote.is_extras.is_(True),
        Quote.deleted_at.is_(None)).order_by(Quote.id.desc()).all()
    batches = {b.extras_quote_id: b for b in db.query(BillingBatch).filter(
        BillingBatch.extras_quote_id.in_([q.id for q in rows]))} if rows else {}
    out = []
    for q in rows:
        b = batches.get(q.id)
        out.append({"id": q.id, "number": q.number, "title": q.title, "status": q.status.value,
                    "date": q.issue_date.isoformat() if q.issue_date else None, "total": q.total_after_discount or 0.0,
                    "actual": round(sum(ln.extra_amount or 0.0 for ln in q.lines if not ln.is_optional), 2),
                    "batch": SimpleNamespace(**{"code": b.code, "status": b.status.value}).__dict__ if b else None})
    return out
