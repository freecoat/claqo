"""Email per l'assistente (α.172.346), in sola lettura.

Legge SOLO la casella Gmail dell'utente collegato (token OAuth suo):
- `search_mail`: cerca conversazioni con la sintassi di Gmail
  (es. `from:wildside capitolato`, `has:attachment newer_than:30d`);
- `read_mail_thread`: testo dei messaggi di una conversazione ed elenco
  allegati; con `attachment` estrae il testo di un allegato
  (PDF, Word, Excel, CSV, testo) per leggerci un capitolato o un piano.
Serve per "fammi il preventivo dalla mail di X" e "pianifica dalla mail
del cliente". Nessun invio, nessuna modifica alla casella.
"""
from __future__ import annotations

import html as _html
import re
from typing import Optional

from sqlalchemy.orm import Session

from app.services.ai_capability_registry import ai_capability
from app.services.ai_lookup import _clamp

MAX_BODY_CHARS = 6_000          # per messaggio
MAX_THREAD_CHARS = 30_000       # per conversazione
MAX_ATTACHMENT_CHARS = 50_000   # come gli allegati del Copilot
MAX_ATTACHMENT_BYTES = 20 * 1024 * 1024
_TEXT_EXTS = (".pdf", ".docx", ".xlsx", ".csv", ".txt", ".md")


def _need_user(user):
    if user is None or not getattr(user, "id", None):
        raise ValueError("La posta richiede un utente collegato")


def _not_connected() -> dict:
    return {"needs_connection": True,
            "message": "Account Google non collegato o senza accesso alla posta: collegalo da "
                       "Impostazioni → Account (Google) e riprova.",
            "url": "/settings#account"}


def _token(db: Session, user) -> Optional[str]:
    from app.services.oauth_providers import get_valid_access_token
    return get_valid_access_token(db, user.id, "google")


def html_to_text(s: str) -> str:
    s = re.sub(r"(?is)<(script|style|head)[^>]*>.*?</\1>", " ", s or "")
    s = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>|</li>|</h\d>", "\n", s)
    s = re.sub(r"(?s)<[^>]+>", " ", s)
    s = _html.unescape(s)
    s = re.sub(r"[ \t\r\f\v]+", " ", s)
    return re.sub(r"\n\s*\n+", "\n\n", s).strip()


def _strip_quoted(text: str) -> str:
    """Toglie la coda citata delle risposte ("Il giorno ... ha scritto:", "> ...")."""
    lines, out = text.splitlines(), []
    for ln in lines:
        if re.match(r"^\s*(Il giorno .+ ha scritto|On .+ wrote|-----\s*Original Message|Da: .+Inviato:)", ln):
            break
        if ln.lstrip().startswith(">"):
            continue
        out.append(ln)
    return "\n".join(out).strip()


@ai_capability("search_mail", category="readonly")
def search_mail(db: Session, data: dict, *, user=None) -> dict:
    """Cerca conversazioni nella casella Gmail dell'utente."""
    _need_user(user)
    from app.services import gmail
    if not _token(db, user):
        return _not_connected()
    res = gmail.list_threads(db, user.id, query=(data.get("query") or "").strip() or None,
                             max_results=_clamp(data.get("limit"), 10, 1, 25))
    return {"query": data.get("query") or "",
            "threads": [{"thread_id": t.get("id"), "subject": t.get("subject"), "from": t.get("from"),
                         "date": t.get("date"), "messages": t.get("message_count"),
                         "snippet": (t.get("snippet") or "")[:200]} for t in res.get("threads") or []],
            "tip": "Leggi una conversazione con read_mail_thread(thread_id). Sintassi Gmail: from:, "
                   "subject:, has:attachment, newer_than:30d, filename:pdf."}


def _attachment_text(db: Session, user, msg_id: str, att: dict) -> dict:
    from app.services import gmail
    name = att.get("filename") or "allegato"
    low = name.lower()
    if not low.endswith(_TEXT_EXTS):
        return {"filename": name, "error": "Formato non leggibile come testo (PDF, Word, Excel, CSV, testo)"}
    if (att.get("size") or 0) > MAX_ATTACHMENT_BYTES:
        return {"filename": name, "error": "Allegato troppo grande (max 20 MB)"}
    raw = gmail.get_attachment(db, user.id, msg_id, att["id"])
    if not raw:
        return {"filename": name, "error": "Allegato non scaricabile"}
    if low.endswith(".xlsx"):
        from app.services.sheet_text import xlsx_to_text
        text = xlsx_to_text(raw)
    elif low.endswith(".csv"):
        from app.services.sheet_text import csv_to_text
        text = csv_to_text(raw)
    elif low.endswith((".txt", ".md")):
        text = raw.decode("utf-8", errors="replace")
    else:
        from app.services.deliverables_parser import extract_text_from_file
        text = extract_text_from_file(raw, name)
    text = (text or "").strip()
    truncated = len(text) > MAX_ATTACHMENT_CHARS
    return {"filename": name, "chars": len(text), "truncated": truncated,
            "text": text[:MAX_ATTACHMENT_CHARS] or "(nessun testo: forse un PDF scansionato)"}


@ai_capability("read_mail_thread", category="readonly")
def read_mail_thread(db: Session, data: dict, *, user=None) -> dict:
    """Messaggi di una conversazione (testo) e allegati; opzionale il testo
    di un allegato (`attachment`: nome del file o parte del nome)."""
    _need_user(user)
    from app.services import gmail
    tid = str(data.get("thread_id") or "").strip()
    if not tid and data.get("url"):
        tid = gmail.parse_gmail_thread_id(str(data["url"])) or ""
    if not tid:
        raise ValueError("Indica thread_id (da search_mail) o il link Gmail della conversazione")
    if not _token(db, user):
        return _not_connected()
    th = gmail.get_thread(db, user.id, tid)
    if not th or not th.get("messages"):
        raise ValueError(f"Conversazione {tid} non trovata nella tua casella")
    msgs, budget, atts = [], MAX_THREAD_CHARS, []
    for m in th["messages"]:
        body = m.get("body_text") or html_to_text(m.get("body_html") or "")
        body = _strip_quoted(body)[:MAX_BODY_CHARS]
        body, budget = body[:max(0, budget)], budget - len(body)
        msgs.append({"message_id": m.get("id"), "from": m.get("from"), "to": m.get("to"), "cc": m.get("cc"),
                     "date": m.get("date"), "subject": m.get("subject"), "text": body,
                     "attachments": [a.get("filename") for a in m.get("attachments") or []]})
        atts += [(m.get("id"), a) for a in m.get("attachments") or []]
    out = {"thread_id": th.get("id"), "subject": (th["messages"][0].get("subject") or ""),
           "messages": msgs}
    want = (data.get("attachment") or "").strip().lower()
    if want:
        match = [(mid, a) for mid, a in atts if want in (a.get("filename") or "").lower()]
        if not match:
            raise ValueError(f"Nessun allegato contiene {want!r}: allegati {[a.get('filename') for _, a in atts]}")
        out["attachment"] = _attachment_text(db, user, match[-1][0], match[-1][1])
    elif atts:
        out["tip"] = "Per leggere un allegato richiama read_mail_thread con attachment=<nome file>."
    return out
