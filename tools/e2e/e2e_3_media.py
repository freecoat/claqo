"""Fase 3: MAM — volume, sfoglia, ingest con checksum, lettura metadati, consegna, accessi Media."""
import sys

sys.path.insert(0, r"C:\Users\frico\OneDrive\Bureau\claqo")
from e2e_common import *  # noqa

S = load_state()
U = S["users"]
adm, man, pro, acc, ope, vie = (login(U[k]) for k in
                                ("admin", "manager", "producer", "accounting", "operator", "viewer"))
MEDIA = str(OUT / "e2e_media")
FOLDER = str(Path(MEDIA) / "PRJ_E2E" / "consegne")
job_id = S["job_id"]

# ── volume di storage
r = adm.post("/storage/api/volumes", data={"name": f"E2E-SAN-{S['tag']}", "mount_path": MEDIA, "read_only": "true"})
vid = (j(r) or {}).get("id")
rec("MAM", "admin registra volume di storage", bool(vid), f"{r.status_code} {short(r, 120)}", None if vid else "alta")
S["volume_id"] = vid

# un producer può registrare come volume una cartella qualsiasi del server?
r = pro.post("/storage/api/volumes", data={"name": f"E2E-PRODUCER-C-{S['tag']}", "mount_path": "C:\\Users",
                                            "read_only": "true"})
pvid = (j(r) or {}).get("id")
rec("MAM", "producer NON può registrare C:\\Users come volume", r.status_code == 403,
    f"{r.status_code} {short(r, 120)} — permesso richiesto: edit_planning_all", None if r.status_code == 403 else "alta")
if pvid:
    r2 = pro.get("/media/api/browse", params={"path": "C:\\Users"})
    names = [f["name"] for f in (j(r2) or {}).get("folders", [])][:8]
    rec("MAM", "…e poi sfogliare le cartelle utenti del server", r2.status_code != 200,
        f"{r2.status_code} cartelle viste: {names}", None if r2.status_code != 200 else "alta")
    from app.database import SessionLocal
    from app.models.models import StorageVolume
    db = SessionLocal(); v = db.get(StorageVolume, pvid); v.is_active = False; db.commit(); db.close()

# ── sfoglia
r = man.get("/media/api/browse")
roots = [x["name"] for x in (j(r) or {}).get("roots") or []]
rec("MAM", "elenco volumi (manager)", r.status_code == 200 and f"E2E-SAN-{S['tag']}" in roots, f"{r.status_code} {roots}")
r = man.get("/media/api/browse", params={"path": FOLDER})
files = (j(r) or {}).get("files") or []
rec("MAM", "sfoglia cartella consegne", r.status_code == 200 and len(files) == 4,
    f"{r.status_code} {[(f['name'], f['size'], f['mime']) for f in files]}", None if len(files) == 4 else "alta")
r = man.get("/media/api/browse", params={"path": FOLDER + "\\..\\..\\..\\.."})
rec("MAM", "uscita dal volume con ..\\ bloccata", r.status_code == 403, f"{r.status_code} {short(r, 100)}",
    None if r.status_code == 403 else "alta")
r = ope.get("/media/api/browse", params={"path": FOLDER})
rec("MAM", "operatore NON sfoglia i volumi", r.status_code == 403, f"{r.status_code}",
    None if r.status_code == 403 else "media")

# ── consegne del job (create dalle righe deliverable del preventivo)
dl = j(adm.get(f"/jobs/api/{job_id}/deliverables")) or []
dl = dl if isinstance(dl, list) else dl.get("deliverables", [])
rec("Consegne", "consegne create dal preventivo", len(dl) == 4,
    f"{len(dl)}: " + "; ".join(f"{d.get('id')} {d.get('name')} [{d.get('status')}]" for d in dl), None if len(dl) == 4 else "media")
dv = next((d for d in dl if "Versioning" in (d.get("name") or "")), None)
dv_id = dv and dv.get("id")
S["deliverable_id"] = dv_id

# ── ingest con checksum
items = [{"path": f["path"]} for f in files if not f["name"].endswith(".txt")]
r = man.post("/media/api/ingest", data={"deliverable_id": dv_id, "files": json.dumps(items),
                                         "compute_checksum": "true", "project_ids": str(S["project_id"])})
out = j(r) or {}
rec("MAM", "ingest 3 file nella consegna con checksum", r.status_code == 200, f"{r.status_code} {short(r, 300)}",
    None if r.status_code == 200 else "alta")
r = man.post("/media/api/ingest", data={"deliverable_id": dv_id, "files": json.dumps(items[:1]),
                                         "compute_checksum": "true", "project_ids": str(S["project_id"])})
rec("MAM", "ri-ingest dello stesso file non duplica", None, f"{r.status_code} {short(r, 200)}")

r = man.get("/media/api/assets", params={"project_id": S["project_id"], "limit": 50})
la = j(r) or {}
assets = la.get("items") or la.get("assets") or (la if isinstance(la, list) else [])
rec("MAM", "file del progetto in Media", len(assets) >= 3, f"{r.status_code} {len(assets)} file", None if len(assets) >= 3 else "alta")
S["asset_ids"] = [a.get("id") for a in assets]
save_state(S)

# lettura metadati tecnici
for a in assets[:3]:
    d = j(man.get(f"/media/api/asset/digital/{a.get('id')}")) or {}
    tech = {k: d.get(k) for k in d if k.startswith("tech_") or k in ("checksum", "file_size", "duration",
                                                                       "resolution", "codec", "frame_rate", "mime_type")}
    has_tech = any(v for k, v in tech.items() if k.startswith("tech_") or k in ("resolution", "codec", "frame_rate"))
    rec("MAM", f"metadati tecnici letti: {d.get('name') or d.get('filename') or a.get('name')}", has_tech,
        str({k: v for k, v in tech.items() if v})[:300], None if has_tech else "media")
    if a is assets[0]:
        (OUT / "asset_detail.json").write_text(json.dumps(d, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
        rec("MAM", "checksum calcolato", bool(d.get("checksum") or d.get("checksum_md5") or d.get("checksum_xxhash")),
            str({k: v for k, v in d.items() if "checksum" in k}))

# visibilità Media per ruolo
for code, c in (("producer", pro), ("accounting", acc), ("operator", ope), ("viewer", vie)):
    r = c.get("/media/api/assets", params={"project_id": S["project_id"]})
    n = len((j(r) or {}).get("items") or []) if r.status_code == 200 else None
    rec("MAM", f"{code}: vede i file del progetto?", None, f"{r.status_code} file={n}")
if assets:
    for code, c in (("viewer", vie), ("operator", ope)):
        r = c.get(f"/dam/download/{assets[0].get('id')}")
        rec("MAM", f"{code}: scarica un file del progetto?", None, f"{r.status_code} {r.headers.get('content-type')} "
                                                                    f"{len(r.content)} byte")

# ── conferma consegna → fatturabile?
if dv_id:
    r = pro.post(f"/jobs/api/deliverables/{dv_id}/confirm-delivery",
                 data={"quantity": 1, "asset_id": S["asset_ids"][0] if S["asset_ids"] else "", "source": "manual"})
    rec("Consegne", "producer conferma la consegna", r.status_code == 200, f"{r.status_code} {short(r, 200)}",
        None if r.status_code == 200 else "media")
    r = acc.get("/finance/api/billing/preview", params={"project_id": S["project_id"]})
    pv = j(r) or {}
    rec("Consegne", "consegna confermata diventa fatturabile", (pv.get("total_proposed") or 0) > 0,
        f"proposto={pv.get('total_proposed')} righe={[(l.get('description'), l.get('amount') or l.get('total_proposed')) for l in pv.get('lines', [])]}"[:300],
        None if (pv.get("total_proposed") or 0) > 0 else "media")
save_state(S)
dump("3")
