"""
Claqo — AI Provider layer

Astrazione che supporta Anthropic Claude, OpenAI GPT, Google Gemini, Perplexity
e Ollama locale.

In v3.2 la configurazione principale è per-utente nel DB (UserAISettings).
La configurazione globale via .env resta come fallback se l'utente non ha
nulla salvato.

Uso tipico:
    provider = get_provider_for_user(user_id, db)
    if provider:
        provider.complete(system, user)
"""
from __future__ import annotations
import json
import logging
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Optional

import httpx

from app.config import settings

logger = logging.getLogger(__name__)


def _translate_blocks_to_openai(content):
    """v3.5.0-alpha.53 — Traduce content Anthropic-canonico → OpenAI multimodal.

    Input:
      - stringa → ritornata invariata (modalità testo semplice)
      - list[dict] con block types Anthropic ({type:text}, {type:image,source:base64})
        → list[dict] OpenAI ({type:text}, {type:image_url, image_url:{url:data:...}})

    Block sconosciuti vengono droppati con warning. La traduzione è
    lossy ma sufficiente per il chat semplice; il path tool_use non
    passa da qui (richiederebbe traduzione completa di tool_use/tool_result).
    """
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return str(content)
    out = []
    for block in content:
        if not isinstance(block, dict):
            continue
        btype = block.get("type")
        if btype == "text":
            out.append({"type": "text", "text": block.get("text", "")})
        elif btype == "image":
            src = block.get("source", {}) or {}
            if src.get("type") == "base64":
                data_url = f"data:{src.get('media_type', 'image/png')};base64,{src.get('data', '')}"
                out.append({"type": "image_url", "image_url": {"url": data_url}})
            elif src.get("type") == "url":
                out.append({"type": "image_url", "image_url": {"url": src.get("url", "")}})
        else:
            logger.debug(f"openai translate: skipping unknown block type={btype!r}")
    return out if out else ""


# ── Modelli supportati per-provider (Apr 2026) ────────────────

PROVIDER_MODELS: dict[str, list[dict]] = {
    "claude": [
        {"id": "claude-opus-5-5",      "label": "Opus 5.5 (top)"},
        {"id": "claude-sonnet-5-5",    "label": "Sonnet 5.5 (default)"},
        {"id": "claude-haiku-5-5",     "label": "Haiku 5.5 (rapido, economico)"},
        # Generazione precedente: ancora servita, resta selezionabile per chi
        # l'ha già salvata nelle impostazioni.
        {"id": "claude-opus-4-7",      "label": "Opus 4.7 (precedente)"},
        {"id": "claude-sonnet-4-6",    "label": "Sonnet 4.6 (precedente)"},
        {"id": "claude-haiku-4-5",     "label": "Haiku 4.5 (precedente)"},
    ],
    "openai": [
        {"id": "gpt-4o",        "label": "GPT-4o (default)"},
        {"id": "o1",            "label": "o1 (ragionamento)"},
        {"id": "o3-mini",       "label": "o3-mini (rapido/ragionamento)"},
    ],
    "gemini": [
        {"id": "gemini-2.5-flash",       "label": "Gemini 2.5 Flash (default)"},
        {"id": "gemini-2.5-pro",         "label": "Gemini 2.5 Pro"},
        {"id": "gemini-3-pro-preview",   "label": "Gemini 3 Pro (anteprima)"},
        {"id": "gemini-2.0-flash",       "label": "Gemini 2.0 Flash (legacy)"},
    ],
    "perplexity": [
        {"id": "sonar-pro",     "label": "Sonar Pro (default, con citazioni)"},
        {"id": "sonar",         "label": "Sonar (rapido)"},
        {"id": "sonar-reasoning", "label": "Sonar Reasoning"},
    ],
    "deepseek": [
        {"id": "deepseek-flash",     "label": "DeepSeek Flash (default, V4.1-Flash-1214)"},
        {"id": "deepseek-v4-pro",    "label": "DeepSeek V4 Pro (qualità)"},
        # Nome vecchio: ancora accettato da DeepSeek ma instradato su deepseek-flash
        # in via provvisoria. Resta per chi l'ha salvato nelle impostazioni.
        {"id": "deepseek-v4-flash",  "label": "DeepSeek V4 Flash (vecchio nome → Flash)"},
    ],
    "ollama": [
        {"id": "gemma4:latest", "label": "Gemma 4 (default)"},
        {"id": "gemma4:12b",    "label": "Gemma 4 12B"},
        {"id": "qwen3.5:9b",    "label": "Qwen 3.5 9B"},
        {"id": "llama3.1:8b",   "label": "Llama 3.1 8B (leggero)"},
    ],
}

PROVIDER_LABELS: dict[str, str] = {
    "claude":     "Anthropic Claude",
    "openai":     "OpenAI",
    "gemini":     "Google Gemini",
    "perplexity": "Perplexity",
    "deepseek":   "DeepSeek",
    "ollama":     "Ollama (locale)",
}


# ── Parse-model suitability ranking (capitolato parser) ──────
# Il parser capitolati richiede un modello forte. Classifichiamo i modelli
# configurati dall'utente in tier per scegliere SEMPRE il migliore.
_TIER_ORDER = {"strong": 3, "medium": 2, "weak": 1}
# Preferenza a parità di tier (deterministica).
_PROVIDER_PREF = {"claude": 6, "openai": 5, "gemini": 4,
                  "perplexity": 3, "deepseek": 2, "ollama": 1}


def parse_model_tier(provider: str, model: Optional[str]) -> str:
    """Classifica (provider, model) per idoneità al parsing capitolati."""
    p = (provider or "").lower()
    m = (model or "").lower()
    # weak: modelli piccoli/locali/legacy a prescindere
    if p in ("deepseek", "perplexity", "ollama"):
        return "weak"
    if any(t in m for t in ("flash", "-mini", "haiku")):
        # gemini-*-pro non contiene 'flash'; haiku/mini/flash = medium
        # NB: '-mini' non '-mini' per evitare false positive su 'gemini'
        return "medium"
    if any(t in m for t in ("opus", "sonnet", "gpt-4o", "gpt-4.1",
                            "o1", "o3", "pro")):
        return "strong"
    return "weak"


def rank_parse_models(rows):
    """Sceglie la UserAISettings migliore per il parsing.
    Ritorna (row, tier) o None se la lista è vuota.
    Ordina per tier desc, poi preferenza provider desc."""
    if not rows:
        return None
    def _key(r):
        tier = parse_model_tier(r.provider, r.model)
        return (_TIER_ORDER.get(tier, 0), _PROVIDER_PREF.get((r.provider or "").lower(), 0))
    best = max(rows, key=_key)
    return best, parse_model_tier(best.provider, best.model)


def parse_model_human_label(provider: str, model: Optional[str]) -> str:
    """Etichetta leggibile per UI: "Claude (Anthropic) — claude-sonnet-4-6".
    Usa PROVIDER_LABELS per il nome provider; il model resta tecnico."""
    plabel = PROVIDER_LABELS.get((provider or "").lower(), provider or "?")
    m = (model or "").strip()
    return f"{plabel} — {m}" if m else plabel


def list_parse_models(user_id, db):
    """Lista dei modelli configurati dall'utente, ordinati per idoneità al
    parsing capitolati (tier desc, preferenza provider desc).

    Ritorna `list[dict]` con: provider, model, tier, label, is_strongest.
    Il primo elemento (`is_strongest=True`) è quello scelto in automatico.
    Lista vuota se l'utente non ha provider configurati (db None/assente)."""
    from app.models.models import UserAISettings
    if not user_id or db is None:
        return []
    rows = db.query(UserAISettings).filter(UserAISettings.user_id == user_id).all()
    if not rows:
        return []
    def _key(r):
        tier = parse_model_tier(r.provider, r.model)
        return (_TIER_ORDER.get(tier, 0), _PROVIDER_PREF.get((r.provider or "").lower(), 0))
    ordered = sorted(rows, key=_key, reverse=True)
    out = []
    for i, r in enumerate(ordered):
        out.append({
            "provider": r.provider,
            "model": r.model or "",
            "tier": parse_model_tier(r.provider, r.model),
            "label": parse_model_human_label(r.provider, r.model),
            "is_strongest": i == 0,
        })
    return out


# v3.5.0-alpha.66.16.4 — Tabella prezzi per il calcolo del costo USD per
# token. Sorgenti: pricing pubblico provider al maggio 2026. Aggiornare
# quando si aggiunge un nuovo modello o cambiano i prezzi.
# Convenzione: prezzi in USD per 1M tokens. cache_read prezzo Anthropic =
# 0.1× input cold; cache_create = 1.25× input cold (write-through).
# Ollama: locale = 0 USD (compute on-prem).
MODEL_PRICING_USD_PER_M_TOKENS: dict[str, dict[str, float]] = {
    # Claude (Anthropic) — famiglia 5.5, pricing novembre 2026. Haiku 5.5:
    # tariffa fino a 100K token di prompt (sopra costa 5×, non modellato).
    "claude-opus-5-5":      {"input": 4.0,   "output": 20.0,  "cache_read": 0.20,   "cache_create": 5.0},
    "claude-sonnet-5-5":    {"input": 2.0,   "output": 10.0,  "cache_read": 0.10,   "cache_create": 2.5},
    "claude-haiku-5-5":     {"input": 0.10,  "output": 0.50,  "cache_read": 0.01,   "cache_create": 0.125},
    # Claude (Anthropic) — pricing maggio 2026
    "claude-opus-4-7":      {"input": 5.0,   "output": 25.0,  "cache_read": 0.50,   "cache_create": 6.25},
    "claude-sonnet-4-6":    {"input": 3.0,   "output": 15.0,  "cache_read": 0.30,   "cache_create": 3.75},
    "claude-haiku-4-5":     {"input": 1.0,   "output": 5.0,   "cache_read": 0.10,   "cache_create": 1.25},
    # OpenAI
    "gpt-4o":               {"input": 2.5,   "output": 10.0,  "cache_read": 1.25,   "cache_create": 0.0},
    "o1":                   {"input": 15.0,  "output": 60.0,  "cache_read": 7.5,    "cache_create": 0.0},
    "o3-mini":              {"input": 1.10,  "output": 4.40,  "cache_read": 0.55,   "cache_create": 0.0},
    # Gemini
    "gemini-2.0-flash":          {"input": 0.10,  "output": 0.40,  "cache_read": 0.025,  "cache_create": 0.0},
    "gemini-2.0-flash-thinking": {"input": 0.15,  "output": 0.60,  "cache_read": 0.0375, "cache_create": 0.0},
    "gemini-1.5-pro":            {"input": 1.25,  "output": 5.0,   "cache_read": 0.3125, "cache_create": 0.0},
    "gemini-2.5-flash":          {"input": 0.30,  "output": 2.50,  "cache_read": 0.075,  "cache_create": 0.0},
    "gemini-2.5-pro":            {"input": 1.25,  "output": 10.0,  "cache_read": 0.3125, "cache_create": 0.0},
    "gemini-3-pro-preview":      {"input": 2.00,  "output": 12.0,  "cache_read": 0.20,   "cache_create": 0.0},
    # Perplexity
    "sonar-pro":            {"input": 3.0,   "output": 15.0,  "cache_read": 0.0, "cache_create": 0.0},
    "sonar":                {"input": 1.0,   "output": 1.0,   "cache_read": 0.0, "cache_create": 0.0},
    "sonar-reasoning":      {"input": 1.0,   "output": 5.0,   "cache_read": 0.0, "cache_create": 0.0},
    # DeepSeek (pricing 19 dic 2026 da api-docs.deepseek.com). Tariffa di punta
    # (lun-ven 01-04 e 06-10 UTC); fuori punta costa la metà: qui il caso peggiore.
    "deepseek-flash":       {"input": 0.30,   "output": 1.20,  "cache_read": 0.006,   "cache_create": 0.0},
    "deepseek-v4-pro":      {"input": 1.32,   "output": 3.96,  "cache_read": 0.044,   "cache_create": 0.0},
    # Vecchio nome: servito e fatturato come deepseek-flash
    "deepseek-v4-flash":    {"input": 0.30,   "output": 1.20,  "cache_read": 0.006,   "cache_create": 0.0},
    # Legacy (deprecati 2026-07-24, mappano a v4-flash) — tenuti per retrocompat pricing
    "deepseek-chat":        {"input": 0.27,  "output": 1.10,  "cache_read": 0.07,  "cache_create": 0.0},
    "deepseek-reasoner":    {"input": 0.55,  "output": 2.19,  "cache_read": 0.14,  "cache_create": 0.0},
    # Ollama (locale → costo zero compute on-prem)
    "gemma4:latest":        {"input": 0.0, "output": 0.0, "cache_read": 0.0, "cache_create": 0.0},
    "gemma4:12b":           {"input": 0.0, "output": 0.0, "cache_read": 0.0, "cache_create": 0.0},
    "qwen3.5:9b":           {"input": 0.0, "output": 0.0, "cache_read": 0.0, "cache_create": 0.0},
    "llama3.1:70b":         {"input": 0.0, "output": 0.0, "cache_read": 0.0, "cache_create": 0.0},
    "llama3.1:8b":          {"input": 0.0, "output": 0.0, "cache_read": 0.0, "cache_create": 0.0},
    "qwen2.5:32b":          {"input": 0.0, "output": 0.0, "cache_read": 0.0, "cache_create": 0.0},
}


def compute_cost_usd(
    model: str,
    *,
    input_tokens: int = 0,
    output_tokens: int = 0,
    cache_read_tokens: int = 0,
    cache_create_tokens: int = 0,
) -> float:
    """Calcola costo USD per una singola call API.

    Modelli sconosciuti → 0.0 (no errore: l'audit log resta utilizzabile,
    il costo è underestimate ma noto). Aggiungere il modello a
    `MODEL_PRICING_USD_PER_M_TOKENS` per evitare drift.

    NB: usa float, non Decimal. Per analytics microcent precision sufficiente.
    Se un giorno servirà fatturazione interna AI, migrare a Decimal('0.0001').
    """
    p = MODEL_PRICING_USD_PER_M_TOKENS.get(model)
    if not p:
        return 0.0
    cost = (
        input_tokens * p["input"] / 1_000_000
        + output_tokens * p["output"] / 1_000_000
        + cache_read_tokens * p["cache_read"] / 1_000_000
        + cache_create_tokens * p["cache_create"] / 1_000_000
    )
    return round(cost, 6)


def log_ai_usage(
    *,
    db,
    user_id,
    conversation_id,
    provider: str,
    model: str,
    input_tokens: int = 0,
    output_tokens: int = 0,
    cache_read_tokens: int = 0,
    cache_create_tokens: int = 0,
    call_kind: str = "chat_with_tools",
    stop_reason: Optional[str] = None,
    duration_ms: Optional[int] = None,
    tenant_id: int = 1,
) -> None:
    """v3.5.0-alpha.66.16.4 — Persiste 1 riga AIUsageLog per la call.

    Best-effort: errori di I/O loggati ma non re-raise (il logging non
    deve mai bloccare la response AI all'utente). Calcola `cost_usd` via
    `compute_cost_usd` automaticamente.

    `db` è la Session SQLAlchemy del request. Tipo non annotato per evitare
    import circolari (SessionLocal sta in app/database.py che importa qui).
    """
    if db is None:
        return
    try:
        from app.models.models import AIUsageLog
        cost = compute_cost_usd(
            model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cache_read_tokens=cache_read_tokens,
            cache_create_tokens=cache_create_tokens,
        )
        row = AIUsageLog(
            tenant_id=tenant_id,
            user_id=user_id,
            conversation_id=conversation_id,
            provider=provider,
            model=model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cache_read_tokens=cache_read_tokens,
            cache_create_tokens=cache_create_tokens,
            cost_usd=cost,
            call_kind=call_kind,
            stop_reason=stop_reason,
            duration_ms=duration_ms,
        )
        db.add(row)
        # NB: niente commit. La transazione è del caller (router/loop).
    except Exception as e:
        logger.warning(f"log_ai_usage failed: {e}")


# ── α.172.335 — Motore unico: misura di ogni chiamata AI ─────────────
# Ogni provider costruito da `build_provider` viene "misurato": complete,
# chat, extract_json, extract_json_with_web_search (e chat_with_tools dei
# provider diversi da Claude, che registra già da sé) scrivono una riga
# AIUsageLog con token, costo, durata, esito e la funzione di Claqo che ha
# chiamato (`ai_task`). Prima finiva nel registro solo la chat dell'assistente.
#
# I provider annotano i token con `_note_usage`; l'involucro più esterno li
# somma (extract_json → complete = una sola riga). La scrittura avviene in un
# thread a parte con nuovi tentativi: la richiesta che chiama l'AI può avere
# una transazione SQLite aperta e non va bloccata.
import contextvars as _ctxv
import functools as _ft
import queue as _queue
import threading as _threading
import time as _time

_TASK: _ctxv.ContextVar[Optional[str]] = _ctxv.ContextVar("ai_task", default=None)
_ACC: _ctxv.ContextVar[Optional[list]] = _ctxv.ContextVar("ai_usage_acc", default=None)
_METERED = ("complete", "chat", "extract_json", "extract_json_with_web_search", "chat_with_tools")


class ai_task:
    """Etichetta le chiamate AI con la funzione di Claqo che le fa.
    Uso: `with ai_task("mail_reply"): ...` oppure `@ai_task("mail_reply")`
    sopra una funzione (anche async)."""

    def __init__(self, name: str):
        self.name = (name or "")[:32]
        self._tok = None

    def __enter__(self):
        self._tok = _TASK.set(self.name)
        return self

    def __exit__(self, *exc):
        _TASK.reset(self._tok)
        return False

    def __call__(self, fn):
        import inspect as _insp
        if _insp.iscoroutinefunction(fn):
            @_ft.wraps(fn)
            async def _aw(*a, **kw):
                with ai_task(self.name):
                    return await fn(*a, **kw)
            return _aw

        @_ft.wraps(fn)
        def _w(*a, **kw):
            with ai_task(self.name):
                return fn(*a, **kw)
        return _w


def current_ai_task() -> Optional[str]:
    return _TASK.get()


def _note_usage(input_tokens=0, output_tokens=0, cache_read=0, cache_write=0, stop=None) -> None:
    """Chiamato dai provider dopo ogni risposta dell'API."""
    acc = _ACC.get()
    if acc is not None:
        acc.append((int(input_tokens or 0), int(output_tokens or 0), int(cache_read or 0),
                    int(cache_write or 0), stop))


_USAGE_Q: "_queue.Queue[dict]" = _queue.Queue()
_USAGE_WORKER: Optional[_threading.Thread] = None
_USAGE_LOCK = _threading.Lock()


def _write_usage_row(row: dict, attempts: int = 6) -> bool:
    for i in range(attempts):
        try:
            from app.database import SessionLocal
            from app.models.models import AIUsageLog
            s = SessionLocal()
            try:
                s.add(AIUsageLog(**row))
                s.commit()
                return True
            finally:
                s.close()
        except Exception as e:
            if "locked" not in str(e).lower() or i == attempts - 1:
                logger.warning(f"registro costi AI non scritto: {e}")
                return False
            _time.sleep(0.5 * (i + 1))
    return False


def _usage_worker() -> None:
    while True:
        row = _USAGE_Q.get()
        try:
            _write_usage_row(row)
        finally:
            _USAGE_Q.task_done()


def _enqueue_usage(row: dict) -> None:
    global _USAGE_WORKER
    with _USAGE_LOCK:
        if _USAGE_WORKER is None or not _USAGE_WORKER.is_alive():
            _USAGE_WORKER = _threading.Thread(target=_usage_worker, name="ai-usage-log", daemon=True)
            _USAGE_WORKER.start()
    _USAGE_Q.put(row)


def flush_usage_log(timeout: float = 10.0) -> None:
    """Attende che le righe in coda siano scritte (test, chiusura)."""
    end = _time.time() + timeout
    while _USAGE_Q.unfinished_tasks and _time.time() < end:
        _time.sleep(0.02)


def _meter_provider(prov: "AIProvider", provider_id: str) -> "AIProvider":
    for meth in _METERED:
        if meth == "chat_with_tools" and isinstance(prov, ClaudeProvider):
            continue   # registra già da sé (ai_loop passa usage_db)
        orig = getattr(prov, meth, None)
        if orig is None:
            continue

        def _wrapped(*a, __orig=orig, __meth=meth, **kw):
            if _ACC.get() is not None:          # chiamata interna: conta l'esterna
                return __orig(*a, **kw)
            acc: list = []
            tok = _ACC.set(acc)
            t0 = _time.time()
            err = None
            try:
                return __orig(*a, **kw)
            except Exception as e:
                err = e
                raise
            finally:
                _ACC.reset(tok)
                try:
                    _record_call(prov, provider_id, __meth, acc, err, int((_time.time() - t0) * 1000), kw)
                except Exception as e:  # il registro non deve mai rompere la chiamata
                    logger.debug(f"misura AI fallita: {e}")
        setattr(prov, meth, _wrapped)
    return prov


def _record_call(prov, provider_id: str, meth: str, acc: list, err, duration_ms: int, kw: dict) -> None:
    model = getattr(prov, "model", None) or getattr(prov, "model_name", None) or "?"
    inp = sum(x[0] for x in acc)
    out = sum(x[1] for x in acc)
    cr = sum(x[2] for x in acc)
    cw = sum(x[3] for x in acc)
    stop = (f"error:{type(err).__name__}" if err is not None
            else next((x[4] for x in reversed(acc) if x[4]), None))
    try:
        from app.context import current_tenant_id
        tid = getattr(prov, "_usage_tenant_id", None) or current_tenant_id()
    except Exception:
        tid = getattr(prov, "_usage_tenant_id", None) or 1
    kind = (_TASK.get() or meth) if meth != "chat_with_tools" else "chat_with_tools"
    _enqueue_usage({
        "tenant_id": tid,
        "user_id": kw.get("usage_user_id") or getattr(prov, "_usage_user_id", None),
        "conversation_id": kw.get("usage_conversation_id"),
        "provider": provider_id, "model": str(model)[:64],
        "input_tokens": inp, "output_tokens": out,
        "cache_read_tokens": cr, "cache_create_tokens": cw,
        "cost_usd": compute_cost_usd(str(model), input_tokens=inp, output_tokens=out,
                                     cache_read_tokens=cr, cache_create_tokens=cw),
        "call_kind": kind[:32], "stop_reason": (str(stop)[:64] if stop else None),
        "duration_ms": duration_ms,
    })


def _usage_from_openai(u) -> tuple:
    """(input non in cache, output, letti da cache) da usage OpenAI-compatibile
    (oggetto SDK o dict). DeepSeek riporta prompt_cache_hit_tokens."""
    if u is None:
        return 0, 0, 0
    g = (lambda k, d=0: (u.get(k, d) if isinstance(u, dict) else getattr(u, k, d)) or 0)
    prompt, completion = g("prompt_tokens"), g("completion_tokens")
    details = g("prompt_tokens_details", None)
    cached = g("prompt_cache_hit_tokens") or (
        (details.get("cached_tokens", 0) if isinstance(details, dict) else getattr(details, "cached_tokens", 0))
        if details else 0) or 0
    return max(prompt - cached, 0), completion, cached


# ── Config dataclass ──────────────────────────────────────────

@dataclass
class ProviderConfig:
    """Config concreta per istanziare un provider, indipendente da .env vs DB."""
    provider: str
    api_key: Optional[str] = None
    model: Optional[str] = None
    base_url: Optional[str] = None


# ── Tool-use response ─────────────────────────────────────────

@dataclass
class ToolUse:
    """Una richiesta del modello di invocare un tool. `id` è opaco al backend
    (Anthropic genera 'toolu_xxx', OpenAI genera UUID, Gemini genera index str)
    e DEVE essere riportato pari pari nel tool_result corrispondente."""
    id: str
    name: str
    input: dict[str, Any]


@dataclass
class ToolUseResponse:
    """Risposta di un turno chat_with_tools, normalizzata cross-provider.

    - `text`: testo libero emesso dal modello (può essere vuoto se il modello
      ha solo prodotto tool_use senza commento).
    - `tool_uses`: tool che il modello vuole invocare in questo turno.
    - `stop_reason`: 'end_turn' | 'tool_use' | 'max_tokens' | 'stop_sequence' | 'other'.
    - `raw_assistant_message`: payload assistant da rimettere intero in `messages`
      al prossimo turno (Anthropic: lista di content blocks; OpenAI: dict
      message; Gemini: dict). Opaco — non interpretare.
    """
    text: str
    tool_uses: list[ToolUse] = field(default_factory=list)
    stop_reason: str = "end_turn"
    raw_assistant_message: Any = None


# ── Interfaccia ───────────────────────────────────────────────

class AIProvider(ABC):
    @abstractmethod
    def complete(self, system: str, user: str, max_tokens: int = 2000,
                 temperature: float = 0.3) -> str: ...

    @abstractmethod
    def chat(self, messages: list[dict], system: Optional[str] = None,
             max_tokens: int = 2000, temperature: float = 0.5) -> str: ...

    @property
    @abstractmethod
    def name(self) -> str: ...

    def extract_json(self, system: str, user: str, max_tokens: int = 3000) -> Optional[dict]:
        """v3.5.0-alpha.172.110 — Diagnostica: salva ultima diagnosi in
        ``self.last_extract_diag`` (dict con ``stage`` + ``error`` + ``raw_preview``)
        così l'endpoint chiamante può propagare un messaggio user-friendly invece
        del generico "no response".
        """
        system_with_json = (
            system + "\n\nIMPORTANTE: Rispondi SOLO con un oggetto JSON valido, "
            "senza testo prima o dopo, senza markdown, senza backtick."
        )
        self.last_extract_diag = None
        try:
            response = self.complete(system_with_json, user, max_tokens=max_tokens, temperature=0.1)
        except Exception as e:
            err_msg = f"{type(e).__name__}: {e}"
            logger.error(f"AI extract_json complete() failed: {err_msg}")
            from app.services.ai_errors import friendly as _friendly
            self.last_extract_diag = {"stage": "complete", "error": _friendly(e), "raw_preview": ""}
            return None
        parsed = safe_json_parse(response)
        if parsed is None:
            preview = (response or "")[:200].replace("\n", " ")
            logger.error(f"AI extract_json: safe_json_parse returned None. Raw preview: {preview!r}")
            self.last_extract_diag = {
                "stage": "parse",
                "error": "Risposta AI non in formato JSON valido (markdown/spiegazione/troncata)",
                "raw_preview": preview,
            }
        return parsed

    def supports_web_search(self) -> bool:
        """True se il provider espone un tool web_search server-side nativo."""
        return False

    def supports_tools(self) -> bool:
        """True se il provider supporta il loop tool_use (Claude/OpenAI/Gemini).
        Provider che ritornano False (Ollama, Perplexity) usano il fallback
        markdown ```action``` legacy.
        """
        return False

    def supports_vision(self) -> bool:
        """v3.5.0-alpha.53 — True se il provider accetta image blocks
        nei messaggi user. Quando False, il copilot cade su placeholder
        testuale (vedi `copilot_attachments.build_user_content_blocks`).
        """
        return False

    def chat_with_tools(self, messages: list[Any], system: Optional[str],
                        tools: list[dict], max_tokens: int = 4000,
                        temperature: float = 0.3) -> ToolUseResponse:
        """Esegue UN turno di chat con tool-use abilitato.

        - `messages`: storico conversazione in formato canonico Anthropic
          (lista di {role, content}, dove content può essere stringa o lista
          di blocks misti text/tool_use/tool_result).
        - `system`: system prompt (può essere None).
        - `tools`: lista di tool descriptors in formato Anthropic
          ({name, description, input_schema}). Il provider concreto le converte
          al proprio formato interno.

        Default: solleva NotImplementedError. Provider che supportano tool-use
        (Claude/OpenAI/Gemini) override.
        """
        raise NotImplementedError(f"{self.name} non supporta tool_use")

    def extract_json_with_web_search(self, system: str, user: str,
                                     max_tokens: int = 4000,
                                     max_searches: int = 5) -> Optional[dict]:
        """
        Esegue una ricerca web autonoma (multi-step) e ritorna un JSON strutturato.
        Default: non supportato. Override in ClaudeProvider.
        """
        return None


# ── Mixin tool-use OpenAI-compatible ──────────────────────────

def assemble_openai_stream(lines, on_text) -> tuple[dict, Optional[dict]]:
    """α.172.357 — Ricompone uno stream SSE chat/completions nello stesso
    `message` della risposta non in streaming: testo, tool_calls (argomenti
    arrivati a pezzi, per indice) ed eventuale extra_content (Gemini).
    Ogni pezzo di testo va subito a `on_text`. Ritorna (message, usage)."""
    text: list[str] = []
    calls: dict[int, dict] = {}
    usage = None
    for raw in lines:
        line = raw.strip() if isinstance(raw, str) else raw.decode("utf-8", "replace").strip()
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            break
        try:
            chunk = json.loads(data)
        except ValueError:
            continue
        if chunk.get("usage"):
            usage = chunk["usage"]
        for ch in chunk.get("choices") or []:
            delta = ch.get("delta") or {}
            piece = delta.get("content")
            if piece:
                text.append(piece)
                on_text(piece)
            for tc in delta.get("tool_calls") or []:
                idx = tc.get("index", len(calls))
                cur = calls.setdefault(idx, {"id": None, "type": "function",
                                             "function": {"name": "", "arguments": ""}})
                if tc.get("id"):
                    cur["id"] = tc["id"]
                fn = tc.get("function") or {}
                if fn.get("name"):
                    cur["function"]["name"] += fn["name"]
                args = fn.get("arguments")
                if isinstance(args, dict):
                    cur["function"]["arguments"] = args
                elif args:
                    cur["function"]["arguments"] += args
                if tc.get("extra_content"):
                    cur["extra_content"] = tc["extra_content"]
    msg: dict = {"role": "assistant", "content": "".join(text)}
    if calls:
        msg["tool_calls"] = [calls[i] for i in sorted(calls)]
    return msg, usage


class OpenAICompatToolsMixin:
    """Tool-use per provider con API chat-completions OpenAI-compatible.
    Richiede che il provider esponga `_post_chat(payload: dict) -> dict`
    (JSON completo, con `choices[0].message`) e abbia `self.model`."""

    def supports_tools(self) -> bool:
        return True

    # α.172.357 — streaming: i provider che espongono `_http_target` (endpoint
    # /chat/completions via httpx) o un proprio `_stream_chat` mandano il testo
    # a pezzi; gli altri rispondono in un colpo solo (on_text riceve tutto).
    _STREAM_USAGE = True   # stream_options.include_usage accettato dal fornitore

    def _stream_chat(self, payload: dict, on_text) -> Optional[dict]:
        target = getattr(self, "_http_target", None)
        if target is None:
            return None
        url, headers, body, timeout = target(payload)
        body = dict(body)
        body["stream"] = True
        if self._STREAM_USAGE:
            body["stream_options"] = {"include_usage": True}
        with httpx.Client(timeout=timeout) as client:
            with client.stream("POST", url, headers=headers, json=body) as r:
                if r.status_code >= 400:
                    r.read()
                    r.raise_for_status()
                msg, usage = assemble_openai_stream(r.iter_lines(), on_text)
        _note_usage(*_usage_from_openai(usage))
        return msg

    def chat_with_tools(self, messages, system, tools, max_tokens=4000, temperature=0.3,
                        *, usage_db=None, usage_user_id=None,
                        usage_conversation_id=None, usage_tenant_id: int = 1,
                        on_text=None):
        from app.services.openai_tools import (
            to_openai_messages, to_openai_tools, from_openai_message,
        )
        payload = {
            "model": self.model,
            "messages": to_openai_messages(
                messages, system,
                keep_extra_content=getattr(self, "_KEEPS_EXTRA_CONTENT", False)),
            "tools": to_openai_tools(tools),
            "tool_choice": "auto",
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        msg = self._stream_chat(payload, on_text) if on_text else None
        if msg is not None:
            return from_openai_message(msg)
        data = self._post_chat(payload)
        try:
            msg = data["choices"][0]["message"]
        except (KeyError, IndexError, TypeError):
            msg = {"content": ""}
        if on_text and msg.get("content"):
            on_text(msg["content"])
        return from_openai_message(msg)


# ── Provider concreti ─────────────────────────────────────────

# α.172.330 — Regole per famiglia di modello Claude.
# - Opus 4.7+ e tutta la famiglia 5 rifiutano temperature/top_p/top_k (400).
# - Famiglia 5 (Opus/Sonnet/Haiku 5.x, Fable, Mythos): thinking sempre o di
#   default attivo; i blocchi thinking vanno rimandati invariati nel loop e
#   sono legati alla conversazione ("preserved thinking"). Il nostro system
#   prompt cambia a ogni richiesta (contesto della pagina), quindi chiediamo
#   all'API di scartare i blocchi non più validi invece di dare errore.
_CLAUDE_GEN5_PREFIXES = ("claude-opus-5", "claude-sonnet-5", "claude-haiku-5",
                         "claude-fable", "claude-mythos")
_CLAUDE_NO_SAMPLING = _CLAUDE_GEN5_PREFIXES + ("claude-opus-4-7", "claude-opus-4-8")
_CLAUDE_NEW_WEB_SEARCH = _CLAUDE_NO_SAMPLING + ("claude-opus-4-6", "claude-sonnet-4-6")
THINKING_BINDING_BETA = "thinking-binding-controls-2026-08-01"


def _model_id(model: Optional[str]) -> str:
    m = (model or "").strip().lower()
    return m[len("anthropic."):] if m.startswith("anthropic.") else m


def _catalog_info(model: Optional[str]) -> dict:
    try:
        from app.services.ai_models_catalog import model_info
        return model_info("claude", _model_id(model))
    except Exception:
        return {"capabilities": {}, "quirks": {}}


def claude_is_gen5(model: Optional[str]) -> bool:
    """Famiglia 5 per nome, oppure — per i modelli usciti dopo questo codice —
    per capacità lette dal catalogo: thinking adattivo sì, budget manuale no."""
    if _model_id(model).startswith(_CLAUDE_GEN5_PREFIXES):
        return True
    th = ((_catalog_info(model)["capabilities"] or {}).get("thinking") or {}).get("types") or {}
    try:
        return bool(th["adaptive"]["supported"]) and not th["enabled"]["supported"]
    except (KeyError, TypeError):
        return False


def claude_accepts_sampling(model: Optional[str]) -> bool:
    if _model_id(model).startswith(_CLAUDE_NO_SAMPLING) or claude_is_gen5(model):
        return False
    return not _catalog_info(model)["quirks"].get("no_sampling")


_SAMPLING_PARAMS = ("temperature", "top_p", "top_k")


def _sdk_has_temperature() -> bool:
    """α.172.331 — l'SDK anthropic 1.x ha tolto `temperature` dalla firma di
    messages.create (TypeError), mentre l'API 2023-06-01 la accetta ancora
    sui modelli 4.x: in quel caso va passata nel corpo (`extra_body`)."""
    try:
        import inspect
        from anthropic.resources.messages import Messages
        return "temperature" in inspect.signature(Messages.create).parameters
    except Exception:
        return True


_SDK_HAS_TEMPERATURE = _sdk_has_temperature()


def _has_sampling(kw: dict) -> bool:
    return any(p in kw for p in _SAMPLING_PARAMS) or any(
        p in (kw.get("extra_body") or {}) for p in _SAMPLING_PARAMS)


def _without_sampling(kw: dict) -> dict:
    out = {k: v for k, v in kw.items() if k not in _SAMPLING_PARAMS}
    if "extra_body" in out:
        body = {k: v for k, v in out["extra_body"].items() if k not in _SAMPLING_PARAMS}
        if body:
            out["extra_body"] = body
        else:
            out.pop("extra_body")
    return out


def _rejects_sampling(e: Exception) -> bool:
    msg = str(e).lower()
    return getattr(e, "status_code", None) == 400 and any(p in msg for p in _SAMPLING_PARAMS)


def _strip_thinking(messages: list[Any]) -> list[Any]:
    """Copia della storia senza blocchi thinking/redacted_thinking (recupero
    una tantum quando l'API rifiuta un blocco legato a un'altra conversazione)."""
    out = []
    for m in messages:
        if isinstance(m, dict) and isinstance(m.get("content"), list):
            blocks = [b for b in m["content"]
                      if not (isinstance(b, dict) and b.get("type") in ("thinking", "redacted_thinking"))]
            if not blocks:
                blocks = [{"type": "text", "text": "…"}]
            out.append({**m, "content": blocks})
        else:
            out.append(m)
    return out


def _response_text(resp) -> str:
    """Testo della risposta letto per tipo di blocco: con il thinking attivo il
    primo blocco può essere `thinking`, non `text`."""
    parts = [getattr(b, "text", "") or "" for b in (getattr(resp, "content", None) or [])
             if getattr(b, "type", "") == "text"]
    text = "\n".join(p for p in parts if p).strip()
    if not text and getattr(resp, "stop_reason", "") == "refusal":
        return REFUSAL_TEXT
    return text


def _without_foreign_fields(messages: list) -> list:
    """α.172.336 — toglie dai blocchi tool_use i campi di altri fornitori
    (`extra_content` di Gemini) se la conversazione passa a Claude, che
    rifiuterebbe la richiesta."""
    out = []
    for m in messages or []:
        content = m.get("content") if isinstance(m, dict) else None
        if isinstance(content, list) and any(
                isinstance(b, dict) and b.get("type") == "tool_use" and "extra_content" in b
                for b in content):
            m = {**m, "content": [
                {k: v for k, v in b.items() if k != "extra_content"}
                if isinstance(b, dict) and b.get("type") == "tool_use" else b
                for b in content]}
        out.append(m)
    return out


def _openai_noted(resp):
    """α.172.335 — annota i token di una risposta OpenAI SDK."""
    _note_usage(*_usage_from_openai(getattr(resp, "usage", None)))
    return resp




def _claude_noted(resp):
    """α.172.335 — annota i token di una risposta Claude per il registro costi."""
    u = getattr(resp, "usage", None)
    if u is not None:
        _note_usage(getattr(u, "input_tokens", 0), getattr(u, "output_tokens", 0),
                    getattr(u, "cache_read_input_tokens", 0), getattr(u, "cache_creation_input_tokens", 0),
                    getattr(resp, "stop_reason", None))
    return resp


REFUSAL_TEXT = ("Il modello ha rifiutato la richiesta per i suoi filtri di sicurezza. "
                "Riformula la domanda o prova un altro modello.")


class ClaudeProvider(AIProvider):
    def __init__(self, cfg: ProviderConfig):
        try:
            from anthropic import Anthropic
        except ImportError:
            raise RuntimeError("anthropic package not installed")
        if not cfg.api_key:
            raise RuntimeError("ANTHROPIC_API_KEY mancante")
        self.client = Anthropic(api_key=cfg.api_key)
        self.model = cfg.model or settings.anthropic_model

    @property
    def name(self) -> str: return f"Claude ({self.model})"

    def complete(self, system, user, max_tokens=2000, temperature=0.3):
        # v3.5.0-alpha.172.118 — auto-streaming quando max_tokens > 16K perché
        # SDK Anthropic richiede streaming per request che possono superare
        # 10 minuti (vedi delivery_items_parser pass2 con PIPERFILM-DELIVERY).
        kwargs = self._base_kwargs(max_tokens, temperature)
        kwargs.update(system=system, messages=[{"role": "user", "content": user}])
        return self._run_text(kwargs)

    def chat(self, messages, system=None, max_tokens=2000, temperature=0.5):
        kwargs = self._base_kwargs(max_tokens, temperature)
        kwargs["messages"] = messages
        if system: kwargs["system"] = system
        # v3.5.0-alpha.172.128 — auto-streaming >16K (come complete()): il SDK
        # Anthropic richiede streaming per output grandi (es. estrazione
        # head-specs vision su capitolati a molte pagine). Senza streaming
        # l'output viene troncato → JSON non parsabile.
        return self._run_text(kwargs)

    # ── helper comuni (α.172.330) ──
    def _max_tokens(self, max_tokens: int) -> int:
        # Famiglia 5: il thinking consuma max_tokens prima della risposta;
        # un limite tarato sui 4.x tronca le risposte. Margine minimo 16K.
        return max(max_tokens, 16000) if claude_is_gen5(self.model) else max_tokens

    def _base_kwargs(self, max_tokens: int, temperature: Optional[float]) -> dict:
        kw: dict = {"model": self.model, "max_tokens": self._max_tokens(max_tokens)}
        if temperature is not None and claude_accepts_sampling(self.model):
            if _SDK_HAS_TEMPERATURE:
                kw["temperature"] = temperature
            else:
                kw["extra_body"] = {"temperature": temperature}
        return kw

    def _run_text(self, kwargs: dict) -> str:
        if kwargs["max_tokens"] > 16000:
            try:
                with self.client.messages.stream(**kwargs) as stream:
                    return _response_text(_claude_noted(stream.get_final_message()))
            except Exception as e:
                if not (_has_sampling(kwargs) and _rejects_sampling(e)):
                    raise
                self._learn_no_sampling(e)
                kwargs = _without_sampling(kwargs)
                with self.client.messages.stream(**kwargs) as stream:
                    return _response_text(_claude_noted(stream.get_final_message()))
        return _response_text(self._create_with_recovery(kwargs))

    def _learn_no_sampling(self, e: Exception) -> None:
        logger.warning(f"Claude {self.model}: temperature rifiutata, riprovo senza ({str(e)[:120]})")
        try:
            from app.services.ai_models_catalog import record_quirk
            record_quirk("claude", _model_id(self.model), "no_sampling")
        except Exception:
            pass

    def _create_with_recovery(self, kwargs: dict, call=None):
        """messages.create con un solo recupero: se l'API rifiuta il beta o un
        blocco thinking non più valido, riprova senza beta e senza blocchi
        thinking nella storia (il turno riparte senza quel ragionamento).
        α.172.357 — `call` sostituisce messages.create (es. versione in
        streaming): gli errori 400 arrivano prima del primo pezzo di testo."""
        if call is None:
            call = lambda kw: self.client.messages.create(**kw)  # noqa: E731
        try:
            return _claude_noted(call(kwargs))
        except Exception as e:
            msg = str(e)
            status = getattr(e, "status_code", None)
            if _has_sampling(kwargs) and _rejects_sampling(e):
                # α.172.330 — paracadute: modello nuovo che rifiuta temperature.
                self._learn_no_sampling(e)
                return self._create_with_recovery(_without_sampling(kwargs), call)
            if not (status == 400 and ("signature" in msg or "block_binding" in msg
                                       or THINKING_BINDING_BETA in msg or "anthropic-beta" in msg)):
                raise
            logger.warning(f"Claude: recupero thinking dopo 400 ({msg[:160]})")
            retry = {k: v for k, v in kwargs.items() if k not in ("extra_headers", "extra_body")}
            retry["messages"] = _strip_thinking(kwargs.get("messages") or [])
            return _claude_noted(call(retry))

    def _stream_call(self, on_text):
        """α.172.357 — messages.stream: manda il testo a pezzi, ritorna il
        messaggio finale (stesso oggetto di messages.create)."""
        def call(kw):
            with self.client.messages.stream(**kw) as stream:
                for ev in stream:
                    if getattr(ev, "type", "") == "text" and getattr(ev, "text", ""):
                        on_text(ev.text)
                return stream.get_final_message()
        return call

    def supports_web_search(self) -> bool:
        return True

    def supports_tools(self) -> bool:
        return True

    def supports_vision(self) -> bool:
        # Tutti i modelli Claude 3.x+ supportano image blocks nativamente
        return True

    def chat_with_tools(self, messages, system, tools, max_tokens=4000, temperature=0.3,
                        *, usage_db=None, usage_user_id=None,
                        usage_conversation_id=None, usage_tenant_id: int = 1,
                        on_text=None):
        """Loop tool_use Anthropic. Ritorna UN turno (un singolo round-trip API).
        Il caller decide se proseguire (eseguire i tool, append tool_result,
        richiamare chat_with_tools) o fermarsi (mutation in attesa di Apply).

        v3.5.0-alpha.66.14.7 — Prompt caching su system + tools per ridurre
        ~90% del costo input ricorrente (Anthropic addebita 0.1× cache hits
        vs 1× cold). Soglia minima 1024 tokens per Claude 3.x+, sotto la
        soglia il marker `cache_control` viene ignorato senza errore.

        v3.5.0-alpha.66.16.4 (R10) — Logging persistente AIUsageLog. I
        parametri `usage_*` sono opzionali: se passati, loga 1 row con
        token + costo USD. Caller (`ai_loop.advance_loop`) ha db+user+conv
        a portata di mano e può popolarli senza overhead.
        """
        import time as _t
        _t0 = _t.time()
        kwargs: dict = self._base_kwargs(max_tokens, temperature)
        kwargs["messages"] = _without_foreign_fields(messages)
        if claude_is_gen5(self.model):
            # Il system prompt si ricostruisce a ogni richiesta: i blocchi
            # thinking dei turni precedenti vengono scartati dall'API invece
            # di far fallire la richiesta (400 "bound to a different conversation").
            kwargs["extra_headers"] = {"anthropic-beta": THINKING_BINDING_BETA}
            kwargs["extra_body"] = {"thinking": {
                "type": "adaptive",
                "block_binding": {"prefix_mismatch_behavior": "drop_block"},
            }}
        # System prompt: cache_control ephemeral. Accettiamo sia stringa (compat
        # con call site esistenti) che list di blocks già pronta.
        if system:
            if isinstance(system, str):
                kwargs["system"] = [{
                    "type": "text",
                    "text": system,
                    "cache_control": {"type": "ephemeral"},
                }]
            else:
                kwargs["system"] = system
        # Tools: marca l'ULTIMO tool con cache_control. Anthropic estende il
        # cache fino a quel punto (cumulativo: system+tools cachato insieme).
        if tools:
            cached_tools = list(tools)
            if cached_tools:
                last = dict(cached_tools[-1])
                last["cache_control"] = {"type": "ephemeral"}
                cached_tools[-1] = last
            kwargs["tools"] = cached_tools

        resp = self._create_with_recovery(kwargs, self._stream_call(on_text) if on_text else None)

        # v3.5.0-alpha.66.14.7 — Log cache stats + (R10) persistenza AIUsageLog.
        cc_in, cr_in, tot_in, tot_out = 0, 0, 0, 0
        try:
            usage = getattr(resp, "usage", None)
            if usage is not None:
                cc_in = getattr(usage, "cache_creation_input_tokens", 0) or 0
                cr_in = getattr(usage, "cache_read_input_tokens", 0) or 0
                tot_in = getattr(usage, "input_tokens", 0) or 0
                tot_out = getattr(usage, "output_tokens", 0) or 0
                if cc_in or cr_in:
                    logger.info(
                        f"[anthropic cache] read={cr_in} create={cc_in} "
                        f"input={tot_in} output={tot_out} "
                        f"hit_ratio={cr_in/(cr_in+tot_in) if (cr_in+tot_in) else 0:.0%}"
                    )
        except Exception:
            pass

        # v3.5.0-alpha.66.16.4 (R10) — Persisti riga AIUsageLog se il caller
        # ha passato i `usage_*` parametri.
        if usage_db is not None:
            log_ai_usage(
                db=usage_db,
                user_id=usage_user_id,
                conversation_id=usage_conversation_id,
                tenant_id=usage_tenant_id,
                provider="claude",
                model=self.model,
                input_tokens=tot_in,
                output_tokens=tot_out,
                cache_read_tokens=cr_in,
                cache_create_tokens=cc_in,
                call_kind="chat_with_tools",
                stop_reason=str(getattr(resp, "stop_reason", "") or ""),
                duration_ms=int((_t.time() - _t0) * 1000),
            )

        text_parts: list[str] = []
        tool_uses: list[ToolUse] = []
        # Salviamo il content blocks completo per rimetterlo in messages al prossimo turno.
        # Anthropic vuole gli oggetti TextBlock/ToolUseBlock; ma accetta anche dict equivalenti.
        raw_blocks: list[dict] = []
        for block in resp.content:
            btype = getattr(block, "type", "")
            if btype == "text":
                txt = getattr(block, "text", "") or ""
                text_parts.append(txt)
                raw_blocks.append({"type": "text", "text": txt})
            elif btype == "tool_use":
                tu = ToolUse(
                    id=getattr(block, "id", ""),
                    name=getattr(block, "name", ""),
                    input=dict(getattr(block, "input", {}) or {}),
                )
                tool_uses.append(tu)
                raw_blocks.append({
                    "type":  "tool_use",
                    "id":    tu.id,
                    "name":  tu.name,
                    "input": tu.input,
                })
            elif btype in ("thinking", "redacted_thinking"):
                # α.172.330 — va rimandato identico (firma inclusa) al turno dopo.
                raw_blocks.append(block.model_dump(mode="json", exclude_none=True))
            else:
                # Future-proof: ignora blocks sconosciuti ma logga.
                logger.warning(f"Anthropic content block sconosciuto: type={btype!r}")

        text = "\n".join(p for p in text_parts if p).strip()
        if not text and not tool_uses and getattr(resp, "stop_reason", "") == "refusal":
            text = REFUSAL_TEXT
        if not raw_blocks:
            raw_blocks.append({"type": "text", "text": text or "…"})
        return ToolUseResponse(
            text=text,
            tool_uses=tool_uses,
            stop_reason=getattr(resp, "stop_reason", "end_turn") or "end_turn",
            raw_assistant_message={"role": "assistant", "content": raw_blocks},
        )

    def extract_json_with_web_search(self, system, user, max_tokens=4000, max_searches=5):
        """
        Usa il tool server-side `web_search_20250305` di Anthropic.
        Il modello decide autonomamente quante ricerche fare (cap = max_searches),
        legge i risultati lato server, e produce il JSON finale.
        """
        system_with_json = (
            system + "\n\nProcedura obbligatoria: 1) Cerca sul web tutte le informazioni "
            "necessarie usando il tool web_search (puoi farlo più volte con query diverse: "
            "sito ufficiale, P.IVA + nome, filmografia recente, sede legale). "
            "2) Solo dopo aver completato la ricerca, rispondi con UN SOLO oggetto JSON "
            "valido secondo lo schema, senza testo prima o dopo, senza markdown, senza backtick."
        )
        try:
            # α.172.330 — versione con filtro dinamico sui modelli recenti.
            ws_type = ("web_search_20260209" if _model_id(self.model).startswith(_CLAUDE_NEW_WEB_SEARCH)
                       else "web_search_20250305")
            resp = _claude_noted(self.client.messages.create(
                model=self.model,
                max_tokens=self._max_tokens(max_tokens),
                system=system_with_json,
                tools=[{
                    "type": ws_type,
                    "name": "web_search",
                    "max_uses": max_searches,
                }],
                messages=[{"role": "user", "content": user}],
            ))
            full_text = _response_text(resp)
            if not full_text:
                logger.warning("Anthropic web_search: nessun blocco text in risposta")
                return None
            return safe_json_parse(full_text)
        except Exception as e:
            logger.error(f"Anthropic web_search extract_json failed: {e}")
            return None


class OpenAIProvider(OpenAICompatToolsMixin, AIProvider):
    def __init__(self, cfg: ProviderConfig):
        try:
            from openai import OpenAI
        except ImportError:
            raise RuntimeError("openai package not installed")
        if not cfg.api_key:
            raise RuntimeError("OPENAI_API_KEY mancante")
        self.client = OpenAI(api_key=cfg.api_key)
        self.model = cfg.model or settings.openai_model

    @property
    def name(self) -> str: return f"OpenAI ({self.model})"

    def _create(self, **kw):
        """α.172.330 — chat.completions con i parametri adattati al modello.
        I modelli recenti (serie o, GPT-5) rifiutano `max_tokens` (vogliono
        `max_completion_tokens`) e una temperature diversa dal default: se il
        fornitore rifiuta, riprova adattato e se lo ricorda per quel modello."""
        from app.services.ai_models_catalog import has_quirk, record_quirk
        if has_quirk("openai", self.model, "max_completion_tokens") and "max_tokens" in kw:
            kw["max_completion_tokens"] = kw.pop("max_tokens")
        if has_quirk("openai", self.model, "no_sampling"):
            kw.pop("temperature", None)
        for _ in range(3):
            try:
                return _openai_noted(self.client.chat.completions.create(**kw))
            except Exception as e:
                msg = str(e).lower()
                if getattr(e, "status_code", None) != 400:
                    raise
                if "max_tokens" in msg and "max_completion_tokens" in msg and "max_tokens" in kw:
                    record_quirk("openai", self.model, "max_completion_tokens")
                    kw["max_completion_tokens"] = kw.pop("max_tokens")
                elif "temperature" in msg and "temperature" in kw:
                    record_quirk("openai", self.model, "no_sampling")
                    kw.pop("temperature")
                else:
                    raise
        return _openai_noted(self.client.chat.completions.create(**kw))

    def complete(self, system, user, max_tokens=2000, temperature=0.3):
        resp = self._create(
            model=self.model, max_tokens=max_tokens, temperature=temperature,
            messages=[{"role": "system", "content": system},
                      {"role": "user", "content": user}])
        return resp.choices[0].message.content or ""

    def chat(self, messages, system=None, max_tokens=2000, temperature=0.5):
        msgs = [{"role": "system", "content": system}] if system else []
        # v3.5.0-alpha.53 — Traduzione image blocks Anthropic-canonici → OpenAI
        for m in messages:
            msgs.append({
                "role": m.get("role", "user"),
                "content": _translate_blocks_to_openai(m.get("content", "")),
            })
        resp = self._create(
            model=self.model, max_tokens=max_tokens, temperature=temperature, messages=msgs)
        return resp.choices[0].message.content or ""

    def supports_vision(self) -> bool:
        # GPT-4o e o1 supportano vision; o3-mini no.
        # Verifico via model name (tutti i recenti hanno multimodal).
        model = (self.model or "").lower()
        return any(k in model for k in ("4o", "vision", "o1", "gpt-4-turbo"))

    def _post_chat(self, payload: dict) -> dict:
        resp = self._create(**payload)
        try:
            return resp.model_dump()
        except AttributeError:
            m = resp.choices[0].message
            return {"choices": [{"message": {
                "content": m.content or "",
                "tool_calls": [{
                    "id": getattr(tc, "id", None),
                    "type": "function",
                    "function": {"name": tc.function.name, "arguments": tc.function.arguments},
                } for tc in (getattr(m, "tool_calls", None) or [])],
            }}]}


class GeminiProvider(OpenAICompatToolsMixin, AIProvider):
    """
    Google Gemini tramite l'endpoint compatibile OpenAI
    (https://generativelanguage.googleapis.com/v1beta/openai/).

    α.172.336 — prima usava `google-generativeai`, SDK dismesso da Google e
    senza tool-use nel nostro codice: con Gemini l'assistente girava sul
    vecchio percorso a blocchi ```action```. Ora stesso loop strumenti degli
    altri provider. I modelli Gemini 3 legano le chiamate a strumenti a una
    "thought signature" (`extra_content.google`) che va rimandata invariata:
    la conserviamo nel blocco tool_use (`_KEEPS_EXTRA_CONTENT`).
    """
    BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai"
    _KEEPS_EXTRA_CONTENT = True
    # I modelli 2.5/3 ragionano di default e il ragionamento consuma
    # max_tokens: sotto questa soglia la risposta può arrivare vuota.
    _MIN_TOKENS = 4096

    def __init__(self, cfg: ProviderConfig):
        if not cfg.api_key:
            raise RuntimeError("GOOGLE_API_KEY mancante")
        self.api_key = cfg.api_key
        self.model = cfg.model or settings.google_model
        self.base_url = (cfg.base_url or self.BASE_URL).rstrip("/")

    @property
    def model_name(self) -> str:      # compat con chi leggeva il vecchio attributo
        return self.model

    @property
    def name(self) -> str: return f"Gemini ({self.model})"

    def supports_vision(self) -> bool:
        return True

    def _prepare(self, payload: dict) -> dict:
        payload = dict(payload)
        payload["max_tokens"] = max(int(payload.get("max_tokens") or 0), self._MIN_TOKENS)
        if payload.get("tools"):
            # Gemini rifiuta alcune clausole JSON Schema (default, additionalProperties…)
            from app.services.ai_tools import _gemini_clean_schema
            payload["tools"] = [
                {**t, "function": {**t["function"],
                                   "parameters": _gemini_clean_schema(t["function"].get("parameters") or {})}}
                for t in payload["tools"]]
        return payload

    def _http_target(self, payload: dict):
        """α.172.357 — endpoint per lo streaming (vedi OpenAICompatToolsMixin)."""
        return (f"{self.base_url}/chat/completions",
                {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
                self._prepare(payload), 180)

    def _post_chat(self, payload: dict) -> dict:
        payload = self._prepare(payload)
        headers = {"Authorization": f"Bearer {self.api_key}",
                   "Content-Type": "application/json"}
        with httpx.Client(timeout=180) as client:
            r = client.post(f"{self.base_url}/chat/completions",
                            headers=headers, json=payload)
            r.raise_for_status()
            data = r.json()
        _note_usage(*_usage_from_openai(data.get("usage")))
        return data

    def _post(self, payload: dict) -> str:
        data = self._post_chat(payload)
        return (data.get("choices") or [{}])[0].get("message", {}).get("content", "") or ""

    def complete(self, system, user, max_tokens=2000, temperature=0.3):
        return self._post({
            "model": self.model, "max_tokens": max_tokens, "temperature": temperature,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": user}]})

    def chat(self, messages, system=None, max_tokens=2000, temperature=0.5):
        msgs = [{"role": "system", "content": system}] if system else []
        for m in messages:
            msgs.append({"role": m.get("role", "user"),
                         "content": _translate_blocks_to_openai(m.get("content", ""))})
        return self._post({"model": self.model, "max_tokens": max_tokens,
                           "temperature": temperature, "messages": msgs})


class PerplexityProvider(OpenAICompatToolsMixin, AIProvider):
    """
    Perplexity API via httpx (OpenAI-compatible chat completions).
    Endpoint: https://api.perplexity.ai/chat/completions
    """
    BASE_URL = "https://api.perplexity.ai"

    def __init__(self, cfg: ProviderConfig):
        if not cfg.api_key:
            raise RuntimeError("PERPLEXITY_API_KEY mancante")
        self.api_key = cfg.api_key
        self.model = cfg.model or settings.perplexity_model

    @property
    def name(self) -> str: return f"Perplexity ({self.model})"

    _STREAM_USAGE = False   # α.172.357 — Perplexity manda già l'uso nei pezzi

    def _http_target(self, payload: dict):
        return (f"{self.BASE_URL}/chat/completions",
                {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
                payload, 120)

    def _post_chat(self, payload: dict) -> dict:
        headers = {"Authorization": f"Bearer {self.api_key}",
                   "Content-Type": "application/json"}
        with httpx.Client(timeout=120) as client:
            r = client.post(f"{self.BASE_URL}/chat/completions",
                            headers=headers, json=payload)
            r.raise_for_status()
            data = r.json()
        _note_usage(*_usage_from_openai(data.get("usage")))   # α.172.335
        return data

    def _post(self, payload: dict) -> str:
        data = self._post_chat(payload)
        return data.get("choices", [{}])[0].get("message", {}).get("content", "") or ""

    def complete(self, system, user, max_tokens=2000, temperature=0.3):
        return self._post({
            "model": self.model, "max_tokens": max_tokens, "temperature": temperature,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": user}]})

    def chat(self, messages, system=None, max_tokens=2000, temperature=0.5):
        msgs = [{"role": "system", "content": system}] if system else []
        msgs.extend(messages)
        return self._post({"model": self.model, "max_tokens": max_tokens,
                           "temperature": temperature, "messages": msgs})


class DeepseekProvider(OpenAICompatToolsMixin, AIProvider):
    """
    DeepSeek API (OpenAI/Anthropic-compatible chat completions).
    Endpoint: https://api.deepseek.com/chat/completions
    Models (19 dic 2026): deepseek-flash (default, V4.1-Flash-1214, 1M ctx, 384K
    out, thinking default-on), deepseek-v4-pro (qualità). deepseek-v4-flash è un
    nome vecchio instradato su deepseek-flash; deepseek-chat/reasoner dismessi.
    NB: DeepSeek è TEXT-ONLY (supports_vision=False); per i PDF/vision usare Claude.
    v3.5.0-alpha.172.87 (Bundle G1); v4 update α.172.128.
    """
    BASE_URL = "https://api.deepseek.com"

    def __init__(self, cfg: ProviderConfig):
        if not cfg.api_key:
            raise RuntimeError("DEEPSEEK_API_KEY mancante")
        self.api_key = cfg.api_key
        self.model = cfg.model or "deepseek-flash"
        self.base_url = (cfg.base_url or self.BASE_URL).rstrip("/")

    @property
    def name(self) -> str: return f"DeepSeek ({self.model})"

    def _http_target(self, payload: dict):
        """α.172.357 — endpoint per lo streaming (vedi OpenAICompatToolsMixin)."""
        return (f"{self.base_url}/chat/completions",
                {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
                payload, 180)

    def _post_chat(self, payload: dict) -> dict:
        headers = {"Authorization": f"Bearer {self.api_key}",
                   "Content-Type": "application/json"}
        with httpx.Client(timeout=180) as client:
            r = client.post(f"{self.base_url}/chat/completions",
                            headers=headers, json=payload)
            r.raise_for_status()
            data = r.json()
        _note_usage(*_usage_from_openai(data.get("usage")))   # α.172.335
        return data

    def _post(self, payload: dict) -> str:
        data = self._post_chat(payload)
        return data.get("choices", [{}])[0].get("message", {}).get("content", "") or ""

    def complete(self, system, user, max_tokens=2000, temperature=0.3):
        return self._post({
            "model": self.model, "max_tokens": max_tokens, "temperature": temperature,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": user}]})

    def chat(self, messages, system=None, max_tokens=2000, temperature=0.5):
        msgs = [{"role": "system", "content": system}] if system else []
        # DeepSeek API è OpenAI-compatible: traduce vision blocks come OpenAI
        for m in messages:
            msgs.append({
                "role": m.get("role", "user"),
                "content": _translate_blocks_to_openai(m.get("content", "")),
            })
        return self._post({"model": self.model, "max_tokens": max_tokens,
                           "temperature": temperature, "messages": msgs})


class OllamaProvider(OpenAICompatToolsMixin, AIProvider):
    # modello locale: contesto e velocità limitati, i chiamanti possono
    # mandare lotti più piccoli (es. analisi posta)
    is_local = True

    def __init__(self, cfg: ProviderConfig):
        self.base_url = (cfg.base_url or settings.ollama_base_url).rstrip("/")
        self.model = cfg.model or settings.ollama_model
        self.num_ctx = int(settings.ollama_num_ctx or 16384)
        self.timeout = int(settings.ollama_timeout or 600)

    @property
    def name(self) -> str: return f"Ollama ({self.model})"

    def _options(self, max_tokens, temperature) -> dict:
        return {"num_predict": max_tokens, "temperature": temperature,
                "num_ctx": self.num_ctx}

    def _post_chat(self, payload: dict) -> dict:
        body = {
            "model": payload["model"],
            "messages": payload["messages"],
            "tools": payload.get("tools") or [],
            "stream": False,
            "options": self._options(payload.get("max_tokens", 4000),
                                     payload.get("temperature", 0.3)),
        }
        with httpx.Client(timeout=self.timeout) as client:
            r = client.post(f"{self.base_url}/api/chat", json=body)
            r.raise_for_status()
            data = r.json()
        _note_usage(data.get("prompt_eval_count"), data.get("eval_count"))   # α.172.335
        return {"choices": [{"message": data.get("message", {"content": ""})}]}

    def _stream_chat(self, payload: dict, on_text) -> Optional[dict]:
        """α.172.357 — /api/chat con stream: una riga JSON per pezzo; le
        chiamate a strumenti arrivano intere in una riga."""
        body = {
            "model": payload["model"],
            "messages": payload["messages"],
            "tools": payload.get("tools") or [],
            "stream": True,
            "options": self._options(payload.get("max_tokens", 4000),
                                     payload.get("temperature", 0.3)),
        }
        text: list[str] = []
        calls: list[dict] = []
        with httpx.Client(timeout=self.timeout) as client:
            with client.stream("POST", f"{self.base_url}/api/chat", json=body) as r:
                if r.status_code >= 400:
                    r.read()
                    r.raise_for_status()
                for line in r.iter_lines():
                    if not line.strip():
                        continue
                    try:
                        chunk = json.loads(line)
                    except ValueError:
                        continue
                    m = chunk.get("message") or {}
                    if m.get("content"):
                        text.append(m["content"])
                        on_text(m["content"])
                    calls.extend(m.get("tool_calls") or [])
                    if chunk.get("done"):
                        _note_usage(chunk.get("prompt_eval_count"), chunk.get("eval_count"))
        msg: dict = {"role": "assistant", "content": "".join(text)}
        if calls:
            msg["tool_calls"] = calls
        return msg

    def _call(self, payload):
        try:
            with httpx.Client(timeout=self.timeout) as client:
                r = client.post(f"{self.base_url}/api/chat", json=payload)
                r.raise_for_status()
                data = r.json()
                _note_usage(data.get("prompt_eval_count"), data.get("eval_count"))   # α.172.335
                return data.get("message", {}).get("content", "")
        except httpx.HTTPError as e:
            raise RuntimeError(f"Ollama non raggiungibile su {self.base_url}: {e}")

    def complete(self, system, user, max_tokens=2000, temperature=0.3, *, json_mode=False):
        payload = {
            "model": self.model, "stream": False,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": user}],
            "options": self._options(max_tokens, temperature)}
        if json_mode:
            payload["format"] = "json"   # Ollama vincola l'output a JSON valido
        return self._call(payload)

    def extract_json(self, system: str, user: str, max_tokens: int = 3000) -> Optional[dict]:
        """Come la versione base, ma con format=json di Ollama: i modelli
        piccoli altrimenti aggiungono testo o markdown attorno al JSON."""
        self.last_extract_diag = None
        try:
            response = self.complete(
                system + "\n\nIMPORTANTE: Rispondi SOLO con un oggetto JSON valido.",
                user, max_tokens=max_tokens, temperature=0.1, json_mode=True)
        except Exception as e:
            from app.services.ai_errors import friendly as _friendly
            logger.error(f"Ollama extract_json fallito: {type(e).__name__}: {e}")
            self.last_extract_diag = {"stage": "complete", "error": _friendly(e), "raw_preview": ""}
            return None
        parsed = safe_json_parse(response)
        if parsed is None:
            preview = (response or "")[:200].replace("\n", " ")
            self.last_extract_diag = {
                "stage": "parse",
                "error": "Risposta AI non in formato JSON valido (troncata?)",
                "raw_preview": preview,
            }
        return parsed

    def chat(self, messages, system=None, max_tokens=2000, temperature=0.5):
        msgs = [{"role": "system", "content": system}] if system else []
        msgs.extend(messages)
        return self._call({
            "model": self.model, "stream": False, "messages": msgs,
            "options": self._options(max_tokens, temperature)})


# ── Factory ───────────────────────────────────────────────────

PROVIDER_CLASSES = {
    "claude":     ClaudeProvider,
    "openai":     OpenAIProvider,
    "gemini":     GeminiProvider,
    "perplexity": PerplexityProvider,
    "deepseek":   DeepseekProvider,
    "ollama":     OllamaProvider,
}


def build_provider(cfg: ProviderConfig) -> AIProvider:
    """Costruisce un provider da una config esplicita. Solleva RuntimeError se invalida."""
    cls = PROVIDER_CLASSES.get(cfg.provider)
    if cls is None:
        raise RuntimeError(f"Provider sconosciuto: {cfg.provider}")
    return _meter_provider(cls(cfg), cfg.provider)   # α.172.335 — registro costi


def _global_config() -> Optional[ProviderConfig]:
    """Fallback dalla configurazione .env globale."""
    if settings.ai_provider == "disabled":
        return None
    p = settings.ai_provider
    if p == "claude":
        return ProviderConfig("claude", settings.anthropic_api_key, settings.anthropic_model)
    if p == "openai":
        return ProviderConfig("openai", settings.openai_api_key, settings.openai_model)
    if p == "gemini":
        return ProviderConfig("gemini", settings.google_api_key, settings.google_model)
    if p == "perplexity":
        return ProviderConfig("perplexity", settings.perplexity_api_key, settings.perplexity_model)
    if p == "ollama":
        return ProviderConfig("ollama", None, settings.ollama_model, settings.ollama_base_url)
    return None


BASE_URL_PERMISSION = "manage_roles"   # = rbac.is_admin, come il blocco su /settings/api/ai


def can_set_base_url(user) -> bool:
    """α.172.336 — solo l'amministratore sceglie l'indirizzo dei server AI
    (Ollama, endpoint alternativi): il server di Claqo li chiama dalla sua
    rete, quindi un utente qualsiasi potrebbe altrimenti puntarlo verso
    macchine interne."""
    if user is None:
        return False
    try:
        from app.services.rbac import has_permission
        return bool(has_permission(user, BASE_URL_PERMISSION))
    except Exception:
        return False


def row_base_url(row, user) -> Optional[str]:
    """Indirizzo salvato sulla riga, usato solo se il proprietario è admin;
    altrimenti None → indirizzo predefinito del fornitore / del .env."""
    url = getattr(row, "base_url", None) if row is not None else None
    return url if url and can_set_base_url(user) else None


def _user_config(user_id: int, db) -> Optional[ProviderConfig]:
    """Legge la config attiva per l'utente dal DB. Decifra la api_key."""
    from app.models.models import User, UserAISettings
    from app.services.crypto import decrypt_secret

    user = db.query(User).filter(User.id == user_id).first()
    if not user or not user.active_ai_provider:
        return None
    row = db.query(UserAISettings).filter(
        UserAISettings.user_id == user_id,
        UserAISettings.provider == user.active_ai_provider,
    ).first()
    if not row:
        return None
    api_key = decrypt_secret(row.api_key_encrypted) if row.api_key_encrypted else None
    return ProviderConfig(
        provider=row.provider,
        api_key=api_key,
        model=row.model,
        base_url=row_base_url(row, user),
    )


def _apply_content_lockdown(cfg: "ProviderConfig", user_id, db) -> "ProviderConfig":
    """Se il tenant ha cloud_ai bloccato e il provider non è locale, forza Ollama.
    Fail-closed. Estratto da get_provider_for_user per riuso nel parser."""
    if cfg.provider == "ollama":
        return cfg
    try:
        from app.services import egress_guard
        tenant = None
        if user_id and db is not None:
            from app.models.models import User, Tenant
            u = db.query(User).filter(User.id == user_id).first()
            if u is not None:
                tenant = db.query(Tenant).filter(
                    Tenant.id == getattr(u, "tenant_id", 1)).first()
        if not egress_guard.cloud_ai_allowed(tenant):
            logger.warning("Content Lockdown: provider cloud '%s' → forzo Ollama",
                           cfg.provider)
            return ProviderConfig(
                provider="ollama",
                model=(settings.ollama_model or "gemma4:latest"),
                base_url=(settings.ollama_base_url or "http://localhost:11434"),
            )
    except Exception as e:
        logger.error(f"egress_guard cloud_ai check fallito: {e}")
    return cfg


def pick_parse_provider(user_id, db, override_provider=None):
    """Sceglie il provider AI per il parsing capitolati. Ritorna
    (provider, tier, model_label) o None se nessuna config.

    Ordine di scelta del provider per utente:
      1. `override_provider` esplicito (arg, es. scelta UI per-richiesta);
      2. `User.parse_ai_provider` salvato (preferenza persistente);
      3. automatico = modello PIÙ FORTE configurato (rank_parse_models),
         ignorando l'active_ai_provider del copilot.
    Override/pref che non corrispondono a un provider configurato valido →
    si ricade su automatico (non si rompe mai il parsing).
    Rispetta il content-lockdown (può degradare a Ollama)."""
    from app.models.models import UserAISettings, User
    from app.services.crypto import decrypt_secret
    if not user_id or db is None:
        cfg = _global_config()
        if cfg is None:
            return None
        cfg = _apply_content_lockdown(cfg, user_id, db)
        try:
            prov = build_provider(cfg)
        except Exception as e:
            logger.error(f"pick_parse_provider build fallito (global path): {e}")
            return None
        return prov, parse_model_tier(cfg.provider, cfg.model), (cfg.model or "")
    rows = db.query(UserAISettings).filter(UserAISettings.user_id == user_id).all()

    # Risolve l'override effettivo: arg esplicito > pref salvata. "auto"/""/None = automatico.
    eff_override = override_provider
    if eff_override in (None, ""):
        u = db.query(User).filter(User.id == user_id).first()
        eff_override = getattr(u, "parse_ai_provider", None) if u else None
    if eff_override in ("auto", ""):
        eff_override = None

    chosen_row = None
    if eff_override:
        for r in rows:
            if (r.provider or "").lower() == eff_override.lower():
                # valido solo se ha credenziali (ollama escluso) o è ollama
                if r.provider == "ollama" or r.api_key_encrypted:
                    chosen_row = r
                break

    if chosen_row is None:
        ranked = rank_parse_models(rows)
        if ranked is None:
            cfg = _global_config()
            if cfg is None:
                return None
            cfg = _apply_content_lockdown(cfg, user_id, db)
            try:
                prov = build_provider(cfg)
            except Exception as e:
                logger.error(f"pick_parse_provider build fallito: {e}")
                return None
            return prov, parse_model_tier(cfg.provider, cfg.model), (cfg.model or "")
        chosen_row = ranked[0]

    api_key = decrypt_secret(chosen_row.api_key_encrypted) if chosen_row.api_key_encrypted else None
    from app.models.models import User as _U
    _owner = db.query(_U).filter(_U.id == user_id).first() if user_id else None
    cfg = ProviderConfig(provider=chosen_row.provider, api_key=api_key,
                         model=chosen_row.model, base_url=row_base_url(chosen_row, _owner))
    cfg = _apply_content_lockdown(cfg, user_id, db)
    try:
        prov = build_provider(cfg)
    except Exception as e:
        logger.error(f"pick_parse_provider build fallito: {e}")
        return None
    _bind_usage_user(prov, user_id, db)
    return prov, parse_model_tier(cfg.provider, cfg.model), (cfg.model or "")


def _bind_usage_user(prov, user_id, db):
    """α.172.335 — utente e azienda a cui attribuire i costi delle chiamate."""
    if prov is None:
        return prov
    prov._usage_user_id = user_id or None
    if user_id and db is not None:
        try:
            from app.models.models import User
            u = db.query(User).filter(User.id == user_id).first()
            prov._usage_tenant_id = getattr(u, "tenant_id", None) if u else None
        except Exception:
            pass
    return prov


def get_provider_for_user(user_id: Optional[int], db) -> Optional[AIProvider]:
    """
    Risolve il provider AI da usare per uno specifico utente.
    Ordine: config DB per-user → fallback config globale .env.
    Ritorna None se nessuna config valida.
    """
    cfg: Optional[ProviderConfig] = None
    if user_id and db is not None:
        try:
            cfg = _user_config(user_id, db)
        except Exception as e:
            logger.warning(f"Lettura config AI utente {user_id} fallita: {e}")
    if cfg is None:
        cfg = _global_config()
    if cfg is None:
        return None
    # v3.5.0-alpha.172.195 — Content Lockdown (ora delegato a _apply_content_lockdown).
    cfg = _apply_content_lockdown(cfg, user_id, db)
    try:
        return _bind_usage_user(build_provider(cfg), user_id, db)
    except Exception as e:
        logger.error(f"Init AI provider {cfg.provider} fallito: {e}")
        return None


# Legacy: funzione globale singleton per il codice che ancora la chiama.
# Da rimuovere quando tutti i call-site saranno migrati a get_provider_for_user.
_legacy_instance: Optional[AIProvider] = None


def get_provider() -> Optional[AIProvider]:
    global _legacy_instance
    if _legacy_instance is not None:
        return _legacy_instance
    cfg = _global_config()
    if cfg is None:
        return None
    try:
        _legacy_instance = build_provider(cfg)
        logger.info(f"AI provider globale: {_legacy_instance.name}")
        return _legacy_instance
    except Exception as e:
        logger.error(f"Init AI provider globale fallito: {e}")
        return None


def reset_provider():
    global _legacy_instance
    _legacy_instance = None


# ── Utility ───────────────────────────────────────────────────

def _strip_json_comments_and_trailing_commas(text: str) -> str:
    """
    Tollera tre abitudini comuni dei modelli (specie open-source <30B):
    - commenti `// ...` (JS-style) e `# ...` (Python-style) a fine riga
    - commenti `/* ... */` block
    - virgole finali prima di `}` o `]`
    Stato-aware sulle stringhe e sugli escape per non toccare URL, stringhe con `//`,
    o stringhe contenenti `#` (es. CSS color, hashtag, ancore URL).
    """
    out = []
    i = 0
    n = len(text)
    in_string = False
    escape = False
    while i < n:
        ch = text[i]
        if in_string:
            out.append(ch)
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            i += 1
            continue
        # Fuori dalle stringhe
        if ch == '"':
            in_string = True
            out.append(ch); i += 1; continue
        # Commento a fine riga (// stile JS o # stile Python)
        if ch == "#" or (ch == "/" and i + 1 < n and text[i + 1] == "/"):
            j = text.find("\n", i + 1)
            i = j if j != -1 else n
            continue
        # Commento a blocco
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            j = text.find("*/", i + 2)
            i = (j + 2) if j != -1 else n
            continue
        out.append(ch); i += 1
    cleaned = "".join(out)
    # Virgole finali prima di } o ]
    cleaned = re.sub(r",(\s*[}\]])", r"\1", cleaned)
    return cleaned


def safe_json_parse(text: str) -> Optional[dict]:
    if not text: return None
    text = re.sub(r"^```(?:json)?\s*", "", text.strip())
    text = re.sub(r"\s*```$", "", text.strip())
    # Primo tentativo: JSON puro
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    # Secondo tentativo: dopo aver rimosso commenti e trailing commas
    cleaned = _strip_json_comments_and_trailing_commas(text)
    if cleaned != text:
        try:
            return json.loads(cleaned)
        except json.JSONDecodeError:
            pass
    # Terzo tentativo: cerca il primo blocco {…} o […] dentro il testo
    m = re.search(r"(\{.*\}|\[.*\])", cleaned, re.DOTALL)
    if m:
        try:
            return json.loads(m.group(1))
        except json.JSONDecodeError:
            pass
    return None
