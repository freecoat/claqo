"""Capability AI — ricerca web, specifiche di consegna, riepilogo QC.

Estratto da ai_assistant.py (α.172.337), nessun cambio di comportamento."""
from __future__ import annotations
from app.services.ai_provider import ai_task
from app.services.clock import now_utc
import json
import logging
import re
from typing import Optional
from sqlalchemy.orm import Session
from app.models import (
    Project, Quote, Job, JobStatus, PriceItem, PriceCategory, Client, Resource,
    Asset, Department,
    Booking, BookingAssignment, BookingStatus, BookingExecutionStatus,
    ResourceUnavailability, UnavailabilityKind, UnavailabilityStatus,
    JobCostLine, BookingChange,
)
from app.models.models import AIAction, JCLBillingStatus
from app.models.models import (
    Acquisition, AcquisitionStage, Activity, ActivityType, Contact,
    ContactAcquisition, ContactProject,
)
from app.context import current_tenant_id
from app.services.ai_provider import get_provider_for_user, get_provider, safe_json_parse
from app.services.ai_context import (
    ASSISTANT_SYSTEM_PROMPT,
    _short_money,
    build_context,
    _build_planning_context,
)
from app.services.ai_legacy_parser import (
    VALID_ACTION_TYPES,
    extract_proposed_actions,
    _balanced_json_at,
)
from app.services.ai_capability_registry import (
    ai_capability,
    get_handlers as _registry_get_handlers,
    get_action_types as _registry_get_action_types,
)
logger = logging.getLogger("app.services.ai_assistant")


@ai_capability("web_search")
def _h_web_search(db: Session, data: dict) -> dict:
    """Ricerca web read-only via Tavily, restituisce snippet testuali."""
    from app.services.web_search import tavily_search
    from app.models.models import Tenant
    from app.context import current_tenant_id
    query = (data.get("query") or "").strip()
    if not query:
        raise ValueError("Manca 'query'")
    # v3.5.0-alpha.172.195 — Content Lockdown: gate esplicito (messaggio chiaro).
    from app.services import egress_guard
    if not egress_guard.web_search_allowed_current(db):
        return {"query": query, "results": None,
                "error": "Ricerca web disabilitata: Content Lockdown attivo su "
                         "questo tenant (egress cloud bloccato). Riattiva da "
                         "Impostazioni → Sicurezza per usare la ricerca web."}
    # α.172.146 — depth basic (più rapido per copilot) + timeout bound.
    # Task 2: web_search usa include_domains dalle fonti tenant configurate.
    t = db.query(Tenant).filter(Tenant.id == current_tenant_id()).first() if db is not None else None
    domains = (t.web_sources if t and t.web_sources else None)
    results = tavily_search(query, max_results=5, search_depth="basic", timeout=15,
                            include_domains=domains)
    if results is None:
        return {"query": query, "results": None,
                "error": "Ricerca web non disponibile (Tavily non configurato o timeout). "
                         "Verifica TAVILY_API_KEY in Impostazioni."}
    return {"query": query, "results": results}


# v3.5.0-alpha.172.89 (Bundle I) — Capability AI QC report summary.
# Legge PDF QC linkato a un DeliverableAsset(source='qc_report'), estrae testo
# via pypdf, lo passa al provider AI corrente con prompt strutturato, parsa
# JSON {pass: bool, issues: [...], notes: str}. Salva summary in
# DeliverableAsset.notes e suggerisce qc_substatus next-action.
QC_SUMMARY_SYSTEM_PROMPT = """Sei un revisore tecnico di QC report video/audio per case di post-produzione.
Leggi il PDF allegato e produci un JSON STRINGENTE con questa shape:

{
  "passed": true|false,
  "issues": ["lista breve di problemi rilevati (max 5 voci), vuota se passed"],
  "notes": "riassunto in 2-3 frasi italiane di cosa contiene il report"
}

Regole:
- passed=true SOLO se il report indica chiaramente esito positivo senza issue bloccanti
- passed=false se ci sono difetti tecnici (audio click, dropped frame, sub mismatch, colore fuori standard, ecc.)
- issues = stringhe corte e specifiche (es. "audio peak -1dBFS oltre soglia broadcast")
- Output: SOLO il JSON, nessun markdown wrapper, nessun commento. Parsable da json.loads().
"""


# v3.5.0-alpha.172.90 (Bundle J) — Capability AI propose_deliverable_specs.
# Adatta gli 8 blocchi tech_specs di un DeliveryTemplate al deliverable specifico.
# Handler readonly DB: ritorna spec_json proposto, NON persiste (utente salva via UI).
DELIVERABLE_SPECS_SYSTEM_PROMPT = """Sei un tecnico di post-produzione esperto in specifiche di consegna
(deliverable specs) per cinema, TV broadcast, streaming.

Riceverai:
- Nome e dettagli di un JobDeliverable specifico (es. "DCP INTEROP 2K IT")
- Un DeliveryTemplate di riferimento (capitolato generico, 8 blocchi JSON)

Produci un JSON con la SOLA chiave "spec_json" il cui valore e' un dict
con gli 8 blocchi adattati al deliverable specifico:

{
  "spec_json": {
    "video_specs":       {...} | null,
    "audio_specs":       {...} | null,
    "text_specs":        {...} | null,
    "head_format":       {...} | null,
    "textless_format":   {...} | null,
    "naming_convention": {...} | null,
    "archive_specs":     {...} | null,
    "metadata_requirements": {...} | null
  }
}

Regole:
- Adatta CONTESTUALMENTE le specifiche al deliverable specifico (es. DCP =
  JPEG2000 + 24fps + DCI 2K; IMF = JPEG2000 + IMP package; ProRes master =
  ProRes 422 HQ 1920x1080).
- Mantieni la struttura interna di ogni blocco coerente con il template di
  riferimento (chiavi simili, valori adattati).
- Se un blocco non e' applicabile, valore = null.
- Output: SOLO il JSON, no markdown wrapper, no commenti. Parsable da json.loads().
"""


@ai_capability("propose_deliverable_specs", category="readonly")
@ai_task("deliverable_specs")  # α.172.335 — registro costi AI
def _h_propose_deliverable_specs(db: Session, data: dict) -> dict:
    """Propone spec_json (8 blocchi) per un JobDeliverable a partire da un
    DeliveryTemplate di riferimento.

    Schema `data`:
      - deliverable_id (int) — obbligatorio
      - template_id (int) — obbligatorio (DeliveryTemplate da usare come base)

    Return: {"spec_json": {video_specs, ...}, "message": "..."}
    NON persiste — l'utente salva via PUT /jobs/api/deliverables/{id} con
    spec_json nel form (UI dsmSave).
    """
    from app.models import JobDeliverable, DeliveryTemplate
    import json as _json

    deliv_id = data.get("deliverable_id")
    tpl_id = data.get("template_id")
    if not deliv_id or not tpl_id:
        raise ValueError("deliverable_id e template_id obbligatori")

    d = db.query(JobDeliverable).filter(JobDeliverable.id == int(deliv_id)).first()
    if not d:
        raise ValueError(f"Deliverable {deliv_id} non trovato")
    tpl = db.query(DeliveryTemplate).filter(DeliveryTemplate.id == int(tpl_id)).first()
    if not tpl:
        raise ValueError(f"DeliveryTemplate {tpl_id} non trovato")

    user_id = data.get("_user_id")
    provider = get_provider_for_user(user_id, db) if user_id else get_provider()
    if not provider:
        raise ValueError("Nessun AI provider configurato")

    tpl_blocks = {
        "video_specs": tpl.video_specs or {},
        "audio_specs": tpl.audio_specs or {},
        "text_specs": tpl.text_specs or {},
        "head_format": tpl.head_format or {},
        "textless_format": tpl.textless_format or {},
        "naming_convention": tpl.naming_convention or {},
        "archive_specs": tpl.archive_specs or {},
        "metadata_requirements": tpl.metadata_requirements or {},
    }
    user_prompt = (
        f"Deliverable target:\n"
        f"  - Nome: {d.name}\n"
        f"  - Unit: {d.unit or '—'}\n"
        f"  - Nature: {d.nature.value if d.nature else 'digital'}\n"
        f"  - Note: {d.notes or '—'}\n\n"
        f"DeliveryTemplate di riferimento ({tpl.code} — {tpl.name or ''}):\n"
        f"{_json.dumps(tpl_blocks, indent=2, ensure_ascii=False)[:8000]}\n\n"
        "Adatta gli 8 blocchi al deliverable specifico e produci il JSON."
    )

    try:
        raw = provider.complete(
            DELIVERABLE_SPECS_SYSTEM_PROMPT, user_prompt,
            max_tokens=2000, temperature=0.3,
        )
    except Exception as e:
        raise ValueError(f"Provider AI ha fallito: {e}")

    parsed = safe_json_parse(raw) if raw else None
    if not isinstance(parsed, dict) or "spec_json" not in parsed:
        raise ValueError(
            f"Output AI non parsabile o senza 'spec_json'. Raw (primi 200): {(raw or '')[:200]}"
        )

    spec = parsed["spec_json"]
    n_filled = sum(1 for v in spec.values() if v) if isinstance(spec, dict) else 0
    return {
        "deliverable_id": d.id,
        "template_id": tpl.id,
        "spec_json": spec,
        "message": f"AI ha proposto {n_filled}/8 blocchi tech_specs basati su template {tpl.code}.",
    }


@ai_capability("propose_qc_report_summary")
@ai_task("qc_summary")  # α.172.335 — registro costi AI
def _h_propose_qc_report_summary(db: Session, data: dict) -> dict:
    """Estrae summary AI da un QC report PDF linkato a un deliverable.

    Schema atteso `data`:
      - deliverable_id (int) — obbligatorio
      - asset_id (int) — obbligatorio (Asset linkato come QC report via
        DeliverableAsset.source='qc_report')

    Effetti:
      - Legge file_path dell'Asset, estrae testo PDF
      - Chiama provider AI corrente per riassunto strutturato
      - Salva summary JSON in DeliverableAsset.notes (override se esiste)
      - Ritorna summary + qc_substatus suggerito (passed/rejected)

    NB: handler "readonly" lato DB (scrive solo DeliverableAsset.notes,
    non muta status deliverable). L'utente sceglie se applicare il suggerimento
    via setDeliverableStatus() o qcRejectDeliverable() dal drawer copilot.
    """
    from app.models import DeliverableAsset, JobDeliverable
    from app.services.deliverables_parser import extract_text_from_pdf
    import json as _json
    import os

    deliv_id = data.get("deliverable_id")
    asset_id = data.get("asset_id")
    if not deliv_id or not asset_id:
        raise ValueError("deliverable_id e asset_id obbligatori")

    d = db.query(JobDeliverable).filter(JobDeliverable.id == int(deliv_id)).first()
    if not d:
        raise ValueError(f"Deliverable {deliv_id} non trovato")

    link = db.query(DeliverableAsset).filter(
        DeliverableAsset.job_deliverable_id == int(deliv_id),
        DeliverableAsset.asset_id == int(asset_id),
        DeliverableAsset.source == "qc_report",
    ).first()
    if not link:
        raise ValueError(
            f"Nessun DeliverableAsset(source=qc_report) per deliverable={deliv_id} "
            f"asset={asset_id}"
        )

    asset = db.query(Asset).filter(Asset.id == int(asset_id)).first()
    if not asset or not asset.file_path:
        raise ValueError(f"Asset {asset_id} senza file_path")
    if not os.path.exists(asset.file_path):
        raise ValueError(f"File QC report non trovato su disco: {asset.file_path}")

    # Estrai testo dal PDF
    with open(asset.file_path, "rb") as f:
        file_bytes = f.read()
    pdf_text = extract_text_from_pdf(file_bytes)
    if not pdf_text.strip():
        raise ValueError("Estrazione testo PDF vuota — file corrotto o solo immagini?")

    # Tronca a 12k char per non sforare context window provider
    pdf_text_trunc = pdf_text[:12000]

    # Provider AI corrente (per-utente tramite registry; fallback global)
    user_id = data.get("_user_id")
    provider = get_provider_for_user(user_id, db) if user_id else get_provider()
    if not provider:
        raise ValueError("Nessun AI provider configurato per l'utente")

    user_prompt = (
        f"Deliverable: {d.name}\n"
        f"Unit: {d.unit or '—'} | Qty pianificata: {d.quantity_planned}\n\n"
        f"--- QC REPORT (estratto PDF) ---\n{pdf_text_trunc}\n--- FINE REPORT ---"
    )

    try:
        raw = provider.complete(
            QC_SUMMARY_SYSTEM_PROMPT, user_prompt,
            max_tokens=600, temperature=0.2,
        )
    except Exception as e:
        raise ValueError(f"Provider AI ha fallito: {e}")

    summary = safe_json_parse(raw) if raw else None
    if not isinstance(summary, dict):
        raise ValueError(
            f"Output AI non parsabile come JSON. Raw (primi 200ch): {(raw or '')[:200]}"
        )

    passed = bool(summary.get("passed"))
    issues = summary.get("issues") or []
    notes_txt = (summary.get("notes") or "").strip()

    # Salva summary su DeliverableAsset.notes (testo human-readable)
    badge = "✓ PASS" if passed else "✗ REJECT"
    saved_notes = (
        f"[QC AI summary] {badge}\n"
        f"{notes_txt}\n"
    )
    if issues:
        saved_notes += "Issues:\n  - " + "\n  - ".join(str(i) for i in issues[:5])
    link.notes = saved_notes[:2000]
    db.commit()

    suggested_substatus = "passed" if passed else "rejected"
    return {
        "deliverable_id": d.id,
        "asset_id": asset.id,
        "passed": passed,
        "issues": issues,
        "notes": notes_txt,
        "suggested_qc_substatus": suggested_substatus,
        "message": (
            f"QC report analizzato: {badge}. "
            + (f"{len(issues)} issue rilevate. " if issues else "")
            + f"Suggerimento: setta qc_substatus='{suggested_substatus}'."
        ),
    }
