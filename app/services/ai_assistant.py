"""
Claqo — Assistente AI (pattern "AI propone, utente dispone").

Qui restano: system prompt e contesto pagina, `apply_action` (esecuzione delle
azioni confermate, con permessi), revisione preventivo e lo snapshot del
registro capability (`_ACTION_HANDLERS`).

α.172.337 — gli handler delle capability sono divisi per area in
`app/services/ai_caps/` (commercial, documents, settings_resources, planning,
planning_analysis, planning_bulk, finance, assets, suppliers, filesystem,
billing, hr_jobs, kdm, crm). Questo modulo li importa nello stesso ordine di
prima (stesso ordine di registrazione) e ne ri-esporta tutti i nomi, quindi
`from app.services.ai_assistant import _h_...` continua a funzionare.
Gli strumenti di sola lettura dei dati stanno in `ai_lookup.py`.
"""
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

logger = logging.getLogger(__name__)


# v3.5.0-alpha.66.14.3 — Tenant scope per le query del context AI.
# I router applicano già `tenant_id == current_tenant_id()` ovunque, ma `build_context`
# ignorava questa policy → cross-tenant data leak latente in Fase 7 multi-tenant
# hard. Applicato qui ai modelli che hanno la colonna `tenant_id`.
# Project/Quote/Job/JobCostLine non hanno tenant_id (audit HIGH #1, sarà
# affrontato nel refactor R1 di consolidamento). Per ora restano cross-tenant
# nelle query overview, con un commento esplicito.
# v3.5.0-alpha.66.17.0 (R6) — System prompt + context builder estratti in
# app/services/ai_context.py. Re-export per compatibilita' call site.
from app.services.ai_context import (
    ASSISTANT_SYSTEM_PROMPT,
    _short_money,
    build_context,
    _build_planning_context,
)

# v3.5.0-alpha.66.17.1 (R6) — Legacy parser markdown action estratto in
# app/services/ai_legacy_parser.py. Re-export per compatibilita' call site
# (router/ai.py importa VALID_ACTION_TYPES + extract_proposed_actions).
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
# ── Email extraction guidance ────────────────────────────────
EMAIL_EXTRACTION_GUIDANCE = """\
ESTRAZIONE DA EMAIL (Acquisizioni):
Quando l'utente incolla una conversazione email, estrai le informazioni rilevanti e proponi in UN turno il sottoinsieme pertinente di azioni, collegandole al contesto corrente (trattativa/cliente/progetto se presente):
- propose_activity: registra la comunicazione (type="email", direction inbound/outbound inferita, subject sintetico, body = testo email rilevante, next_action_date se c'è una scadenza).
- propose_contact: se la firma/testo rivela una persona nuova (nome, ruolo, email, telefono).
- update_client: se l'email rivela dati del cliente ESISTENTE (P.IVA, sede, sito, PEC, referente). NON inventare dati assenti.
- propose_acquisition_stage: se l'intento implica un avanzamento (es. brief ricevuto→qualified, discussione prezzo→negotiation) + next_action.
Non cercare sul web automaticamente: se utile, suggerisci all'utente il pulsante "Cerca sul web".
Regola: proponi solo ciò che è effettivamente nell'email; non inventare recapiti o P.IVA."""

# ── Chat principale ─────────────────────────────────────────

_WEEKDAYS_IT = ("lunedì", "martedì", "mercoledì", "giovedì", "venerdì", "sabato", "domenica")


def _session_footer(user) -> str:
    from datetime import date as _date
    today = _date.today()
    who = ""
    if user is not None:
        role = getattr(getattr(user, "role_obj", None), "name", None) or getattr(getattr(user, "role", None), "value", None) or ""
        who = f"Utente: {getattr(user, 'full_name', '') or getattr(user, 'email', '')}" + (f" ({role})" if role else "") + ". "
    return f"{who}Data di oggi: {_WEEKDAYS_IT[today.weekday()]} {today.isoformat()}."


def with_page_context(content, page_context: str):
    """α.172.333 — Antepone il contesto della pagina al messaggio utente
    (stringa o lista di blocchi, es. con immagini)."""
    if not page_context:
        return content
    block = {"type": "text", "text": f"<contesto_pagina>\n{page_context}\n</contesto_pagina>"}
    if isinstance(content, list):
        return [block, *content]
    return [block, {"type": "text", "text": str(content or "")}]


def build_system_prompt(db: Session, *, use_tools: bool = True,
                        project_id: Optional[int] = None,
                        quote_id: Optional[int] = None,
                        job_id: Optional[int] = None,
                        page: Optional[str] = None,
                        user=None) -> str:
    """System prompt dell'assistente (loop strumenti).

    α.172.333 — prompt stabile per tutta la conversazione: nessun dato
    aziendale (lo leggono gli strumenti di ricerca), il contesto della pagina
    va nel messaggio utente (`with_page_context`). Così cache e blocchi di
    ragionamento restano validi tra i turni.
    α.172.336 — tolto il ramo legacy (`use_tools=False`, schema ```action```
    nel prompt): tutti i provider usano gli strumenti. Parametri di pagina
    mantenuti per compatibilità dei chiamanti.
    """
    from app.services.ai_tools import ASSISTANT_SYSTEM_PROMPT_TOOLS as base
    return base + "\n\n" + EMAIL_EXTRACTION_GUIDANCE + "\n\n" + _session_footer(user)


# ── Applicazione delle azioni proposte ───────────────────────

def apply_action(db: Session, action: AIAction) -> dict:
    """
    Esegue concretamente l'azione approvata dall'utente.
    Ritorna {ok, result} oppure {ok: False, error}.
    Solleva ValueError se il payload è incompleto.

    v3.5.0-alpha.19: gli handler che dichiarano un parametro keyword-only `user`
    (settings registry: read_setting/update_setting) ricevono l'utente che ha
    creato l'action — necessario per i permission check + per le aree
    "self" (preferenze per-utente).
    """
    if action.status != "proposed":
        return {"ok": False, "error": f"Azione in stato {action.status}, non applicabile"}

    payload = json.loads(action.payload) if action.payload else {}
    handler = _ACTION_HANDLERS.get(action.action_type)
    if not handler:
        return {"ok": False, "error": f"Tipo azione non supportato: {action.action_type}"}

    # α.172.329 — permessi dell'utente che ha creato (e applica) l'azione.
    from app.models import User
    from app.services.ai_permissions import allowed, denied_message
    user = db.query(User).filter(User.id == action.user_id).first() if action.user_id else None
    if not allowed(user, action.action_type):
        return {"ok": False, "error": denied_message(user, action.action_type)}

    try:
        import inspect
        sig = inspect.signature(handler)
        kwargs: dict = {}
        if "user" in sig.parameters:
            kwargs["user"] = user
        result = handler(db, payload, **kwargs)
        return {"ok": True, "result": result}
    except Exception as e:
        logger.exception(f"apply_action {action.action_type} fallita")
        return {"ok": False, "error": str(e)}


# Handler concreti ────────────────────────────────────────────

# ── listino, clienti, progetti, preventivi e righe → ai_caps/commercial.py (α.172.337) ──
from app.services.ai_caps.commercial import (  # noqa: E402,F401
    _UPDATE_CLIENT_FIELDS,
    _coerce_price,
    _h_propose_client,
    _h_propose_client_work,
    _h_propose_new_item_and_line,
    _h_propose_price_item,
    _h_propose_project,
    _h_propose_project_metadata,
    _h_propose_quote,
    _h_propose_quote_line,
    _h_update_client,
    _h_update_quote,
    _next_quote_number,
    _resolve_project,
    _resolve_quote,
)

# ── ricerca web, specifiche di consegna, riepilogo QC → ai_caps/documents.py (α.172.337) ──
from app.services.ai_caps.documents import (  # noqa: E402,F401
    DELIVERABLE_SPECS_SYSTEM_PROMPT,
    QC_SUMMARY_SYSTEM_PROMPT,
    _h_propose_deliverable_specs,
    _h_propose_qc_report_summary,
    _h_web_search,
)

# ── impostazioni (registro) e risorse → ai_caps/settings_resources.py (α.172.337) ──
from app.services.ai_caps.settings_resources import (  # noqa: E402,F401
    _h_list_settings_schemas,
    _h_propose_resource,
    _h_read_setting,
    _h_update_setting,
)

# ── booking: crea, sposta, ridimensiona, dividi, elimina → ai_caps/planning.py (α.172.337) ──
from app.services.ai_caps.planning import (  # noqa: E402,F401
    _assert_jcl_not_locked,
    _assert_no_blocking_slice,
    _h_propose_booking,
    _h_propose_delete_booking,
    _h_propose_move_booking,
    _h_propose_resize_booking,
    _h_propose_split_booking,
    _resolve_booking_for_planning,
)

# ── conflitti, slot liberi, ricorrenze → ai_caps/planning_analysis.py (α.172.337) ──
from app.services.ai_caps.planning_analysis import (  # noqa: E402,F401
    _h_analyze_conflicts,
    _h_check_recurring_booking_collisions,
    _h_compute_recurring_date_range,
    _h_find_free_slots,
)

# ── booking ricorrenti e operazioni in blocco → ai_caps/planning_bulk.py (α.172.337) ──
from app.services.ai_caps.planning_bulk import (  # noqa: E402,F401
    _h_propose_bulk_booking_status_change,
    _h_propose_bulk_delete_booking,
    _h_propose_bulk_move,
    _h_propose_bulk_split_booking,
    _h_propose_recurring_bookings,
    _resolve_bookings_for_bulk,
)

# ── finanza progetto, preventivo da capitolato → ai_caps/finance.py (α.172.337) ──
from app.services.ai_caps.finance import (  # noqa: E402,F401
    _h_propose_quote_from_template,
    _h_query_project_finance,
)

# ── magazzino fisico e movimenti → ai_caps/assets.py (α.172.337) ──
from app.services.ai_caps.assets import (  # noqa: E402,F401
    _h_propose_asset_movement,
    _h_query_asset_contents,
    _h_query_physical_assets,
)

# ── fornitori e fatture passive (lettura), invio fattura → ai_caps/suppliers.py (α.172.337) ──
from app.services.ai_caps.suppliers import (  # noqa: E402,F401
    _h_propose_send_invoice_email,
    _h_query_supplier_invoices,
    _h_query_suppliers,
)

# ── libreria file → ai_caps/filesystem.py (α.172.337) ──
from app.services.ai_caps.filesystem import (  # noqa: E402,F401
    _h_query_filesystem,
    _human_size,
)

# ── fornitori, fatture passive, fatturazione, phantom → ai_caps/billing.py (α.172.337) ──
from app.services.ai_caps.billing import (  # noqa: E402,F401
    _h_propose_merge_phantom,
    _h_propose_promote_phantom,
    _h_propose_supplier,
    _h_propose_supplier_invoice,
    _h_propose_transmit_to_billing,
)

# ── HR, righe preventivo, consegne del job → ai_caps/hr_jobs.py (α.172.337) ──
from app.services.ai_caps.hr_jobs import (  # noqa: E402,F401
    _h_propose_ccnl_params,
    _h_propose_holiday_set,
    _h_propose_rename_deliverables,
    _h_read_job_deliverables,
    _h_read_quote_lines,
)

# ── server cinema e KDM, allineamento tipi azione → ai_caps/kdm.py (α.172.337) ──
from app.services.ai_caps.kdm import (  # noqa: E402,F401
    _h_propose_cinema_server,
    _h_propose_kdm_request,
    _sync_legacy_parser_action_types,
)

# ── acquisizioni, contatti, calendario → ai_caps/crm.py (α.172.337) ──
from app.services.ai_caps.crm import (  # noqa: E402,F401
    _h_propose_acquisition,
    _h_propose_acquisition_stage,
    _h_propose_activity,
    _h_propose_calendar_event,
    _h_propose_contact,
)

# ── Review quotazione (legacy, immutato funzionalmente) ──────

REVIEW_SYSTEM_PROMPT = """Sei un senior producer di postproduzione. Analizza una quotazione e dai 3-5 osservazioni concrete sul suo contenuto.

Focus su:
- Voci sospette mancanti per il tipo di progetto
- Quantità che sembrano sotto/sovrastimate
- Mix di prezzi list/average/low poco coerente
- Rischi di sforamento identificabili
- Ottimizzazioni possibili sullo sconto pacchetto

Formato output: lista di osservazioni in markdown. Una osservazione per riga, inizia ognuna con un'icona pertinente (! per rischio, * per suggerimento, + per conferma positiva).

Sii schietto e concreto. Meglio 3 osservazioni utili che 10 generiche."""


@ai_task("quote_review")  # α.172.335 — registro costi AI
def review_quote(db: Session, quote_id: int, user_id: Optional[int] = None) -> Optional[str]:
    provider = get_provider_for_user(user_id, db)
    if not provider:
        return None
    q = db.query(Quote).filter(Quote.id == quote_id, Quote.tenant_id == current_tenant_id()).first()
    if not q:
        return None
    from app.models import User as _User
    _u = db.query(_User).filter(_User.id == user_id).first() if user_id else None
    context = build_context(db, project_id=q.project_id, quote_id=q.id, user=_u)
    user_prompt = f"Ecco la quotazione da analizzare:\n\n{context}\n\nFornisci la tua review."
    try:
        return provider.complete(REVIEW_SYSTEM_PROMPT, user_prompt,
                                 max_tokens=1500, temperature=0.4)
    except Exception as e:
        logger.error(f"Quote review failed: {e}")
        return None


# ── Snapshot registry (DOPO tutti i @ai_capability del modulo) ──────
# α.172.240: derivato in fondo così include TUTTI gli handler, anche quelli
# definiti dopo la posizione storica dello snapshot. `_ACTION_HANDLERS` è
# consumato solo lazily da `apply_action`; `VALID_ACTION_TYPES` legacy viene
# sincronizzato con il set completo per il path markdown (Ollama/Perplexity).
from app.services import ai_lookup as _ai_lookup  # noqa: E402,F401 — α.172.333: registra gli strumenti di ricerca
from app.services import ai_insights as _ai_insights  # noqa: E402,F401 — α.172.340: letture fase 3
from app.services import ai_mam as _ai_mam  # noqa: E402,F401 — α.172.341: archivio supporti (MAM)
from app.services import ai_post_plan as _ai_post_plan  # noqa: E402,F401 — α.172.342: piani di post
from app.services import ai_brief as _ai_brief  # noqa: E402,F401 — α.172.343: riepilogo del mattino
from app.services import ai_cost_review as _ai_cost_review  # noqa: E402,F401 — α.172.344: commento report costi
from app.services import ai_milestones as _ai_milestones  # noqa: E402,F401 — α.172.345: milestone nel calendario
from app.services import ai_mail as _ai_mail  # noqa: E402,F401 — α.172.346: lettura posta
from app.services import ai_quote_draft as _ai_quote_draft  # noqa: E402,F401 — α.172.346: preventivo da capitolato
from app.services import ai_mail_booking as _ai_mail_booking  # noqa: E402,F401 — α.172.347: booking da email
from app.services import ai_kdm_booking as _ai_kdm_booking  # noqa: E402,F401 — α.172.348: prenotazione KDM
_ACTION_HANDLERS = _registry_get_handlers()
_sync_legacy_parser_action_types()
