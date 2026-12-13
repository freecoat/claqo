"""
Branding aziendale (v3.5.0-alpha.66.13, per tenant da α.172.352).

Helper centralizzato per ottenere le info di branding del tenant da usare
nei PDF (preventivo / cost report / fattura / bolla). Single source of truth.

Pattern d'uso nei PDF:
    from app.services.branding import get_branding
    branding = get_branding(db)  # tenant della request corrente
    # branding = {
    #   "name", "tagline", "address", "vat_number", "email", "phone", "website",
    #   "logo_path" (Path absolute), "brand_color" (hex), "show_powered_by",
    #   "document_header", "info_html" (HTML pre-formattato per header PDF)
    # }
"""
from __future__ import annotations
from pathlib import Path
from typing import Optional
from sqlalchemy.orm import Session

DEFAULT_BRAND_COLOR = "#6272f5"  # indaco Claqo, stesso default di /settings
LOGO_EXTS = (".png", ".jpg", ".jpeg", ".webp")


def logo_dir(tenant_id: int) -> Path:
    """Cartella del logo di un tenant: uploads/tenant/{id}/ (un tenant non
    sovrascrive il logo di un altro)."""
    return Path("uploads") / "tenant" / str(int(tenant_id))


def brand_hex(b: Optional[dict]) -> str:
    """Colore del tenant validato (#rrggbb), altrimenti il default."""
    v = ((b or {}).get("brand_color") or "").strip()
    if len(v) == 7 and v.startswith("#"):
        try:
            int(v[1:], 16)
            return v
        except ValueError:
            pass
    return DEFAULT_BRAND_COLOR


def tint(hex_color: str, amount: float) -> str:
    """Schiarisce verso il bianco (amount 0..1): fondini e bande nei PDF."""
    h = brand_hex({"brand_color": hex_color})
    r, g, b = (int(h[i:i + 2], 16) for i in (1, 3, 5))

    def mix(c: int) -> int:
        return round(c + (255 - c) * amount)

    return "#{:02x}{:02x}{:02x}".format(mix(r), mix(g), mix(b))


def get_branding(db: Session, tenant_id: Optional[int] = None) -> dict:
    """Restituisce dict di branding per il tenant (default: quello della
    request corrente). Robusto a tenant=None."""
    from app.models import Tenant
    if tenant_id is None:
        from app.context import current_tenant_id
        tenant_id = current_tenant_id()
    t = db.query(Tenant).filter(Tenant.id == tenant_id).first()
    if not t:
        return _default_branding()

    logo_abs = _resolve_logo_path(getattr(t, "logo_path", None))

    info_lines = []
    if t.address:
        info_lines.append(t.address.replace("\n", " · "))
    fiscal_bits = []
    if t.vat_number:
        fiscal_bits.append(f"P.IVA {t.vat_number}")
    if getattr(t, "tax_code", None) and t.tax_code != t.vat_number:
        fiscal_bits.append(f"C.F. {t.tax_code}")
    if fiscal_bits:
        info_lines.append(" — ".join(fiscal_bits))
    contact_bits = []
    if t.email:
        contact_bits.append(t.email)
    if t.phone:
        contact_bits.append(t.phone)
    if t.website:
        contact_bits.append(t.website)
    if contact_bits:
        info_lines.append(" · ".join(contact_bits))

    return {
        "name": t.legal_name or t.name or "Claqo",
        "short_name": t.name or "Claqo",
        "tagline": getattr(t, "tagline", None) or "",
        "address": t.address or "",
        "vat_number": t.vat_number or "",
        "tax_code": getattr(t, "tax_code", None) or "",
        "email": t.email or "",
        "phone": t.phone or "",
        "website": t.website or "",
        "logo_path": logo_abs,  # Path o None
        "brand_color": brand_hex({"brand_color": getattr(t, "brand_color", None)}),
        "show_powered_by": bool(getattr(t, "show_powered_by", True)),
        "document_header": getattr(t, "document_header", None) or "",
        "pdf_font": _font_key(getattr(t, "pdf_font", None)),
        "info": "\n".join(info_lines),
        "info_html": "<br/>".join(info_lines),
    }


def _default_branding() -> dict:
    return {
        "name": "Claqo",
        "short_name": "Claqo",
        "tagline": "",
        "address": "", "vat_number": "", "tax_code": "",
        "email": "", "phone": "", "website": "",
        "logo_path": None,
        "brand_color": DEFAULT_BRAND_COLOR,
        "show_powered_by": True,
        "document_header": "",
        "pdf_font": "helvetica",
        "info": "", "info_html": "",
    }


def _font_key(v) -> str:
    """Carattere PDF del tenant, validato (default Helvetica)."""
    from app.services.pdf_style import FONTS, DEFAULT_FONT
    return v if v in FONTS else DEFAULT_FONT


def _resolve_logo_path(raw: Optional[str]) -> Optional[Path]:
    """Risolve il logo_path su file system. Restituisce Path absolute o None."""
    if not raw:
        return None
    p = Path(raw)
    if not p.is_absolute():
        # Relativa al CWD del processo (uploads/tenant/logo.* tipicamente)
        p = Path.cwd() / p
    if p.exists() and p.is_file() and p.stat().st_size < 5_000_000:
        return p
    return None


def logo_url(tenant_id: int, logo_path: Optional[Path]) -> Optional[str]:
    """URL pubblico del logo (α.172.356): /public/branding/{id}/logo, con la
    data di modifica come cache-buster (un nuovo logo si vede subito)."""
    if not logo_path:
        return None
    try:
        v = int(logo_path.stat().st_mtime)
    except OSError:
        return None
    return f"/public/branding/{int(tenant_id)}/logo?v={v}"


def ui_branding(db: Optional[Session] = None, tenant_id: Optional[int] = None) -> dict:
    """Branding per l'interfaccia (α.172.356, passo C).

    Decisioni di Matteo: logo dell'azienda + "powered by Claqo" piccolo; il
    colore del tenant NON cambia l'accento dell'interfaccia interna (solo PDF
    e portale cliente). `branded` è vero solo se l'azienda ha caricato un logo:
    senza logo l'interfaccia resta quella di Claqo.
    """
    own = db is None
    if own:
        from app.database import SessionLocal
        db = SessionLocal()
    try:
        if tenant_id is None:
            from app.context import current_tenant_id
            tenant_id = current_tenant_id()
        try:
            b = get_branding(db, tenant_id)
        except Exception:
            b = _default_branding()
        short = (b.get("short_name") or "").strip()
        # "Default" è il nome tecnico del tenant di partenza: meglio la ragione sociale.
        display = b["name"] if short.lower() in ("", "default") else short
        url = logo_url(tenant_id, b.get("logo_path"))
        return {
            "branded": bool(url),
            "name": display or "Claqo",
            "legal_name": b.get("name") or "Claqo",
            "logo_url": url,
            "brand_color": b.get("brand_color") or DEFAULT_BRAND_COLOR,
        }
    finally:
        if own:
            db.close()
