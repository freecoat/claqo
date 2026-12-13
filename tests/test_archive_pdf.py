"""Export PDF dell'elenco supporti + tema applicato prima del primo paint (v3.5.0-alpha.172.362)."""
import io
import json
import re
from pathlib import Path

from PIL import Image
from pypdf import PdfReader

from app.models.models import PhysicalAsset, PhysicalAssetKind

from tests.test_physical_archive import env  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]
URL = "/physical-assets/archive/api/export.pdf"


def _text(pdf_bytes: bytes) -> str:
    return "\n".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(pdf_bytes)).pages)


def _png() -> bytes:
    b = io.BytesIO()
    Image.new("RGB", (400, 300), (200, 30, 30)).save(b, "PNG")
    return b.getvalue()


def test_export_columns_order_and_tenant(env):
    c, s = env["admin"], env["s"]
    other = PhysicalAsset(tenant_id=2, kind=PhysicalAssetKind.raid, label="ALTRO_T2", volume="SEGRETO")
    s.add(other); s.commit()
    r = c.post(URL, data={
        "ids": f"{env['a2']},{env['a1']},{other.id}",
        "columns": "id,volume,pcode,status",
        "headers": json.dumps(["Codice ID", "Nome volume", "Prog", "Stato"]),
        "subtitle": "Tipo: LTO",
    })
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "application/pdf"
    assert "attachment" in r.headers["content-disposition"]
    t = _text(r.content)
    assert "CODICE ID" in t and "NOME VOLUME" in t and "Tipo: LTO" in t
    assert "ART25_LTO_01" in t and "ART25_RAW_01" in t and "In archivio" in t
    assert t.index("L00001") < t.index("R00001")        # ordine dell'elenco a schermo
    assert "SEGRETO" not in t and "ALTRO_T2" not in t     # altro tenant escluso
    assert "2 supporti" in t


def test_export_with_photos(env):
    c = env["admin"]
    up = c.post(f"/physical-assets/archive/api/{env['a1']}/photos",
                files=[("files", ("disco.png", _png(), "image/png"))], data={"note": "etichetta frontale"})
    assert up.status_code == 200, up.text
    base = {"ids": f"{env['a1']},{env['a2']}", "columns": "id,volume"}
    no_ph = c.post(URL, data={**base, "photos": "false"})
    with_ph = c.post(URL, data={**base, "photos": "true",
                                "labels": json.dumps({"text": {"photos": "Photos of items"}})})
    assert with_ph.status_code == 200
    t = _text(with_ph.content)
    assert "Photos of items" in t and "etichetta frontale" in t
    assert "Photos of items" not in _text(no_ph.content)
    assert len(with_ph.content) > len(no_ph.content) + 1000   # immagine incorporata


def test_export_unreadable_photo_does_not_break(env):
    c, s = env["admin"], env["s"]
    from app.models.models import PhysicalAssetPhoto
    s.add(PhysicalAssetPhoto(tenant_id=1, physical_asset_id=env["a1"], file_path="Z:/non/esiste.heic",
                             mime_type="image/heic"))
    s.commit()
    r = c.post(URL, data={"ids": str(env["a1"]), "columns": "id", "photos": "true"})
    assert r.status_code == 200
    assert "foto non leggibile" in _text(r.content)


def test_export_validation(env):
    c = env["admin"]
    assert c.post(URL, data={"ids": "", "columns": "id"}).status_code in (400, 422)   # campo vuoto = mancante
    assert c.post(URL, data={"ids": "abc", "columns": "id"}).status_code == 400
    assert c.post(URL, data={"ids": str(env["a1"]), "columns": "id,password"}).status_code == 400
    assert c.post(URL, data={"ids": str(env["a1"]), "columns": "id", "headers": "{rotto"}).status_code == 400
    many = ",".join(str(i) for i in range(1, 5002))
    assert c.post(URL, data={"ids": many, "columns": "id"}).status_code == 400


def test_many_columns_landscape(env):
    r = env["admin"].post(URL, data={"ids": str(env["a1"]),
                                     "columns": "id,kind,prod,project,pcode,volume,code,content"})
    page = PdfReader(io.BytesIO(r.content)).pages[0]
    assert float(page.mediabox.width) > float(page.mediabox.height)


def test_theme_applied_before_first_paint(env):
    """Tema/font/zoom e barra ridotta si applicano nella pagina stessa, non solo
    da global.js in fondo: niente lampo di colori a ogni cambio pagina."""
    html = env["admin"].get("/physical-assets/").text
    head = html.split("</head>")[0]
    assert "getItem('mf_theme')" in head and "'theme-'" in head
    assert "mf_font_scale" in head
    body_start = html.split("</aside>")[1][:800]
    assert "mf_sidebar_collapsed" in body_start
    # la lista dei temi in testata è la stessa di global.js
    g = (ROOT / "app" / "static" / "js" / "global.js").read_text(encoding="utf-8")
    themes = re.search(r"const MF_THEMES = \[(.*?)\];", g).group(1).replace(" ", "").replace("'", "")
    assert themes in head.replace(" ", "").replace("'", "")


def test_list_has_pdf_button_and_i18n(env):
    html = env["admin"].get("/physical-assets/").text
    assert 'id="ls-pdf"' in html and 'id="modal-ls-pdf"' in html
    src = (ROOT / "app" / "static" / "js" / "i18n.js").read_text(encoding="utf-8")
    page = (ROOT / "app" / "templates" / "pages" / "physical_assets.html").read_text(encoding="utf-8")
    for k in set(re.findall(r"arc\.pdf\.[a-z_]+|arc\.ls\.c_[a-z_]+", page)):
        m = re.search(rf"^'{re.escape(k)}':\s*\{{(.*)\}},\s*$", src, re.M)
        assert m, k
        for lang in ("it", "en", "fr", "de", "es"):
            assert f'{lang}: "' in m.group(1), (k, lang)
