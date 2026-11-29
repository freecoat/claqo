"""α.172.335 — Errori dei fornitori AI tradotti in messaggi chiari per l'utente.

Prima ogni funzione mostrava il testo grezzo dell'eccezione ("Error code: 529 -
{'type': 'error', ...}"). `friendly(e)` riconosce i casi comuni per tutti i
fornitori (Claude, OpenAI, Gemini, DeepSeek, Perplexity, Ollama) dal codice HTTP
o dal testo, e restituisce una frase in italiano con cosa fare.
"""
from __future__ import annotations

from typing import Optional

_MESSAGES = {
    "auth": "La chiave API del fornitore AI non è valida o è stata revocata. Controllala in Impostazioni → AI.",
    "credit": "Il credito del fornitore AI è esaurito. Ricarica il conto del fornitore o scegli un altro provider in Impostazioni → AI.",
    "rate": "Troppe richieste al fornitore AI in poco tempo. Riprova tra un minuto.",
    "overloaded": "Il fornitore AI è momentaneamente sovraccarico. Riprova tra qualche minuto o scegli un altro modello.",
    "timeout": "Il fornitore AI non ha risposto in tempo. Riprova; per documenti molto lunghi prova a dividerli.",
    "too_long": "Il testo o il documento è troppo lungo per il modello scelto. Riducilo o scegli un modello con più contesto.",
    "model": "Il modello AI scelto non esiste più o non è disponibile per la tua chiave. Scegline un altro in Impostazioni → AI.",
    "network": "Il fornitore AI non è raggiungibile (rete o server). Controlla la connessione e riprova.",
    "lockdown": "L'uso dell'AI in cloud è bloccato per la tua azienda (Content Lockdown).",
    "refusal": "Il modello ha rifiutato la richiesta per i suoi filtri di sicurezza. Riformula o prova un altro modello.",
    "not_configured": "AI non configurata. Vai in Impostazioni → AI per scegliere e attivare un provider.",
}


def classify(e: BaseException) -> Optional[str]:
    name = type(e).__name__.lower()
    msg = str(e).lower()
    status = getattr(e, "status_code", None) or getattr(getattr(e, "response", None), "status_code", None)
    if "egresslocked" in name or "lockdown" in msg:
        return "lockdown"
    if "credit balance" in msg or "insufficient_quota" in msg or "insufficient balance" in msg or status == 402:
        return "credit"
    if status in (401, 403) or "authentication" in name or "invalid x-api-key" in msg \
            or "invalid api key" in msg or "incorrect api key" in msg or "permissiondenied" in name:
        return "auth"
    if status == 429 or "ratelimit" in name or "rate limit" in msg or "rate_limit" in msg:
        return "rate"
    if status in (529, 503) or "overloaded" in msg:
        return "overloaded"
    if "timeout" in name or "timed out" in msg or "timeout" in msg or status in (504, 524):
        return "timeout"
    if "prompt is too long" in msg or "context length" in msg or "context_length" in msg \
            or "maximum context" in msg or "too many tokens" in msg:
        return "too_long"
    if status == 404 or "model_not_found" in msg or ("model" in msg and "not found" in msg):
        return "model"
    if "connect" in name or "connection" in msg or "non raggiungibile" in msg or "name resolution" in msg:
        return "network"
    if "refusal" in msg:
        return "refusal"
    return None


def friendly(e: BaseException, fallback: str = "Errore del fornitore AI") -> str:
    """Messaggio per l'utente. Se il caso non è riconosciuto: fallback + dettaglio breve."""
    kind = classify(e)
    if kind:
        return _MESSAGES[kind]
    detail = str(e).strip().replace("\n", " ")
    return f"{fallback}: {detail[:200]}" if detail else fallback
