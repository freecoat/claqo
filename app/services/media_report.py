"""Report asset in stile "report YoYotta" (v3.5.0-alpha.172.364).

Matteo: "fammi esportare anche un CSV o un documento simile a un report
yoyotta per gli asset di cui dispongo". Un report d'archivio elenca per ogni
file: nome, percorso, dove sta (volume), dimensione, checksum, dati tecnici
(formato, codec, risoluzione, fps, durata, audio) e a cosa appartiene. Si
può raggruppare per cartella (come le "tape" di YoYotta) o per progetto.

CSV (UTF-8 con BOM, per Excel) e PDF nello stile comune (pdf_style.py).
"""
from __future__ import annotations

import io
from collections import OrderedDict
from datetime import datetime
from typing import Optional

from reportlab.lib.units import mm
from reportlab.platypus import KeepTogether, Paragraph, Spacer, Table, TableStyle
from sqlalchemy.orm import Session

from app.models.models import Asset, Project, StorageVolume
from app.services import csv_safe as _csv_safe
from app.services.pdf_style import (make_styles, fmt_duration, fmt_size, header_block, numbered_canvas,
                                    swiss_doc, swiss_table, upper, usable_width, x)
from app.services.watchfolders import asset_project_ids


def _tech(a: Optional[Asset]) -> dict:
    t = (a.tech_specs_json if a is not None else None) or {}
    if not isinstance(t, dict):
        t = {}
    c, v = t.get("container") or {}, t.get("video") or {}
    au = t.get("audio") or []
    res = f"{v['width']}×{v['height']}" if v.get("width") and v.get("height") else ""
    fps = v.get("framerate")
    audio = ""
    if au:
        a0 = au[0] or {}
        bits = [str(a0.get("codec") or "").upper()]
        if a0.get("channels"):
            bits.append(f"{a0['channels']}ch")
        if a0.get("sample_rate"):
            bits.append(f"{round(a0['sample_rate'] / 1000, 1):g} kHz".replace(".", ","))
        audio = " ".join(b for b in bits if b) + (f" (+{len(au) - 1})" if len(au) > 1 else "")
    return {
        "format": (c.get("format") or "").split(",")[0].upper(),
        "vcodec": str(v.get("codec") or "").upper(),
        "res": res,
        "fps": (f"{fps:.3f}".rstrip("0").rstrip(".") if isinstance(fps, (int, float)) else str(fps or "")),
        "duration": c.get("duration_sec") or v.get("duration_sec"),
        "audio": audio,
        "pixfmt": v.get("pixel_format") or "",
    }


def build_rows(db: Session, rows: list[dict], user=None) -> list[dict]:
    """Arricchisce le righe della Media Library coi dati per il report.
    Con `user` non admin si elencano solo i progetti che vede (TPN)."""
    dig_ids = [r["id"] for r in rows if r.get("nature") == "digital"]
    assets = {a.id: a for a in db.query(Asset).filter(Asset.id.in_(dig_ids)).all()} if dig_ids else {}
    links = asset_project_ids(db, dig_ids)
    if user is not None:
        from app.services.project_access import accessible_project_ids
        from app.services.rbac import is_admin
        if not is_admin(user):
            ok = accessible_project_ids(user, db)
            links = {k: [p for p in v if p in ok] for k, v in links.items()}
    pids = {p for v in links.values() for p in v} | {a.project_id for a in assets.values() if a.project_id}
    projects = {p.id: p for p in db.query(Project).filter(Project.id.in_(pids)).all()} if pids else {}
    vids = {a.storage_volume_id for a in assets.values() if a.storage_volume_id}
    vols = {v.id: v.name for v in db.query(StorageVolume).filter(StorageVolume.id.in_(vids)).all()} if vids else {}
    out = []
    for r in rows:
        a = assets.get(r["id"]) if r.get("nature") == "digital" else None
        path = (r.get("storage") or {}).get("path") or ""
        if a is not None:
            path = a.rel_path or a.file_path or path
            plist = links.get(a.id) or ([a.project_id] if a.project_id else [])
            if a.project_id and a.project_id in plist:
                plist = [a.project_id] + [p for p in plist if p != a.project_id]
            proj = [projects[p] for p in plist if p in projects]
        else:
            proj = [r["project"]] if r.get("project") else []
        codes = [(p.code if hasattr(p, "code") else p.get("code")) or "" for p in proj]
        titles = [(p.title if hasattr(p, "title") else p.get("title")) or "" for p in proj]
        norm = path.replace("\\", "/")
        folder = norm.rsplit("/", 1)[0] if "/" in norm else ""
        t = _tech(a)
        out.append({
            "name": r.get("name") or "",
            "nature": r.get("nature"),
            "type": r.get("asset_type") or (r.get("physical_kind") or "").upper(),
            "path": path, "folder": folder or "—",
            "volume": vols.get(a.storage_volume_id) if a is not None and a.storage_volume_id else "",
            "size": r.get("size_bytes"),
            "checksum": r.get("checksum") or "",
            "projects": ", ".join(c for c in codes if c),
            "project_titles": ", ".join(t_ for t_ in titles if t_),
            "client": (r.get("client") or {}).get("name") or "",
            "created": (r.get("created_at") or "")[:10],
            **t,
        })
    return out


# chiave → (etichetta it, larghezza relativa, numerica, monospazio)
COLUMNS = OrderedDict([
    ("name", ("Nome file", 2.9, False, False)),
    ("path", ("Percorso", 2.8, False, True)),
    ("volume", ("Volume", 1.2, False, False)),
    ("type", ("Tipo", 0.8, False, False)),
    ("format", ("Formato", 0.9, False, False)),
    ("vcodec", ("Codec", 1.0, False, False)),
    ("res", ("Risoluzione", 1.3, False, False)),
    ("fps", ("Fps", 0.6, True, False)),
    ("duration", ("Durata", 1.0, True, False)),
    ("audio", ("Audio", 1.3, False, False)),
    ("size", ("Dimensione", 1.25, True, False)),
    ("checksum", ("Checksum (xxHash)", 1.8, False, True)),
    ("projects", ("Progetti", 1.2, False, False)),
    ("client", ("Cliente", 1.2, False, False)),
    ("created", ("Registrato", 1.1, False, False)),
])
DEFAULT_COLUMNS = ["name", "path", "volume", "format", "vcodec", "res", "fps", "duration", "audio", "size", "checksum", "projects"]
GROUPS = ("none", "folder", "project", "volume")


def _cell(k: str, row: dict) -> str:
    """Valore leggibile; vuoto se il dato manca (niente trattini)."""
    v = row.get(k)
    if v is None or v == "":
        return ""
    if k == "size":
        return fmt_size(v)
    if k == "duration":
        return fmt_duration(v)
    return str(v)


def to_csv(rows: list[dict], columns: list[str], headers: Optional[list[str]] = None) -> str:
    buf = io.StringIO()
    buf.write("﻿")
    w = _csv_safe.writer(buf)
    hdr = headers or [COLUMNS[c][0] for c in columns]
    w.writerow(hdr + (["Byte"] if "size" in columns else []))
    for r in rows:
        line = [_cell(c, r) for c in columns]
        if "size" in columns:
            line.append(r.get("size") if r.get("size") is not None else "")
        w.writerow(line)
    return buf.getvalue()


def to_pdf(rows: list[dict], columns: list[str], *, brand: dict, group: str = "none",
           headers: Optional[list[str]] = None, subtitle: str = "", labels: Optional[dict] = None,
           font: str = "helvetica") -> bytes:
    L = {"kind": "Report asset", "title": "Report asset", "date": "Data", "count": "Asset",
         "total": "Dimensione totale", "checksum": "Con checksum", "files": "file",
         "page": "Pagina", "of": "di", "none": "—"}
    L.update(labels or {})
    buf = io.BytesIO()
    doc = swiss_doc(buf, title=L["title"], brand=brand, landscape_=len(columns) > 6)
    W = usable_width(doc)
    total = sum(r["size"] or 0 for r in rows)
    with_ck = sum(1 for r in rows if r["checksum"])
    meta = [(L["date"], datetime.now().strftime("%d/%m/%Y %H:%M")),
            (L["count"], str(len(rows))),
            (L["total"], fmt_size(total)),
            (L["checksum"], f"{with_ck}/{len(rows)}")]
    sty = make_styles(font)
    story = header_block(doc, brand, kind=L["kind"], title=L["title"], subtitle=subtitle, meta=meta, sty=sty)

    hdr = headers or [COLUMNS[c][0] for c in columns]
    weights = [COLUMNS[c][1] for c in columns]
    widths = [W * w_ / sum(weights) for w_ in weights]
    num = {i for i, c in enumerate(columns) if COLUMNS[c][2]}

    def head_row():
        return [Paragraph(upper(h), sty["th_r" if i in num else "th"]) for i, h in enumerate(hdr)]

    def body_row(r):
        cells = []
        for i, c in enumerate(columns):
            txt = x(_cell(c, r))
            if COLUMNS[c][3]:
                cells.append(Paragraph(txt, sty["mono"]))
            elif c == "name":
                cells.append(Paragraph(txt, sty["td_b"]))
            else:
                cells.append(Paragraph(txt, sty["td_r" if i in num else "td"]))
        return cells

    if group == "none":
        story.append(swiss_table([head_row()] + [body_row(r) for r in rows], widths, numeric_cols=num))
    else:
        key = {"folder": "folder", "project": "projects", "volume": "volume"}[group]
        groups: OrderedDict = OrderedDict()
        for r in sorted(rows, key=lambda r: ((r.get(key) or "~").lower(), r["name"].lower())):
            groups.setdefault(r.get(key) or L["none"], []).append(r)
        for gname, grows in groups.items():
            gsize = sum(r["size"] or 0 for r in grows)
            gh = Table([[Paragraph(x(gname), sty["h3"]),
                         Paragraph(f"{len(grows)} {x(L['files'])} · {fmt_size(gsize)}", sty["small_r"])]],
                       colWidths=[W * 0.75, W * 0.25])
            gh.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                                    ("ALIGN", (1, 0), (1, 0), "RIGHT"), ("VALIGN", (0, 0), (-1, -1), "BOTTOM")]))
            tbl = swiss_table([head_row()] + [body_row(r) for r in grows], widths, numeric_cols=num)
            story.append(KeepTogether([gh, Spacer(1, 1.5 * mm), tbl]) if len(grows) <= 12 else gh)
            if len(grows) > 12:
                story += [Spacer(1, 1.5 * mm), tbl]
            story.append(Spacer(1, 7 * mm))

    doc.build(story, canvasmaker=numbered_canvas(brand, L["title"], L["page"], L["of"], font=sty["_font"]))
    return buf.getvalue()


