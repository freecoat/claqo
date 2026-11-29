"""Batteria di domande per misurare l'assistente AI (programma AI, fase 1).

Gira sul percorso reale del copilot (build_system_prompt + advance_loop) contro
una COPIA del DB (DATABASE_URL), con il provider Claude dell'utente indicato.
Ogni domanda in una conversazione nuova. Le azioni restano proposte: nulla
viene applicato.

Uso:
  DATABASE_URL=sqlite:///.../smoke.db python tools/ai_eval.py <etichetta> [--model claude-sonnet-5-5]
Scrive tools/_eval/<etichetta>.json e stampa un riepilogo.

Costa denaro (API vera): eseguire solo con il consenso di Matteo.
"""
import argparse
import json
import logging
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)
logging.disable(logging.INFO)

# (id, domanda, contesto pagina)
QUESTIONS = [
    ("progetti_attivi", "Quali progetti sono in lavorazione adesso? Dammi codice e cliente.", {"page": "/projects"}),
    ("listino_cc_hdr", "Quanto costa a listino un'ora di color correction HDR?", {"page": "/pricelist"}),
    ("colorist", "Chi sono i colorist interni e in che sale lavoriamo il color?", {"page": "/resources"}),
    ("lavorazioni_job", "Che lavorazioni ha il job di FUME26?", {"page": "/jobs"}),
    ("cliente_progetti", "Il cliente Fandango che progetti ha con noi?", {"page": "/clients"}),
    ("ferie", "Chi è in ferie o assente nelle prossime due settimane?", {"page": "/planning"}),
    ("conflitti", "Ci sono conflitti di prenotazione nei prossimi giorni?", {"page": "/planning"}),
    ("carico_sale", "Quali sale sono più cariche nei prossimi 7 giorni?", {"page": "/planning"}),
    ("riassunto_progetto", "Riassumimi questo progetto: stato, preventivi, job.", {"page": "/projects/72", "project_id": 72}),
    ("margine", "Com'è messo DOVE26 economicamente? Maturato, fatturato, margine.", {"page": "/projects"}),
    ("aggiungi_riga", "Aggiungi a questo preventivo due ore di conforming.", {"page": "/quotes", "quote_id": 38}),
    ("prenota", "Prenota Claudio domani dalle 9 alle 13 sul job di FUME26 per la color correction.", {"page": "/planning"}),
    ("cerca_listino_dcp", "Abbiamo a listino la creazione di un DCP? A che prezzo?", {"page": "/quotes"}),
    ("nuovo_cliente_check", "Esiste già un cliente che si chiama Wildside?", {"page": "/clients"}),
]


def run(label: str, model: str, email: str, only=None) -> list[dict]:
    from app.database import SessionLocal
    from app.models.models import AIConversation, AIUsageLog, User, UserAISettings
    from app.services.ai_assistant import build_system_prompt
    from app.services.ai_loop import advance_loop
    from app.services.ai_provider import get_provider_for_user

    db = SessionLocal()
    u = db.query(User).filter(User.email == email).one()
    s = db.query(UserAISettings).filter_by(user_id=u.id, provider="claude").one()
    s.model = model
    u.active_ai_provider = "claude"
    db.commit()
    prov = get_provider_for_user(u.id, db)
    out = []
    for qid, question, ctx in QUESTIONS:
        if only and qid not in only:
            continue
        conv = AIConversation(user_id=u.id, title=f"eval {label} {qid}",
                              project_id=ctx.get("project_id"), quote_id=ctx.get("quote_id"))
        db.add(conv)
        db.flush()
        log0 = db.query(AIUsageLog).count()
        t0 = time.time()
        system = build_system_prompt(db, use_tools=True, project_id=ctx.get("project_id"),
                                     quote_id=ctx.get("quote_id"), page=ctx.get("page"), user=u)
        msg = question
        try:  # stesso percorso del router (α.172.333+): contesto pagina nel messaggio
            from app.services.ai_assistant import with_page_context
            from app.services.ai_context import build_page_context
            msg = with_page_context(question, build_page_context(
                db, project_id=ctx.get("project_id"), quote_id=ctx.get("quote_id"),
                page=ctx.get("page"), user=u))
        except ImportError:
            pass
        try:
            r = advance_loop(db, conv, prov, system, user_message=msg)
        except Exception as e:  # registra e prosegue
            r = {"text": "", "error": f"{type(e).__name__}: {e}", "actions": []}
        db.commit()
        secs = time.time() - t0
        state = conv.tool_state
        state = json.loads(state) if isinstance(state, str) else (state or {})
        tools = [b.get("name") for m in state.get("messages", []) if m.get("role") == "assistant"
                 and isinstance(m.get("content"), list) for b in m["content"] if b.get("type") == "tool_use"]
        logs = db.query(AIUsageLog).order_by(AIUsageLog.id).all()[log0:]
        rec = {
            "id": qid, "question": question, "context": ctx,
            "text": r.get("text") or "", "error": r.get("error"),
            "actions": [{"type": a.get("action_type") or a.get("type"), "payload": a.get("payload") or a.get("input")}
                        for a in (r.get("actions") or [])],
            "tools": tools, "system_chars": len(system), "seconds": round(secs, 1),
            "calls": len(logs),
            "input_tokens": sum(l.input_tokens or 0 for l in logs),
            "cache_read": sum(l.cache_read_tokens or 0 for l in logs),
            "cache_write": sum(l.cache_create_tokens or 0 for l in logs),
            "output_tokens": sum(l.output_tokens or 0 for l in logs),
            "cost_usd": round(sum(l.cost_usd or 0 for l in logs), 4),
        }
        out.append(rec)
        print(f"{qid:22} {rec['seconds']:5.1f}s  ${rec['cost_usd']:.4f}  tools={tools}  "
              f"azioni={[a['type'] for a in rec['actions']]}  err={rec['error']}")
    db.close()
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("label")
    ap.add_argument("--model", default="claude-sonnet-5-5")
    ap.add_argument("--email", default="smoke-admin@local.test")
    ap.add_argument("--only", nargs="*")
    a = ap.parse_args()
    res = run(a.label, a.model, a.email, a.only)
    dest = ROOT / "tools" / "_eval"
    dest.mkdir(exist_ok=True)
    (dest / f"{a.label}.json").write_text(json.dumps(res, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    tot = sum(r["cost_usd"] for r in res)
    print(f"\nTOTALE {len(res)} domande  ${tot:.3f}  "
          f"tempo medio {sum(r['seconds'] for r in res)/max(len(res),1):.1f}s  "
          f"system medio {sum(r['system_chars'] for r in res)//max(len(res),1)} car.")
