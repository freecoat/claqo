"""Integrazione PAWS fase E — blocco in Claqo dei record gestiti da PAWS.

Listener `before_flush` su tutte le Session: un record collegato a PAWS
(`external_links`, master "external") non può essere modificato da Claqo nei
campi che scrive PAWS, né cancellato; un preventivo PAWS non può ricevere
nuove righe da Claqo. Copre in un colpo solo UI, API interne, AI e processi
automatici, senza toccare i singoli router.

Restano liberi:
- le scritture di PAWS via /v1 (session.info origin = "paws");
- i campi solo-Claqo dei record PAWS (es. impostazioni storage del progetto,
  split lavorazioni/consegne del preventivo, consuntivo delle righe di costo,
  collegamento hard cost delle fatture passive: `readonly_*` nel contratto);
- i record creati in Claqo, anche dentro una commessa PAWS (es. lavorazioni
  extra), perché non sono collegati a PAWS.

Il blocco solleva `ManagedExternallyError` → 409 (handler in app/main.py).
"""
from __future__ import annotations

from sqlalchemy import event, inspect as sa_inspect, select
from sqlalchemy.orm import Session

from app.models import ExternalLink, Quote, QuoteLine
from app.services.sync_events import ORIGIN_KEY, _tenant_of

SYSTEM_LABEL = "PAWS"

# Etichette leggibili per i messaggi in UI (toast)
_LABELS = {
    "clients": "Il cliente", "projects": "Il progetto", "departments": "Il reparto",
    "suppliers": "Il fornitore", "price_categories": "La categoria di listino",
    "price_items": "La voce di listino", "quotes": "Il preventivo",
    "quote_lines": "La riga di preventivo", "jobs": "La commessa",
    "job_cost_lines": "La riga di costo", "supplier_invoices": "La fattura passiva",
}


def _label(entity: str, local_id) -> str:
    return f"{_LABELS.get(entity, entity)} #{local_id}"


class ManagedExternallyError(Exception):
    """Tentativo di modificare in Claqo un dato di cui PAWS è master."""

    def __init__(self, entity: str, local_id, detail: str):
        super().__init__(detail)
        self.entity = entity
        self.local_id = local_id
        self.detail = detail
        self.tenant_id = None


_by_model: dict | None = None


def _locked_specs() -> dict:
    """Entità master PAWS ("in") → spec. Lazy: evita import circolari."""
    global _by_model
    if _by_model is None:
        from app.services.sync_entities import ENTITIES
        _by_model = {s.model: s for s in ENTITIES.values() if s.direction == "in"}
    return _by_model


def _locked_columns(spec) -> dict:
    """colonna → nome nel contratto, per i soli campi che scrive PAWS."""
    out = {spec.column(name): name for name in spec.fields}
    out.update({ref.column: api for api, ref in spec.refs.items()})
    return out


def is_managed(session: Session, entity: str, local_id) -> bool:
    from app.services.sync_entities import EXTERNAL_SYSTEM
    if local_id is None:
        return False
    row = session.connection().execute(
        select(ExternalLink.id).where(
            ExternalLink.system == EXTERNAL_SYSTEM,
            ExternalLink.entity_type == entity,
            ExternalLink.local_id == local_id,
            ExternalLink.master == "external",
        ).limit(1)).first()
    return row is not None


def _with_tenant(tenant_id, err: ManagedExternallyError) -> ManagedExternallyError:
    err.tenant_id = tenant_id or 1
    return err


def _quote_tenant(session: Session, quote_id) -> int:
    return session.connection().execute(
        select(Quote.tenant_id).where(Quote.id == quote_id)).scalar() or 1


def find_violations(session: Session) -> list[ManagedExternallyError]:
    if session.info.get(ORIGIN_KEY) == "paws":
        return []
    specs = _locked_specs()
    out = []
    for obj in session.dirty:
        spec = specs.get(type(obj))
        if spec is None or not session.is_modified(obj, include_collections=False):
            continue
        cols = _locked_columns(spec)
        changed = sorted({cols[a.key] for a in sa_inspect(obj).attrs
                          if a.key in cols and a.history.has_changes()})
        if changed and is_managed(session, spec.name, obj.id):
            out.append(_with_tenant(_tenant_of(session, spec, obj), ManagedExternallyError(
                spec.name, obj.id,
                f"{_label(spec.name, obj.id)} è gestito da {SYSTEM_LABEL}: modificalo in "
                f"{SYSTEM_LABEL} (campi bloccati in Claqo: {', '.join(changed)})")))
    for obj in session.deleted:
        spec = specs.get(type(obj))
        if spec is not None and is_managed(session, spec.name, obj.id):
            out.append(_with_tenant(_tenant_of(session, spec, obj), ManagedExternallyError(
                spec.name, obj.id,
                f"{_label(spec.name, obj.id)} è gestito da {SYSTEM_LABEL}: cancellalo in {SYSTEM_LABEL}")))
    for obj in session.new:
        # Nuova versione in Claqo di un preventivo PAWS: le versioni si fanno in PAWS
        if isinstance(obj, Quote) and obj.parent_quote_id and is_managed(
                session, "quotes", obj.parent_quote_id):
            out.append(_with_tenant(obj.tenant_id, ManagedExternallyError(
                "quotes", obj.parent_quote_id,
                f"{_label('quotes', obj.parent_quote_id)} è gestito da {SYSTEM_LABEL}: "
                f"le nuove versioni si creano in {SYSTEM_LABEL}")))
        # Righe aggiunte in Claqo a un preventivo PAWS: totali e righe sono di PAWS
        qid = obj.quote_id if isinstance(obj, QuoteLine) else None
        if isinstance(obj, QuoteLine) and qid is None and getattr(obj, "quote", None) is not None:
            qid = obj.quote.id
        if qid and is_managed(session, "quotes", qid):
            out.append(_with_tenant(_quote_tenant(session, qid), ManagedExternallyError(
                "quote_lines", None,
                f"Il preventivo #{qid} è gestito da {SYSTEM_LABEL}: le righe si "
                f"aggiungono in {SYSTEM_LABEL}. Per lavoro extra usa una proposta di extra.")))
    # Integrazione spenta per il tenant → nessun blocco
    if out:
        from app.services.integration_switch import enabled_tenants
        on = enabled_tenants(session.connection(), {v.tenant_id for v in out})
        out = [v for v in out if v.tenant_id in on]
    return out


def _before_flush(session: Session, flush_context, instances) -> None:
    violations = find_violations(session)
    if violations:
        raise violations[0]


def install() -> None:
    if not event.contains(Session, "before_flush", _before_flush):
        event.listen(Session, "before_flush", _before_flush)


install()
