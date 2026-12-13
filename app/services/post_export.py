"""Post Monitor v2 — F6: export Excel e PDF (v3.5.0-alpha.172.328).

- Lavagna in Excel: righe settimane × colonne progetti (come il Google Sheet),
  cella colorata con il colore della prima fase, riga di oggi evidenziata,
  intestazioni bloccate.
- Viste F5 in Excel: un foglio per Sale, Personale, Audio.
- Lavagna in PDF: A3 orizzontale, a blocchi di colonne, intestazione ripetuta.
- Scheda progetto in PDF: dati della scheda (senza importi né fatturazione),
  persone, fasi settimana per settimana.

Tutti i testi passano da `csv_safe.safe_cell` (niente formule iniettate).
Nessun importo: chi riceve l'export non deve vedere preventivi o fatture.
"""
from __future__ import annotations

import io
from datetime import date
from typing import Optional
from xml.sax.saxutils import escape

from app.services.csv_safe import safe_cell

_WEEKDAY_FMT = "DD/MM/YY"
ROLE_LABELS = {"colorist": "Colorist", "mixer": "Re-recording mixer", "post_spv": "Post SPV",
               "producer_v": "Producer V", "producer_a": "Producer A"}
TRI = {"yes": "Sì", "no": "No", "unknown": "?"}


def _hex(c, default="FFFFFF"):
    c = (c or "").lstrip("#")
    return c.upper() if len(c) == 6 else default


def _phase_colors(board: dict) -> dict:
    return {p["name"]: p["color"] for p in board.get("phases", [])}


def _cell_color(cell: dict, colors: dict):
    for t in cell.get("tokens", []):
        if t.get("phase") and colors.get(t["phase"]):
            return colors[t["phase"]]
    return None


def _fmt_week(iso: str) -> str:
    d = date.fromisoformat(iso)
    return d.strftime("%d/%m/%y")


# ── Excel ────────────────────────────────────────────────────

def _wb():
    from openpyxl import Workbook
    wb = Workbook()
    wb.remove(wb.active)
    return wb


def _styles():
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    thin = Side(style="thin", color="D0D0D0")
    return {"bold": Font(bold=True), "head": PatternFill("solid", fgColor="E8EAF6"),
            "today": PatternFill("solid", fgColor="FFF59D"), "wrap": Alignment(wrap_text=True, vertical="top"),
            "center": Alignment(horizontal="center", vertical="center", wrap_text=True),
            "border": Border(left=thin, right=thin, top=thin, bottom=thin), "fill": PatternFill, "font": Font}


def _sheet_board(wb, board: dict):
    from openpyxl.utils import get_column_letter
    st = _styles()
    ws = wb.create_sheet("Lavagna")
    colors = _phase_colors(board)
    projects = board.get("projects", [])
    heads = [("Codice", "code"), ("Titolo", "title"), ("Cliente", "client"), ("Tipo lav.", None)]
    for r, (lab, key) in enumerate(heads, start=1):
        c = ws.cell(row=r, column=1, value=lab)
        c.font, c.fill = st["bold"], st["head"]
        for j, p in enumerate(projects, start=2):
            v = p.get(key) if key else (p.get("sheet") or {}).get("work_type")
            cc = ws.cell(row=r, column=j, value=safe_cell(v or ""))
            cc.fill, cc.alignment, cc.border = st["head"], st["center"], st["border"]
            if r <= 2:
                cc.font = st["bold"]
    row0 = len(heads) + 1
    for i, wk in enumerate(board.get("weeks", [])):
        r = row0 + i
        c = ws.cell(row=r, column=1, value=date.fromisoformat(wk))
        c.number_format = _WEEKDAY_FMT
        c.font = st["bold"]
        if wk == board.get("today_week"):
            c.fill = st["today"]
        for j, p in enumerate(projects, start=2):
            cell = (p.get("cells") or {}).get(wk)
            if not cell or not cell.get("tokens"):
                continue
            cc = ws.cell(row=r, column=j, value=safe_cell(cell.get("text") or ""))
            cc.alignment, cc.border = st["center"], st["border"]
            col = _cell_color(cell, colors)
            if col:
                cc.fill = st["fill"]("solid", fgColor=_hex(col))
            if any(t.get("forecast") for t in cell["tokens"]):
                cc.font = st["font"](italic=True, color="555555")
    ws.column_dimensions["A"].width = 11
    for j in range(2, len(projects) + 2):
        ws.column_dimensions[get_column_letter(j)].width = 18
    ws.row_dimensions[2].height = 30
    ws.freeze_panes = ws.cell(row=row0, column=2)
    # legenda fasi
    lg = wb.create_sheet("Fasi")
    for k, h in enumerate(("Fase", "Codice", "Reparto", "Fatturazione", "Descrizione"), start=1):
        c = lg.cell(row=1, column=k, value=h)
        c.font, c.fill = st["bold"], st["head"]
    for i, ph in enumerate(board.get("phases", []), start=2):
        c = lg.cell(row=i, column=1, value=safe_cell(ph["name"]))
        c.fill = st["fill"]("solid", fgColor=_hex(ph.get("color")))
        for k, key in enumerate(("code", "department", "billing", "description"), start=2):
            lg.cell(row=i, column=k, value=safe_cell(ph.get(key) or ""))
    lg.column_dimensions["A"].width = 18
    lg.column_dimensions["E"].width = 40


def _sheet_rooms(wb, rooms: dict):
    st = _styles()
    ws = wb.create_sheet("Sale")
    cols = ("useful", "worked", "holiday_worked", "holidays", "maintenance", "lost", "free", "occupancy")
    labels = ("Giorni utili", "Lavorati", "Festivi lavorati", "Festività", "Manutenzione", "Persi", "Liberi",
              "Occupazione %")
    ws.cell(row=1, column=1, value=f"Sale {rooms.get('year')}").font = st["bold"]
    ws.cell(row=2, column=3, value="Gennaio - Giugno").font = st["bold"]
    ws.cell(row=2, column=3 + len(cols), value="Luglio - Dicembre").font = st["bold"]
    ws.cell(row=3, column=1, value="Reparto").font = st["bold"]
    ws.cell(row=3, column=2, value="Sala").font = st["bold"]
    for s in range(2):
        for k, lab in enumerate(labels):
            c = ws.cell(row=3, column=3 + s * len(cols) + k, value=lab)
            c.font, c.fill, c.alignment = st["bold"], st["head"], st["center"]
    for i, r in enumerate(rooms.get("rooms", []), start=4):
        ws.cell(row=i, column=1, value=safe_cell(r.get("department") or ""))
        ws.cell(row=i, column=2, value=safe_cell(r["name"])).font = st["bold"]
        for s, key in enumerate(("H1", "H2")):
            for k, col in enumerate(cols):
                ws.cell(row=i, column=3 + s * len(cols) + k, value=r["semesters"][key][col])
    ws.column_dimensions["A"].width = 16
    ws.column_dimensions["B"].width = 26
    ws.freeze_panes = "C4"


def _sheet_people(wb, people: dict):
    from openpyxl.utils import get_column_letter
    st = _styles()
    ws = wb.create_sheet("Personale")
    weeks = people.get("weeks", [])
    ws.cell(row=1, column=1, value="Reparto").font = st["bold"]
    ws.cell(row=1, column=2, value="Persona").font = st["bold"]
    for j, wk in enumerate(weeks, start=3):
        c = ws.cell(row=1, column=j, value=date.fromisoformat(wk))
        c.number_format, c.font, c.fill, c.alignment = _WEEKDAY_FMT, st["bold"], st["head"], st["center"]
        if wk == people.get("today_week"):
            c.fill = st["today"]
    r = 2
    for p in people.get("people", []):
        if not p.get("active"):
            continue
        ws.cell(row=r, column=1, value=safe_cell(p.get("department") or ""))
        ws.cell(row=r, column=2, value=safe_cell(p["name"] + (" (freelance)" if p.get("freelance") else ""))).font = st["bold"]
        for j, wk in enumerate(weeks, start=3):
            items = p["cells"].get(wk) or []
            if not items:
                continue
            txt = "\n".join(f"{x['label']} ({x['days']}g)" for x in items)
            c = ws.cell(row=r, column=j, value=safe_cell(txt))
            c.alignment, c.border = st["wrap"], st["border"]
            col = next((x["color"] for x in items if x.get("color")), None)
            if col:
                c.fill = st["fill"]("solid", fgColor=_hex(col))
            elif items[0]["kind"] == "absence":
                c.fill = st["fill"]("solid", fgColor="EEEEEE")
        r += 1
    ws.column_dimensions["A"].width = 16
    ws.column_dimensions["B"].width = 24
    for j in range(3, len(weeks) + 3):
        ws.column_dimensions[get_column_letter(j)].width = 20
    ws.freeze_panes = "C2"


def _sheet_audio(wb, audio: dict):
    st = _styles()
    ws = wb.create_sheet("Audio")
    rooms = audio.get("rooms", [])
    heads = ["Codice", "Titolo", "Tipo", "Inizio mix", "Fine mix", "Produzione", "Regia", "Mixer", "Post SPV"] + \
            [f"Turni {r}" for r in rooms]
    for k, h in enumerate(heads, start=1):
        c = ws.cell(row=1, column=k, value=safe_cell(h))
        c.font, c.fill, c.alignment = st["bold"], st["head"], st["center"]
    for i, p in enumerate(audio.get("projects", []), start=2):
        vals = [p.get("code"), p.get("title"), p.get("project_type"),
                date.fromisoformat(p["mix_start"]) if p.get("mix_start") else None,
                date.fromisoformat(p["mix_end"]) if p.get("mix_end") else None,
                p.get("client"), p.get("director"), ", ".join(p.get("mixer") or []),
                ", ".join(p.get("post_spv") or [])] + [p["rooms"].get(r) or None for r in rooms]
        for k, v in enumerate(vals, start=1):
            c = ws.cell(row=i, column=k, value=safe_cell(v) if isinstance(v, str) else v)
            if isinstance(v, date):
                c.number_format = _WEEKDAY_FMT
    tot = len(audio.get("projects", [])) + 2
    if rooms:
        ws.cell(row=tot, column=1, value="Totale").font = st["bold"]
        for k, r in enumerate(rooms, start=10):
            ws.cell(row=tot, column=k, value=audio["totals"].get(r, 0)).font = st["bold"]
    for col, w in zip("ABCDEFGHI", (14, 30, 14, 11, 11, 22, 20, 22, 18)):
        ws.column_dimensions[col].width = w
    ws.freeze_panes = "C2"


def _save(wb) -> bytes:
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def board_xlsx(board: dict) -> bytes:
    wb = _wb()
    _sheet_board(wb, board)
    return _save(wb)


def views_xlsx(rooms: dict, people: dict, audio: dict) -> bytes:
    wb = _wb()
    _sheet_rooms(wb, rooms)
    _sheet_people(wb, people)
    _sheet_audio(wb, audio)
    return _save(wb)


# ── PDF ──────────────────────────────────────────────────────
# v3.5.0-alpha.172.365 — stile comune "svizzero pulito" (pdf_style.py) con il
# carattere e il colore dell'azienda. I colori delle fasi restano: sono dati.

def _p(text, style):
    from reportlab.platypus import Paragraph
    return Paragraph(escape(str(text or "")).replace("\n", "<br/>"), style)


def _brand(brand: Optional[dict]) -> dict:
    """Branding con logo verificato (un logo rovinato non deve far fallire il PDF)."""
    b = dict(brand or {})
    if b.get("logo_path"):
        try:
            from PIL import Image as _PIL
            with _PIL.open(b["logo_path"]) as _im:
                _im.verify()
        except Exception:
            b["logo_path"] = None
    return b


def board_pdf(board: dict, *, title: str = "Post Monitor", per_page: int = 12,
              brand: Optional[dict] = None) -> bytes:
    from reportlab.lib import colors as rl
    from reportlab.lib.pagesizes import A3, landscape
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import PageBreak, SimpleDocTemplate, Table, TableStyle
    from app.services.pdf_style import (INK, MARGIN, RULE, accent_of, header_block, make_styles,
                                        numbered_canvas)

    b = _brand(brand)
    sty = make_styles(b.get("pdf_font") or "helvetica")
    R, B = sty["_font"], sty["td_b"].fontName
    acc = accent_of(b)
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=landscape(A3), leftMargin=MARGIN - 6, rightMargin=MARGIN - 6,
                            topMargin=12 * mm, bottomMargin=16 * mm, title=title, author=b.get("name") or "Claqo")
    cell = ParagraphStyle("c", fontName=R, fontSize=6, leading=7.2, alignment=1)
    head = ParagraphStyle("h", fontName=B, fontSize=6.5, leading=7.8, alignment=1)
    wk_st = ParagraphStyle("w", fontName=B, fontSize=6.3, leading=7.5, textColor=rl.HexColor("#8a8a8a"))
    today_st = ParagraphStyle("wt", parent=wk_st, textColor=acc)
    colors = _phase_colors(board)
    projects = board.get("projects", [])
    weeks = board.get("weeks", [])
    story = []
    chunks = [projects[i:i + per_page] for i in range(0, len(projects), per_page)] or [[]]
    width = doc.pagesize[0] - doc.leftMargin - doc.rightMargin - 12
    span = f"{_fmt_week(weeks[0]) if weeks else ''} → {_fmt_week(weeks[-1]) if weeks else ''}"
    for n, chunk in enumerate(chunks):
        if n:
            story.append(PageBreak())
        sub = span + (f"  ·  {n + 1}/{len(chunks)}" if len(chunks) > 1 else "")
        story.extend(header_block(doc, b, kind="Lavagna post-produzione", title=title, subtitle=sub, sty=sty))
        data = [[_p("", head)] + [_p(f"{p.get('code') or ''}\n{p.get('title') or ''}", head) for p in chunk],
                [_p("", cell)] + [_p(f"{p.get('client') or ''}\n{(p.get('sheet') or {}).get('work_type') or ''}", cell)
                                  for p in chunk]]
        style = [("LINEBELOW", (0, 1), (-1, 1), 0.75, INK),
                 ("LINEBELOW", (0, 2), (-1, -1), 0.25, RULE),
                 ("LINEAFTER", (0, 0), (-2, -1), 0.25, RULE),
                 ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                 ("LEFTPADDING", (0, 0), (0, -1), 0),
                 ("TOPPADDING", (0, 0), (-1, -1), 2.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5)]
        for i, wk in enumerate(weeks):
            is_today = wk == board.get("today_week")
            row = [_p(_fmt_week(wk) + ("  ●" if is_today else ""), today_st if is_today else wk_st)]
            for j, p in enumerate(chunk, start=1):
                c = (p.get("cells") or {}).get(wk)
                row.append(_p(c.get("text") if c else "", cell))
                col = _cell_color(c, colors) if c else None
                if col:
                    style.append(("BACKGROUND", (j, i + 2), (j, i + 2), rl.HexColor("#" + _hex(col))))
            if is_today:
                style.append(("LINEABOVE", (0, i + 2), (-1, i + 2), 0.9, acc))
                style.append(("LINEBELOW", (0, i + 2), (-1, i + 2), 0.9, acc))
            data.append(row)
        first = 20 * mm
        other = (width - first) / max(1, len(chunk)) if chunk else width - first
        t = Table(data, colWidths=[first] + [min(other, 40 * mm)] * len(chunk), repeatRows=2)
        t.hAlign = "LEFT"
        t.setStyle(TableStyle(style))
        story.append(t)
    doc.build(story, canvasmaker=numbered_canvas(b, title, font=R))
    return buf.getvalue()


def project_pdf(sheet: dict, project: dict, cells: dict, phases: list,
                brand: Optional[dict] = None) -> bytes:
    """sheet: get_sheet(show_money=False); project: project_info; cells: {week: cell}."""
    from reportlab.lib import colors as rl
    from reportlab.lib.units import mm
    from reportlab.platypus import Spacer, Table, TableStyle
    from app.services.pdf_style import (INK, RULE, header_block, make_styles, numbered_canvas,
                                        swiss_doc, usable_width)

    b = _brand(brand)
    sty = make_styles(b.get("pdf_font") or "helvetica")
    buf = io.BytesIO()
    doc_title = f"{project.get('code') or ''} {project.get('title') or ''}".strip()
    doc = swiss_doc(buf, title=doc_title, brand=b)
    W = usable_width(doc)
    shoot = " → ".join(x for x in (project.get("shoot_start"), project.get("shoot_end")) if x)
    story = header_block(doc, b, kind="Scheda progetto", title=project.get("code") or "",
                         subtitle=project.get("title") or "", sty=sty,
                         meta=[("Cliente", project.get("client") or "—"),
                               ("Inizio post", project.get("post_start") or "—"),
                               ("Consegna", project.get("delivery_deadline") or "—")])

    def kv_table(rows):
        t = Table([[_p(k.upper(), sty["label"]), _p(v if v not in (None, "") else "—", sty["value"])] for k, v in rows],
                  colWidths=[W * 0.24, W * 0.76])
        t.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, -1), 0.25, RULE), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                               ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                               ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]))
        return t

    story.append(kv_table([
        ("Tipo lavorazione", sheet.get("work_type")),
        ("Tipo progetto", sheet.get("project_type")),
        ("Regia", sheet.get("director")), ("DOP", sheet.get("dop")),
        ("Riprese", shoot),
        ("PO", f"{TRI.get(sheet.get('po_status'), '?')} {sheet.get('po_number') or ''}".strip()),
        ("Accordo", f"{TRI.get(sheet.get('agreement_status'), '?')} {sheet.get('agreement_signed_at') or ''}".strip()),
        ("PAWS", TRI.get(sheet.get("paws_status"), "?")),
        ("Piano di post", TRI.get(sheet.get("post_plan_status"), "?")),
    ]))
    people = sheet.get("people") or {}
    if any(people.values()):
        story += [Spacer(1, 7 * mm), _p("Persone", sty["h2"]),
                  kv_table([(ROLE_LABELS.get(r, r), ", ".join(x["label"] for x in people.get(r) or []))
                            for r in ROLE_LABELS if people.get(r)])]
    if sheet.get("notes"):
        story += [Spacer(1, 7 * mm), _p("Note", sty["h2"]), _p(sheet["notes"], sty["value"])]
    story += [Spacer(1, 7 * mm), _p("Fasi per settimana", sty["h2"])]
    colors = {p["name"]: p["color"] for p in phases}
    weeks = sorted(k for k, v in cells.items() if v.get("tokens"))
    if not weeks:
        story.append(_p("Nessuna fase in lavagna.", sty["small"]))
    else:
        rows = [[_p("SETTIMANA", sty["th"]), _p("FASI", sty["th"]), _p("ORIGINE", sty["th"])]]
        style = [("LINEBELOW", (0, 0), (-1, 0), 0.75, INK), ("LINEBELOW", (0, 1), (-1, -1), 0.25, RULE),
                 ("VALIGN", (0, 0), (-1, -1), "TOP"),
                 ("LEFTPADDING", (0, 0), (0, -1), 0), ("RIGHTPADDING", (-1, 0), (-1, -1), 0),
                 ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]
        for i, wk in enumerate(weeks, start=1):
            c = cells[wk]
            rows.append([_p(_fmt_week(wk), sty["td_b"]), _p(c.get("text"), sty["td"]),
                         _p("da pianificazione" if c.get("source") == "auto" else "scritta a mano", sty["small"])])
            col = _cell_color(c, colors)
            if col:
                style.append(("BACKGROUND", (1, i), (1, i), rl.HexColor("#" + _hex(col))))
        ft = Table(rows, colWidths=[W * 0.16, W * 0.60, W * 0.24], repeatRows=1)
        ft.setStyle(TableStyle(style))
        story.append(ft)
    doc.build(story, canvasmaker=numbered_canvas(b, doc_title or "Scheda progetto", font=sty["_font"]))
    return buf.getvalue()
