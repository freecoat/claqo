"""Bozza di preventivo da capitolato o email (α.172.346).

L'assistente estrae dal capitolato (allegato, email letta con
`read_mail_thread`, testo incollato) le lavorazioni e le consegne richieste,
poi chiama `match_quote_needs` UNA volta con tutto l'elenco:
- per ogni richiesta, le voci di listino candidate (punteggio per parole,
  con sinonimi del settore), stato match / ambiguo / nessuno;
- se è noto il cliente: i prezzi già usati per quelle voci nei suoi
  preventivi precedenti e gli ultimi preventivi come riferimento.
Con la bozza approvata dall'utente l'assistente usa `propose_quote` (righe
con price_item_id); le richieste senza voce diventano righe libere o voci
nuove (`propose_new_item_and_line`).
"""
from __future__ import annotations

from typing import Optional

from sqlalchemy.orm import Session, joinedload

from app.context import current_tenant_id
from app.models.models import Client, PriceItem, Project, Quote, QuoteLine
from app.services.ai_capability_registry import ai_capability
from app.services.ai_lookup import _flags, _norm, _rank, _tokens

MAX_NEEDS = 60
_STOP = {"di", "del", "della", "dei", "delle", "per", "con", "il", "lo", "la", "le", "gli", "un", "una",
         "the", "of", "and", "for", "with", "to", "in", "da", "su", "ed", "al", "alla", "nr", "n.", "x"}
# sinonimi del settore: parola della richiesta → forme che possono stare nel listino
_SYN = {
    "grading": ["color", "colour", "grading"], "colour": ["color"], "correction": ["color", "correction"],
    "conforming": ["conform"], "online": ["conform", "online"],
    "mix": ["mix", "missaggio", "mixaggio"], "missaggio": ["mix"], "mixaggio": ["mix"],
    "sottotitoli": ["subtitl", "sottotitol"], "subtitles": ["subtitl", "sottotitol"],
    "subtitle": ["subtitl", "sottotitol"], "titoli": ["titl", "credit"], "titles": ["titl", "credit"],
    "credits": ["credit", "titl"], "cartelli": ["cartell", "titl"],
    "qc": ["qc", "quality"], "controllo": ["qc", "quality"],
    "archivio": ["archiv", "lto"], "archive": ["archiv", "lto"], "backup": ["backup", "lto"],
    "hdr": ["hdr", "dolby vision"], "dolby": ["dolby"], "vision": ["vision"],
    "atmos": ["atmos"], "doppiaggio": ["dubb", "doppiagg"], "dubbing": ["dubb", "doppiagg"],
    "trailer": ["trailer"], "teaser": ["teaser", "trailer"], "versione": ["version"],
    "textless": ["textless"], "m&e": ["m&e", "music effects"], "stems": ["stem"],
    "audiodescrizione": ["audiodescri", "audio description"], "sdh": ["sdh", "subtitl"],
}


def _need_tokens(text: str) -> list:
    return [t for t in _tokens(text) if t not in _STOP]


def _score(toks: list, hay: str) -> float:
    if not toks:
        return 0.0
    hit = 0
    for t in toks:
        alts = [t] + _SYN.get(t, [])
        if any(a in hay for a in alts):
            hit += 1
    return hit / len(toks)


def _item_hay(r: PriceItem) -> tuple:
    name = _norm(r.name)
    rest = _norm(" ".join([r.description or "", " ".join(r.keywords or []),
                           r.category.name if r.category else ""]))
    return name, name + " " + rest


def _find_client(db: Session, data: dict) -> Optional[Client]:
    tid = current_tenant_id()
    if data.get("project_id") or data.get("project"):
        q = db.query(Project).filter(Project.tenant_id == tid)
        p = (q.filter(Project.id == int(data["project_id"])).first() if data.get("project_id") else None)
        if p is None and data.get("project"):
            found, _ = _rank(q.all(), data["project"], lambda p: f"{p.code} {p.title}")
            p = found[0] if len(found) == 1 else None
        if p is not None and p.client_id:
            return db.get(Client, p.client_id)
    if data.get("client_id"):
        c = db.query(Client).filter(Client.tenant_id == tid, Client.id == int(data["client_id"])).first()
        return c
    if data.get("client"):
        found, _ = _rank(db.query(Client).filter(Client.tenant_id == tid).all(), data["client"],
                         lambda c: c.name)
        return found[0] if len(found) == 1 else None
    return None


@ai_capability("match_quote_needs", category="readonly")
def match_quote_needs(db: Session, data: dict, *, user=None) -> dict:
    """Abbina al listino tutte le richieste di un capitolato in una chiamata."""
    needs = [n if isinstance(n, dict) else {"text": str(n)} for n in (data.get("needs") or [])]
    needs = [n for n in needs if str(n.get("text") or "").strip()]
    if not needs:
        raise ValueError("Passa needs: l'elenco delle lavorazioni/consegne richieste (text, quantity, unit)")
    if len(needs) > MAX_NEEDS:
        raise ValueError(f"Troppe richieste in una volta (max {MAX_NEEDS}): raggruppale")
    _, show_prices = _flags(user)
    tid = current_tenant_id()
    items = (db.query(PriceItem).options(joinedload(PriceItem.category), joinedload(PriceItem.department))
             .filter(PriceItem.tenant_id == tid, PriceItem.is_active == True).all())  # noqa: E712
    hays = [(r, *_item_hay(r)) for r in items]

    client = _find_client(db, data)
    last_price: dict = {}
    recent = []
    if client is not None:
        quotes = (db.query(Quote).filter(Quote.tenant_id == tid, Quote.client_id == client.id)
                  .order_by(Quote.issue_date.desc(), Quote.id.desc()).limit(10).all())
        for q in quotes:
            for ln in db.query(QuoteLine).filter(QuoteLine.quote_id == q.id).all():
                if ln.price_item_id and ln.price_item_id not in last_price:
                    last_price[ln.price_item_id] = {"quote": q.number, "date": str(q.issue_date),
                                                    "unit_price": ln.unit_price if show_prices else None,
                                                    "quantity": ln.quantity, "unit": ln.unit}
        recent = [{"quote_id": q.id, "number": q.number, "title": q.title, "date": str(q.issue_date),
                   "status": getattr(q.status, "value", q.status)} for q in quotes[:5]]

    rows = []
    for i, n in enumerate(needs):
        toks = _need_tokens(n["text"])
        scored = []
        for r, name, hay in hays:
            s = _score(toks, hay)
            if s <= 0:
                continue
            s += 0.15 * _score(toks, name)          # premio se le parole sono nel nome
            scored.append((s, r))
        scored.sort(key=lambda x: (-x[0], x[1].id))
        top = scored[:3]
        best = top[0][0] if top else 0.0
        if not top or best < 0.5:
            status = "none"
        elif len(top) > 1 and top[1][0] >= best - 0.05:
            status = "ambiguous"
        else:
            status = "match"
        rows.append({
            "index": i, "text": n["text"], "quantity": n.get("quantity"), "unit": n.get("unit"),
            "note": n.get("note"), "status": status,
            "candidates": [{
                "price_item_id": r.id, "name": r.name, "unit": r.unit,
                "category": r.category.name if r.category else None,
                "department": r.department.name if r.department else None,
                "deliverable": bool(r.is_deliverable),
                "price_list": (r.price_list if show_prices else None),
                "score": round(min(s, 1.0), 2),
                "last_used_for_client": last_price.get(r.id),
            } for s, r in top],
        })
    out = {
        "client": ({"client_id": client.id, "name": client.name} if client else None),
        "summary": {k: sum(1 for r in rows if r["status"] == k) for k in ("match", "ambiguous", "none")},
        "needs": rows,
        "how_to_present": (
            "Presenta la bozza come elenco: per ogni richiesta la voce scelta, quantità, unità, prezzo "
            "(usa il prezzo già fatto a questo cliente se c'è, altrimenti il listino). Separa: abbinate, da "
            "scegliere (ambigue: proponi la più probabile e chiedi), senza voce a listino (proponi riga "
            "libera con prezzo da confermare o una voce nuova). Segnala quantità mancanti o assunte e i "
            "requisiti del capitolato che non sono lavorazioni (formati, scadenze). Chiedi l'ok; solo "
            "dopo usa propose_quote con le righe (price_item_id) sul progetto giusto (crealo con "
            "propose_project se manca)."),
    }
    if client is not None:
        out["recent_client_quotes"] = recent
    if not show_prices:
        out["note"] = "Prezzi nascosti: l'utente non ha il permesso di vederli."
    return out
