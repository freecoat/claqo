"""Registro copie — porting Frame MAM, fase 3 (v3.5.0-alpha.172.315).

Legge i report di copia e li trasforma in righe PhysicalCopy:
- CSV di YoYotta (e simili: Hedge, Silverstack) a livello file: un report =
  una copia, con elenco file, dimensione totale, tipi di checksum;
- CSV a livello job / tabella incollata dal sito YoYotta: una riga = una copia;
- MHL (v1 <hashlist> e v2 <hash_list>): un manifest = una copia.

Collega sorgente e destinazione ai supporti per nome (label, volume, barcode)
solo se l'abbinamento è univoco. L'elenco file di un report va sul supporto
di destinazione (AssetMembership, via lto_catalog.ingest_catalog_entries).

Porting della logica di Frame MAM src/app3.js (importCsvReport / importMhl /
linkCopia), spostata lato server.
"""
from __future__ import annotations

import csv
import hashlib
import io
import re
import unicodedata
import xml.etree.ElementTree as ET
from datetime import datetime
from typing import Optional

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.models import PhysicalAsset, PhysicalCopy, Project

ORIGINS = ("manual", "yoyotta_csv", "yoyotta_web", "mhl")
MAX_REPORT_BYTES = 50 * 1024 * 1024


# ── Utilità testo / date ─────────────────────────────────────

def _norm(s) -> str:
    """minuscolo, senza accenti e senza caratteri non alfanumerici."""
    s = unicodedata.normalize("NFD", str(s or ""))
    s = "".join(c for c in s if unicodedata.category(c) != "Mn").lower()
    return re.sub(r"[^a-z0-9]", "", s)


def _key(s) -> str:
    """Chiave di abbinamento supporto: maiuscolo, spazi esterni tolti."""
    return str(s or "").strip().upper()


def _find_col(headers: list[str], keys: list[str], excl=()) -> int:
    keys = [_norm(k) for k in keys]
    for i, h in enumerate(headers):
        if i in excl or not h:
            continue
        if any(h == k or k in h for k in keys):
            return i
    return -1


def parse_any_date(v) -> Optional[datetime]:
    v = str(v or "").strip()
    if not v:
        return None
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})(?:[ T](\d{1,2}):(\d{2})(?::(\d{2}))?)?", v)
    if m:
        y, mo, d, h, mi, s = m.groups()
    else:
        m = re.match(r"^(\d{1,2})[/.-](\d{1,2})[/.-](\d{2,4})(?:[ ,T]+(\d{1,2})[:.](\d{2})(?:[:.](\d{2}))?)?", v)
        if not m:
            return None
        d, mo, y, h, mi, s = m.groups()
        if len(y) == 2:
            y = "20" + y
    try:
        return datetime(int(y), int(mo), int(d), int(h or 0), int(mi or 0), int(s or 0))
    except ValueError:
        return None


def date_from_name(name: str) -> Optional[datetime]:
    m = re.search(r"(20\d{2})[-_]?(\d{2})[-_]?(\d{2})(?:[ _T-]?(\d{2})[.:_-]?(\d{2}))?", str(name or ""))
    if not m:
        return None
    y, mo, d, h, mi = m.groups()
    try:
        return datetime(int(y), int(mo), int(d), int(h or 0), int(mi or 0))
    except ValueError:
        return None


def normalize_verification(v) -> Optional[str]:
    t = _norm(v)
    if not t:
        return None
    if t in ("ok", "verified", "verificato", "pass", "passed", "success", "true", "yes", "si"):
        return "ok"
    if any(k in t for k in ("error", "errore", "fail", "mismatch", "ko")):
        return "error"
    return str(v).strip()[:20]


def _decode(data: bytes) -> str:
    for enc in ("utf-8-sig", "utf-16"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1")


def parse_csv_text(text: str) -> list[list[str]]:
    text = text.lstrip("﻿")
    first = text.split("\n", 1)[0]
    sep = max([";", ",", "\t"], key=lambda c: first.count(c))
    rows = list(csv.reader(io.StringIO(text), delimiter=sep))
    return [r for r in rows if any((x or "").strip() for x in r)]


def _num(v) -> float:
    try:
        return float(re.sub(r"[^\d.]", "", str(v).replace(",", ".")) or 0)
    except ValueError:
        return 0.0


def _distinct(seq):
    out, seen = [], set()
    for x in seq:
        if x and x not in seen:
            seen.add(x); out.append(x)
    return out


# ── Parser report ────────────────────────────────────────────

def _base(name: str, origin: str) -> dict:
    return {"origin": origin, "job_name": None, "copied_at": None, "project_label": None,
            "production_label": None, "source": None, "destination": None, "file_count": None,
            "size_gb": None, "checksum_types": None, "verification": "ok", "operator": None,
            "notes": None, "report_name": name, "entries": [], "extra_keys": []}


def _parse_csv_report(name: str, text: str, origin: str, mtime: Optional[datetime]) -> list[dict]:
    rows = parse_csv_text(text)
    if len(rows) < 2:
        return []
    H = [_norm(h) for h in rows[0]]
    body = [r + [""] * (len(H) - len(r)) for r in rows[1:]]
    i_name = _find_col(H, ["file name", "filename", "clip name", "clipname", "name"])
    i_path = _find_col(H, ["path", "folder", "directory"])
    i_size = _find_col(H, ["size", "bytes"])
    i_md5 = _find_col(H, ["md5"])
    i_xx = _find_col(H, ["xxhash", "xxh"])
    i_sha = _find_col(H, ["sha"])
    file_level = i_name >= 0 and (i_size >= 0 or i_md5 >= 0 or i_xx >= 0) and _find_col(H, ["job"]) < 0

    def col(i):
        return [(r[i] or "").strip() for r in body if i >= 0 and (r[i] or "").strip()] if i >= 0 else []

    if file_level:
        i_dest = _find_col(H, ["destination", "dest", "copy", "target", "tape", "barcode", "volume"], (i_name, i_path))
        i_src = _find_col(H, ["source", "card", "reel", "roll", "mag"], (i_name, i_path))
        paths = col(i_path)
        vols = _distinct(m.group(1) for m in (re.search(r"/Volumes/([^/]+)", p) for p in paths) if m)

        def folder_of(p):
            parts = [x for x in re.sub(r"^/Volumes/[^/]+/", "", p).split("/") if x]
            return parts[-2] if len(parts) > 1 else (parts[0] if parts else None)
        folders = _distinct(folder_of(p) for p in paths)
        size_h = H[i_size] if i_size >= 0 else ""
        factor = 1e9 if "gb" in size_h else 1e6 if "mb" in size_h else 1e12 if "tb" in size_h else 1.0
        dates = sorted(d for d in (parse_any_date(x) for x in col(_find_col(
            H, ["transfer date", "transferdate", "copy date", "date", "modified", "created"]))) if d)
        i_proj = _find_col(H, ["project", "progetto"])
        i_prod = _find_col(H, ["production", "produzione", "client"])

        entries, tot = [], 0.0
        for r in body:
            fname = (r[i_name] or "").strip()
            if not fname:
                continue
            size_b = int(_num(r[i_size]) * factor) if i_size >= 0 and (r[i_size] or "").strip() else None
            tot += size_b or 0
            p = (r[i_path] or "").strip() if i_path >= 0 else ""
            full = p if p.endswith(fname) else (p.rstrip("/") + "/" + fname if p else fname)
            chk = next(((r[i] or "").strip() for i in (i_xx, i_md5, i_sha) if i >= 0 and (r[i] or "").strip()), None)
            entries.append({"filename": fname, "path": full, "size_bytes": size_b, "checksum": chk})

        o = _base(name, origin)
        note = f"Report {name}"
        if folders:
            note += " · cartelle/rulli: " + ", ".join(folders[:40]) + ("…" if len(folders) > 40 else "")
        if vols:
            note += " · volumi: " + ", ".join(vols)
        o.update(
            job_name=re.sub(r"\.(csv|txt|tsv)$", "", name, flags=re.I),
            copied_at=date_from_name(name) or (dates[-1] if dates else None) or mtime,
            project_label=(col(i_proj) or [None])[0], production_label=(col(i_prod) or [None])[0],
            source=", ".join(_distinct(col(i_src))) if i_src >= 0 else (", ".join(folders) if len(folders) <= 6 else None),
            destination=", ".join(_distinct(col(i_dest))) if i_dest >= 0 else (", ".join(vols) or None),
            file_count=len(entries), size_gb=round(tot / 1e9, 2) if tot else None,
            checksum_types=" + ".join(t for t, i in (("MD5", i_md5), ("xxHash", i_xx), ("SHA", i_sha)) if i >= 0) or None,
            operator="YoYotta", notes=note, entries=entries, extra_keys=vols,
        )
        return [o]

    # Una riga = una copia (export job / tabella incollata dal sito)
    fmap = {
        "copied_at": ["date", "data", "start", "created", "time", "quando"],
        "job_name": ["job", "id"],
        "production_label": ["client", "cliente", "produzione", "production"],
        "project_label": ["project", "progetto"],
        "source": ["source", "sorgente", "src", "from", "card"],
        "destination": ["destination", "destinazione", "dest", "target", "tape", "barcode", "media", "volume"],
        "file_count": ["files", "file count", "numero file", "clips"],
        "size_gb": ["size", "dimension", "dimensione", "gb"],
        "checksum_types": ["checksum", "hash"],
        "verification": ["verif", "status", "stato", "result", "esito"],
        "operator": ["operator", "operatore", "user", "utente"],
        "notes": ["note", "notes", "comment"],
    }
    idx: dict[str, int] = {}
    for k, keys in fmap.items():
        i = _find_col(H, keys, tuple(idx.values()))
        if i >= 0:
            idx[k] = i
    if not idx:
        return []
    used = set(idx.values())
    out = []
    for r in body:
        o = _base(name, origin)
        for k, i in idx.items():
            o[k] = (r[i] or "").strip() or None
        o["copied_at"] = parse_any_date(o["copied_at"]) if o["copied_at"] else None
        fc = _num(o["file_count"]) if o["file_count"] else 0
        o["file_count"] = int(fc) if fc else None
        if o["size_gb"]:
            raw, g = o["size_gb"], _num(o["size_gb"])
            hdr = H[idx["size_gb"]]
            unit = (raw + " " + hdr).lower()
            g = g * 1000 if "tb" in unit else g / 1000 if "mb" in unit else g
            o["size_gb"] = round(g, 2) if g else None
        if "verification" in idx:
            o["verification"] = normalize_verification(o["verification"])
        if not (o["job_name"] or o["source"] or o["destination"]):
            o["job_name"] = (r[0] or "").strip() or None
        rest = " · ".join(f"{rows[0][i]}: {(r[i] or '').strip()}" for i in range(len(rows[0]))
                          if i not in used and (r[i] or "").strip())
        if rest:
            o["notes"] = " · ".join(x for x in (o["notes"], rest) if x)
        if o["job_name"] or o["source"] or o["destination"]:
            out.append(o)
    return out


def _parse_mhl(name: str, data: bytes, mtime: Optional[datetime]) -> list[dict]:
    # Un MHL non usa DTD: rifiutarle evita entity expansion / XXE.
    if re.search(rb"<!(DOCTYPE|ENTITY)", data, re.I):
        return []
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        return []

    def tag(el):
        return el.tag.split("}")[-1].lower()
    if tag(root) not in ("hashlist", "hash_list"):
        return []
    hashes = [el for el in root.iter() if tag(el) == "hash"]
    if not hashes:
        return []
    entries, types, tot = [], set(), 0
    for h in hashes:
        path, size, chk = None, None, None
        for c in h:
            t = tag(c)
            if t in ("path", "file", "filename") and path is None:
                path = (c.text or "").strip() or None
                if c.get("size"):
                    size = int(_num(c.get("size")))
            elif t == "size":
                size = int(_num(c.text))
            elif re.match(r"^(md5|sha1|sha256|xxh|xxhash|c4)", t):
                types.add({"xxhash64be": "XXH64", "xxhash64": "XXH64", "xxhash": "XXH64"}.get(t, t.upper()))
                if chk is None or t.startswith("xx"):
                    chk = (c.text or "").strip() or chk
        tot += size or 0
        if path:
            entries.append({"filename": path.rsplit("/", 1)[-1], "path": path, "size_bytes": size, "checksum": chk})

    def first_text(*names):
        for el in root.iter():
            if tag(el) in names and (el.text or "").strip():
                return el.text.strip()
        return None
    tool = None
    for el in root.iter():
        if tag(el) == "tool" and (el.text or "").strip():
            tool = (el.text.strip() + " " + (el.get("version") or "")).strip()
            break
    tool = tool or first_text("toolname")
    host = first_text("hostname")
    folders = _distinct(p.split("/")[0] for p in (e["path"].strip("/") for e in entries) if p)
    o = _base(name, "mhl")
    note = f"Manifest {name}" + (f" · host {host}" if host else "")
    if folders:
        note += " · cartelle: " + ", ".join(folders[:40])
    o.update(
        job_name=re.sub(r"\.mhl$", "", name, flags=re.I),
        copied_at=parse_any_date(first_text("creationdate", "finishdate", "startdate")) or mtime,
        source=", ".join(folders) if len(folders) <= 6 else None,
        file_count=len(hashes), size_gb=round(tot / 1e9, 2) if tot else None,
        checksum_types=" + ".join(sorted(types)) or None, operator=tool or "MHL",
        notes=note, entries=entries,
    )
    return [o]


def parse_report(name: str, data: bytes, *, pasted: bool = False,
                 mtime: Optional[datetime] = None) -> list[dict]:
    """Ritorna una lista di copie (dict) dal report. Lista vuota = non riconosciuto."""
    head = data[:600].lstrip()
    if name.lower().endswith(".mhl") or re.match(rb"^(\xef\xbb\xbf)?<\?xml[\s\S]{0,400}<hash_?list", head, re.I) \
            or re.match(rb"^<hash_?list", head, re.I):
        return _parse_mhl(name, data, mtime)
    origin = "yoyotta_web" if pasted else "yoyotta_csv"
    return _parse_csv_report(name, _decode(data), origin, mtime)


def report_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def already_imported(db: Session, tid: int, sha: str) -> bool:
    return db.query(PhysicalCopy.id).filter(
        PhysicalCopy.tenant_id == tid, PhysicalCopy.report_sha256 == sha,
        PhysicalCopy.deleted_at.is_(None)).first() is not None


# ── Abbinamento supporti / progetto ──────────────────────────

class AssetMatcher:
    """Nome (label / volume / barcode) → supporto, solo se univoco."""

    def __init__(self, db: Session, tid: int):
        self.idx: dict[str, set[int]] = {}
        rows = db.query(PhysicalAsset.id, PhysicalAsset.label, PhysicalAsset.volume,
                        PhysicalAsset.barcode).filter(
            PhysicalAsset.tenant_id == tid, PhysicalAsset.deleted_at.is_(None)).all()
        for aid, *names in rows:
            for n in names:
                k = _key(n)
                if k:
                    self.idx.setdefault(k, set()).add(aid)

    def match(self, candidates) -> Optional[int]:
        for c in candidates:
            ids = self.idx.get(_key(c))
            if ids and len(ids) == 1:
                return next(iter(ids))
        return None


def _split(s) -> list[str]:
    s = str(s or "")
    return [s] + [x for x in re.split(r"[,;]\s*", s) if x.strip()] if s.strip() else []


def link_assets(o: dict, matcher: AssetMatcher) -> None:
    o["dest_asset_id"] = matcher.match(_split(o.get("destination")) + list(o.get("extra_keys") or []))
    src = matcher.match(_split(o.get("source")))
    o["source_asset_id"] = src if src != o["dest_asset_id"] else None


def resolve_project(db: Session, tid: int, o: dict) -> Optional[int]:
    """Progetto dal testo del report (codice o titolo, univoco), altrimenti
    dal supporto di destinazione o sorgente."""
    lbl = (o.get("project_label") or "").strip()
    if lbl:
        hits = db.query(Project.id).filter(
            Project.tenant_id == tid,
            or_(func.lower(Project.code) == lbl.lower(), func.lower(Project.title) == lbl.lower())).all()
        if len(hits) == 1:
            return hits[0][0]
    for aid in (o.get("dest_asset_id"), o.get("source_asset_id")):
        if aid:
            pid = db.query(PhysicalAsset.project_id).filter(PhysicalAsset.id == aid).scalar()
            if pid:
                return pid
    return None


_FIELDS = ("copied_at", "job_name", "project_label", "production_label", "source", "destination",
           "file_count", "size_gb", "checksum_types", "verification", "operator", "notes",
           "origin", "report_name", "source_asset_id", "dest_asset_id")


def _clip(o: dict) -> dict:
    lim = {"job_name": 255, "project_label": 255, "production_label": 255, "checksum_types": 80,
           "verification": 20, "operator": 160, "report_name": 255}
    for k, n in lim.items():
        if isinstance(o.get(k), str):
            o[k] = o[k][:n]
    return o


def save_parsed(db: Session, tid: int, parsed: list[dict], *, sha: Optional[str],
                matcher: AssetMatcher, user_id: Optional[int]) -> dict:
    """Crea le PhysicalCopy (senza commit). L'elenco file va sul supporto di
    destinazione, se collegato."""
    from app.services.lto_catalog import ingest_catalog_entries
    n = linked = listed = 0
    ids = []
    for o in parsed:
        link_assets(o, matcher)
        o = _clip(o)
        c = PhysicalCopy(tenant_id=tid, report_sha256=sha, created_by_user_id=user_id,
                         project_id=resolve_project(db, tid, o),
                         **{k: o.get(k) for k in _FIELDS})
        db.add(c); db.flush()
        ids.append(c.id)
        n += 1
        if c.source_asset_id or c.dest_asset_id:
            linked += 1
        if c.dest_asset_id and o.get("entries"):
            pa = db.get(PhysicalAsset, c.dest_asset_id)
            st = ingest_catalog_entries(db, pa, o["entries"], user_id=user_id)
            listed += (st.get("matched", 0) + st.get("orphan", 0))
    return {"copies": n, "linked": linked, "files_listed": listed, "ids": ids}


# ── Serializzazione ──────────────────────────────────────────

def _iso(v):
    return v.isoformat() if v else None


def copy_dict(c: PhysicalCopy, assets: dict, projects: dict) -> dict:
    def a(aid):
        x = assets.get(aid)
        return {"id": aid, "label": x.label, "volume": x.volume} if x else None
    p = projects.get(c.project_id)
    return {
        "id": c.id, "copied_at": _iso(c.copied_at), "job_name": c.job_name,
        "project_id": c.project_id, "project_code": p.code if p else None,
        "project_title": p.title if p else None,
        "project_label": c.project_label, "production_label": c.production_label,
        "source": c.source, "destination": c.destination,
        "source_asset": a(c.source_asset_id), "dest_asset": a(c.dest_asset_id),
        "file_count": c.file_count, "size_gb": c.size_gb, "checksum_types": c.checksum_types,
        "verification": c.verification, "operator": c.operator, "notes": c.notes,
        "origin": c.origin, "report_name": c.report_name, "created_at": _iso(c.created_at),
    }


def copies_to_dicts(db: Session, tid: int, rows: list[PhysicalCopy]) -> list[dict]:
    aids = {x for c in rows for x in (c.source_asset_id, c.dest_asset_id) if x}
    pids = {c.project_id for c in rows if c.project_id}
    assets = {a.id: a for a in db.query(PhysicalAsset).filter(
        PhysicalAsset.tenant_id == tid, PhysicalAsset.id.in_(aids)).all()} if aids else {}
    projects = {p.id: p for p in db.query(Project).filter(
        Project.tenant_id == tid, Project.id.in_(pids)).all()} if pids else {}
    return [copy_dict(c, assets, projects) for c in rows]
