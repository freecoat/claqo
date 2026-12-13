"""Home archivio — interfaccia stile Frame MAM (v3.5.0-alpha.172.358).

Copre: numeri chiave, ultimi movimenti, attività recente, isolamento tenant,
pagina e voci della sezione Archivio nel menu, chiavi i18n.
"""
import re
from pathlib import Path

from app.models.models import DeliveryNote

# riusa la fixture dell'archivio (tenant, utenti, due supporti in archivio)
from tests.test_physical_archive import _loc, env  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]


def test_home_kpis_moves_activity(env):
    c, s = env["admin"], env["s"]
    loc = _loc(c, "Front Desk", kind="reception")
    # a1 spostato in location, a2 resta senza location
    c.post("/physical-assets/archive/api/move", data={"asset_ids": str(env["a1"]), "location_id": loc["id"]})
    # a2: uscita e rientro → torna in archivio senza location
    c.post(f"/physical-assets/api/{env['a2']}/movements",
           data={"movement_type": "outgest", "to_party": "Produzione Uno"})
    c.post(f"/physical-assets/archive/api/{env['a1']}/reassign-project",
           data={"project_id": env["p2"], "reason": "riuso"})
    s.add(DeliveryNote(tenant_id=1, number="B-001", direction="out", client_id=1,
                       operator_name="Anna Admin", is_signed=False))
    s.add(DeliveryNote(tenant_id=1, number="B-002", direction="in", client_id=1, is_cancelled=True))
    s.commit()

    r = c.get("/physical-assets/archive/api/home")
    assert r.status_code == 200, r.text
    d = r.json()
    k = d["kpis"]
    assert k["in_archive"] == 1                     # a2 è uscito
    assert k["by_kind"] == [{"kind": "raid", "n": 1}]
    assert k["unassigned"] == 0                     # a1 ha location, a2 è fuori sede
    assert k["notes_to_sign"] == 1 and k["notes_total"] == 1   # annullata esclusa
    assert k["movements_30d"] == 1

    mv = d["movements"]
    assert len(mv) == 1 and mv[0]["type"] == "outgest"
    assert mv[0]["asset"] == "ART25_LTO_01" and mv[0]["party"] == "Produzione Uno"

    kinds = [a["kind"] for a in d["activity"]]
    assert {"move", "project", "note_created"} <= set(kinds)
    mv_act = next(a for a in d["activity"] if a["kind"] == "move" and a["to"] == "Front Desk")
    assert mv_act["asset"] == "ART25_RAW_01" and mv_act["who"] == "Anna Admin"
    proj = next(a for a in d["activity"] if a["kind"] == "project")
    assert proj["to"] == "DOVE26"
    ats = [a["at"] for a in d["activity"]]
    assert ats == sorted(ats, reverse=True)


def test_home_unassigned_and_to_return(env):
    c, s = env["admin"], env["s"]
    c.put(f"/physical-assets/api/{env['a2']}", data={"archive_status": "to_return"})
    d = c.get("/physical-assets/archive/api/home").json()["kpis"]
    assert d["to_return"] == 1 and d["in_archive"] == 1
    assert d["unassigned"] == 2                     # entrambi in sede senza location


def test_home_tenant_isolation(env):
    c = env["admin"]
    _loc(c, "Archivio")
    c.post("/physical-assets/archive/api/move", data={"asset_ids": str(env["a1"]), "location_id": 1})
    other = env["client_for"]("a@t2.it", 2)
    with other:
        d = other.get("/physical-assets/archive/api/home").json()
        assert d["kpis"]["in_archive"] == 0 and d["movements"] == [] and d["activity"] == []


def test_home_page_and_sidebar(env):
    c = env["admin"]
    r = c.get("/physical-assets/home")
    assert r.status_code == 200
    html = r.text
    assert 'data-i18n="nav.section.archive"' in html
    for href in ("/physical-assets/home", "/physical-assets/", "/physical-assets/inout",
                 "/physical-assets/delivery-notes/", "/physical-assets/board", "/physical-assets/copies/"):
        assert f'href="{href}"' in html, href
    # voce attiva = home archivio; le vecchie voci della sezione Media non ci sono più
    assert re.search(r'data-nav-id="archive_home" class="nav-item active"', html)
    assert 'data-i18n="nav.physical_assets"' not in html
    assert "Anna" in html                           # nome per il saluto


def test_i18n_keys_complete():
    src = (ROOT / "app/static/js/i18n.js").read_text(encoding="utf-8")
    tpl = (ROOT / "app/templates/pages/archive_home.html").read_text(encoding="utf-8")
    base = (ROOT / "app/templates/base.html").read_text(encoding="utf-8")
    keys = set(re.findall(r'data-i18n="((?:arc|nav\.section\.archive)[^"]*)"', tpl + base))
    keys |= set(re.findall(r"T\('(arc\.[a-z_.]+)'\)", tpl))
    keys |= {f"arc.mv.{t}" for t in ("ingest", "outgest", "transfer", "return_to_client",
                                     "return_from_client", "destroyed")}
    assert len(keys) > 30
    for k in sorted(keys):
        m = re.search(r"^'" + re.escape(k) + r"':\s*\{(.*)\},\s*$", src, re.M)
        assert m, k
        for lang in ("it", "en", "fr", "de", "es"):
            assert f"{lang}:" in m.group(1), (k, lang)


def test_sidebar_sections_collapsible():
    js = (ROOT / "app/static/js/global.js").read_text(encoding="utf-8")
    css = (ROOT / "app/static/css/main.css").read_text(encoding="utf-8")
    assert "function _mfInitSidebarSections" in js and "nav-closed" in js
    # le voci si nascondono solo con la barra espansa, mai in modalita icone
    assert ".sidebar:not(.collapsed) .nav-section.nav-closed > :not(.nav-section-label)" in css
    # l apertura delle sezioni avviene prima del ripristino dello scorrimento
    assert js.index("DOMContentLoaded', _mfInitSidebarSections") < js.index("DOMContentLoaded', _mfRestoreSidebarScroll")
