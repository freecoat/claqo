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
from datetime import date, datetime
from enum import Enum
from typing import Any, Callable, Dict, Optional, Type

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import (
    Department, Resource, ResourceType, Client, Supplier, PriceCategory, PriceItem,
    Project, ProjectStatus, ExternalLink,
)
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


def _to_str_list(v):
    if v is None:
        return None
    if not isinstance(v, list):
        raise ValueError("attesa lista")
    return [str(x) for x in v]


def _to_enum(enum_cls: Type[Enum]):
    def conv(v):
        return None if v is None else enum_cls(v)
    conv.enum_cls = enum_cls
    return conv


# Tipo Python esposto nello schema OpenAPI per ciascun convertitore
PY_TYPES = {_to_str: str, _to_float: float, _to_int: int, _to_bool: bool,
            _to_date: date, _to_str_list: list}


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
    delete_mode: Optional[str] = None  # "is_active" | "deleted_at" | None
    after_write: Optional[Callable] = None  # regole di dominio dopo i set
    create_permission: Optional[str] = None
    read_permission: Optional[str] = None  # GET; None = stesso di `permission`


def _price_item_rules(obj: PriceItem, changed: set) -> None:
    """Stesse regole del router listino: unit_nature segue l'unità; le unità
    a tempo non sono mai consegne (α.172.302)."""
    from app.models import DeliverableUnitNature
    from app.services.cost_line_sync import unit_nature_for, is_time_based_unit
    if "unit" in changed or obj.unit_nature is None:
        obj.unit_nature = DeliverableUnitNature(unit_nature_for(obj.unit))
    if obj.is_deliverable and is_time_based_unit(obj.unit):
        obj.is_deliverable = False


def _resource_rules(obj: Resource, changed: set) -> None:
    if obj.color is None:
        obj.color = "#6272f5"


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
        name="resources", model=Resource, permission="edit_resources", read_permission="view_resources",
        fields={"name": _to_str, "type": _to_enum(ResourceType), "role": _to_str,
                "description": _to_str, "daily_rate": _to_float, "hourly_rate": _to_float,
                "freelance_hourly_cost": _to_float, "studio_hourly_cost": _to_float,
                "email": _to_str, "phone": _to_str, "internal_phone": _to_str,
                "color": _to_str, "location_tag": _to_str, "is_active": _to_bool},
        refs={"department_uuid": Ref(Department, "department_id"),
              "supplier_uuid": Ref(Supplier, "supplier_id")},
        required=("name", "type"), delete_mode="is_active", after_write=_resource_rules,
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
)}


# ── Lookup ───────────────────────────────────────────────────

def _query(db: Session, model, tenant_id: int):
    # include_deleted: un record cestinato in Claqo va ritrovato (e ripristinato
    # dall'upsert) invece di generare un duplicato.
    return db.query(model).execution_options(include_deleted=True).filter(
        model.tenant_id == tenant_id)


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
        obj = spec.model(tenant_id=tenant_id, uuid=uuid)

    changed = set()
    for name, conv in spec.fields.items():
        if name not in data:
            continue
        try:
            value = conv(data[name])
        except (ValueError, TypeError) as e:
            raise SyncError(422, f"{spec.name}.{name}: valore non valido ({e})")
        if value is None and name in spec.required:
            raise SyncError(422, f"{spec.name}.{name} non può essere vuoto")
        if getattr(obj, name, None) != value:
            setattr(obj, name, value)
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

    if spec.after_write:
        spec.after_write(obj, changed)

    if created:
        db.add(obj)
    try:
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


def delete(db: Session, spec: EntitySpec, tenant_id: int, uuid: str) -> dict:
    """Cancellazione logica. NON fa commit."""
    if spec.delete_mode is None:
        raise SyncError(409, f"La cancellazione di {spec.name} non è supportata "
                             f"(nessun cestino in Claqo per questa entità)")
    obj = find_by_uuid(db, spec.model, tenant_id, uuid)
    if obj is None:
        raise SyncError(404, f"{spec.name} {uuid} non trovato")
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
    for name in spec.fields:
        v = getattr(obj, name, None)
        if isinstance(v, Enum):
            v = v.value
        elif isinstance(v, (date, datetime)):
            v = v.isoformat()
        data[name] = v
    for api_name, ref in spec.refs.items():
        target_id = getattr(obj, ref.column, None)
        target = db.get(ref.model, target_id) if target_id else None
        data[api_name] = target.uuid if target is not None else None
    out = {"uuid": obj.uuid, "id": obj.id, "data": data,
           "updated_at": obj.updated_at.isoformat() if getattr(obj, "updated_at", None) else None}
    if spec.delete_mode == "deleted_at":
        out["deleted"] = obj.deleted_at is not None
    elif spec.delete_mode == "is_active":
        out["deleted"] = obj.is_active is False
    return out
