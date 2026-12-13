"""
Claqo — pdf_export.py
Genera PDF fatture con ReportLab (compatibile Windows senza dipendenze native).
"""
from io import BytesIO
from datetime import date
from pathlib import Path
from xml.sax.saxutils import escape
from reportlab.lib.pagesizes import A4
from reportlab.lib import colors
from reportlab.lib.units import mm
from reportlab.platypus import (
    SimpleDocTemplate, Table, TableStyle, Paragraph,
    Spacer, HRFlowable, Image as RLImage,
)
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.enums import TA_RIGHT, TA_LEFT, TA_CENTER

# Palette Claqo
INDIGO  = colors.HexColor("#6272f5")
DARK    = colors.HexColor("#0f1117")
GRAY    = colors.HexColor("#9aa3bf")
LIGHT   = colors.HexColor("#f5f6fa")
WHITE   = colors.white
BLACK   = colors.HexColor("#1a1a2e")

_BASE_CURRENCY = "EUR"


def _money(v: float, sign: bool = False, sym: str = "€") -> str:
    """Formatta un importo come '€ 1.234,56'. Se sign=True, prefissa + per positivi."""
    if v is None:
        return ""
    s = f"{sym} {v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    if sign and v > 0:
        s = "+" + s
    return s


def _money_display(base_v: float, ccy: str, rate: float, sign: bool = False) -> str:
    """Formatta un importo convertito in valuta cliente.

    Se ccy == EUR (base) oppure rate <= 0, passa direttamente a _money.
    Altrimenti converte base_v / rate e usa il simbolo valuta.
    """
    from app.services.currency import to_display, symbol as ccy_symbol
    if not ccy or ccy.upper() == _BASE_CURRENCY or not rate or rate <= 0:
        return _money(base_v, sign=sign)
    display_v = to_display(base_v, rate)
    sym = ccy_symbol(ccy)
    return _money(display_v, sign=sign, sym=sym)


def _logo_flowable(logo_path, width=40*mm, height=18*mm):
    """Logo del tenant come Image ReportLab; None se assente o illeggibile."""
    if not logo_path:
        return None
    try:
        p = logo_path if isinstance(logo_path, Path) else Path(logo_path)
        if p.exists() and p.stat().st_size < 5_000_000:
            return RLImage(str(p), width=width, height=height, kind="proportional")
    except Exception:
        pass
    return None


def generate_invoice_pdf(invoice: dict, lines: list[dict], company: dict = None,
                         branding: dict = None) -> bytes:
    """
    Genera il PDF di una fattura e restituisce i bytes.

    Args:
        invoice: dizionario con i campi della fattura
        lines: lista di righe {description, quantity, unit_price, total}
        company: dati aziendali del mittente (opzionale)

    Returns:
        bytes del PDF generato

    v3.5.0-alpha.172.156 — Task 10 currency: se invoice['currency'] != EUR,
    tutti gli importi vengono convertiti base/fx_rate_to_base per la
    visualizzazione PDF, e un disclaimer legale è aggiunto in calce.
    Gli importi in DB restano in EUR (base). SDI XML non è toccato.
    """
    # ── Valuta display ────────────────────────────────────────
    ccy = (invoice.get("currency") or _BASE_CURRENCY).upper()
    rate = invoice.get("fx_rate_to_base") or 1.0
    is_foreign = ccy != _BASE_CURRENCY and rate > 0

    def _m(v: float, sign: bool = False) -> str:
        """Importo in valuta display (convertito se estera)."""
        return _money_display(v, ccy, rate, sign=sign)

    buf = BytesIO()
    doc = SimpleDocTemplate(
        buf, pagesize=A4,
        leftMargin=20*mm, rightMargin=20*mm,
        topMargin=20*mm, bottomMargin=20*mm,
    )

    styles = getSampleStyleSheet()
    story = []

    # α.172.352 — colore del tenant al posto dell'indaco fisso (variabile
    # locale: tutto il resto della funzione usa INDIGO senza modifiche)
    from app.services.branding import brand_hex
    branding = branding or {}
    INDIGO = colors.HexColor(brand_hex(branding))

    # ── Stili custom ──────────────────────────────────────────
    h1 = ParagraphStyle("h1", fontSize=22, textColor=INDIGO,
                        fontName="Helvetica-Bold", spaceAfter=2*mm)
    h2 = ParagraphStyle("h2", fontSize=11, textColor=BLACK,
                        fontName="Helvetica-Bold", spaceAfter=1*mm)
    body = ParagraphStyle("body", fontSize=9, textColor=BLACK,
                          fontName="Helvetica", leading=13)
    muted = ParagraphStyle("muted", fontSize=8, textColor=GRAY,
                           fontName="Helvetica", leading=12)
    right = ParagraphStyle("right", fontSize=9, textColor=BLACK,
                           fontName="Helvetica", alignment=TA_RIGHT)
    total_style = ParagraphStyle("total", fontSize=13, textColor=INDIGO,
                                 fontName="Helvetica-Bold", alignment=TA_RIGHT)

    # ── Header ────────────────────────────────────────────────
    # Testo dell'azienda escapato: va dentro il markup di Paragraph
    # (un "<img src=...>" o un "<" nel nome non devono diventare markup)
    company_name = escape(branding.get("name") or (company or {}).get("name") or "Claqo")
    company_info = escape(branding.get("info") or (company or {}).get("info") or "")
    logo_flow = _logo_flowable(branding.get("logo_path"))
    if logo_flow is not None:
        name_cell = Table([[logo_flow], [Paragraph(f"<b>{company_name}</b>", h1)]],
                          colWidths=[90*mm])
        name_cell.setStyle(TableStyle([
            ("LEFTPADDING", (0,0), (-1,-1), 0),
            ("RIGHTPADDING", (0,0), (-1,-1), 0),
            ("TOPPADDING", (0,0), (-1,-1), 0),
            ("BOTTOMPADDING", (0,0), (0,0), 2*mm),
        ]))
    else:
        name_cell = Paragraph(f"<b>{company_name}</b>", h1)

    header_data = [
        [name_cell,
         Paragraph("FATTURA", ParagraphStyle("inv_label", fontSize=28,
                   textColor=INDIGO, fontName="Helvetica-Bold", alignment=TA_RIGHT))],
        [Paragraph(company_info.replace("\n", "<br/>"), muted),
         Paragraph(
             f"<b>N° {invoice.get('number','—')}</b><br/>"
             f"Data: {invoice.get('issue_date','—')}<br/>"
             f"Scadenza: {invoice.get('due_date','—') or 'non specificata'}",
             ParagraphStyle("inv_meta", fontSize=9, textColor=BLACK,
                            fontName="Helvetica", alignment=TA_RIGHT, leading=14)
         )],
    ]
    header_table = Table(header_data, colWidths=[95*mm, 75*mm])
    header_table.setStyle(TableStyle([
        ("VALIGN", (0,0), (-1,-1), "TOP"),
        ("BOTTOMPADDING", (0,0), (-1,-1), 4*mm),
    ]))
    story.append(header_table)
    story.append(HRFlowable(width="100%", thickness=1, color=INDIGO, spaceAfter=4*mm))

    # ── Dati cliente ──────────────────────────────────────────
    client_name = invoice.get("client_name", "—")
    client_info = invoice.get("client_info", "")
    story.append(Paragraph("Destinatario", muted))
    story.append(Paragraph(f"<b>{client_name}</b>", h2))
    if client_info:
        story.append(Paragraph(client_info, body))
    story.append(Spacer(1, 6*mm))

    # ── Righe fattura ──────────────────────────────────────────
    col_w = [85*mm, 20*mm, 30*mm, 35*mm]
    table_data = [[
        Paragraph("<b>Descrizione</b>", ParagraphStyle("th", fontSize=8, fontName="Helvetica-Bold", textColor=WHITE)),
        Paragraph("<b>Q.tà</b>",        ParagraphStyle("th", fontSize=8, fontName="Helvetica-Bold", textColor=WHITE, alignment=TA_RIGHT)),
        Paragraph("<b>Prezzo unit.</b>", ParagraphStyle("th", fontSize=8, fontName="Helvetica-Bold", textColor=WHITE, alignment=TA_RIGHT)),
        Paragraph("<b>Totale</b>",       ParagraphStyle("th", fontSize=8, fontName="Helvetica-Bold", textColor=WHITE, alignment=TA_RIGHT)),
    ]]

    for line in lines:
        table_data.append([
            Paragraph(str(line.get("description", "")), body),
            Paragraph(str(line.get("quantity", 1)),     right),
            Paragraph(_m(line.get("unit_price") or 0),  right),
            Paragraph(_m(line.get("total") or 0),        right),
        ])

    line_table = Table(table_data, colWidths=col_w, repeatRows=1)
    line_table.setStyle(TableStyle([
        ("BACKGROUND",    (0,0), (-1,0), INDIGO),
        ("ROWBACKGROUNDS",(0,1), (-1,-1), [WHITE, LIGHT]),
        ("GRID",          (0,0), (-1,-1), 0.3, colors.HexColor("#e0e3f0")),
        ("TOPPADDING",    (0,0), (-1,-1), 3*mm),
        ("BOTTOMPADDING", (0,0), (-1,-1), 3*mm),
        ("LEFTPADDING",   (0,0), (-1,-1), 2*mm),
        ("RIGHTPADDING",  (0,0), (-1,-1), 2*mm),
        ("VALIGN",        (0,0), (-1,-1), "MIDDLE"),
    ]))
    story.append(line_table)
    story.append(Spacer(1, 5*mm))

    # ── Totali ────────────────────────────────────────────────
    # v3.5.0-alpha.112 — autorevole: ricalcola subtotal da Σ lines per
    # evitare drift fattura-stampata vs lista/report (Matteo P7).
    # invoice.subtotal/total stored sono solo fallback se lines vuote.
    lines_sum = round(sum((l.get("total") or 0) for l in lines), 2)
    stored_subtotal = invoice.get("subtotal", 0) or 0
    subtotal = lines_sum if lines_sum > 0 else stored_subtotal
    vat_rate = invoice.get("vat_rate", 22)
    vat_amt  = round(subtotal * vat_rate / 100, 2)
    total    = round(subtotal + vat_amt, 2)

    totals_data = [
        ["", "Imponibile:",  _m(subtotal)],
        ["", f"IVA {vat_rate}%:", _m(vat_amt)],
        ["", "TOTALE:",      _m(total)],
    ]
    totals_table = Table(totals_data, colWidths=[100*mm, 40*mm, 30*mm])
    totals_table.setStyle(TableStyle([
        ("ALIGN",        (1,0), (-1,-1), "RIGHT"),
        ("FONTNAME",     (1,2), (-1,2), "Helvetica-Bold"),
        ("FONTSIZE",     (1,2), (-1,2), 11),
        ("TEXTCOLOR",    (1,2), (-1,2), INDIGO),
        ("TOPPADDING",   (0,0), (-1,-1), 2*mm),
        ("BOTTOMPADDING",(0,0), (-1,-1), 2*mm),
        ("LINEABOVE",    (1,2), (-1,2), 1, INDIGO),
    ]))
    story.append(totals_table)

    # ── Sezione chiusura progetto (v3.5.0-alpha.112) ──────────
    if invoice.get("is_closing"):
        story.append(Spacer(1, 10*mm))
        story.append(HRFlowable(width="100%", thickness=1, color=INDIGO, spaceAfter=3*mm))
        proj_code = invoice.get("project_code", "—")
        proj_title = invoice.get("project_title", "")
        story.append(Paragraph(
            f"<b>FATTURA DI CHIUSURA PROGETTO</b> — {proj_code} · {proj_title}",
            h2,
        ))
        story.append(Paragraph(
            "Riepilogo di tutte le fatture emesse sul progetto:", muted
        ))
        story.append(Spacer(1, 3*mm))
        summary = invoice.get("closing_summary", []) or []
        if summary:
            sum_header = [
                Paragraph("<b>N°</b>", ParagraphStyle("sh", fontSize=8, fontName="Helvetica-Bold", textColor=WHITE)),
                Paragraph("<b>Data</b>", ParagraphStyle("sh", fontSize=8, fontName="Helvetica-Bold", textColor=WHITE)),
                Paragraph("<b>Tipo</b>", ParagraphStyle("sh", fontSize=8, fontName="Helvetica-Bold", textColor=WHITE)),
                Paragraph("<b>Stato</b>", ParagraphStyle("sh", fontSize=8, fontName="Helvetica-Bold", textColor=WHITE)),
                Paragraph("<b>Totale</b>", ParagraphStyle("sh", fontSize=8, fontName="Helvetica-Bold", textColor=WHITE, alignment=TA_RIGHT)),
                Paragraph("<b>Pagato</b>", ParagraphStyle("sh", fontSize=8, fontName="Helvetica-Bold", textColor=WHITE, alignment=TA_RIGHT)),
            ]
            sum_rows = [sum_header]
            for s in summary:
                sum_rows.append([
                    Paragraph(str(s.get("number", "")), body),
                    Paragraph(str(s.get("issue_date", "")), body),
                    Paragraph(str(s.get("doc_type", "")), body),
                    Paragraph(str(s.get("status", "")), body),
                    Paragraph(
                        f"€ {s.get('total',0):,.2f}".replace(",","X").replace(".",",").replace("X","."),
                        right,
                    ),
                    Paragraph(
                        f"€ {s.get('amount_paid',0):,.2f}".replace(",","X").replace(".",",").replace("X","."),
                        right,
                    ),
                ])
            t_total = sum((s.get("total") or 0) for s in summary)
            t_paid = sum((s.get("amount_paid") or 0) for s in summary)
            sum_rows.append([
                Paragraph("<b>Tot.</b>", body), "", "", "",
                Paragraph(
                    f"<b>€ {t_total:,.2f}</b>".replace(",","X").replace(".",",").replace("X","."),
                    right,
                ),
                Paragraph(
                    f"<b>€ {t_paid:,.2f}</b>".replace(",","X").replace(".",",").replace("X","."),
                    right,
                ),
            ])
            sum_col_w = [28*mm, 22*mm, 16*mm, 24*mm, 25*mm, 25*mm]
            sum_table = Table(sum_rows, colWidths=sum_col_w, repeatRows=1)
            sum_table.setStyle(TableStyle([
                ("BACKGROUND",    (0,0), (-1,0), INDIGO),
                ("ROWBACKGROUNDS",(0,1), (-1,-2), [WHITE, LIGHT]),
                ("GRID",          (0,0), (-1,-1), 0.3, colors.HexColor("#e0e3f0")),
                ("TOPPADDING",    (0,0), (-1,-1), 2*mm),
                ("BOTTOMPADDING", (0,0), (-1,-1), 2*mm),
                ("LEFTPADDING",   (0,0), (-1,-1), 2*mm),
                ("RIGHTPADDING",  (0,0), (-1,-1), 2*mm),
                ("LINEABOVE",     (0,-1),(-1,-1), 1, INDIGO),
                ("FONTNAME",      (0,-1),(-1,-1), "Helvetica-Bold"),
            ]))
            story.append(sum_table)
        else:
            story.append(Paragraph("Nessuna fattura precedente.", muted))

    # ── Disclaimer valuta estera (Task 10) ────────────────────
    if is_foreign:
        from app.services.currency import disclaimer as ccy_disclaimer
        issue_date_str = invoice.get("issue_date") or ""
        disc_text = ccy_disclaimer(_BASE_CURRENCY, ccy, rate, issue_date_str, emitted=True)
        story.append(Spacer(1, 6*mm))
        story.append(HRFlowable(width="100%", thickness=0.5, color=GRAY, spaceAfter=3*mm))
        disclaimer_style = ParagraphStyle(
            "disclaimer", fontSize=7, textColor=GRAY,
            fontName="Helvetica-Oblique", leading=11
        )
        story.append(Paragraph(disc_text, disclaimer_style))

    # ── Note ──────────────────────────────────────────────────
    notes = invoice.get("notes")
    if notes:
        story.append(Spacer(1, 8*mm))
        story.append(HRFlowable(width="100%", thickness=0.5, color=GRAY, spaceAfter=3*mm))
        story.append(Paragraph("Note", muted))
        story.append(Paragraph(notes, body))

    # ── Footer ────────────────────────────────────────────────
    story.append(Spacer(1, 12*mm))
    story.append(HRFlowable(width="100%", thickness=0.5, color=GRAY, spaceAfter=2*mm))
    # α.172.352 — "generato da Claqo" solo se il tenant lo lascia attivo
    footer_txt = "Pagamento da effettuarsi entro la data di scadenza"
    if branding.get("show_powered_by", True):
        footer_txt = "Documento generato da Claqo · " + footer_txt
    story.append(Paragraph(
        footer_txt,
        ParagraphStyle("footer", fontSize=7, textColor=GRAY,
                       fontName="Helvetica", alignment=TA_CENTER)
    ))

    doc.build(story)
    return buf.getvalue()


def generate_client_cost_report_pdf(report: dict, company: dict = None,
                                    rendiconto: bool = False,
                                    vista: str = "now",
                                    branding: dict = None) -> bytes:
    """v3.4.33 — Cost report **vista cliente** in PDF.

    Report di rendicontazione: cosa è stato fatto, niente importi finali né
    margini interni. Solo lavorazioni quote + extra con quantità previste e
    lavorate. NIENTE hardcost, NIENTE rate risorsa, NIENTE costi-margine.

    `rendiconto=True` (α.16): mostra anche Quotato/Maturato/Stimato e
    Over/Under per riga + totale (vista "now" = maturato, "forecast" = stima).

    v3.5.0-alpha.172.365 — stile comune "svizzero pulito" (pdf_style.py),
    stessi contenuti; carattere e colore dell'azienda; testi escapati.
    """
    from app.services.pdf_style import (INK, INK2, RULE, header_block, make_styles,
                                        numbered_canvas, swiss_doc, upper, usable_width)
    from app.services.pdf_style import x as _x

    branding = branding or {}
    name = branding.get("name") or (company or {}).get("name") or "Claqo"
    info = branding.get("info") or (company or {}).get("info") or ""
    logo = branding.get("logo_path")
    if logo:
        try:
            p = Path(logo)
            if not (p.exists() and p.stat().st_size < 5_000_000):
                logo = None
        except Exception:
            logo = None
    brand = {"name": name, "logo_path": logo, "brand_color": branding.get("brand_color")}
    sty = make_styles(branding.get("pdf_font") or "helvetica")
    Bf = sty["td_b"].fontName

    def P(text, style="td", **kw):
        return Paragraph(text, sty[style] if not kw else ParagraphStyle("c", parent=sty[style], **kw))

    job = report.get("job", {})
    job_code = job.get("code") or "—"
    job_title = job.get("title") or "—"
    client_name = job.get("client") or "—"
    start = job.get("start_date") or "—"
    end = job.get("end_date") or "—"

    buf = BytesIO()
    doc_title = f"Rendicontazione {job_code}"
    doc = swiss_doc(buf, title=doc_title, brand=brand)
    W = usable_width(doc)
    story = header_block(doc, brand, kind="Rendicontazione", title=job_code, subtitle=job_title, sty=sty,
                         meta=[("Cliente", client_name), ("Periodo", f"{start} → {end}"),
                               ("Vista", ("Stima a finire" if vista == "forecast" else "Maturato a oggi")
                                if rendiconto else "Stato lavorazioni")])
    if branding.get("tagline") or info:
        story += [P(_x(branding.get("tagline") or ""), "small") if branding.get("tagline") else Spacer(1, 0),
                  P(_x(info).replace("\n", " · "), "small"), Spacer(1, 6 * mm)]
    if branding.get("document_header"):
        story += [P(_x(branding["document_header"]).replace("\n", "<br/>"), "value"), Spacer(1, 6 * mm)]

    base_cmds = [
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 6), ("RIGHTPADDING", (-1, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("LINEBELOW", (0, 0), (-1, 0), 0.75, INK), ("LINEBELOW", (0, 1), (-1, -1), 0.25, RULE),
    ]

    def desc(l):
        h = f"<font name='{Bf}'>{_x(l.get('description', ''))}</font>"
        if l.get("category"):
            h += f"<br/><font size=7 color='#8a8a8a'>{_x(l['category'])}</font>"
        return P(h)

    def _row_qty(l):
        qq = l.get("quantity_quoted") or 0
        qa = l.get("quantity_actual") or 0
        delta = qa - qq
        sign = "+" if delta > 0 else ""
        return f"{qq} → {qa} ({sign}{delta:.1f})" if delta else f"{qq}"

    quoted_lines = [l for l in (report.get("cost_lines") or []) if not l.get("is_extra")]
    extra_lines = [l for l in (report.get("cost_lines") or []) if l.get("is_extra")]

    if quoted_lines:
        story.append(P("Lavorazioni preventivate", "h2"))
        if rendiconto:
            is_forecast = (vista == "forecast")
            ov_field = "over_under_forecast" if is_forecast else "over_under_now"
            rows = [[P(upper("Descrizione"), "th"), P(upper("Unità"), "th"), P(upper("Q.tà"), "th_r"),
                     P(upper("Quotato"), "th_r"), P(upper("Maturato"), "th_r"), P(upper("Stimato"), "th_r"),
                     P("±", "th_r")]]
            tq_s = ta_s = te_s = 0.0
            for l in quoted_lines:
                tq = l.get("total_quoted") or 0
                ta = l.get("total_accrued") or 0
                te = l.get("total_expected") or 0
                ou = l.get(ov_field)
                if ou is None:
                    ou = (te - tq) if is_forecast else (ta - tq)
                tq_s += tq; ta_s += ta; te_s += te
                col = "#b91c1c" if ou > 0 else "#15803d"
                rows.append([desc(l), P(_x(l.get("unit", ""))), P(_x(_row_qty(l)), "td_r"),
                             P(_money(tq), "td_r"), P(_money(ta), "td_r"), P(_money(te), "td_r"),
                             P(f"<font color='{col}'>{_money(ou, sign=True)}</font>", "td_r")])
            tot_ou = (te_s - tq_s) if is_forecast else (ta_s - tq_s)
            col = "#b91c1c" if tot_ou > 0 else "#15803d"
            rows.append([P(f"<font name='{Bf}'>Totale</font>"), "", "",
                         P(f"<font name='{Bf}'>{_money(tq_s)}</font>", "td_r"),
                         P(f"<font name='{Bf}'>{_money(ta_s)}</font>", "td_r"),
                         P(f"<font name='{Bf}'>{_money(te_s)}</font>", "td_r"),
                         P(f"<font name='{Bf}' color='{col}'>{_money(tot_ou, sign=True)}</font>", "td_r")])
            t = Table(rows, colWidths=[W * f for f in (0.34, 0.08, 0.12, 0.12, 0.12, 0.12, 0.10)], repeatRows=1)
            t.setStyle(TableStyle(base_cmds + [("LINEABOVE", (0, -1), (-1, -1), 0.75, INK2)]))
        else:
            rows = [[P(upper("Descrizione"), "th"), P(upper("Unità"), "th"),
                     P(upper("Q.tà preventivo → consuntivo"), "th_r"), P(upper("Stato"), "th_r")]]
            for l in quoted_lines:
                qq = l.get("quantity_quoted") or 0
                qa = l.get("quantity_actual") or 0
                stato = ("Da fare" if qa == 0 and qq > 0 else "In corso" if qa < qq
                         else "Completata" if qa == qq else "Sforamento")
                rows.append([desc(l), P(_x(l.get("unit", ""))), P(_x(_row_qty(l)), "td_r"), P(stato, "td_r")])
            t = Table(rows, colWidths=[W * f for f in (0.48, 0.10, 0.26, 0.16)], repeatRows=1)
            t.setStyle(TableStyle(base_cmds))
        story += [t, Spacer(1, 8 * mm)]

    if extra_lines:
        story += [P("Lavorazioni extra", "h2"), P("Richieste oltre il preventivo originale.", "small"), Spacer(1, 2 * mm)]
        rows = [[P(upper("Descrizione"), "th"), P(upper("Unità"), "th"), P(upper("Q.tà"), "th_r")]]
        for l in extra_lines:
            rows.append([desc(l), P(_x(l.get("unit", ""))),
                         P(_x(l.get("quantity_actual") or l.get("quantity_quoted") or 0), "td_r")])
        t = Table(rows, colWidths=[W * 0.66, W * 0.14, W * 0.20], repeatRows=1)
        t.setStyle(TableStyle(base_cmds))
        story += [t, Spacer(1, 8 * mm)]

    bd = report.get("bookings_breakdown") or {}
    bk_hours = (report.get("summary") or {}).get("bookings_hours", 0)
    if bk_hours and bk_hours > 0:
        items = [(lbl, bd.get(k)) for lbl, k in (("Ore regolari", "regular_hours"), ("Ore straordinarie", "overtime_hours"),
                                                 ("Ore notturne", "night_hours"), ("Ore domenicali", "sunday_hours"),
                                                 ("Ore festive", "holiday_hours")) if bd.get(k)]
        rows = [[P(lbl), P(f"{v:.2f} h".replace(".", ","), "td_r")] for lbl, v in items]
        rows.append([P(f"<font name='{Bf}'>Totale</font>"), P(f"<font name='{Bf}'>{bk_hours:.2f} h</font>".replace(".", ","), "td_r")])
        t = Table(rows, colWidths=[W * 0.30, W * 0.14])
        t.hAlign = "LEFT"
        t.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                               ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                               ("LINEBELOW", (0, 0), (-1, -2), 0.25, RULE), ("LINEABOVE", (0, -1), (-1, -1), 0.75, INK)]))
        story += [P("Riepilogo ore lavorate", "h2"), t]

    bits = [_x(name)]
    if branding.get("show_powered_by", True):
        bits.append("Generato con Claqo")
    bits.append("Rendicontazione lavorazioni — non è una fattura")
    story += [Spacer(1, 12 * mm), P(" · ".join(bits), "small", fontSize=6.5)]
    doc.build(story, canvasmaker=numbered_canvas(brand, doc_title, font=sty["_font"]))
    return buf.getvalue()
