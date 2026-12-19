"""Fase 3c: Media — visibilità per ruolo e lettura metadati tecnici (risposta con chiave 'rows')."""
import sys

sys.path.insert(0, r"C:\Users\frico\OneDrive\Bureau\claqo")
from e2e_common import *  # noqa

S = load_state()
U = S["users"]
cl = {k: login(U[k]) for k in ("admin", "manager", "producer", "accounting", "operator", "viewer")}

r = cl["manager"].get("/media/api/assets", params={"project_id": S["project_id"], "limit": 50})
rows = (j(r) or {}).get("rows") or []
rec("MAM", "file del progetto in Media (manager)", len(rows) == 3, f"{r.status_code} {[x.get('name') for x in rows]}",
    None if len(rows) == 3 else "alta")
S["asset_ids"] = [x["id"] for x in rows]
save_state(S)

for x in rows:
    d = j(cl["manager"].get(f"/media/api/asset/digital/{x['id']}")) or {}
    flat = json.dumps(d, ensure_ascii=False, default=str)
    keys = ("resolution", "codec", "frame_rate", "duration", "1920", "3840", "prores", "h264", "pcm", "48000")
    found = [k for k in keys if k.lower() in flat.lower()]
    tech = {k: v for k, v in d.items() if k.startswith("tech") and v}
    has = bool(tech) or any(k in found for k in ("1920", "3840", "prores", "h264", "pcm"))
    rec("MAM", f"metadati tecnici di {x.get('name')}", has, f"tech={str(tech)[:200]} indizi={found}",
        None if has else "media")
    if x is rows[0]:
        (OUT / "asset_detail.json").write_text(json.dumps(d, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
        ck = {k: v for k, v in d.items() if "checksum" in k.lower() or "hash" in k.lower()}
        rec("MAM", "checksum salvato", any(ck.values()), str(ck)[:200], None if any(ck.values()) else "media")

for code in ("producer", "accounting", "operator", "viewer"):
    r = cl[code].get("/media/api/assets", params={"project_id": S["project_id"]})
    n = len((j(r) or {}).get("rows") or []) if r.status_code == 200 else None
    rec("MAM", f"{code}: vede i file del progetto", None, f"{r.status_code} file={n}", data=n)
    if rows:
        r = cl[code].get(f"/dam/download/{rows[0]['id']}")
        rec("MAM", f"{code}: scarica il master", None, f"{r.status_code} {len(r.content)} byte", data=r.status_code)
dump("3c")
