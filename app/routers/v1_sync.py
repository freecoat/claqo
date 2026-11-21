"""Integrazione PAWS fase C — API `/v1/` per sistemi esterni (docs/INTEGRAZIONE_PAWS.md).

Sotto-app FastAPI montata su `/v1`: contratto OpenAPI separato da quello
interno (`/v1/openapi.json`, `/v1/docs`), da consegnare al team PAWS.

Differenza voluta rispetto alle API interne: qui il body è JSON (non Form),
perché è un contratto tra sistemi. Auth: middleware globale (chiave API
`Authorization: Bearer clq_…`, o sessione browser per consultare la doc).
Ogni scrittura richiede il permesso RBAC dell'entità sull'utente della chiave.
"""

from datetime import date, datetime
from typing import Optional, Union

from fastapi import Depends, FastAPI, HTTPException, Path, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, create_model
from sqlalchemy.orm import Session

from app.context import current_tenant_id
from app.database import get_db
from app.models import IntegrationEvent
from app.services import sync_entities as se
from app.services.sync_events import ORIGIN_KEY
from app.services.rbac import current_user, has_permission

API_VERSION = "1.0.0"


def _require_integration_enabled(db: Session = Depends(get_db)) -> None:
    """Interruttore unico (Amministrazione → Chiavi API): spenta → 503 su
    tutte le rotte /v1 (la documentazione resta consultabile)."""
    from app.services.integration_switch import is_enabled
    if not is_enabled(db, current_tenant_id()):
        raise HTTPException(503, "Integrazione PAWS disattivata in Claqo")


v1_app = FastAPI(
    dependencies=[Depends(_require_integration_enabled)],
    title="Claqo API v1 — sincronizzazione",
    version=API_VERSION,
    description=(
        "Contratto di sincronizzazione Claqo ↔ sistemi esterni (PAWS).\n\n"
        "**Auth**: `Authorization: Bearer clq_…` (chiave da Amministrazione → Chiavi API).\n\n"
        "**Interruttore**: se l'integrazione è disattivata in Claqo, ogni rotta risponde **503**. "
        "Alla riattivazione recuperare le modifiche perse con `GET /v1/<entità>?updated_since=` "
        "(il registro eventi non registra mentre è spenta).\n\n"
        "**Identità**: ogni record ha un `uuid` globale, uguale nei due sistemi. "
        "I riferimenti tra entità si passano come `<nome>_uuid`. Ordine di sync: "
        "departments, suppliers, clients, price_categories, price_items, projects, "
        "quotes, quote_lines, jobs, job_cost_lines.\n\n"
        "**Master per area**: PAWS scrive quotazioni e finanza (entità con PUT). "
        "Attività, risorse, personale, deliverable, prenotazioni, ore e ferie sono di Claqo: "
        "via /v1 solo GET (`master` in `GET /v1/entities`).\n\n"
        "**Preventivi**: numero e totali (testata e righe) sono quelli di PAWS, salvati senza "
        "ricalcolo; `data.revision` = numero di revisione del preventivo (≠ `version` di sync). "
        "Nessuna conversione automatica in job: i job arrivano a parte.\n\n"
        "**Job** = commessa PAWS (`code` = codice commessa), uno per progetto, al più uno per "
        "preventivo. **job_cost_lines** = task con ore (o forfait non consegna): PAWS invia solo "
        "il quotato, ore svolte e maturato li calcola Claqo. **job_deliverables** li crea Claqo "
        "dalle righe consegna del preventivo quando arriva la commessa (sola lettura per PAWS). "
        "Cancellare un job lo annulla (`status=cancelled`).\n\n"
        "**Claqo → PAWS (registro modifiche)**: `GET /v1/events?after=<cursore>` elenca, in "
        "ordine, le modifiche ai dati di Claqo (personale, ruoli, risorse, orari, prenotazioni, "
        "assegnazioni, timesheet, timbrature, ferie/permessi, deliverable, consuntivo delle "
        "righe di costo, collegamento hard cost delle fatture passive). Solo notifica: lo stato "
        "si legge con `GET /v1/<entità>/<uuid>`. "
        "`origin=paws` = eco di una scrittura PAWS, ignorabile. Rete di sicurezza e primo "
        "caricamento: `GET /v1/<entità>?updated_since=…&after_id=…`. Mai credenziali né costi "
        "del personale.\n\n"
        "**Upsert** `PUT /v1/<entità>/<uuid>`: crea se assente, altrimenti aggiorna solo i "
        "campi presenti in `data` (null = svuota). Idempotente. `version` opzionale: più vecchia "
        "dell'ultima applicata → 409, uguale → nessuna modifica. `?dry_run=true` valida senza salvare.\n\n"
        "**Errori**: 401 chiave non valida · 403 permesso mancante · 404 record assente · "
        "409 versione vecchia / vincolo di unicità (record locale equivalente da riconciliare) · "
        "422 dati non validi o riferimento non ancora sincronizzato."
    ),
)


@v1_app.exception_handler(se.SyncError)
async def _sync_error_handler(request: Request, exc: se.SyncError):
    return JSONResponse({"detail": exc.detail}, status_code=exc.status)


class UpsertResult(BaseModel):
    uuid: str
    id: int
    created: bool
    changed: list[str]
    skipped: Optional[str] = None
    dry_run: bool = False


class DeleteResult(BaseModel):
    uuid: str
    id: int
    deleted: bool
    already_deleted: bool
    dry_run: bool = False


class EntityInfo(BaseModel):
    name: str
    fields: list[str]
    refs: dict[str, str]
    required_on_create: list[str]
    delete_supported: bool
    master: str  # "paws" = PAWS scrive; "claqo" = solo lettura via /v1


def _py_type(conv):
    enum_cls = getattr(conv, "enum_cls", None)
    if enum_cls is not None:
        return enum_cls
    return se.PY_TYPES[conv]


def _models_for(spec: se.EntitySpec):
    camel = "".join(p.capitalize() for p in spec.name.split("_"))
    refs = {n: (Optional[str], None) for n in spec.refs}
    write_fields = {n: (Optional[_py_type(c)], None) for n, c in spec.fields.items()}
    read_fields = {n: (Optional[_py_type(c)], None) for n, c in spec.read_fields().items()}
    data_model = create_model(f"{camel}Data", __config__=ConfigDict(extra="forbid"),
                              **write_fields, **refs)
    # In lettura anche i campi calcolati da Claqo (es. consuntivo righe di costo)
    read_refs = {n: (Optional[str], None) for n in spec.read_refs()}
    read_model = (data_model if not (spec.readonly_fields or spec.readonly_refs)
                  else create_model(f"{camel}ReadData", **read_fields, **read_refs))
    upsert_model = create_model(
        f"{camel}Upsert", __config__=ConfigDict(extra="forbid"),
        external_id=(Optional[str], None),
        version=(Optional[Union[int, str]], None),
        data=(data_model, ...),
    )
    record_model = create_model(
        f"{camel}Record", uuid=(str, ...), id=(int, ...), data=(read_model, ...),
        updated_at=(Optional[str], None), deleted=(Optional[bool], None),
    )
    page_model = create_model(
        f"{camel}Page", items=(list[record_model], ...),
        next_after_id=(int, ...), has_more=(bool, ...),
    )
    return upsert_model, record_model, page_model


def _require(request: Request, perm: str) -> None:
    user = current_user(request)
    if not has_permission(user, perm):
        raise HTTPException(403, f"Permesso mancante: {perm}")


def _can_read(user, spec: se.EntitySpec) -> bool:
    """Lettura: permesso di lettura o di scrittura dell'entità."""
    return any(has_permission(user, p) for p in (spec.read_permission, spec.permission) if p)


def _require_read(request: Request, spec: se.EntitySpec) -> None:
    if not _can_read(current_user(request), spec):
        raise HTTPException(403, f"Permesso mancante: {spec.read_permission or spec.permission}")


def _register(spec: se.EntitySpec) -> None:
    upsert_model, record_model, page_model = _models_for(spec)
    tag = spec.name
    uuid_param = Path(..., min_length=1, max_length=36, description="UUID globale del record")

    @v1_app.get(f"/{spec.name}", response_model=page_model, tags=[tag],
                summary=f"Elenco {spec.name} (per data di modifica)",
                operation_id=f"list_{spec.name}")
    def _list(request: Request,
              updated_since: Optional[datetime] = Query(
                  None, description="Solo record modificati da questo istante (ISO, UTC)"),
              after_id: int = Query(0, ge=0, description="Cursore: `next_after_id` della pagina precedente"),
              limit: int = Query(200, ge=1, le=1000),
              db: Session = Depends(get_db)):
        """Caricamento iniziale e rete di sicurezza del registro modifiche:
        include i record cestinati/disattivati (campo `deleted`)."""
        _require_read(request, spec)
        q = se._query(db, spec.model, current_tenant_id()).filter(spec.model.id > after_id)
        if updated_since is not None:
            q = q.filter(spec.model.updated_at >= updated_since)
        rows = q.order_by(spec.model.id).limit(limit + 1).all()
        items = rows[:limit]
        return {"items": [se.serialize(spec, db, o) for o in items],
                "next_after_id": items[-1].id if items else after_id,
                "has_more": len(rows) > limit}

    @v1_app.get(f"/{spec.name}/{{uuid}}", response_model=record_model, tags=[tag],
                summary=f"Legge {spec.name}", operation_id=f"get_{spec.name}")
    def _get(request: Request, uuid: str = uuid_param, db: Session = Depends(get_db)):
        _require_read(request, spec)
        obj = se.find_by_uuid(db, spec.model, current_tenant_id(), uuid)
        if obj is None:
            raise HTTPException(404, f"{spec.name} {uuid} non trovato")
        return se.serialize(spec, db, obj)

    # Master Claqo: niente scrittura da PAWS (solo GET e registro modifiche)
    if spec.direction != "in":
        return

    @v1_app.put(f"/{spec.name}/{{uuid}}", response_model=UpsertResult, tags=[tag],
                summary=f"Crea o aggiorna {spec.name}", operation_id=f"upsert_{spec.name}")
    def _upsert(request: Request, body: upsert_model, uuid: str = uuid_param,  # type: ignore[valid-type]
                dry_run: bool = Query(False, description="Valida senza salvare"),
                db: Session = Depends(get_db)):
        tid = current_tenant_id()
        _require(request, spec.permission)
        if spec.create_permission and se.find_by_uuid(db, spec.model, tid, uuid) is None:
            _require(request, spec.create_permission)
        data = body.data.model_dump(exclude_unset=True)
        db.info[ORIGIN_KEY] = se.EXTERNAL_SYSTEM  # eventi generati = eco di PAWS
        try:
            res = se.upsert(db, spec, tid, uuid, data,
                            external_id=body.external_id,
                            version=None if body.version is None else str(body.version))
            if dry_run:
                db.rollback()
            else:
                db.commit()
        except se.SyncError:
            db.rollback()
            raise
        finally:
            db.info.pop(ORIGIN_KEY, None)
        return {**res, "dry_run": dry_run}

    if spec.delete_mode is None:
        return

    @v1_app.delete(f"/{spec.name}/{{uuid}}", response_model=DeleteResult, tags=[tag],
                   summary=f"Cancella (logicamente) {spec.name}", operation_id=f"delete_{spec.name}")
    def _delete(request: Request, uuid: str = uuid_param,
                dry_run: bool = Query(False, description="Valida senza salvare"),
                db: Session = Depends(get_db)):
        _require(request, spec.permission)
        db.info[ORIGIN_KEY] = se.EXTERNAL_SYSTEM
        try:
            res = se.delete(db, spec, current_tenant_id(), uuid, user=current_user(request))
            if dry_run:
                db.rollback()
            else:
                db.commit()
        except se.SyncError:
            db.rollback()
            raise
        finally:
            db.info.pop(ORIGIN_KEY, None)
        return {**res, "dry_run": dry_run}


class Event(BaseModel):
    id: int
    entity: str
    uuid: Optional[str]
    op: str  # create | update | delete
    origin: str  # "claqo" | "paws" (eco di una scrittura PAWS: ignorabile)
    changed_fields: Optional[list[str]] = None
    occurred_at: datetime


class EventsPage(BaseModel):
    events: list[Event]
    next_after: int
    has_more: bool


@v1_app.get("/events", response_model=EventsPage, tags=["meta"],
            summary="Registro modifiche Claqo → PAWS", operation_id="list_events")
def list_events(request: Request,
                after: int = Query(0, ge=0, description="Cursore: `next_after` della pagina precedente"),
                limit: int = Query(500, ge=1, le=1000),
                entity: Optional[str] = Query(None, description="Filtro, es. `bookings,users`"),
                db: Session = Depends(get_db)):
    """Eventi in ordine di cursore. Solo notifica: lo stato corrente si legge
    con `GET /v1/<entity>/<uuid>` (per `delete` il record non esiste più).
    Mostra solo le entità che l'utente della chiave può leggere."""
    user = current_user(request)
    readable = {n for n, s in se.ENTITIES.items() if s.emits and _can_read(user, s)}
    if entity:
        readable &= {e.strip() for e in entity.split(",") if e.strip()}
    if not readable:
        return {"events": [], "next_after": after, "has_more": False}
    rows = (db.query(IntegrationEvent)
            .filter(IntegrationEvent.tenant_id == current_tenant_id(),
                    IntegrationEvent.id > after,
                    IntegrationEvent.entity_type.in_(readable))
            .order_by(IntegrationEvent.id).limit(limit + 1).all())
    page = rows[:limit]
    return {
        "events": [{"id": r.id, "entity": r.entity_type, "uuid": r.entity_uuid, "op": r.op,
                    "origin": r.origin, "changed_fields": r.changed_fields,
                    "occurred_at": r.occurred_at} for r in page],
        "next_after": page[-1].id if page else after,
        "has_more": len(rows) > limit,
    }


@v1_app.get("/entities", response_model=list[EntityInfo], tags=["meta"],
            summary="Entità sincronizzabili e loro campi", operation_id="list_entities")
def list_entities(request: Request):
    current_user(request)
    return [{
        "name": s.name,
        "fields": list(s.fields),
        "refs": {k: r.model.__tablename__ for k, r in s.refs.items()},
        "required_on_create": list(s.required),
        "delete_supported": s.direction == "in" and s.delete_mode is not None,
        "master": "paws" if s.direction == "in" else "claqo",
    } for s in se.ENTITIES.values()]


for _s in se.ENTITIES.values():
    _register(_s)
