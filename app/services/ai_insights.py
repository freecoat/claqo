"""α.172.340 — Strumenti di lettura della fase 3 del programma AI.

Domande sui numeri e sulle code di lavoro, in sola lettura:
- `project_economics`: costi e ricavi di un progetto con gli STESSI numeri
  del Cost Report (riusa `cost_report.job_cost_report`, job per job);
- `revenue_report`: fatturato per periodo, per cliente / mese / progetto,
  con incassato, da incassare e scaduto (regole di `sal_metrics`:
  imponibile, niente bozze/annullate, note di credito TD04 in negativo);
- `leave_requests`: richieste di ferie, permessi e malattie (default: da approvare);
- `kdm_requests`: richieste KDM/DKDM con stato, sala, validità.

Come `ai_lookup`: filtro azienda, permesso di lettura della pagina
equivalente (`ai_permissions`), esposti anche dal connettore MCP.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Any, Optional

from sqlalchemy import or_
from sqlalchemy.orm import Session, joinedload

from app.context import current_tenant_id
from app.models.models import (
    Client, Invoice, InvoiceStatus, Job, Project, Resource, ResourceUnavailability,
    SupplierInvoice, SupplierInvoiceStatus, UnavailabilityStatus,
)
from app.services.ai_capability_registry import ai_capability
from app.services.ai_lookup import _clamp, _rank, _status
from app.services.clock import now_utc


def _d(v) -> Optional[date]:
    if not v:
        return None
    if isinstance(v, date):
        return v
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        raise ValueError(f"Data non valida: {v!r} (usa AAAA-MM-GG)")


def _r(v) -> float:
    return round(float(v or 0), 2)


def _run_sync(coro):
    """Esegue una funzione `async` del router che non attende nulla (calcolo
    puro su DB) dentro un handler sincrono, anche con un event loop attivo."""
    try:
        coro.send(None)
    except StopIteration as stop:
        return stop.value
    coro.close()
    raise RuntimeError("calcolo asincrono inatteso")


def _find_project(db: Session, data: dict) -> Project:
    q = db.query(Project).filter(Project.tenant_id == current_tenant_id())
    pid = data.get("project_id")
    if pid:
        p = q.filter(Project.id == int(pid)).first()
        if not p:
            raise ValueError(f"Progetto #{pid} non trovato")
        return p
    found, _ = _rank(q.all(), data.get("project"), lambda p: f"{p.code} {p.title}")
    if not data.get("project") or not found:
        raise ValueError("Indica project_id o il nome/codice del progetto (cercalo con search_projects)")
    if len(found) > 1:
        names = ", ".join(f"#{p.id} {p.code} {p.title}" for p in found[:5])
        raise ValueError(f"Più progetti corrispondono: {names}. Indica project_id.")
    return found[0]


# ── costi e ricavi di progetto ───────────────────────────────────────

@ai_capability("project_economics", category="readonly")
def project_economics(db: Session, data: dict, *, user=None) -> dict:
    """Quotato, maturato, stimato, costo interno, fatture passive, margini,
    fatturato e incassato per progetto e per job (numeri del Cost Report)."""
    from app.routers.cost_report import job_cost_report
    proj = _find_project(db, data)
    jobs = db.query(Job).filter(Job.project_id == proj.id).order_by(Job.id).all()
    keys = ("total_quoted", "total_accrued", "total_expected", "total_cost_accrued",
            "total_cost_external", "bookings_hours", "bookings_hours_cost", "total_expenses",
            "estimated_cost", "margin", "invoiced", "paid")
    tot = defaultdict(float)
    rows = []
    for j in jobs:
        rep = _run_sync(job_cost_report(j.id, db))
        s = rep.get("summary") or {}
        for k in keys:
            tot[k] += float(s.get(k) or 0)
        rows.append({
            "job_id": j.id, "code": j.code, "title": j.title, "status": _status(j.status),
            "quoted": _r(s.get("total_quoted")), "accrued": _r(s.get("total_accrued")),
            "expected": _r(s.get("total_expected")),
            "internal_cost_accrued": _r(s.get("total_cost_accrued")),
            "booked_hours": _r(s.get("bookings_hours")),
            "estimated_cost": _r(s.get("estimated_cost")), "margin": _r(s.get("margin")),
            "real_margin": _r(s.get("real_margin")),
            "over_under_now": _r(s.get("over_under_now")),
            "invoiced": _r(s.get("invoiced")), "paid": _r(s.get("paid")),
        })
    # Fatture passive: quelle del progetto valgono per tutti i job → contate una volta.
    sup = db.query(SupplierInvoice).filter(
        SupplierInvoice.tenant_id == current_tenant_id(),
        SupplierInvoice.deleted_at.is_(None),
        SupplierInvoice.payment_status != SupplierInvoiceStatus.cancelled,
        or_(SupplierInvoice.project_id == proj.id,
            SupplierInvoice.job_id.in_([j.id for j in jobs] or [0])),
    ).all()
    supplier_total = sum((i.amount_total or 0) for i in sup)
    # Acconti e fatture a livello di progetto (senza job) non stanno nei job.
    proj_inv = db.query(Invoice).filter(
        Invoice.project_id == proj.id, Invoice.job_id.is_(None),
        Invoice.status.in_([InvoiceStatus.sent, InvoiceStatus.paid, InvoiceStatus.overdue]),
    ).all()
    proj_invoiced = sum((i.total or 0) * (-1 if i.doc_type == "TD04" else 1) for i in proj_inv)
    proj_paid = sum((i.amount_paid or 0) for i in proj_inv)
    accrued, cost_acc = tot["total_accrued"], tot["total_cost_accrued"]
    rows.sort(key=lambda r: r["margin"])
    warnings = []
    if tot["bookings_hours"] > 0 and tot["bookings_hours_cost"] == 0 and cost_acc == 0:
        warnings.append("Le risorse prenotate non hanno un costo orario configurato (Risorse → costo "
                        "interno / tariffa freelance / costo sala): i margini NON includono il costo del "
                        "personale e delle sale, quindi sono sovrastimati.")
    if tot["total_quoted"] and not tot["invoiced"] and not proj_invoiced:
        warnings.append("Nessuna fattura emessa su questo progetto.")
    return {
        "project_id": proj.id, "code": proj.code, "title": proj.title,
        "client": proj.client.name if getattr(proj, "client", None) else None,
        "jobs_count": len(jobs),
        "totals": {
            "quoted": _r(tot["total_quoted"]), "accrued": _r(accrued),
            "expected": _r(tot["total_expected"]),
            "booked_hours": _r(tot["bookings_hours"]),
            "bookings_cost": _r(tot["bookings_hours_cost"]),
            "expenses": _r(tot["total_expenses"]),
            "estimated_cost": _r(tot["estimated_cost"]),
            "margin_on_quote": _r(tot["margin"]),
            "internal_cost_accrued": _r(cost_acc),
            "supplier_invoices": _r(supplier_total),
            "real_margin": _r(accrued - cost_acc),
            "real_margin_full": _r(accrued - cost_acc - supplier_total),
            "invoiced": _r(tot["invoiced"] + proj_invoiced),
            "paid": _r(tot["paid"] + proj_paid),
            "to_collect": _r(tot["invoiced"] + proj_invoiced - tot["paid"] - proj_paid),
        },
        "jobs": rows,
        "warnings": warnings,
        "notes": ("margin_on_quote = quotato − (costo booking + spese); real_margin = maturato − "
                  "costo interno delle ore fatte; real_margin_full toglie anche le fatture passive. "
                  "Job ordinati dal margine più basso."),
    }


# ── fatturato ────────────────────────────────────────────────────────

_ISSUED = (InvoiceStatus.approved, InvoiceStatus.sent, InvoiceStatus.paid, InvoiceStatus.overdue)


@ai_capability("revenue_report", category="readonly")
def revenue_report(db: Session, data: dict, *, user=None) -> dict:
    """Fatturato emesso nel periodo (imponibile), incassato, da incassare,
    scaduto; raggruppato per cliente, mese o progetto."""
    today = now_utc().date()
    d_from = _d(data.get("date_from")) or date(today.year, 1, 1)
    d_to = _d(data.get("date_to")) or today
    group = data.get("group_by") or "client"
    if group not in ("client", "month", "project"):
        raise ValueError("group_by: client, month o project")
    q = (db.query(Invoice).options(joinedload(Invoice.client))
         .filter(Invoice.tenant_id == current_tenant_id(),
                 Invoice.status.in_(_ISSUED),
                 Invoice.issue_date >= d_from, Invoice.issue_date <= d_to))
    invs = q.all()
    if data.get("client"):
        invs, _ = _rank(invs, data["client"], lambda i: " ".join([
            i.client.name if i.client else "", getattr(i.client, "legal_name", "") or "",
            i.client_legal_name_snap or ""]))
    if data.get("project_id"):
        pid = int(data["project_id"])
        job_ids = {j.id for j in db.query(Job.id).filter(Job.project_id == pid)}
        invs = [i for i in invs if i.project_id == pid or i.job_id in job_ids]
    proj_of_job = {}
    if group == "project":
        jids = {i.job_id for i in invs if i.job_id}
        proj_of_job = {j.id: j.project_id for j in db.query(Job).filter(Job.id.in_(jids or {0}))}
    projects = {p.id: p for p in db.query(Project).filter(Project.tenant_id == current_tenant_id())} \
        if group == "project" else {}

    def key(i):
        if group == "month":
            return i.issue_date.strftime("%Y-%m")
        if group == "project":
            pid = i.project_id or proj_of_job.get(i.job_id)
            p = projects.get(pid)
            return f"{p.code} {p.title}" if p else "(senza progetto)"
        return i.client.name if i.client else (i.client_legal_name_snap or "(senza cliente)")

    buckets: dict = defaultdict(lambda: defaultdict(float))
    tot = defaultdict(float)
    for i in invs:
        sign = -1.0 if i.doc_type == "TD04" else 1.0
        net, gross = sign * (i.subtotal or 0), sign * (i.total or 0)
        paid = sign * (i.amount_paid or 0)
        due = gross - paid
        overdue = due if (i.status == InvoiceStatus.overdue or
                          (i.due_date and i.due_date < today and i.status != InvoiceStatus.paid)) else 0
        b = buckets[key(i)]
        for k, v in (("net", net), ("gross", gross), ("paid", paid), ("to_collect", due),
                     ("overdue", overdue), ("count", 1)):
            b[k] += v
            tot[k] += v
    rows = [{"group": k, "invoices": int(v["count"]), "revenue_net": _r(v["net"]),
             "revenue_gross": _r(v["gross"]), "paid": _r(v["paid"]),
             "to_collect": _r(v["to_collect"]), "overdue": _r(v["overdue"])}
            for k, v in buckets.items()]
    rows.sort(key=(lambda r: r["group"]) if group == "month" else (lambda r: -r["revenue_net"]))
    limit = _clamp(data.get("limit"), 30)
    return {
        "date_from": d_from.isoformat(), "date_to": d_to.isoformat(), "group_by": group,
        "totals": {"invoices": int(tot["count"]), "revenue_net": _r(tot["net"]),
                   "revenue_gross": _r(tot["gross"]), "paid": _r(tot["paid"]),
                   "to_collect": _r(tot["to_collect"]), "overdue": _r(tot["overdue"])},
        "rows": rows[:limit], "more_rows": max(0, len(rows) - limit),
        "notes": ("revenue_net = imponibile; fatture emesse (non bozze né annullate), "
                  "note di credito TD04 sottratte; importi in EUR."),
    }


# ── ferie e permessi ─────────────────────────────────────────────────

@ai_capability("leave_requests", category="readonly")
def leave_requests(db: Session, data: dict, *, user=None) -> dict:
    """Ferie, permessi, malattie: default richieste in attesa di approvazione;
    con status=all/approved/rejected e un periodo anche lo storico."""
    status = (data.get("status") or "pending").lower()
    q = (db.query(ResourceUnavailability).options(joinedload(ResourceUnavailability.resource))
         .join(Resource, Resource.id == ResourceUnavailability.resource_id)
         .filter(Resource.tenant_id == current_tenant_id()))
    if status != "all":
        try:
            q = q.filter(ResourceUnavailability.status == UnavailabilityStatus(status))
        except ValueError:
            raise ValueError("status: pending, approved, rejected o all")
    from app.models.models import UnavailabilityKind
    if data.get("kind"):
        try:
            q = q.filter(ResourceUnavailability.kind == UnavailabilityKind(data["kind"]))
        except ValueError:
            raise ValueError("kind: vacation, sick, permit_rol, recovery, other")
    else:   # le festività non sono richieste
        q = q.filter(ResourceUnavailability.kind != UnavailabilityKind.holiday)
    d_from, d_to = _d(data.get("date_from")), _d(data.get("date_to"))
    if d_from:
        q = q.filter(ResourceUnavailability.end_date >= d_from)
    if d_to:
        q = q.filter(ResourceUnavailability.start_date <= d_to)
    if data.get("resource_id"):
        q = q.filter(ResourceUnavailability.resource_id == int(data["resource_id"]))
    rows = q.order_by(ResourceUnavailability.start_date).all()
    if data.get("resource"):
        rows, _ = _rank(rows, data["resource"], lambda u: u.resource.name if u.resource else "")
    limit = _clamp(data.get("limit"), 40)
    out = []
    for u in rows[:limit]:
        days = (u.end_date - u.start_date).days + 1 if u.start_date and u.end_date else None
        out.append({
            "id": u.id, "resource_id": u.resource_id,
            "resource": u.resource.name if u.resource else None,
            "kind": _status(u.kind), "status": _status(u.status),
            "start_date": u.start_date, "end_date": u.end_date, "days": days,
            "hours": u.hours_duration if u.is_partial else None,
            "times": (f"{u.start_time:%H:%M}-{u.end_time:%H:%M}" if u.is_partial else None),
            "reason": u.reason, "rejection_reason": u.rejection_reason,
            "requested_at": u.created_at,
        })
    return {"status_filter": status, "total": len(rows), "requests": out,
            "notes": "Approvazione e rifiuto si fanno dalla pagina Ferie/Team (non dall'assistente)."}


# ── KDM ──────────────────────────────────────────────────────────────

@ai_capability("kdm_requests", category="readonly")
def kdm_requests(db: Session, data: dict, *, user=None) -> dict:
    """Richieste KDM/DKDM: default quelle ancora da chiudere (non consegnate
    né confermate), filtrabili per stato, titolo/sala/cliente, progetto."""
    from app.models.models import CinemaFacility, KdmRequest
    q = db.query(KdmRequest).filter(KdmRequest.tenant_id == current_tenant_id(),
                                    KdmRequest.deleted_at.is_(None))
    status = (data.get("status") or "open").lower()
    closed = ("delivered", "confirmed", "rejected", "expired")
    if status == "open":
        q = q.filter(~KdmRequest.status.in_(closed))
    elif status != "all":
        q = q.filter(KdmRequest.status == status)
    if data.get("project_id"):
        q = q.filter(KdmRequest.project_id == int(data["project_id"]))
    days = data.get("days")
    if days:
        q = q.filter(KdmRequest.requested_at >= now_utc() - timedelta(days=_clamp(days, 30, hi=730)))
    rows = q.order_by(KdmRequest.requested_at.desc()).all()
    fac = {f.id: f for f in db.query(CinemaFacility).filter(
        CinemaFacility.id.in_({r.target_facility_id for r in rows if r.target_facility_id} or {0}))}
    cli = {c.id: c.name for c in db.query(Client).filter(
        Client.id.in_({r.client_id for r in rows if r.client_id} or {0}))}
    proj = {p.id: f"{p.code} {p.title}" for p in db.query(Project).filter(
        Project.id.in_({r.project_id for r in rows if r.project_id} or {0}))}

    def hay(r):
        f = fac.get(r.target_facility_id)
        return " ".join([r.requested_title or "", f.name if f else "", (f.city or "") if f else "",
                         cli.get(r.client_id, ""), proj.get(r.project_id, ""), r.requested_by or ""])
    if data.get("query"):
        rows, _ = _rank(rows, data["query"], hay)
    limit = _clamp(data.get("limit"), 30)
    now = now_utc().replace(tzinfo=None)
    out = []
    for r in rows[:limit]:
        f = fac.get(r.target_facility_id)
        out.append({
            "id": r.id, "type": r.request_type, "status": r.status, "title": r.requested_title,
            "facility": (f"{f.name} ({f.city})" if f and f.city else (f.name if f else None)),
            "client": cli.get(r.client_id), "project": proj.get(r.project_id),
            "valid_from": r.valid_from, "valid_to": r.valid_to,
            "starts_within_48h": bool(r.valid_from and now <= r.valid_from <= now + timedelta(hours=48)),
            "delivery_method": r.delivery_method, "requested_by": r.requested_by,
            "requested_at": r.requested_at, "delivered_at": r.delivered_at,
        })
    return {"status_filter": status, "total": len(rows), "requests": out}


INSIGHT_TOOL_NAMES = ("project_economics", "revenue_report", "leave_requests", "kdm_requests")
