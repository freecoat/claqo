"""Stile PDF comune "svizzero pulito" (v3.5.0-alpha.172.364).

Matteo: "tutti i pdf al momento sono orrendi". Decisione: stile svizzero —
molto bianco, un solo carattere (Helvetica), filetti sottili, il colore
dell'azienda solo come accento (una riga sotto il titolo), numeri allineati
a destra, testo monospazio solo per percorsi e checksum.

Usato prima dal report asset (media_report.py); poi da tutti i PDF.

    doc = swiss_doc(buf, title=..., brand=brand, landscape_=True)
    story = header_block(brand, kind="Report asset", title="…", meta=[(label, value), ...])
    story.append(swiss_table(data, widths, numeric_cols={4}))
    doc.build(story, canvasmaker=numbered_canvas(brand, "Report asset", labels))
"""
from __future__ import annotations

from pathlib import Path
from typing import Iterable, Optional, Sequence
from xml.sax.saxutils import escape as _esc

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas as _canvas
from reportlab.platypus import (Image, Paragraph, SimpleDocTemplate, Spacer, Table,
                                TableStyle)

INK = colors.HexColor("#111111")
INK2 = colors.HexColor("#444444")
MUTED = colors.HexColor("#8a8a8a")
RULE = colors.HexColor("#dedede")
MARGIN = 16 * mm
SANS, SANS_B, MONO = "Helvetica", "Helvetica-Bold", "Courier"


def x(s) -> str:
    return _esc("" if s is None else str(s))


def accent_of(brand: dict) -> colors.Color:
    try:
        return colors.HexColor((brand or {}).get("brand_color") or "#6272f5")
    except ValueError:
        return colors.HexColor("#6272f5")


# Caratteri disponibili (α.364, richiesta Matteo: "qualche variante font").
# File TTF liberi (licenza OFL) in app/fonts/, incorporati nel PDF: stesso
# risultato su Windows e Mac. Helvetica è interno a ReportLab (niente file).
# chiave -> (nome mostrato, regolare, grassetto, monospazio)
FONTS = {
    "helvetica": ("Svizzero — Helvetica", None, None, None),
    "plex": ("Tecnico — IBM Plex Sans", "IBMPlexSans-Regular.ttf", "IBMPlexSans-Bold.ttf", "IBMPlexMono-Regular.ttf"),
    "fira": ("Leggibile — Fira Sans", "FiraSans-Regular.ttf", "FiraSans-Bold.ttf", "FiraMono-Regular.ttf"),
    "lato": ("Morbido — Lato", "Lato-Regular.ttf", "Lato-Bold.ttf", "IBMPlexMono-Regular.ttf"),
    "serif": ("Classico — IBM Plex Serif", "IBMPlexSerif-Regular.ttf", "IBMPlexSerif-Bold.ttf", "IBMPlexMono-Regular.ttf"),
}
DEFAULT_FONT = "helvetica"
_FONT_DIR = Path(__file__).resolve().parents[1] / "fonts"
_CACHE: dict = {}


def font_names(key: str) -> tuple:
    """(regolare, grassetto, mono) registrati in ReportLab. Chiave sconosciuta
    o file mancante -> Helvetica, così un PDF esce sempre."""
    key = key if key in FONTS else DEFAULT_FONT
    _, reg, bold, mono = FONTS[key]
    if reg is None:
        return SANS, SANS_B, MONO
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    out = []
    for f in (reg, bold, mono):
        name = "claqo-" + f.rsplit(".", 1)[0]
        if name not in pdfmetrics.getRegisteredFontNames():
            try:
                pdfmetrics.registerFont(TTFont(name, str(_FONT_DIR / f)))
            except Exception:
                return SANS, SANS_B, MONO
        out.append(name)
    # <b> nei Paragraph usa la famiglia: regolare -> grassetto
    pdfmetrics.registerFontFamily(out[0], normal=out[0], bold=out[1], italic=out[0], boldItalic=out[1])
    return tuple(out)


def make_styles(key: str = DEFAULT_FONT) -> dict:
    """Stili del documento per il carattere scelto (in cache per chiave)."""
    key = key if key in FONTS else DEFAULT_FONT
    if key in _CACHE:
        return _CACHE[key]
    R, B, M = font_names(key)
    serif = key == "serif"
    sty = {
        "_font": R,
        "kind": ParagraphStyle("kind", fontName=B, fontSize=7, leading=9, textColor=MUTED, alignment=TA_RIGHT),
        "title": ParagraphStyle("title", fontName=B, fontSize=20 if not serif else 21, leading=25, textColor=INK),
        "sub": ParagraphStyle("sub", fontName=R, fontSize=9, leading=12, textColor=INK2),
        "label": ParagraphStyle("label", fontName=B, fontSize=6.3, leading=8, textColor=MUTED),
        "value": ParagraphStyle("value", fontName=R, fontSize=9, leading=11.5, textColor=INK),
        "h2": ParagraphStyle("h2", fontName=B, fontSize=10.5, leading=13, textColor=INK, spaceBefore=4, spaceAfter=4),
        "h3": ParagraphStyle("h3", fontName=B, fontSize=8.5, leading=11, textColor=INK),
        "th": ParagraphStyle("th", fontName=B, fontSize=6.3, leading=8, textColor=MUTED),
        "th_r": ParagraphStyle("th_r", fontName=B, fontSize=6.3, leading=8, textColor=MUTED, alignment=TA_RIGHT),
        "td": ParagraphStyle("td", fontName=R, fontSize=7.6, leading=9.6, textColor=INK),
        "td_r": ParagraphStyle("td_r", fontName=R, fontSize=7.6, leading=9.6, textColor=INK, alignment=TA_RIGHT),
        "td_b": ParagraphStyle("td_b", fontName=B, fontSize=7.6, leading=9.6, textColor=INK),
        "mono": ParagraphStyle("mono", fontName=M, fontSize=6.8, leading=8.8, textColor=INK2),
        "small": ParagraphStyle("small", fontName=R, fontSize=7, leading=9, textColor=MUTED),
        "small_r": ParagraphStyle("small_r", fontName=R, fontSize=7, leading=9, textColor=MUTED, alignment=TA_RIGHT),
    }
    _CACHE[key] = sty
    return sty


STY = make_styles(DEFAULT_FONT)


def upper(s: str) -> str:
    """Etichette in maiuscolo con un filo di spaziatura (stile svizzero)."""
    return x((s or "").upper())


def swiss_doc(buf, *, title: str, brand: dict, landscape_: bool = False) -> SimpleDocTemplate:
    size = landscape(A4) if landscape_ else A4
    # il Frame di SimpleDocTemplate ha 6pt di padding interno: si compensa
    # sui margini così testo, tabelle e piè di pagina stanno sulla stessa riga.
    return SimpleDocTemplate(buf, pagesize=size, leftMargin=MARGIN - 6, rightMargin=MARGIN - 6,
                             topMargin=14 * mm, bottomMargin=16 * mm,
                             title=title, author=(brand or {}).get("name") or "Claqo")


def usable_width(doc) -> float:
    return doc.pagesize[0] - doc.leftMargin - doc.rightMargin - 12


def header_block(doc, brand: dict, *, kind: str, title: str, subtitle: str = "",
                 meta: Sequence[tuple] = (), sty: Optional[dict] = None,
                 title_html: Optional[str] = None) -> list:
    """Testata: logo (o nome azienda) a sinistra, tipo documento a destra;
    titolo grande; una sola riga di colore; riga di dati chiave.
    title_html: titolo già in markup ReportLab (testi già escapati)."""
    sty = sty or STY
    W = usable_width(doc)
    logo = (brand or {}).get("logo_path")
    left = None
    if logo:
        try:
            from reportlab.lib.utils import ImageReader
            iw, ih = ImageReader(str(logo)).getSize()
            h = 9 * mm
            left = Image(str(logo), width=min(h * iw / ih, 55 * mm), height=h)
        except Exception:
            left = None
    if left is None:
        left = Paragraph(f"<b>{x((brand or {}).get('name') or 'Claqo')}</b>", sty["value"])
    top = Table([[left, Paragraph(upper(kind), sty["kind"])]], colWidths=[W * 0.6, W * 0.4])
    top.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                             ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                             ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 0)]))
    out = [top, Spacer(1, 11 * mm), Paragraph(title_html if title_html is not None else x(title), sty["title"])]
    if subtitle:
        out += [Spacer(1, 1.5 * mm), Paragraph(x(subtitle), sty["sub"])]
    bar = Table([[""]], colWidths=[22 * mm], rowHeights=[1.6])
    bar.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), accent_of(brand)),
                             ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0)]))
    bar.hAlign = "LEFT"
    out += [Spacer(1, 4 * mm), bar, Spacer(1, 6 * mm)]
    if meta:
        cells = [[Paragraph(upper(k), sty["label"]) for k, _ in meta],
                 [v if hasattr(v, "wrap") else Paragraph(x(v), sty["value"]) for _, v in meta]]
        n = len(meta)
        mt = Table(cells, colWidths=[W / n] * n)
        mt.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                                ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 1.5),
                                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                                ("LINEABOVE", (0, 0), (-1, 0), 0.4, RULE), ("TOPPADDING", (0, 0), (-1, 0), 5)]))
        out += [mt, Spacer(1, 8 * mm)]
    return out


def swiss_table(data: list, widths: Sequence[float], *, numeric_cols: Iterable[int] = (),
                repeat: int = 1) -> Table:
    """Tabella: intestazione piccola grigia, filetto nero sotto, righe separate
    da filetti chiari, niente sfondi. `data` già fatto di Paragraph."""
    t = Table(data, colWidths=list(widths), repeatRows=repeat)
    st = [
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("LINEBELOW", (0, 0), (-1, repeat - 1), 0.75, INK),
        ("LINEBELOW", (0, repeat), (-1, -1), 0.25, RULE),
        ("BOTTOMPADDING", (0, 0), (-1, repeat - 1), 5),
    ]
    for c in numeric_cols:
        st.append(("ALIGN", (c, 0), (c, -1), "RIGHT"))
    t.setStyle(TableStyle(st))
    return t


def numbered_canvas(brand: dict, doc_title: str, page_word: str = "Pagina", of_word: str = "di",
                    font: str = SANS):
    """Canvas con piè di pagina "Azienda · Titolo" e "Pagina N di M"."""
    footer_left = f"{(brand or {}).get('name') or 'Claqo'} · {doc_title}"

    class _C(_canvas.Canvas):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            self._saved = []

        def showPage(self):
            self._saved.append(dict(self.__dict__))
            self._startPage()

        def save(self):
            n = len(self._saved)
            for st in self._saved:
                self.__dict__.update(st)
                w, _ = self._pagesize
                self.saveState()
                self.setStrokeColor(RULE)
                self.setLineWidth(0.4)
                self.line(MARGIN, 11 * mm, w - MARGIN, 11 * mm)
                self.setFont(font, 6.8)
                self.setFillColor(MUTED)
                self.drawString(MARGIN, 7 * mm, footer_left)
                self.drawRightString(w - MARGIN, 7 * mm, f"{page_word} {self._pageNumber} {of_word} {n}")
                self.restoreState()
                super().showPage()
            super().save()

    return _C


def fmt_size(b: Optional[int]) -> str:
    if b is None or b == "":
        return "—"
    n, i, u = float(b), 0, ["B", "KB", "MB", "GB", "TB"]
    while n >= 1024 and i < len(u) - 1:
        n /= 1024
        i += 1
    return f"{n:.0f} {u[i]}" if i == 0 else f"{n:.1f} {u[i]}".replace(".", ",")


def fmt_duration(sec: Optional[float]) -> str:
    if not sec:
        return "—"
    s = int(round(sec))
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"
