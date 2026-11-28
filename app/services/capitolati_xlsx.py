"""v3.5.0-alpha.172.294 — Export Excel (.xlsx) dei capitolati di consegna.

Un workbook con 6 fogli, leggibile da chi NON usa Claqo (fornitori, clienti,
reparto tecnico). A differenza di export-zip (JSON, round-trip verso Claqo),
qui l'obiettivo è la lettura umana: FK della tassonomia risolte in nomi,
JSON degli 8 blocchi appiattito in righe chiave/valore.

Fogli:
  1. Capitolati        — una riga per DeliveryTemplate (anagrafica + conteggi)
  2. Voci di consegna  — una riga per DeliveryItem, tassonomia risolta
  3. Tracce audio      — una riga per AudioTrackSpec (item-owned)
  4. Preset audio      — AudioConfigPreset + track_layout appiattito
  5. Specifiche        — gli 8 blocchi JSON in righe capitolato/blocco/chiave/valore
  6. Timeline / TC     — segmenti testa-coda per item (o default template)

Read-only: non tocca il DB.
"""
from __future__ import annotations
from app.services import csv_safe as _csv_safe  # v3.5.0-alpha.172.322 — export senza formule iniettate

import json
from io import BytesIO
from typing import Any

from sqlalchemy.orm import Session

from app.models.models import (
    AudioChannelConfig,
    AudioCodec,
    AudioConfigPreset,
    AudioMixType,
    AudioTrackSpec,
    Container,
    DeliveryItem,
    DeliveryTemplate,
    FrameRate,
    MixStandard,
    Package,
    PriceItem,
    Resolution,
    VideoCodec,
)
from app.services.clock import now_utc

INDIGO = "6272F5"
GREY = "EEF0FB"

SPEC_BLOCKS = [
    ("video_specs", "Video"),
    ("audio_specs", "Audio"),
    ("text_specs", "Testi / sottotitoli"),
    ("head_format", "Testa (bars/slate/TC)"),
    ("textless_format", "Textless"),
    ("naming_convention", "Naming"),
    ("archive_specs", "Archiviazione"),
    ("metadata_requirements", "Metadata"),
]


def _names(db: Session, model) -> dict[int, str]:
    return {r.id: r.name for r in db.query(model).all()}


def _flatten(value: Any, prefix: str = "") -> list[tuple[str, str]]:
    """Appiattisce un blocco JSON in coppie (chiave_puntata, valore stringa).

    Le liste di scalari restano su una riga (join con ', '); le liste di
    oggetti si espandono con indice, così il capitolato resta leggibile
    senza perdere dettaglio.
    """
    out: list[tuple[str, str]] = []
    if value is None or value == "":
        return out
    if isinstance(value, dict):
        for k, v in value.items():
            out.extend(_flatten(v, f"{prefix}.{k}" if prefix else str(k)))
    elif isinstance(value, list):
        if all(not isinstance(x, (dict, list)) for x in value):
            if value:
                out.append((prefix, ", ".join("" if x is None else str(x) for x in value)))
        else:
            for i, x in enumerate(value, 1):
                out.extend(_flatten(x, f"{prefix}[{i}]"))
    elif isinstance(value, bool):
        out.append((prefix, "sì" if value else "no"))
    else:
        out.append((prefix, str(value)))
    return out


def _as_obj(raw: Any) -> Any:
    """I blocchi sono colonne JSON, ma un DB migrato a mano può contenere
    stringhe JSON: normalizza entrambi i casi."""
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except Exception:
            return raw
    return raw


def _yn(v: Any) -> str:
    return "sì" if v else "no"


def build_capitolati_xlsx(db: Session, templates: list[DeliveryTemplate]) -> bytes:
    """Costruisce il workbook per i template dati (già filtrati per tenant)."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    tpl_ids = [t.id for t in templates]
    items: list[DeliveryItem] = []
    tracks: list[AudioTrackSpec] = []
    presets: list[AudioConfigPreset] = []
    if tpl_ids:
        items = (
            db.query(DeliveryItem)
            .filter(DeliveryItem.delivery_template_id.in_(tpl_ids))
            .order_by(DeliveryItem.delivery_template_id, DeliveryItem.sort_order, DeliveryItem.id)
            .all()
        )
        item_ids = [i.id for i in items]
        if item_ids:
            tracks = (
                db.query(AudioTrackSpec)
                .filter(AudioTrackSpec.delivery_item_id.in_(item_ids))
                .order_by(AudioTrackSpec.delivery_item_id, AudioTrackSpec.sort_order, AudioTrackSpec.id)
                .all()
            )
        presets = (
            db.query(AudioConfigPreset)
            .filter(AudioConfigPreset.delivery_template_id.in_(tpl_ids))
            .order_by(AudioConfigPreset.delivery_template_id, AudioConfigPreset.sort_order)
            .all()
        )

    pkg = _names(db, Package)
    cont = _names(db, Container)
    vcod = _names(db, VideoCodec)
    reso = _names(db, Resolution)
    frate = _names(db, FrameRate)
    chcfg = _names(db, AudioChannelConfig)
    mixt = _names(db, AudioMixType)
    mixstd = _names(db, MixStandard)
    acod = _names(db, AudioCodec)
    price = {
        r.id: f"{r.code} — {r.name}" if getattr(r, "code", None) else r.name
        for r in db.query(PriceItem).all()
    }

    tpl_by_id = {t.id: t for t in templates}
    items_by_tpl: dict[int, list[DeliveryItem]] = {}
    for it in items:
        items_by_tpl.setdefault(it.delivery_template_id, []).append(it)
    tracks_by_item: dict[int, list[AudioTrackSpec]] = {}
    for tr in tracks:
        tracks_by_item.setdefault(tr.delivery_item_id, []).append(tr)

    wb = Workbook()
    indigo_fill = PatternFill(start_color=INDIGO, end_color=INDIGO, fill_type="solid")
    grey_fill = PatternFill(start_color=GREY, end_color=GREY, fill_type="solid")
    white_bold = Font(bold=True, color="FFFFFF")

    def _sheet(title: str, header: list[str], widths: list[int], subtitle: str = ""):
        ws = wb.create_sheet(title)
        ws.append([title])
        ws["A1"].font = Font(bold=True, size=14, color=INDIGO)
        ws.append([subtitle or f"Claqo — generato {now_utc().strftime('%Y-%m-%d %H:%M UTC')}"])
        ws["A2"].font = Font(size=9, color="808080")
        ws.append([])
        ws.append(header)
        hrow = ws.max_row
        for cell in ws[hrow]:
            cell.font = white_bold
            cell.fill = indigo_fill
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        for i, w in enumerate(widths[: len(header)], start=1):
            ws.column_dimensions[get_column_letter(i)].width = w
        # NB: usare ws.cell(row=hrow+1) qui creerebbe una riga vuota prima dei
        # dati (openpyxl materializza la cella), sfasando zebra e append.
        ws.freeze_panes = f"A{hrow + 1}"
        ws.auto_filter.ref = f"A{hrow}:{get_column_letter(len(header))}{hrow}"
        return ws

    def _zebra(ws, first_data_row: int):
        """Riga grigia alternata: su fogli lunghi è l'unica cosa che tiene
        leggibile una riga da 20 colonne."""
        for r in range(first_data_row, ws.max_row + 1):
            if (r - first_data_row) % 2 == 1:
                for c in range(1, ws.max_column + 1):
                    ws.cell(row=r, column=c).fill = grey_fill

    # ── 1. Capitolati ───────────────────────────────────────────────
    hdr = ["Codice", "Nome", "Emittente", "Versione", "Attivo", "Voci",
           "Da rivedere", "Blocchi compilati", "TC start", "Program start",
           "Origine AI", "Confidenza", "Documento sorgente", "Descrizione"]
    ws = _sheet("Capitolati", hdr, [26, 42, 26, 9, 8, 7, 11, 16, 12, 13, 10, 11, 34, 60])
    first = ws.max_row + 1
    for t in templates:
        its = items_by_tpl.get(t.id, [])
        act = [i for i in its if i.is_active]
        filled = sum(1 for b, _ in SPEC_BLOCKS if _as_obj(getattr(t, b, None)))
        ws.append([
            t.code, t.name, t.broadcaster or "", t.version or "", _yn(t.is_active),
            len(act), sum(1 for i in act if i.pending_review), f"{filled}/8",
            t.default_tc_start or "", t.default_program_start or "",
            _yn(t.ai_generated),
            round((t.ai_confidence or 0) * 100) / 100 if t.ai_confidence else "",
            t.source_document_name or "", (t.description or "")[:1000],
        ])
    _zebra(ws, first)

    # ── 2. Voci di consegna ─────────────────────────────────────────
    hdr = ["Capitolato", "#", "Voce", "Package", "Container", "Codec video",
           "Bit depth", "Chroma", "Risoluzione", "Aspect", "Frame rate", "Scan",
           "Color space", "Primaries", "HDR", "Sottotitoli", "Lingue sub",
           "Tracce audio", "Config audio", "Supporto fisico", "Qtà", "Unità",
           "Voce listino", "Da rivedere", "Attiva", "Note"]
    ws = _sheet("Voci di consegna", hdr,
                [24, 5, 40, 18, 16, 24, 9, 9, 18, 9, 14, 12, 18, 12, 9, 18, 14,
                 10, 14, 14, 7, 8, 30, 11, 8, 50])
    first = ws.max_row + 1
    for t in templates:
        for n, it in enumerate(items_by_tpl.get(t.id, []), 1):
            trks = tracks_by_item.get(it.id, [])
            ws.append([
                t.code, n, it.name,
                pkg.get(it.package_id, ""), cont.get(it.container_id, ""),
                vcod.get(it.video_codec_id, ""), it.video_bit_depth or "",
                it.chroma_subsampling or "", reso.get(it.resolution_id, ""),
                it.aspect_ratio or "", frate.get(it.frame_rate_id, ""),
                it.scan_type or "", it.color_space or "", it.color_primaries or "",
                it.hdr_format or "", it.subtitle_format or "",
                ", ".join(it.subtitle_languages or []),
                len(trks), it.audio_config_code or "",
                (it.physical_media_kind or "sì") if it.requires_physical else "",
                it.suggested_qty if it.suggested_qty is not None else "",
                it.suggested_unit or "",
                price.get(it.suggested_price_item_id, ""),
                _yn(it.pending_review), _yn(it.is_active), (it.notes or "")[:1000],
            ])
    _zebra(ws, first)

    # ── 3. Tracce audio ─────────────────────────────────────────────
    hdr = ["Capitolato", "Voce", "#", "Traccia", "Canali", "Tipo mix",
           "Standard mix", "Codec", "Sample rate", "Bit depth", "Opzionale", "Note"]
    ws = _sheet("Tracce audio", hdr, [24, 40, 5, 28, 18, 18, 22, 22, 12, 10, 11, 44])
    first = ws.max_row + 1
    for t in templates:
        for it in items_by_tpl.get(t.id, []):
            for n, tr in enumerate(tracks_by_item.get(it.id, []), 1):
                ws.append([
                    t.code, it.name, n, tr.track_label,
                    chcfg.get(tr.channel_config_id, ""), mixt.get(tr.mix_type_id, ""),
                    mixstd.get(tr.mix_standard_id, ""), acod.get(tr.audio_codec_id, ""),
                    tr.sample_rate_hz or "", tr.bit_depth or "",
                    _yn(tr.is_optional), (tr.notes or "")[:500],
                ])
    _zebra(ws, first)

    # ── 4. Preset audio ─────────────────────────────────────────────
    hdr = ["Capitolato", "Codice", "Nome", "#", "Traccia", "Canali", "Tipo mix",
           "Standard", "Codec", "Sample rate", "Bit depth", "Descrizione"]
    ws = _sheet("Preset audio", hdr, [24, 12, 32, 5, 28, 18, 18, 20, 20, 12, 10, 40])
    first = ws.max_row + 1
    for p in presets:
        t = tpl_by_id.get(p.delivery_template_id)
        layout = p.track_layout or []
        if not layout:
            ws.append([t.code if t else "", p.code, p.name, "", "", "", "", "",
                       "", "", "", p.description or ""])
            continue
        for n, tr in enumerate(layout, 1):
            tr = tr if isinstance(tr, dict) else {"track_label": str(tr)}
            ws.append([
                t.code if t else "", p.code, p.name, n,
                tr.get("track_label", ""), tr.get("channel_config", ""),
                tr.get("mix_type", ""), tr.get("mix_standard", ""),
                tr.get("codec", ""), tr.get("sample_rate", ""),
                tr.get("bit_depth", ""), p.description or "",
            ])
    _zebra(ws, first)

    # ── 5. Specifiche (8 blocchi) ───────────────────────────────────
    hdr = ["Capitolato", "Blocco", "Campo", "Valore"]
    ws = _sheet("Specifiche", hdr, [24, 24, 42, 90])
    first = ws.max_row + 1
    for t in templates:
        for attr, label in SPEC_BLOCKS:
            data = _as_obj(getattr(t, attr, None))
            rows = _flatten(data)
            if not rows:
                continue
            for k, v in rows:
                ws.append([t.code, label, k, v[:2000]])
    _zebra(ws, first)
    for r in range(first, ws.max_row + 1):
        ws.cell(row=r, column=4).alignment = Alignment(wrap_text=True, vertical="top")

    # ── 6. Timeline / TC ────────────────────────────────────────────
    hdr = ["Capitolato", "Voce", "#", "Tipo", "Etichetta", "TC in", "TC out",
           "Durata", "Reel", "Note"]
    ws = _sheet("Timeline TC", hdr, [24, 38, 5, 16, 30, 14, 14, 12, 8, 40])
    first = ws.max_row + 1
    for t in templates:
        segs = _as_obj(t.default_timeline_segments) or []
        for n, s in enumerate(segs if isinstance(segs, list) else [], 1):
            s = s if isinstance(s, dict) else {}
            ws.append([t.code, "(default capitolato)", n, s.get("kind", ""),
                       s.get("label", ""), s.get("tc_in", ""), s.get("tc_out", ""),
                       s.get("duration", ""), s.get("reel", ""), s.get("notes", "")])
        for it in items_by_tpl.get(t.id, []):
            segs = _as_obj(it.timeline_segments) or []
            for n, s in enumerate(segs if isinstance(segs, list) else [], 1):
                s = s if isinstance(s, dict) else {}
                ws.append([t.code, it.name, n, s.get("kind", ""), s.get("label", ""),
                           s.get("tc_in", ""), s.get("tc_out", ""), s.get("duration", ""),
                           s.get("reel", ""), s.get("notes", "")])
    _zebra(ws, first)

    # Il foglio vuoto creato da Workbook() non serve: i nostri sono tutti
    # create_sheet, quindi "Sheet" resta orfano in testa.
    if "Sheet" in wb.sheetnames:
        del wb["Sheet"]

    buf = BytesIO()
    _csv_safe.sanitize_workbook(wb)
    wb.save(buf)
    return buf.getvalue()
