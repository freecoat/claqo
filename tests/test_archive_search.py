"""Ricerca unica dell'archivio (v3.5.0-alpha.172.359).

Copre: gruppi distinti per tipo con totali, filtri per tipo e per progetto,
vista di un solo tipo, permessi (file digitali solo con Media Library,
progetti solo visibili), isolamento tenant, pagina e i18n.
"""
import re
from pathlib import Path

from app.models.models import Asset, AssetType, DeliveryNote, User

from tests.test_physical_archive import env  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]


def _seed(s):
    admin = s.query(User).filter_by(email="a@t1.it").one()
    s.add(Asset(tenant_id=1, filename="art25_final.mov", original_name="ART25_FINAL_v3.mov",
                file_path="/x/art25_final.mov", asset_type=AssetType.video, mime_type="video/quicktime",
                file_size=1024, uploaded_by=admin.id, project_id=None))
    s.add(DeliveryNote(tenant_id=1, number="DDT-2026-001", direction="out", client_id=1,
                       referent="Mario", is_signed=False))
    s.add(DeliveryNote(tenant_id=1, number="DDT-2026-002", direction="in", client_id=1, is_signed=True))
    s.commit()


def test_groups_and_totals(env):
    c, s = env["admin"], env["s"]
    _seed(s)
    d = c.get("/physical-assets/archive/api/search", params={"q": "art25"}).json()
    g = d["groups"]
    assert set(g) == {"items", "files", "notes", "projects"}
    assert g["items"]["total"] == 2          # ART25_RAW_01, ART25_LTO_01
    assert {r["title"] for r in g["items"]["rows"]} == {"ART25_RAW_01", "ART25_LTO_01"}
    assert g["items"]["rows"][0]["url"].startswith("/physical-assets/")
    assert g["files"]["total"] == 1 and g["files"]["rows"][0]["title"] == "ART25_FINAL_v3.mov"
    assert g["projects"]["total"] == 1 and g["projects"]["rows"][0]["items"] == 2
    assert g["notes"]["total"] == 0


def test_type_filters_and_single_group(env):
    c, s = env["admin"], env["s"]
    _seed(s)
    d = c.get("/physical-assets/archive/api/search", params={"q": "art25", "kind": "lto"}).json()
    assert [r["title"] for r in d["groups"]["items"]["rows"]] == ["ART25_LTO_01"]
    d = c.get("/physical-assets/archive/api/search", params={"q": "ddt", "group": "notes", "signed": "no"}).json()
    assert d["group"] == "notes"
    assert [r["title"] for r in d["groups"]["notes"]["rows"]] == ["DDT-2026-001"]
    # gli altri gruppi danno il totale ma nessuna riga
    assert d["groups"]["items"]["rows"] == []
    d = c.get("/physical-assets/archive/api/search",
              params={"q": "", "group": "items", "project_id": env["p2"]}).json()
    assert d["groups"]["items"]["total"] == 0
    # cerca anche per cliente nelle bolle
    d = c.get("/physical-assets/archive/api/search", params={"q": "produzione uno", "group": "notes"}).json()
    assert d["groups"]["notes"]["total"] == 2
    assert c.get("/physical-assets/archive/api/search", params={"project_id": "x"}).status_code == 400


def test_wildcards_are_literal(env):
    c = env["admin"]
    d = c.get("/physical-assets/archive/api/search", params={"q": "%"}).json()
    assert all(v["total"] == 0 for v in d["groups"].values())


def test_permissions(env):
    s = env["s"]
    _seed(s)
    viewer = env["client_for"]("v@t1.it", 1)
    with viewer:
        d = viewer.get("/physical-assets/archive/api/search", params={"q": "art25"}).json()
        assert "files" not in d["groups"]               # niente permesso Media Library
        assert d["groups"]["projects"]["total"] == 0    # nessun progetto accessibile
        o = viewer.get("/physical-assets/archive/api/search/options").json()
        assert o["asset_types"] == [] and o["projects"] == []
    o = env["admin"].get("/physical-assets/archive/api/search/options").json()
    assert [p["label"] for p in o["projects"]] == ["ART25 — Arte", "DOVE26 — Dove"]
    assert o["asset_types"] == ["video"]


def test_tenant_isolation(env):
    _seed(env["s"])
    other = env["client_for"]("a@t2.it", 2)
    with other:
        d = other.get("/physical-assets/archive/api/search", params={"q": "a"}).json()
        assert all(v["total"] == 0 for v in d["groups"].values())


def test_page_and_i18n(env):
    r = env["admin"].get("/physical-assets/search?q=art")
    assert r.status_code == 200 and 'id="as-q"' in r.text
    home = env["admin"].get("/physical-assets/home").text
    assert 'action="/physical-assets/search"' in home
    # asset digitali nella sezione Archivio
    sec = home.split('data-i18n="nav.section.archive"')[1].split('class="nav-section"')[0]
    # α.371 — una sola voce "Media" (Asset Library confluita)
    assert 'href="/media"' in sec and 'href="/dam"' not in sec
    src = (ROOT / "app/static/js/i18n.js").read_text(encoding="utf-8")
    tpl = (ROOT / "app/templates/pages/archive_search.html").read_text(encoding="utf-8")
    keys = set(re.findall(r'data-i18n="(arc\.s\.[a-z_0-9]+)"', tpl)) | set(re.findall(r"'(arc\.s\.[a-z_0-9]*[a-z0-9])'", tpl))
    keys |= {f"arc.s.t_{g}" for g in ("items", "files", "notes", "projects")}
    for k in sorted(keys):
        m = re.search(r"^'" + re.escape(k) + r"':\s*\{(.*)\},\s*$", src, re.M)
        assert m, k
        for lang in ("it", "en", "fr", "de", "es"):
            assert f"{lang}:" in m.group(1), (k, lang)
