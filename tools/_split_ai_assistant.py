"""Divide app/services/ai_assistant.py in moduli per area (α.172.337).

Spostamento meccanico: ogni blocco di righe va in app/services/ai_caps/<nome>.py
con le stesse importazioni del file originale; ai_assistant.py re-importa nello
stesso punto tutti i nomi del blocco (stesso ordine di registrazione delle
capability, stessi nomi importabili). Uso: python tools/_split_ai_assistant.py [--write]
"""
import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "app" / "services" / "ai_assistant.py"
PKG = ROOT / "app" / "services" / "ai_caps"

# (modulo, prima riga, ultima riga, descrizione) — righe 1-based del file attuale
CHUNKS = [
    ("commercial", 180, 803, "listino, clienti, progetti, preventivi e righe"),
    ("documents", 804, 1088, "ricerca web, specifiche di consegna, riepilogo QC"),
    ("settings_resources", 1089, 1244, "impostazioni (registro) e risorse"),
    ("planning", 1245, 1776, "booking: crea, sposta, ridimensiona, dividi, elimina"),
    ("planning_analysis", 1777, 2217, "conflitti, slot liberi, ricorrenze"),
    ("planning_bulk", 2218, 3147, "booking ricorrenti e operazioni in blocco"),
    ("finance", 3148, 3366, "finanza progetto, preventivo da capitolato"),
    ("assets", 3367, 3516, "magazzino fisico e movimenti"),
    ("suppliers", 3517, 3673, "fornitori e fatture passive (lettura), invio fattura"),
    ("filesystem", 3674, 3827, "libreria file"),
    ("billing", 3828, 4094, "fornitori, fatture passive, fatturazione, phantom"),
    ("hr_jobs", 4095, 4354, "HR, righe preventivo, consegne del job"),
    ("kdm", 4355, 4452, "server cinema e KDM, allineamento tipi azione"),
    ("crm", 4453, 4573, "acquisizioni, contatti, calendario"),
]


def main(write: bool) -> int:
    text = SRC.read_text(encoding="utf-8")
    lines = text.splitlines(keepends=True)
    tree = ast.parse(text)

    def start(n):
        return min([n.lineno] + [d.lineno for d in getattr(n, "decorator_list", [])])

    header_imports = [n for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom)) and n.lineno < 80]
    header = "".join("".join(lines[start(n) - 1:n.end_lineno]) for n in header_imports)
    header = header.replace("from __future__ import annotations\n", "")

    def defined(nodes):
        out = set()
        for n in nodes:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                out.add(n.name)
            elif isinstance(n, (ast.Assign, ast.AnnAssign)):
                for t in (n.targets if isinstance(n, ast.Assign) else [n.target]):
                    for x in ast.walk(t):
                        if isinstance(x, ast.Name):
                            out.add(x.id)
        return out

    def used(nodes):
        return {x.id for n in nodes for x in ast.walk(n) if isinstance(x, ast.Name)}

    chunk_nodes, owner = {}, {}
    for name, a, b, _ in CHUNKS:
        nodes = [n for n in tree.body if a <= start(n) <= b]
        for n in nodes:
            if n.end_lineno > b:
                print(f"ERRORE: nodo riga {start(n)} esce dal blocco {name}"); return 1
            if any(isinstance(x, ast.Global) for x in ast.walk(n)):
                print(f"ATTENZIONE: global in {name} riga {start(n)}")
        chunk_nodes[name] = nodes
        for d in defined(nodes):
            owner[d] = name
    kept = [n for n in tree.body if not any(a <= start(n) <= b for _, a, b, _ in CHUNKS)]
    kept_defs = defined(kept) - {x for n in header_imports for x in defined([n])}
    header_names = set()
    for n in header_imports:
        for al in n.names:
            header_names.add((al.asname or al.name).split(".")[0])

    order = [c[0] for c in CHUNKS]
    problems = 0
    deps = {}
    for name, a, b, desc in CHUNKS:
        u = used(chunk_nodes[name])
        need = sorted(d for d in u if owner.get(d) and owner[d] != name)
        from_kept = sorted(d for d in u & kept_defs if d not in header_names and d not in owner and d != "logger")
        if from_kept:
            print(f"  {name}: usa nomi rimasti in ai_assistant: {from_kept}"); problems += 1
        deps[name] = {}
        for d in need:
            deps[name].setdefault(owner[d], []).append(d)
    for name in order:
        for other in deps[name]:
            if name in deps.get(other, {}):
                print(f"  CICLO {name} <-> {other}"); problems += 1
            if order.index(other) > order.index(name):
                print(f"  {name} usa {other} (definito dopo): {deps[name][other]}")
    for name, a, b, desc in CHUNKS:
        print(f"{name:20} righe {a}-{b} ({b - a + 1}) nomi={len(defined(chunk_nodes[name]))} "
              f"dipende da={ {k: len(v) for k, v in deps[name].items()} }")
    if problems or not write:
        return problems

    PKG.mkdir(exist_ok=True)
    (PKG / "__init__.py").write_text(
        '"""Capability dell\'assistente AI divise per area (α.172.337).\n\n'
        "Si importano tramite `app.services.ai_assistant`, che le registra nello\n"
        'stesso ordine di prima e ne ri-esporta tutti i nomi."""\n', encoding="utf-8")
    for name, a, b, desc in CHUNKS:
        imports = "".join(
            f"from app.services.ai_caps.{other} import {', '.join(sorted(ns))}  # noqa: E402\n"
            for other, ns in deps[name].items())
        body = "".join(lines[a - 1:b]).rstrip() + "\n"
        content = (f'"""Capability AI — {desc}.\n\nEstratto da ai_assistant.py (α.172.337), '
                   'nessun cambio di comportamento."""\n'
                   "from __future__ import annotations\n" + header +
                   'logger = logging.getLogger("app.services.ai_assistant")\n' +
                   imports + "\n\n" + body)
        (PKG / f"{name}.py").write_text(content, encoding="utf-8")

    out = []
    cur = 1
    for name, a, b, desc in CHUNKS:
        out.append("".join(lines[cur - 1:a - 1]))
        names = sorted(defined(chunk_nodes[name]))
        out.append(f"# ── {desc} → ai_caps/{name}.py (α.172.337) ──\n"
                   f"from app.services.ai_caps.{name} import (  # noqa: E402,F401\n"
                   + "".join(f"    {n},\n" for n in names) + ")\n\n")
        cur = b + 1
    out.append("".join(lines[cur - 1:]))
    SRC.write_text("".join(out), encoding="utf-8")
    print("scritto")
    return 0


if __name__ == "__main__":
    sys.exit(main("--write" in sys.argv))
