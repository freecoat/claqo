"""Fase 3b: (1) un producer può leggere file arbitrari del server? (file innocuo)
(2) perché Media non elenca i file appena acquisiti."""
import sys

sys.path.insert(0, r"C:\Users\frico\OneDrive\Bureau\claqo")
from e2e_common import *  # noqa

S = load_state()
U = S["users"]
pro, man = login(U["producer"]), login(U["manager"])
APP = r"C:\Users\frico\OneDrive\Bureau\claqo"

r = pro.post("/storage/api/volumes", data={"name": f"E2E-PROBE-{S['tag']}", "mount_path": APP, "read_only": "true"})
vid = (j(r) or {}).get("id")
r = pro.get("/media/api/browse", params={"path": APP})
names = [f["name"] for f in (j(r) or {}).get("files", [])]
rec("MAM", "producer elenca i file della cartella di Claqo", r.status_code != 200,
    f"{r.status_code} vede .env={'.env' in names} mediaflow.db={'mediaflow.db' in names}", None if r.status_code != 200 else "alta")
r = pro.post("/media/api/ingest", data={"files": json.dumps([{"path": APP + r"\requirements.txt"}]),
                                         "compute_checksum": "false", "project_ids": ""})
rec("MAM", "producer acquisisce un file di sistema (requirements.txt)", r.status_code != 200,
    f"{r.status_code} {short(r, 160)}", None if r.status_code != 200 else "alta")

from app.database import SessionLocal
from app.models.models import Asset, StorageVolume
db = SessionLocal()
a = db.query(Asset).filter(Asset.file_path.like("%requirements.txt")).order_by(Asset.id.desc()).first()
if a:
    r = pro.get(f"/dam/download/{a.id}")
    leaked = r.status_code == 200 and b"fastapi" in r.content.lower()
    rec("MAM", "…e lo scarica dal server", not leaked, f"{r.status_code} {len(r.content)} byte, contenuto reale={leaked}",
        "alta" if leaked else None)
    a.file_path = a.file_path + ".rimosso-dal-test"
if vid:
    v = db.get(StorageVolume, vid); v.is_active = False
db.commit()

# (2) stato degli asset acquisiti
rows = db.query(Asset).filter(Asset.id.in_(db.query(Asset.id).filter(Asset.file_path.like("%E2E_%")))).all()
info = [(x.id, x.name if hasattr(x, "name") else None, str(getattr(x, "proposed_state", "")),
         getattr(x, "project_id", None), str(getattr(x, "asset_type", ""))) for x in rows]
rec("MAM", "asset acquisiti nel DB", None, str(info)[:400])
db.close()
r = man.get("/media/api/assets", params={"limit": 200})
la = j(r) or {}
items = la.get("items") or []
mine = [i for i in items if "E2E_" in str(i.get("name") or i.get("filename") or i.get("title") or "")]
rec("MAM", "Media senza filtro progetto li elenca?", bool(mine), f"totale={la.get('total')} E2E={len(mine)} "
    f"esempio chiavi={list(items[0].keys())[:20] if items else None}")
r = man.get("/media/api/assets", params={"q": "E2E_"})
rec("MAM", "ricerca per nome 'E2E_'", None, f"{r.status_code} {short(r, 300)}")
dump("3b")
