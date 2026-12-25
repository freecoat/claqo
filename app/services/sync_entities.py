"""Integrazione PAWS fase C — scrittura `/v1/` (docs/INTEGRAZIONE_PAWS.md).

Registro delle entità sincronizzabili + upsert per UUID. Un record è
identificato dal suo `uuid` globale (generato da chi lo crea: con PAWS master,
da PAWS). I riferimenti tra entità viaggiano come `<nome>_uuid`.

Contratto di un upsert (PUT /v1/<entità>/<uuid>):
    {"external_id": "P-123", "version": "42", "data": {...campi...}}
- `data` = solo i campi da scrivere (assenti = invariati; null = svuota se
  il campo è opzionale).
- `version` (opzionale): versione del record nel sistema esterno. Intero
  crescente o timestamp ISO. Più vecchia di quella già applicata → 409;
  uguale → nessuna modifica (retry sicuri).
- PUT è idempotente per costruzione: stesso body → stesso risultato.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time
from enum import Enum
from typing import Any, Callable, Dict, Optional, Type

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import (
    Department, Resource, ResourceType, Client, Supplier, PriceCategory, PriceItem,
    Project, ProjectStatus, ExternalLink, Quote, QuoteLine, QuoteStatus,
    Job, JobStatus, JobCostLine, JobDeliverable, DeliverableStatus, QCSubstatus,
    User, UserRole, Role, WorkingHoursPolicy, Booking, BookingAssignment, BookingStatus,
    BookingKind, BookingState, BookingPriority, BookingExecutionStatus, Timesheet,
    TimePunch, PunchKind, ResourceUnavailability, UnavailabilityKind, UnavailabilityStatus,
    SupplierInvoice, SupplierInvoiceStatus,
)
from app.models.models import PriceLevel
from app.services.clock import now_utc

# Sistema esterno di riferimento (decisione CIO 21/11/2026: PAWS comanda).
EXTERNAL_SYSTEM = "paws"


class SyncError(Exception):
    """Errore di contratto → HTTP `status` con `detail` leggibile da PAWS."""

    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


# ── Tipi di campo ────────────────────────────────────────────

def _to_str(v):
    return None if v is None else str(v)


def _to_float(v):
    return None if v is None else float(v)


def _to_int(v):
    return None if v is None else int(v)


def _to_bool(v):
    if v is None or isinstance(v, bool):
        return v
    raise ValueError("atteso booleano")


def _to_date(v):
    return None if v is None else date.fromisoformat(str(v))


def _to_datetime(v):
    return None if v is None else datetime.fromisoformat(str(v))


def _to_time(v):
    return None if v is None else time.fromisoformat(str(v))


def _to_list(v):
    if v is None:
        return None
    if not isinstance(v, list):
        raise ValueError("attesa lista")
    return v


def _to_str_list(v):
    if v is None:
        return None
    if not isinstance(v, list):
        raise ValueError("attesa lista")
    return [str(x) for x in v]


def _to_dict(v):
    if v is None:
        return None
    if not isinstance(v, dict):
        raise ValueError("atteso oggetto")
    return v


def _to_enum(enum_cls: Type[Enum]):
    def conv(v):
        return None if v is None else enum_cls(v)
    conv.enum_cls = enum_cls
    return conv


# Tipo Python esposto nello schema OpenAPI per ciascun convertitore
PY_TYPES = {_to_str: str, _to_float: float, _to_int: int, _to_bool: bool, _to_dict: dict,
            _to_date: date, _to_datetime: datetime, _to_time: time,
            _to_str_list: list, _to_list: list}


@dataclass
class Ref:
    """Riferimento a un'altra entità: campo API `<name>_uuid` → colonna FK."""
    model: Any
    column: str
    required: bool = False


@dataclass
class EntitySpec:
    name: str                      # segmento URL, = nome tabella Claqo
    model: Any
    permission: str                # permesso RBAC richiesto per scrivere
    fields: Dict[str, Callable]    # campo API = colonna modello → convertitore
    required: tuple = ()           # obbligatori alla creazione (campi o ref)
    refs: Dict[str, Ref] = field(default_factory=dict)  # "client_uuid" → Ref
    delete_mode: Optional[str] = None  # "is_active" | "deleted_at" | "custom" | None
    after_write: Optional[Callable] = None  # (db, obj, changed): regole di dominio dopo i set
    create_permission: Optional[str] = None
    read_permission: Optional[str] = None  # GET; None = stesso di `permission`
    # Campo API → colonna, quando il nome della colonna sarebbe ambiguo nel
    # contratto (es. Quote.version = revisione, ≠ `version` di sync).
    aliases: Dict[str, str] = field(default_factory=dict)
    # delete_mode="custom": (db, obj, user) → dict extra; solleva SyncError
    delete_fn: Optional[Callable] = None
    # Entità senza tenant_id propria: (modello padre, colonna FK verso il padre)
    tenant_parent: Optional[tuple] = None
    # (db, obj): ripristino dal cestino quando PAWS rimanda un record cancellato
    restore_fn: Optional[Callable] = None
    # "in" = master PAWS, PAWS scrive (PUT/DELETE); "out" = master Claqo, via
    # /v1 solo lettura (GET + registro modifiche). Vedi §3 della specifica.
    direction: str = "in"
    # Campi calcolati/gestiti da Claqo: esposti in lettura (GET, eventi) ma
    # mai scrivibili via /v1 (es. ore svolte e maturato delle righe di costo).
    readonly_fields: Dict[str, Callable] = field(default_factory=dict)
    # Riferimenti decisi in Claqo su un'entità di PAWS (es. fattura passiva →
    # job/riga di costo = hard cost): esposti in lettura ed eventi, non scrivibili.
    readonly_refs: Dict[str, Ref] = field(default_factory=dict)
    # Registro modifiche (fase F): l'entità genera eventi per PAWS. Default:
    # le entità master Claqo; più quelle "in" con una parte gestita da Claqo.
    emit_events: Optional[bool] = None

    def column(self, api_name: str) -> str:
        return self.aliases.get(api_name, api_name)

    @property
    def emits(self) -> bool:
        return self.direction == "out" if self.emit_events is None else self.emit_events

    def read_fields(self) -> Dict[str, Callable]:
        return {**self.fields, **self.readonly_fields}

    def read_refs(self) -> Dict[str, "Ref"]:
        return {**self.refs, **self.readonly_refs}


def _price_item_rules(db: Session, obj: PriceItem, changed: set) -> None:
    """Stesse regole del router listino: unit_nature segue l'unità; le unità
    a tempo non sono mai consegne (α.172.302)."""
    from app.models import DeliverableUnitNature
    from app.services.cost_line_sync import unit_nature_for, is_time_based_unit
    if "unit" in changed or obj.unit_nature is None:
        obj.unit_nature = DeliverableUnitNature(unit_nature_for(obj.unit))
    if obj.is_deliverable and is_time_based_unit(obj.unit):
        obj.is_deliverable = False



# ── Preventivi (blocco 2) ────────────────────────────────────
# Decisioni 21/11/2026: totali e numero arrivano da PAWS (listino PAWS diverso,
# nessun ricalcolo); job sincronizzati a parte, nessuna conversione automatica.

def refresh_quote_split(db: Session, quote: Quote) -> None:
    """Ricalcola SOLO lo split lordo lavorazioni/consegne usato dal cost
    report (stessa formula di quotes._recalc_quote). I totali di PAWS
    (subtotal*, total_*) e i `total` di riga NON vengono toccati."""
    from app.routers.quotes import _line_is_dlv
    jcl = dlv = 0.0
    lines = db.query(QuoteLine).filter(QuoteLine.quote_id == quote.id).all()
    for l in lines:
        if l.is_optional:
            continue
        gross = (l.quantity or 0.0) * (l.unit_price or 0.0) * (1 + (l.allowance or 0.0))
        if _line_is_dlv(l):
            dlv += gross
        else:
            jcl += gross
    quote.subtotal_gross_jcl = round(jcl, 2)
    quote.subtotal_gross_deliverable = round(dlv, 2)


def _quote_rules(db: Session, obj: Quote, changed: set) -> None:
    # client_id è denormalizzato dal progetto: segue sempre il progetto.
    project = db.get(Project, obj.project_id) if obj.project_id else None
    if project is not None:
        obj.client_id = project.client_id
    if obj.id is not None:
        refresh_quote_split(db, obj)


def _quote_line_rules(db: Session, obj: QuoteLine, changed: set) -> None:
    from sqlalchemy import inspect as sa_inspect
    from app.services.cost_line_sync import is_time_based_unit
    if obj.price_level is None:
        obj.price_level = PriceLevel.custom  # prezzo deciso da PAWS
    # α.172.302: unità a tempo = sempre lavorazione
    if obj.is_deliverable and is_time_based_unit(obj.unit):
        obj.is_deliverable = False
    # Preventivo precedente se la riga è stata spostata: va letto PRIMA del
    # flush, che azzera la history dell'attributo.
    touched = set(sa_inspect(obj).attrs.quote_id.history.deleted or ())
    db.flush()
    touched.add(obj.quote_id)
    for qid in touched:
        q = db.get(Quote, qid) if qid else None
        if q is not None:
            refresh_quote_split(db, q)
    # Riga consegna arrivata dopo la commessa: Claqo crea i suoi deliverable
    job = db.query(Job).filter(Job.quote_id == obj.quote_id).first() if obj.quote_id else None
    if job is not None:
        ensure_job_deliverables(db, job)


def _delete_quote(db: Session, obj: Quote, user) -> dict:
    """Stessa cancellazione di Claqo: cestino + numero liberato; bloccata se
    il job collegato ha prenotazioni attive."""
    from app.services.soft_delete import soft_delete_quote, DeleteBlocked
    if obj.deleted_at is not None:
        return {"already_deleted": True}
    try:
        soft_delete_quote(db, obj, user=user, force=False)
    except DeleteBlocked as e:
        raise SyncError(409, f"Preventivo con prenotazioni attive sul job collegato: {e}")
    return {"already_deleted": False}


# ── Job, righe di costo, deliverable (blocco 3) ──────────────
# Mappa PAWS (analisi 21/11/2026): progetto + commessa → Job (code = codice
# commessa); task con ore → JobCostLine; task a pezzo/forfait → JobDeliverable
# o riga a corpo. PAWS manda solo il quotato/descrittivo: ore svolte, maturato
# e stati operativi dei deliverable (QC, consegna, asset) restano di Claqo.

def _referencing_counts(db: Session, table: str, row_id: int, skip=("external_links",)) -> dict:
    """Righe che puntano a `table.id` via FK, per tabella (scoperte dai metadati)."""
    from sqlalchemy import func, select
    from app.database import Base
    out = {}
    for t in Base.metadata.sorted_tables:
        if t.name in skip:
            continue
        for fk in t.foreign_keys:
            if fk.column.table.name == table and fk.column.name == "id":
                n = db.execute(select(func.count()).select_from(t)
                               .where(fk.parent == row_id)).scalar()
                if n:
                    out[f"{t.name}.{fk.parent.name}"] = n
    return out


def ensure_job_deliverables(db: Session, job) -> int:
    """Deliverable creati da Claqo dalle righe consegna del preventivo PAWS
    collegato al job (decisione 21/11/2026). Idempotente: una riga che ha già
    deliverable su questo job (anche cestinati) non viene rigenerata. Ritorna
    quante righe di deliverable crea."""
    from app.routers.quotes import _spawn_line_deliverables
    from app.services.cost_line_sync import line_is_deliverable
    if not job.quote_id:
        return 0
    created = 0
    lines = db.query(QuoteLine).filter(QuoteLine.quote_id == job.quote_id).all()
    for line in lines:
        if not line_is_deliverable(line):
            continue
        exists = db.query(JobDeliverable).execution_options(include_deleted=True).filter(
            JobDeliverable.job_id == job.id, JobDeliverable.quote_line_id == line.id).first()
        if exists is None:
            created += _spawn_line_deliverables(db, job, line, job.tenant_id)
    return created


def _job_rules(db: Session, obj, changed: set) -> None:
    project = db.get(Project, obj.project_id) if obj.project_id else None
    if project is not None:
        obj.client_id = project.client_id
    db.flush()  # serve job.id per i deliverable
    ensure_job_deliverables(db, obj)


def _delete_job(db: Session, obj, user) -> dict:
    """Job senza cestino: la cancellazione da PAWS lo annulla (status
    cancelled), conservando ore, costi e fatturazione già registrati."""
    from app.models import JobStatus
    already = obj.status == JobStatus.cancelled
    obj.status = JobStatus.cancelled
    return {"already_deleted": already}


def _job_cost_line_rules(db: Session, obj, changed: set) -> None:
    from app.services.cost_line_sync import is_lump_sum_unit
    if "is_lump_sum" not in changed and ({"unit"} & changed or obj.is_lump_sum is None):
        obj.is_lump_sum = is_lump_sum_unit(obj.unit)
    if obj.total_expected in (None, 0) and obj.total_quoted:
        obj.total_expected = obj.total_quoted
    # Il maturato dipende dal quotato: lo ricalcola il cost report (lazy)
    if changed & {"quantity_quoted", "unit", "unit_price", "total_quoted", "is_lump_sum", "job_uuid"}:
        obj.accrued_stale = True


def _delete_job_cost_line(db: Session, obj, user) -> dict:
    """Definitiva solo se nulla la usa (prenotazioni, ore, costi, fatture,
    deliverable): altrimenti 409, per non perdere dati di Claqo."""
    used = _referencing_counts(db, "job_cost_lines", obj.id)
    if used:
        raise SyncError(409, f"Riga di costo usata da altri record, impossibile cancellarla: {used}")
    from app.models import JCLBillingStatus
    if obj.billing_status not in (None, JCLBillingStatus.not_billed):
        raise SyncError(409, "Riga di costo già (in) fatturazione, impossibile cancellarla")
    db.query(ExternalLink).filter(ExternalLink.system == EXTERNAL_SYSTEM,
                                  ExternalLink.entity_type == "job_cost_lines",
                                  ExternalLink.local_id == obj.id).delete()
    db.delete(obj)
    return {"already_deleted": False}


# ── Fatture passive e hard cost ──────────────────────────────
# Decisione 21/11/2026: la fattura passiva (dati, importi, pagamenti) è di
# PAWS; il collegamento a progetto/job/riga di costo/risorsa (= hard cost) lo
# decide Claqo e torna a PAWS. total_cost_external delle righe di costo è la
# somma delle fatture collegate: va ricalcolato quando cambia un importo.

def _mark_supplier_invoice_jcl_stale(db: Session, si) -> None:
    """Segna da ricalcolare (lazy, cost report) le righe di costo che la
    fattura può toccare. Più largo del necessario è innocuo."""
    q = db.query(JobCostLine)
    if si.job_cost_line_id:
        q = q.filter(JobCostLine.id == si.job_cost_line_id)
    elif si.job_id:
        q = q.filter(JobCostLine.job_id == si.job_id)
    elif si.project_id:
        q = q.filter(JobCostLine.job_id.in_(
            db.query(Job.id).filter(Job.project_id == si.project_id)))
    else:
        return
    for jcl in q.all():
        jcl.accrued_stale = True


def _supplier_invoice_rules(db: Session, obj, changed: set) -> None:
    if changed & {"amount_net", "amount_total", "payment_status", "deleted_at"}:
        _mark_supplier_invoice_jcl_stale(db, obj)


def _delete_supplier_invoice(db: Session, obj, user) -> dict:
    if obj.deleted_at is not None:
        return {"already_deleted": True}
    obj.deleted_at = now_utc()
    _mark_supplier_invoice_jcl_stale(db, obj)
    return {"already_deleted": False}


def _restore_deleted_at(db: Session, obj) -> None:
    obj.deleted_at = None


def _restore_quote(db: Session, obj: Quote) -> None:
    from app.services.soft_delete import restore_quote
    restore_quote(db, obj)


def _delete_quote_line(db: Session, obj: QuoteLine, user) -> dict:
    """Cancellazione definitiva (le righe non hanno cestino). Bloccata se la
    riga è collegata a righe di costo, deliverable o sotto-righe: vanno
    sincronizzati/scollegati prima."""
    from app.models import JobCostLine, JobDeliverable
    refs = {
        "job_cost_lines": db.query(JobCostLine).filter(JobCostLine.quote_line_id == obj.id).count(),
        "job_deliverables": db.query(JobDeliverable).execution_options(include_deleted=True)
            .filter(JobDeliverable.quote_line_id == obj.id).count(),
        "quote_lines (figlie)": db.query(QuoteLine).filter(QuoteLine.parent_line_id == obj.id).count(),
    }
    used = {k: v for k, v in refs.items() if v}
    if used:
        raise SyncError(409, f"Riga collegata ad altri record, impossibile cancellarla: {used}")
    quote = db.get(Quote, obj.quote_id)
    db.query(ExternalLink).filter(ExternalLink.system == EXTERNAL_SYSTEM,
                                  ExternalLink.entity_type == "quote_lines",
                                  ExternalLink.local_id == obj.id).delete()
    db.delete(obj)
    db.flush()
    if quote is not None:
        refresh_quote_split(db, quote)
    return {"already_deleted": False}


ENTITIES: Dict[str, EntitySpec] = {s.name: s for s in (
    EntitySpec(
        name="departments", model=Department, permission="manage_departments",
        fields={"code": _to_str, "name": _to_str, "description": _to_str,
                "color": _to_str, "sort_order": _to_int, "annual_budget": _to_float,
                "shipping_address": _to_str, "shipping_contact": _to_str,
                "is_active": _to_bool},
        required=("code", "name"), delete_mode="is_active",
    ),
    EntitySpec(
        name="suppliers", model=Supplier, permission="edit_invoices", read_permission="view_invoices",
        fields={"name": _to_str, "vat_number": _to_str, "tax_code": _to_str,
                "contact_email": _to_str, "contact_phone": _to_str, "address": _to_str,
                "iban": _to_str, "default_payment_terms_days": _to_int, "notes": _to_str,
                "is_active": _to_bool},
        required=("name",), delete_mode="deleted_at",
    ),
    EntitySpec(
        # Master Claqo (gestione risorse): PAWS legge, non scrive
        name="resources", model=Resource, permission="edit_resources", read_permission="view_resources",
        direction="out",
        fields={"name": _to_str, "type": _to_enum(ResourceType), "role": _to_str,
                "description": _to_str, "daily_rate": _to_float, "hourly_rate": _to_float,
                "freelance_hourly_cost": _to_float, "studio_hourly_cost": _to_float,
                "email": _to_str, "phone": _to_str, "internal_phone": _to_str,
                "color": _to_str, "location_tag": _to_str, "is_active": _to_bool},
        refs={"department_uuid": Ref(Department, "department_id"),
              "supplier_uuid": Ref(Supplier, "supplier_id"),
              # Persona ↔ utente (personale) e orario di lavoro applicato
              "user_uuid": Ref(User, "user_id"),
              "working_hours_policy_uuid": Ref(WorkingHoursPolicy, "working_hours_policy_id")},
        delete_mode="is_active",
    ),
    EntitySpec(
        name="clients", model=Client, permission="edit_clients", read_permission="view_clients",
        fields={"name": _to_str, "legal_form": _to_str, "contact_name": _to_str,
                "contact_role": _to_str, "contact_email": _to_str, "contact_phone": _to_str,
                "admin_email": _to_str, "vat_number": _to_str, "tax_code": _to_str,
                "sdi_code": _to_str, "pec": _to_str, "address": _to_str, "city": _to_str,
                "country": _to_str, "zip_code": _to_str, "province": _to_str,
                "website": _to_str, "industry": _to_str, "notes": _to_str},
        required=("name",), delete_mode=None,  # Client non ha soft delete
    ),
    EntitySpec(
        name="price_categories", model=PriceCategory, permission="edit_pricelist",
        read_permission="view_pricelist",
        fields={"name": _to_str, "description": _to_str, "sort_order": _to_int,
                "is_active": _to_bool},
        required=("name",), delete_mode="is_active",
    ),
    EntitySpec(
        name="price_items", model=PriceItem, permission="edit_pricelist",
        read_permission="view_pricelist",
        fields={"name": _to_str, "description": _to_str, "unit_pre": _to_str,
                "unit": _to_str, "price_list": _to_float, "price_average": _to_float,
                "price_low": _to_float, "hardcosts": _to_float, "keywords": _to_str_list,
                "cross_dept": _to_bool, "is_deliverable": _to_bool, "is_active": _to_bool},
        refs={"category_uuid": Ref(PriceCategory, "category_id", required=True),
              "department_uuid": Ref(Department, "department_id")},
        required=("name", "unit", "category_uuid"), delete_mode="is_active",
        after_write=_price_item_rules,
    ),
    EntitySpec(
        name="projects", model=Project, permission="edit_projects", read_permission="view_projects",
        create_permission="create_projects",
        fields={"code": _to_str, "title": _to_str, "project_type": _to_str,
                "episodes_count": _to_int, "length_minutes": _to_float, "fps": _to_str,
                "shooting_format": _to_str, "delivery_format": _to_str,
                "director": _to_str, "producer": _to_str, "dop": _to_str,
                "shoot_start": _to_date, "shoot_end": _to_date, "post_start": _to_date,
                "delivery_deadline": _to_date, "status": _to_enum(ProjectStatus),
                "description": _to_str, "notes": _to_str,
                "billing_frequency": _to_str, "billing_terms_days": _to_int},
        refs={"client_uuid": Ref(Client, "client_id", required=True)},
        required=("code", "title", "client_uuid"), delete_mode="deleted_at",
    ),
    EntitySpec(
        name="quotes", model=Quote, permission="edit_quotes", read_permission="view_quotes",
        fields={"number": _to_str, "revision": _to_int, "title": _to_str,
                "status": _to_enum(QuoteStatus), "issue_date": _to_date,
                "valid_until": _to_date, "production_material": _to_str,
                "length_minutes": _to_float, "fps": _to_str, "delivery_format": _to_str,
                "shooting_days": _to_int, "shooting_format": _to_str,
                "package_discount": _to_float, "category_discounts": _to_dict,
                "vat_rate": _to_float, "notes": _to_str, "payment_terms": _to_str,
                "billing_frequency": _to_str, "billing_terms_days": _to_int,
                "currency": _to_str, "fx_rate_to_base": _to_float,
                "win_probability_pct": _to_float, "expected_close_date": _to_date,
                # Totali calcolati da PAWS, salvati così come arrivano
                "subtotal_gross": _to_float, "subtotal": _to_float,
                "total_after_discount": _to_float, "total_with_vat": _to_float},
        aliases={"revision": "version"},
        refs={"project_uuid": Ref(Project, "project_id", required=True),
              "parent_quote_uuid": Ref(Quote, "parent_quote_id"),
              "superseded_by_uuid": Ref(Quote, "superseded_by_id")},
        required=("number", "title", "issue_date", "project_uuid",
                  "total_after_discount", "total_with_vat"),
        delete_mode="custom", delete_fn=_delete_quote, restore_fn=_restore_quote,
        after_write=_quote_rules,
    ),
    EntitySpec(
        name="quote_lines", model=QuoteLine, permission="edit_quotes",
        read_permission="view_quotes", tenant_parent=(Quote, "quote_id"),
        fields={"section": _to_str, "section_label": _to_str, "position": _to_str,
                "description": _to_str, "detail": _to_str, "quantity": _to_float,
                "unit": _to_str, "unit_price": _to_float, "allowance": _to_float,
                "line_discount_pct": _to_float, "total": _to_float, "hardcosts": _to_float,
                "sort_order": _to_int, "category_override": _to_str,
                "is_optional": _to_bool, "is_deliverable": _to_bool},
        refs={"quote_uuid": Ref(Quote, "quote_id", required=True),
              # Facoltativo: il listino PAWS è diverso da quello di Claqo
              "price_item_uuid": Ref(PriceItem, "price_item_id"),
              "parent_line_uuid": Ref(QuoteLine, "parent_line_id")},
        required=("description", "quantity", "unit", "unit_price", "total", "quote_uuid"),
        delete_mode="custom", delete_fn=_delete_quote_line, after_write=_quote_line_rules,
    ),
    EntitySpec(
        # Commessa PAWS: code = codice commessa; un job per progetto/commessa
        name="jobs", model=Job, permission="edit_cost_lines", read_permission="view_cost_report",
        fields={"code": _to_str, "title": _to_str, "description": _to_str,
                "status": _to_enum(JobStatus), "start_date": _to_date,
                "end_date": _to_date, "budget_quoted": _to_float},
        refs={"project_uuid": Ref(Project, "project_id", required=True),
              # Facoltativo e unico: al più un job per preventivo
              "quote_uuid": Ref(Quote, "quote_id")},
        required=("code", "title", "project_uuid"),
        delete_mode="custom", delete_fn=_delete_job, after_write=_job_rules,
    ),
    EntitySpec(
        # Task PAWS con ore (o forfait non consegna → is_lump_sum)
        name="job_cost_lines", model=JobCostLine, permission="edit_cost_lines",
        read_permission="view_cost_report",
        fields={"description": _to_str, "quantity_quoted": _to_float, "unit": _to_str,
                "unit_price": _to_float, "total_quoted": _to_float,
                "total_expected": _to_float, "is_lump_sum": _to_bool,
                "is_billable": _to_bool, "work_date": _to_date, "notes": _to_str},
        refs={"job_uuid": Ref(Job, "job_id", required=True),
              "quote_line_uuid": Ref(QuoteLine, "quote_line_id"),
              "price_item_uuid": Ref(PriceItem, "price_item_id")},
        required=("description", "quantity_quoted", "unit", "job_uuid"),
        delete_mode="custom", delete_fn=_delete_job_cost_line, after_write=_job_cost_line_rules,
        # Consuntivo calcolato da Claqo (prenotazioni, costi): solo lettura, → PAWS
        readonly_fields={"quantity_actual": _to_float, "total_accrued": _to_float,
                         "opening_quantity": _to_float, "opening_date": _to_date, "overrun_unit_price": _to_float,
                         "total_cost_accrued": _to_float, "total_cost_external": _to_float},
        emit_events=True,
    ),
    EntitySpec(
        # Master Claqo: creati da Claqo dalle righe consegna dei preventivi PAWS
        # (ensure_job_deliverables). PAWS legge stato lavorazioni e consegne.
        name="job_deliverables", model=JobDeliverable, permission="edit_deliverables",
        read_permission="view_deliverables", direction="out",
        fields={"name": _to_str, "unit": _to_str, "unit_price": _to_float,
                "quantity_planned": _to_float, "quantity_delivered": _to_float,
                "total_quoted": _to_float, "estimated_hours": _to_float,
                "target_delivery_date": _to_date, "delivered_date": _to_date,
                "accepted_date": _to_date, "status": _to_enum(DeliverableStatus),
                "qc_substatus": _to_enum(QCSubstatus),
                "section_label": _to_str, "file_naming": _to_str, "notes": _to_str},
        refs={"job_uuid": Ref(Job, "job_id", required=True),
              "quote_line_uuid": Ref(QuoteLine, "quote_line_id"),
              "price_item_uuid": Ref(PriceItem, "price_item_id"),
              "job_cost_line_uuid": Ref(JobCostLine, "job_cost_line_id")},
        delete_mode="deleted_at",
    ),
    EntitySpec(
        # Fattura passiva: dati da PAWS (Account Payable); collegamento
        # hard cost (progetto/job/riga di costo/risorsa) deciso in Claqo → PAWS.
        name="supplier_invoices", model=SupplierInvoice, permission="edit_invoices",
        read_permission="view_invoices",
        fields={"number": _to_str, "issue_date": _to_date, "due_date": _to_date,
                "payment_date": _to_date, "amount_net": _to_float, "vat_rate": _to_float,
                "amount_vat": _to_float, "amount_total": _to_float, "currency": _to_str,
                "payment_status": _to_enum(SupplierInvoiceStatus), "amount_paid": _to_float,
                "notes": _to_str},
        refs={"supplier_uuid": Ref(Supplier, "supplier_id", required=True)},
        readonly_refs={"project_uuid": Ref(Project, "project_id"),
                       "job_uuid": Ref(Job, "job_id"),
                       "job_cost_line_uuid": Ref(JobCostLine, "job_cost_line_id"),
                       "resource_uuid": Ref(Resource, "resource_id")},
        required=("number", "issue_date", "supplier_uuid", "amount_net", "amount_total"),
        delete_mode="custom", delete_fn=_delete_supplier_invoice, restore_fn=_restore_deleted_at,
        after_write=_supplier_invoice_rules, emit_events=True,
    ),
    # ── Fase F: master Claqo → PAWS (solo lettura + registro modifiche) ──
    EntitySpec(
        # Personale e accessi applicativi. MAI credenziali (password, MFA):
        # PAWS usa il login Google, basta identità + stato + ruolo.
        name="users", model=User, permission="manage_users", direction="out",
        fields={"email": _to_str, "full_name": _to_str, "is_active": _to_bool,
                "role": _to_enum(UserRole)},
        refs={"role_uuid": Ref(Role, "role_id")},
    ),
    EntitySpec(
        name="roles", model=Role, permission="manage_roles", direction="out",
        fields={"code": _to_str, "name": _to_str, "description": _to_str,
                "permissions": _to_list, "is_system": _to_bool, "is_active": _to_bool},
    ),
    EntitySpec(
        name="working_hours_policies", model=WorkingHoursPolicy,
        permission="view_settings_global", direction="out",
        fields={"name": _to_str, "is_default": _to_bool, "morning_start": _to_time,
                "morning_end": _to_time, "afternoon_start": _to_time, "afternoon_end": _to_time,
                "working_days": _to_int, "holidays_country": _to_str,
                "daily_hours_threshold": _to_float, "weekly_hours_threshold": _to_float,
                "ccnl_label": _to_str, "annual_leave_days_default": _to_float,
                "monthly_rol_hours_accrual": _to_float, "monthly_permit_hours_accrual": _to_float},
    ),
    EntitySpec(
        # Prenotazioni = timeline PAWS (giorni pianificati)
        name="bookings", model=Booking, permission="view_planning", direction="out",
        fields={"start_datetime": _to_datetime, "end_datetime": _to_datetime,
                "status": _to_enum(BookingStatus), "kind": _to_enum(BookingKind),
                "state": _to_enum(BookingState), "priority": _to_enum(BookingPriority),
                "execution_status": _to_enum(BookingExecutionStatus),
                "not_done_reason": _to_str, "notes": _to_str, "count_in_costs": _to_bool},
        refs={"job_uuid": Ref(Job, "job_id"),
              "job_cost_line_uuid": Ref(JobCostLine, "job_cost_line_id"),
              "job_deliverable_uuid": Ref(JobDeliverable, "job_deliverable_id")},
    ),
    EntitySpec(
        name="booking_assignments", model=BookingAssignment, permission="view_planning",
        direction="out", tenant_parent=(Booking, "booking_id"),
        fields={"start_datetime": _to_datetime, "end_datetime": _to_datetime,
                "response_status": _to_str},
        refs={"booking_uuid": Ref(Booking, "booking_id", required=True),
              "resource_uuid": Ref(Resource, "resource_id", required=True)},
    ),
    EntitySpec(
        # Ore lavorate sul progetto. Tariffa oraria esclusa (dato di costo personale).
        name="timesheets", model=Timesheet, permission="view_cost_report", direction="out",
        tenant_parent=(Job, "job_id"),
        fields={"work_date": _to_date, "hours": _to_float, "description": _to_str,
                "is_billable": _to_bool},
        refs={"user_uuid": Ref(User, "user_id", required=True),
              "job_uuid": Ref(Job, "job_id", required=True),
              "job_cost_line_uuid": Ref(JobCostLine, "cost_line_id")},
    ),
    EntitySpec(
        # Timbrature (presenze)
        name="time_punches", model=TimePunch, permission="view_punches_all", direction="out",
        fields={"start_datetime": _to_datetime, "end_datetime": _to_datetime,
                "kind": _to_enum(PunchKind), "break_minutes": _to_int, "notes": _to_str},
        refs={"resource_uuid": Ref(Resource, "resource_id", required=True),
              "job_uuid": Ref(Job, "job_id"),
              "job_cost_line_uuid": Ref(JobCostLine, "job_cost_line_id")},
    ),
    EntitySpec(
        # Ferie, permessi, malattie
        name="resource_unavailabilities", model=ResourceUnavailability,
        permission="approve_unavailability", direction="out",
        tenant_parent=(Resource, "resource_id"),
        fields={"start_date": _to_date, "end_date": _to_date, "start_time": _to_time,
                "end_time": _to_time, "hours_duration": _to_float,
                "kind": _to_enum(UnavailabilityKind), "reason": _to_str,
                "status": _to_enum(UnavailabilityStatus), "approved_at": _to_datetime,
                "rejection_reason": _to_str},
        refs={"resource_uuid": Ref(Resource, "resource_id", required=True)},
    ),
)}


# ── Lookup ───────────────────────────────────────────────────

def _query(db: Session, model, tenant_id: int):
    # include_deleted: un record cestinato in Claqo va ritrovato (e ripristinato
    # dall'upsert) invece di generare un duplicato.
    q = db.query(model).execution_options(include_deleted=True)
    if hasattr(model, "tenant_id"):
        return q.filter(model.tenant_id == tenant_id)
    # Entità senza tenant_id (es. QuoteLine): tenant dal record padre
    parent, fk = next(s.tenant_parent for s in ENTITIES.values()
                      if s.model is model and s.tenant_parent)
    return q.join(parent, getattr(model, fk) == parent.id).filter(parent.tenant_id == tenant_id)


def find_by_uuid(db: Session, model, tenant_id: int, uuid: str):
    return _query(db, model, tenant_id).filter(model.uuid == uuid).first()


def _link(db: Session, tenant_id: int, entity: str, *, local_id=None, external_id=None):
    q = db.query(ExternalLink).filter(ExternalLink.tenant_id == tenant_id,
                                      ExternalLink.system == EXTERNAL_SYSTEM,
                                      ExternalLink.entity_type == entity)
    if local_id is not None:
        q = q.filter(ExternalLink.local_id == local_id)
    if external_id is not None:
        q = q.filter(ExternalLink.external_id == external_id)
    return q.first()


# ── Versioni ─────────────────────────────────────────────────

def compare_versions(incoming: str, stored: str) -> int:
    """-1/0/1. Interi confrontati come numeri, timestamp ISO come date,
    altrimenti solo uguaglianza (diverso = più recente)."""
    if incoming == stored:
        return 0
    try:
        a, b = int(incoming), int(stored)
        return (a > b) - (a < b)
    except ValueError:
        pass
    try:
        a, b = datetime.fromisoformat(incoming), datetime.fromisoformat(stored)
        return (a > b) - (a < b)
    except ValueError:
        return 1


# ── Upsert / delete ──────────────────────────────────────────

def upsert(db: Session, spec: EntitySpec, tenant_id: int, uuid: str,
           data: Dict[str, Any], external_id: Optional[str] = None,
           version: Optional[str] = None) -> dict:
    """Crea o aggiorna. NON fa commit (lo decide il chiamante: dry_run)."""
    if spec.direction != "in":
        raise SyncError(405, f"{spec.name} è gestito da Claqo: via /v1 è in sola lettura")
    unknown = set(data) - set(spec.fields) - set(spec.refs)
    if unknown:
        raise SyncError(422, f"Campi non previsti per {spec.name}: {sorted(unknown)}")

    obj = find_by_uuid(db, spec.model, tenant_id, uuid)
    created = obj is None
    link = _link(db, tenant_id, spec.name, local_id=obj.id) if obj is not None else None

    if version is not None and link is not None and link.external_version is not None:
        cmp = compare_versions(str(version), link.external_version)
        if cmp < 0:
            raise SyncError(409, f"Versione {version} più vecchia di quella applicata "
                                 f"({link.external_version})")
        if cmp == 0:
            return {"uuid": uuid, "id": obj.id, "created": False, "changed": [],
                    "skipped": "stessa versione già applicata"}

    if external_id is not None:
        other = _link(db, tenant_id, spec.name, external_id=str(external_id))
        if other is not None and (obj is None or other.local_id != obj.id):
            raise SyncError(409, f"external_id {external_id} già collegato a un altro "
                                 f"record {spec.name} (id {other.local_id})")

    if created:
        missing = [f for f in spec.required if data.get(f) is None]
        if missing:
            raise SyncError(422, f"Campi obbligatori mancanti per creare {spec.name}: {missing}")
        obj = spec.model(uuid=uuid)
        if hasattr(spec.model, "tenant_id"):
            obj.tenant_id = tenant_id

    changed = set()
    # Record cestinato con logica di ripristino propria (es. Quote: numero
    # "binnato" da ripulire): ripristina PRIMA di applicare i campi di PAWS.
    if not created and spec.restore_fn and getattr(obj, "deleted_at", None) is not None:
        spec.restore_fn(db, obj)
        changed.add("deleted_at")
    for name, conv in spec.fields.items():
        if name not in data:
            continue
        try:
            value = conv(data[name])
        except (ValueError, TypeError) as e:
            raise SyncError(422, f"{spec.name}.{name}: valore non valido ({e})")
        if value is None and name in spec.required:
            raise SyncError(422, f"{spec.name}.{name} non può essere vuoto")
        col = spec.column(name)
        if getattr(obj, col, None) != value:
            setattr(obj, col, value)
            changed.add(name)

    for api_name, ref in spec.refs.items():
        if api_name not in data:
            continue
        ref_uuid = data[api_name]
        if ref_uuid is None:
            if ref.required:
                raise SyncError(422, f"{spec.name}.{api_name} non può essere vuoto")
            target_id = None
        else:
            target = find_by_uuid(db, ref.model, tenant_id, str(ref_uuid))
            if target is None:
                raise SyncError(422, f"{spec.name}.{api_name}: {ref.model.__tablename__} "
                                     f"{ref_uuid} non trovato (sincronizzarlo prima)")
            target_id = target.id
        if getattr(obj, ref.column, None) != target_id:
            setattr(obj, ref.column, target_id)
            changed.add(api_name)

    # Upsert su record cestinato = ripristino (PAWS lo considera vivo)
    if spec.delete_mode == "deleted_at" and getattr(obj, "deleted_at", None) is not None:
        obj.deleted_at = None
        changed.add("deleted_at")

    if created:
        db.add(obj)
    try:
        if spec.after_write:
            spec.after_write(db, obj, changed)
        db.flush()
    except IntegrityError as e:
        db.rollback()
        raise SyncError(409, f"Vincolo di unicità violato su {spec.name}: esiste già un "
                             f"record locale equivalente con altro uuid (riconciliazione "
                             f"richiesta). Dettaglio: {e.orig}")

    _touch_link(db, spec.name, tenant_id, obj, external_id, version)
    return {"uuid": uuid, "id": obj.id, "created": created, "changed": sorted(changed)}


def _touch_link(db: Session, entity: str, tenant_id: int, obj, external_id, version) -> None:
    link = _link(db, tenant_id, entity, local_id=obj.id)
    if link is None:
        if external_id is None:
            # Nessun ID nativo esterno: usiamo l'uuid come chiave di collegamento.
            external_id = obj.uuid
        link = ExternalLink(tenant_id=tenant_id, system=EXTERNAL_SYSTEM, entity_type=entity,
                            local_id=obj.id, external_id=str(external_id), master="external")
        db.add(link)
    elif external_id is not None:
        link.external_id = str(external_id)
    link.uuid = obj.uuid
    if version is not None:
        link.external_version = str(version)
    link.last_synced_at = now_utc()
    db.flush()


def delete(db: Session, spec: EntitySpec, tenant_id: int, uuid: str, user=None) -> dict:
    """Cancellazione (logica, o definitiva per delete_mode="custom" che lo
    preveda). NON fa commit."""
    if spec.direction != "in":
        raise SyncError(405, f"{spec.name} è gestito da Claqo: via /v1 è in sola lettura")
    if spec.delete_mode is None:
        raise SyncError(409, f"La cancellazione di {spec.name} non è supportata "
                             f"(nessun cestino in Claqo per questa entità)")
    obj = find_by_uuid(db, spec.model, tenant_id, uuid)
    if obj is None:
        raise SyncError(404, f"{spec.name} {uuid} non trovato")
    if spec.delete_mode == "custom":
        obj_id = obj.id
        extra = spec.delete_fn(db, obj, user)
        db.flush()
        return {"uuid": uuid, "id": obj_id, "deleted": True, **extra}
    if spec.delete_mode == "is_active":
        already = obj.is_active is False
        obj.is_active = False
    else:
        already = obj.deleted_at is not None
        if not already:
            obj.deleted_at = now_utc()
    db.flush()
    return {"uuid": uuid, "id": obj.id, "deleted": True, "already_deleted": already}


def serialize(spec: EntitySpec, db: Session, obj) -> dict:
    """Stato corrente del record nel formato del contratto (GET)."""
    data = {}
    for name in spec.read_fields():
        v = getattr(obj, spec.column(name), None)
        if isinstance(v, Enum):
            v = v.value
        elif isinstance(v, (date, datetime, time)):
            v = v.isoformat()
        data[name] = v
    for api_name, ref in spec.read_refs().items():
        target_id = getattr(obj, ref.column, None)
        target = db.get(ref.model, target_id) if target_id else None
        data[api_name] = target.uuid if target is not None else None
    out = {"uuid": obj.uuid, "id": obj.id, "data": data,
           "updated_at": obj.updated_at.isoformat() if getattr(obj, "updated_at", None) else None}
    if spec.delete_mode == "deleted_at" or hasattr(obj, "deleted_at"):
        out["deleted"] = obj.deleted_at is not None
    elif spec.delete_mode == "is_active":
        out["deleted"] = obj.is_active is False
    return out
