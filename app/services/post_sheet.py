"""Post Monitor v2, F2 — scheda lavorazione (v3.5.0-alpha.172.327).

Campi dell'intestazione del Google Sheet che il progetto non ha già
(tipo lavorazione, PO, accordo, PAWS, piano di post, note), persone di
riferimento per ruolo (risorsa Claqo o nome libero) e fatturazione per
fase-trigger: data prevista ricavata dalla lavagna, fattura proposta tra
quelle del progetto, conferma a mano.
"""
from datetime import date, datetime, timedelta
from typing import Optional
from urllib.parse import urlparse

from sqlalchemy.orm import Session

from app.services.clock import now_utc
from app.services import post_board as pb

TRI = ("yes", "no", "unknown")
ROLES = ("colorist", "mixer", "post_spv", "producer_v", "producer_a")
WORK_TYPES = ("POST V+A", "POST V", "POST A", "COLOR", "DCP", "DELIVERIES", "VFX", "ALTRO")
MAX_PEOPLE = 6
# Campi del progetto modificabili dalla scheda (solo con edit_projects).
PROJECT_FIELDS = ("project_type", "director", "dop")


def _clean(v: Optional[str], n: int) -> Optional[str]:
    v = (v or "").strip()
    return v[:n] or None


def _tri(v: Optional[str]) -> str:
    v = (v or "unknown").strip().lower()
    if v not in TRI:
        raise ValueError(f"Valore non valido: {v}")
    return v


def _url(v: Optional[str]) -> Optional[str]:
    v = (v or "").strip()
    if not v:
        return None
    u = urlparse(v)
    if u.scheme not in ("http", "https") or not u.netloc:
        raise ValueError("Il link del piano di post deve iniziare con http:// o https://")
    return v[:500]


def _project(db: Session, tid: int, project_id: int):
    from app.models import Project
    p = db.query(Project).filter(Project.id == project_id, Project.tenant_id == tid,
                                 Project.deleted_at.is_(None)).first()
    if not p:
        raise LookupError("Progetto non trovato")
    return p


def _sheet(db: Session, tid: int, project_id: int, create: bool = False):
    from app.models import PostProjectSheet
    s = db.query(PostProjectSheet).filter_by(tenant_id=tid, project_id=project_id).first()
    if not s and create:
        s = PostProjectSheet(tenant_id=tid, project_id=project_id, po_status="unknown", agreement_status="unknown",
                             paws_status="unknown", post_plan_status="unknown")
        db.add(s)
    return s


# ── Persone ──────────────────────────────────────────────────

def people_by_project(db: Session, tid: int, project_ids: list) -> dict:
    """{project_id: {role: [{resource_id, name, label}]}}"""
    from app.models import PostProjectPerson, Resource
    out: dict = {}
    if not project_ids:
        return out
    rows = (db.query(PostProjectPerson, Resource.name)
            .outerjoin(Resource, (Resource.id == PostProjectPerson.resource_id) & (Resource.tenant_id == tid))
            .filter(PostProjectPerson.tenant_id == tid, PostProjectPerson.project_id.in_(project_ids))
            .order_by(PostProjectPerson.project_id, PostProjectPerson.role, PostProjectPerson.sort_order,
                      PostProjectPerson.id).all())
    for pp, rname in rows:
        label = rname or pp.name
        if not label:
            continue
        out.setdefault(pp.project_id, {}).setdefault(pp.role, []).append(
            {"resource_id": pp.resource_id if rname else None, "name": None if rname else pp.name, "label": label})
    return out


def _set_people(db: Session, tid: int, project_id: int, people: dict) -> None:
    """people: {role: [{"resource_id": int|None, "name": str|None}]} — sostituisce i ruoli indicati."""
    from app.models import PostProjectPerson, Resource
    for role, items in people.items():
        if role not in ROLES:
            raise ValueError(f"Ruolo non valido: {role}")
        db.query(PostProjectPerson).filter_by(tenant_id=tid, project_id=project_id, role=role).delete()
        for i, it in enumerate((items or [])[:MAX_PEOPLE]):
            rid = it.get("resource_id")
            name = _clean(it.get("name"), 120)
            if rid:
                ok = db.query(Resource.id).filter(Resource.id == int(rid), Resource.tenant_id == tid).first()
                if not ok:
                    raise ValueError("Risorsa non trovata")
                name = None
            elif not name:
                continue
            db.add(PostProjectPerson(tenant_id=tid, project_id=project_id, role=role,
                                     resource_id=int(rid) if rid else None, name=name, sort_order=i))


def resources_for_picker(db: Session, tid: int) -> list:
    from app.models import Resource
    rows = (db.query(Resource).filter(Resource.tenant_id == tid, Resource.is_active.is_(True)).all())
    people = [r for r in rows if str(getattr(r.type, "value", r.type) or "").startswith("person")]
    people.sort(key=lambda r: (r.name or "").lower())
    return [{"id": r.id, "name": r.name, "role": r.role} for r in people]


# ── Riepilogo per la lavagna ─────────────────────────────────

def sheets_by_project(db: Session, tid: int, project_ids: list) -> dict:
    """Dati leggeri per scheda al passaggio del mouse e filtri (niente note economiche)."""
    from app.models import PostProjectSheet
    out: dict = {}
    if not project_ids:
        return out
    people = people_by_project(db, tid, project_ids)
    for s in db.query(PostProjectSheet).filter(PostProjectSheet.tenant_id == tid,
                                               PostProjectSheet.project_id.in_(project_ids)).all():
        out[s.project_id] = {"work_type": s.work_type, "po_status": s.po_status, "po_number": s.po_number,
                             "agreement_status": s.agreement_status, "post_plan_status": s.post_plan_status,
                             "paws_status": s.paws_status}
    for pid, roles in people.items():
        out.setdefault(pid, {})["people"] = {r: [x["label"] for x in v] for r, v in roles.items()}
    return out


def missing_fields(p, s, people: dict) -> list:
    """Cosa manca alla scheda ("Stato dati" del foglio)."""
    miss = []
    if not (s and s.work_type):
        miss.append("work_type")
    if not p.project_type:
        miss.append("project_type")
    if not s or s.po_status != "yes":
        miss.append("po")
    if not s or s.agreement_status != "yes":
        miss.append("agreement")
    if not s or s.post_plan_status != "yes":
        miss.append("post_plan")
    if not people.get("post_spv"):
        miss.append("post_spv")
    if not (people.get("producer_v") or people.get("producer_a")):
        miss.append("producer")
    return miss


# ── Fatturazione per fase-trigger ────────────────────────────

def _phase_weeks(db: Session, tid: int, p, cat) -> dict:
    """{fase: {"last": settimana ultima occorrenza, "forecast": bool}} su ±3 anni."""
    from app.models import PostBoardCell
    today = date.today()
    w_from, w_to = pb.monday(today - timedelta(days=3 * 365)), pb.monday(today + timedelta(days=3 * 365))
    auto = pb.auto_cells(db, tid, cat, [p.id], w_from, w_to, {p.id: p}).get(p.id, {})
    weeks = {w: toks for w, toks in auto.items()}
    for c in db.query(PostBoardCell).filter_by(tenant_id=tid, project_id=p.id).all():
        weeks[c.week_start] = cat.parse(c.text)       # la cella manuale vince
    out: dict = {}
    for w in sorted(weeks):
        for t in weeks[w]:
            ph = t.get("phase")
            if ph:
                out[ph] = {"last": w, "forecast": bool(t.get("forecast"))}
    return out


def _project_invoices(db: Session, tid: int, project_id: int) -> list:
    from app.models import Invoice, InvoiceStatus, Job, Quote
    job_ids = [j for (j,) in db.query(Job.id).filter(Job.tenant_id == tid, Job.project_id == project_id).all()]
    quote_ids = [q for (q,) in db.query(Quote.id).filter(Quote.tenant_id == tid, Quote.project_id == project_id).all()]
    if not job_ids and not quote_ids:
        return []
    from sqlalchemy import or_
    conds = []
    if job_ids:
        conds.append(Invoice.job_id.in_(job_ids))
    if quote_ids:
        conds.append(Invoice.quote_id.in_(quote_ids))
    return (db.query(Invoice).filter(Invoice.tenant_id == tid, or_(*conds),
                                     Invoice.status != InvoiceStatus.cancelled, Invoice.doc_type != "TD04")
            .order_by(Invoice.issue_date, Invoice.id).all())


def billing(db: Session, tid: int, p, s=None, cat=None) -> list:
    from app.models import PostBillingMark
    cat = cat or pb.Catalog(db, tid)
    triggers = [ph for ph in cat.phases if ph.billing]
    if not triggers:
        return []
    s = s if s is not None else _sheet(db, tid, p.id)
    marks = {m.phase_name: m for m in db.query(PostBillingMark).filter_by(tenant_id=tid, project_id=p.id).all()}
    weeks = _phase_weeks(db, tid, p, cat)
    invoices = _project_invoices(db, tid, p.id)
    inv_by_id = {i.id: i for i in invoices}
    used = {m.invoice_id for m in marks.values() if m.invoice_id}
    today_w = pb.monday(date.today())
    out = []
    for ph in triggers:
        expected, forecast = None, False
        if ph.name == "AGREEMENT" and s and s.agreement_signed_at:
            expected = s.agreement_signed_at
        elif ph.name in weeks:
            expected, forecast = weeks[ph.name]["last"], weeks[ph.name]["forecast"]
        m = marks.get(ph.name)
        row = {"phase": ph.name, "color": ph.color, "billing": ph.billing,
               "expected": expected.isoformat() if expected else None, "forecast": forecast,
               "invoiced_on": None, "invoice": None, "note": None, "suggestion": None}
        if m and (m.invoiced_on or m.invoice_id):
            inv = inv_by_id.get(m.invoice_id)
            row.update(invoiced_on=m.invoiced_on.isoformat() if m.invoiced_on else None, note=m.note,
                       invoice=_inv(inv) if inv else None)
            row["status"] = "invoiced"
        else:
            if m:
                row["note"] = m.note
            row["status"] = ("due" if expected and pb.monday(expected) <= today_w and not forecast
                             else "planned" if expected else "none")
            free = [i for i in invoices if i.id not in used]
            if free and expected:
                best = min(free, key=lambda i: abs((i.issue_date - expected).days))
                if abs((best.issue_date - expected).days) <= 60:
                    row["suggestion"] = _inv(best)
        out.append(row)
    return out


def _inv(i) -> dict:
    return {"id": i.id, "number": i.number, "issue_date": i.issue_date.isoformat() if i.issue_date else None,
            "total": float(i.total or 0)}


def set_billing(db: Session, tid: int, project_id: int, phase: str, *, invoiced_on: Optional[date],
                invoice_id: Optional[int], note: Optional[str], user=None):
    """invoiced_on/invoice_id entrambi vuoti e nessuna nota = torna a "da fatturare"."""
    from app.models import PostBillingMark
    p = _project(db, tid, project_id)
    cat = pb.Catalog(db, tid)
    if phase not in {ph.name for ph in cat.phases if ph.billing}:
        raise ValueError("Fase senza fatturazione")
    if invoice_id:
        inv = next((i for i in _project_invoices(db, tid, p.id) if i.id == invoice_id), None)
        if not inv:
            raise ValueError("Fattura non trovata tra quelle del progetto")
        other = db.query(PostBillingMark).filter(PostBillingMark.tenant_id == tid,
                                                 PostBillingMark.project_id == p.id,
                                                 PostBillingMark.invoice_id == invoice_id,
                                                 PostBillingMark.phase_name != phase).first()
        if other:
            raise ValueError(f"Fattura già collegata a {other.phase_name}")
        invoiced_on = invoiced_on or inv.issue_date
    note = _clean(note, 300)
    m = db.query(PostBillingMark).filter_by(tenant_id=tid, project_id=p.id, phase_name=phase).first()
    if not invoiced_on and not invoice_id and not note:
        if m:
            db.delete(m)
        return None
    if not m:
        m = PostBillingMark(tenant_id=tid, project_id=p.id, phase_name=phase)
        db.add(m)
    m.invoiced_on, m.invoice_id, m.note = invoiced_on, invoice_id, note
    m.updated_by_user_id = getattr(user, "id", None)
    return m


# ── Scheda completa ──────────────────────────────────────────

def get_sheet(db: Session, tid: int, project_id: int, *, show_money: bool, show_billing: bool) -> dict:
    p = _project(db, tid, project_id)
    s = _sheet(db, tid, p.id)
    people = people_by_project(db, tid, [p.id]).get(p.id, {})
    out = {
        "project_id": p.id, "code": p.code, "title": p.title,
        "project_type": p.project_type, "director": p.director, "dop": p.dop,
        "work_type": s.work_type if s else None,
        "po_status": s.po_status if s else "unknown", "po_number": s.po_number if s else None,
        "agreement_status": s.agreement_status if s else "unknown",
        "agreement_signed_at": s.agreement_signed_at.isoformat() if s and s.agreement_signed_at else None,
        "paws_status": s.paws_status if s else "unknown",
        "post_plan_status": s.post_plan_status if s else "unknown",
        "post_plan_url": s.post_plan_url if s else None,
        "notes": s.notes if s else None,
        "people": {r: people.get(r, []) for r in ROLES},
        "missing": missing_fields(p, s, people),
        "work_types": list(WORK_TYPES),
        "updated_at": s.updated_at.isoformat() if s and s.updated_at else None,
    }
    if show_money:
        out["economic_notes"] = s.economic_notes if s else None
    if show_billing:
        out["billing"] = billing(db, tid, p, s)
        out["invoices"] = [_inv(i) for i in _project_invoices(db, tid, p.id)]
    return out


def save_sheet(db: Session, tid: int, project_id: int, data: dict, *, user=None,
               can_edit_project: bool = False, can_edit_money: bool = False) -> None:
    """data: chiavi presenti = da aggiornare (le altre restano)."""
    p = _project(db, tid, project_id)
    s = _sheet(db, tid, p.id, create=True)
    if "work_type" in data:
        s.work_type = _clean(data["work_type"], 40)
    for k in ("po_status", "agreement_status", "paws_status", "post_plan_status"):
        if k in data:
            setattr(s, k, _tri(data[k]))
    if "po_number" in data:
        s.po_number = _clean(data["po_number"], 80)
    if "agreement_signed_at" in data:
        v = data["agreement_signed_at"]
        s.agreement_signed_at = date.fromisoformat(v[:10]) if v else None
    # Numero PO / data firma presenti e stato ancora "?" → "Sì" (un "No" esplicito resta).
    if s.po_number and s.po_status == "unknown":
        s.po_status = "yes"
    if s.agreement_signed_at and s.agreement_status == "unknown":
        s.agreement_status = "yes"
    if "post_plan_url" in data:
        s.post_plan_url = _url(data["post_plan_url"])
    if "notes" in data:
        s.notes = _clean(data["notes"], 4000)
    if "economic_notes" in data:
        if not can_edit_money:
            raise PermissionError("Note economiche: permesso mancante")
        s.economic_notes = _clean(data["economic_notes"], 4000)
    if any(k in data for k in PROJECT_FIELDS):
        if not can_edit_project:
            raise PermissionError("Modifica progetto: permesso mancante")
        if "project_type" in data:
            p.project_type = _clean(data["project_type"], 50)
        if "director" in data:
            p.director = _clean(data["director"], 255)
        if "dop" in data:
            p.dop = _clean(data["dop"], 255)
        p.updated_at = now_utc()
    if "people" in data:
        _set_people(db, tid, p.id, data["people"] or {})
    s.updated_by_user_id = getattr(user, "id", None)
    s.updated_at = now_utc()
