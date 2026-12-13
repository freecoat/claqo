"""Bolle di entrata/uscita firmate — porting Frame MAM, fase 2.

v3.5.0-alpha.172.314. Regole (dal MAM, applicate qui lato server):

- il numero arriva dal server (NumberingConfig "ddt", unico per tenant);
- creando la bolla, ogni riga con un supporto genera un AssetMovement
  (ingest/outgest) con lo stesso numero e aggiorna stato e location del
  supporto (fase 1);
- dopo la PRIMA firma il contenuto non si modifica più (righe comprese);
- con entrambe le firme (azienda + cliente) la bolla si sigilla: firmata,
  data, impronta SHA-256 di dati + righe + firme;
- "verifica integrità" ricalcola l'impronta e la confronta con quella salvata;
- una bolla firmata non si annulla né si cancella; una non firmata si annulla
  con motivo (i movimenti restano: lo stato dei supporti va corretto a mano).
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
from datetime import date, datetime
from typing import Optional

from fastapi import HTTPException
from sqlalchemy.orm import Session, selectinload

from app.context import current_tenant_id
from app.models import (
    AssetMovement, AssetMovementType, Client, DeliveryNote, DeliveryNoteLine,
    DeliveryNoteSignature, PhysicalAsset, PhysicalAssetKind, Project, Tenant,
)
from app.services.clock import now_utc
from app.services.physical_archive import get_location, record_location_move, user_label

PARTIES = ("company", "client")
MAX_SIGNATURE_BYTES = 400 * 1024
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


# ── Snapshot mittente / destinatario ─────────────────────────

def sender_snapshot(db: Session) -> dict:
    t = db.query(Tenant).filter(Tenant.id == current_tenant_id()).first()
    if not t:
        return {}
    zip_city = " ".join(x for x in (t.zip_code, t.city, f"({t.province})" if t.province else None) if x)
    return {
        "name": t.legal_name or t.name,
        "address": t.street_address or t.address or "",
        "zip_city": zip_city,
        "country": t.country or "",
        "vat_number": t.vat_number or "",
        "email": t.email or "",
        "phone": t.phone or "",
        "website": t.website or "",
        "city": t.city or "",
    }


def client_address(c: Client) -> dict:
    zip_city = " ".join(x for x in (c.zip_code, c.city, f"({c.province})" if c.province else None) if x)
    return {"name": c.name, "address": c.address or "", "zip_city": zip_city,
            "country": c.country or "", "attn": c.contact_name or ""}


# ── Numerazione ──────────────────────────────────────────────

def next_number(db: Session, project_code: Optional[str]) -> str:
    """Numero dal NumberingConfig "ddt", unico fra bolle e movimenti del tenant."""
    from app.services.numbering import gen_doc_code
    tid = current_tenant_id()
    for _ in range(50):
        code, _seq = gen_doc_code(db, "ddt", tenant_id=tid, project_code=project_code)
        clash = db.query(DeliveryNote.id).filter(
            DeliveryNote.tenant_id == tid, DeliveryNote.number == code).first() or \
            db.query(AssetMovement.id).filter(
                AssetMovement.tenant_id == tid, AssetMovement.delivery_note_number == code).first()
        if not clash:
            return code
    raise HTTPException(409, "Numerazione bolle non disponibile: controlla il formato in Impostazioni → Numerazione (DDT)")


# ── Lettura ──────────────────────────────────────────────────

def get_note(db: Session, note_id: int) -> DeliveryNote:
    n = db.query(DeliveryNote).options(
        selectinload(DeliveryNote.lines), selectinload(DeliveryNote.signatures),
    ).filter(DeliveryNote.id == note_id, DeliveryNote.tenant_id == current_tenant_id()).first()
    if not n:
        raise HTTPException(404, "Bolla non trovata")
    return n


def _iso(v) -> Optional[str]:
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.replace(microsecond=0).isoformat() + "Z"
    return v.isoformat()


def status_of(n: DeliveryNote) -> str:
    if n.is_cancelled:
        return "cancelled"
    if n.is_signed:
        return "signed"
    return "partially_signed" if n.signatures else "to_sign"


def note_dict(db: Session, n: DeliveryNote, *, full: bool = True) -> dict:
    client = db.query(Client).filter(Client.id == n.client_id).first()
    proj = db.query(Project).filter(Project.id == n.project_id).first() if n.project_id else None
    d = {
        "id": n.id, "number": n.number, "direction": n.direction, "note_date": _iso(n.note_date),
        "client_id": n.client_id, "client_name": client.name if client else None,
        "project_id": n.project_id, "project_code": proj.code if proj else None,
        "project_title": proj.title if proj else None,
        "referent": n.referent, "po": n.po, "notes": n.notes,
        "status": status_of(n), "is_signed": n.is_signed, "signed_at": _iso(n.signed_at),
        "hash_sha256": n.hash_sha256, "is_cancelled": n.is_cancelled,
        "cancelled_at": _iso(n.cancelled_at), "cancel_reason": n.cancel_reason,
        "cancelled_by_name": n.cancelled_by_name,
        "operator_name": n.operator_name, "line_count": len(n.lines),
        "signed_parties": sorted(s.party for s in n.signatures),
        "pdf_url": f"/physical-assets/delivery-notes/api/{n.id}/pdf",
    }
    if full:
        aids = [l.physical_asset_id for l in n.lines if l.physical_asset_id]
        amap = {a.id: a for a in db.query(PhysicalAsset).filter(PhysicalAsset.id.in_(aids)).all()} if aids else {}
        d["recipient"] = n.recipient or {}
        d["sender"] = n.sender or {}
        d["lines"] = [{
            "pos": l.pos, "item_label": l.item_label, "contents": l.contents,
            "physical_asset_id": l.physical_asset_id, "movement_id": l.movement_id,
            "asset_label": amap[l.physical_asset_id].label if l.physical_asset_id in amap else None,
            "asset_kind": (amap[l.physical_asset_id].kind.value
                           if l.physical_asset_id in amap and amap[l.physical_asset_id].kind else None),
            "asset_serial": amap[l.physical_asset_id].serial_number if l.physical_asset_id in amap else None,
        } for l in n.lines]
        d["signatures"] = [{
            "party": s.party, "signer_name": s.signer_name, "signed_at": _iso(s.signed_at),
            "image_png": s.image_png,
        } for s in n.signatures]
    return d


# ── Impronta ─────────────────────────────────────────────────

def compute_hash(n: DeliveryNote) -> str:
    """SHA-256 di dati, righe e firme (immagini incluse via il loro hash).
    JSON canonico: chiavi ordinate, nessuno spazio, UTF-8."""
    payload = {
        "number": n.number,
        "direction": n.direction,
        "note_date": _iso(n.note_date),
        "client_id": n.client_id,
        "project_id": n.project_id,
        "referent": n.referent,
        "po": n.po,
        "notes": n.notes,
        "recipient": n.recipient or {},
        "sender": n.sender or {},
        "lines": [{"pos": l.pos, "physical_asset_id": l.physical_asset_id, "movement_id": l.movement_id,
                   "item_label": l.item_label, "contents": l.contents}
                  for l in sorted(n.lines, key=lambda x: x.pos)],
        "signatures": [{"party": s.party, "signer_name": s.signer_name, "signed_at": _iso(s.signed_at),
                        "image_sha256": hashlib.sha256((s.image_png or "").encode("utf-8")).hexdigest()}
                       for s in sorted(n.signatures, key=lambda x: x.party)],
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def verify(n: DeliveryNote) -> dict:
    calc = compute_hash(n)
    return {"number": n.number, "is_signed": n.is_signed, "signed_at": _iso(n.signed_at),
            "stored": n.hash_sha256, "computed": calc,
            "intact": bool(n.is_signed and n.hash_sha256 and n.hash_sha256 == calc)}


# ── Creazione ────────────────────────────────────────────────

def create_note(db: Session, *, direction: str, client_id: int, project_id: Optional[int],
                note_date: datetime, referent: Optional[str], po: Optional[str],
                notes: Optional[str], recipient: Optional[dict], lines: list[dict],
                intake_location_id: Optional[int], user) -> DeliveryNote:
    """`lines`: [{physical_asset_id?, item_label, contents, create_asset?, kind?}]."""
    tid = current_tenant_id()
    if direction not in ("in", "out"):
        raise HTTPException(400, "Tipo di bolla non valido (in/out)")
    client = db.query(Client).filter(Client.id == client_id, Client.tenant_id == tid).first()
    if not client:
        raise HTTPException(400, "Cliente non trovato")
    proj = None
    if project_id:
        proj = db.query(Project).filter(Project.id == project_id, Project.tenant_id == tid).first()
        if not proj:
            raise HTTPException(400, "Progetto non trovato")
    if intake_location_id and not get_location(db, intake_location_id):
        raise HTTPException(400, "Location non trovata")
    clean_lines = []
    seen_assets = set()
    for raw in lines or []:
        aid = raw.get("physical_asset_id") or None
        label = (raw.get("item_label") or "").strip()[:255]
        contents = (raw.get("contents") or "").strip() or None
        asset = None
        if aid:
            asset = db.query(PhysicalAsset).filter(
                PhysicalAsset.id == aid, PhysicalAsset.tenant_id == tid,
                PhysicalAsset.deleted_at.is_(None)).first()
            if not asset:
                raise HTTPException(400, f"Supporto #{aid} non trovato")
            if aid in seen_assets:
                raise HTTPException(400, f"Il supporto {asset.label} è presente due volte")
            seen_assets.add(aid)
            if direction == "out" and (asset.archive_status or "in_archive") == "out":
                raise HTTPException(400, f"Il supporto {asset.label} risulta già uscito")
            label = label or asset.volume or asset.label
        if not label and not contents:
            continue
        clean_lines.append({"asset": asset, "label": label or "(senza nome)", "contents": contents,
                            "create": bool(raw.get("create_asset")) and not asset and direction == "in",
                            "kind": raw.get("kind") or "other"})
    if not clean_lines:
        raise HTTPException(400, "Aggiungi almeno un materiale")

    number = next_number(db, proj.code if proj else None)
    rec = dict(recipient or {}) or client_address(client)
    rec = {k: (str(rec.get(k) or "")[:300]) for k in ("name", "address", "zip_city", "country", "attn")}
    rec["name"] = rec["name"] or client.name
    note = DeliveryNote(
        tenant_id=tid, number=number, direction=direction, note_date=note_date,
        client_id=client.id, project_id=proj.id if proj else None,
        referent=(referent or "").strip()[:160] or None, po=(po or "").strip()[:120] or None,
        notes=(notes or "").strip() or None, recipient=rec, sender=sender_snapshot(db),
        operator_user_id=getattr(user, "id", None), operator_name=user_label(user),
        created_at=now_utc(),
    )
    db.add(note); db.flush()

    who = note.referent or client.name
    sender_name = (note.sender or {}).get("name") or ""
    for i, ln in enumerate(clean_lines, start=1):
        asset = ln["asset"]
        if ln["create"]:
            asset = _create_asset_from_line(db, ln, note, proj, client, user)
        movement = None
        if asset:
            movement = AssetMovement(
                tenant_id=tid, physical_asset_id=asset.id,
                movement_type=AssetMovementType.ingest if direction == "in" else AssetMovementType.outgest,
                delivery_note_number=number, movement_date=note_date,
                from_party=client.name if direction == "in" else sender_name,
                to_party=sender_name if direction == "in" else client.name,
                to_address=", ".join(x for x in (rec.get("address"), rec.get("zip_city")) if x) or None
                if direction == "out" else None,
                to_contact=note.referent if direction == "out" else None,
                from_contact=note.referent if direction == "in" else None,
                client_id=client.id, contents_description=ln["contents"],
                notes=note.notes, created_by_user_id=getattr(user, "id", None),
            )
            db.add(movement); db.flush()
            if direction == "out":
                asset.archive_status = "out"
                asset.logistics_status = "delivered_external"
                asset.withdrawn_by = who[:160]
                asset.withdrawn_at = note_date.date()
                record_location_move(db, asset, None, via="outgest", note=f"bolla {number}", user=user)
            else:
                asset.archive_status = "in_archive"
                asset.logistics_status = "in_storage"
                if not asset.deposited_at:
                    asset.deposited_by = who[:160]
                    asset.deposited_at = note_date.date()
                if intake_location_id:
                    record_location_move(db, asset, intake_location_id, via="ingest",
                                         note=f"bolla {number}", user=user)
        db.add(DeliveryNoteLine(
            tenant_id=tid, note_id=note.id, pos=i,
            physical_asset_id=asset.id if asset else None,
            movement_id=movement.id if movement else None,
            item_label=ln["label"], contents=ln["contents"],
        ))
    db.flush()
    return note


def _create_asset_from_line(db: Session, ln: dict, note: DeliveryNote, proj, client, user) -> PhysicalAsset:
    from app.services.asset_numbering import next_label
    from app.services.asset_qr import new_token
    from app.models import AssetOwnerType
    try:
        kind = PhysicalAssetKind(ln["kind"])
    except ValueError:
        kind = PhysicalAssetKind.other
    label = next_label(db, kind.value, tenant_id=note.tenant_id) or ln["label"]
    a = PhysicalAsset(
        tenant_id=note.tenant_id, kind=kind, label=label[:255], volume=ln["label"][:160],
        description=ln["contents"], project_id=proj.id if proj else None,
        owner_type=AssetOwnerType.client, owner_client_id=client.id,
        qr_code_token=new_token(), logistics_status="in_storage", archive_status="in_archive",
        is_internal_archive=True,
    )
    db.add(a); db.flush()
    return a


# ── Modifica / firma / annullamento ──────────────────────────

def assert_editable(n: DeliveryNote):
    if n.is_cancelled:
        raise HTTPException(409, f"La bolla {n.number} è annullata")
    if n.is_signed or n.signatures:
        raise HTTPException(409, f"La bolla {n.number} ha già una firma: per cambiarla va annullata e rifatta")


def _decode_png(data_url: str) -> bytes:
    prefix = "data:image/png;base64,"
    if not data_url or not data_url.startswith(prefix):
        raise HTTPException(400, "Firma non valida (atteso PNG)")
    try:
        raw = base64.b64decode(data_url[len(prefix):], validate=True)
    except Exception:
        raise HTTPException(400, "Firma non valida (base64)")
    if not raw.startswith(PNG_MAGIC):
        raise HTTPException(400, "Firma non valida (non è un PNG)")
    if len(raw) > MAX_SIGNATURE_BYTES:
        raise HTTPException(413, "Immagine della firma troppo grande")
    # Decodifica completa: un PNG troncato/corrotto romperebbe il PDF.
    try:
        from PIL import Image as _PIL
        with _PIL.open(io.BytesIO(raw)) as im:
            im.load()
            if im.width < 1 or im.height < 1 or im.width > 4000 or im.height > 4000:
                raise ValueError("dimensioni")
    except Exception:
        raise HTTPException(400, "Firma non valida (immagine illeggibile)")
    return raw


def sign(db: Session, n: DeliveryNote, *, party: str, signer_name: str, image_png: str,
         user, device: Optional[str], ip: Optional[str]) -> DeliveryNote:
    if party not in PARTIES:
        raise HTTPException(400, "Parte non valida (company/client)")
    if n.is_cancelled:
        raise HTTPException(409, f"La bolla {n.number} è annullata: non si possono aggiungere firme")
    if n.is_signed:
        raise HTTPException(409, f"La bolla {n.number} è già firmata")
    if any(s.party == party for s in n.signatures):
        raise HTTPException(409, "Questa parte ha già firmato")
    name = (signer_name or "").strip()
    if not name:
        raise HTTPException(400, "Indica il nome del firmatario")
    _decode_png(image_png)
    sig = DeliveryNoteSignature(
        tenant_id=n.tenant_id, note_id=n.id, party=party, signer_name=name[:160],
        image_png=image_png, signed_at=now_utc().replace(microsecond=0),
        operator_user_id=getattr(user, "id", None),
        device=(device or "")[:200] or None, ip=(ip or "")[:64] or None,
    )
    n.signatures.append(sig)
    db.flush()
    if {s.party for s in n.signatures} >= set(PARTIES):
        n.is_signed = True
        n.signed_at = now_utc().replace(microsecond=0)
        n.hash_sha256 = compute_hash(n)
    return n


def cancel(db: Session, n: DeliveryNote, *, reason: str, user) -> DeliveryNote:
    if n.is_signed:
        raise HTTPException(409, f"La bolla {n.number} è firmata e non può essere annullata")
    if n.is_cancelled:
        raise HTTPException(409, f"La bolla {n.number} è già annullata")
    if not (reason or "").strip():
        raise HTTPException(400, "Indica il motivo dell'annullamento")
    n.is_cancelled = True
    n.cancelled_at = now_utc()
    n.cancel_reason = reason.strip()
    n.cancelled_by_name = user_label(user)
    return n


# ── PDF ──────────────────────────────────────────────────────

def render_pdf(db: Session, n: DeliveryNote) -> bytes:
    """Documento A4: mittente/destinatario, riferimenti, righe, note, firme,
    impronta. Tutto dai dati salvati (snapshot), mai dall'anagrafica attuale.

    v3.5.0-alpha.172.365 — stile comune "svizzero pulito" (pdf_style.py),
    stessi contenuti. Logo, colore e carattere dell'azienda sono solo grafica.
    """
    from xml.sax.saxutils import escape as x
    from reportlab.lib.enums import TA_RIGHT
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import Image, Paragraph, Spacer, Table, TableStyle
    from app.services.branding import get_branding
    from app.services.pdf_style import (INK, RULE, header_block, make_styles, numbered_canvas,
                                        swiss_doc, upper, usable_width)

    d = note_dict(db, n)
    out = n.direction == "out"
    S, R = d["sender"], d["recipient"]
    brand = get_branding(db, getattr(n, "tenant_id", None))
    logo = brand.get("logo_path")
    if logo:
        try:
            from PIL import Image as _PIL
            with _PIL.open(logo) as _im:
                _im.verify()
        except Exception:
            logo = None  # logo illeggibile: la bolla esce comunque, senza logo
    head_brand = {"name": S.get("name") or brand.get("name"), "logo_path": logo,
                  "brand_color": brand.get("brand_color")}
    sty = make_styles(brand.get("pdf_font") or "helvetica")
    Bf = sty["td_b"].fontName

    def P(text, style="td", **kw):
        return Paragraph(text, sty[style] if not kw else ParagraphStyle("d", parent=sty[style], **kw))

    def addr(o):
        return "<br/>".join(x(str(v)) for v in (o.get("address"), o.get("zip_city"),
                                                  o.get("country") if (o.get("country") or "").upper() not in ("", "IT", "ITALIA", "ITALY") else "")
                            if v)

    buf = io.BytesIO()
    kind = f"Bolla di {'consegna' if out else 'ricezione'}"
    doc = swiss_doc(buf, title=f"Bolla {n.number}", brand=head_brand)
    W = usable_width(doc)
    state = ("Annullata" if n.is_cancelled else "Firmata elettronicamente" if n.is_signed
             else "In attesa di firma")
    state_col = "#b91c1c" if n.is_cancelled else "#15803d" if n.is_signed else "#b45309"
    when = n.note_date.strftime("%d/%m/%Y %H:%M") if n.note_date else ""
    state_p = P(f"<font name='{Bf}' color='{state_col}'>{x(state)}</font>", "value")
    meta = [("Data", f"{S.get('city') + ', ' if S.get('city') else ''}{when}"), ("Stato", state_p)]
    if d.get("project_code"):
        meta.append(("Progetto", f"{d['project_code']} — {d.get('project_title') or ''}"))
    el = header_block(doc, head_brand, kind=kind, title="", title_html=x(n.number), sty=sty, meta=meta)

    frm, to = (S, R) if out else (R, S)
    parties = Table([
        [P(upper("Mittente"), "label"), P(upper("Destinatario"), "label")],
        [P(f"<font name='{Bf}'>{x(frm.get('name') or '')}</font><br/>{addr(frm)}", "value"),
         P(f"Spett.le <font name='{Bf}'>{x(to.get('name') or '')}</font><br/>{addr(to)}"
           + (f"<br/>C.a. {x(R.get('attn'))}" if out and R.get("attn") else ""), "value")],
    ], colWidths=[W * 0.5, W * 0.5])
    parties.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"),
                                 ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 12),
                                 ("TOPPADDING", (0, 0), (-1, 0), 0), ("BOTTOMPADDING", (0, 0), (-1, 0), 3)]))
    el += [parties, Spacer(1, 6 * mm)]

    refs = []
    if n.po:
        refs.append(("Preventivo / PO", x(n.po)))
    if n.referent:
        refs.append((f"Referente che {'ritira' if out else 'consegna'}", x(n.referent)))
    refs.append(("Operatore", x(n.operator_name or "—")))
    rt = Table([[P(upper(k), "label") for k, _ in refs], [P(v, "value") for _, v in refs]],
               colWidths=[W / len(refs)] * len(refs))
    rt.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 10),
                            ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
                            ("LINEABOVE", (0, 0), (-1, 0), 0.4, RULE), ("TOPPADDING", (0, 0), (-1, 0), 5)]))
    el += [rt, Spacer(1, 8 * mm)]

    rows = [[P("#", "th"), P(upper("Materiale"), "th"), P(upper("Contenuto"), "th")]]
    for l in d["lines"]:
        sub = " · ".join(v for v in (l.get("asset_label"), (l.get("asset_kind") or "").upper(),
                                      f"S/N {l['asset_serial']}" if l.get("asset_serial") else None) if v)
        rows.append([P(str(l["pos"]), "small"),
                     P(f"<font name='{Bf}'>{x(l['item_label'])}</font>"
                       + (f"<br/><font size=7 color='#8a8a8a'>{x(sub)}</font>" if sub else "")),
                     P(x(l.get("contents") or "").replace("\n", "<br/>"))])
    lt = Table(rows, colWidths=[W * 0.06, W * 0.38, W * 0.56], repeatRows=1)
    lt.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"),
                            ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                            ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                            ("LINEBELOW", (0, 0), (-1, 0), 0.75, INK), ("LINEBELOW", (0, 1), (-1, -1), 0.25, RULE)]))
    el.append(lt)
    if n.notes:
        el += [Spacer(1, 6 * mm), P(upper("Note"), "label"), Spacer(1, 1.5 * mm),
               P(x(n.notes).replace("\n", "<br/>"), "value")]
    if n.is_cancelled:
        el += [Spacer(1, 6 * mm), P(
            f"<font color='#b91c1c' name='{Bf}'>Annullata</font> il "
            f"{n.cancelled_at.strftime('%d/%m/%Y %H:%M') if n.cancelled_at else ''}"
            f" da {x(n.cancelled_by_name or '')}: {x(n.cancel_reason or '')}", "value")]
    el.append(Spacer(1, 12 * mm))

    sigs = {s["party"]: s for s in d["signatures"]}
    roles = ([("company", "Consegna", S.get("name")), ("client", "Riceve", R.get("name"))] if out
             else [("client", "Consegna", R.get("name")), ("company", "Riceve", S.get("name"))])
    cells = []
    for party, lab, ent in roles:
        s = sigs.get(party)
        parts = [P(upper(lab), "label"), P(x(ent or ""), "value"), Spacer(1, 2 * mm)]
        if s:
            # Immagine verificata qui (Image di ReportLab la legge solo in build():
            # un PNG rovinato farebbe fallire l'intero PDF).
            try:
                from PIL import Image as _PIL
                raw = base64.b64decode(s["image_png"].split(",", 1)[1])
                with _PIL.open(io.BytesIO(raw)) as im:
                    im.load()
                img = Image(io.BytesIO(raw), width=60 * mm, height=22 * mm, kind="proportional")
                img.hAlign = "LEFT"
                parts.append(img)
            except Exception:
                parts.append(P("<font color='#b91c1c'>[immagine della firma illeggibile]</font>"))
            signed = s["signed_at"][:16].replace("T", " ") if s.get("signed_at") else ""
            parts.append(P(f"{x(s['signer_name'])}<br/><font size=7 color='#8a8a8a'>firmato il {x(signed)} UTC</font>"))
        else:
            parts += [Spacer(1, 22 * mm), P("in attesa di firma", "small")]
        cells.append(parts)
    st = Table([[cells[0], "", cells[1]]], colWidths=[W * 0.45, W * 0.10, W * 0.45])
    st.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"),
                            ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                            ("LINEABOVE", (0, 0), (0, 0), 0.75, INK), ("LINEABOVE", (2, 0), (2, 0), 0.75, INK),
                            ("TOPPADDING", (0, 0), (-1, -1), 5)]))
    el.append(st)
    if n.is_signed:
        el += [Spacer(1, 6 * mm), P(
            f"Documento firmato elettronicamente il {n.signed_at.strftime('%d/%m/%Y %H:%M') if n.signed_at else ''} UTC "
            f"con firma grafometrica acquisita su dispositivo. Impronta di integrità SHA-256: "
            f"<font name='{sty['mono'].fontName}'>{x(n.hash_sha256 or '')}</font>. "
            f"Qualsiasi modifica ai dati renderebbe l'impronta non valida.", "small")]
    foot = " · ".join(v for v in (S.get("name"), S.get("vat_number") and f"P.IVA {S['vat_number']}",
                                   S.get("website"), S.get("email"), S.get("phone")) if v)
    el += [Spacer(1, 6 * mm), P(x(foot), "small")]
    doc.build(el, canvasmaker=numbered_canvas(head_brand, f"Bolla {n.number}", font=sty["_font"]))
    return buf.getvalue()
