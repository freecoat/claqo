"""α.172.330 — Catalogo dei modelli AI letto dalle API dei fornitori.

Ogni fornitore (tranne Perplexity, che non ha un elenco pubblico) espone un
endpoint con i modelli disponibili. Lo leggiamo con la chiave di un utente,
una volta al giorno o a richiesta, e lo salviamo in `ai_model_catalog`:

- il menu delle Impostazioni AI mostra i modelli veri del fornitore, con i
  nuovi segnalati e i dismessi tolti;
- chi usa un modello che sparisce riceve un avviso con il sostituto proposto;
- chi usa un modello di una famiglia (es. "Sonnet") riceve un avviso quando ne
  esce uno più recente della stessa famiglia. Il cambio resta all'utente
  (AI propone, utente dispone): nessun modello salvato viene modificato.

Il catalogo registra anche i parametri che un modello ha rifiutato in
produzione (`quirks`), così il provider smette di inviarli.

Nessun contenuto di business esce: la chiamata porta solo la chiave API.
Si rispetta comunque il Content Lockdown dell'azienda dell'utente.
"""
from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional

import httpx

from app.models.models import AIModelCatalog, User, UserAISettings, now_utc

logger = logging.getLogger(__name__)

TIMEOUT = 20.0
NEW_BADGE_DAYS = 30
SUPPORTED = ("claude", "openai", "gemini", "deepseek", "ollama")

# Fetched model dict: model_id, display_name, released_at, max_input_tokens,
# max_output_tokens, capabilities.
Fetched = dict


# ── lettura dagli endpoint dei fornitori ─────────────────────────────

def _iso(s: Any) -> Optional[datetime]:
    if not s:
        return None
    try:
        if isinstance(s, (int, float)):
            return datetime.fromtimestamp(s, tz=timezone.utc).replace(tzinfo=None)
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).astimezone(timezone.utc).replace(tzinfo=None)
    except Exception:
        return None


def _get(client: httpx.Client, url: str, **kw) -> dict:
    r = client.get(url, **kw)
    r.raise_for_status()
    return r.json()


def fetch_claude(client: httpx.Client, api_key: str, base_url: Optional[str] = None) -> list[Fetched]:
    out, after = [], None
    headers = {"x-api-key": api_key, "anthropic-version": "2023-06-01"}
    for _ in range(20):
        params = {"limit": 1000, **({"after_id": after} if after else {})}
        data = _get(client, "https://api.anthropic.com/v1/models", headers=headers, params=params)
        for m in data.get("data") or []:
            out.append({"model_id": m.get("id"), "display_name": m.get("display_name"),
                        "released_at": _iso(m.get("created_at")),
                        "max_input_tokens": m.get("max_input_tokens"),
                        "max_output_tokens": m.get("max_tokens"),
                        "capabilities": m.get("capabilities")})
        if not data.get("has_more"):
            break
        after = data.get("last_id")
    return out


_OPENAI_KEEP = ("gpt-", "chatgpt-", "o1", "o3", "o4")
_OPENAI_SKIP = ("audio", "realtime", "tts", "transcribe", "search", "image", "embedding",
                "instruct", "moderation", "dall-e", "whisper", "codex", "computer-use")


def fetch_openai(client: httpx.Client, api_key: str, base_url: Optional[str] = None) -> list[Fetched]:
    data = _get(client, "https://api.openai.com/v1/models",
                headers={"Authorization": f"Bearer {api_key}"})
    out = []
    for m in data.get("data") or []:
        mid = (m.get("id") or "").lower()
        if not mid.startswith(_OPENAI_KEEP) or any(s in mid for s in _OPENAI_SKIP):
            continue
        out.append({"model_id": m.get("id"), "released_at": _iso(m.get("created"))})
    return out


def fetch_gemini(client: httpx.Client, api_key: str, base_url: Optional[str] = None) -> list[Fetched]:
    out, token = [], None
    for _ in range(20):
        params = {"pageSize": 1000, **({"pageToken": token} if token else {})}
        data = _get(client, "https://generativelanguage.googleapis.com/v1beta/models",
                    headers={"x-goog-api-key": api_key}, params=params)
        for m in data.get("models") or []:
            name = (m.get("name") or "").removeprefix("models/")
            if not name.startswith("gemini") or "generateContent" not in (m.get("supportedGenerationMethods") or []):
                continue
            if any(s in name for s in ("embedding", "tts", "image", "live", "audio")):
                continue
            out.append({"model_id": name, "display_name": m.get("displayName"),
                        "max_input_tokens": m.get("inputTokenLimit"),
                        "max_output_tokens": m.get("outputTokenLimit")})
        token = data.get("nextPageToken")
        if not token:
            break
    return out


def fetch_deepseek(client: httpx.Client, api_key: str, base_url: Optional[str] = None) -> list[Fetched]:
    data = _get(client, "https://api.deepseek.com/models",
                headers={"Authorization": f"Bearer {api_key}"})
    return [{"model_id": m.get("id")} for m in data.get("data") or [] if m.get("id")]


def fetch_ollama(client: httpx.Client, api_key: Optional[str], base_url: Optional[str] = None) -> list[Fetched]:
    from app.config import settings
    base = (base_url or settings.ollama_base_url or "http://localhost:11434").rstrip("/")
    # Ollama gira di norma su localhost o in rete interna: indirizzi privati
    # ammessi per natura (come già per la chat Ollama). Si limitano lo schema
    # e i reindirizzamenti; l'errore non torna al browser (vedi refresh()).
    from urllib.parse import urlparse
    u = urlparse(base)
    if u.scheme not in ("http", "https") or not u.hostname or u.username or u.password:
        raise ValueError("base_url Ollama non valido")
    data = _get(client, f"{base}/api/tags", follow_redirects=False)
    return [{"model_id": m.get("name"), "released_at": _iso(m.get("modified_at"))}
            for m in data.get("models") or [] if m.get("name")]


FETCHERS: dict[str, Callable[..., list[Fetched]]] = {
    "claude": fetch_claude, "openai": fetch_openai, "gemini": fetch_gemini,
    "deepseek": fetch_deepseek, "ollama": fetch_ollama,
}


# ── famiglie, snapshot datati, sostituti ─────────────────────────────

_DATED = re.compile(r"(-\d{4}-\d{2}-\d{2}|-\d{8}|-\d{2}-\d{4}|-\d{4})$")


def is_dated(model_id: str) -> bool:
    """Snapshot con data nel nome (es. claude-haiku-4-5-20251001): esistono
    accanto all'alias, nel menu tengono solo rumore."""
    return bool(_DATED.search(model_id or ""))


def family(model_id: str) -> frozenset:
    """Famiglia = parole del nome senza numeri: claude-sonnet-4-6 e
    claude-sonnet-5-5 → {claude, sonnet}; gpt-4o-mini → {gpt, mini}."""
    name = (model_id or "").lower().split(":")[0]
    return frozenset(t for t in re.split(r"[-_./]", name) if t and not any(c.isdigit() for c in t))


def _scope(provider: str, base_url: Optional[str]) -> str:
    if provider != "ollama":
        return ""
    from app.config import settings
    return (base_url or settings.ollama_base_url or "http://localhost:11434").rstrip("/")


def _order_key(r: AIModelCatalog):
    return r.released_at or r.first_seen_at or datetime.min


def suggest_replacement(db, provider: str, model_id: str, *, scope: str = "") -> Optional[str]:
    """Il modello attivo più recente della stessa famiglia, diverso da quello dato."""
    fam = family(model_id)
    if not fam:
        return None
    rows = (db.query(AIModelCatalog)
            .filter(AIModelCatalog.provider == provider, AIModelCatalog.scope == scope,
                    AIModelCatalog.retired_at.is_(None)).all())
    cands = [r for r in rows if r.model_id != model_id and not is_dated(r.model_id)
             and family(r.model_id) == fam]
    return max(cands, key=_order_key).model_id if cands else None


# ── aggiornamento ────────────────────────────────────────────────────

def refresh(db, provider: str, *, api_key: Optional[str], base_url: Optional[str] = None,
            fetch: Optional[Callable] = None, http: Optional[httpx.Client] = None,
            notify_users: bool = True) -> dict:
    """Legge l'elenco dal fornitore e aggiorna il catalogo. Un errore di rete
    o di chiave non tocca il catalogo (niente falsi "dismessi")."""
    if provider not in FETCHERS:
        return {"ok": False, "error": "unsupported"}
    fn = fetch or FETCHERS[provider]
    own = http is None
    client = http or httpx.Client(timeout=TIMEOUT, follow_redirects=False)
    try:
        fetched = [f for f in fn(client, api_key, base_url) if f.get("model_id")]
    except Exception as e:
        logger.warning(f"[ai-catalog] {provider}: lettura elenco fallita: {e}")
        return {"ok": False, "error": str(e)[:300]}
    finally:
        if own:
            client.close()
    if not fetched:
        # Un elenco vuoto è più probabilmente un errore che "tutto dismesso".
        return {"ok": False, "error": "empty"}

    scope = _scope(provider, base_url)
    now = now_utc()
    existing = {r.model_id: r for r in db.query(AIModelCatalog).filter(
        AIModelCatalog.provider == provider, AIModelCatalog.scope == scope).all()}
    # Le righe create solo per un quirk nascono dismesse: non contano come
    # elenco già letto (altrimenti la prima lettura vera notificherebbe tutto).
    initialized = any(r.retired_at is None for r in existing.values())
    seen, new_rows = set(), []
    for f in fetched:
        mid = f["model_id"]
        seen.add(mid)
        row = existing.get(mid)
        if row is None:
            row = AIModelCatalog(provider=provider, scope=scope, model_id=mid, first_seen_at=now)
            db.add(row)
            existing[mid] = row
            if initialized:
                new_rows.append(row)
        row.last_seen_at = now
        row.retired_at = None
        for k in ("display_name", "released_at", "max_input_tokens", "max_output_tokens", "capabilities"):
            if f.get(k) is not None:
                setattr(row, k, f[k])
    retired_rows = []
    for mid, row in existing.items():
        if mid not in seen and row.retired_at is None and initialized:
            row.retired_at = now
            retired_rows.append(row)
    db.flush()
    _invalidate_cache()
    if notify_users and (new_rows or retired_rows):
        try:
            _notify_changes(db, provider, scope, new_rows, retired_rows)
        except Exception as e:
            logger.warning(f"[ai-catalog] notifiche fallite: {e}")
    return {"ok": True, "count": len(seen),
            "new": [r.model_id for r in new_rows],
            "retired": [r.model_id for r in retired_rows]}


def _default_model(provider: str) -> Optional[str]:
    from app.services.ai_provider import PROVIDER_MODELS
    lst = PROVIDER_MODELS.get(provider) or []
    for m in lst:
        if "default" in (m.get("label") or "").lower():
            return m["id"]
    return lst[0]["id"] if lst else None


def _notify_changes(db, provider: str, scope: str, new_rows, retired_rows) -> None:
    from app.services.ai_provider import PROVIDER_LABELS
    from app.services.notifications import notify
    plabel = PROVIDER_LABELS.get(provider, provider)
    retired_ids = {r.model_id for r in retired_rows}
    q = db.query(UserAISettings).filter(UserAISettings.provider == provider)
    for s in q.all():
        user = db.query(User).filter(User.id == s.user_id).first()
        if provider == "ollama":
            from app.services.ai_provider import row_base_url
            if _scope("ollama", row_base_url(s, user)) != scope:
                continue
        if user is None or not getattr(user, "is_active", True):
            continue
        current = s.model or _default_model(provider)
        if not current:
            continue
        tid = getattr(user, "tenant_id", 1) or 1
        if current in retired_ids:
            repl = suggest_replacement(db, provider, current, scope=scope)
            notify(db, user_ids=[user.id], kind="ai_model_retired", severity="action_required",
                   title=f"{plabel}: il modello {current} non è più nell'elenco del fornitore",
                   body=(f"Proposta: passa a {repl} da Impostazioni → AI." if repl
                         else "Scegli un altro modello da Impostazioni → AI."),
                   link="/settings#ai", payload={"provider": provider, "model": current, "suggested": repl},
                   tenant_id=tid, commit=False)
            continue
        fam = family(current)
        cur_row = db.query(AIModelCatalog).filter(
            AIModelCatalog.provider == provider, AIModelCatalog.scope == scope,
            AIModelCatalog.model_id == current).first()
        cur_key = _order_key(cur_row) if cur_row else datetime.min
        newer = [r for r in new_rows if not is_dated(r.model_id) and family(r.model_id) == fam
                 and _order_key(r) > cur_key]
        if newer:
            best = max(newer, key=_order_key)
            name = best.display_name or best.model_id
            notify(db, user_ids=[user.id], kind="ai_model_new", severity="info",
                   title=f"{plabel}: disponibile {name}",
                   body=f"Stai usando {current}. Puoi passare al nuovo modello da Impostazioni → AI.",
                   link="/settings#ai", payload={"provider": provider, "model": best.model_id, "current": current},
                   tenant_id=tid, commit=False)


def _cloud_allowed_for(db, user_id: int) -> bool:
    try:
        from app.models.models import Tenant
        from app.services import egress_guard
        u = db.query(User).filter(User.id == user_id).first()
        tenant = db.query(Tenant).filter(Tenant.id == (getattr(u, "tenant_id", 1) or 1)).first() if u else None
        return egress_guard.cloud_ai_allowed(tenant)
    except Exception:
        return False


def refresh_all(db) -> dict:
    """Job giornaliero: per ogni fornitore usa la chiave di un utente (la più
    recentemente verificata) o quella del .env; per Ollama ogni server."""
    from app.config import settings
    from app.services.crypto import decrypt_secret
    results: dict[str, Any] = {}
    rows = db.query(UserAISettings).all()
    for provider in SUPPORTED:
        mine = [r for r in rows if r.provider == provider]
        if provider == "ollama":
            # α.172.336 — indirizzi scelti solo dagli admin (gli altri: default)
            from app.services.ai_provider import row_base_url
            owners = {u.id: u for u in db.query(User).filter(
                User.id.in_({r.user_id for r in mine} or {0})).all()}
            for base in sorted({_scope("ollama", row_base_url(r, owners.get(r.user_id)))
                                for r in mine}):
                results[f"ollama@{base}"] = refresh(db, "ollama", api_key=None, base_url=base)
            continue
        mine.sort(key=lambda r: (r.verified_at is not None, r.verified_at or datetime.min), reverse=True)
        key = None
        for r in mine:
            if not r.api_key_encrypted or not _cloud_allowed_for(db, r.user_id):
                continue
            try:
                key = decrypt_secret(r.api_key_encrypted)
            except Exception:
                key = None
            if key:
                break
        if not key:
            key = {"claude": settings.anthropic_api_key, "openai": settings.openai_api_key,
                   "gemini": settings.google_api_key}.get(provider)
        if key:
            results[provider] = refresh(db, provider, api_key=key)
    db.commit()
    return results


# ── lettura per il menu ──────────────────────────────────────────────

def catalog_rows(db, provider: str, scope: str = "") -> list[AIModelCatalog]:
    return db.query(AIModelCatalog).filter(
        AIModelCatalog.provider == provider, AIModelCatalog.scope == scope).all()


def models_for(db, provider: str, *, base_url: Optional[str] = None,
               keep: Optional[str] = None) -> dict:
    """Modelli da mostrare nel menu. Senza catalogo → elenco fisso del codice.
    Con catalogo: prima i modelli dell'elenco fisso ancora attivi (con le loro
    etichette), poi gli altri del fornitore dal più recente; i dismessi
    spariscono, salvo `keep` (il modello salvato) che resta marcato."""
    from app.services.ai_provider import PROVIDER_MODELS
    static = PROVIDER_MODELS.get(provider) or []
    labels = {m["id"]: m["label"] for m in static}
    scope = _scope(provider, base_url)
    rows = catalog_rows(db, provider, scope)
    if not any(r.retired_at is None for r in rows):
        out = [dict(m, is_new=False, retired=False) for m in static]
        if keep and keep not in labels:
            out.append({"id": keep, "label": keep, "is_new": False, "retired": False})
        return {"models": out, "catalog": False, "refreshed_at": None}

    active = {r.model_id: r for r in rows if r.retired_at is None}
    oldest = min(r.first_seen_at for r in active.values())
    cutoff = now_utc() - timedelta(days=NEW_BADGE_DAYS)

    def entry(r: AIModelCatalog) -> dict:
        is_new = r.first_seen_at > oldest + timedelta(days=1) and r.first_seen_at >= cutoff
        return {"id": r.model_id, "label": labels.get(r.model_id) or r.display_name or r.model_id,
                "is_new": is_new, "retired": False}

    def alias_row(mid: str) -> Optional[AIModelCatalog]:
        """Alcuni fornitori elencano solo lo snapshot datato: claude-haiku-4-5
        compare come claude-haiku-4-5-20251001. L'alias è lo stesso modello."""
        if mid in active:
            return active[mid]
        snaps = [r for k, r in active.items() if k.startswith(mid + "-") and is_dated(k)
                 and len(k) - len(mid) <= 11]
        return max(snaps, key=_order_key) if snaps else None

    out, used = [], set()
    for m in [*static, *([{"id": keep}] if keep and keep not in labels else [])]:
        r = alias_row(m["id"])
        if r is not None:
            e = entry(r)
            e["id"], e["label"] = m["id"], labels.get(m["id"]) or e["label"]
            out.append(e)
            used.update({m["id"], r.model_id})
    rest = [r for r in active.values() if r.model_id not in used
            and (not is_dated(r.model_id) or r.model_id == keep)]
    for r in sorted(rest, key=_order_key, reverse=True):
        out.append(entry(r))
        used.add(r.model_id)
    if keep and keep not in used:
        out.append({"id": keep, "label": labels.get(keep, keep), "is_new": False, "retired": True,
                    "suggested": suggest_replacement(db, provider, keep, scope=scope)})
    return {"models": out, "catalog": True,
            "refreshed_at": max(r.last_seen_at for r in rows).isoformat()}


# ── informazioni per il provider a runtime (cache in memoria) ─────────

_CACHE: dict[tuple[str, str], dict] = {}
_CACHE_AT = 0.0
_CACHE_TTL = 600.0
_LEARNED: dict[tuple[str, str], dict] = {}   # quirk scoperti in questo processo


def _invalidate_cache() -> None:
    global _CACHE_AT
    _CACHE_AT = 0.0


def _load_cache() -> None:
    global _CACHE, _CACHE_AT
    try:
        from app.database import SessionLocal
        db = SessionLocal()
        try:
            rows = db.query(AIModelCatalog).filter(AIModelCatalog.scope == "").all()
            _CACHE = {(r.provider, r.model_id): {"capabilities": r.capabilities or {},
                                                 "quirks": r.quirks or {}} for r in rows}
        finally:
            db.close()
    except Exception as e:
        logger.debug(f"[ai-catalog] cache non caricata: {e}")
    _CACHE_AT = time.time()


def model_info(provider: str, model_id: Optional[str]) -> dict:
    """{capabilities, quirks} noti per il modello (vuoto se sconosciuto)."""
    if not model_id:
        return {"capabilities": {}, "quirks": {}}
    if time.time() - _CACHE_AT > _CACHE_TTL:
        _load_cache()
    info = _CACHE.get((provider, model_id)) or {"capabilities": {}, "quirks": {}}
    learned = _LEARNED.get((provider, model_id))
    if learned:
        info = {"capabilities": info["capabilities"], "quirks": {**info["quirks"], **learned}}
    return info


def has_quirk(provider: str, model_id: Optional[str], key: str) -> bool:
    return bool(model_info(provider, model_id)["quirks"].get(key))


def record_quirk(provider: str, model_id: Optional[str], key: str, value: Any = True) -> None:
    """Il fornitore ha rifiutato un parametro: da ora non lo inviamo più per
    quel modello (subito in memoria, e nel catalogo per i prossimi avvii)."""
    if not model_id:
        return
    _LEARNED.setdefault((provider, model_id), {})[key] = value
    logger.warning(f"[ai-catalog] {provider}/{model_id}: imparato {key}={value}")
    try:
        from app.database import SessionLocal
        db = SessionLocal()
        try:
            row = db.query(AIModelCatalog).filter(
                AIModelCatalog.provider == provider, AIModelCatalog.scope == "",
                AIModelCatalog.model_id == model_id).first()
            if row is None:
                # nasce dismessa: la rende attiva solo una lettura dell'elenco
                row = AIModelCatalog(provider=provider, scope="", model_id=model_id,
                                     retired_at=now_utc())
                db.add(row)
            row.quirks = {**(row.quirks or {}), key: value}
            db.commit()
        finally:
            db.close()
    except Exception as e:
        logger.debug(f"[ai-catalog] quirk non salvato: {e}")
