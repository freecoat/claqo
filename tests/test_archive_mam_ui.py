"""Archivio stile Frame MAM — elenco, scheda supporto, etichette QR (v3.5.0-alpha.172.361).

Copre: scheda a pagina intera (404 su altro tenant), pagina etichette con
indirizzo dei QR, il QR che apre la scheda, link nuovi al posto di ?open=,
finestre condivise tra elenco e scheda, voce di menu e chiavi i18n.
"""
import re
from pathlib import Path

from app.models.models import PhysicalAsset, PhysicalAssetKind

from tests.test_physical_archive import env  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]


def test_item_page_and_tenant_isolation(env):
    c, s = env["admin"], env["s"]
    r = c.get(f"/physical-assets/{env['a1']}")
    assert r.status_code == 200, r.text
    html = r.text
    assert 'data-id="%d"' % env["a1"] in html
    assert f"/physical-assets/api/{env['a1']}/qr.png" in html       # QR visibile in scheda
    assert 'id="modal-physical-asset"' in html                      # finestra Modifica condivisa
    assert "/static/js/pa_edit.js" in html and "/static/css/archive.css" in html
    # supporto di un altro tenant → 404, non la scheda
    other = PhysicalAsset(tenant_id=2, kind=PhysicalAssetKind.raid, label="X1", qr_code_token="tok-x")
    s.add(other); s.commit()
    assert c.get(f"/physical-assets/{other.id}").status_code == 404
    assert c.get("/physical-assets/999999").status_code == 404


def test_list_page_mam_layout(env):
    r = env["admin"].get("/physical-assets/")
    assert r.status_code == 200
    html = r.text
    for needle in ('id="ls-qr"', 'id="f-prod"', 'id="f-shelf"', 'id="ls-cols"', 'id="modal-physical-asset"',
                   "/static/js/archive_ui.js", "/static/js/pa_edit.js"):
        assert needle in html, needle
    # i vecchi 7 bottoni in testata e il riquadro informativo non ci sono più
    assert "Solo verifica scaduta" not in html


def test_labels_page_points_to_public_url(env, monkeypatch):
    from app.config import settings
    c = env["admin"]
    monkeypatch.setattr(settings, "public_base_url", None)
    r = c.get("/physical-assets/labels")
    assert r.status_code == 200
    assert "http://testserver" in r.text and "PUBLIC_BASE_URL" in r.text
    monkeypatch.setattr(settings, "public_base_url", "https://claqo.example.it/")
    r = c.get("/physical-assets/labels")
    assert "https://claqo.example.it" in r.text and "PUBLIC_BASE_URL" not in r.text


def test_qr_base_url_helper(monkeypatch):
    from app.config import settings
    from app.services.asset_qr import qr_base_url

    class Req:
        base_url = "http://127.0.0.1:8000/"

    monkeypatch.setattr(settings, "public_base_url", "")
    assert qr_base_url(Req()) == "http://127.0.0.1:8000"
    monkeypatch.setattr(settings, "public_base_url", " https://claqo.example.it/ ")
    assert qr_base_url(Req()) == "https://claqo.example.it"


def test_scan_opens_item_page(env):
    c = env["admin"]
    r = c.get("/physical-assets/scan/tok1")
    assert r.status_code == 302 and r.headers["location"] == f"/physical-assets/{env['a1']}"
    r = c.get("/physical-assets/scan/tok1?lite=1")                  # vecchia pagina ancora raggiungibile
    assert r.status_code == 200 and f'href="/physical-assets/{env["a1"]}"' in r.text
    j = c.get("/physical-assets/archive/api/resolve", params={"code": "tok1"}).json()
    assert j["url"] == f"/physical-assets/{env['a1']}"


def test_no_open_query_links_left():
    """I link alla scheda puntano a /physical-assets/{id}, non più a ?open=."""
    hits = []
    for p in list((ROOT / "app").rglob("*.py")) + list((ROOT / "app").rglob("*.html")) + list((ROOT / "app" / "static" / "js").rglob("*.js")):
        if "physical-assets/?open=" in p.read_text(encoding="utf-8", errors="ignore"):
            hits.append(str(p))
    assert not hits, hits


def test_menu_has_labels_entry(env):
    html = env["admin"].get("/physical-assets/labels").text
    assert 'data-nav-id="archive_labels"' in html
    assert re.search(r'data-nav-id="archive_labels" class="nav-item active"', html)


def test_i18n_keys_five_languages():
    src = (ROOT / "app" / "static" / "js" / "i18n.js").read_text(encoding="utf-8")
    keys = {}
    for m in re.finditer(r"^'(arc\.(?:ls|it|lb)\.[a-z0-9_]+|arc\.nav\.labels)':\s*\{(.*)\},\s*$", src, re.M):
        assert m.group(1) not in keys, f"chiave duplicata {m.group(1)}"
        keys[m.group(1)] = m.group(2)
    used = set()
    for f in ("app/templates/pages/physical_assets.html", "app/templates/pages/archive_item.html",
              "app/templates/pages/archive_labels.html", "app/static/js/archive_ui.js",
              "app/static/js/pa_edit.js", "app/templates/base.html"):
        used |= set(re.findall(r"arc\.(?:ls|it|lb)\.[a-z0-9_]+|arc\.nav\.labels", (ROOT / f).read_text(encoding="utf-8")))
    missing = used - set(keys)
    assert not missing, missing
    for k in used:
        for lang in ("it", "en", "fr", "de", "es"):
            assert re.search(rf'\b{lang}: "', keys[k]), (k, lang)
