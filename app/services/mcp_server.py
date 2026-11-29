"""α.172.334 — Server MCP di Claqo (protocollo Model Context Protocol).

Espone all'app Claude gli stessi strumenti dell'assistente interno
(`ai_tools.TOOLS`), con gli stessi permessi (`ai_permissions`) e la stessa
azienda dell'utente. Trasporto "Streamable HTTP" senza sessione: ogni POST
porta un messaggio JSON-RPC e riceve una risposta JSON.

Interazione completa (decisione Matteo 29/11/2026):
- strumenti di lettura → eseguiti subito;
- strumenti che modificano (`propose_*`, `update_*`) → eseguiti subito anche
  loro, perché a chiedere conferma all'utente è l'app Claude prima di ogni
  chiamata (annotazione `destructiveHint`). Ogni modifica resta tracciata come
  AIAction (status applied/failed) come quelle confermate dal copilot.

`web_search` non è esposto: l'app Claude ha la sua ricerca web.
"""
from __future__ import annotations

import json
import logging
from typing import Any, Optional

from sqlalchemy.orm import Session

from app.models.models import AIAction, User
from app.services.clock import now_utc

logger = logging.getLogger(__name__)

SUPPORTED_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
EXCLUDED_TOOLS = {"web_search"}

INSTRUCTIONS = """Claqo è il gestionale della casa di postproduzione audiovisiva dell'utente: clienti, progetti, preventivi, listino, job e lavorazioni, pianificazione di persone e sale, consegne, finanza, archivio supporti.

Come lavorare:
- I dati si leggono con gli strumenti search_* / list_* / read_* / query_* / planning_overview. Non rispondere a memoria su dati aziendali; se una ricerca non trova nulla prova parole diverse.
- Gli strumenti propose_* e update_* MODIFICANO davvero Claqo appena chiamati. Prima di chiamarli riepiloga all'utente cosa farai e assicurati che sia d'accordo; per i preventivi cerca prima la voce con search_pricelist (price_item_id), per i booking controlla prima planning_overview e list_jobs (lavorazione giusta, assenze, conflitti).
- id ≠ code: project_id/quote_id/job_id sono numeri; il codice progetto (es. FUME26) e il numero preventivo (es. Q-2026-028-v1) sono stringhe.
- Se ci sono più candidati plausibili (lavorazione, risorsa, preventivo), chiedi all'utente con un elenco numerato invece di scegliere a caso.
- Con l'utente parla in italiano, da produttore: nomi di progetti, preventivi e lavorazioni, mai id tecnici o nomi di strumenti.
- Importi e prezzi "riservato" = l'utente non ha il permesso di vederli: non stimarli.
- Le lavorazioni già fatturate sono bloccate: spiega all'utente che serve ritirare il batch di fatturazione."""


class RpcError(Exception):
    def __init__(self, code: int, message: str, data: Any = None):
        super().__init__(message)
        self.code, self.message, self.data = code, message, data


def _tool_title(name: str) -> str:
    return name.replace("_", " ").capitalize()


def list_tools(user: User) -> list[dict]:
    from app.services.ai_permissions import allowed
    from app.services.ai_tools import TOOLS
    out = []
    for t in TOOLS:
        name = t["name"]
        if name in EXCLUDED_TOOLS or not allowed(user, name):
            continue
        ro = t.get("category") == "readonly"
        desc = t["description"]
        if not ro:
            desc = ("MODIFICA Claqo appena chiamato (nessuna card di conferma: conferma prima con "
                    "l'utente). " + desc.replace("Il sistema mostrerà una card di conferma", "")
                    .replace("card di conferma", "conferma"))
        out.append({
            "name": name,
            "title": _tool_title(name),
            "description": desc,
            "inputSchema": t["input_schema"],
            "annotations": {"title": _tool_title(name), "readOnlyHint": ro,
                            "destructiveHint": not ro, "openWorldHint": False},
        })
    return out


def _text_result(payload: Any, *, is_error: bool = False) -> dict:
    text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False, default=str)
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def call_tool(db: Session, user: User, name: str, args: Optional[dict]) -> dict:
    from app.services.ai_permissions import allowed, denied_message
    from app.services.ai_tools import get_tool, is_readonly
    if not isinstance(args, (dict, type(None))):
        raise RpcError(-32602, "arguments deve essere un oggetto")
    args = args or {}
    if name in EXCLUDED_TOOLS or get_tool(name) is None:
        raise RpcError(-32602, f"Strumento sconosciuto: {name}")
    if not allowed(user, name):
        return _text_result({"error": denied_message(user, name)}, is_error=True)

    if is_readonly(name):
        from app.services.ai_loop import _exec_readonly
        from app.services.ai_provider import ToolUse
        text = _exec_readonly(db, ToolUse(id="mcp", name=name, input=args), user=user)
        try:
            is_err = isinstance(json.loads(text), dict) and "error" in json.loads(text)
        except Exception:
            is_err = False
        return _text_result(text, is_error=is_err)

    # modifica: stessa strada dell'Applica del copilot, tracciata come AIAction
    from app.services.ai_assistant import apply_action
    act = AIAction(user_id=user.id, action_type=name, status="proposed",
                   payload=json.dumps(args, ensure_ascii=False), tool_use_id="mcp")
    db.add(act)
    db.flush()
    res = apply_action(db, act)
    act.applied_at = now_utc()
    if res.get("ok"):
        act.status = "applied"
        act.result = json.dumps(res.get("result"), ensure_ascii=False, default=str)
        db.commit()
        return _text_result(res.get("result") or {"ok": True})
    db.rollback()
    # l'AIAction fallita resta nel registro
    db.add(AIAction(user_id=user.id, action_type=name, status="failed", tool_use_id="mcp",
                    payload=json.dumps(args, ensure_ascii=False),
                    result=json.dumps({"error": res.get("error")}, ensure_ascii=False),
                    applied_at=now_utc()))
    db.commit()
    return _text_result({"error": res.get("error")}, is_error=True)


def handle(db: Session, user: User, msg: Any, *, server_version: str) -> Optional[dict]:
    """Un messaggio JSON-RPC → risposta (None per notifiche e risposte)."""
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Richiesta non valida"}}
    mid = msg.get("id")
    method = msg.get("method")
    if method is None or mid is None:   # notifica (o risposta del client): niente da rispondere
        return None
    params = msg.get("params") or {}
    try:
        if method == "initialize":
            req = params.get("protocolVersion")
            version = req if req in SUPPORTED_VERSIONS else SUPPORTED_VERSIONS[0]
            result = {"protocolVersion": version,
                      "capabilities": {"tools": {"listChanged": False}},
                      "serverInfo": {"name": "claqo", "title": "Claqo", "version": server_version},
                      "instructions": INSTRUCTIONS}
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": list_tools(user)}
        elif method == "tools/call":
            result = call_tool(db, user, params.get("name") or "", params.get("arguments"))
        elif method in ("resources/list", "prompts/list"):
            result = {method.split("/")[0]: []}
        else:
            raise RpcError(-32601, f"Metodo non supportato: {method}")
        return {"jsonrpc": "2.0", "id": mid, "result": result}
    except RpcError as e:
        err = {"code": e.code, "message": e.message}
        if e.data is not None:
            err["data"] = e.data
        return {"jsonrpc": "2.0", "id": mid, "error": err}
    except Exception as e:  # mai un 500 al client MCP
        logger.exception(f"MCP {method} fallito")
        try:
            db.rollback()
        except Exception:
            pass
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": f"Errore interno: {type(e).__name__}"}}
