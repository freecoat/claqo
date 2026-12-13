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
    photos: {asset_id: [{"path", "note"}]} — None = senza foto."""
    from xml.sax.saxutils import escape as x
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import (Image, KeepTogether, Paragraph, SimpleDocTemplate, Spacer,
                                    Table, TableStyle)

    L = labels(label_overrides)
    T = L["text"]
    brand = brand or {}
    accent = colors.HexColor(brand.get("brand_color") or "#6272f5")
    cols = [(k, h) for k, h in columns if k in COLUMNS] or [("id", "ID"), ("volume", "Volume")]
    pagesize = landscape(A4) if len(cols) > 6 else A4
    margin = 12 * mm
    usable = pagesize[0] - 2 * margin

    ss = getSampleStyleSheet()
    base = ParagraphStyle("b", parent=ss["Normal"], fontName="Helvetica", fontSize=8, leading=10)
    mono = ParagraphStyle("m", parent=base, fontName="Courier", fontSize=7.5)
    head = ParagraphStyle("h", parent=base, fontName="Helvetica-Bold", fontSize=7, leading=9,
                          textColor=colors.HexColor("#555555"))
    small = ParagraphStyle("s", parent=base, fontSize=7.5, leading=10, textColor=colors.HexColor("#555555"))
    title = ParagraphStyle("t", parent=base, fontName="Helvetica-Bold", fontSize=15, leading=19, textColor=accent)
    h2 = ParagraphStyle("h2", parent=base, fontName="Helvetica-Bold", fontSize=11, leading=14, spaceBefore=4)
    h3 = ParagraphStyle("h3", parent=base, fontName="Helvetica-Bold", fontSize=9, leading=12)

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=pagesize, leftMargin=margin, rightMargin=margin,
                            topMargin=margin, bottomMargin=14 * mm,
                            title=T["title"], author=brand.get("name") or "Claqo")
    el = []

    # ── testata: logo (o nome) + titolo, filtri, data, conteggio ──
    left = [Paragraph(x(T["title"]), title)]
    logo = brand.get("logo_path")
    if logo:
        try:
            from PIL import Image as _PIL
            with _PIL.open(logo) as _im:
                _im.verify()
            left.insert(0, Image(str(logo), width=38 * mm, height=14 * mm, kind="proportional", hAlign="LEFT"))
        except Exception:
            pass  # logo illeggibile: il PDF esce senza
    meta = [f"{x(T['generated'])} {datetime.now().strftime('%d/%m/%Y %H:%M')}",
            x(T["count"].replace("{n}", str(len(rows))))]
    if brand.get("name"):
        meta.insert(0, f"<b>{x(brand['name'])}</b>")
    el.append(Table([[left, Paragraph("<br/>".join(meta), ParagraphStyle("r", parent=small, alignment=2))]],
                    colWidths=[usable * 0.65, usable * 0.35],
                    style=[("VALIGN", (0, 0), (-1, -1), "BOTTOM"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                           ("RIGHTPADDING", (0, 0), (-1, -1), 0)]))
    if subtitle:
        el.append(Spacer(1, 1.5 * mm))
        el.append(Paragraph(x(subtitle), small))
    el.append(Spacer(1, 4 * mm))

    # ── tabella ──
    # larghezze dal contenuto: parola più lunga (non va spezzata) e testo tipico
    # della colonna; i testi lunghi (contenuto, note) prendono lo spazio che resta
    def _need(k, h):
        vals = [str(COLUMNS[k](a, L)) for a in rows[:300]]
        # intestazione in maiuscolo grassetto: conta un po' di più
        longest_word = max([len(w) for v in vals for w in v.split()] + [len(w) * 1.15 for w in h.split()] + [4])
        typical = sorted(len(v) for v in vals)[int(len(vals) * 0.9)] if vals else 0
        n = max(longest_word, min(typical, 60 if k in WIDE else 22), 4)
        return n * (1.2 if k in MONO else 1.0) + 3   # +3 = margini interni della cella
    weights = [_need(k, h) for k, h in cols]
    widths = [usable * w / sum(weights) for w in weights]
    data = [[Paragraph(x(h.upper()), head) for _, h in cols]]
    for a in rows:
        data.append([Paragraph(x(str(COLUMNS[k](a, L))).replace("\n", "<br/>"), mono if k in MONO else base)
                     for k, _ in cols])
    tbl = Table(data, colWidths=widths, repeatRows=1)
    tbl.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LINEBELOW", (0, 0), (-1, 0), 0.8, accent),
        ("LINEBELOW", (0, 1), (-1, -1), 0.25, colors.HexColor("#dddddd")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f6f7fb")]),
        ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4),
    ]))
    el.append(tbl)

    # ── foto: un blocco per supporto, miniature in griglia ──
    if photos is not None:
        with_photos = [a for a in rows if photos.get(a["id"])]
        if with_photos:
            el.append(Spacer(1, 8 * mm))
            photos_title = Paragraph(x(T["photos"]), h2)   # tenuto insieme al primo supporto
            cell = usable / PHOTOS_PER_ROW
            img_w = cell - 4 * mm
            for a in with_photos:
                head_txt = " · ".join(v for v in (a.get("label"), a.get("volume"), a.get("project_title")) if v)
                cells = []
                for ph in photos[a["id"]]:
                    th = _thumb(ph["path"])
                    if th is None:
                        cells.append(Paragraph(f"<font color='#999999'>{x(T['photo_unreadable'])}</font>", small))
                        continue
                    from reportlab.lib.utils import ImageReader
                    iw, ih = ImageReader(th).getSize()
                    th.seek(0)
                    h = min(img_w * ih / iw, 55 * mm)
                    w = h * iw / ih
                    parts = [Image(th, width=w, height=h)]
                    if ph.get("note"):
                        parts.append(Paragraph(x(ph["note"]), small))
                    cells.append(parts)
                grid = [cells[i:i + PHOTOS_PER_ROW] for i in range(0, len(cells), PHOTOS_PER_ROW)]
                grid[-1] += [""] * (PHOTOS_PER_ROW - len(grid[-1]))
                g = Table(grid, colWidths=[cell] * PHOTOS_PER_ROW,
                          style=[("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                                 ("BOTTOMPADDING", (0, 0), (-1, -1), 3 * mm)])
                block = [Paragraph(x(head_txt), h3), Spacer(1, 1.5 * mm), g]
                el.append(Spacer(1, 3 * mm))
                if photos_title is not None:   # titolo della sezione mai da solo a fondo pagina
                    block = [photos_title, Spacer(1, 2 * mm)] + block
                    photos_title = None
                # blocco breve: titolo e foto sulla stessa pagina; lungo: può spezzarsi
                el.extend([KeepTogether(block)] if len(grid) <= 2 else block)

    def footer(canvas, _doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 7)
        canvas.setFillColor(colors.HexColor("#888888"))
        canvas.drawString(margin, 8 * mm, f"{brand.get('name') or 'Claqo'} · {T['title']}")
        canvas.drawRightString(pagesize[0] - margin, 8 * mm, f"{T['page']} {_doc.page}")
        canvas.restoreState()

    doc.build(el, onFirstPage=footer, onLaterPages=footer)
    return buf.getvalue()
