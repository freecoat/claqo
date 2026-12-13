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
    Genera il PDF di una fattura (sezione Finanza) e restituisce i bytes.

    Args:
        invoice: dizionario con i campi della fattura (client_info: testo con <br/>)
        lines: lista di righe {description, quantity, unit_price, total}
        company: dati aziendali del mittente (opzionale)

    v3.5.0-alpha.172.156 — Task 10 currency: se invoice['currency'] != EUR,
    gli importi sono convertiti base/fx_rate_to_base per la visualizzazione,
    con avviso legale in calce. Gli importi in DB restano in EUR.

    v3.5.0-alpha.172.365 — stile comune "svizzero pulito" (pdf_style.py),
    stessi dati e calcoli; carattere e colore dell'azienda; testi escapati.
    """
    from app.services.pdf_style import (INK, INK2, RULE, accent_of, header_block, make_styles,
                                        numbered_canvas, swiss_doc, upper, usable_width)
    from app.services.pdf_style import x as _x

    ccy = (invoice.get("currency") or _BASE_CURRENCY).upper()
    rate = invoice.get("fx_rate_to_base") or 1.0
    is_foreign = ccy != _BASE_CURRENCY and rate > 0

    def _m(v: float, sign: bool = False) -> str:
        """Importo in valuta display (convertito se estera)."""
        return _money_display(v, ccy, rate, sign=sign)

    branding = branding or {}
    name = branding.get("name") or (company or {}).get("name") or "Claqo"
    info = branding.get("info") or (company or {}).get("info") or ""
    logo = branding.get("logo_path")
    if _logo_flowable(logo) is None:
        logo = None
    brand = {"name": name, "logo_path": logo, "brand_color": branding.get("brand_color")}
    sty = make_styles(branding.get("pdf_font") or "helvetica")
    Bf = sty["td_b"].fontName
    ACC = accent_of(brand)

    def P(text, style="td", **kw):
        return Paragraph(text, sty[style] if not kw else ParagraphStyle("f", parent=sty[style], **kw))

    # v3.5.0-alpha.112 — autorevole: subtotale da Σ righe (le cifre stored
    # sono solo ripiego se le righe sono vuote)
    lines_sum = round(sum((l.get("total") or 0) for l in lines), 2)
    stored_subtotal = invoice.get("subtotal", 0) or 0
    subtotal = lines_sum if lines_sum > 0 else stored_subtotal
    vat_rate = invoice.get("vat_rate", 22)
    vat_amt = round(subtotal * vat_rate / 100, 2)
    total = round(subtotal + vat_amt, 2)

    buf = BytesIO()
    number = invoice.get("number") or "—"
    doc = swiss_doc(buf, title=f"Fattura {number}", brand=brand)
    W = usable_width(doc)
    story = header_block(doc, brand, kind="Fattura", title="", title_html=f"N° {_x(number)}", sty=sty,
                         meta=[("Data", invoice.get("issue_date") or "—"),
                               ("Scadenza", invoice.get("due_date") or "non specificata"),
                               ("Totale", _m(total))])

    client_info = _x(invoice.get("client_info") or "").replace("&lt;br/&gt;", "<br/>")
    parties = Table([
        [P(upper("Emittente"), "label"), P(upper("Destinatario"), "label")],
        [P(f"<font name='{Bf}'>{_x(name)}</font>" + (f"<br/>{_x(info).replace(chr(10), '<br/>')}" if info else ""),
           "value", fontSize=8.5, leading=11.5),
         P(f"<font name='{Bf}'>{_x(invoice.get('client_name') or '—')}</font>"
           + (f"<br/>{client_info}" if client_info else ""), "value", fontSize=8.5, leading=11.5)],
    ], colWidths=[W * 0.5, W * 0.5])
    parties.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"),
                                 ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 12),
                                 ("TOPPADDING", (0, 0), (-1, 0), 0), ("BOTTOMPADDING", (0, 0), (-1, 0), 3)]))
    story += [parties, Spacer(1, 8 * mm)]

    base_cmds = [
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 6), ("RIGHTPADDING", (-1, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("LINEBELOW", (0, 0), (-1, 0), 0.75, INK), ("LINEBELOW", (0, 1), (-1, -1), 0.25, RULE),
    ]
    rows = [[P(upper("Descrizione"), "th"), P(upper("Q.tà"), "th_r"), P(upper("Prezzo unit."), "th_r"),
             P(upper("Totale"), "th_r")]]
    for line in lines:
        rows.append([P(_x(line.get("description", "")).replace("\n", "<br/>")),
                     P(_x(line.get("quantity", 1)), "td_r"),
                     P(_m(line.get("unit_price") or 0), "td_r"), P(_m(line.get("total") or 0), "td_r")])
    t = Table(rows, colWidths=[W * 0.52, W * 0.10, W * 0.19, W * 0.19], repeatRows=1)
    t.setStyle(TableStyle(base_cmds))
    story += [t, Spacer(1, 8 * mm)]

    trows = [[P("Imponibile", "small"), P(_m(subtotal), "td_r")],
             [P(f"IVA {vat_rate}%", "small"), P(_m(vat_amt), "td_r")],
             [P(upper("Totale"), "label"), P(_m(total), "title", fontSize=15, leading=18, alignment=TA_RIGHT)]]
    tt = Table(trows, colWidths=[W * 0.22, W * 0.18])
    tt.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                            ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                            ("VALIGN", (0, 0), (-1, -1), "BOTTOM"),
                            ("LINEABOVE", (0, 2), (-1, 2), 0.75, INK), ("TOPPADDING", (0, 2), (-1, 2), 7)]))
    bar = Table([[""]], colWidths=[W * 0.40], rowHeights=[1.6],
                style=TableStyle([("BACKGROUND", (0, 0), (-1, -1), ACC)]))
    pair = Table([["", [tt, Spacer(1, 2 * mm), bar]]], colWidths=[W * 0.60, W * 0.40])
    pair.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0)]))
    story.append(pair)

    # ── Fattura di chiusura progetto (α.112) ──
    if invoice.get("is_closing"):
        story += [Spacer(1, 10 * mm),
                  P(f"Fattura di chiusura progetto — {_x(invoice.get('project_code', '—'))} · "
                    f"{_x(invoice.get('project_title', ''))}", "h2"),
                  P("Riepilogo di tutte le fatture emesse sul progetto.", "small"), Spacer(1, 3 * mm)]
        summary = invoice.get("closing_summary", []) or []
        if summary:
            srows = [[P(upper(h), "th") for h in ("N°", "Data", "Tipo", "Stato")]
                     + [P(upper("Totale"), "th_r"), P(upper("Pagato"), "th_r")]]
            for s in summary:
                srows.append([P(_x(s.get("number", ""))), P(_x(s.get("issue_date", ""))),
                              P(_x(s.get("doc_type", ""))), P(_x(s.get("status", ""))),
                              P(_money(s.get("total", 0) or 0), "td_r"),
                              P(_money(s.get("amount_paid", 0) or 0), "td_r")])
            t_total = sum((s.get("total") or 0) for s in summary)
            t_paid = sum((s.get("amount_paid") or 0) for s in summary)
            srows.append([P(f"<font name='{Bf}'>Totale</font>"), "", "", "",
                          P(f"<font name='{Bf}'>{_money(t_total)}</font>", "td_r"),
                          P(f"<font name='{Bf}'>{_money(t_paid)}</font>", "td_r")])
            st = Table(srows, colWidths=[W * f for f in (0.20, 0.14, 0.10, 0.16, 0.20, 0.20)], repeatRows=1)
            st.setStyle(TableStyle(base_cmds + [("LINEABOVE", (0, -1), (-1, -1), 0.75, INK2)]))
            story.append(st)
        else:
            story.append(P("Nessuna fattura precedente.", "small"))

    if is_foreign:
        from app.services.currency import disclaimer as ccy_disclaimer
        disc_text = ccy_disclaimer(_BASE_CURRENCY, ccy, rate, invoice.get("issue_date") or "", emitted=True)
        story += [Spacer(1, 8 * mm), P(disc_text, "small")]

    notes = invoice.get("notes")
    if notes:
        story += [Spacer(1, 8 * mm), P(upper("Note"), "label"), Spacer(1, 1.5 * mm),
                  P(_x(notes).replace("\n", "<br/>"), "value")]

    footer_txt = "Pagamento da effettuarsi entro la data di scadenza"
    if branding.get("show_powered_by", True):
        footer_txt = "Documento generato da Claqo · " + footer_txt
    story += [Spacer(1, 12 * mm), P(footer_txt, "small", fontSize=6.5)]
    doc.build(story, canvasmaker=numbered_canvas(brand, f"Fattura {number}", font=sty["_font"]))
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
