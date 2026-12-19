"""Controprova S1 (α.172.376): volumi solo admin e mai su cartelle vietate."""
from e2e_common import *  # noqa

APP = str(Path(__file__).resolve().parent.parent.parent)
adm = login("e2e.admin@claqo.test")
for role in ("manager", "producer"):
    c = login(f"e2e.{role}@claqo.test")
    r = c.post("/storage/api/volumes", data={"name": "E2E-FIX", "mount_path": str(OUT)})
    rec("S1", f"{role} registra un volume", r.status_code == 403, f"HTTP {r.status_code}")
for label, path in [("cartella di Claqo", APP), ("cartella che contiene Claqo", str(Path(APP).parent)),
                    ("home del server", str(Path.home())), ("C:\\Windows", "C:\\Windows")]:
    r = adm.post("/storage/api/volumes", data={"name": "E2E-FIX", "mount_path": path})
    rec("S1", f"admin registra un volume su {label}", r.status_code == 400, f"HTTP {r.status_code} {r.text[:120]}")
r = adm.get("/media/api/browse", params={"path": APP})
rec("S1", "admin sfoglia la cartella di Claqo", r.status_code == 403, f"HTTP {r.status_code}")
dump("5")
