"""
MediaFlow — AI Assistant (copilot context-aware con pattern AI propone, utente dispone)

Ogni risposta dell'AI può contenere:
- testo libero in markdown (mostrato all'utente nel drawer chat)
- una o più "proposed actions" in blocchi ```action ...``` JSON, che il backend
  estrae, valida, salva come AIAction in DB e restituisce al frontend per conferma.

Capability mutation supportate (lista canonica in `_ACTION_HANDLERS`):
- propose_price_item       — proporre nuova voce di listino
- propose_client           — proporre creazione cliente
- propose_project          — proporre creazione progetto
- propose_project_metadata — aggiornare metadata progetto
- propose_quote            — proporre quotazione (con righe inline opt)
- update_quote             — aggiornare quote esistente
- propose_quote_line       — proporre riga su quote attiva
- propose_new_item_and_line — voce listino + riga quote in singola transazione
- propose_resource         — proporre nuova risorsa (α.33)
- propose_booking          — proporre booking con N risorse
- web_search               — Tavily (read-only)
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


def build_system_prompt(db: Session, *, use_tools: bool,
                        project_id: Optional[int] = None,
                        quote_id: Optional[int] = None,
                        job_id: Optional[int] = None,
                        page: Optional[str] = None,
                        user=None) -> str:
    """Costruisce il system prompt + sezione contesto.

    α.172.329: `user` decide importi/prezzi visibili nel contesto.

    Quando `use_tools=True` (provider con tool_use nativo) usa la versione slim
    `ASSISTANT_SYSTEM_PROMPT_TOOLS` di `ai_tools` (niente schema action inline).
    Altrimenti usa `ASSISTANT_SYSTEM_PROMPT` legacy con tutto lo schema.
    """
    if use_tools:
        # α.172.333 — prompt stabile per tutta la conversazione: nessun dato
        # aziendale (lo leggono gli strumenti di ricerca), il contesto della
        # pagina va nel messaggio utente (`with_page_context`). Così cache e
        # blocchi di ragionamento restano validi tra i turni.
        from app.services.ai_tools import ASSISTANT_SYSTEM_PROMPT_TOOLS as base
        return base + "\n\n" + EMAIL_EXTRACTION_GUIDANCE + "\n\n" + _session_footer(user)
    else:
        base = ASSISTANT_SYSTEM_PROMPT
    context = build_context(db, project_id, quote_id, job_id, page=page, user=user) if db is not None else ""
    if context:
        result = base + f"\n\n━━━ CONTESTO ATTUALE ━━━\n{context}"
    else:
        result = base
    return result + "\n\n" + EMAIL_EXTRACTION_GUIDANCE


@ai_task("copilot_legacy")  # α.172.335 — registro costi AI
def chat_with_assistant(db: Session,
                        messages: list[dict],
                        user_id: Optional[int] = None,
                        project_id: Optional[int] = None,
                        quote_id: Optional[int] = None,
                        job_id: Optional[int] = None,
                        page: Optional[str] = None) -> dict:
    """
    Chat multi-turn con l'assistente — path LEGACY (markdown ```action```).
    Usato per provider che non supportano tool_use nativo (Ollama/Perplexity)
    o come fallback.

    Ritorna dict {reply, actions, error}.
    Le azioni proposte NON sono ancora salvate nel DB: lo fa il router.
    """
    provider = get_provider_for_user(user_id, db)
    if not provider:
        return {
            "reply": "AI non configurata. Vai in Impostazioni → tab AI per scegliere e attivare un provider.",
            "actions": [],
            "error": "provider_disabled",
        }

    from app.models import User as _User
    _u = db.query(_User).filter(_User.id == user_id).first() if user_id else None
    system = build_system_prompt(db, use_tools=False, project_id=project_id,
                                 quote_id=quote_id, job_id=job_id, page=page, user=_u)

    try:
        # α.172.146 — era 2000: i blocchi ```action (propose_quote multi-riga)
        # venivano troncati a metà JSON ("mi sono bloccato a metà del blocco").
        raw_reply = provider.chat(messages, system=system, max_tokens=8000, temperature=0.5) or ""
    except Exception as e:
        logger.error(f"Assistant chat failed: {e}")
        return {
            "reply": f"Errore comunicazione con l'AI: {str(e)[:200]}",
            "actions": [],
            "error": "provider_error",
        }

    cleaned, actions = extract_proposed_actions(raw_reply)
    return {"reply": cleaned or raw_reply, "actions": actions, "error": None}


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

def _coerce_price(v, *, field: str = "price_list", required: bool = False) -> float:
    """Coerce prezzo da JSON AI in float. Tollera "150", "150,00", "€ 150".
    Errore CHIARO se non numerico: il modello a volte confonde price_list con
    un id/PK o ci mette una stringa (α.172.146)."""
    if v in (None, ""):
        if required:
            raise ValueError(f"Manca '{field}' (prezzo unitario, NUMERO es. 150)")
        return 0.0
    try:
        return float(str(v).replace("€", "").replace(",", ".").strip())
    except (ValueError, TypeError):
        raise ValueError(
            f"'{field}' dev'essere un NUMERO (es. 150 = 150€/unità), non '{v}'. "
            f"Nota: price_list è il prezzo unitario di listino, NON un id/PK."
        )


@ai_capability("propose_price_item")   # α.172.329: era sopra _coerce_price (handler sbagliato)
def _h_propose_price_item(db: Session, data: dict) -> dict:
    name = (data.get("name") or "").strip()
    if not name:
        raise ValueError("Manca 'name'")
    cat_name = (data.get("category_name") or "").strip()
    if not cat_name:
        raise ValueError("Manca 'category_name' (la categoria è obbligatoria)")
    cat = db.query(PriceCategory).filter(PriceCategory.name == cat_name).first()
    if not cat:
        cat = PriceCategory(name=cat_name)
        db.add(cat); db.flush()
    category_id = cat.id
    dept_id = None
    dept_name = (data.get("department_name") or "").strip()
    if dept_name:
        d = db.query(Department).filter(Department.name == dept_name).first()
        if d:
            dept_id = d.id
    price = _coerce_price(data.get("price_list"))
    item = PriceItem(
        name=name,
        description=data.get("description"),
        unit=data.get("unit") or "day",
        price_list=price,
        price_average=price,
        price_low=price,
        category_id=category_id,
        department_id=dept_id,
        keywords=data.get("keywords") or [],
        is_active=True,
    )
    db.add(item); db.flush()
    return {"created": True, "price_item_id": item.id, "name": item.name,
            "category": cat.name, "unit": item.unit, "price_list": item.price_list,
            "message": f"Voce listino '{item.name}' creata con id={item.id} (categoria {cat.name}, {item.unit}, prezzo €{item.price_list:.2f}/unità)."}


_UPDATE_CLIENT_FIELDS = (
    "name", "legal_form", "contact_name", "contact_role", "contact_email",
    "contact_phone", "admin_email", "vat_number", "tax_code", "sdi_code",
    "pec", "address", "city", "country", "zip_code", "province", "website",
    "industry", "company_size", "founded_year", "notes",
)


@ai_capability("update_client")
def _h_update_client(db: Session, data: dict) -> dict:
    cid = data.get("client_id")
    if not cid:
        raise ValueError("Manca 'client_id'")
    c = db.query(Client).filter(Client.id == cid,
                                Client.tenant_id == current_tenant_id()).first()
    if not c:
        raise ValueError(f"Cliente {cid} non trovato")
    changed = []
    for f in _UPDATE_CLIENT_FIELDS:
        if f in data and data[f] is not None and str(data[f]).strip() != "":
            setattr(c, f, data[f]); changed.append(f)
    db.flush()
    return {"updated": True, "client_id": c.id, "changed_fields": changed,
            "message": f"Cliente '{c.name}': aggiornati {', '.join(changed) or 'nessun campo'}."}


@ai_capability("propose_client")
def _h_propose_client(db: Session, data: dict) -> dict:
    name = (data.get("name") or "").strip()
    if not name:
        raise ValueError("Manca 'name'")
    # accetta sia campi dello schema (contact_email/phone) che alias comuni
    email = data.get("contact_email") or data.get("email")
    phone = data.get("contact_phone") or data.get("phone")
    c = Client(
        name=name,
        contact_name=data.get("contact_name"),
        contact_email=email,
        contact_phone=phone,
        vat_number=data.get("vat_number"),
        address=data.get("address"),
        city=data.get("city"),
        country=data.get("country"),
        website=data.get("website"),
        notes=data.get("notes"),
    )
    db.add(c); db.flush()
    return {"created": True, "client_id": c.id, "name": c.name,
            "message": f"Cliente '{c.name}' creato con id={c.id}."}


@ai_capability("propose_client_work")
def _h_propose_client_work(db: Session, data: dict) -> dict:
    import json as _json
    from app.context import current_tenant_id
    from app.models.models import ClientWork
    cid = data.get("client_id")
    title = (data.get("title") or "").strip()
    if not cid:
        raise ValueError("Manca 'client_id'")
    if not title:
        raise ValueError("Manca 'title'")
    tid = current_tenant_id()
    c = db.query(Client).filter(Client.id == cid,
                                Client.tenant_id == tid).first()
    if not c:
        raise ValueError(f"Cliente {cid} non trovato")
    sources = data.get("sources")
    sources_json = _json.dumps(sources) if sources else None
    w = ClientWork(
        tenant_id=tid,
        client_id=cid,
        title=title,
        year=data.get("year"),
        kind=data.get("kind"),
        our_role=data.get("our_role"),
        director=data.get("director"),
        country=data.get("country"),
        notes=data.get("notes"),
        sources_json=sources_json,
        ai_imported=True,
    )
    db.add(w); db.flush()
    return {"created": True, "client_work_id": w.id,
            "message": f"Filmografia: '{title}' aggiunta al cliente {cid}."}


def _resolve_project(db: Session, data: dict) -> Project:
    """Risolve un progetto da `project_id` (numero PK) o `code` (stringa)."""
    pid = data.get("project_id")
    if isinstance(pid, int) or (isinstance(pid, str) and pid.isdigit()):
        p = db.query(Project).filter(Project.id == int(pid)).first()
        if p:
            return p
    code = data.get("code") or (pid if isinstance(pid, str) else None)
    if code:
        p = db.query(Project).filter(Project.code == code).first()
        if p:
            return p
    raise ValueError(f"Progetto non trovato (project_id={pid!r}, code={code!r}). "
                     f"Usa il PK numerico o il code esatto.")


def _resolve_quote(db: Session, data: dict) -> Quote:
    """Risolve una quote da `quote_id` (PK) o `quote_number` (stringa)."""
    qid = data.get("quote_id")
    if isinstance(qid, int) or (isinstance(qid, str) and qid.isdigit()):
        q = db.query(Quote).filter(Quote.id == int(qid)).first()
        if q:
            return q
    number = data.get("quote_number") or (qid if isinstance(qid, str) else None)
    if number:
        q = db.query(Quote).filter(Quote.number == number).first()
        if q:
            return q
    raise ValueError(f"Quote non trovata (quote_id={qid!r}, quote_number={number!r}).")


@ai_capability("propose_project")
def _h_propose_project(db: Session, data: dict) -> dict:
    code = (data.get("code") or "").strip()
    title = (data.get("title") or "").strip()
    if not code:
        raise ValueError("Manca 'code'")
    if not title:
        raise ValueError("Manca 'title'")
    if db.query(Project).filter(Project.code == code).first():
        raise ValueError(f"Esiste già un progetto con code '{code}'")

    # Risolvi cliente: client_id (PK) o client_name (stringa)
    client_id = data.get("client_id")
    client = None
    if isinstance(client_id, int) or (isinstance(client_id, str) and str(client_id).isdigit()):
        client = db.query(Client).filter(Client.id == int(client_id)).first()
    if client is None:
        client_name = (data.get("client_name") or "").strip()
        if client_name:
            client = db.query(Client).filter(Client.name == client_name).first()
            if not client:
                raise ValueError(f"Cliente '{client_name}' non trovato. Crealo prima.")
    if client is None:
        raise ValueError("Specifica 'client_id' (PK) o 'client_name' (esistente).")

    p = Project(
        code=code, title=title, client_id=client.id,
        project_type=data.get("project_type"),
        episodes_count=data.get("episodes_count"),
        length_minutes=data.get("length_minutes"),
        fps=str(data["fps"]) if data.get("fps") is not None else None,
        shooting_format=data.get("shooting_format"),
        delivery_format=data.get("delivery_format"),
        director=data.get("director"),
        description=data.get("description"),
    )
    db.add(p); db.flush()
    return {"created": True, "project_id": p.id, "code": p.code, "title": p.title,
            "client": client.name,
            "message": f"Progetto '{p.code}' ({p.title}) creato con id={p.id} per cliente {client.name}."}


def _next_quote_number(db: Session, project=None) -> str:
    """Genera il prossimo numero quote rispettando la NumberingConfig del tenant.

    v3.5.0-alpha.172.82: passato da pattern hardcoded `Q-{year}-NNN` a
    `gen_doc_code(db, 'quote', ...)` che legge la naming convention configurata
    in /settings → Naming conventions (pattern, reset_yearly, project_code,
    client_code). Allinea il path AI con quello manual UI.

    v3.5.0-alpha.172.97: folder-view → suffix `-v1` su ogni quote nuova.
    """
    from app.services.numbering import gen_doc_code, with_v1_suffix
    from app.context import current_tenant_id
    project_code = project.code if project else None
    # v3.5.0-alpha.172.85 fix: Client non ha attributo `code`. Usa name
    # sanitizzato (no spazi, primi 12 char uppercase) come placeholder.
    client_code = None
    if project and getattr(project, "client_id", None):
        from app.models import Client as _Client
        cli = db.query(_Client).filter(_Client.id == project.client_id).first()
        if cli and cli.name:
            import re as _re
            client_code = _re.sub(r"\s+", "", cli.name)[:12].upper() or None
    code, _seq = gen_doc_code(
        db, "quote", tenant_id=current_tenant_id(),
        project_code=project_code, client_code=client_code,
    )
    return with_v1_suffix(code)


@ai_capability("propose_quote")
def _h_propose_quote(db: Session, data: dict) -> dict:
    """
    Crea una quote. Se data['lines'] è una lista, crea anche le righe in transazione.
    Defaults intelligenti:
      - number: auto-generato Q-{anno}-NNN se non specificato
      - title: titolo del progetto se non specificato
      - issue_date: oggi se non specificato
      - valid_until: issue_date+14 giorni (2 settimane) se non specificato
    """
    from datetime import date as date_type, timedelta
    from app.models import QuoteLine, PriceLevel
    from app.routers.quotes import _recalc_quote

    # Risolvi progetto: project_id o project_code
    pid = data.get("project_id")
    project = None
    if isinstance(pid, int) or (isinstance(pid, str) and str(pid).isdigit()):
        project = db.query(Project).filter(Project.id == int(pid)).first()
    if project is None:
        pcode = (data.get("project_code") or "").strip()
        if pcode:
            project = db.query(Project).filter(Project.code == pcode).first()
            if not project:
                raise ValueError(
                    f"Progetto con code '{pcode}' non trovato. "
                    "Crea prima il progetto, oppure usa il code di uno esistente."
                )
    if project is None:
        raise ValueError("Specifica 'project_id' (PK numerico) o 'project_code' (stringa).")

    # number: auto se mancante (bypass soft-delete: quote in cestino occupano il number)
    number = (data.get("number") or "").strip()
    if not number:
        number = _next_quote_number(db, project=project)
    elif (db.query(Quote)
            .execution_options(include_deleted=True)
            .filter(Quote.number == number).first()):
        raise ValueError(f"Esiste già una quote con number '{number}' (eventualmente nel cestino)")

    # title: fallback al titolo del progetto
    title = (data.get("title") or "").strip() or project.title

    # date: oggi e +30gg di default
    today = date_type.today()
    issue_raw = data.get("issue_date")
    try:
        issue_date = date_type.fromisoformat(issue_raw) if issue_raw else today
    except (ValueError, TypeError):
        issue_date = today
    # Se l'AI mette una data nel passato (allucinazione) la sovrascriviamo a oggi
    if issue_date.year < today.year - 1:
        issue_date = today

    # v3.5.0-alpha.172.140 — Validità default 2 settimane (allineato a create_quote).
    valid_raw = data.get("valid_until")
    try:
        valid_until = date_type.fromisoformat(valid_raw) if valid_raw else issue_date + timedelta(days=14)
    except (ValueError, TypeError):
        valid_until = issue_date + timedelta(days=14)
    if valid_until <= issue_date:
        valid_until = issue_date + timedelta(days=14)

    q = Quote(
        number=number, title=title,
        project_id=project.id, client_id=project.client_id,
        issue_date=issue_date, valid_until=valid_until,
        vat_rate=float(data.get("vat_rate", 22.0)),
    )
    db.add(q); db.flush()

    # Righe opzionali (transazione: se una fallisce, rollback dell'intera quote)
    lines_data = data.get("lines") or []
    created_lines = []
    if lines_data:
        for i, ld in enumerate(lines_data):
            qty = float(ld.get("quantity") or 1)
            section = (ld.get("section") or "A").strip()[:1].upper() or "A"

            # Risolvi price_item_id se presente, e usa il listino come default
            # per description / unit / unit_price quando l'AI non li ha forniti.
            pi = None
            pi_id_raw = ld.get("price_item_id")
            if isinstance(pi_id_raw, int) or (isinstance(pi_id_raw, str) and str(pi_id_raw).isdigit()):
                pi = db.query(PriceItem).filter(PriceItem.id == int(pi_id_raw)).first()
                if not pi:
                    raise ValueError(f"Riga #{i+1}: price_item_id={pi_id_raw} non trovato in listino.")

            description = (ld.get("description") or "").strip() or (pi.name if pi else "")
            if not description:
                raise ValueError(f"Riga #{i+1}: manca 'description' (e nessun price_item_id da cui ereditarla).")

            raw_unit = (ld.get("unit") or "").strip()
            unit = raw_unit or (pi.unit if pi else "day")
            if unit not in ("day", "turno", "hour", "hr", "flat"):
                unit = pi.unit if pi else "day"

            raw_price = ld.get("unit_price")
            if raw_price in (None, ""):
                price = float(pi.price_list) if pi else 0.0
            else:
                price = float(raw_price)

            # detail: usa valore esplicito del payload; se assente eredita da
            # PriceItem.description (stesso comportamento del picker manuale α.172.146).
            detail = (ld.get("detail") or "").strip() or (
                (pi.description or "").strip() if pi else ""
            ) or None

            line = QuoteLine(
                quote_id=q.id,
                section=section,
                position=ld.get("position") or f"{section}.{i+1}",
                description=description,
                detail=detail,
                quantity=qty,
                unit=unit,
                price_level=PriceLevel.list_price,
                unit_price=price,
                total=round(qty * price, 2),
                sort_order=(i + 1) * 10,
                price_item_id=pi.id if pi else None,
            )
            db.add(line); db.flush()
            created_lines.append({
                "description":   description,
                "qty":           qty,
                "unit":          unit,
                "total":         line.total,
                "price_item_id": pi.id if pi else None,
            })
        # Ricalcola totali quote
        q = db.query(Quote).filter(Quote.id == q.id).first()
        _recalc_quote(q)

    return {
        "created": True,
        "quote_id": q.id,
        "number": q.number,
        "title": q.title,
        "project_code": project.code,
        "issue_date": issue_date.isoformat(),
        "lines_count": len(created_lines),
        "lines": created_lines,
        "total_after_discount": q.total_after_discount,
        "message": f"Quotazione {q.number} creata con id={q.id} per progetto {project.code} ({len(created_lines)} righe, totale netto €{q.total_after_discount:.2f}).",
    }


@ai_capability("update_quote")
def _h_update_quote(db: Session, data: dict) -> dict:
    """v3.5.0-alpha.14: modifica i metadata di una quote esistente.
    Permette: title, issue_date, valid_until, vat_rate, package_discount, notes,
    payment_terms, status (con validazione transitions).
    Quote in cestino o sostituita non sono modificabili (status=superseded blocca).
    """
    from datetime import date as date_type
    from app.routers.quotes import _recalc_quote

    qid = data.get("quote_id")
    qnum = (data.get("quote_number") or "").strip()
    q = None
    if isinstance(qid, int) or (isinstance(qid, str) and str(qid).isdigit()):
        q = db.query(Quote).filter(Quote.id == int(qid)).first()
    if q is None and qnum:
        q = db.query(Quote).filter(Quote.number == qnum).first()
    if q is None:
        raise ValueError("Specifica `quote_id` (PK) o `quote_number` (es. 'Q-2026-001').")

    # Status superseded → bloccare (è una versione storica di un altro)
    status_v = q.status.value if hasattr(q.status, "value") else str(q.status)
    if status_v == "superseded":
        raise ValueError(f"Quote {q.number} è 'superseded' (sostituita) — non modificabile.")

    changed = []
    if data.get("title") and data["title"].strip():
        q.title = data["title"].strip(); changed.append("title")
    if data.get("notes") is not None:
        q.notes = data["notes"]; changed.append("notes")
    if data.get("payment_terms") is not None:
        q.payment_terms = data["payment_terms"]; changed.append("payment_terms")
    if data.get("vat_rate") is not None:
        q.vat_rate = float(data["vat_rate"]); changed.append("vat_rate")
    if data.get("package_discount") is not None:
        # Convenzione UI: discount positivo (0..1); in DB lo stocchiamo negativo
        pd = float(data["package_discount"])
        if pd > 1: pd = pd / 100.0  # accetta sia "0.1" sia "10"
        q.package_discount = -abs(pd) if pd > 0 else 0.0
        changed.append("package_discount")
    for date_field in ("issue_date", "valid_until"):
        raw = data.get(date_field)
        if raw:
            try:
                setattr(q, date_field, date_type.fromisoformat(raw))
                changed.append(date_field)
            except (ValueError, TypeError):
                raise ValueError(f"{date_field} non è una data ISO valida (atteso YYYY-MM-DD).")

    if not changed:
        raise ValueError("Nessun campo modificabile passato. Usa title/notes/vat_rate/package_discount/issue_date/valid_until/payment_terms.")

    _recalc_quote(q)
    db.flush()
    return {
        "updated": True,
        "quote_id": q.id,
        "number": q.number,
        "title": q.title,
        "fields_changed": changed,
        "total_after_discount": q.total_after_discount,
        "message": f"Quotazione {q.number} aggiornata ({', '.join(changed)}). Totale netto: €{q.total_after_discount:.2f}.",
    }


@ai_capability("propose_quote_line")
def _h_propose_quote_line(db: Session, data: dict) -> dict:
    """Aggiunge una riga a una quote esistente.

    Se `price_item_id` è valorizzato: lega la riga al listino e usa
    `price_item.price_list` come `unit_price` di default (sovrascrivibile).
    Se mancante: voce libera (storico).
    """
    from app.models import QuoteLine, PriceLevel
    q = _resolve_quote(db, data)
    qty = float(data.get("quantity") or 1)

    # Risolvi eventuale price_item per default su unit_price/unit/description
    price_item_id = data.get("price_item_id")
    pi = None
    if isinstance(price_item_id, int) or (isinstance(price_item_id, str) and str(price_item_id).isdigit()):
        pi = db.query(PriceItem).filter(PriceItem.id == int(price_item_id)).first()
        if not pi:
            raise ValueError(f"price_item_id={price_item_id} non trovato in listino.")

    # unit_price: usa valore esplicito se passato, altrimenti default da listino
    raw_price = data.get("unit_price")
    if raw_price in (None, ""):
        price = float(pi.price_list) if pi else 0.0
    else:
        price = float(raw_price)

    # description e unit: se non passate ma c'è price_item, eredita
    description = data.get("description") or (pi.name if pi else "")
    unit = data.get("unit") or (pi.unit if pi else "day")

    # detail: usa valore esplicito del payload; se assente eredita da
    # PriceItem.description (stesso comportamento del picker manuale α.172.146).
    detail = (data.get("detail") or "").strip() or (
        (pi.description or "").strip() if pi else ""
    ) or None

    line = QuoteLine(
        quote_id=q.id,
        section=data.get("section") or "A",
        position=data.get("position") or f"A.{len(q.lines)+1}",
        description=description,
        detail=detail,
        quantity=qty,
        unit=unit,
        price_level=PriceLevel.list_price,
        unit_price=price,
        total=round(qty * price, 2),
        sort_order=(len(q.lines) + 1) * 10,
        price_item_id=pi.id if pi else None,
    )
    db.add(line); db.flush()
    from app.routers.quotes import _recalc_quote
    _recalc_quote(q)
    return {
        "created": True,
        "quote_line_id": line.id, "quote_id": q.id,
        "total": line.total,
        "price_item_id": pi.id if pi else None,
        "price_item_name": pi.name if pi else None,
        "message": (f"Riga aggiunta alla quote #{q.id}: {line.description}, "
                    f"qty={line.quantity} {line.unit}, total €{line.total:.2f}."),
    }


@ai_capability("propose_new_item_and_line")
def _h_propose_new_item_and_line(db: Session, data: dict) -> dict:
    """Scenario C — search-first AI fallback.

    In singola transazione:
      1. Crea una nuova `PriceItem` nel listino (richiede category_name)
      2. Crea una `QuoteLine` sulla quote indicata, legata alla voce appena creata

    Schema atteso in `data`:
      - quote_id (PK) o quote_number (stringa)        — obbligatorio
      - name (stringa)                                — obbligatorio (nome voce listino)
      - category_name (stringa)                       — obbligatorio
      - unit ("day"|"hour"|"flat", default "day")
      - price_list (numero)                           — obbligatorio (prezzo listino)
      - quantity (numero, default 1)                  — quantità nella quote
      - description? (alias di name se omesso)
      - keywords? (lista di stringhe, per matching futuro)
      - department_name?
      - section? ("A"|"B"|"C", default "A")
    """
    from app.models import QuoteLine, PriceLevel
    q = _resolve_quote(db, data)

    name = (data.get("name") or "").strip()
    if not name:
        raise ValueError("Manca 'name' (nome voce listino)")
    cat_name = (data.get("category_name") or "").strip()
    if not cat_name:
        raise ValueError("Manca 'category_name' (la categoria è obbligatoria)")
    price = _coerce_price(data.get("price_list"), required=True)

    # Categoria: trova o crea
    cat = db.query(PriceCategory).filter(PriceCategory.name == cat_name).first()
    if not cat:
        cat = PriceCategory(name=cat_name)
        db.add(cat); db.flush()

    # Reparto opzionale
    dept_id = None
    dept_name = (data.get("department_name") or "").strip()
    if dept_name:
        d = db.query(Department).filter(Department.name == dept_name).first()
        if d:
            dept_id = d.id

    unit = data.get("unit") or "day"

    pi = PriceItem(
        name=name,
        description=data.get("description") or name,
        unit=unit,
        price_list=price,
        price_average=price,
        price_low=price,
        category_id=cat.id,
        department_id=dept_id,
        keywords=data.get("keywords") or [],
        is_active=True,
    )
    db.add(pi); db.flush()

    qty = float(data.get("quantity") or 1)
    line = QuoteLine(
        quote_id=q.id,
        section=data.get("section") or "A",
        position=data.get("position") or f"A.{len(q.lines)+1}",
        description=data.get("description") or name,
        quantity=qty,
        unit=unit,
        price_level=PriceLevel.list_price,
        unit_price=price,
        total=round(qty * price, 2),
        sort_order=(len(q.lines) + 1) * 10,
        price_item_id=pi.id,
    )
    db.add(line); db.flush()

    from app.routers.quotes import _recalc_quote
    _recalc_quote(q)
    return {
        "created": True,
        "price_item_id": pi.id, "price_item_name": pi.name, "category": cat.name,
        "quote_line_id": line.id, "quote_id": q.id, "total": line.total,
        "message": (f"Voce listino '{pi.name}' creata e aggiunta alla quote #{q.id} "
                    f"(qty={line.quantity}, total €{line.total:.2f})."),
    }


@ai_capability("propose_project_metadata")
def _h_propose_project_metadata(db: Session, data: dict) -> dict:
    p = _resolve_project(db, data)
    fields = ["episodes_count", "length_minutes", "fps", "shooting_format", "delivery_format", "director"]
    updated = {}
    for f in fields:
        if f in data and data[f] not in (None, ""):
            val = str(data[f]) if f == "fps" else data[f]
            setattr(p, f, val)
            updated[f] = val
    return {"project_id": p.id, "code": p.code, "updated": updated}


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


# ── Settings registry handlers (v3.5.0-alpha.19) ─────────────
# Tre tool generici per scoprire/leggere/modificare qualsiasi area di settings
# registrata in `settings_registry.SCHEMAS`. Sostituiscono l'idea di una
# capability AI per ogni area. Per estendere a una nuova area: aggiungi una
# `SettingsSchema` al registry, niente codice qui da toccare.

@ai_capability("list_settings_schemas")
def _h_list_settings_schemas(db: Session, data: dict) -> dict:
    from app.services.settings_registry import list_schemas
    schemas = list_schemas()
    return {
        "schemas": schemas,
        "message": (
            f"Aree configurabili: {', '.join(s['key'] for s in schemas)}. "
            "Usa read_setting per vedere lo stato corrente di un'area, "
            "update_setting per proporre modifiche."
        ),
    }


@ai_capability("read_setting")
def _h_read_setting(db: Session, data: dict, *, user=None) -> dict:
    from app.services.settings_registry import get_schema
    key = (data.get("key") or "").strip()
    if not key:
        raise ValueError("Manca 'key' (es. 'working_hours', 'tenant_settings')")
    schema = get_schema(key)
    if not schema:
        raise ValueError(f"Schema settings '{key}' non trovato")
    state = schema.read(db, user)
    return {
        "key": key,
        "label": schema.label,
        "permission_required": schema.permission,
        "current": state,
        "fields": [f.to_dict() for f in schema.fields],
    }


@ai_capability("update_setting")
def _h_update_setting(db: Session, data: dict, *, user=None) -> dict:
    from app.services.settings_registry import get_schema, can_user_access
    key = (data.get("key") or "").strip()
    if not key:
        raise ValueError("Manca 'key'")
    patch = data.get("patch") or {}
    if not isinstance(patch, dict) or not patch:
        raise ValueError("'patch' deve essere un dict non vuoto con i campi da modificare")
    schema = get_schema(key)
    if not schema:
        raise ValueError(f"Schema settings '{key}' non trovato")
    if user is not None and not can_user_access(schema, user):
        raise ValueError(
            f"Permesso negato: per modificare '{schema.label}' serve permesso "
            f"'{schema.permission}'"
        )
    result = schema.write(db, user, patch)
    applied = result.get("applied") or {}
    if not applied:
        return {
            "key": key,
            "label": schema.label,
            "applied": {},
            "current": result.get("current"),
            "message": f"Nessuna modifica effettiva su '{schema.label}' (i valori erano già corretti).",
        }
    diff_lines = [f"{k}: {v['old']} → {v['new']}" for k, v in applied.items()]
    return {
        "key": key,
        "label": schema.label,
        "applied": applied,
        "current": result.get("current"),
        "message": f"'{schema.label}' aggiornato. Cambi: " + " · ".join(diff_lines),
    }


@ai_capability("propose_resource")
def _h_propose_resource(db: Session, data: dict) -> dict:
    """Crea una nuova Resource (v3.5.0-alpha.33).

    Risolve il reparto via `department_id` (PK) o `department_name` (match esatto).
    `type` deve essere uno dei ResourceType supportati. Tariffe ignorate se 0/None.
    """
    from app.models import ResourceType
    name = (data.get("name") or "").strip()
    if not name:
        raise ValueError("Manca 'name'")
    type_str = (data.get("type") or "").strip()
    try:
        rtype = ResourceType(type_str)
    except Exception:
        raise ValueError(
            f"'type' non valido: '{type_str}'. Valori ammessi: "
            "person_internal, person_freelance, studio, equipment, software, vehicle."
        )

    # Risolvi reparto: id (PK) o name (string match esatto)
    dept_id = data.get("department_id")
    department = None
    if isinstance(dept_id, int) or (isinstance(dept_id, str) and str(dept_id).isdigit()):
        department = db.query(Department).filter(Department.id == int(dept_id)).first()
    if department is None:
        dept_name = (data.get("department_name") or "").strip()
        if dept_name:
            department = db.query(Department).filter(Department.name == dept_name).first()
            if not department:
                raise ValueError(
                    f"Reparto '{dept_name}' non trovato. Usa il PK numerico o il nome esatto "
                    "(vedi DEPARTMENTS nel contesto)."
                )

    # Tariffe: 0 e None considerati "non noto" → NULL in DB (consistente col modello)
    def _opt_num(key):
        v = data.get(key)
        if v is None: return None
        try:
            n = float(v)
            return n if n > 0 else None
        except Exception:
            return None

    color = (data.get("color") or "").strip() or "#6272f5"
    if not color.startswith("#") or len(color) not in (4, 7):
        color = "#6272f5"

    r = Resource(
        tenant_id=current_tenant_id(),
        name=name,
        type=rtype,
        department_id=(department.id if department else None),
        role=(data.get("role") or None),
        description=(data.get("description") or None),
        daily_rate=_opt_num("daily_rate"),
        hourly_rate=_opt_num("hourly_rate"),
        email=(data.get("email") or None),
        phone=(data.get("phone") or None),
        internal_phone=(data.get("internal_phone") or None),
        color=color,
        is_active=True,
    )
    db.add(r); db.flush()
    return {
        "created": True,
        "resource_id": r.id,
        "name": r.name,
        "type": r.type.value if hasattr(r.type, "value") else r.type,
        "department_id": r.department_id,
        "department_name": (department.name if department else None),
        "message": (
            f"Risorsa '{r.name}' creata"
            + (f" nel reparto {department.name}" if department else "")
            + f" (id={r.id})."
        ),
    }


@ai_capability("propose_booking")
def _h_propose_booking(db: Session, data: dict) -> dict:
    """Crea un Booking con N risorse (E6 v3.4.20).

    Payload atteso:
      {
        "job_id" o "job_code": ...,
        "kind": "project" (default) | "internal_*",
        "job_cost_line_id"?: id lavorazione,
        "notes"?: str,
        "assignments": [
          {"resource_id" o "resource_name": ..., "start_datetime": ISO, "end_datetime": ISO}
        ]
      }
    """
    from app.models import Booking, BookingAssignment, BookingStatus, BookingKind, Resource, Job, JobCostLine
    from datetime import datetime as _dt

    # Risolvi job (per kind=project)
    kind_str = (data.get("kind") or "project").strip()
    try:
        kind = BookingKind(kind_str)
    except Exception:
        kind = BookingKind.project
    job_id = None
    if kind == BookingKind.project:
        job_id = data.get("job_id")
        if not job_id and data.get("job_code"):
            j = db.query(Job).filter(Job.code == data["job_code"]).first()
            if not j:
                raise ValueError(f"Job '{data['job_code']}' non trovato")
            job_id = j.id
        if not job_id:
            raise ValueError("Manca job_id o job_code per kind=project")

    line_id = data.get("job_cost_line_id")
    if line_id:
        line = db.query(JobCostLine).filter(JobCostLine.id == line_id, JobCostLine.tenant_id == current_tenant_id()).first()
        if not line:
            raise ValueError(f"Lavorazione #{line_id} non trovata")
        if line.job_id != job_id:
            raise ValueError("Lavorazione non appartiene al job indicato")

    # Risolvi assignments
    raw_ass = data.get("assignments") or []
    if not isinstance(raw_ass, list) or not raw_ass:
        raise ValueError("Servono almeno 1 risorsa in 'assignments'")
    parsed = []
    for i, a in enumerate(raw_ass):
        rid = a.get("resource_id")
        if not rid and a.get("resource_name"):
            r = db.query(Resource).filter(Resource.name.ilike(a["resource_name"])).first()
            if not r:
                raise ValueError(f"Risorsa '{a['resource_name']}' non trovata")
            rid = r.id
        if not rid:
            raise ValueError(f"assignments[{i}]: serve resource_id o resource_name")
        s = a.get("start_datetime"); e = a.get("end_datetime")
        try:
            sd = _dt.fromisoformat(s) if isinstance(s, str) else s
            ed = _dt.fromisoformat(e) if isinstance(e, str) else e
        except Exception:
            raise ValueError(f"assignments[{i}]: date non valide")
        if not sd or not ed or ed <= sd:
            raise ValueError(f"assignments[{i}]: end_datetime > start_datetime richiesto")
        parsed.append({"resource_id": int(rid), "start_datetime": sd, "end_datetime": ed})

    # Conflict check
    for i, pa in enumerate(parsed):
        c = db.query(BookingAssignment).join(Booking).filter(
            Booking.tenant_id == current_tenant_id(),
            Booking.status != BookingStatus.cancelled,
            BookingAssignment.resource_id == pa["resource_id"],
            BookingAssignment.start_datetime < pa["end_datetime"],
            BookingAssignment.end_datetime > pa["start_datetime"],
        ).first()
        if c:
            raise ValueError(f"Conflitto su risorsa per assignments[{i}]")

    # Crea Booking + assignments
    env_s = min(pa["start_datetime"] for pa in parsed)
    env_e = max(pa["end_datetime"] for pa in parsed)
    from app.models import BookingState
    b = Booking(
        tenant_id=current_tenant_id(),
        job_id=job_id, job_cost_line_id=line_id,
        start_datetime=env_s, end_datetime=env_e,
        status=BookingStatus.tentative, kind=kind,
        notes=data.get("notes"),
        state=BookingState.tentative,  # v3.5.0-alpha.66.5.1: sync state
    )
    db.add(b); db.flush()
    for pa in parsed:
        db.add(BookingAssignment(
            booking_id=b.id, resource_id=pa["resource_id"],
            start_datetime=pa["start_datetime"], end_datetime=pa["end_datetime"],
        ))
    return {"booking_id": b.id, "assignments_count": len(parsed),
            "start": b.start_datetime.isoformat(), "end": b.end_datetime.isoformat()}


# ── v3.5.0-alpha.50: capability planning (move/resize/delete booking esistente) ──

def _assert_jcl_not_locked(db: Session, b: Booking) -> None:
    """v3.5.0-alpha.51.1 fix A2: blocca AI su booking la cui JobCostLine
    è in stato `in_batch` (batch in approvazione, nessuno slice ancora).

    v3.5.0-alpha.59 affinato: per `billed`/`paid` il check granulare è ora
    in `_assert_no_blocking_slice` (basato su JCLBilledSlice + periodo del
    booking). Il blocco JCLBillingStatus resta utile solo per `in_batch`,
    quando il batch è ancora draft/approved e nessuno slice esiste."""
    if not b.job_cost_line_id:
        return
    jcl = db.query(JobCostLine).filter(JobCostLine.id == b.job_cost_line_id).first()
    if not jcl:
        return
    if jcl.billing_status == JCLBillingStatus.in_batch:
        raise ValueError(
            f"Booking #{b.id} non modificabile: la riga di costo (JCL #{jcl.id}) "
            f"è in un BillingBatch in approvazione. Il manager deve prima "
            f"approvare/annullare il batch."
        )


def _assert_no_blocking_slice(db: Session, b: Booking) -> None:
    """v3.5.0-alpha.59: blocca AI su booking dentro periodo già fatturato.
    Stesso check di `app.routers.planning._assert_no_blocking_slice` ma
    solleva ValueError (handler AI traduce in failure card)."""
    from app.services.billing_slice_guard import find_blocking_slice, slice_lock_message
    s = find_blocking_slice(db, b)
    if s is not None:
        raise ValueError(slice_lock_message(s))


def _resolve_booking_for_planning(db: Session, data: dict) -> Booking:
    """Helper comune per move/resize/delete: risolve booking_id obbligatorio."""
    bid = data.get("booking_id")
    if not bid:
        raise ValueError("Manca 'booking_id'")
    try:
        bid = int(bid)
    except (TypeError, ValueError):
        raise ValueError(f"booking_id non numerico: {bid}")
    b = db.query(Booking).filter(
        Booking.id == bid, Booking.tenant_id == current_tenant_id(),
    ).first()
    if not b:
        raise ValueError(f"Booking #{bid} non trovato")
    if b.status == BookingStatus.cancelled:
        raise ValueError(f"Booking #{bid} è già cancellato")
    _assert_jcl_not_locked(db, b)
    _assert_no_blocking_slice(db, b)  # v3.5.0-alpha.59
    return b


@ai_capability("propose_move_booking")
def _h_propose_move_booking(db: Session, data: dict) -> dict:
    """Sposta un booking esistente di un delta temporale, opzionalmente
    cambiando risorsa/risorse degli assignment.

    Payload:
      {
        "booking_id": int (obbligatorio),
        "shift_minutes"?: int (positivo = avanti, negativo = indietro),
        "new_start_date"?: "YYYY-MM-DD" (alternativa: imposta nuova data ancorata
            a min start del booking, sposta TUTTI gli assignment del delta),
        "new_resource_id"?: int (cambia risorsa di TUTTI gli assignment),
        "assignments_remap"?: [{from_resource_id, to_resource_id}, ...] (rimappa
            risorse mantenendo la struttura)
      }
    Almeno uno tra shift_minutes / new_start_date / new_resource_id /
    assignments_remap deve essere fornito.

    Conflict check sui nuovi orari prima di applicare. Atomic.
    """
    from datetime import datetime as _dt, timedelta as _td, date as _d
    b = _resolve_booking_for_planning(db, data)

    shift_min = data.get("shift_minutes")
    new_start_date_str = data.get("new_start_date")
    new_resource_id = data.get("new_resource_id")
    remap_list = data.get("assignments_remap") or []

    if not any([shift_min, new_start_date_str, new_resource_id, remap_list]):
        raise ValueError(
            "Servono almeno uno tra: shift_minutes, new_start_date, "
            "new_resource_id, assignments_remap"
        )

    delta = _td(0)
    if shift_min:
        try:
            delta += _td(minutes=int(shift_min))
        except (TypeError, ValueError):
            raise ValueError(f"shift_minutes non numerico: {shift_min}")
    if new_start_date_str:
        try:
            new_d = _d.fromisoformat(new_start_date_str)
        except Exception:
            raise ValueError(f"new_start_date non valido (atteso YYYY-MM-DD): {new_start_date_str}")
        # Calcola delta giornaliero da min(start) a new_d
        cur_start_date = min(a.start_datetime for a in b.assignments).date()
        delta += _td(days=(new_d - cur_start_date).days)

    # Costruisci remap: from_resource_id → to_resource_id
    remap: dict[int, int] = {}
    if new_resource_id:
        try:
            target = int(new_resource_id)
        except (TypeError, ValueError):
            raise ValueError(f"new_resource_id non numerico: {new_resource_id}")
        # Verifica esistenza
        if not db.query(Resource).filter(Resource.id == target, Resource.tenant_id == current_tenant_id()).first():
            raise ValueError(f"Risorsa #{target} non trovata")
        for a in b.assignments:
            remap[a.id] = target  # qui la chiave è assignment_id (univoca)
    for entry in remap_list:
        try:
            fr = int(entry["from_resource_id"])
            to = int(entry["to_resource_id"])
        except (KeyError, TypeError, ValueError):
            raise ValueError("assignments_remap entry malformato (need from_resource_id, to_resource_id)")
        if not db.query(Resource).filter(Resource.id == to, Resource.tenant_id == current_tenant_id()).first():
            raise ValueError(f"Risorsa #{to} non trovata")
        for a in b.assignments:
            if a.resource_id == fr:
                remap[a.id] = to

    # Calcola nuovi valori per ogni assignment
    new_values = []
    for a in b.assignments:
        ns = a.start_datetime + delta
        ne = a.end_datetime + delta
        nrid = remap.get(a.id, a.resource_id)
        new_values.append((a, ns, ne, nrid))

    # v3.5.0-alpha.66.16.2 — Sprint R4: pre-flight check unificato via
    # booking_mutate.assert_mutation_safe. Sostituisce 2 blocchi inline
    # (conflict check + slice-lock re-check su NEW dates) con 1 chiamata.
    # Solleva BookingConflict / SliceLocked → re-raise come ValueError (la
    # capability AI traduce ValueError in "failure card" UI).
    from app.services.booking_mutate import (
        assert_mutation_safe, BookingConflict, SliceLocked,
        audit_booking_mutation,
    )
    try:
        assert_mutation_safe(db, b, new_values, force_unlock=False)
    except BookingConflict as e:
        raise ValueError(e.message)
    except SliceLocked as e:
        raise ValueError(
            "Move bloccato: " + e.message +
            " — la nuova posizione del booking ricade in periodo già fatturato."
        )

    # Applica
    for a, ns, ne, nrid in new_values:
        a.start_datetime = ns
        a.end_datetime = ne
        a.resource_id = nrid
    # Ricalcola envelope booking
    b.start_datetime = min(a.start_datetime for a in b.assignments)
    b.end_datetime = max(a.end_datetime for a in b.assignments)
    # v3.5.0-alpha.51.1 fix C2: ricomputa la cost line. Se cambiano risorse
    # cross-reparto, il rate effettivo può variare; se il booking è done, le
    # ore stesse spostano `total_accrued`. Allineato a planning.delete_booking.
    try:
        from app.services.cost_line_sync import recompute_for_booking
        recompute_for_booking(db, b)
    except Exception as _e:
        logger.warning(f"recompute_for_booking failed in propose_move_booking: {_e}")
    # Audit log centralizzato via booking_mutate (R4)
    try:
        audit_booking_mutation(
            db, b,
            kind="ai_move",
            summary=f"AI move ({int(delta.total_seconds()/60)}min, "
                    f"{sum(1 for a in b.assignments if a.id in remap)} risorse rimappate)",
            payload={
                "delta_minutes": int(delta.total_seconds()/60),
                "resources_changed": sum(1 for a in b.assignments if a.id in remap),
            },
        )
    except Exception:
        pass
    return {
        "booking_id": b.id,
        "assignments_count": len(b.assignments),
        "new_start": b.start_datetime.isoformat(),
        "new_end": b.end_datetime.isoformat(),
        "shifted_minutes": int(delta.total_seconds() / 60),
        "resources_changed": sum(1 for a in b.assignments if a.id in remap),
    }


@ai_capability("propose_resize_booking")
def _h_propose_resize_booking(db: Session, data: dict) -> dict:
    """Cambia la durata di un booking modificando end (o start) di tutti gli
    assignment del medesimo delta. Mantenere proporzioni se booking è split
    (più assignment stessa risorsa) — il delta viene applicato all'envelope:
    sib intermedi shiftano in time per mantenere la pausa.

    Payload:
      {
        "booking_id": int,
        "delta_minutes": int (positivo = allunga end, negativo = accorcia)
      }
    """
    from datetime import timedelta as _td
    b = _resolve_booking_for_planning(db, data)
    dm = data.get("delta_minutes")
    if dm is None:
        raise ValueError("Manca 'delta_minutes'")
    try:
        dm = int(dm)
    except (TypeError, ValueError):
        raise ValueError(f"delta_minutes non numerico: {dm}")
    if dm == 0:
        raise ValueError("delta_minutes = 0, niente da fare")

    # Trova l'assignment con end massimo (l'ultimo) e applica delta a esso
    # Per gli altri (split intermedi) lascia invariati. Comportamento intuitivo:
    # "estendi/accorcia il booking" = sposta l'end finale.
    last_a = max(b.assignments, key=lambda a: a.end_datetime)
    new_end = last_a.end_datetime + _td(minutes=dm)
    if new_end <= last_a.start_datetime:
        raise ValueError(
            f"Resize porta end <= start (delta {dm}min troppo negativo). "
            f"Per cancellare il booking usa propose_delete_booking."
        )
    # v3.5.0-alpha.66.16.2 — Sprint R4: pre-flight unificato per resize.
    # Costruisco proposed_assignments con SOLO last_a modificato (gli altri
    # assignment intermedi del booking restano invariati). Combina
    # conflict-check + slice-lock NEW (estensione dentro periodo billed).
    from app.services.booking_mutate import (
        assert_mutation_safe, BookingConflict, SliceLocked,
        audit_booking_mutation,
    )
    proposed = [(last_a, last_a.start_datetime, new_end, last_a.resource_id)]
    try:
        assert_mutation_safe(db, b, proposed, force_unlock=False)
    except BookingConflict as e:
        raise ValueError(f"Resize crea conflitto: {e.message}")
    except SliceLocked as e:
        raise ValueError(
            "Resize bloccato: " + e.message +
            " — l'estensione entra in periodo già fatturato."
        )
    last_a.end_datetime = new_end
    b.end_datetime = max(a.end_datetime for a in b.assignments)
    # v3.5.0-alpha.51.1 fix C2: ricomputa cost line. Se booking è done, le
    # ore-uomo cambiano e quantity_actual / total_accrued vanno aggiornati.
    try:
        from app.services.cost_line_sync import recompute_for_booking
        recompute_for_booking(db, b)
    except Exception as _e:
        logger.warning(f"recompute_for_booking failed in propose_resize_booking: {_e}")
    # Audit log centralizzato via booking_mutate (R4)
    try:
        audit_booking_mutation(
            db, b,
            kind="ai_resize",
            summary=f"AI resize ({dm:+d}min)",
            payload={"delta_minutes": dm, "resized_assignment_id": last_a.id},
        )
    except Exception:
        pass
    return {
        "booking_id": b.id,
        "delta_minutes": dm,
        "new_end": b.end_datetime.isoformat(),
        "resized_assignment_id": last_a.id,
    }


@ai_capability("propose_split_booking")
def _h_propose_split_booking(db: Session, data: dict) -> dict:
    """Splitta a posteriori un booking esistente (v3.5.0-alpha.172.75).

    Per ogni assignment del booking applica `split_booking_smart` con la WHP
    della risorsa + ferie/festivi correnti. Replace-all atomico.

    Payload:
      {
        "booking_id": int,
        "new_start_datetime"?: ISO,  # override envelope start
        "new_end_datetime"?:   ISO,  # override envelope end
      }
    """
    from datetime import datetime as _dt
    from app.models import BookingAssignment, ResourceUnavailability, UnavailabilityStatus
    from app.services.working_hours import split_booking_smart
    from app.services.booking_mutate import audit_booking_mutation
    from app.routers.planning import _resolve_policy_for_resource

    b = _resolve_booking_for_planning(db, data)
    if not b.assignments:
        raise ValueError(f"Booking #{b.id} non ha assignment da splittare")

    # Override envelope o usa l'esistente
    new_s_raw = data.get("new_start_datetime")
    new_e_raw = data.get("new_end_datetime")
    try:
        new_s = _dt.fromisoformat(new_s_raw) if new_s_raw else None
        new_e = _dt.fromisoformat(new_e_raw) if new_e_raw else None
    except Exception:
        raise ValueError("new_start_datetime/new_end_datetime non ISO valide")
    if new_s and new_e and new_e <= new_s:
        raise ValueError("new_end_datetime deve essere > new_start_datetime")

    # Per ogni risorsa coinvolta, calcola range target e splitta
    resource_ids = sorted({a.resource_id for a in b.assignments})
    new_segments: list[dict] = []
    for rid in resource_ids:
        # Range target: nuovo envelope se passato, altrimenti envelope per-risorsa
        if new_s or new_e:
            target_s = new_s or min(a.start_datetime for a in b.assignments if a.resource_id == rid)
            target_e = new_e or max(a.end_datetime   for a in b.assignments if a.resource_id == rid)
        else:
            res_ass = [a for a in b.assignments if a.resource_id == rid]
            target_s = min(a.start_datetime for a in res_ass)
            target_e = max(a.end_datetime   for a in res_ass)
        policy = _resolve_policy_for_resource(db, rid)
        if not policy:
            new_segments.append({"resource_id": rid, "start_datetime": target_s, "end_datetime": target_e})
            continue
        unavs = db.query(ResourceUnavailability).filter(
            ResourceUnavailability.resource_id == rid,
            ResourceUnavailability.status == UnavailabilityStatus.approved,
        ).all()
        slots = split_booking_smart(target_s, target_e, policy, unavs)
        if not slots:
            raise ValueError(
                f"Risorsa #{rid}: il range richiesto non contiene orario lavorativo "
                f"(tutto fuori orario, weekend, ferie o festivi)."
            )
        for sl in slots:
            new_segments.append({"resource_id": rid, "start_datetime": sl.start, "end_datetime": sl.end})

    # Conflict check (escludendo gli assignment correnti del booking)
    existing_ids = [a.id for a in b.assignments]
    for seg in new_segments:
        q = db.query(BookingAssignment).join(Booking).filter(
            Booking.tenant_id == 1,
            Booking.status != BookingStatus.cancelled,
            BookingAssignment.resource_id == seg["resource_id"],
            BookingAssignment.start_datetime < seg["end_datetime"],
            BookingAssignment.end_datetime > seg["start_datetime"],
        )
        if existing_ids:
            q = q.filter(~BookingAssignment.id.in_(existing_ids))
        c = q.first()
        if c:
            raise ValueError(
                f"Conflitto risorsa #{seg['resource_id']} {seg['start_datetime']:%Y-%m-%d %H:%M}"
                f"–{seg['end_datetime']:%H:%M} (vs assignment #{c.id})"
            )

    # Replace-all atomico
    for old in list(b.assignments):
        db.delete(old)
    db.flush()
    for seg in new_segments:
        db.add(BookingAssignment(
            booking_id=b.id,
            resource_id=seg["resource_id"],
            start_datetime=seg["start_datetime"],
            end_datetime=seg["end_datetime"],
        ))
    # Aggiorna envelope booking
    b.start_datetime = min(seg["start_datetime"] for seg in new_segments)
    b.end_datetime   = max(seg["end_datetime"]   for seg in new_segments)

    # Recompute cost line + audit
    try:
        from app.services.cost_report import recompute_for_booking
        recompute_for_booking(db, b)
    except Exception as _e:
        logger.warning(f"recompute_for_booking failed in propose_split_booking: {_e}")
    try:
        audit_booking_mutation(
            db, b,
            kind="ai_split",
            summary=f"AI split → {len(new_segments)} segmenti",
            payload={"segments": len(new_segments), "resources": resource_ids},
        )
    except Exception:
        pass
    return {
        "booking_id": b.id,
        "segments_count": len(new_segments),
        "resources_count": len(resource_ids),
        "new_start": b.start_datetime.isoformat(),
        "new_end": b.end_datetime.isoformat(),
    }


@ai_capability("propose_delete_booking")
def _h_propose_delete_booking(db: Session, data: dict) -> dict:
    """Cancella un booking (soft-delete via status=cancelled).

    Payload: {"booking_id": int, "reason"?: str}

    Soft-delete preserva audit + permette undo via cestino. Il backend
    `delete_booking` standard fa la stessa cosa + recompute cost line.
    """
    b = _resolve_booking_for_planning(db, data)
    reason = (data.get("reason") or "").strip() or None
    b.status = BookingStatus.cancelled
    from app.models import BookingState
    b.state = BookingState.cancelled  # v3.5.0-alpha.66.5.1
    if reason:
        existing = b.notes or ""
        b.notes = (existing + ("\n" if existing else "") + f"[AI cancel] {reason}").strip()
    # Recompute cost line (le ore done finiscono al netto)
    try:
        from app.services.cost_line_sync import recompute_for_booking
        recompute_for_booking(db, b)
    except Exception as _e:
        logger.warning(f"recompute_for_booking failed in propose_delete_booking: {_e}")
    # v3.5.0-alpha.51.1 fix A4: log audit (planning.delete_booking lo fa già)
    try:
        db.add(BookingChange(
            booking_id=b.id, kind="ai_delete",
            summary=f"AI cancel" + (f": {reason}" if reason else ""),
            payload={"reason": reason},
        ))
    except Exception:
        pass
    return {"booking_id": b.id, "status": "cancelled", "reason": reason}


# ── v3.5.0-alpha.54: Capability planning avanzate ──────────────────

@ai_capability("analyze_conflicts")
def _h_analyze_conflicts(db: Session, data: dict) -> dict:
    """READONLY. Trova conflitti orari nei booking di un periodo
    (default = prossimi 14 giorni) e suggerisce risoluzioni.

    Payload: {"days"?: int (default 14), "project_id"?: int, "department_id"?: int}
    """
    from datetime import datetime as _dt, timedelta as _td
    days = int(data.get("days") or 14)
    project_id = data.get("project_id")
    department_id = data.get("department_id")
    now = now_utc()
    end = now + _td(days=days)
    q = db.query(BookingAssignment).join(Booking).filter(
        Booking.tenant_id == current_tenant_id(),
        Booking.status != BookingStatus.cancelled,
        BookingAssignment.start_datetime < end,
        BookingAssignment.end_datetime > now,
    )
    if project_id:
        q = q.filter(Booking.project_id == int(project_id))
    assignments = q.all()
    # Group by resource_id; ordina; trova overlap
    by_res: dict[int, list] = {}
    for a in assignments:
        by_res.setdefault(a.resource_id, []).append(a)
    conflicts = []
    for rid, lst in by_res.items():
        lst.sort(key=lambda x: x.start_datetime)
        for i in range(len(lst) - 1):
            cur, nxt = lst[i], lst[i + 1]
            if nxt.start_datetime < cur.end_datetime:
                if department_id:
                    res = db.query(Resource).filter(Resource.id == rid, Resource.tenant_id == current_tenant_id()).first()
                    if not res or res.department_id != int(department_id):
                        continue
                res = db.query(Resource).filter(Resource.id == rid, Resource.tenant_id == current_tenant_id()).first()
                conflicts.append({
                    "resource_id": rid,
                    "resource_name": res.name if res else f"#{rid}",
                    "assignment_a_id": cur.id,
                    "booking_a_id": cur.booking_id,
                    "a_start": cur.start_datetime.isoformat(),
                    "a_end": cur.end_datetime.isoformat(),
                    "assignment_b_id": nxt.id,
                    "booking_b_id": nxt.booking_id,
                    "b_start": nxt.start_datetime.isoformat(),
                    "b_end": nxt.end_datetime.isoformat(),
                    "overlap_minutes": int((cur.end_datetime - nxt.start_datetime).total_seconds() / 60),
                    "suggestion": (
                        f"Sposta booking #{nxt.booking_id} dopo {cur.end_datetime.strftime('%d/%m %H:%M')} "
                        f"oppure cambia risorsa, oppure split del booking #{cur.booking_id}."
                    ),
                })
    return {
        "period_start": now.isoformat(),
        "period_end": end.isoformat(),
        "scope_filter": {"project_id": project_id, "department_id": department_id},
        "conflicts_count": len(conflicts),
        "conflicts": conflicts[:50],  # cap per tener context piccolo
    }


@ai_capability("find_free_slots")
def _h_find_free_slots(db: Session, data: dict) -> dict:
    """READONLY. Cerca slot liberi per una risorsa (o reparto) in un periodo.

    Payload: {
      "resource_id"?: int (alternativa: department_id per cercare su tutte le risorse del reparto),
      "department_id"?: int,
      "duration_minutes": int (durata richiesta),
      "from_date"?: "YYYY-MM-DD" (default oggi),
      "days"?: int (default 7),
      "work_hours_start"?: "HH:MM" (default "09:00"),
      "work_hours_end"?: "HH:MM" (default "18:00"),
    }
    """
    from datetime import datetime as _dt, timedelta as _td, date as _d, time as _t
    duration_min = int(data.get("duration_minutes") or 0)
    if duration_min <= 0:
        raise ValueError("duration_minutes deve essere > 0")
    from_str = data.get("from_date")
    start_d = _d.fromisoformat(from_str) if from_str else _d.today()
    days = int(data.get("days") or 7)
    end_d = start_d + _td(days=days)
    wh_start = data.get("work_hours_start") or "09:00"
    wh_end = data.get("work_hours_end") or "18:00"
    h_s = _t.fromisoformat(wh_start)
    h_e = _t.fromisoformat(wh_end)
    # Risolvi risorse target
    rids: list[int] = []
    if data.get("resource_id"):
        rids = [int(data["resource_id"])]
    elif data.get("department_id"):
        ress = db.query(Resource).filter(
            Resource.department_id == int(data["department_id"]),
            Resource.is_active == True,  # noqa
        ).all()
        rids = [r.id for r in ress]
    else:
        raise ValueError("Specifica resource_id o department_id")
    if not rids:
        return {"slots": [], "reason": "no_resources_in_scope"}
    # Booking esistenti per le risorse target nell'intervallo
    busy_by_res: dict[int, list] = {rid: [] for rid in rids}
    rows = db.query(BookingAssignment).join(Booking).filter(
        Booking.tenant_id == current_tenant_id(),
        Booking.status != BookingStatus.cancelled,
        BookingAssignment.resource_id.in_(rids),
        BookingAssignment.start_datetime < _dt.combine(end_d, h_e),
        BookingAssignment.end_datetime > _dt.combine(start_d, h_s),
    ).all()
    for a in rows:
        busy_by_res.setdefault(a.resource_id, []).append((a.start_datetime, a.end_datetime))
    # Trova slot liberi: scan per giorno × risorsa, salta intervalli busy
    slots = []
    cap = 30  # cap output
    cur_d = start_d
    while cur_d < end_d and len(slots) < cap:
        if cur_d.weekday() >= 5:  # salta sab/dom default
            cur_d += _td(days=1)
            continue
        day_start = _dt.combine(cur_d, h_s)
        day_end = _dt.combine(cur_d, h_e)
        for rid in rids:
            busy = sorted([(s, e) for (s, e) in busy_by_res.get(rid, []) if e > day_start and s < day_end])
            cursor = day_start
            for (b_s, b_e) in busy:
                if b_s > cursor:
                    free_min = int((b_s - cursor).total_seconds() / 60)
                    if free_min >= duration_min:
                        slots.append({
                            "resource_id": rid,
                            "start": cursor.isoformat(),
                            "end": (cursor + _td(minutes=duration_min)).isoformat(),
                            "available_minutes": free_min,
                        })
                        if len(slots) >= cap:
                            break
                cursor = max(cursor, b_e)
            if cursor < day_end and len(slots) < cap:
                free_min = int((day_end - cursor).total_seconds() / 60)
                if free_min >= duration_min:
                    slots.append({
                        "resource_id": rid,
                        "start": cursor.isoformat(),
                        "end": (cursor + _td(minutes=duration_min)).isoformat(),
                        "available_minutes": free_min,
                    })
        cur_d += _td(days=1)
    return {
        "duration_minutes": duration_min,
        "from_date": start_d.isoformat(),
        "to_date": end_d.isoformat(),
        "scope": {"resource_ids": rids, "department_id": data.get("department_id")},
        "slots_count": len(slots),
        "slots": slots,
    }


@ai_capability("compute_recurring_date_range")
def _h_compute_recurring_date_range(db: Session, data: dict) -> dict:
    """READONLY. Calcola start_date+until_date esatti per N giorni lavorativi
    di una serie ricorrente, partendo da anchor_date in forward o backward.
    Festività italiane (e custom tenant) saltate dal conteggio se
    skip_holidays=true (default). Risolve il calcolo manuale che l'AI
    sbagliava su edge case (range che attraversano 2 festività).

    Payload: {
      "anchor_date": "YYYY-MM-DD",
      "working_days_count": int,
      "direction": "forward" | "backward" (default forward),
      "rule": "DAILY" | "WEEKDAYS" (default) | "WEEKENDS" | "MON,WED,FRI",
      "skip_holidays": bool (default true)
    }
    Response: {
      "start_date", "until_date",
      "direction", "rule",
      "working_days_count_requested",
      "working_days_count_actual",
      "calendar_days_count",
      "skipped_holidays": [{"date","name"}],
      "skipped_weekends_count"
    }
    """
    from datetime import date as _d, timedelta as _td
    DAYS = {"MON": 0, "TUE": 1, "WED": 2, "THU": 3, "FRI": 4, "SAT": 5, "SUN": 6}

    anchor_raw = data.get("anchor_date")
    if not anchor_raw:
        raise ValueError("anchor_date obbligatorio (YYYY-MM-DD)")
    try:
        anchor = _d.fromisoformat(str(anchor_raw))
    except Exception:
        raise ValueError(f"anchor_date non valido (atteso YYYY-MM-DD): {anchor_raw!r}")

    try:
        target_n = int(data.get("working_days_count") or 0)
    except (TypeError, ValueError):
        raise ValueError(f"working_days_count non numerico: {data.get('working_days_count')!r}")
    if target_n <= 0:
        raise ValueError("working_days_count deve essere > 0")
    if target_n > 5000:
        raise ValueError("working_days_count > 5000 non supportato (sanity cap)")

    direction = str(data.get("direction") or "forward").lower().strip()
    if direction not in ("forward", "backward"):
        raise ValueError(f"direction non valida: {direction!r} (atteso forward|backward)")

    rule = (data.get("rule") or "WEEKDAYS").upper().strip()
    if rule == "DAILY":
        days = set(range(7))
    elif rule == "WEEKDAYS":
        days = {0, 1, 2, 3, 4}
    elif rule == "WEEKENDS":
        days = {5, 6}
    else:
        try:
            days = {DAYS[d.strip()[:3].upper()] for d in rule.split(",") if d.strip()}
        except KeyError:
            raise ValueError(f"Regola ricorrenza non valida: {rule!r}")
    if not days:
        raise ValueError(f"Regola ricorrenza non valida: {rule!r}")

    skip_holidays = data.get("skip_holidays")
    if skip_holidays is None:
        skip_holidays = True

    # Pre-carica festività su range largo (anchor ± 4 anni) per coprire
    # working_days_count grandi (es. 1000 giorni ≈ 4 anni di lavorazione).
    holidays_map: dict = {}
    if skip_holidays:
        try:
            from app.services.holidays_service import get_effective_holidays_range
            from app.context import current_tenant_id
            from datetime import date as _d2
            year_lo = anchor.year - 4 if direction == "backward" else anchor.year
            year_hi = anchor.year if direction == "backward" else anchor.year + 4
            holidays_map = get_effective_holidays_range(
                db, current_tenant_id(), year_lo, year_hi, resource_id=None,
            )
        except Exception:
            holidays_map = {}
    holidays_set = set(holidays_map.keys())

    # Itera giorno per giorno finché non raggiungo target_n giorni validi.
    step = _td(days=1 if direction == "forward" else -1)
    cur = anchor
    collected: list = []        # date valide (giorni della rule, non-festivi)
    skipped_holidays: list = [] # [{date,name}]
    skipped_weekends = 0
    iter_cap = max(target_n * 30, 366)  # safety: ~30x per coprire festività dense

    iters = 0
    while len(collected) < target_n and iters < iter_cap:
        iters += 1
        weekday = cur.weekday()
        if weekday in days:
            if cur in holidays_set:
                skipped_holidays.append({
                    "date": cur.isoformat(),
                    "name": holidays_map.get(cur) or "Festività",
                })
            else:
                collected.append(cur)
        elif weekday in (5, 6) and weekday not in days:
            skipped_weekends += 1
        cur += step

    if len(collected) < target_n:
        raise ValueError(
            f"Iter cap raggiunto ({iter_cap}) prima di raccogliere {target_n} "
            f"giorni lavorativi. Range sospetto: anchor={anchor}, rule={rule}."
        )

    # collected è in ordine forward o backward — start/until sempre cronologici.
    sd = min(collected)
    ud = max(collected)
    cal_days = (ud - sd).days + 1

    # skipped_holidays in ordine cronologico per UX
    skipped_holidays.sort(key=lambda x: x["date"])

    return {
        "start_date": sd.isoformat(),
        "until_date": ud.isoformat(),
        "direction": direction,
        "rule": rule,
        "working_days_count_requested": target_n,
        "working_days_count_actual": len(collected),
        "calendar_days_count": cal_days,
        "skipped_holidays": skipped_holidays,
        "skipped_holidays_count": len(skipped_holidays),
        "skipped_weekends_count": skipped_weekends,
        "anchor_date": anchor.isoformat(),
    }


@ai_capability("check_recurring_booking_collisions")
def _h_check_recurring_booking_collisions(db: Session, data: dict) -> dict:
    """READONLY. Anticipa festività italiane + ferie/malattie risorse +
    booking esistenti che cadono nel range di una proposta ricorrente.

    Usato dall'AI PRIMA di proporre `propose_recurring_bookings`: se ritorna
    eventi (festività/ferie/conflitti), l'AI presenta la lista all'utente
    e chiede conferma esplicita ("saltiamo questi giorni?" / "cambiamo
    date?") invece di creare silenziosamente.

    Payload: stessa struttura di `propose_recurring_bookings` (resource_ids,
    rule, start_date, until_date, start_time, end_time). NON crea booking.

    Response:
    {
      "working_days_count": int,
      "holidays": [{"date": "YYYY-MM-DD", "name": "Festa della Repubblica"}],
      "unavailabilities": [{"resource_id", "resource_name", "kind",
                            "start_date", "end_date", "reason"}],
      "existing_conflicts": [{"date", "resource_id", "resource_name",
                              "booking_id"}],
      "weekend_count": int,
      "scope": {...}
    }
    """
    from datetime import datetime as _dt, timedelta as _td, date as _d, time as _t
    from app.models import (
        BookingStatus as _BS, BookingAssignment as _BA, Booking as _B,
        Resource as _R, ResourceUnavailability as _RU,
        UnavailabilityStatus as _US,
    )
    DAYS = {"MON": 0, "TUE": 1, "WED": 2, "THU": 3, "FRI": 4, "SAT": 5, "SUN": 6}
    # Parse resource_ids
    rids_in = data.get("resource_ids")
    if rids_in is None:
        rid_single = int(data.get("resource_id") or 0)
        rids = [rid_single] if rid_single else []
    else:
        if not isinstance(rids_in, list):
            raise ValueError("resource_ids deve essere un array")
        rids = [int(r) for r in rids_in if r]
    if not rids:
        raise ValueError("resource_id o resource_ids obbligatorio")
    start_d = _d.fromisoformat(data["start_date"])
    until_d = _d.fromisoformat(data["until_date"])
    start_t = _t.fromisoformat(data.get("start_time") or "09:00")
    end_t = _t.fromisoformat(data.get("end_time") or "18:00")
    rule = (data.get("rule") or "WEEKDAYS").upper().strip()
    if rule == "DAILY":
        days = set(range(7))
    elif rule == "WEEKDAYS":
        days = {0, 1, 2, 3, 4}
    elif rule == "WEEKENDS":
        days = {5, 6}
    else:
        days = {DAYS[d.strip()[:3].upper()] for d in rule.split(",") if d.strip()}
    if not days:
        raise ValueError(f"Regola ricorrenza non valida: {rule}")
    # Festività efficaci nel range (α.172.29 — include custom + per-resource scope)
    holidays_list: list[dict] = []
    try:
        from app.services.holidays_service import get_effective_holidays_range
        from app.context import current_tenant_id
        # Per multi-resource booking ricorrente, scope = tenant-wide
        # (festività comuni a tutte le risorse). Per-resource override gestito
        # in caller separato se serve.
        hol_map = get_effective_holidays_range(
            db, current_tenant_id(), start_d.year, until_d.year, resource_id=None,
        )
        for d_h, name in hol_map.items():
            if start_d <= d_h <= until_d and d_h.weekday() in days:
                holidays_list.append({"date": d_h.isoformat(), "name": name})
    except Exception:
        pass
    # Resource names lookup
    res_rows = db.query(_R).filter(_R.id.in_(rids)).all()
    res_name = {r.id: r.name for r in res_rows}
    # Indisponibilità approvate che intersecano [start_d, until_d]
    unav_rows = db.query(_RU).filter(
        _RU.resource_id.in_(rids),
        _RU.status == _US.approved,
        _RU.start_date <= until_d,
        _RU.end_date >= start_d,
    ).all()
    unavailabilities: list[dict] = []
    for u in unav_rows:
        unavailabilities.append({
            "resource_id": u.resource_id,
            "resource_name": res_name.get(u.resource_id, f"#{u.resource_id}"),
            "kind": u.kind.value if hasattr(u.kind, "value") else str(u.kind),
            "start_date": u.start_date.isoformat(),
            "end_date": u.end_date.isoformat(),
            "reason": u.reason or "",
        })
    # Booking esistenti su queste risorse nel range
    range_start = _dt.combine(start_d, _t(0, 0))
    range_end = _dt.combine(until_d, _t(23, 59))
    existing = db.query(_BA).join(_B).filter(
        _B.status != _BS.cancelled,
        _BA.resource_id.in_(rids),
        _BA.start_datetime < range_end,
        _BA.end_datetime > range_start,
    ).all()
    existing_conflicts: list[dict] = []
    for a in existing:
        cur = a.start_datetime.date()
        # Solo se cade in giorno della regola
        if cur.weekday() in days and start_d <= cur <= until_d:
            existing_conflicts.append({
                "date": cur.isoformat(),
                "resource_id": a.resource_id,
                "resource_name": res_name.get(a.resource_id, f"#{a.resource_id}"),
                "booking_id": a.booking_id,
            })
    # Working days totali (matching rule, esclusi holiday)
    cur = start_d
    working_days = 0
    weekend_count = 0
    holidays_set = {_d.fromisoformat(h["date"]) for h in holidays_list}
    while cur <= until_d:
        if cur.weekday() in days:
            if cur not in holidays_set:
                working_days += 1
        elif cur.weekday() in (5, 6):
            weekend_count += 1
        cur += _td(days=1)
    return {
        "working_days_count": working_days,
        "weekend_count": weekend_count,
        "holidays": holidays_list,
        "unavailabilities": unavailabilities,
        "existing_conflicts": existing_conflicts,
        "scope": {
            "resource_ids": rids,
            "start_date": start_d.isoformat(),
            "until_date": until_d.isoformat(),
            "rule": rule,
        },
    }


@ai_capability("propose_recurring_bookings")
def _h_propose_recurring_bookings(db: Session, data: dict) -> dict:
    """MUTATION. Crea una serie ricorrente di booking dal lunedì al venerdì
    (o regola custom). Atomic per occorrenza, conflict check on each.

    Payload: {
      "job_id": int,
      "job_cost_line_id"?: int,
      "resource_id": int,
      "rule": "DAILY" | "WEEKDAYS" | "WEEKENDS" | csv giorni "MON,WED,FRI",
      "start_date": "YYYY-MM-DD",
      "until_date": "YYYY-MM-DD",
      "start_time": "HH:MM",
      "end_time": "HH:MM",
      "title"?: str,
    }
    """
    from datetime import datetime as _dt, timedelta as _td, date as _d, time as _t
    from app.models import BookingKind
    DAYS = {"MON": 0, "TUE": 1, "WED": 2, "THU": 3, "FRI": 4, "SAT": 5, "SUN": 6}

    # v3.5.0-alpha.172.15 — Resolver job_id robusto:
    # Accetta job_id diretto OPPURE quote_id/quote_number/project_id (fallback)
    # per evitare allucinazione "Job #4" su number che è Quote/Project id.
    # v3.5.0-alpha.172.25 — Resolver esteso: se l'AI passa solo
    # job_cost_line_id (caso comune dopo che ha visto LAVORAZIONI DEI JOB nel
    # context), deriviamo job_id dalla JCL stessa. La JCL è univoca → 1 solo job.
    job_id = data.get("job_id")
    if not job_id:
        from app.models import Quote as _Q, Project as _P
        # Fallback 0: job_cost_line_id → JCL.job_id
        jcl_hint = data.get("job_cost_line_id")
        if jcl_hint:
            jcl_row = db.query(JobCostLine).filter(JobCostLine.id == int(jcl_hint)).first()
            if jcl_row and jcl_row.job_id:
                job_id = jcl_row.job_id
        # Fallback 1: quote_id
        qid = data.get("quote_id")
        if not job_id and qid:
            q = db.query(_Q).filter(_Q.id == int(qid)).first()
            if q and q.job:
                job_id = q.job.id
        # Fallback 2: quote_number
        if not job_id and data.get("quote_number"):
            q = db.query(_Q).filter(_Q.number == str(data["quote_number"])).first()
            if q and q.job:
                job_id = q.job.id
        # Fallback 3: project_id (prendi job approved più recente)
        if not job_id and data.get("project_id"):
            j = (db.query(Job)
                 .filter(Job.project_id == int(data["project_id"]),
                         Job.status.in_([JobStatus.approved, JobStatus.active]))
                 .order_by(Job.id.desc()).first())
            if j:
                job_id = j.id
        if not job_id:
            raise ValueError(
                "job non risolto. Passa job_cost_line_id (lavorazione), "
                "quote_id o project_id."
            )
    # v3.5.0-alpha.172.17 — Multi-resource: 1 booking con N assignments
    # invece di N booking separati (evita doppia rendicontazione CR).
    # Back-compat: accetta `resource_id` singolo OR `resource_ids` array.
    rids_in = data.get("resource_ids")
    if rids_in is None:
        rid_single = int(data.get("resource_id") or 0)
        rids = [rid_single] if rid_single else []
    else:
        if not isinstance(rids_in, list):
            raise ValueError("resource_ids deve essere un array")
        rids = [int(r) for r in rids_in if r]
    if not rids:
        raise ValueError("resource_id o resource_ids obbligatorio")
    start_d = _d.fromisoformat(data["start_date"])
    until_d = _d.fromisoformat(data["until_date"])
    start_t = _t.fromisoformat(data["start_time"])
    end_t = _t.fromisoformat(data["end_time"])
    if end_t <= start_t:
        raise ValueError("end_time deve essere > start_time (overnight non supportato)")
    rule = (data.get("rule") or "WEEKDAYS").upper().strip()
    if rule == "DAILY":
        days = set(range(7))
    elif rule == "WEEKDAYS":
        days = {0, 1, 2, 3, 4}
    elif rule == "WEEKENDS":
        days = {5, 6}
    else:
        days = {DAYS[d.strip()[:3].upper()] for d in rule.split(",") if d.strip()}
    if not days:
        raise ValueError(f"Regola ricorrenza non valida: {rule}")
    # v3.5.0-alpha.172.26 — Skip festività nazionali (default ON).
    # AI Copilot non aveva visibilità su 2 giugno / 25 aprile / ecc → creava
    # booking nel giorno festivo. Set `skip_holidays=False` per disattivare.
    skip_holidays = data.get("skip_holidays")
    if skip_holidays is None:
        skip_holidays = True
    holidays_set = set()
    if skip_holidays:
        try:
            # α.172.29 — usa effective holidays (include custom tenant + nazionali)
            from app.services.holidays_service import get_effective_holidays_range
            from app.context import current_tenant_id
            hol_map = get_effective_holidays_range(
                db, current_tenant_id(), start_d.year, until_d.year, resource_id=None,
            )
            holidays_set = set(hol_map.keys())
        except Exception:
            holidays_set = set()
    job = db.query(Job).filter(Job.id == int(job_id)).first()
    if not job:
        raise ValueError(f"Job #{job_id} non trovato")
    for _rid in rids:
        if not db.query(Resource).filter(Resource.id == _rid, Resource.tenant_id == current_tenant_id()).first():
            raise ValueError(f"Risorsa #{_rid} non trovata")

    # v3.5.0-alpha.172.17 — HARD-BLOCK booking project senza JCL.
    # I booking kind=project DEVONO essere associati a una lavorazione (JCL)
    # del job, altrimenti il cost report non li attribuisce e si crea "lavoro
    # fantasma". UI normale lo richiede già, AI bypassava il check.
    jcl_id = data.get("job_cost_line_id")
    if not jcl_id:
        raise ValueError(
            f"job_cost_line_id obbligatorio per booking kind=project. "
            f"Scegli una lavorazione del Job #{job.id} ({job.code}) dal context "
            f"(sezione JOB ATTIVI mostra le voci) o passa quote_line_id."
        )
    # Verifica JCL coerente col job
    _jcl = db.query(JobCostLine).filter(JobCostLine.id == int(jcl_id)).first()
    if not _jcl or _jcl.job_id != job.id:
        raise ValueError(
            f"JobCostLine #{jcl_id} non appartiene al Job #{job.id}. "
            f"Scegli una JCL del job corretto."
        )

    title = (data.get("title") or "").strip() or f"Ricorrente {rule.lower()}"

    # v3.5.0-alpha.172.74 — smart_split + overtime warning.
    # smart_split=True: ogni risorsa-giorno produce N slot (mattina+pomeriggio)
    # invece di 1 monolitico, sfruttando WorkingHoursPolicy.morning/afternoon.
    # Riusa split_booking_smart già testato dall'endpoint UI POST /api/bookings.
    smart_split = bool(data.get("smart_split") or False)

    # Pre-carica policy per ogni risorsa (per smart_split + warning OT).
    # v3.5.0-alpha.172.77 (Bundle B0) — usa _resolve_policy_for_resource (helper
    # condiviso col path manual UI POST /api/bookings): se la risorsa NON ha
    # working_hours_policy_id, fallback alla policy DEFAULT del tenant.
    # Prima del fix: il check `if r.working_hours_policy_id` saltava il fallback,
    # producendo policies_by_rid={}, smart_split silently no-op (1 slot monolitico
    # 9-18), daily_hours_effective=presence (9h) anziché slot policy (8h netti
    # con pausa), overtime_warning errato. Allineato a _h_propose_split_booking
    # che già usava lo stesso helper.
    policies_by_rid: dict = {}
    if smart_split:
        from app.routers.planning import _resolve_policy_for_resource
        for _rid in rids:
            pol = _resolve_policy_for_resource(db, _rid)
            if pol:
                policies_by_rid[_rid] = pol

    # Calcolo ore effettive standard per giorno (per overtime warning).
    # Senza smart_split: end - start (orario "presenza" continuativo).
    # Con smart_split: durata slot policy (al netto pausa pranzo).
    daily_hours_raw = (
        _dt.combine(_d.today(), end_t) - _dt.combine(_d.today(), start_t)
    ).total_seconds() / 3600.0
    daily_hours_effective = daily_hours_raw
    lunch_break_minutes: int = 0
    if smart_split and policies_by_rid:
        # Usa prima policy come riferimento per pausa "tipica"
        _ref_pol = next(iter(policies_by_rid.values()))
        if _ref_pol.morning_start and _ref_pol.morning_end:
            mor = (_dt.combine(_d.today(), _ref_pol.morning_end)
                   - _dt.combine(_d.today(), _ref_pol.morning_start)).total_seconds() / 3600.0
        else:
            mor = 0.0
        if _ref_pol.afternoon_start and _ref_pol.afternoon_end:
            aft = (_dt.combine(_d.today(), _ref_pol.afternoon_end)
                   - _dt.combine(_d.today(), _ref_pol.afternoon_start)).total_seconds() / 3600.0
            lunch_break_minutes = int(round((
                _dt.combine(_d.today(), _ref_pol.afternoon_start)
                - _dt.combine(_d.today(), _ref_pol.morning_end)
            ).total_seconds() / 60.0))
        else:
            aft = 0.0
        daily_hours_effective = mor + aft

    # Overtime warning: soglia 8h (CCNL standard). Calcolo informativo, NON blocca.
    overtime_threshold_hours = 8.0
    overtime_warning = None
    if daily_hours_effective > overtime_threshold_hours + 0.001:
        overtime_warning = {
            "daily_hours_effective": round(daily_hours_effective, 2),
            "daily_hours_presence": round(daily_hours_raw, 2),
            "lunch_break_minutes": lunch_break_minutes,
            "threshold_hours": overtime_threshold_hours,
            "excess_hours_per_day": round(daily_hours_effective - overtime_threshold_hours, 2),
            "smart_split_applied": smart_split,
            "message": (
                f"⚠️ Ore lavorate effettive {round(daily_hours_effective, 2)}h/giorno "
                f"> soglia standard {int(overtime_threshold_hours)}h → ogni giornata "
                f"genera {round(daily_hours_effective - overtime_threshold_hours, 2)}h "
                f"di straordinario. "
                + ("(pausa pranzo già sottratta)" if smart_split else
                   "Considera pausa pranzo (smart_split) oppure restringi l'orario.")
            ),
        }

    created = []
    skipped_conflict = []
    skipped_holiday = []
    cur_d = start_d
    while cur_d <= until_d:
        if cur_d.weekday() in days:
            # v3.5.0-alpha.172.26 — skip festività nazionali (Italian holidays)
            if cur_d in holidays_set:
                skipped_holiday.append(cur_d.isoformat())
                cur_d += _td(days=1)
                continue
            ns = _dt.combine(cur_d, start_t)
            ne = _dt.combine(cur_d, end_t)

            # v3.5.0-alpha.172.74 — costruisci assignments giornalieri.
            # Senza smart_split: 1 assignment/risorsa con range completo.
            # Con smart_split: N assignment/risorsa, uno per slot policy
            # (es. 9-13 + 14-18 con pausa 13-14).
            assignments_for_day: list[dict] = []  # [{rid, start, end}, ...]
            if smart_split:
                from app.services.working_hours import split_booking_smart as _split_smart
                for _rid in rids:
                    pol = policies_by_rid.get(_rid)
                    if not pol:
                        # Risorsa senza policy → slot intero (no split possibile)
                        assignments_for_day.append({"rid": _rid, "start": ns, "end": ne})
                        continue
                    slots = _split_smart(ns, ne, pol, unavailabilities=None)
                    if not slots:
                        # Range fuori orario policy → fallback slot intero
                        # (l'utente ha esplicitato 9-18, rispettiamo intento)
                        assignments_for_day.append({"rid": _rid, "start": ns, "end": ne})
                    else:
                        for sl in slots:
                            assignments_for_day.append({"rid": _rid, "start": sl.start, "end": sl.end})
            else:
                for _rid in rids:
                    assignments_for_day.append({"rid": _rid, "start": ns, "end": ne})

            # conflict check su tutti gli assignments del giorno (qualunque risorsa)
            conflict = db.query(BookingAssignment).join(Booking).filter(
                Booking.status != BookingStatus.cancelled,
                BookingAssignment.resource_id.in_(rids),
                BookingAssignment.start_datetime < ne,
                BookingAssignment.end_datetime > ns,
            ).first()
            if conflict:
                skipped_conflict.append(cur_d.isoformat())
                cur_d += _td(days=1)
                continue
            from app.models import BookingState as _BSt
            # 1 SOLO booking per occorrenza, con N assignments (1 o più per risorsa
            # se smart_split). Envelope = min(start)..max(end) di tutti gli assignments.
            env_start = min(a["start"] for a in assignments_for_day)
            env_end = max(a["end"] for a in assignments_for_day)
            b = Booking(
                tenant_id=current_tenant_id(), job_id=job.id,
                start_datetime=env_start, end_datetime=env_end,
                status=BookingStatus.confirmed, kind=BookingKind.project,
                job_cost_line_id=int(jcl_id),
                state=_BSt.confirmed,
                notes=title if title else None,
            )
            db.add(b); db.flush()
            for a in assignments_for_day:
                db.add(BookingAssignment(
                    booking_id=b.id, resource_id=a["rid"],
                    start_datetime=a["start"], end_datetime=a["end"],
                ))
            try:
                db.add(BookingChange(
                    booking_id=b.id, kind="ai_create_recurring",
                    summary=f"AI recurring create ({rule}, {cur_d}, {len(rids)} risorse"
                            + (f", smart_split×{len(assignments_for_day)}" if smart_split else "")
                            + ")",
                    payload={"rule": rule, "date": cur_d.isoformat(),
                             "resource_ids": rids, "smart_split": smart_split,
                             "assignments_count": len(assignments_for_day)},
                ))
            except Exception:
                pass
            created.append({"booking_id": b.id, "date": cur_d.isoformat(),
                            "assignments_count": len(assignments_for_day)})
        cur_d += _td(days=1)
    out = {
        "rule": rule, "start_date": start_d.isoformat(), "until_date": until_d.isoformat(),
        "created_count": len(created),
        "skipped_conflicts_count": len(skipped_conflict),
        "skipped_holidays_count": len(skipped_holiday),
        "created": created[:20],
        "skipped_conflicts": skipped_conflict[:20],
        "skipped_holidays": skipped_holiday[:20],
        "smart_split_applied": smart_split,
        "daily_hours_effective": round(daily_hours_effective, 2),
        "lunch_break_minutes": lunch_break_minutes,
    }
    if overtime_warning:
        out["overtime_warning"] = overtime_warning
    return out


@ai_capability("propose_bulk_move")
def _h_propose_bulk_move(db: Session, data: dict) -> dict:
    """MUTATION. Sposta N booking di un delta uniforme. Conflict check
    cross-batch (escludendo gli stessi booking della transazione).

    Payload: {"booking_ids": [int], "shift_minutes": int}
    """
    from datetime import timedelta as _td
    bids_raw = data.get("booking_ids") or []
    if not bids_raw or not isinstance(bids_raw, list):
        raise ValueError("booking_ids deve essere una lista non vuota")
    bids = [int(x) for x in bids_raw]
    sm = int(data.get("shift_minutes") or 0)
    if sm == 0:
        raise ValueError("shift_minutes = 0, niente da fare")

    bookings = db.query(Booking).filter(
        Booking.id.in_(bids),
        Booking.tenant_id == current_tenant_id(),
        Booking.status != BookingStatus.cancelled,
    ).all()
    if not bookings:
        raise ValueError("Nessun booking valido in booking_ids")

    # Verifica JCL non locked per ognuno + slice lock granulare
    for b in bookings:
        _assert_jcl_not_locked(db, b)
        _assert_no_blocking_slice(db, b)  # v3.5.0-alpha.59

    delta = _td(minutes=sm)
    aids_set = set()
    for b in bookings:
        for a in b.assignments:
            aids_set.add(a.id)

    # Conflict check escludendo aids della transazione
    for b in bookings:
        for a in b.assignments:
            ns = a.start_datetime + delta
            ne = a.end_datetime + delta
            c = db.query(BookingAssignment).join(Booking).filter(
                Booking.status != BookingStatus.cancelled,
                ~BookingAssignment.id.in_(aids_set),
                BookingAssignment.resource_id == a.resource_id,
                BookingAssignment.start_datetime < ne,
                BookingAssignment.end_datetime > ns,
            ).first()
            if c:
                raise ValueError(
                    f"Conflitto: booking #{b.id} su risorsa #{a.resource_id} "
                    f"({ns.strftime('%d/%m %H:%M')}→{ne.strftime('%H:%M')}) "
                    f"overlap con assignment #{c.id} (booking #{c.booking_id})"
                )

    # Applica
    for b in bookings:
        for a in b.assignments:
            a.start_datetime = a.start_datetime + delta
            a.end_datetime = a.end_datetime + delta
        b.start_datetime = min(a.start_datetime for a in b.assignments)
        b.end_datetime = max(a.end_datetime for a in b.assignments)
        try:
            from app.services.cost_line_sync import recompute_for_booking
            recompute_for_booking(db, b)
        except Exception as _e:
            logger.warning(f"recompute_for_booking failed in bulk_move: {_e}")
        try:
            db.add(BookingChange(
                booking_id=b.id, kind="ai_bulk_move",
                summary=f"AI bulk move ({sm:+d}min)",
                payload={"shift_minutes": sm},
            ))
        except Exception:
            pass

    return {
        "shifted_minutes": sm,
        "moved_count": len(bookings),
        "moved_booking_ids": [b.id for b in bookings],
    }


@ai_capability("propose_bulk_booking_status_change")
def _h_propose_bulk_booking_status_change(db: Session, data: dict) -> dict:
    """MUTATION. Cambia stato di N booking (BookingState canonico).
    Tipico: portare a 'done' la prima metà di una serie ricorrente.

    Selezione: `booking_ids` (lista esplicita) OPPURE `filter` (criteri
    job/project/resource + range date + current_state). Mutuamente esclusivi.

    Per-booking: skip se locked da slice billed o JCL in_batch (loggato come
    failed con motivo human-readable). I restanti procedono. Se new_state=done
    triggera recompute_for_booking (aggiorna maturato JCL).

    Payload: {
      "booking_ids"?: [int],
      "filter"?: {
         "job_id"?: int, "project_id"?: int, "resource_id"?: int,
         "date_from"?: "YYYY-MM-DD", "date_to"?: "YYYY-MM-DD",
         "current_state"?: "tentative|confirmed|in_progress|done|not_done"
      },
      "new_state": "tentative|confirmed|in_progress|done|not_done",
      "note"?: str
    }
    """
    from datetime import date as _d, datetime as _dt, time as _t
    from app.models import BookingState
    from app.services.booking_state import apply_state_to_booking, state_label

    # --- Validate new_state
    ns_raw = data.get("new_state")
    if not ns_raw:
        raise ValueError("new_state obbligatorio (tentative|confirmed|in_progress|done|not_done)")
    try:
        target_state = BookingState(str(ns_raw).strip().lower())
    except ValueError:
        raise ValueError(
            f"new_state non valido: {ns_raw!r}. Ammessi: tentative, confirmed, "
            f"in_progress, done, not_done."
        )
    if target_state == BookingState.cancelled:
        raise ValueError(
            "Per cancellare booking usa la capability dedicata (soft-delete), "
            "non propose_bulk_booking_status_change."
        )

    note = (data.get("note") or "").strip()
    if target_state == BookingState.not_done and not note:
        raise ValueError(
            "Per new_state='not_done' il parametro `note` è OBBLIGATORIO "
            "(motivo del non-fatto, va in audit + UI)."
        )

    # --- Resolve booking_ids (o via lista esplicita o via filter)
    bids_raw = data.get("booking_ids")
    filter_in = data.get("filter")
    if bids_raw and filter_in:
        raise ValueError("Passa `booking_ids` OPPURE `filter`, non entrambi.")
    if not bids_raw and not filter_in:
        raise ValueError("Passa `booking_ids` (lista) o `filter` (criteri).")

    q = db.query(Booking).filter(
        Booking.tenant_id == current_tenant_id(),
        Booking.status != BookingStatus.cancelled,
    )

    if bids_raw:
        if not isinstance(bids_raw, list) or not bids_raw:
            raise ValueError("booking_ids deve essere una lista non vuota")
        try:
            bids = [int(x) for x in bids_raw]
        except (TypeError, ValueError):
            raise ValueError("booking_ids: tutti gli elementi devono essere interi")
        if len(bids) > 200:
            raise ValueError(f"Limite 200 booking per chiamata superato ({len(bids)})")
        q = q.filter(Booking.id.in_(bids))
    else:
        # filter mode
        if not isinstance(filter_in, dict):
            raise ValueError("`filter` deve essere un oggetto")
        f_job = filter_in.get("job_id")
        f_project = filter_in.get("project_id")
        f_resource = filter_in.get("resource_id")
        f_from = filter_in.get("date_from")
        f_to = filter_in.get("date_to")
        f_state = filter_in.get("current_state")
        if not any([f_job, f_project, f_resource]):
            raise ValueError(
                "filter: almeno uno tra job_id, project_id, resource_id è "
                "obbligatorio (per sanity — evita match accidentale tenant-wide)."
            )
        if f_job:
            q = q.filter(Booking.job_id == int(f_job))
        if f_project:
            jids = [j.id for j in db.query(Job).filter(Job.project_id == int(f_project)).all()]
            if not jids:
                raise ValueError(f"Progetto #{f_project}: nessun job trovato")
            q = q.filter(Booking.job_id.in_(jids))
        if f_resource:
            try:
                rid = int(f_resource)
            except (TypeError, ValueError):
                raise ValueError(f"filter.resource_id non numerico: {f_resource!r}")
            booking_ids_for_res = [
                a.booking_id for a in
                db.query(BookingAssignment).filter(BookingAssignment.resource_id == rid).all()
            ]
            if not booking_ids_for_res:
                raise ValueError(f"Risorsa #{rid}: nessun booking trovato")
            q = q.filter(Booking.id.in_(booking_ids_for_res))
        if f_from:
            try:
                d_from = _d.fromisoformat(str(f_from))
            except Exception:
                raise ValueError(f"filter.date_from non valido: {f_from!r}")
            q = q.filter(Booking.start_datetime >= _dt.combine(d_from, _t(0, 0)))
        if f_to:
            try:
                d_to = _d.fromisoformat(str(f_to))
            except Exception:
                raise ValueError(f"filter.date_to non valido: {f_to!r}")
            q = q.filter(Booking.start_datetime <= _dt.combine(d_to, _t(23, 59, 59)))
        if f_state:
            try:
                cur_state_enum = BookingState(str(f_state).strip().lower())
            except ValueError:
                raise ValueError(
                    f"filter.current_state non valido: {f_state!r}. Ammessi: "
                    f"tentative, confirmed, in_progress, done, not_done."
                )
            q = q.filter(Booking.state == cur_state_enum)

    bookings = q.order_by(Booking.start_datetime.asc()).all()
    if not bookings:
        raise ValueError("Nessun booking matcha la selezione")
    if len(bookings) > 200:
        raise ValueError(
            f"Selezione produce {len(bookings)} booking — limite 200 per chiamata. "
            f"Restringi `filter` (es. aggiungi date_from/date_to)."
        )

    # --- Apply per booking: skip se locked, altrimenti cambia stato
    changed: list = []
    skipped_locked: list = []
    skipped_in_batch: list = []
    skipped_already: list = []
    target_value = target_state.value

    for b in bookings:
        if b.state == target_state:
            skipped_already.append({"booking_id": b.id, "reason": f"già {target_value}"})
            continue
        # Slice locked? (JCL billed/paid con periodo che copre questo booking)
        try:
            from app.services.billing_slice_guard import find_blocking_slice, slice_lock_message
            sl = find_blocking_slice(db, b)
            if sl is not None:
                skipped_locked.append({
                    "booking_id": b.id,
                    "reason": slice_lock_message(sl),
                })
                continue
        except Exception:
            pass
        # JCL in batch di approvazione?
        if b.job_cost_line_id:
            jcl = db.query(JobCostLine).filter(JobCostLine.id == b.job_cost_line_id).first()
            if jcl and jcl.billing_status == JCLBillingStatus.in_batch:
                skipped_in_batch.append({
                    "booking_id": b.id,
                    "reason": (
                        f"JCL #{jcl.id} in BillingBatch di approvazione — "
                        f"il manager deve approvare/annullare prima."
                    ),
                })
                continue

        old_state_str = b.state.value if hasattr(b.state, "value") else str(b.state)
        apply_state_to_booking(b, target_state)
        if target_state == BookingState.not_done:
            b.not_done_reason = note
        else:
            b.not_done_reason = None

        # Recompute maturato se done (vedi planning.bulk_edit pattern α.66.5.1)
        if target_state == BookingState.done and b.job_cost_line_id:
            try:
                from app.services.cost_line_sync import recompute_for_booking
                recompute_for_booking(db, b)
            except Exception as _e:
                logger.warning(f"recompute_for_booking failed in bulk_status #{b.id}: {_e}")

        # Audit log
        try:
            db.add(BookingChange(
                booking_id=b.id,
                kind="ai_bulk_status_change",
                summary=f"AI bulk status: {old_state_str} → {target_value}" + (f" ({note})" if note else ""),
                payload={"old_state": old_state_str, "new_state": target_value, "note": note or None},
            ))
        except Exception:
            pass

        changed.append({"booking_id": b.id, "old_state": old_state_str, "new_state": target_value})

    return {
        "new_state": target_value,
        "new_state_label": state_label(target_state),
        "selected_count": len(bookings),
        "changed_count": len(changed),
        "skipped_locked_count": len(skipped_locked),
        "skipped_in_batch_count": len(skipped_in_batch),
        "skipped_already_count": len(skipped_already),
        "changed": changed[:50],
        "skipped_locked": skipped_locked[:20],
        "skipped_in_batch": skipped_in_batch[:20],
        "skipped_already": skipped_already[:20],
    }


# ── v3.5.0-alpha.172.78 (Bundle A1+A2) — Bulk split + bulk delete ──
# Shared selection helper riusato da bulk_split + bulk_delete.
# Stessa semantica filter di propose_bulk_booking_status_change.
def _resolve_bookings_for_bulk(db: Session, data: dict) -> list:
    """Risolvi una lista di Booking da `booking_ids` OPPURE `filter`.

    Stesso contratto di propose_bulk_booking_status_change (per coerenza
    cross-capability). Limite hard 200 booking. Raise ValueError con
    messaggio human-readable per AI.
    """
    from datetime import date as _d, datetime as _dt, time as _t
    from app.models import BookingState
    bids_raw = data.get("booking_ids")
    filter_in = data.get("filter")
    if bids_raw and filter_in:
        raise ValueError("Passa `booking_ids` OPPURE `filter`, non entrambi.")
    if not bids_raw and not filter_in:
        raise ValueError("Passa `booking_ids` (lista) o `filter` (criteri).")

    q = db.query(Booking).filter(
        Booking.tenant_id == current_tenant_id(),
        Booking.status != BookingStatus.cancelled,
    )
    if bids_raw:
        if not isinstance(bids_raw, list) or not bids_raw:
            raise ValueError("booking_ids deve essere una lista non vuota")
        try:
            bids = [int(x) for x in bids_raw]
        except (TypeError, ValueError):
            raise ValueError("booking_ids: tutti gli elementi devono essere interi")
        if len(bids) > 200:
            raise ValueError(f"Limite 200 booking per chiamata superato ({len(bids)})")
        q = q.filter(Booking.id.in_(bids))
    else:
        if not isinstance(filter_in, dict):
            raise ValueError("`filter` deve essere un oggetto")
        f_job = filter_in.get("job_id")
        f_project = filter_in.get("project_id")
        f_resource = filter_in.get("resource_id")
        f_from = filter_in.get("date_from")
        f_to = filter_in.get("date_to")
        f_state = filter_in.get("current_state")
        if not any([f_job, f_project, f_resource]):
            raise ValueError(
                "filter: almeno uno tra job_id, project_id, resource_id è "
                "obbligatorio (evita match accidentale tenant-wide)."
            )
        if f_job:
            q = q.filter(Booking.job_id == int(f_job))
        if f_project:
            jids = [j.id for j in db.query(Job).filter(Job.project_id == int(f_project)).all()]
            if not jids:
                raise ValueError(f"Progetto #{f_project}: nessun job trovato")
            q = q.filter(Booking.job_id.in_(jids))
        if f_resource:
            try:
                rid = int(f_resource)
            except (TypeError, ValueError):
                raise ValueError(f"filter.resource_id non numerico: {f_resource!r}")
            booking_ids_for_res = [
                a.booking_id for a in
                db.query(BookingAssignment).filter(BookingAssignment.resource_id == rid).all()
            ]
            if not booking_ids_for_res:
                raise ValueError(f"Risorsa #{rid}: nessun booking trovato")
            q = q.filter(Booking.id.in_(booking_ids_for_res))
        if f_from:
            try:
                d_from = _d.fromisoformat(str(f_from))
            except Exception:
                raise ValueError(f"filter.date_from non valido: {f_from!r}")
            q = q.filter(Booking.start_datetime >= _dt.combine(d_from, _t(0, 0)))
        if f_to:
            try:
                d_to = _d.fromisoformat(str(f_to))
            except Exception:
                raise ValueError(f"filter.date_to non valido: {f_to!r}")
            q = q.filter(Booking.start_datetime <= _dt.combine(d_to, _t(23, 59, 59)))
        if f_state:
            try:
                cur_state_enum = BookingState(str(f_state).strip().lower())
            except ValueError:
                raise ValueError(
                    f"filter.current_state non valido: {f_state!r}. Ammessi: "
                    f"tentative, confirmed, in_progress, done, not_done."
                )
            q = q.filter(Booking.state == cur_state_enum)

    bookings = q.order_by(Booking.start_datetime.asc()).all()
    if not bookings:
        raise ValueError("Nessun booking matcha la selezione")
    if len(bookings) > 200:
        raise ValueError(
            f"Selezione produce {len(bookings)} booking — limite 200 per chiamata. "
            f"Restringi `filter` (es. aggiungi date_from/date_to)."
        )
    return bookings


@ai_capability("propose_bulk_split_booking")
def _h_propose_bulk_split_booking(db: Session, data: dict) -> dict:
    """MUTATION. Re-splitta N booking esistenti in singolo Apply.

    Utile dopo cambio WHP, festività aggiunte, o quando AI ha creato
    serie monolitica e l'utente vuole spezzare con pausa pranzo.

    Selezione: `booking_ids` OPPURE `filter` (stessa semantica di
    propose_bulk_booking_status_change). Per ogni booking applica la
    stessa logica di `propose_split_booking` (atomico per booking).

    Skip granulare: slice locked, JCL in_batch, assignment vuoti.
    Conflict per-booking → loggato come failed (i restanti procedono).

    Payload: {
      "booking_ids"?: [int],
      "filter"?: {...},
    }
    """
    from datetime import datetime as _dt
    from app.models import BookingAssignment, ResourceUnavailability, UnavailabilityStatus
    from app.services.working_hours import split_booking_smart
    from app.services.booking_mutate import audit_booking_mutation
    from app.routers.planning import _resolve_policy_for_resource
    from app.services.billing_slice_guard import find_blocking_slice, slice_lock_message

    bookings = _resolve_bookings_for_bulk(db, data)
    split_ok: list = []
    skipped_locked: list = []
    skipped_in_batch: list = []
    skipped_no_assign: list = []
    failed: list = []

    for b in bookings:
        # Skip slice locked
        try:
            sl = find_blocking_slice(db, b)
            if sl is not None:
                skipped_locked.append({"booking_id": b.id, "reason": slice_lock_message(sl)})
                continue
        except Exception:
            pass
        # Skip JCL in_batch
        if b.job_cost_line_id:
            jcl = db.query(JobCostLine).filter(JobCostLine.id == b.job_cost_line_id).first()
            if jcl and jcl.billing_status == JCLBillingStatus.in_batch:
                skipped_in_batch.append({
                    "booking_id": b.id,
                    "reason": f"JCL #{jcl.id} in BillingBatch di approvazione",
                })
                continue
        if not b.assignments:
            skipped_no_assign.append({"booking_id": b.id, "reason": "nessun assignment da splittare"})
            continue

        resource_ids = sorted({a.resource_id for a in b.assignments})
        new_segments: list = []
        try:
            for rid in resource_ids:
                res_ass = [a for a in b.assignments if a.resource_id == rid]
                target_s = min(a.start_datetime for a in res_ass)
                target_e = max(a.end_datetime for a in res_ass)
                policy = _resolve_policy_for_resource(db, rid)
                if not policy:
                    new_segments.append({"resource_id": rid, "start_datetime": target_s, "end_datetime": target_e})
                    continue
                unavs = db.query(ResourceUnavailability).filter(
                    ResourceUnavailability.resource_id == rid,
                    ResourceUnavailability.status == UnavailabilityStatus.approved,
                ).all()
                slots = split_booking_smart(target_s, target_e, policy, unavs)
                if not slots:
                    raise ValueError(f"Risorsa #{rid}: range fuori orario lavorativo")
                for sl_ in slots:
                    new_segments.append({"resource_id": rid, "start_datetime": sl_.start, "end_datetime": sl_.end})

            # Conflict check escludendo current assignments
            existing_ids = [a.id for a in b.assignments]
            for seg in new_segments:
                q = db.query(BookingAssignment).join(Booking).filter(
                    Booking.tenant_id == 1,
                    Booking.status != BookingStatus.cancelled,
                    BookingAssignment.resource_id == seg["resource_id"],
                    BookingAssignment.start_datetime < seg["end_datetime"],
                    BookingAssignment.end_datetime > seg["start_datetime"],
                )
                if existing_ids:
                    q = q.filter(~BookingAssignment.id.in_(existing_ids))
                c = q.first()
                if c:
                    raise ValueError(
                        f"Conflitto risorsa #{seg['resource_id']} "
                        f"{seg['start_datetime']:%Y-%m-%d %H:%M}–{seg['end_datetime']:%H:%M} "
                        f"(vs assignment #{c.id})"
                    )

            # Apply: replace-all
            for old in list(b.assignments):
                db.delete(old)
            db.flush()
            for seg in new_segments:
                db.add(BookingAssignment(
                    booking_id=b.id, resource_id=seg["resource_id"],
                    start_datetime=seg["start_datetime"], end_datetime=seg["end_datetime"],
                ))
            b.start_datetime = min(seg["start_datetime"] for seg in new_segments)
            b.end_datetime = max(seg["end_datetime"] for seg in new_segments)

            try:
                from app.services.cost_line_sync import recompute_for_booking
                recompute_for_booking(db, b)
            except Exception as _e:
                logger.warning(f"recompute_for_booking failed in bulk_split #{b.id}: {_e}")
            try:
                audit_booking_mutation(
                    db, b, kind="ai_bulk_split",
                    summary=f"AI bulk split → {len(new_segments)} segmenti",
                    payload={"segments": len(new_segments), "resources": resource_ids},
                )
            except Exception:
                pass

            split_ok.append({
                "booking_id": b.id,
                "segments_count": len(new_segments),
                "resources_count": len(resource_ids),
            })
        except ValueError as ve:
            failed.append({"booking_id": b.id, "reason": str(ve)})
        except Exception as exc:
            failed.append({"booking_id": b.id, "reason": f"errore inatteso: {exc}"})

    return {
        "selected_count": len(bookings),
        "split_count": len(split_ok),
        "skipped_locked_count": len(skipped_locked),
        "skipped_in_batch_count": len(skipped_in_batch),
        "skipped_no_assign_count": len(skipped_no_assign),
        "failed_count": len(failed),
        "split": split_ok[:50],
        "skipped_locked": skipped_locked[:20],
        "skipped_in_batch": skipped_in_batch[:20],
        "skipped_no_assign": skipped_no_assign[:20],
        "failed": failed[:20],
    }


@ai_capability("propose_bulk_delete_booking")
def _h_propose_bulk_delete_booking(db: Session, data: dict) -> dict:
    """MUTATION. Soft-delete N booking in singolo Apply (status=cancelled).

    Selezione: `booking_ids` OPPURE `filter` (stessa semantica di
    propose_bulk_booking_status_change). Soft-delete recuperabile da
    cestino. Recompute cost line per ognuno (i done escono dal maturato).

    Skip granulare: slice locked, JCL in_batch, già cancellati.

    Payload: {
      "booking_ids"?: [int],
      "filter"?: {...},
      "reason"?: str (motivo applicato a tutti)
    }
    """
    from app.models import BookingState
    from app.services.billing_slice_guard import find_blocking_slice, slice_lock_message

    bookings = _resolve_bookings_for_bulk(db, data)
    reason = (data.get("reason") or "").strip() or None
    cancelled: list = []
    skipped_locked: list = []
    skipped_in_batch: list = []

    for b in bookings:
        # Skip slice locked
        try:
            sl = find_blocking_slice(db, b)
            if sl is not None:
                skipped_locked.append({"booking_id": b.id, "reason": slice_lock_message(sl)})
                continue
        except Exception:
            pass
        # Skip JCL in_batch
        if b.job_cost_line_id:
            jcl = db.query(JobCostLine).filter(JobCostLine.id == b.job_cost_line_id).first()
            if jcl and jcl.billing_status == JCLBillingStatus.in_batch:
                skipped_in_batch.append({
                    "booking_id": b.id,
                    "reason": f"JCL #{jcl.id} in BillingBatch di approvazione",
                })
                continue

        b.status = BookingStatus.cancelled
        b.state = BookingState.cancelled
        if reason:
            existing = b.notes or ""
            b.notes = (existing + ("\n" if existing else "") + f"[AI bulk cancel] {reason}").strip()
        try:
            from app.services.cost_line_sync import recompute_for_booking
            recompute_for_booking(db, b)
        except Exception as _e:
            logger.warning(f"recompute_for_booking failed in bulk_delete #{b.id}: {_e}")
        try:
            db.add(BookingChange(
                booking_id=b.id, kind="ai_bulk_delete",
                summary=f"AI bulk cancel" + (f": {reason}" if reason else ""),
                payload={"reason": reason},
            ))
        except Exception:
            pass
        cancelled.append({"booking_id": b.id})

    return {
        "selected_count": len(bookings),
        "cancelled_count": len(cancelled),
        "skipped_locked_count": len(skipped_locked),
        "skipped_in_batch_count": len(skipped_in_batch),
        "cancelled": cancelled[:100],
        "skipped_locked": skipped_locked[:20],
        "skipped_in_batch": skipped_in_batch[:20],
        "reason": reason,
    }


@ai_capability("query_project_finance")
def _h_query_project_finance(db: Session, data: dict) -> dict:
    """READONLY. Stato finanziario aggregato di un progetto: quotato,
    maturato, atteso, spese, margine, fatturato, incassato, ripartizione
    JCL per billing_status, top job per scostamento.

    Payload: {"project_id": int}
    """
    from sqlalchemy import func as _func
    from app.models import Expense, Invoice
    from app.models.models import InvoiceStatus
    pid = int(data.get("project_id") or 0)
    if not pid:
        raise ValueError("project_id obbligatorio")
    proj = db.query(Project).filter(
        Project.id == pid, Project.tenant_id == current_tenant_id()
    ).first()
    if not proj:
        raise ValueError(f"Progetto #{pid} non trovato")

    jobs = db.query(Job).filter(Job.project_id == pid).all()
    if not jobs:
        return {
            "project_id": pid, "project_code": proj.code, "project_title": proj.title,
            "jobs_count": 0, "summary": {}, "billing_status_breakdown": {},
            "invoices": {}, "top_jobs_by_variance": [],
        }
    job_ids = [j.id for j in jobs]

    # JCL aggregati
    cost_lines = []
    for j in jobs:
        cost_lines.extend(j.cost_lines)
    total_quoted   = sum(l.total_quoted   or 0 for l in cost_lines)
    total_accrued  = sum(l.total_accrued  or 0 for l in cost_lines)
    total_expected = sum(l.total_expected or 0 for l in cost_lines)
    budget_quoted  = sum(j.budget_quoted  or 0 for j in jobs)

    # Spese
    total_expenses = db.query(_func.sum(Expense.amount)).filter(
        Expense.job_id.in_(job_ids)
    ).scalar() or 0

    # Fatturato (Invoice sent/paid) + incassato (Invoice paid)
    invoiced = db.query(_func.sum(Invoice.total)).filter(
        Invoice.job_id.in_(job_ids),
        Invoice.status.in_([InvoiceStatus.sent, InvoiceStatus.paid]),
    ).scalar() or 0
    paid = db.query(_func.sum(Invoice.total)).filter(
        Invoice.job_id.in_(job_ids),
        Invoice.status == InvoiceStatus.paid,
    ).scalar() or 0

    # Billing status breakdown su JCL
    bs = {"not_billed": 0.0, "in_batch": 0.0, "billed": 0.0, "paid": 0.0, "lost": 0.0}
    for l in cost_lines:
        st = l.billing_status.value if l.billing_status else "not_billed"
        amt = (l.billed_amount if st in ("billed", "paid") and l.billed_amount is not None
               else l.total_accrued)
        if st in bs:
            bs[st] += amt or 0

    margin = total_quoted - (total_expected + (total_expenses or 0))

    # Top 5 job per scostamento (over-under = quoted − expected)
    job_variances = []
    for j in jobs:
        jq = sum(l.total_quoted   or 0 for l in j.cost_lines)
        je = sum(l.total_expected or 0 for l in j.cost_lines)
        job_variances.append({
            "job_id": j.id, "code": j.code, "title": j.title,
            "status": j.status.value if hasattr(j.status, "value") else str(j.status),
            "quoted": round(jq, 2), "expected": round(je, 2),
            "variance": round(jq - je, 2),
        })
    job_variances.sort(key=lambda x: x["variance"])  # più rosso prima

    return {
        "project_id": pid,
        "project_code": proj.code,
        "project_title": proj.title,
        "jobs_count": len(jobs),
        "summary": {
            "budget_quoted":  round(budget_quoted, 2),
            "total_quoted":   round(total_quoted, 2),
            "total_accrued":  round(total_accrued, 2),
            "total_expected": round(total_expected, 2),
            "total_expenses": round(total_expenses, 2),
            "margin":         round(margin, 2),
            "over_under":     round(total_quoted - total_expected, 2),
        },
        "billing_status_breakdown": {k: round(v, 2) for k, v in bs.items()},
        "invoices": {
            "invoiced": round(invoiced, 2),
            "paid":     round(paid, 2),
            "to_collect": round((invoiced or 0) - (paid or 0), 2),
        },
        "top_jobs_by_variance": job_variances[:5],
    }


# ── Capitolati → quote (v3.5.0-alpha.69) ──────────────────────

@ai_capability("propose_quote_from_template")
def _h_propose_quote_from_template(db: Session, data: dict) -> dict:
    """MUTATION. Carica suggested_items di un DeliveryTemplate dentro una
    quote esistente (bulk-add). Skip duplicati + voci con price_item
    mancante. Idempotente."""
    from app.models import DeliveryTemplate, PriceLevel
    # Resolve template
    t = None
    tid = data.get("template_id")
    if tid:
        t = db.query(DeliveryTemplate).filter(
            DeliveryTemplate.id == int(tid),
            DeliveryTemplate.tenant_id == current_tenant_id(),
        ).first()
    if not t:
        code = (data.get("template_code") or "").strip().upper()
        if code:
            t = db.query(DeliveryTemplate).filter(
                DeliveryTemplate.code == code,
                DeliveryTemplate.tenant_id == current_tenant_id(),
            ).first()
    if not t:
        raise ValueError(
            f"Template non trovato (template_id={tid!r}, template_code={data.get('template_code')!r})."
        )
    items = t.suggested_items or []
    if not items:
        raise ValueError(
            f"Il template {t.code} non ha suggested_items configurate. "
            "Vai in /delivery-templates e popola le voci suggerite prima."
        )
    # Resolve quote
    q = _resolve_quote(db, data)
    if q.status in (QuoteStatus.approved, QuoteStatus.rejected):
        raise ValueError(f"Quote {q.number} in stato {q.status.value}, non modificabile")
    # Price level
    level_str = (data.get("price_level") or "list_price").strip()
    try:
        price_level = PriceLevel(level_str)
    except ValueError:
        price_level = PriceLevel.list_price
    existing_pi = {l.price_item_id for l in q.lines if l.price_item_id}
    sort_order = max((l.sort_order for l in q.lines), default=0)
    added = 0
    skipped_dup = 0
    skipped_missing = 0
    section_counters: dict[str, int] = {}
    for it in items:
        pid = it.get("price_item_id")
        if not pid:
            skipped_missing += 1
            continue
        if pid in existing_pi:
            skipped_dup += 1
            continue
        item = db.query(PriceItem).filter(
            PriceItem.id == int(pid),
            PriceItem.tenant_id == current_tenant_id(),
            PriceItem.is_active == True,  # noqa: E712
        ).first()
        if not item:
            skipped_missing += 1
            continue
        price = {
            PriceLevel.list_price: item.price_list,
            PriceLevel.average: item.price_average,
            PriceLevel.low: item.price_low,
        }.get(price_level, item.price_list) or 0.0
        section = (it.get("section") or "A").strip().upper()[:1]
        section_counters[section] = section_counters.get(section, 0) + 1
        position = f"{section}.{section_counters[section]}"
        sort_order += 10
        qty = float(it.get("qty_hint") or 1)
        from app.models import QuoteLine
        line = QuoteLine(
            quote_id=q.id,
            description=item.name,
            section=section,
            position=position,
            detail=(it.get("notes") or None),
            quantity=qty,
            unit=item.unit,
            price_level=price_level,
            unit_price=price,
            allowance=0.0,
            line_discount_pct=0.0,
            total=0.0,
            hardcosts=0.0,
            price_item_id=item.id,
            sort_order=sort_order,
            is_optional=False,
        )
        db.add(line)
        added += 1
        existing_pi.add(item.id)
    if added > 0:
        from app.routers.quotes import _recalc_quote
        db.flush()
        db.refresh(q)
        _recalc_quote(q)
    return {
        "ok": True,
        "template_id": t.id,
        "template_code": t.code,
        "quote_id": q.id,
        "quote_number": q.number,
        "added": added,
        "skipped_duplicate": skipped_dup,
        "skipped_missing": skipped_missing,
        "message": (
            f"Aggiunte {added} righe da template {t.code} alla quote {q.number}. "
            f"({skipped_dup} duplicati + {skipped_missing} mancanti saltati)"
        ),
    }


# ── Asset inventory AI (v3.5.0-alpha.76) ──────────────────────

@ai_capability("query_physical_assets")
def _h_query_physical_assets(db: Session, data: dict) -> dict:
    from app.models import PhysicalAsset, PhysicalAssetKind, AssetOwnerType
    q = db.query(PhysicalAsset).filter(
        PhysicalAsset.tenant_id == current_tenant_id(),
        PhysicalAsset.deleted_at.is_(None),
    )
    if data.get("kind"):
        try: q = q.filter(PhysicalAsset.kind == PhysicalAssetKind(data["kind"]))
        except ValueError: pass
    if data.get("owner_type"):
        try: q = q.filter(PhysicalAsset.owner_type == AssetOwnerType(data["owner_type"]))
        except ValueError: pass
    if data.get("client_id"):
        q = q.filter(PhysicalAsset.owner_client_id == int(data["client_id"]))
    if data.get("logistics_status"):
        q = q.filter(PhysicalAsset.logistics_status == data["logistics_status"])
    qq = (data.get("q") or "").strip().lower()
    rows = q.order_by(PhysicalAsset.created_at.desc()).limit(int(data.get("limit") or 50)).all()
    if qq:
        rows = [
            r for r in rows
            if qq in (r.label or "").lower()
            or qq in (r.serial_number or "").lower()
            or qq in (r.barcode or "").lower()
            or qq in (r.location or "").lower()
        ]
    return {
        "count": len(rows),
        "assets": [
            {
                "id": r.id, "label": r.label,
                "kind": r.kind.value if r.kind else None,
                "owner_type": r.owner_type.value if r.owner_type else None,
                "owner_client_id": r.owner_client_id,
                "serial_number": r.serial_number, "barcode": r.barcode,
                "capacity_gb": r.capacity_gb, "location": r.location,
                "logistics_status": r.logistics_status,
            }
            for r in rows
        ],
    }


@ai_capability("query_asset_contents")
def _h_query_asset_contents(db: Session, data: dict) -> dict:
    from app.models import PhysicalAsset, AssetMembership, Asset
    pa = None
    pid = data.get("physical_asset_id")
    if pid:
        pa = db.query(PhysicalAsset).filter(
            PhysicalAsset.id == int(pid),
            PhysicalAsset.tenant_id == current_tenant_id(),
        ).first()
    if not pa:
        lbl = (data.get("label") or "").strip()
        if lbl:
            pa = db.query(PhysicalAsset).filter(
                PhysicalAsset.label == lbl,
                PhysicalAsset.tenant_id == current_tenant_id(),
            ).first()
    if not pa:
        raise ValueError(
            f"Asset fisico non trovato (id={pid!r}, label={data.get('label')!r})"
        )
    include_removed = bool(data.get("include_removed", False))
    q = db.query(AssetMembership).filter(
        AssetMembership.physical_asset_id == pa.id,
        AssetMembership.tenant_id == current_tenant_id(),
    )
    if not include_removed:
        q = q.filter(AssetMembership.removed_at.is_(None))
    rows = q.order_by(AssetMembership.added_at.desc()).all()
    a_ids = list({r.asset_id for r in rows})
    a_map = {a.id: a for a in db.query(Asset).filter(Asset.id.in_(a_ids)).all()} if a_ids else {}
    return {
        "physical_asset_id": pa.id,
        "physical_asset_label": pa.label,
        "physical_asset_kind": pa.kind.value if pa.kind else None,
        "count": len(rows),
        "contents": [
            {
                "membership_id": r.id,
                "asset_id": r.asset_id,
                "asset_name": (a_map.get(r.asset_id).original_name if a_map.get(r.asset_id) else None),
                "path_on_media": r.path_on_media,
                "checksum": r.checksum,
                "file_size": r.file_size,
                "added_at": str(r.added_at)[:19] if r.added_at else None,
                "removed_at": str(r.removed_at)[:19] if r.removed_at else None,
                "is_present": r.removed_at is None,
            }
            for r in rows
        ],
    }


@ai_capability("propose_asset_movement")
def _h_propose_asset_movement(db: Session, data: dict) -> dict:
    """MUTATION. Crea AssetMovement per PhysicalAsset (DDT auto)."""
    from app.models import PhysicalAsset, AssetMovement, AssetMovementType
    pa = None
    pid = data.get("physical_asset_id")
    if pid:
        pa = db.query(PhysicalAsset).filter(
            PhysicalAsset.id == int(pid),
            PhysicalAsset.tenant_id == current_tenant_id(),
        ).first()
    if not pa:
        lbl = (data.get("asset_label") or "").strip()
        if lbl:
            pa = db.query(PhysicalAsset).filter(
                PhysicalAsset.label == lbl,
                PhysicalAsset.tenant_id == current_tenant_id(),
            ).first()
    if not pa:
        raise ValueError("Asset fisico non trovato")
    try:
        mt = AssetMovementType(data.get("movement_type") or "")
    except ValueError:
        raise ValueError(f"movement_type non valido: {data.get('movement_type')}")
    from app.routers.physical_assets import _next_ddt_number
    ddt = _next_ddt_number(db)
    m = AssetMovement(
        tenant_id=current_tenant_id(),
        physical_asset_id=pa.id,
        movement_type=mt,
        delivery_note_number=ddt,
        from_party=(data.get("from_party") or "").strip() or None,
        to_party=(data.get("to_party") or "").strip() or None,
        carrier=(data.get("carrier") or "").strip() or None,
        tracking_number=(data.get("tracking_number") or "").strip() or None,
        package_count=int(data.get("package_count") or 1),
        total_weight_kg=data.get("total_weight_kg"),
        notes=(data.get("notes") or "").strip() or None,
    )
    db.add(m); db.flush()
    return {
        "ok": True,
        "movement_id": m.id,
        "delivery_note_number": ddt,
        "physical_asset_id": pa.id,
        "physical_asset_label": pa.label,
        "movement_type": mt.value,
        "message": f"Movimento {mt.value} creato per {pa.label} con DDT {ddt}. Conferma consegna a parte.",
    }


# ── Query supplier / fatture passive read-only (v3.5.0-alpha.71) ──

@ai_capability("query_suppliers")
def _h_query_suppliers(db: Session, data: dict) -> dict:
    """READONLY. Lista fornitori con KPI outstanding + overdue count.
    Filtri opzionali: q (nome contiene), only_with_outstanding."""
    from app.models import Supplier, SupplierInvoice, SupplierInvoiceStatus
    from datetime import date as _d
    q_str = (data.get("q") or "").strip().lower()
    only_outstanding = bool(data.get("only_with_outstanding", False))
    rows = db.query(Supplier).filter(
        Supplier.tenant_id == current_tenant_id(),
        Supplier.deleted_at.is_(None),
        Supplier.is_active == True,  # noqa: E712
    ).all()
    if q_str:
        rows = [r for r in rows if q_str in (r.name or "").lower()]
    today = _d.today()
    out = []
    for s in rows:
        invs = db.query(SupplierInvoice).filter(
            SupplierInvoice.supplier_id == s.id,
            SupplierInvoice.tenant_id == current_tenant_id(),
            SupplierInvoice.deleted_at.is_(None),
            SupplierInvoice.payment_status != SupplierInvoiceStatus.cancelled,
        ).all()
        outstanding = sum(
            (i.amount_total or 0) - (i.amount_paid or 0)
            for i in invs
            if i.payment_status != SupplierInvoiceStatus.paid
        )
        overdue = sum(
            1 for i in invs
            if i.due_date and i.due_date < today
            and i.payment_status != SupplierInvoiceStatus.paid
        )
        if only_outstanding and outstanding <= 0:
            continue
        out.append({
            "supplier_id": s.id,
            "name": s.name,
            "vat_number": s.vat_number,
            "invoices_count": len(invs),
            "outstanding": round(outstanding, 2),
            "overdue_count": overdue,
        })
    out.sort(key=lambda r: r["outstanding"], reverse=True)
    return {
        "count": len(out),
        "suppliers": out[:50],
        "total_outstanding": round(sum(r["outstanding"] for r in out), 2),
    }


@ai_capability("query_supplier_invoices")
def _h_query_supplier_invoices(db: Session, data: dict) -> dict:
    """READONLY. Lista fatture passive filtrate.
    Filtri: supplier_id|supplier_name, status (unpaid/partial/paid),
    only_overdue, project_id, job_id, limit (default 30)."""
    from app.models import Supplier, SupplierInvoice, SupplierInvoiceStatus
    from datetime import date as _d
    q = db.query(SupplierInvoice).options(
        joinedload(SupplierInvoice.supplier)
    ).filter(
        SupplierInvoice.tenant_id == current_tenant_id(),
        SupplierInvoice.deleted_at.is_(None),
    )
    sup_id = data.get("supplier_id")
    if sup_id:
        q = q.filter(SupplierInvoice.supplier_id == int(sup_id))
    sup_name = (data.get("supplier_name") or "").strip()
    if sup_name and not sup_id:
        sup = db.query(Supplier).filter(
            Supplier.name == sup_name,
            Supplier.tenant_id == current_tenant_id(),
            Supplier.deleted_at.is_(None),
        ).first()
        if sup:
            q = q.filter(SupplierInvoice.supplier_id == sup.id)
        else:
            return {"count": 0, "invoices": [], "message": f"Fornitore '{sup_name}' non trovato"}
    status = (data.get("status") or "").strip()
    if status:
        try:
            st = SupplierInvoiceStatus(status)
            q = q.filter(SupplierInvoice.payment_status == st)
        except ValueError:
            raise ValueError(f"Stato non valido: {status}")
    if data.get("only_overdue"):
        q = q.filter(
            SupplierInvoice.due_date < _d.today(),
            SupplierInvoice.payment_status.in_([
                SupplierInvoiceStatus.unpaid, SupplierInvoiceStatus.partial,
            ]),
        )
    if data.get("project_id"):
        q = q.filter(SupplierInvoice.project_id == int(data["project_id"]))
    if data.get("job_id"):
        q = q.filter(SupplierInvoice.job_id == int(data["job_id"]))
    limit = min(int(data.get("limit") or 30), 100)
    rows = q.order_by(SupplierInvoice.issue_date.desc()).limit(limit).all()
    return {
        "count": len(rows),
        "invoices": [
            {
                "id": i.id,
                "supplier_id": i.supplier_id,
                "supplier_name": i.supplier.name if i.supplier else None,
                "number": i.number,
                "issue_date": str(i.issue_date) if i.issue_date else None,
                "due_date": str(i.due_date) if i.due_date else None,
                "amount_net": i.amount_net,
                "amount_total": i.amount_total,
                "amount_paid": i.amount_paid,
                "outstanding": round((i.amount_total or 0) - (i.amount_paid or 0), 2),
                "status": i.payment_status.value if i.payment_status else None,
            }
            for i in rows
        ],
    }


# ── Send invoice email (v3.5.0-alpha.130) ─────────────────────

@ai_capability("propose_send_invoice_email")
def _h_propose_send_invoice_email(db: Session, data: dict) -> dict:
    """MUTATION. Invia fattura via email cliente con PDF allegato.

    Args (uno fra invoice_id/invoice_number richiesto):
    - invoice_id: ID fattura
    - invoice_number: fallback se ID ignoto, cerca per number
    - recipient_override: email diverso da admin_email cliente (opzionale)

    Riusa `app.services.invoice_email.send_invoice_via_smtp`. Errori
    sollevati come ValueError per integration con apply_action.
    """
    from app.services.invoice_email import send_invoice_via_smtp, InvoiceEmailError
    invoice_id = data.get("invoice_id")
    invoice_number = (data.get("invoice_number") or "").strip()
    if not invoice_id and invoice_number:
        from app.models import Invoice as _Inv
        row = db.query(_Inv).filter(
            _Inv.number == invoice_number,
        ).first()
        if not row:
            raise ValueError(f"Fattura con numero '{invoice_number}' non trovata")
        invoice_id = row.id
    if not invoice_id:
        raise ValueError("Manca invoice_id o invoice_number")
    recipient = (data.get("recipient_override") or "").strip() or None
    try:
        result = send_invoice_via_smtp(db, int(invoice_id), recipient_override=recipient)
    except InvoiceEmailError as e:
        raise ValueError(f"[{e.code}] {e.message}")
    return result


# ── Filesystem asset library query (v3.5.0-alpha.129) ────────

@ai_capability("query_filesystem")
def _h_query_filesystem(db: Session, data: dict) -> dict:
    """READONLY. Lista file/cartelle in un path filesystem.

    Sicurezza:
    - Path richiesto deve essere ENTRO la whitelist `Tenant.fs_scan_allowed_paths`.
    - No path traversal (resolve + relative_to check).
    - Limite max_depth (≤8) e max_results (≤500) per evitare scan invasivi.

    Pattern uso: AI assistente domanda "cosa c'è in X" e fornisce path
    autorizzato. Risposta include nome relativo, size, mtime, mime_type.
    """
    from pathlib import Path as _P
    import fnmatch as _fnm
    import mimetypes as _mime
    from datetime import datetime as _dt
    from app.models import Tenant as _Tenant

    raw_path = (data.get("path") or "").strip()
    if not raw_path:
        raise ValueError("Manca 'path'")
    glob_pattern = (data.get("glob_pattern") or "").strip()
    max_depth = max(1, min(int(data.get("max_depth") or 4), 8))
    max_results = max(1, min(int(data.get("max_results") or 100), 500))

    # Whitelist tenant
    t = db.query(_Tenant).filter(_Tenant.id == current_tenant_id()).first()
    allowed = t.fs_scan_allowed_paths if t else None
    if not allowed:
        return {
            "error": "Nessun path filesystem autorizzato per questo tenant. "
                     "Configura whitelist in /settings → fs-scan-paths.",
            "files": [],
            "count": 0,
        }

    try:
        target = _P(raw_path).expanduser().resolve(strict=False)
    except (OSError, RuntimeError) as e:
        return {"error": f"Path non valido: {e}", "files": [], "count": 0}

    # Verifica target sia dentro almeno uno dei path autorizzati
    target_str = str(target).lower()
    authorized = False
    for p in allowed:
        try:
            allow_p = _P(p).expanduser().resolve(strict=False)
        except Exception:
            continue
        try:
            target.relative_to(allow_p)
            authorized = True
            break
        except ValueError:
            # match prefix case-insensitive su windows (resolve può differire)
            if target_str.startswith(str(allow_p).lower()):
                authorized = True
                break
    if not authorized:
        return {
            "error": f"Path '{raw_path}' fuori dalla whitelist autorizzata "
                     f"(consentiti: {allowed}).",
            "files": [],
            "count": 0,
        }

    if not target.exists():
        return {"error": f"Path non esistente: {target}", "files": [], "count": 0}
    if not target.is_dir():
        # Singolo file: ritorna metadata
        try:
            st = target.stat()
            mime, _ = _mime.guess_type(target.name)
            return {
                "count": 1,
                "files": [{
                    "name": target.name,
                    "relative_path": target.name,
                    "is_dir": False,
                    "size": st.st_size,
                    "size_human": _human_size(st.st_size),
                    "mtime": _dt.fromtimestamp(st.st_mtime).isoformat(),
                    "mime_type": mime,
                }],
                "base_path": str(target.parent),
            }
        except OSError as e:
            return {"error": str(e), "files": [], "count": 0}

    # Walk con depth limit
    results: list[dict] = []
    base = target

    def _walk(d: _P, depth: int):
        if len(results) >= max_results:
            return
        if depth > max_depth:
            return
        try:
            for child in sorted(d.iterdir()):
                if len(results) >= max_results:
                    return
                try:
                    st = child.stat()
                except OSError:
                    continue
                is_dir = child.is_dir()
                rel = child.relative_to(base).as_posix()
                if glob_pattern and not is_dir:
                    if not _fnm.fnmatch(child.name, glob_pattern):
                        if depth < max_depth:
                            continue
                        continue
                mime = None
                if not is_dir:
                    mime, _ = _mime.guess_type(child.name)
                results.append({
                    "name": child.name,
                    "relative_path": rel,
                    "is_dir": is_dir,
                    "size": st.st_size if not is_dir else None,
                    "size_human": _human_size(st.st_size) if not is_dir else None,
                    "mtime": _dt.fromtimestamp(st.st_mtime).isoformat(),
                    "mime_type": mime,
                })
                if is_dir:
                    _walk(child, depth + 1)
        except PermissionError:
            return

    _walk(base, 1)
    truncated = len(results) >= max_results
    return {
        "count": len(results),
        "files": results,
        "base_path": str(base),
        "glob_pattern": glob_pattern or None,
        "truncated": truncated,
    }


def _human_size(size: int) -> str:
    """Formatta byte in KB/MB/GB human-readable."""
    if size is None:
        return ""
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024:
            return f"{size:.1f} {unit}" if unit != "B" else f"{size} B"
        size /= 1024
    return f"{size:.1f} PB"


# ── Supplier / fatture passive (v3.5.0-alpha.68.5) ────────────

@ai_capability("propose_supplier")
def _h_propose_supplier(db: Session, data: dict) -> dict:
    """MUTATION. Crea nuovo fornitore (anagrafica commessa esterna).
    Solo `name` obbligatorio."""
    from app.models import Supplier
    name = (data.get("name") or "").strip()
    if not name:
        raise ValueError("Manca 'name'")
    s = Supplier(
        tenant_id=current_tenant_id(),
        name=name,
        vat_number=(data.get("vat_number") or "").strip() or None,
        tax_code=(data.get("tax_code") or "").strip() or None,
        contact_email=(data.get("contact_email") or "").strip() or None,
        contact_phone=(data.get("contact_phone") or "").strip() or None,
        address=(data.get("address") or "").strip() or None,
        iban=(data.get("iban") or "").strip() or None,
        default_payment_terms_days=data.get("default_payment_terms_days"),
        notes=(data.get("notes") or "").strip() or None,
    )
    db.add(s)
    db.flush()
    return {
        "created": True,
        "supplier_id": s.id,
        "name": s.name,
        "message": f"Fornitore '{s.name}' creato con id={s.id}.",
    }


@ai_capability("propose_supplier_invoice")
def _h_propose_supplier_invoice(db: Session, data: dict) -> dict:
    """MUTATION. Registra una fattura passiva. Richiede supplier_id o
    supplier_name esistente, number, issue_date, amount_net."""
    from app.models import Supplier, SupplierInvoice, SupplierInvoiceStatus
    from datetime import date as _d, timedelta
    # Resolve supplier
    sup_id = data.get("supplier_id")
    sup = None
    if sup_id:
        sup = db.query(Supplier).filter(
            Supplier.id == int(sup_id),
            Supplier.tenant_id == current_tenant_id(),
            Supplier.deleted_at.is_(None),
        ).first()
    if not sup:
        name = (data.get("supplier_name") or "").strip()
        if name:
            sup = db.query(Supplier).filter(
                Supplier.name == name,
                Supplier.tenant_id == current_tenant_id(),
                Supplier.deleted_at.is_(None),
            ).first()
    if not sup:
        raise ValueError(
            f"Fornitore non trovato (supplier_id={sup_id!r}, "
            f"supplier_name={data.get('supplier_name')!r}). "
            "Usa propose_supplier prima per crearlo."
        )
    number = (data.get("number") or "").strip()
    if not number:
        raise ValueError("Manca 'number'")
    issue_str = data.get("issue_date")
    if not issue_str:
        raise ValueError("Manca 'issue_date' (YYYY-MM-DD)")
    issue_date = _d.fromisoformat(issue_str) if isinstance(issue_str, str) else issue_str
    amount_net = float(data.get("amount_net") or 0)
    if amount_net <= 0:
        raise ValueError("'amount_net' deve essere > 0")
    vat_rate = float(data.get("vat_rate") if data.get("vat_rate") is not None else 22.0)
    amount_vat = round(amount_net * (vat_rate / 100.0), 2)
    amount_total = round(amount_net + amount_vat, 2)
    amount_paid = float(data.get("amount_paid") or 0)
    # Pre-check unicità (supplier+number)
    dup = db.query(SupplierInvoice).filter(
        SupplierInvoice.supplier_id == sup.id,
        SupplierInvoice.number == number,
        SupplierInvoice.tenant_id == current_tenant_id(),
        SupplierInvoice.deleted_at.is_(None),
    ).first()
    if dup:
        raise ValueError(f"Fattura {number} già registrata per {sup.name}")
    # due_date: explicit, oppure derivato da terms
    due_date = None
    due_str = data.get("due_date")
    if due_str:
        due_date = _d.fromisoformat(due_str) if isinstance(due_str, str) else due_str
    elif sup.default_payment_terms_days:
        due_date = issue_date + timedelta(days=sup.default_payment_terms_days)
    # status
    if amount_paid <= 0:
        status = SupplierInvoiceStatus.unpaid
    elif amount_paid >= amount_total:
        status = SupplierInvoiceStatus.paid
    else:
        status = SupplierInvoiceStatus.partial
    inv = SupplierInvoice(
        tenant_id=current_tenant_id(),
        supplier_id=sup.id,
        number=number,
        issue_date=issue_date,
        due_date=due_date,
        project_id=data.get("project_id"),
        job_id=data.get("job_id"),
        job_cost_line_id=data.get("job_cost_line_id"),
        amount_net=amount_net,
        vat_rate=vat_rate,
        amount_vat=amount_vat,
        amount_total=amount_total,
        currency=(data.get("currency") or "EUR").upper(),
        payment_status=status,
        amount_paid=amount_paid,
        notes=(data.get("notes") or "").strip() or None,
    )
    db.add(inv)
    db.flush()
    return {
        "created": True,
        "supplier_invoice_id": inv.id,
        "supplier_id": sup.id,
        "supplier_name": sup.name,
        "number": inv.number,
        "amount_total": inv.amount_total,
        "payment_status": status.value,
        "message": (
            f"Fattura passiva {inv.number} da {sup.name} registrata: "
            f"€{inv.amount_total:.2f} ({status.value})."
        ),
    }


@ai_capability("propose_transmit_to_billing")
def _h_propose_transmit_to_billing(db: Session, data: dict) -> dict:
    """MUTATION. Trasmetti il maturato di un progetto come BillingBatch
    in stato draft. Equivalente al bottone "Trasmetti" dal Cost Report
    ma invocato dall'AI.

    Payload: {"project_id": int, "include_extras"?: bool, "notes"?: str}
    """
    from app.routers.billing import _transmit_core
    return _transmit_core(
        db,
        project_id=int(data["project_id"]),
        include_extras=bool(data.get("include_extras", True)),
        notes=(data.get("notes") or None),
    )


# ── Phantom / Quotazione a Consuntivo (v3.5.0-alpha.171.6 Step 8) ──

@ai_capability("propose_promote_phantom")
def _h_propose_promote_phantom(db: Session, data: dict) -> dict:
    """MUTATION. Promuove una Quotazione a Consuntivo standby a quote
    effettiva (is_phantom=False, phantom_status=promoted). Lo status quote
    (di solito approved) resta invariato.

    Payload: {"quote_id": int} (PK numerico Consuntivo).
    """
    from app.models import PhantomStatus
    qid = data.get("quote_id")
    if not qid:
        raise ValueError("quote_id richiesto")
    q = db.query(Quote).filter(
        Quote.id == int(qid),
        Quote.tenant_id == current_tenant_id(),
    ).first()
    if not q:
        raise ValueError(f"Quote {qid} non trovata")
    if not q.is_phantom:
        raise ValueError(f"Quote {q.number} non è Quotazione a Consuntivo (is_phantom=False)")
    if q.phantom_status != PhantomStatus.standby:
        raise ValueError(
            f"Quote {q.number} è in stato '{q.phantom_status.value if q.phantom_status else 'unknown'}', "
            f"solo standby può essere promossa."
        )
    q.is_phantom = False
    q.phantom_status = PhantomStatus.promoted
    db.commit()
    return {
        "quote_id": q.id, "quote_number": q.number,
        "status": q.status.value,
        "phantom_status": q.phantom_status.value,
        "promoted": True,
    }


@ai_capability("propose_merge_phantom")
def _h_propose_merge_phantom(db: Session, data: dict) -> dict:
    """MUTATION. Accorpa una Quotazione a Consuntivo standby in una quote
    target (anche approvata). Crea una NUOVA VERSIONE della target con le
    voci della Consuntivo aggiunte.

    Payload: {"source_quote_id": int, "target_quote_id": int}.
    Vincoli: source = Consuntivo standby; target non-phantom, stesso project.
    """
    from app.models import PhantomStatus, QuoteLine
    from app.routers.quotes import _quote_root, _quote_chain, _copy_quote_lines, _recalc_quote
    import re

    src_id = data.get("source_quote_id")
    tgt_id = data.get("target_quote_id")
    if not src_id or not tgt_id:
        raise ValueError("source_quote_id e target_quote_id richiesti")
    src = db.query(Quote).filter(
        Quote.id == int(src_id),
        Quote.tenant_id == current_tenant_id(),
    ).first()
    if not src or not src.is_phantom or src.phantom_status != PhantomStatus.standby:
        raise ValueError("Source non è Quotazione a Consuntivo standby")
    tgt = db.query(Quote).filter(
        Quote.id == int(tgt_id),
        Quote.tenant_id == current_tenant_id(),
    ).first()
    if not tgt or tgt.is_phantom:
        raise ValueError("Target non valida (non esiste o è phantom)")
    if tgt.project_id != src.project_id:
        raise ValueError("Source e target devono appartenere allo stesso progetto")

    root = _quote_root(db, tgt)
    chain = _quote_chain(db, root)
    next_version = max(q.version for q in chain) + 1
    base_number = re.sub(r"-v\d+$", "", root.number)
    new_number = f"{base_number}-v{next_version}"

    new_q = Quote(
        number=new_number,
        version=next_version,
        parent_quote_id=tgt.id,
        project_id=tgt.project_id,
        client_id=tgt.client_id,
        title=tgt.title,
        status=QuoteStatus.draft,
        issue_date=date.today(),
        valid_until=tgt.valid_until,
        vat_rate=tgt.vat_rate,
        notes=(tgt.notes or "") + f"\n[AI merge] da Consuntivo {src.number}",
        tenant_id=current_tenant_id(),
    )
    db.add(new_q); db.flush()

    new_lines_target = _copy_quote_lines(tgt.lines, new_q.id, track_parent=True)
    db.add_all(new_lines_target)
    new_lines_phantom = _copy_quote_lines(src.lines, new_q.id, track_parent=False)
    for nl in new_lines_phantom:
        nl.detail = (nl.detail or "") + f"\n[da Consuntivo {src.number}]"
    db.add_all(new_lines_phantom)
    db.flush()

    _recalc_quote(new_q)

    tgt.superseded_by_id = new_q.id
    if tgt.status != QuoteStatus.superseded:
        tgt.status = QuoteStatus.superseded
    src.phantom_status = PhantomStatus.merged_into
    src.merged_into_quote_id = new_q.id
    db.commit()
    return {
        "new_version_id": new_q.id, "new_version_number": new_q.number,
        "target_id": tgt.id, "target_number": tgt.number,
        "source_id": src.id, "source_number": src.number,
        "lines_from_target": len(new_lines_target),
        "lines_from_phantom": len(new_lines_phantom),
    }


# ── α.172.29 — Capability HR: CCNL params + Holiday set ───────

@ai_capability("propose_ccnl_params")
def _h_propose_ccnl_params(db: Session, data: dict) -> dict:
    """MUTATION. Aggiorna parametri CCNL su WorkingHoursPolicy.

    Args (tutti opzionali eccetto `working_hours_policy_id`):
    - `working_hours_policy_id` (int): ID WHP da aggiornare. Se omesso → policy default tenant.
    - `ccnl_label` (str): etichetta CCNL applicato
    - `annual_leave_days_default` (float): giorni ferie annui maturati
    - `monthly_rol_hours_accrual` (float): ore ROL maturate al mese
    - `monthly_permit_hours_accrual` (float): ore permessi retribuiti / mese
    - `daily_hours_threshold` (float): soglia overtime giornaliera
    - `weekly_hours_threshold` (float): soglia overtime settimanale
    - `overtime_brackets` (list): scaglioni JSON [{from_hour, multiplier}, ...]
    - `permit_multiplier` (float): coefficiente report HR per ore permesso
    """
    from app.models import WorkingHoursPolicy
    whp_id = data.get("working_hours_policy_id")
    if whp_id:
        whp = db.query(WorkingHoursPolicy).filter(
            WorkingHoursPolicy.id == int(whp_id),
            WorkingHoursPolicy.tenant_id == current_tenant_id(),
        ).first()
    else:
        whp = db.query(WorkingHoursPolicy).filter(
            WorkingHoursPolicy.tenant_id == current_tenant_id(),
            WorkingHoursPolicy.is_default == True,  # noqa: E712
        ).first()
    if not whp:
        raise ValueError("WorkingHoursPolicy non trovata. Specifica `working_hours_policy_id` o crea una policy default.")

    changed: list[str] = []
    for fld in ("ccnl_label",):
        if fld in data and data[fld] is not None:
            v = (str(data[fld])).strip()[:120]
            if v != getattr(whp, fld):
                setattr(whp, fld, v); changed.append(fld)
    for fld in (
        "annual_leave_days_default", "monthly_rol_hours_accrual",
        "monthly_permit_hours_accrual", "daily_hours_threshold",
        "weekly_hours_threshold", "permit_multiplier",
    ):
        if fld in data and data[fld] is not None:
            try:
                v = float(data[fld])
            except Exception:
                raise ValueError(f"Campo {fld}: atteso numero")
            if v != getattr(whp, fld):
                setattr(whp, fld, v); changed.append(fld)
    if "overtime_brackets" in data and data["overtime_brackets"] is not None:
        brk = data["overtime_brackets"]
        if not isinstance(brk, list):
            raise ValueError("overtime_brackets deve essere lista di {from_hour, multiplier}")
        whp.overtime_brackets = brk
        changed.append("overtime_brackets")

    db.flush()
    return {
        "updated": True,
        "working_hours_policy_id": whp.id,
        "name": whp.name,
        "ccnl_label": whp.ccnl_label,
        "fields_changed": changed,
        "message": f"WorkingHoursPolicy '{whp.name}' aggiornata ({len(changed)} campi).",
    }


@ai_capability("propose_holiday_set")
def _h_propose_holiday_set(db: Session, data: dict) -> dict:
    """MUTATION. Inserisce festività custom in blocco.

    Args:
    - `holidays` (list, obbligatorio): [{date: 'YYYY-MM-DD', name: str, kind?: str,
       scope_location?: str, scope_resource_id?: int}, ...]
    - `replace_existing` (bool, default false): se true cancella (is_active=False)
       le custom esistenti dello stesso anno prima di inserire le nuove
    """
    from app.models import Holiday, HolidayKind
    from datetime import date as _d
    items = data.get("holidays") or []
    if not isinstance(items, list) or not items:
        raise ValueError("'holidays' obbligatorio (lista non vuota)")
    replace_existing = bool(data.get("replace_existing", False))

    years = set()
    parsed: list[dict] = []
    for i, it in enumerate(items):
        if not isinstance(it, dict):
            raise ValueError(f"Item {i}: atteso oggetto")
        try:
            d = _d.fromisoformat(str(it.get("date") or "").strip())
        except Exception:
            raise ValueError(f"Item {i}: data non valida (atteso YYYY-MM-DD)")
        name = (it.get("name") or "").strip()
        if not name:
            raise ValueError(f"Item {i}: nome obbligatorio")
        kind_str = (it.get("kind") or "local").strip()
        try:
            kind = HolidayKind(kind_str)
        except ValueError:
            kind = HolidayKind.local
        years.add(d.year)
        parsed.append({
            "date": d, "name": name[:200], "kind": kind,
            "scope_location": (it.get("scope_location") or None),
            "scope_resource_id": it.get("scope_resource_id"),
        })

    if replace_existing:
        from sqlalchemy import extract
        for yr in years:
            existing = db.query(Holiday).filter(
                Holiday.tenant_id == current_tenant_id(),
                extract("year", Holiday.date) == yr,
                Holiday.is_active == True,  # noqa: E712
            ).all()
            for h in existing:
                h.is_active = False

    created_ids: list[int] = []
    for p in parsed:
        h = Holiday(
            tenant_id=current_tenant_id(),
            date=p["date"], name=p["name"], kind=p["kind"],
            scope_location=(p["scope_location"][:100] if p["scope_location"] else None),
            scope_resource_id=p["scope_resource_id"],
        )
        db.add(h); db.flush()
        created_ids.append(h.id)

    return {
        "created_count": len(created_ids),
        "years": sorted(list(years)),
        "replaced_existing": replace_existing,
        "message": f"{len(created_ids)} festività custom inserite per anni {sorted(list(years))}.",
    }


@ai_capability("read_quote_lines")
def _h_read_quote_lines(db: Session, data: dict) -> dict:
    """READONLY. Righe di una quotazione classificate per natura:
    - lavorazione = unità a tempo (hr/day/turno) — servizi di postproduzione;
    - consegna (deliverable) = pc/TB/lump/lot/version/... — formati di consegna finale.

    Usa SEMPRE questo tool per contare/elencare le CONSEGNE (deliverables) o le
    LAVORAZIONI di una quote, anche quando la quote non è quella aperta a video.

    Payload: {"quote_id": int} OPPURE {"quote_number": str} (es. "Q-2026-008-v4").
    """
    from app.services.cost_line_sync import line_is_deliverable
    qid = data.get("quote_id")
    qnum = (data.get("quote_number") or "").strip()
    q = None
    if qid:
        q = db.query(Quote).filter(
            Quote.id == int(qid), Quote.tenant_id == current_tenant_id()
        ).first()
    elif qnum:
        q = db.query(Quote).filter(
            Quote.number == qnum, Quote.tenant_id == current_tenant_id()
        ).first()
    else:
        raise ValueError("Fornisci quote_id o quote_number")
    if not q:
        raise ValueError(f"Quotazione non trovata ({qid or qnum})")

    lines = []
    n_lav = n_cons = 0
    for l in sorted(q.lines, key=lambda x: x.sort_order or 0):
        is_time = not line_is_deliverable(l)  # α.172.302 — flag riga/listino
        if is_time:
            n_lav += 1
        else:
            n_cons += 1
        lines.append({
            "position": l.position,
            "description": l.description,
            "unit": l.unit,
            "quantity": l.quantity,
            "nature": "lavorazione" if is_time else "consegna",
            "section_label": l.section_label,
            "is_optional": bool(l.is_optional),
            "total": l.total,
        })
    return {
        "quote_id": q.id,
        "quote_number": q.number,
        "status": q.status.value if hasattr(q.status, "value") else str(q.status),
        "total_after_discount": q.total_after_discount,
        "counts": {"total": len(lines), "lavorazioni": n_lav, "consegne": n_cons},
        "lines": lines,
    }


@ai_capability("read_job_deliverables")
def _h_read_job_deliverables(db: Session, data: dict) -> dict:
    """READONLY. Lista dei deliverable (consegne) del Planning HUB di un job o
    progetto: id, nome, unità, quantità, sezione (section_label della riga quote),
    stato. Usa per ENUMERARE i deliverable prima di proporne il rinomino con
    propose_rename_deliverables (es. aggiungere suffissi episodio).
    Payload: {"job_id": int} OPPURE {"project_code": str} OPPURE {"quote_number": str}.
    """
    job = None
    if data.get("job_id"):
        job = db.query(Job).filter(Job.id == int(data["job_id"]), Job.tenant_id == current_tenant_id()).first()
    elif data.get("project_code"):
        proj = db.query(Project).filter(Project.code == str(data["project_code"]).strip()).first()
        if proj:
            job = db.query(Job).filter(Job.project_id == proj.id).first()
    elif data.get("quote_number"):
        qz = db.query(Quote).filter(Quote.number == str(data["quote_number"]).strip()).first()
        if qz:
            job = db.query(Job).filter(Job.quote_id == qz.id).first()
    if not job:
        raise ValueError("Job non trovato (passa job_id, project_code o quote_number)")
    from app.models import JobDeliverable as _JD, QuoteLine as _QL
    rows = db.query(_JD).filter(_JD.job_id == job.id, _JD.deleted_at.is_(None)).order_by(_JD.id).all()
    qlsec = {}
    qlids = {d.quote_line_id for d in rows if d.quote_line_id}
    if qlids:
        for ql in db.query(_QL).filter(_QL.id.in_(qlids)).all():
            qlsec[ql.id] = ql.section_label
    items = [{
        "id": d.id, "name": d.name, "unit": d.unit,
        "quantity": d.quantity_planned, "section_label": qlsec.get(d.quote_line_id),
        "status": d.status.value if hasattr(d.status, "value") else str(d.status),
    } for d in rows]
    return {"job_id": job.id, "job_code": job.code, "count": len(items), "items": items}


@ai_capability("propose_rename_deliverables")
def _h_propose_rename_deliverables(db: Session, data: dict) -> dict:
    """MUTATION (gated Apply). Rinomina in batch i deliverable del Planning HUB.
    Payload: {"renames": [{"deliverable_id": int, "new_name": str}, ...]}.
    Scope tenant; salta id non trovati (conteggio in 'skipped'). Usato per
    sequenze episodi: prima read_job_deliverables, poi calcola i new_name.
    """
    renames = data.get("renames") or []
    if not renames:
        raise ValueError("renames vuoto")
    from app.models import JobDeliverable as _JD
    renamed = 0; skipped = 0; details = []
    for r in renames:
        did = r.get("deliverable_id")
        new_name = (r.get("new_name") or "").strip()
        if not did or not new_name:
            skipped += 1; continue
        d = db.query(_JD).filter(_JD.id == int(did), _JD.tenant_id == current_tenant_id(),
                                 _JD.deleted_at.is_(None)).first()
        if not d:
            skipped += 1; continue
        old = d.name
        d.name = new_name[:255]
        renamed += 1
        details.append({"id": int(did), "old": old, "new": d.name})
    db.flush()
    return {"renamed": renamed, "skipped": skipped, "details": details[:100]}


# ── KDM / Cinema Server AI capabilities (v3.5.0-alpha.172.226) ──────────────
# IMPORTANT: these handlers MUST be defined before _ACTION_HANDLERS snapshot
# (see fix(kdm): C1 — handlers registered after snapshot were dead in production).

@ai_capability("propose_cinema_server", category="mutation")
def _h_propose_cinema_server(db: Session, data: dict) -> dict:
    """Crea/registra un cinema + server dalla richiesta AI.
    data: {facility_name (obbligatorio), city?, manufacturer?, serial?, kind?}
    """
    from app.models import CinemaFacility, CinemaServer
    from app.models.models import FACILITY_KINDS
    facility_name = (data.get("facility_name") or "").strip()
    if not facility_name:
        raise ValueError("Manca 'facility_name'")
    raw_kind = (data.get("kind") or "cinema").strip()
    kind = raw_kind if raw_kind in FACILITY_KINDS else "cinema"
    fac = CinemaFacility(
        tenant_id=current_tenant_id(),
        name=facility_name,
        city=(data.get("city") or "").strip() or None,
        kind=kind,
    )
    db.add(fac)
    db.flush()
    srv = CinemaServer(
        tenant_id=current_tenant_id(),
        facility_id=fac.id,
        manufacturer=(data.get("manufacturer") or "other").strip(),
        serial=(data.get("serial") or "").strip() or None,
    )
    db.add(srv)
    db.flush()
    return {"facility_id": fac.id, "server_id": srv.id}


@ai_capability("propose_kdm_request", category="mutation")
def _h_propose_kdm_request(db: Session, data: dict) -> dict:
    """Crea una richiesta KDM/DKDM e lancia l'auto-match CPL.
    data: {request_type (kdm|dkdm), client_id? (PK int), requested_title?,
           requested_cpl_uuid?, target_server_id? (PK int)}
    """
    from app.models import KdmRequest
    from app.services.kdm_match import match_request, AUTO_LINK_THRESHOLD
    r = KdmRequest(
        tenant_id=current_tenant_id(),
        request_type=(data.get("request_type") or "kdm").strip(),
        client_id=data.get("client_id"),
        requested_title=(data.get("requested_title") or "").strip() or None,
        requested_cpl_uuid=(data.get("requested_cpl_uuid") or "").strip() or None,
        target_server_id=data.get("target_server_id"),
        status="received",
    )
    db.add(r)
    db.flush()
    cands = match_request(db, r)
    if cands and cands[0].get("confidence", 0) >= AUTO_LINK_THRESHOLD:
        r.dcp_cpl_id = cands[0]["dcp_cpl_id"]
        r.matched_confidence = cands[0]["confidence"]
        r.match_source = cands[0].get("source", "auto")
        r.status = "matched"
    db.flush()
    return {
        "kdm_request_id": r.id,
        "status": r.status,
        "candidates": cands[:5],
    }


# v3.5.0-alpha.66.17.2 (R6.2) — `_ACTION_HANDLERS` derivato dal registry
# popolato dai decorator `@ai_capability("name")` sopra ogni `_h_*`.
# Manteniamo l'attributo come dict (non funzione) per compat back-compat
# call site `_ACTION_HANDLERS.get(...)`/`_ACTION_HANDLERS[...]`.
# Idem VALID_ACTION_TYPES nel modulo `ai_legacy_parser`: viene rimpiazzato
# in fondo (vedi `_sync_legacy_parser_action_types()`).
# α.172.240: snapshot `_ACTION_HANDLERS` + sync spostati in FONDO al modulo
# (vedi EOF) — prima erano qui e NON includevano gli handler definiti sotto
# (propose_acquisition/activity/contact/acquisition_stage → dispatch fallito
# a runtime; propose_calendar_event). `_ACTION_HANDLERS` è usato solo
# lazily dentro `apply_action`, quindi lo snapshot tardivo è sicuro.


def _sync_legacy_parser_action_types() -> None:
    """Aggiorna `ai_legacy_parser.VALID_ACTION_TYPES` con il set derivato
    dal registry. Eseguito una volta a import-time di questo modulo, dopo
    che TUTTI i decorator `@ai_capability` sono stati eseguiti.

    Risolve il drift documentato nell'audit: legacy parser aveva 13 type
    statici hardcoded vs 23 handler reali → 10 capability invisibili al
    parser markdown (path Ollama/Perplexity).
    """
    from app.services import ai_legacy_parser as _legacy
    actual = _registry_get_action_types()
    # Update in-place (set object identity preservata: chi ha fatto
    # `from ai_legacy_parser import VALID_ACTION_TYPES` continua a vederlo).
    _legacy.VALID_ACTION_TYPES.clear()
    _legacy.VALID_ACTION_TYPES.update(actual)


# ── Capability AI Acquisizioni (Task 11) ──────────────────────

@ai_capability("propose_acquisition")
def _h_propose_acquisition(db: Session, data: dict) -> dict:
    title = (data.get("title") or "").strip()
    if not title:
        raise ValueError("Manca 'title'")
    acq = Acquisition(
        tenant_id=current_tenant_id(), title=title,
        client_id=data.get("client_id"),
        prospect_name=data.get("prospect_name"),
        stage=AcquisitionStage(data.get("stage") or "lead"),
        estimated_value=data.get("estimated_value") or 0,
        next_action=data.get("next_action"))
    db.add(acq); db.flush()
    return {"created": True, "acquisition_id": acq.id,
            "message": f"Trattativa '{title}' creata (stadio {acq.stage.value})."}


@ai_capability("propose_activity")
def _h_propose_activity(db: Session, data: dict) -> dict:
    subject = (data.get("subject") or "").strip()
    if not subject:
        raise ValueError("Manca 'subject'")
    a = Activity(tenant_id=current_tenant_id(),
                 acquisition_id=data.get("acquisition_id"),
                 client_id=data.get("client_id"), project_id=data.get("project_id"),
                 type=ActivityType(data.get("type") or "note"), subject=subject,
                 body=data.get("body"))
    db.add(a); db.flush()
    return {"created": True, "activity_id": a.id,
            "message": f"Attività '{subject}' registrata."}


@ai_capability("propose_contact")
def _h_propose_contact(db: Session, data: dict) -> dict:
    name = (data.get("name") or "").strip()
    if not name:
        raise ValueError("Serve 'name'")
    cid = data.get("client_id")
    if cid is not None:
        cl = db.query(Client).filter(
            Client.id == cid, Client.tenant_id == current_tenant_id()).first()
        if not cl:
            raise ValueError(f"Cliente {cid} non trovato")
    c = Contact(
        tenant_id=current_tenant_id(), client_id=cid, name=name,
        role=data.get("role"), email=data.get("email"), phone=data.get("phone"),
        company_text=data.get("company_text") if not cid else None,
        source="ai", ai_extracted=True,
    )
    db.add(c)
    db.flush()

    links_msg = []
    aid = data.get("acquisition_id")
    if aid:
        acq = db.query(Acquisition).filter(
            Acquisition.id == aid, Acquisition.tenant_id == current_tenant_id()).first()
        if not acq:
            raise ValueError(f"Trattativa {aid} non trovata")
        db.add(ContactAcquisition(tenant_id=current_tenant_id(), contact_id=c.id, acquisition_id=aid))
        links_msg.append(f"trattativa {aid}")
    pid = data.get("project_id")
    if pid:
        proj = db.query(Project).filter(
            Project.id == pid, Project.tenant_id == current_tenant_id()).first()
        if not proj:
            raise ValueError(f"Progetto {pid} non trovato")
        db.add(ContactProject(tenant_id=current_tenant_id(), contact_id=c.id, project_id=pid))
        links_msg.append(f"progetto {pid}")
    db.flush()

    extra = f" (collegato a {', '.join(links_msg)})" if links_msg else ""
    return {"created": True, "contact_id": c.id,
            "message": f"Contatto '{name}' aggiunto alla rubrica{extra}."}


@ai_capability("propose_acquisition_stage")
def _h_propose_acquisition_stage(db: Session, data: dict) -> dict:
    aid = data.get("acquisition_id")
    if not aid:
        raise ValueError("Manca 'acquisition_id'")
    if not data.get("stage"):
        raise ValueError("Manca 'stage'")
    acq = db.query(Acquisition).filter(Acquisition.id == aid,
                                       Acquisition.tenant_id == current_tenant_id()).first()
    if not acq:
        raise ValueError(f"Trattativa {aid} non trovata")
    from app.services.acquisition_service import apply_stage_change
    apply_stage_change(db, acq, AcquisitionStage(data.get("stage")))
    return {"updated": True, "acquisition_id": acq.id,
            "message": f"Trattativa avanzata a stadio {acq.stage.value}."}


# ── Capability AI Calendario (Fase B) ─────────────────────────

@ai_capability("propose_calendar_event")
def _h_propose_calendar_event(db: Session, data: dict) -> dict:
    from datetime import datetime
    from app.models.models import CalendarEvent
    title = (data.get("title") or "").strip()
    if not title:
        raise ValueError("Manca 'title'")

    def _dt(s):
        if not s:
            raise ValueError("Manca start_at/end_at")
        return datetime.fromisoformat(str(s).replace("Z", "+00:00"))

    ev = CalendarEvent(
        tenant_id=current_tenant_id(), title=title,
        start_at=_dt(data.get("start_at")), end_at=_dt(data.get("end_at")),
        acquisition_id=data.get("acquisition_id"), project_id=data.get("project_id"),
        client_id=data.get("client_id"),
        location=(data.get("location") or None), meeting_url=(data.get("meeting_url") or None))
    db.add(ev); db.flush()
    return {"created": True, "calendar_event_id": ev.id,
            "message": f"Appuntamento '{title}' proposto."}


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
_ACTION_HANDLERS = _registry_get_handlers()
_sync_legacy_parser_action_types()
