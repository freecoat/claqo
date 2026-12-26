"""Capability AI — listino, clienti, progetti, preventivi e righe.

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


def _open_to_lines(q: Quote) -> Quote:
    if q.is_extras:  # α.172.415
        raise ValueError("Una quotazione a consuntivo contiene solo extra già fatti: non si aggiungono voci.")
    return q


def _resolve_quote(db: Session, data: dict) -> Quote:
    """Risolve una quote da `quote_id` (PK) o `quote_number` (stringa)."""
    qid = data.get("quote_id")
    if isinstance(qid, int) or (isinstance(qid, str) and qid.isdigit()):
        q = db.query(Quote).filter(Quote.id == int(qid)).first()
        if q:
            return _open_to_lines(q)
    number = data.get("quote_number") or (qid if isinstance(qid, str) else None)
    if number:
        q = db.query(Quote).filter(Quote.number == number).first()
        if q:
            return _open_to_lines(q)
    raise ValueError(f"Quote non trovata (quote_id={qid!r}, quote_number={number!r}).")


def _default_am(db: Session, data: dict, user) -> Optional[int]:
    from app.services.account_manager import default_for
    raw = data.get("account_manager_user_id")
    wanted = int(raw) if (isinstance(raw, int) or (isinstance(raw, str) and raw.isdigit())) else None
    if wanted is not None and default_for(db, wanted) is None:
        raise ValueError("L'account manager indicato non può esserlo (deve approvare preventivi "
                         "o validare cost report)")
    return default_for(db, wanted, user.id if user else None)


@ai_capability("propose_project")
def _h_propose_project(db: Session, data: dict, *, user=None) -> dict:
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
        # α.172.385 (3d): account manager indicato (se può esserlo) oppure
        # chi applica l'azione; altrimenti se ne occupa il general manager
        account_manager_user_id=_default_am(db, data, user),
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

    if q.is_extras and status_v == "approved":
        raise ValueError(f"Quote {q.number} è già passata all'amministrazione: togli prima l'approvazione.")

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
        from app.services.quote_pricing import discount_changed
        pd = float(data["package_discount"])
        if pd > 1: pd = pd / 100.0  # accetta sia "0.1" sia "10"
        if not 0.0 <= pd <= 1.0:   # esclude anche NaN e infinito
            raise ValueError("package_discount deve essere tra 0 e 1 (es. 0.10) o tra 0 e 100 (es. 10).")
        new_pd = -pd if pd > 0 else 0.0
        if status_v == "approved" and not q.is_phantom and discount_changed(new_pd, q.package_discount):
            raise ValueError(f"Quote {q.number} è approvata: per cambiare lo sconto crea una nuova versione.")
        q.package_discount = new_pd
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
