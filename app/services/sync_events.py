"""Integrazione PAWS fase F — registro modifiche Claqo → PAWS (outbox).

Listener `after_flush` su tutte le Session: per ogni record di un'entità che
genera eventi (master Claqo, più le righe di costo per il consuntivo) scrive
una riga in `integration_events` nella STESSA transazione della modifica.
PAWS legge il registro con `GET /v1/events?after=<cursore>` e poi lo stato
corrente con `GET /v1/<entità>/<uuid>`.

Regole:
- update: evento solo se cambia un campo esposto nel contratto (es. il login
  aggiorna `users.last_login` ma non genera eventi);
- origin: "paws" se la modifica arriva da /v1 (eco della scrittura di PAWS,
  il consumer la può ignorare), altrimenti "claqo";
- fail-soft: un errore del registro NON blocca la modifica dell'utente. La
  rete di sicurezza è l'elenco per data (`GET /v1/<entità>?updated_since=`).
  Le modifiche via SQL grezzo / update di massa non passano dall'ORM e non
  generano eventi: anche per quelle vale l'elenco per data.
"""
from __future__ import annotations

import logging

from sqlalchemy import event, insert, inspect as sa_inspect, select
from sqlalchemy.orm import Session

from app.models import IntegrationEvent
from app.services.clock import now_utc

log = logging.getLogger(__name__)

ORIGIN_KEY = "sync_origin"

_by_model: dict | None = None


def _emitting_specs() -> dict:
    global _by_model
    if _by_model is None:
        from app.services.sync_entities import ENTITIES
        _by_model = {s.model: s for s in ENTITIES.values() if s.emits}
    return _by_model


def _column_to_api(spec) -> dict:
    """colonna modello → nome nel contratto (campi, riferimenti, cancellazione)."""
    out = {spec.column(name): name for name in spec.read_fields()}
    out.update({ref.column: api for api, ref in spec.read_refs().items()})
    out.update({"deleted_at": "deleted_at", "is_active": out.get("is_active", "is_active")})
    return out


def _tenant_of(session: Session, spec, obj):
    if hasattr(obj, "tenant_id"):
        return obj.tenant_id
    parent, fk = spec.tenant_parent
    pid = getattr(obj, fk, None)
    if pid is None:
        return None
    return session.connection().execute(
        select(parent.tenant_id).where(parent.id == pid)).scalar()


def _row(session, spec, obj, op, changed=None) -> dict:
    return {
        "tenant_id": _tenant_of(session, spec, obj) or 1,
        "entity_type": spec.name,
        "entity_uuid": getattr(obj, "uuid", None),
        "local_id": getattr(obj, "id", None),
        "op": op,
        "origin": session.info.get(ORIGIN_KEY, "claqo"),
        "changed_fields": changed,
        "occurred_at": now_utc(),
    }


def collect_events(session: Session) -> list[dict]:
    specs = _emitting_specs()
    rows = []
    for obj in session.new:
        spec = specs.get(type(obj))
        if spec is not None:
            rows.append(_row(session, spec, obj, "create"))
    for obj in session.dirty:
        spec = specs.get(type(obj))
        if spec is None or not session.is_modified(obj, include_collections=False):
            continue
        col_map = _column_to_api(spec)
        state = sa_inspect(obj)
        changed = sorted({col_map[a.key] for a in state.attrs
                          if a.key in col_map and a.history.has_changes()})
        if changed:
            rows.append(_row(session, spec, obj, "update", changed))
    for obj in session.deleted:
        spec = specs.get(type(obj))
        if spec is not None:
            rows.append(_row(session, spec, obj, "delete"))
    return rows


def _after_flush(session: Session, flush_context) -> None:
    try:
        rows = collect_events(session)
        if rows:
            # Integrazione spenta per il tenant → nessun evento
            from app.services.integration_switch import enabled_tenants
            on = enabled_tenants(session.connection(), {r["tenant_id"] for r in rows})
            rows = [r for r in rows if r["tenant_id"] in on]
        if rows:
            session.connection().execute(insert(IntegrationEvent.__table__), rows)
    except Exception:  # fail-soft: vedi docstring del modulo
        log.exception("[sync_events] registrazione eventi fallita")


def install() -> None:
    """Idempotente. Chiamato all'import (app.main lo importa all'avvio)."""
    if not event.contains(Session, "after_flush", _after_flush):
        event.listen(Session, "after_flush", _after_flush)


install()
