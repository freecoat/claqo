"""Fase 4b: verifica dei casi gravi della matrice (no falsi positivi)."""
import sys

sys.path.insert(0, r"C:\Users\frico\OneDrive\Bureau\claqo")
from e2e_common import *  # noqa

S = load_state()
U = S["users"]
vie, ope, man = login(U["viewer"]), login(U["operator"]), login(U["manager"])
P = S["project_id"]

for code, c in (("viewer", vie), ("operator", ope)):
    marker = f"modificato da {code} {time.strftime('%H%M%S')}"
    r = c.put(f"/projects/api/{P}", data={"description": marker, "title": f"Titolo cambiato da {code}"})
    d = j(man.get(f"/projects/api/{P}")) or {}
    saved = marker in json.dumps(d, ensure_ascii=False)
    rec("Accessi", f"{code} modifica davvero un progetto (salvato nel DB)", not saved,
        f"PUT {r.status_code}; titolo ora='{d.get('title')}' descrizione salvata={saved}", "alta" if saved else None)
man.put(f"/projects/api/{P}", data={"title": f"Film E2E {S['tag']}", "description": ""})

r = ope.get("/hr/api/punches")
rows = j(r) or []
rows = rows if isinstance(rows, list) else rows.get("punches") or rows.get("rows") or []
who = sorted({str(x.get("resource_id") or x.get("user_id") or x.get("resource_name")) for x in rows})
rec("Accessi", "operatore: timbrature restituite", None,
    f"{r.status_code} {len(rows)} righe, persone distinte={who[:10]} (la sua risorsa è {S.get('operator_resource')})")
r = ope.get("/hr/api/summary")
rec("Accessi", "operatore: riepilogo ore HR", None, f"{r.status_code} {short(r, 200)}")
dump("4b")
