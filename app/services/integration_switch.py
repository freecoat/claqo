"""Integrazione PAWS — interruttore unico per tenant (docs/INTEGRAZIONE_PAWS.md).

Spenta (default):
- `/v1` risponde 503 anche con chiave valida (le chiavi restano gestibili);
- il registro modifiche non registra nulla (alla riaccensione PAWS recupera
  con `GET /v1/<entità>?updated_since=`);
- i record arrivati da PAWS tornano modificabili in Claqo.

Alla riaccensione, la prossima scrittura di PAWS su un record modificato in
Claqo nel frattempo lo sovrascrive (comanda PAWS): `changed_while_disabled`
elenca quei record per avvisare l'admin prima di riaccendere.
"""
from __future__ import annotations

from typing import Iterable, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import ExternalLink, Tenant
from app.services.clock import now_utc


def enabled_tenants(conn, tenant_ids: Iterable[int]) -> set:
    """Tenant con integrazione accesa. Lavora sulla connection (usabile nei
    listener di flush senza ricorsione)."""
    ids = {t for t in tenant_ids if t is not None}
    if not ids:
        return set()
    rows = conn.execute(select(Tenant.id).where(
        Tenant.id.in_(ids), Tenant.paws_integration_enabled.is_(True)))
    return {r[0] for r in rows}


def is_enabled(db: Session, tenant_id: int) -> bool:
    return bool(enabled_tenants(db.connection(), [tenant_id]))


def changed_while_disabled(db: Session, tenant_id: int, limit: int = 50) -> dict:
    """Record PAWS modificati in Claqo dallo spegnimento (anche solo nei campi
    di Claqo: `updated_at` non distingue). Vuoto se mai spenta."""
    from app.services.sync_entities import ENTITIES, _query
    tenant = db.get(Tenant, tenant_id)
    since: Optional[object] = tenant.paws_integration_disabled_at if tenant else None
    if tenant is None or since is None:
        return {"since": None, "count": 0, "items": []}
    items, count = [], 0
    for spec in ENTITIES.values():
        if spec.direction != "in":
            continue
        q = (_query(db, spec.model, tenant_id)
             .join(ExternalLink, (ExternalLink.local_id == spec.model.id)
                   & (ExternalLink.entity_type == spec.name)
                   & (ExternalLink.master == "external"))
             .filter(spec.model.updated_at > since))
        n = q.count()
        count += n
        for obj in q.order_by(spec.model.updated_at.desc()).limit(max(0, limit - len(items))).all():
            items.append({"entity": spec.name, "id": obj.id, "uuid": obj.uuid,
                          "updated_at": obj.updated_at.isoformat() if obj.updated_at else None})
    return {"since": since.isoformat(), "count": count, "items": items}


def set_enabled(db: Session, tenant_id: int, enabled: bool) -> Tenant:
    """Accende/spegne. NON fa commit."""
    tenant = db.get(Tenant, tenant_id)
    if tenant is None:
        raise ValueError(f"tenant {tenant_id} inesistente")
    if bool(tenant.paws_integration_enabled) != enabled:
        tenant.paws_integration_enabled = enabled
        if enabled:
            tenant.paws_integration_enabled_at = now_utc()
        else:
            tenant.paws_integration_disabled_at = now_utc()
    return tenant
