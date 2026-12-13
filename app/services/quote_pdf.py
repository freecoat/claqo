"""
Claqo — quote_pdf.py
Genera il PDF del preventivo: intestazione dell'azienda, raggruppamento per
categoria e sezione, subtotali, sconti a più livelli, totali e voci opzionali.

v3.5.0-alpha.172.365 — stile comune "svizzero pulito" (pdf_style.py): molto
bianco, un carattere (quello scelto dall'azienda), filetti sottili, colore
aziendale solo come accento. Contenuti invariati. I testi passano da escape
(una "&" in una descrizione non rompe più il PDF).
"""
from io import BytesIO
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT, TA_RIGHT
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, Spacer, Table, TableStyle

from app.services.pdf_style import (INK, INK2, MUTED, RULE, accent_of, header_block, make_styles,
                                    numbered_canvas, swiss_doc, upper, usable_width, x)

CATEGORY_FALLBACK = "Altro"


def _fmt(n, sym="€"):
    if n is None: return "—"
    formatted = f"{n:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"{sym} {formatted}"


def _conv(n, rate: float, sym: str):
    """Converte un importo BASE in valuta display e lo formatta."""
    if n is None: return "—"
    from app.services.currency import to_display
    converted = to_display(float(n), rate)
    formatted = f"{converted:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"{sym} {formatted}"


def _fmt_date(d):
    if d is None: return "—"
    try:
        return d.strftime("%d/%m/%Y")
    except AttributeError:
        return str(d)


def _line_category(line) -> str:
    override = (getattr(line, "category_override", None) or "").strip()
    if override:
        return override
    if line.price_item and line.price_item.category:
        return line.price_item.category.name
    return CATEGORY_FALLBACK


def _get_tenant_info(quote):
    """Dati dell'azienda + branding (logo, colore, carattere)."""
    try:
        from app.database import SessionLocal
        from app.services.branding import get_branding
        with SessionLocal() as db:
            # α.172.352 — branding del tenant del preventivo, non del tenant 1
            b = get_branding(db, getattr(quote, "tenant_id", None))
            return {
                "name": b["name"],
                "vat": b["vat_number"] or None,
                "address": b["address"] or None,
                "email": b["email"] or None,
                "phone": b["phone"] or None,
                "website": b["website"] or None,
                "tagline": b["tagline"],
                "brand_color": b["brand_color"],
                "show_powered_by": b["show_powered_by"],
                "logo_path": b["logo_path"],
                "document_header": b["document_header"],
                "pdf_font": b.get("pdf_font") or "helvetica",
            }
    except Exception:
        pass
    return {"name": "Claqo", "vat": None, "address": None,
            "email": None, "phone": None, "website": None,
            "tagline": "", "brand_color": "#6272f5",
            "show_powered_by": True, "logo_path": None, "document_header": "",
            "pdf_font": "helvetica"}


def generate_quote_pdf(quote, *, ccy: str = None, rate: float = 1.0,
                       disclaimer: str = None) -> bytes:
    """Genera PDF quotazione.

    Parametri opzionali per valuta display:
    - ccy: codice ISO valuta display (es. "USD"). None o uguale alla valuta base → EUR, nessuna conversione.
    - rate: fx_rate_to_base (quanti EUR per 1 ccy). Usato da to_display(amount_base, rate).
    - disclaimer: testo legale da aggiungere in calce. None → nessun disclaimer.
    """
    from app.services.currency import symbol as ccy_symbol
    _foreign = bool(ccy and ccy.upper() not in ("EUR", "") and rate and rate != 1.0)
    _sym = ccy_symbol(ccy) if _foreign else "€"
    _rate = rate if (_foreign and rate and rate > 0) else 1.0

    def _m(n):
        """Formatta importo: converte se valuta estera, altrimenti formato base."""
        if _foreign:
            return _conv(n, _rate, _sym)
        return _fmt(n)

    tenant = _get_tenant_info(quote)
    brand = {"name": tenant["name"], "brand_color": tenant.get("brand_color"),
             "logo_path": tenant.get("logo_path")}
    lp = brand["logo_path"]
    if lp and not (Path(lp).exists() and Path(lp).stat().st_size < 5_000_000):
        brand["logo_path"] = None
    sty = make_styles(tenant.get("pdf_font") or "helvetica")
    R = sty["_font"]
    B = sty["td_b"].fontName
    ACC = accent_of(brand)

    def P(text, style="td", **kw):
        st = sty[style] if not kw else ParagraphStyle("q", parent=sty[style], **kw)
        return Paragraph(text, st)

    buf = BytesIO()
    title = f"Preventivo {quote.number}"
    doc = swiss_doc(buf, title=title, brand=brand)
    W = usable_width(doc)

    # ── Testata: tipo documento, numero, titolo, dati chiave ──
    number = x(quote.number) + (f"  <font size='10' color='#8a8a8a'>v{x(quote.version)}</font>"
                                if quote.version and quote.version != 1 else "")
    story = header_block(doc, brand, kind="Preventivo", title="", title_html=number,
                         subtitle=quote.title or "", sty=sty)

    # ── Da / Per / dati ──
    from_lines = []
    if tenant.get("tagline"): from_lines.append(x(tenant["tagline"]))
    if tenant["address"]: from_lines.append(x(tenant["address"]).replace("\n", "<br/>"))
    contact = " · ".join(x(v) for v in (tenant["email"], tenant["phone"], tenant["website"]) if v)
    if contact: from_lines.append(contact)
    if tenant["vat"]: from_lines.append("P.IVA " + x(tenant["vat"]))
    client = quote.client
    to_lines = []
    if client:
        to_lines.append(f"<font name='{B}'>{x(client.name)}</font>")
        if client.address: to_lines.append(x(client.address))
        ll = ", ".join(filter(None, [client.city, client.country]))
        if ll: to_lines.append(x(ll))
        if client.vat_number: to_lines.append("P.IVA " + x(client.vat_number))
        if client.contact_name:
            to_lines.append("Att.ne " + x(client.contact_name)
                            + (f" — {x(client.contact_role)}" if client.contact_role else ""))
    parties = Table([
        [P(upper("Da"), "label"), P(upper("Per"), "label"), P(upper("Date"), "label")],
        [P(f"<font name='{B}'>{x(tenant['name'])}</font><br/>" + "<br/>".join(from_lines), "value", fontSize=8.5, leading=11.5),
         P("<br/>".join(to_lines) or "—", "value", fontSize=8.5, leading=11.5),
         Table([[P("Emissione", "small"), P(_fmt_date(quote.issue_date), "td_r")],
                [P("Validità", "small"), P(_fmt_date(quote.valid_until) if quote.valid_until else "—", "td_r")],
                [P("Totale IVA incl.", "small"), P(f"<font name='{B}'>{x(_m(quote.total_with_vat))}</font>", "td_r")]],
               colWidths=[W * 0.12, W * 0.14],
               style=TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                                 ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]))],
    ], colWidths=[W * 0.37, W * 0.37, W * 0.26])
    parties.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 10),
        ("RIGHTPADDING", (-1, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, 0), 5), ("BOTTOMPADDING", (0, 0), (-1, 0), 3),
        ("LINEABOVE", (0, 0), (-1, 0), 0.4, RULE),
    ]))
    story += [parties, Spacer(1, 8 * mm)]

    if tenant.get("document_header"):
        story += [P(x(tenant["document_header"]).replace("\n", "<br/>"), "value"), Spacer(1, 6 * mm)]

    # ── Premesse tecniche ──
    assume = []
    if quote.production_material:
        assume.append(("Materiale di partenza", quote.production_material))
    if quote.length_minutes:
        assume.append(("Durata", f"{quote.length_minutes} min @ {quote.fps or '?'} fps"))
    if quote.delivery_format:
        assume.append(("Formato consegna", quote.delivery_format))
    if quote.shooting_days:
        assume.append(("Giorni di ripresa", str(quote.shooting_days)))
    if assume:
        n = len(assume)
        at = Table([[P(upper(k), "label") for k, _ in assume], [P(x(v), "value") for _, v in assume]],
                   colWidths=[W / n] * n)
        at.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 10),
                                ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
                                ("VALIGN", (0, 0), (-1, -1), "TOP")]))
        story += [P("Premesse tecniche", "h2"), at, Spacer(1, 8 * mm)]

    # ── Righe ──
    col_w = [W * f for f in (0.43, 0.08, 0.08, 0.15, 0.10, 0.16)]
    _ccy_label = _sym if _foreign else "€"
    header_row = [P(upper("Descrizione"), "th"), P(upper("Q.tà"), "th_r"), P(upper("Unità"), "th_r"),
                  P(upper(f"Prezzo/Un. {_ccy_label}"), "th_r"), P(upper("Sconto"), "th_r"),
                  P(upper(f"Totale {_ccy_label}"), "th_r")]

    def line_row(line, total_style="td_r"):
        desc = f"<font name='{B}'>{x(line.description)}</font>"
        if line.detail:
            desc += f"<br/><font size='7' color='#8a8a8a'>{x(line.detail).replace(chr(10), '<br/>')}</font>"
        disc = f"{(line.line_discount_pct or 0) * 100:.1f}%".replace(".", ",") if line.line_discount_pct else ""
        return [P(desc), P(f"{line.quantity:g}", "td_r"), P(x(line.unit), "td_r"),
                P(x(_m(line.unit_price)), "td_r"), P(disc, "td_r"), P(x(_m(line.total)), total_style)]

    base = [
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (-1, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("LINEBELOW", (0, 0), (-1, 0), 0.75, INK), ("BOTTOMPADDING", (0, 0), (-1, 0), 5),
    ]
    rows, cmds = [header_row], list(base)

    cat_disc = quote.category_discounts or {}
    sorted_lines = sorted(quote.lines, key=lambda l: l.sort_order)
    billable_lines = [l for l in sorted_lines if not getattr(l, "is_optional", False)]
    optional_lines = [l for l in sorted_lines if getattr(l, "is_optional", False)]
    groups: dict[str, list] = {}
    for line in billable_lines:
        groups.setdefault(_line_category(line), []).append(line)

    def span_row(cells_left, right="", left_style="td", right_style="td_r"):
        i = len(rows)
        rows.append([P(cells_left, left_style), "", "", "", "", P(right, right_style)])
        cmds.append(("SPAN", (0, i), (4, i)))
        return i

    for cat, cat_lines in groups.items():
        i = span_row(f"<font name='{B}'>{x(cat)}</font>", left_style="h3")
        cmds += [("TOPPADDING", (0, i), (-1, i), 10), ("LINEBELOW", (0, i), (-1, i), 0.4, INK2)]
        current_section, section_accum = None, 0.0

        def flush():
            if current_section:
                j = span_row(f"Subtotale {x(current_section)}", x(_m(section_accum)), "small_r", "small_r")
                cmds.append(("LINEABOVE", (0, j), (-1, j), 0.25, RULE))

        for line in cat_lines:
            lbl = (getattr(line, "section_label", None) or "").strip() or None
            if lbl != current_section:
                flush()
                current_section, section_accum = lbl, 0.0
                if current_section:
                    j = span_row(upper(current_section), left_style="label")
                    cmds.append(("TOPPADDING", (0, j), (-1, j), 7))
            rows.append(line_row(line))
            cmds.append(("LINEBELOW", (0, len(rows) - 1), (-1, len(rows) - 1), 0.25, RULE))
            section_accum += (line.total or 0.0)
        flush()

        cat_subtotal = sum(l.total for l in cat_lines)
        j = span_row(f"Subtotale {x(cat)}", f"<font name='{B}'>{x(_m(cat_subtotal))}</font>", "td_r", "td_r")
        cmds.append(("LINEABOVE", (0, j), (-1, j), 0.5, INK2))
        cd = cat_disc.get(cat, 0)
        if cd:
            span_row(f"Sconto categoria ({cd * 100:.1f}%)".replace(".", ","), "−" + x(_m(cat_subtotal * cd)), "td_r", "td_r")

    tbl = Table(rows, colWidths=col_w, repeatRows=1)
    tbl.setStyle(TableStyle(cmds))
    story += [tbl, Spacer(1, 8 * mm)]

    # ── Totali ──
    pkg_pct = abs((quote.package_discount or 0) * 100)
    pkg_amount = (quote.subtotal or 0) - (quote.total_after_discount or 0)
    line_cat_disc_total = (quote.subtotal_gross or 0) - (quote.subtotal or 0)
    vat_amount = (quote.total_with_vat or 0) - (quote.total_after_discount or 0)
    tot = [("Totale lordo", _m(quote.subtotal_gross), "muted")]
    if line_cat_disc_total > 0.005:
        tot.append(("Sconti voci e categorie", "−" + _m(line_cat_disc_total), "muted"))
    tot.append(("Subtotale", _m(quote.subtotal), "bold"))
    if pkg_pct > 0.05:
        tot.append((f"Sconto pacchetto ({pkg_pct:.1f}%)".replace(".", ","), "−" + _m(pkg_amount), "muted"))
    tot.append(("Totale netto (base IVA)", _m(quote.total_after_discount), "bold"))
    tot.append((f"IVA {quote.vat_rate:.0f}%", _m(vat_amount), "muted"))
    tot.append(("Totale IVA inclusa", _m(quote.total_with_vat), "grand"))
    trows, tcmds = [], [("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                        ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                        ("VALIGN", (0, 0), (-1, -1), "BOTTOM")]
    for i, (lbl, val, kind) in enumerate(tot):
        if kind == "grand":
            trows.append([P(upper(lbl), "label"), P(x(val), "title", fontSize=15, leading=18, alignment=TA_RIGHT)])
            tcmds += [("LINEABOVE", (0, i), (-1, i), 0.75, INK), ("TOPPADDING", (0, i), (-1, i), 7)]
        else:
            st = "td_r" if kind == "bold" else "small_r"
            v = f"<font name='{B}'>{x(val)}</font>" if kind == "bold" else x(val)
            trows.append([P(x(lbl), "td" if kind == "bold" else "small"), P(v, st)])
    tt = Table(trows, colWidths=[W * 0.24, W * 0.18])
    tt.setStyle(TableStyle(tcmds))
    bar = Table([[""]], colWidths=[W * 0.42], rowHeights=[1.6],
                style=TableStyle([("BACKGROUND", (0, 0), (-1, -1), ACC)]))
    wrap = Table([["", [tt, Spacer(1, 2 * mm), bar]]], colWidths=[W * 0.58, W * 0.42])
    wrap.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                              ("VALIGN", (0, 0), (-1, -1), "TOP")]))
    story.append(wrap)

    # ── Optional ──
    if optional_lines:
        orows = [header_row] + [line_row(l) for l in optional_lines]
        ocmds = list(base) + [("LINEBELOW", (0, i), (-1, i), 0.25, RULE) for i in range(1, len(orows))]
        opt_subtotal = sum((l.total or 0.0) for l in optional_lines)
        i = len(orows)
        orows.append([P("Totale optional", "td_r"), "", "", "", "",
                      P(f"<font name='{B}'>+{x(_m(opt_subtotal))}</font>", "td_r")])
        ocmds += [("SPAN", (0, i), (4, i)), ("LINEABOVE", (0, i), (-1, i), 0.5, INK2)]
        ot = Table(orows, colWidths=col_w, repeatRows=1)
        ot.setStyle(TableStyle(ocmds))
        story += [Spacer(1, 12 * mm), P("Optional — non inclusi nel totale", "h2"),
                  P("Voci proposte come opzionali. Possono essere attivate separatamente con quotazione integrativa.", "small"),
                  Spacer(1, 3 * mm), ot]

    # ── Termini e note ──
    if quote.payment_terms or quote.notes:
        story.append(Spacer(1, 10 * mm))
    for label, text in (("Termini di pagamento", quote.payment_terms), ("Note", quote.notes)):
        if text:
            story += [P(upper(label), "label"), Spacer(1, 1.5 * mm),
                      P(x(text).replace("\n", "<br/>"), "value", fontSize=8.5, leading=11.5), Spacer(1, 5 * mm)]

    story += [Spacer(1, 8 * mm),
              P("Si applicano le nostre Condizioni Generali di Vendita. Spese di spedizione, corriere e "
                "trasferte non sono incluse e verranno fatturate separatamente.", "small")]
    if disclaimer:
        story += [Spacer(1, 2 * mm), P(x(disclaimer), "small")]
    if tenant.get("show_powered_by", True):
        story += [Spacer(1, 2 * mm), P("Generato con Claqo", "small", fontSize=6)]

    doc.build(story, canvasmaker=numbered_canvas(brand, title, font=R))
    return buf.getvalue()
