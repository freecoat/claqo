"""α.172.333 — Strumenti di ricerca dell'assistente (programma AI, fase 1).

Prima il system prompt conteneva a ogni messaggio ~38 mila caratteri di dati
(200 voci di listino, 60 risorse, 30 job con lavorazioni, 40 clienti, 40
progetti, 15 preventivi, trattative, pianificazione). Ora il modello li chiede
quando servono con questi strumenti di sola lettura: dati sempre freschi,
prompt stabile (cache e ragionamento validi tra i turni), costo più basso.

Ogni strumento:
- filtra per l'azienda della richiesta (`current_tenant_id()`);
- richiede il permesso di lettura della pagina equivalente
  (`ai_permissions.CAPABILITY_PERMISSIONS`);
- nasconde importi e prezzi a chi non può vederli (`ai_context.money_flags`).

Gli stessi strumenti sono esposti dal connettore MCP.
"""
from __future__ import annotations

import unicodedata
from datetime import timedelta
from typing import Any, Optional

from sqlalchemy.orm import Session, joinedload

from app.context import current_tenant_id
from app.models.models import (
    Acquisition, AcquisitionStage, Client, Job, JobStatus, PriceItem, Project,
    Quote, Resource,
)
from app.services.ai_capability_registry import ai_capability
from app.services.clock import now_utc

HIDDEN = "riservato"
_ACTIVE_JOB = (JobStatus.approved, JobStatus.active)


# ── utilità ──────────────────────────────────────────────────────────

def _norm(s: Any) -> str:
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode()
    return s.lower()


def _tokens(q: Optional[str]) -> list[str]:
    return [t for t in _norm(q).replace("/", " ").replace("-", " ").split() if len(t) > 1]


def _rank(rows, query: Optional[str], hay) -> tuple[list, bool]:
    """Filtra per parole: prima i risultati che contengono tutte le parole;
    se nessuno, quelli che ne contengono almeno una, ordinati per quante.
    Ritorna (righe, match_parziale)."""
    toks = _tokens(query)
    if not toks:
        return list(rows), False
    scored = []
    for r in rows:
        h = _norm(hay(r))
        n = sum(1 for t in toks if t in h)
        if n:
            scored.append((n, r))
    full = [r for n, r in scored if n == len(toks)]
    if full:
        return full, False
    scored.sort(key=lambda x: -x[0])
    return [r for _, r in scored], True


def _clamp(v, default: int, lo: int = 1, hi: int = 100) -> int:
    try:
        return max(lo, min(hi, int(v)))
    except (TypeError, ValueError):
        return default


def _flags(user) -> tuple[bool, bool]:
    from app.services.ai_context import money_flags
    return money_flags(user)


def _money(v, show: bool):
    if not show:
        return HIDDEN
    return round(float(v), 2) if v is not None else None


def _status(v) -> str:
    return getattr(v, "value", v) or ""


# ── listino ──────────────────────────────────────────────────────────

@ai_capability("search_pricelist", category="readonly")
def search_pricelist(db: Session, data: dict, *, user=None) -> dict:
    """Voci di listino attive che corrispondono alla ricerca."""
    _, show_prices = _flags(user)
    q = (db.query(PriceItem).options(joinedload(PriceItem.category), joinedload(PriceItem.department))
         .filter(PriceItem.tenant_id == current_tenant_id(), PriceItem.is_active == True))  # noqa: E712
    rows = q.order_by(PriceItem.id).all()
    cat = _norm(data.get("category"))
    if cat:
        rows = [r for r in rows if r.category and cat in _norm(r.category.name)]
    found, partial = _rank(rows, data.get("query"), lambda r: " ".join([
        r.name or "", r.description or "", " ".join(r.keywords or []),
        r.category.name if r.category else "", r.unit or ""]))
    limit = _clamp(data.get("limit"), 20, hi=60)
    return {
        "total_matches": len(found), "partial_match": partial,
        "items": [{
            "price_item_id": r.id, "name": r.name,
            "category": r.category.name if r.category else None,
            "department": r.department.name if r.department else None,
            "unit": r.unit, "deliverable": bool(r.is_deliverable),
            "price_list": _money(r.price_list, show_prices),
            "keywords": (r.keywords or [])[:6],
        } for r in found[:limit]],
    }


# ── clienti, progetti, preventivi ────────────────────────────────────

@ai_capability("search_clients", category="readonly")
def search_clients(db: Session, data: dict, *, user=None) -> dict:
    rows = (db.query(Client).filter(Client.tenant_id == current_tenant_id())
            .order_by(Client.name).all())
    found, partial = _rank(rows, data.get("query"),
                           lambda c: f"{c.name} {c.vat_number or ''} {c.city or ''}")
    limit = _clamp(data.get("limit"), 30)
    out = []
    for c in found[:limit]:
        projs = [p for p in c.projects if p.tenant_id == current_tenant_id()]
        out.append({"client_id": c.id, "name": c.name, "vat_number": c.vat_number,
                    "city": c.city, "projects": len(projs),
                    "project_codes": [p.code for p in projs][:8]})
    return {"total_matches": len(found), "partial_match": partial, "clients": out}


def _in_work(p: Project) -> bool:
    return _status(p.status) == "active" or any(j.status in _ACTIVE_JOB for j in p.jobs)


@ai_capability("search_projects", category="readonly")
def search_projects(db: Session, data: dict, *, user=None) -> dict:
    """status: "in_lavorazione" (stato attivo o job approvato/attivo),
    "tutti" (default) o uno stato del progetto (prospect, quoting, active,
    completed, archived)."""
    rows = (db.query(Project).options(joinedload(Project.client), joinedload(Project.jobs))
            .filter(Project.tenant_id == current_tenant_id())
            .order_by(Project.id.desc()).all())
    if data.get("client_id"):
        rows = [p for p in rows if p.client_id == data["client_id"]]
    st = _norm(data.get("status") or "tutti")
    if st in ("in_lavorazione", "in lavorazione", "attivi", "in_corso"):
        rows = [p for p in rows if _in_work(p)]
    elif st not in ("tutti", "all", ""):
        rows = [p for p in rows if _status(p.status) == st]
    found, partial = _rank(rows, data.get("query"), lambda p: " ".join([
        p.code or "", p.title or "", p.client.name if p.client else "", p.director or ""]))
    limit = _clamp(data.get("limit"), 30)
    return {
        "total_matches": len(found), "partial_match": partial,
        "projects": [{
            "project_id": p.id, "code": p.code, "title": p.title,
            "client": p.client.name if p.client else None, "status": _status(p.status),
            "in_lavorazione": _in_work(p), "type": p.project_type,
            "delivery_deadline": p.delivery_deadline,
            "jobs": [{"job_id": j.id, "code": j.code, "status": _status(j.status)} for j in p.jobs][:6],
        } for p in found[:limit]],
    }


@ai_capability("search_quotes", category="readonly")
def search_quotes(db: Session, data: dict, *, user=None) -> dict:
    show_money, _ = _flags(user)
    q = (db.query(Quote).options(joinedload(Quote.project))
         .filter(Quote.tenant_id == current_tenant_id()))
    if data.get("project_id"):
        q = q.filter(Quote.project_id == data["project_id"])
    rows = q.order_by(Quote.id.desc()).all()
    if data.get("status"):
        rows = [r for r in rows if _status(r.status) == _norm(data["status"])]
    found, partial = _rank(rows, data.get("query"), lambda r: " ".join([
        r.number or "", r.title or "", r.project.code if r.project else "",
        r.project.title if r.project else ""]))
    limit = _clamp(data.get("limit"), 20)
    from app.services.cost_line_sync import line_is_deliverable
    out = []
    for r in found[:limit]:
        n_cons = sum(1 for l in r.lines if line_is_deliverable(l))
        out.append({"quote_id": r.id, "number": r.number, "title": r.title,
                    "project": r.project.code if r.project else None,
                    "status": _status(r.status),
                    "consuntivo": bool(r.is_phantom), "phantom_status": r.phantom_status,
                    "lavorazioni": len(r.lines) - n_cons, "consegne": n_cons,
                    "total_after_discount": _money(r.total_after_discount, show_money)})
    return {"total_matches": len(found), "partial_match": partial, "quotes": out}


# ── risorse e job ────────────────────────────────────────────────────

@ai_capability("list_resources", category="readonly")
def list_resources(db: Session, data: dict, *, user=None) -> dict:
    """Persone, sale e macchine attive con ruolo, tipo e reparto. Il ruolo
    decide chi fa cosa (es. role "Color" = colorist; type "studio" = sala)."""
    rows = (db.query(Resource).options(joinedload(Resource.department))
            .filter(Resource.tenant_id == current_tenant_id(), Resource.is_active == True)  # noqa: E712
            .order_by(Resource.name).all())
    if data.get("type"):
        t = _norm(data["type"])
        rows = [r for r in rows if t in _norm(_status(r.type))]
    if data.get("role"):
        ro = _norm(data["role"])
        rows = [r for r in rows if ro in _norm(r.role)]
    if data.get("department"):
        d = _norm(data["department"])
        rows = [r for r in rows if r.department and d in _norm(r.department.name)]
    found, partial = _rank(rows, data.get("query"), lambda r: " ".join([
        r.name or "", r.role or "", _status(r.type), r.department.name if r.department else ""]))
    limit = _clamp(data.get("limit"), 60, hi=150)
    return {"total_matches": len(found), "partial_match": partial,
            "resources": [{"resource_id": r.id, "name": r.name, "role": r.role,
                           "type": _status(r.type),
                           "department": r.department.name if r.department else None}
                          for r in found[:limit]]}


@ai_capability("list_jobs", category="readonly")
def list_jobs(db: Session, data: dict, *, user=None) -> dict:
    """Job con le loro lavorazioni (job_cost_line_id), per collegare i booking.
    Default: solo job approvati o attivi."""
    q = (db.query(Job).options(joinedload(Job.project), joinedload(Job.quote), joinedload(Job.cost_lines))
         .filter(Job.tenant_id == current_tenant_id()))
    if data.get("job_id"):
        q = q.filter(Job.id == data["job_id"])
    if data.get("project_id"):
        q = q.filter(Job.project_id == data["project_id"])
    rows = q.order_by(Job.id.desc()).all()
    if not data.get("include_closed") and not data.get("job_id"):
        rows = [j for j in rows if j.status in _ACTIVE_JOB]
    found, partial = _rank(rows, data.get("query") or data.get("project_code"), lambda j: " ".join([
        j.code or "", j.title or "", j.project.code if j.project else "",
        j.project.title if j.project else "", j.quote.number if j.quote else ""]))
    limit = _clamp(data.get("limit"), 15, hi=40)
    out = []
    for j in found[:limit]:
        lines = []
        for cl in j.cost_lines[:40]:
            lines.append({"job_cost_line_id": cl.id,
                          "description": cl.description or (cl.price_item.name if cl.price_item else None),
                          "unit": cl.unit, "quantity_quoted": cl.quantity_quoted,
                          "billing_status": _status(getattr(cl, "billing_status", None))})
        out.append({"job_id": j.id, "code": j.code, "title": j.title, "status": _status(j.status),
                    "project_id": j.project_id, "project": j.project.code if j.project else None,
                    "quote": j.quote.number if j.quote else None,
                    "end_date": j.end_date, "lavorazioni": lines})
    return {"total_matches": len(found), "partial_match": partial, "jobs": out}


# ── pianificazione e trattative ──────────────────────────────────────

@ai_capability("planning_overview", category="readonly")
def planning_overview(db: Session, data: dict, *, user=None) -> dict:
    """Booking, conflitti, carico per risorsa, assenze/festività e job in
    scadenza per i prossimi N giorni (default 14), filtrabili."""
    from app.services.ai_context import _build_planning_context
    days = _clamp(data.get("days"), 14, hi=60)
    text = _build_planning_context(db, project_id=data.get("project_id"), job_id=data.get("job_id"),
                                   days=days, resource_id=data.get("resource_id"))
    return {"days": days, "from": now_utc().date().isoformat(),
            "to": (now_utc() + timedelta(days=days)).date().isoformat(),
            "overview": text or "Nessun booking, conflitto, assenza o scadenza nel periodo."}


@ai_capability("search_acquisitions", category="readonly")
def search_acquisitions(db: Session, data: dict, *, user=None) -> dict:
    """Trattative commerciali (CRM). Default: solo aperte."""
    show_money, _ = _flags(user)
    rows = (db.query(Acquisition).options(joinedload(Acquisition.client))
            .filter(Acquisition.tenant_id == current_tenant_id(), Acquisition.is_active == True)  # noqa: E712
            .order_by(Acquisition.id.desc()).all())
    if not data.get("include_closed"):
        rows = [a for a in rows if a.stage not in (AcquisitionStage.won, AcquisitionStage.lost)]
    found, partial = _rank(rows, data.get("query"), lambda a: " ".join([
        a.title or "", a.client.name if a.client else "", a.prospect_name or ""]))
    limit = _clamp(data.get("limit"), 20)
    return {"total_matches": len(found), "partial_match": partial,
            "acquisitions": [{"acquisition_id": a.id, "title": a.title,
                              "client": a.client.name if a.client else a.prospect_name,
                              "stage": _status(a.stage),
                              "estimated_value": _money(a.estimated_value, show_money),
                              "expected_close_date": a.expected_close_date,
                              "next_action": a.next_action, "next_action_date": a.next_action_date}
                             for a in found[:limit]]}


LOOKUP_TOOL_NAMES = ("search_pricelist", "search_clients", "search_projects", "search_quotes",
                     "list_resources", "list_jobs", "planning_overview", "search_acquisitions")
