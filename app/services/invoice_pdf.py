"""
Claqo — invoice_pdf.py (v3.5.0-alpha.52)

Genera fatture PDF in formato italiano leggibile (NON XML SDI).
Layout: Cedente in alto, box destinatario, righe con IVA per riga e
sconto, riepilogo IVA per aliquota, box totale + box pagamento + IBAN
+ footer custom + bollo virtuale 2€ se applicabile (esente >77.47€).

Input: oggetto Invoice SQLAlchemy con relazione lines + snapshot popolati
da `billing.emit_invoice`. Se gli snapshot sono assenti (fatture
pre-α.52), legge dal Client/Tenant correnti come fallback.
"""
from io import BytesIO
from collections import defaultdict
from pathlib import Path
from typing import Optional
from xml.sax.saxutils import escape as _xml_escape

from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, Spacer, Table, TableStyle

# Codici tipo documento più comuni (per visualizzazione human-readable)
DOC_TYPE_LABELS = {
    "TD01": "Fattura",
    "TD02": "Acconto / Anticipo",
    "TD04": "Nota di credito",
    "TD05": "Nota di debito",
    "TD06": "Parcella",
    "TD24": "Fattura differita",
}

FISCAL_REGIME_LABELS = {
    "RF01": "Ordinario",
    "RF02": "Contribuenti minimi",
    "RF04": "Agricoltura e attività connesse",
    "RF05": "Vendita sali e tabacchi",
    "RF11": "Agenzie viaggi e turismo",
    "RF12": "Agriturismo",
    "RF14": "Rivendita beni usati",
    "RF15": "Agenzie vendite all'asta",
    "RF16": "IVA per cassa P.A.",
    "RF17": "IVA per cassa",
    "RF19": "Forfettario",
}

# Soglia bollo virtuale 2€ su operazioni esenti / non imponibili
BOLLO_THRESHOLD = 77.47
BOLLO_AMOUNT = 2.00


def _money(v: float) -> str:
    if v is None:
        return "—"
    return f"€ {v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _fmt_date(d) -> str:
    if d is None:
        return "—"
    try:
        return d.strftime("%d/%m/%Y")
    except AttributeError:
        return str(d)


def _resolve_field(invoice, snapshot_attr: str, fallback_obj, fallback_attr: str):
    """Prefer snapshot. Se vuoto, fallback al campo corrente sull'oggetto vivo.

    Le stringhe tornano escapate: finiscono tutte nel markup di Paragraph,
    dove "<" o un tag <img> nei dati anagrafici diventerebbero markup."""
    snap = getattr(invoice, snapshot_attr, None)
    val = snap if snap else (getattr(fallback_obj, fallback_attr, None) if fallback_obj is not None else None)
    return _xml_escape(val) if isinstance(val, str) else val


def _build_address_line(street, zip_code, city, province, country):
    """Compone una riga indirizzo elegante: 'Via X, 1 — 00100 Roma (RM), Italia'."""
    parts = []
    if street:
        parts.append(str(street).strip())
    geo_bits = []
    if zip_code:
        geo_bits.append(str(zip_code).strip())
    if city:
        c = str(city).strip()
        if province:
            c = f"{c} ({str(province).strip()})"
        geo_bits.append(c)
    if geo_bits:
        parts.append(" ".join(geo_bits))
    if country and str(country).strip().lower() not in ("italia", "italy", "it"):
        parts.append(str(country).strip())
    return ", ".join(parts) if parts else None


def generate_invoice_pdf(
    invoice,
    tenant=None,
    client=None,
    project=None,
    bollo_virtuale: bool = False,
) -> bytes:
    """Genera il PDF della fattura `invoice` (SQLAlchemy Invoice).

    Args:
        invoice: oggetto Invoice con relazione `lines` caricata.
        tenant: opzionale, Tenant corrente (fallback se snapshot missing).
        client: opzionale, Client corrente (fallback se snapshot missing).
        project: v3.5.0-alpha.120 (F15) — opzionale, Project per intestazione.
        bollo_virtuale: se True, aggiunge la voce "Bollo virtuale 2€".
            Default False — il bollo è obbligatorio solo per fatture esenti
            con imponibile > 77.47€ (es. forfettari).

    v3.5.0-alpha.172.365 — stile comune "svizzero pulito" (pdf_style.py).
    Stessi dati e stessi calcoli di prima; cambia solo l'impaginazione. Il
    colore e il carattere sono solo grafica: i dati fiscali restano quelli
    fotografati all'emissione.
    """
    from app.services.branding import _resolve_logo_path, brand_hex
    from app.services.pdf_style import (INK, INK2, RULE, accent_of, header_block, make_styles,
                                        numbered_canvas, swiss_doc, upper, usable_width)
    from app.services.pdf_style import x as _x

    # ── Dati: cedente ──
    cedente_name = _resolve_field(invoice, "tenant_legal_name_snap", tenant, "legal_name") \
        or _xml_escape(tenant.name if tenant and tenant.name else "Claqo")
    cedente_vat = _resolve_field(invoice, "tenant_vat_snap", tenant, "vat_number")
    cedente_cf = _resolve_field(invoice, "tenant_tax_code_snap", tenant, "tax_code")
    cedente_addr = _resolve_field(invoice, "tenant_address_snap", tenant, "address")
    cedente_email = _resolve_field(invoice, "tenant_email_snap", tenant, "email")
    cedente_phone = _resolve_field(invoice, "tenant_phone_snap", tenant, "phone")
    cedente_rea = _resolve_field(invoice, "tenant_rea_snap", tenant, "rea_number")
    cedente_capital = _resolve_field(invoice, "tenant_fiscal_capital_snap", tenant, "fiscal_capital")
    cedente_regime = _resolve_field(invoice, "tenant_fiscal_regime_snap", tenant, "fiscal_regime")
    cedente_sdi = _resolve_field(invoice, "tenant_sdi_snap", tenant, "sdi_code")  # noqa: F841 (in XML SDI)

    cedente_lines = []
    if cedente_addr:
        cedente_lines.append(str(cedente_addr).replace("\n", "<br/>"))
    fiscal_bits = []
    if cedente_vat:
        fiscal_bits.append(f"P.IVA {cedente_vat}")
    if cedente_cf and cedente_cf != cedente_vat:
        fiscal_bits.append(f"C.F. {cedente_cf}")
    if fiscal_bits:
        cedente_lines.append(" — ".join(fiscal_bits))
    if cedente_rea:
        cedente_lines.append(f"REA {cedente_rea}")
    if cedente_capital:
        cedente_lines.append(f"Cap. soc. {cedente_capital}")
    if cedente_regime:
        cedente_lines.append(f"Regime {cedente_regime} — {FISCAL_REGIME_LABELS.get(cedente_regime, '—')}")
    contact_bits = [b for b in (cedente_email, cedente_phone) if b]
    if contact_bits:
        cedente_lines.append(" · ".join(contact_bits))

    # ── Dati: cessionario ──
    cli_name = _resolve_field(invoice, "client_legal_name_snap", client, "name") \
        or _xml_escape(client.name if client and client.name else "Cliente")
    cli_vat = _resolve_field(invoice, "client_vat_snap", client, "vat_number")
    cli_cf = _resolve_field(invoice, "client_tax_code_snap", client, "tax_code")
    cli_pec = _resolve_field(invoice, "client_pec_snap", client, "pec")
    cli_sdi = _resolve_field(invoice, "client_sdi_snap", client, "sdi_code")
    cli_addr = _resolve_field(invoice, "client_address_snap", client, "address")
    cli_zip = _resolve_field(invoice, "client_zip_snap", client, "zip_code")
    cli_city = _resolve_field(invoice, "client_city_snap", client, "city")
    cli_prov = _resolve_field(invoice, "client_province_snap", client, "province")
    cli_country = _resolve_field(invoice, "client_country_snap", client, "country")
    cli_lines = []
    cli_addr_line = _build_address_line(cli_addr, cli_zip, cli_city, cli_prov, cli_country)
    if cli_addr_line:
        cli_lines.append(cli_addr_line)
    cli_fiscal_bits = []
    if cli_vat:
        cli_fiscal_bits.append(f"P.IVA {cli_vat}")
    if cli_cf and cli_cf != cli_vat:
        cli_fiscal_bits.append(f"C.F. {cli_cf}")
    if cli_fiscal_bits:
        cli_lines.append(" — ".join(cli_fiscal_bits))
    if cli_pec:
        cli_lines.append(f"PEC: {cli_pec}")

    # ── Righe e IVA (stessi calcoli di prima) ──
    vat_aggr: dict[float, dict[str, float]] = defaultdict(lambda: {"imponibile": 0.0, "imposta": 0.0})
    subtotal = 0.0
    line_data = []   # (descr_html, qty, prezzo, sconto, iva, imponibile)
    is_credit_note = (invoice.doc_type == "TD04")
    if is_credit_note and invoice.lines:
        agg_net = 0.0
        agg_vat_by_rate: dict[float, float] = defaultdict(float)
        for line in invoice.lines:
            qty = line.quantity or 0.0
            up = line.unit_price or 0.0
            disc = line.discount_pct or 0.0
            vat = line.vat_rate if line.vat_rate is not None else 22.0
            gross = qty * up
            net = gross * (1.0 - disc / 100.0) if disc else gross
            agg_net += net
            agg_vat_by_rate[vat] += net
        import re as _re
        src_notes = invoice.notes or ""
        m = _re.search(r"fattura\s+(\S+)\s+emessa\s+il\s+(\S+)", src_notes, _re.IGNORECASE)
        src_ref = f"fattura {m.group(1)} del {m.group(2)}" if m else "fattura sorgente"
        nc_desc = f"<b>Storno integrale {_x(src_ref)}</b>"
        if invoice.notes:
            extra_notes = invoice.notes.split("\nMotivo:", 1)
            if len(extra_notes) == 2:
                nc_desc += f"<br/><font size=7 color='#8a8a8a'>Motivo: {_x(extra_notes[1].strip())}</font>"
        primary_vat = max(agg_vat_by_rate.keys(), key=lambda k: agg_vat_by_rate[k]) if agg_vat_by_rate else 22.0
        subtotal = round(agg_net, 2)
        for rate, n in agg_vat_by_rate.items():
            vat_aggr[rate]["imponibile"] += n
            vat_aggr[rate]["imposta"] += n * rate / 100.0
        line_data.append((nc_desc, "1", _money(agg_net), "", f"{primary_vat:g}%", _money(agg_net)))
    else:
        for line in invoice.lines:
            qty = line.quantity or 0.0
            up = line.unit_price or 0.0
            disc = line.discount_pct or 0.0
            vat = line.vat_rate if line.vat_rate is not None else 22.0
            gross = qty * up
            net = gross * (1.0 - disc / 100.0) if disc else gross
            subtotal += net
            vat_aggr[vat]["imponibile"] += net
            vat_aggr[vat]["imposta"] += net * vat / 100.0
            line_data.append((_x(line.description or "—").replace("\n", "<br/>"), f"{qty:g}", _money(up),
                              f"{disc:g}%".replace(".", ",") if disc else "", f"{vat:g}%", _money(net)))

    vat_total = sum(v["imposta"] for v in vat_aggr.values())
    bollo = BOLLO_AMOUNT if (bollo_virtuale and subtotal > BOLLO_THRESHOLD) else 0.0
    grand_total = subtotal + vat_total + bollo

    # ── Documento ──
    font = getattr(tenant, "pdf_font", None) if tenant else None
    sty = make_styles(font or "helvetica")
    B = sty["td_b"].fontName
    logo = _resolve_logo_path(getattr(tenant, "logo_path", None)) if tenant else None
    if logo and Path(logo).stat().st_size >= 2_000_000:
        logo = None
    import html as _html
    plain_name = _html.unescape(cedente_name)   # header e piè di pagina escapano da sé
    brand = {"name": plain_name, "logo_path": logo,
             "brand_color": brand_hex({"brand_color": getattr(tenant, "brand_color", None)})}
    ACC = accent_of(brand)
    doc_label = DOC_TYPE_LABELS.get(invoice.doc_type or "TD01", "Fattura")

    def P(text, style="td", **kw):
        st = sty[style] if not kw else ParagraphStyle("i", parent=sty[style], **kw)
        return Paragraph(text, st)

    buf = BytesIO()
    title = f"{doc_label} {invoice.number}"
    doc = swiss_doc(buf, title=title, brand={"name": plain_name})
    W = usable_width(doc)

    story = header_block(doc, brand, kind=doc_label, title="", title_html=f"N° {_x(invoice.number)}",
                         sty=sty, meta=[("Emessa il", _fmt_date(invoice.issue_date)),
                                        ("Scadenza", _fmt_date(invoice.due_date)),
                                        ("Tipo documento", f"{invoice.doc_type or 'TD01'} — {doc_label}"),
                                        ("Totale documento", _money(grand_total))])

    sdi_html = ""
    if cli_sdi:
        sdi_html = f"Codice destinatario SDI: <font name='{B}'>{cli_sdi}</font>"
    elif cli_pec:
        sdi_html = f"Codice destinatario SDI: <font name='{B}'>0000000</font> (PEC)"
    parties = Table([
        [P(upper("Cedente / prestatore"), "label"), P(upper("Cessionario / committente"), "label")],
        [P(f"<font name='{B}'>{cedente_name}</font><br/>" + "<br/>".join(cedente_lines), "value", fontSize=8.5, leading=11.5),
         P(f"<font name='{B}'>{cli_name}</font><br/>" + "<br/>".join(cli_lines + ([sdi_html] if sdi_html else [])),
           "value", fontSize=8.5, leading=11.5)],
    ], colWidths=[W * 0.5, W * 0.5])
    parties.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"),
                                 ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 12),
                                 ("TOPPADDING", (0, 0), (-1, 0), 0), ("BOTTOMPADDING", (0, 0), (-1, 0), 3)]))
    story += [parties, Spacer(1, 6 * mm)]

    if project is not None:
        bits = []
        if getattr(project, "code", None):
            bits.append(f"<font name='{B}'>{_x(project.code)}</font>")
        if getattr(project, "title", None):
            bits.append(_x(project.title))
        if bits:
            pt = Table([[P(upper("Progetto"), "label"), P(" · ".join(bits), "value")]], colWidths=[W * 0.18, W * 0.82])
            pt.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                                    ("LINEABOVE", (0, 0), (-1, 0), 0.4, RULE), ("LINEBELOW", (0, 0), (-1, 0), 0.4, RULE),
                                    ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5)]))
            story += [pt, Spacer(1, 6 * mm)]

    # Righe
    rows = [[P(upper("Descrizione"), "th"), P(upper("Q.tà"), "th_r"), P(upper("Prezzo"), "th_r"),
             P(upper("Sconto"), "th_r"), P(upper("IVA"), "th_r"), P(upper("Imponibile"), "th_r")]]
    for d, q, pr, sc, iv, im in line_data:
        rows.append([P(d), P(q, "td_r"), P(pr, "td_r"), P(sc, "td_r"), P(iv, "td_r"), P(im, "td_r")])
    lt = Table(rows, colWidths=[W * f for f in (0.46, 0.08, 0.14, 0.09, 0.08, 0.15)], repeatRows=1)
    lt.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 6), ("RIGHTPADDING", (-1, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("LINEBELOW", (0, 0), (-1, 0), 0.75, INK), ("LINEBELOW", (0, 1), (-1, -1), 0.25, RULE),
    ]))
    story += [lt, Spacer(1, 8 * mm)]

    # Riepilogo IVA (sinistra) + totali (destra)
    vrows = [[P(upper("Aliquota IVA"), "th"), P(upper("Imponibile"), "th_r"), P(upper("Imposta"), "th_r")]]
    for rate in sorted(vat_aggr.keys()):
        vrows.append([P(f"{rate:g}%"), P(_money(vat_aggr[rate]["imponibile"]), "td_r"),
                      P(_money(vat_aggr[rate]["imposta"]), "td_r")])
    vt = Table(vrows, colWidths=[W * 0.14, W * 0.14, W * 0.14])
    vt.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                            ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                            ("LINEBELOW", (0, 0), (-1, 0), 0.5, INK2), ("LINEBELOW", (0, 1), (-1, -1), 0.25, RULE)]))
    trows = [[P("Imponibile", "small"), P(_money(subtotal), "td_r")],
             [P("IVA totale", "small"), P(_money(vat_total), "td_r")]]
    if bollo:
        trows.append([P("Bollo virtuale (DM 17/06/2014)", "small"), P(_money(bollo), "td_r")])
    trows.append([P(upper("Totale documento"), "label"),
                  P(_money(grand_total), "title", fontSize=15, leading=18, alignment=TA_RIGHT)])
    last = len(trows) - 1
    tt = Table(trows, colWidths=[W * 0.22, W * 0.18])
    tt.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                            ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                            ("VALIGN", (0, 0), (-1, -1), "BOTTOM"),
                            ("LINEABOVE", (0, last), (-1, last), 0.75, INK), ("TOPPADDING", (0, last), (-1, last), 7)]))
    bar = Table([[""]], colWidths=[W * 0.40], rowHeights=[1.6],
                style=TableStyle([("BACKGROUND", (0, 0), (-1, -1), ACC)]))
    pair = Table([[vt if len(vrows) > 1 else "", "", [tt, Spacer(1, 2 * mm), bar]]],
                 colWidths=[W * 0.44, W * 0.16, W * 0.40])
    pair.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                              ("VALIGN", (0, 0), (-1, -1), "TOP")]))
    story += [pair, Spacer(1, 10 * mm)]

    # Pagamento
    pay_method = invoice.payment_method or (tenant.payment_method_default if tenant else None)
    pay_terms = invoice.payment_terms_days or (tenant.payment_terms_default if tenant else None)
    iban = invoice.iban_snapshot or (tenant.iban if tenant else None)
    pay = []
    if pay_method:
        pay.append(("Modalità", _x(pay_method)))
    if pay_terms:
        pay.append(("Termini", f"{pay_terms} giorni" + (f" — scadenza {_fmt_date(invoice.due_date)}" if invoice.due_date else "")))
    if iban:
        pay.append(("IBAN", f"<font name='{sty['mono'].fontName}'>{_x(iban)}</font>"))
    if pay:
        pt = Table([[P(upper(k), "label") for k, _ in pay], [P(v, "value") for _, v in pay]],
                   colWidths=[W / len(pay)] * len(pay))
        pt.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 10),
                                ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
                                ("LINEABOVE", (0, 0), (-1, 0), 0.4, RULE), ("TOPPADDING", (0, 0), (-1, 0), 5),
                                ("VALIGN", (0, 0), (-1, -1), "TOP")]))
        story += [P("Pagamento", "h2"), pt, Spacer(1, 8 * mm)]

    if invoice.notes:
        story += [P(upper("Note"), "label"), Spacer(1, 1.5 * mm),
                  P(_x(invoice.notes).replace("\n", "<br/>"), "value", fontSize=8.5, leading=11.5), Spacer(1, 6 * mm)]
    footer_text = (tenant.invoice_footer if tenant else None)
    if footer_text:
        story += [P(_x(footer_text).replace("\n", "<br/>"), "small")]

    show_powered = bool(getattr(tenant, "show_powered_by", True)) if tenant else True
    footer_bits = [cedente_name, f"Tipo documento {invoice.doc_type or 'TD01'} ({doc_label})"]
    if show_powered:
        footer_bits.insert(1, "Generato con Claqo")
    story += [Spacer(1, 4 * mm), P(" · ".join(footer_bits), "small", fontSize=6.5)]

    doc.build(story, canvasmaker=numbered_canvas({"name": plain_name}, f"{doc_label} {invoice.number}",
                                                 font=sty["_font"]))
    return buf.getvalue()
