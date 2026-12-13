"""v3.5.0-alpha.172.370 — EMAIL SIMPLE F4: to-do della posta.

Tre fonti:
- `manual`: scritta a mano nel pannello, oppure "+ To-do" su una richiesta
  di un argomento (nessuna AI).
- `sent`: impegni che prendo nelle mail che invio ("ti mando il file entro
  venerdì"), estratti dall'AI dopo l'invio, in background (preferenza
  `todo_from_sent`, attiva di base).
- `received`: richieste delle mail ricevute appena analizzate dal triage
  (preferenza `todo_from_received`, spenta di base: sono molte).

Ogni to-do è personale (user_id) e del tenant; il progetto è solo quello
confermato dall'utente sul thread, o scelto a mano fra quelli che vede.
"""
from __future__ import annotations

import logging
import threading
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from sqlalchemy.orm import Session

log = logging.getLogger("mail_todos")

MAX_TEXT = 300
MAX_FROM_SENT = 5
DONE_VISIBLE_DAYS = 7
SENT_BODY_CHARS = 4000


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _clean_text(v) -> str:
    return " ".join(str(v or "").split())[:MAX_TEXT]


def _parse_date(v) -> Optional[date]:
    if isinstance(v, date):
        return v
    try:
        return date.fromisoformat(str(v).strip()[:10]) if v else None
    except ValueError:
        return None


def _accessible(db: Session, user) -> set:
    from app.services.project_access import accessible_project_ids
    return set(accessible_project_ids(user, db))


def _thread_project(db: Session, user, thread_id: Optional[str]) -> Optional[int]:
    """Progetto CONFERMATO dall'utente sull'argomento (mai quello solo proposto)."""
    if not thread_id:
        return None
    from app.models.models import MailTriage
    r = db.query(MailTriage).filter(
        MailTriage.tenant_id == (user.tenant_id or 1), MailTriage.user_id == user.id,
        MailTriage.thread_id == thread_id).first()
    return r.project_id if r is not None and r.project_confirmed else None


# ── lettura ────────────────────────────────────────────────────────────────

def _item(t, projects: dict, subjects: dict) -> dict:
    p = projects.get(t.project_id) if t.project_id else None
    return {
        "id": t.id, "text": t.text,
        "due_date": t.due_date.isoformat() if t.due_date else None,
        "done": bool(t.done), "source": t.source,
        "thread_id": t.thread_id, "thread_subject": subjects.get(t.thread_id),
        "project_id": t.project_id if p else None,
        "project": (p["code"] or p["title"]) if p else None,
        "created_at": t.created_at.isoformat(timespec="seconds") if t.created_at else None,
    }


def list_todos(db: Session, user) -> dict:
    """Aperte (scadenza più vicina prima, poi senza data) + fatte negli ultimi 7 giorni."""
    from app.models.models import MailTodo, MailTriage
    from app.services.mail_triage import project_catalog
    tid = user.tenant_id or 1
    since = _utcnow() - timedelta(days=DONE_VISIBLE_DAYS)
    rows = db.query(MailTodo).filter(
        MailTodo.tenant_id == tid, MailTodo.user_id == user.id, MailTodo.is_active == True,  # noqa: E712
    ).all()
    rows = [r for r in rows if not r.done or (r.done_at and r.done_at >= since)]
    projects = {p["id"]: p for p in project_catalog(db, user, 10_000)}
    th = {r.thread_id for r in rows if r.thread_id}
    subjects = {}
    if th:
        for r in db.query(MailTriage).filter(MailTriage.tenant_id == tid, MailTriage.user_id == user.id,
                                             MailTriage.thread_id.in_(th)).all():
            subjects[r.thread_id] = r.title or r.subject
    open_ = sorted([r for r in rows if not r.done],
                   key=lambda r: (r.due_date is None, r.due_date or date.max, r.created_at or datetime.min))
    done = sorted([r for r in rows if r.done], key=lambda r: r.done_at or datetime.min, reverse=True)
    today = date.today()
    return {
        "open": [_item(r, projects, subjects) for r in open_],
        "done": [_item(r, projects, subjects) for r in done],
        "counts": {"open": len(open_),
                   "overdue": sum(1 for r in open_ if r.due_date and r.due_date < today),
                   "today": sum(1 for r in open_ if r.due_date == today)},
    }


# ── scrittura ──────────────────────────────────────────────────────────────

def create(db: Session, user, text: str, *, due_date=None, thread_id: Optional[str] = None,
           project_id: Optional[int] = None, source: str = "manual",
           message_id: Optional[str] = None, commit: bool = True) -> dict:
    from app.models.models import MailTodo
    text = _clean_text(text)
    if not text:
        return {"ok": False, "error": "empty"}
    if project_id is not None and project_id not in _accessible(db, user):
        return {"ok": False, "error": "forbidden_project"}
    if project_id is None:
        project_id = _thread_project(db, user, thread_id)
    t = MailTodo(tenant_id=user.tenant_id or 1, user_id=user.id, text=text,
                 due_date=_parse_date(due_date), source=source if source in ("manual", "sent", "received") else "manual",
                 thread_id=(str(thread_id)[:64] if thread_id else None),
                 message_id=(str(message_id)[:64] if message_id else None),
                 project_id=project_id, is_active=True)
    db.add(t)
    if commit:
        db.commit()
    else:
        db.flush()
    return {"ok": True, "id": t.id}


def _get(db: Session, user, todo_id: int):
    from app.models.models import MailTodo
    return db.query(MailTodo).filter(
        MailTodo.id == todo_id, MailTodo.tenant_id == (user.tenant_id or 1),
        MailTodo.user_id == user.id, MailTodo.is_active == True).first()  # noqa: E712


_UNSET = object()


def update(db: Session, user, todo_id: int, *, text=None, due_date=_UNSET, done=None,
           project_id=_UNSET) -> dict:
    t = _get(db, user, todo_id)
    if not t:
        return {"ok": False, "error": "not_found"}
    if text is not None:
        txt = _clean_text(text)
        if not txt:
            return {"ok": False, "error": "empty"}
        t.text = txt
    if due_date is not _UNSET:
        t.due_date = _parse_date(due_date)
    if project_id is not _UNSET:
        if project_id is not None and project_id not in _accessible(db, user):
            return {"ok": False, "error": "forbidden_project"}
        t.project_id = project_id
    if done is not None:
        t.done = bool(done)
        t.done_at = _utcnow() if t.done else None
    db.commit()
    return {"ok": True}


def delete(db: Session, user, todo_id: int) -> dict:
    t = _get(db, user, todo_id)
    if not t:
        return {"ok": False, "error": "not_found"}
    t.is_active = False
    db.commit()
    return {"ok": True}


# ── dalle mail ricevute (triage) ───────────────────────────────────────────

def from_received(db: Session, user, rows) -> int:
    """Le richieste degli argomenti appena analizzati che aspettano una mia
    risposta diventano to-do (una sola volta per testo e argomento)."""
    from app.models.models import MailTodo
    n = 0
    for r in rows:
        if r.handled or r.status not in ("da_rispondere", "sollecito") or not r.requests:
            continue
        have = {t.text.lower() for t in db.query(MailTodo).filter(
            MailTodo.tenant_id == (user.tenant_id or 1), MailTodo.user_id == user.id,
            MailTodo.thread_id == r.thread_id).all()}
        for req in r.requests[:5]:
            txt = _clean_text(req)
            if not txt or txt.lower() in have:
                continue
            create(db, user, txt, due_date=r.due_date, thread_id=r.thread_id,
                   project_id=r.project_id if r.project_confirmed else None,
                   source="received", commit=False)
            have.add(txt.lower())
            n += 1
    db.commit()
    return n


# ── dalle mail inviate (AI) ────────────────────────────────────────────────

def _sent_system(today: date) -> str:
    return (
        "Sei l'assistente di una casa di post-produzione. Ricevi una mail che "
        "l'utente HA APPENA INVIATO. Estrai solo gli IMPEGNI che l'utente prende "
        "in prima persona: cose che promette di fare lui (mandare un file, "
        "confermare, preparare un preventivo, richiamare…). Ignora le richieste "
        "fatte agli altri, i saluti, il testo citato delle mail precedenti.\n"
        f"Oggi è {today.isoformat()} ({['lun','mar','mer','gio','ven','sab','dom'][today.weekday()]}). "
        "Converti le scadenze relative (domani, venerdì, entro fine settimana) in "
        "date YYYY-MM-DD; se non c'è una scadenza usa null.\n"
        "Ogni impegno: frase breve all'infinito, in italiano, con il destinatario "
        "se aiuta (es. \"Mandare a Giulio il DCP corretto\"). Al massimo 5.\n"
        'Rispondi SOLO con JSON: {"todos": [{"text": "...", "due_date": null}]}. '
        'Nessun impegno: {"todos": []}.'
    )


def extract_commitments(provider, subject: str, body_text: str, to: str, today: date) -> list:
    user_prompt = f"A: {to}\nOggetto: {subject}\n\n{body_text[:SENT_BODY_CHARS]}"
    data = provider.extract_json(_sent_system(today), user_prompt, max_tokens=800)
    if not isinstance(data, dict):
        return []
    out = []
    for t in data.get("todos") or []:
        if not isinstance(t, dict):
            continue
        txt = _clean_text(t.get("text"))
        if txt:
            out.append({"text": txt, "due_date": _parse_date(t.get("due_date"))})
    return out[:MAX_FROM_SENT]


def from_sent(db: Session, user_id: int, *, subject: str, body_html: str, to: str,
              thread_id: Optional[str], message_id: Optional[str]) -> int:
    """Crea le to-do degli impegni presi in una mail inviata. Mai eccezioni."""
    from app.models.models import MailTodo, User
    from app.services.ai_mail import _strip_quoted, html_to_text
    from app.services.ai_provider import ai_task, get_provider_for_user
    from app.services.mail_triage import get_prefs
    try:
        user = db.get(User, user_id)
        if not user or not get_prefs(user).get("todo_from_sent"):
            return 0
        if message_id and db.query(MailTodo).filter(
                MailTodo.user_id == user_id, MailTodo.message_id == str(message_id)[:64]).first():
            return 0
        body = _strip_quoted(html_to_text(body_html or "")).strip()
        if len(body) < 15:
            return 0
        provider = get_provider_for_user(user_id, db)
        if not provider:
            return 0
        with ai_task("mail_todos"):
            items = extract_commitments(provider, subject or "", body, to or "", date.today())
        for it in items:
            create(db, user, it["text"], due_date=it["due_date"], thread_id=thread_id,
                   source="sent", message_id=message_id, commit=False)
        db.commit()
        return len(items)
    except Exception:
        log.exception(f"to-do da mail inviata fallita user={user_id}")
        db.rollback()
        return 0


def from_sent_background(user_id: int, **kw) -> None:
    """Dopo l'invio: l'estrazione gira in un thread con una sessione propria,
    così l'invio non aspetta l'AI. Il contesto della richiesta (tenant)
    viene copiato nel thread."""
    import contextvars
    ctx = contextvars.copy_context()

    def work():
        from app import database
        db = database.SessionLocal()
        try:
            from_sent(db, user_id, **kw)
        finally:
            db.close()
    threading.Thread(target=ctx.run, args=(work,), name=f"mail-todos-{user_id}", daemon=True).start()
