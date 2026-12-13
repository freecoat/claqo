"""Export PDF dell'elenco supporti (v3.5.0-alpha.172.362).

Matteo: "esportare una lista assets in formato PDF con il contenuto a mia
scelta, incluse le foto, se presenti". L'utente sceglie le colonne
dall'elenco; il PDF contiene:
- testata con logo/nome dell'azienda, titolo, filtri attivi, data, numero;
- tabella con le colonne scelte, nell'ordine dell'elenco a schermo;
- facoltativo: per ogni supporto con foto, le miniature sotto la tabella.

Le etichette (intestazioni, stati, testi) arrivano già tradotte dalla pagina,
con i default italiani qui sotto. Pagina orizzontale oltre 6 colonne.
"""
from __future__ import annotations

import io
from datetime import datetime
from pathlib import Path
from typing import Optional

# chiave colonna → funzione che estrae il valore (riga serializzata dal router)
def _cap(gb) -> str:
    if not gb:
        return ""
    return f"{gb / 1000:.1f} TB".replace(".0 TB", " TB") if gb >= 1000 else f"{gb:g} GB"


def _date(v) -> str:
    if not v:
        return ""
    s = str(v)
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).strftime("%d/%m/%Y")
    except ValueError:
        return s[:10]


COLUMNS: dict[str, callable] = {
    "id": lambda a, L: a.get("label") or "",
    "kind": lambda a, L: L["kind"].get(a.get("kind") or "", (a.get("kind") or "").upper()),
    "prod": lambda a, L: a.get("client_name") or "",
    "project": lambda a, L: a.get("project_title") or "",
    "pcode": lambda a, L: a.get("project_code") or "",
    "volume": lambda a, L: a.get("volume") or "",
    "code": lambda a, L: a.get("barcode") or "",
    "content": lambda a, L: a.get("description") or "",
    "notes": lambda a, L: a.get("notes") or "",
    "sn": lambda a, L: a.get("serial_number") or "",
    "brand": lambda a, L: a.get("manufacturer") or "",
    "master": lambda a, L: a.get("master") or "",
    "box": lambda a, L: a.get("box") or "",
    "library": lambda a, L: a.get("library") or "",
    "shelf": lambda a, L: a.get("shelf") or "",
    "capacity": lambda a, L: _cap(a.get("capacity_gb")),
    "dep": lambda a, L: _date(a.get("deposited_at")),
    "dep_by": lambda a, L: a.get("deposited_by") or "",
    "loc": lambda a, L: (L["status"].get("out", "out") if a.get("archive_status") == "out"
                         else a.get("location_name") or L["text"]["unassigned"]),
    "status": lambda a, L: L["status"].get(a.get("archive_status") or "in_archive", a.get("archive_status") or ""),
}
# colonne di testo lungo: più spazio in tabella
WIDE = {"content", "notes", "project"}
MONO = {"id", "code", "sn", "pcode"}

DEFAULT_TEXT = {
    "title": "Elenco supporti",
    "generated": "Generato il",
    "count": "{n} supporti",
    "photos": "Foto dei supporti",
    "photo_unreadable": "foto non leggibile",
    "unassigned": "Da assegnare",
    "page": "Pagina",
    "of": "di",
}
DEFAULT_STATUS = {"in_archive": "In archivio", "to_return": "Da riconsegnare",
                  "in_use": "In uso", "out": "Uscito / riconsegnato"}
DEFAULT_KIND = {"raid": "RAID", "lto": "LTO", "hdd": "HDD", "ssd": "SSD", "cru": "CRU",
                "bluray": "Blu-Ray", "dvd": "DVD", "case": "Case", "card": "Card",
                "equipment": "Materiale", "other": "Altro"}

THUMB_PX = 900          # lato lungo delle miniature ricompresse (qualità di stampa sufficiente)
PHOTOS_PER_ROW = 4


def labels(overrides: Optional[dict]) -> dict:
    o = overrides or {}
    def merged(key, base):
        v = o.get(key)
        return {**base, **{k: str(x) for k, x in v.items()}} if isinstance(v, dict) else dict(base)
    return {"text": merged("text", DEFAULT_TEXT), "status": merged("status", DEFAULT_STATUS),
            "kind": merged("kind", DEFAULT_KIND)}


def _thumb(path: str) -> Optional[io.BytesIO]:
    """Foto ridotta e ricompressa in JPEG (PDF leggero); None se illeggibile
    (file mancante, formato non supportato come HEIC senza plugin)."""
    try:
        from PIL import Image as PIL, ImageOps
        p = Path(path)
        if not p.is_file():
            return None
        with PIL.open(p) as im:
            im = ImageOps.exif_transpose(im)
            im.thumbnail((THUMB_PX, THUMB_PX))
            if im.mode not in ("RGB", "L"):
                im = im.convert("RGB")
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=80, optimize=True)
            buf.seek(0)
            return buf
    except Exception:
        return None


def render_assets_pdf(rows: list[dict], columns: list[tuple[str, str]], *,
                      photos: Optional[dict[int, list[dict]]] = None,
                      brand: Optional[dict] = None, subtitle: str = "",
                      label_overrides: Optional[dict] = None) -> bytes:
    """rows: supporti serializzati (con project_*/client_name), già nell'ordine voluto.
    columns: [(chiave, intestazione)] con chiavi di COLUMNS.
    photos: {asset_id: [{"path", "note"}]} — None = senza foto.

    v3.5.0-alpha.172.365 — stile comune "svizzero pulito" (pdf_style.py) con
    il carattere e il colore dell'azienda; stessi contenuti di prima."""
    from xml.sax.saxutils import escape as x
    from reportlab.lib.units import mm
    from reportlab.platypus import Image, KeepTogether, Paragraph, Spacer, Table, TableStyle
    from app.services.pdf_style import (INK, RULE, header_block, make_styles, numbered_canvas,
                                        swiss_doc, usable_width)

    L = labels(label_overrides)
    T = L["text"]
    brand = dict(brand or {})
    logo = brand.get("logo_path")
    if logo:
        try:
            from PIL import Image as _PIL
            with _PIL.open(logo) as _im:
                _im.verify()
        except Exception:
            brand["logo_path"] = None  # logo illeggibile: il PDF esce senza
    sty = make_styles(brand.get("pdf_font") or "helvetica")
    cols = [(k, h) for k, h in columns if k in COLUMNS] or [("id", "ID"), ("volume", "Volume")]

    buf = io.BytesIO()
    doc = swiss_doc(buf, title=T["title"], brand=brand, landscape_=len(cols) > 6)
    usable = usable_width(doc)
    sub = " · ".join(v for v in (T["count"].replace("{n}", str(len(rows))), subtitle) if v)
    el = header_block(doc, brand, kind=f"{T['generated']} {datetime.now().strftime('%d/%m/%Y %H:%M')}",
                      title=T["title"], subtitle=sub, sty=sty)

    # ── tabella ──
    # larghezze dal contenuto: parola più lunga (non va spezzata) e testo tipico
    # della colonna; i testi lunghi (contenuto, note) prendono lo spazio che resta
    def _need(k, h):
        vals = [str(COLUMNS[k](a, L)) for a in rows[:300]]
        # intestazione in maiuscolo: conta un po' di più
        longest_word = max([len(w) for v in vals for w in v.split()] + [len(w) * 1.15 for w in h.split()] + [4])
        typical = sorted(len(v) for v in vals)[int(len(vals) * 0.9)] if vals else 0
        n = max(longest_word, min(typical, 60 if k in WIDE else 22), 4)
        return n * (1.2 if k in MONO else 1.0) + 3   # +3 = margini interni della cella
    weights = [_need(k, h) for k, h in cols]
    widths = [usable * w / sum(weights) for w in weights]
    data = [[Paragraph(x(h.upper()), sty["th"]) for _, h in cols]]
    for a in rows:
        data.append([Paragraph(x(str(COLUMNS[k](a, L))).replace("\n", "<br/>"), sty["mono"] if k in MONO else sty["td"])
                     for k, _ in cols])
    tbl = Table(data, colWidths=widths, repeatRows=1)
    tbl.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LINEBELOW", (0, 0), (-1, 0), 0.75, INK),
        ("LINEBELOW", (0, 1), (-1, -1), 0.25, RULE),
        ("TOPPADDING", (0, 0), (-1, -1), 3.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
        ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (-1, 0), (-1, -1), 0),
    ]))
    el.append(tbl)

    # ── foto: un blocco per supporto, miniature in griglia ──
    if photos is not None:
        with_photos = [a for a in rows if photos.get(a["id"])]
        if with_photos:
            el.append(Spacer(1, 10 * mm))
            photos_title = Paragraph(x(T["photos"]), sty["h2"])   # tenuto insieme al primo supporto
            cell = usable / PHOTOS_PER_ROW
            img_w = cell - 4 * mm
            for a in with_photos:
                head_txt = " · ".join(v for v in (a.get("label"), a.get("volume"), a.get("project_title")) if v)
                cells = []
                for ph in photos[a["id"]]:
                    th = _thumb(ph["path"])
                    if th is None:
                        cells.append(Paragraph(x(T["photo_unreadable"]), sty["small"]))
                        continue
                    from reportlab.lib.utils import ImageReader
                    iw, ih = ImageReader(th).getSize()
                    th.seek(0)
                    h = min(img_w * ih / iw, 55 * mm)
                    w = h * iw / ih
                    img = Image(th, width=w, height=h)
                    img.hAlign = "LEFT"
                    parts = [img]
                    if ph.get("note"):
                        parts += [Spacer(1, 1 * mm), Paragraph(x(ph["note"]), sty["small"])]
                    cells.append(parts)
                grid = [cells[i:i + PHOTOS_PER_ROW] for i in range(0, len(cells), PHOTOS_PER_ROW)]
                grid[-1] += [""] * (PHOTOS_PER_ROW - len(grid[-1]))
                g = Table(grid, colWidths=[cell] * PHOTOS_PER_ROW,
                          style=[("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                                 ("BOTTOMPADDING", (0, 0), (-1, -1), 3 * mm)])
                rule = Table([[Paragraph(x(head_txt), sty["h3"])]], colWidths=[usable],
                             style=[("LEFTPADDING", (0, 0), (-1, -1), 0), ("LINEABOVE", (0, 0), (-1, 0), 0.4, RULE),
                                    ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 0)])
                block = [rule, Spacer(1, 2.5 * mm), g]
                el.append(Spacer(1, 3 * mm))
                if photos_title is not None:   # titolo della sezione mai da solo a fondo pagina
                    block = [photos_title, Spacer(1, 2 * mm)] + block
                    photos_title = None
                # blocco breve: titolo e foto sulla stessa pagina; lungo: può spezzarsi
                el.extend([KeepTogether(block)] if len(grid) <= 2 else block)

    doc.build(el, canvasmaker=numbered_canvas(brand, T["title"], page_word=T["page"], of_word=T["of"],
                                              font=sty["_font"]))
    return buf.getvalue()
