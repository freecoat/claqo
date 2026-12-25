"""Guscio dell'interfaccia (α.172.396): menu a un livello, schede, ricerca rapida."""
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.models import Project
from app.services.navigation import AREAS, nav_for

# riusa la fixture dell'archivio (tenant, utenti, progetti, supporti)
from tests.test_physical_archive import env  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "app/static/js/i18n.js").read_text(encoding="utf-8")
PAGES = [p for a in AREAS for p in a.pages]


def _request(c, url):
    return c.get(url, follow_redirects=True)


@pytest.mark.parametrize("page", PAGES, ids=lambda p: p.id)
def test_every_menu_page_opens(env, page):
    """Nessuna voce del menu porta a un errore."""
    assert _request(env["admin"], page.href).status_code == 200, page.href


def test_menu_is_short_and_unique():
    assert len([a for a in AREAS if not a.footer]) <= 10
    ids, hrefs = [p.id for p in PAGES], [p.href for p in PAGES]
    assert len(set(ids)) == len(ids) and len(set(hrefs)) == len(hrefs)


def test_one_active_area_with_its_tabs(env):
    html = env["admin"].get("/physical-assets/labels").text
    assert re.findall(r'data-area="(\w+)" class="nav-item active"', html) == ["archive"]
    assert re.findall(r'data-nav-id="(\w+)" class="area-tab active"', html) == ["archive_labels"]


def test_labels_translated_in_five_languages():
    keys = {a.key for a in AREAS} | {p.key for p in PAGES} | {p.staff_key for p in PAGES if p.staff_key}
    base = (ROOT / "app/templates/base.html").read_text(encoding="utf-8")
    keys |= set(re.findall(r'data-i18n="((?:shell|topbar)\.[a-z_]+)"', base))
    js = "".join((ROOT / f"app/static/js/{f}.js").read_text(encoding="utf-8") for f in ("copilot", "calendar_page"))
    keys |= set(re.findall(r'"(cpk\.sec\.[a-z_]+)"', js)) | set(re.findall(r"'(cal\.btn\.[a-z]+)'", js))
    keys |= {f"cpk.sec.{g}" for g in ("projects", "jobs", "quotes", "clients", "invoices", "items", "pages", "recent")}
    settings = (ROOT / "app/templates/pages/settings.html").read_text(encoding="utf-8")
    keys |= set(re.findall(r'data-i18n="(set\.(?:tab|group|theme)\.[a-z]+)"', settings))
    for k in sorted(keys):
        rows = re.findall(r"^\s*'" + re.escape(k) + r"':\s*\{(.*)\},", JS, re.M)
        assert len(rows) == 1, (k, len(rows))
        for lang in ("it", "en", "fr", "de", "es"):
            assert re.search(rf"\b{lang}: ['\"]\S", rows[0]), (k, lang)


def test_menu_follows_permissions(env):
    """Chi non ha permessi non vede finanza né amministrazione."""
    nobody = SimpleNamespace(id=0, tenant_id=1, role=None, role_id=None, role_obj=None, is_active=True, permissions=[])
    seen = {p["id"] for a in nav_for(nobody, "dashboard", "/dashboard")["areas"] for p in a["pages"]}
    assert "dashboard" in seen
    assert not seen & {"finance", "cashflow", "quotes", "admin_users", "users", "roles", "trash"}


# ── Ricerca rapida ───────────────────────────────────────────

def _groups(c, q):
    r = c.get("/api/quick-search", params={"q": q})
    assert r.status_code == 200, r.text
    return {g["kind"]: g["rows"] for g in r.json()["groups"]}


def test_quick_search_finds_projects_and_items(env):
    g = _groups(env["admin"], "ART25")
    assert any(r["url"] == f"/projects/{env['p1']}" for r in g["projects"])
    assert any(r["url"] == f"/physical-assets/{env['a1']}" for r in g["items"])


def test_quick_search_short_or_wildcard_text(env):
    assert _groups(env["admin"], "a") == {}
    assert _groups(env["admin"], "%%") == {}        # % è testo, non un jolly


def test_quick_search_skips_deleted_and_other_tenants(env):
    from datetime import datetime
    other = env["client_for"]("a@t2.it", 2)
    with other:
        assert _groups(other, "ART25") == {}
    env["s"].get(Project, env["p1"]).deleted_at = datetime(2026, 1, 1)
    env["s"].commit()
    assert not any(r["url"] == f"/projects/{env['p1']}" for r in _groups(env["admin"], "ART25").get("projects", []))


def test_quick_search_hides_money_and_foreign_projects_without_permission(env):
    staff = env["client_for"]("v@t1.it", 1)
    with staff:
        g = _groups(staff, "ART25")
        assert not set(g) & {"quotes", "clients", "invoices"}
        assert "projects" not in g                  # non assegnato al progetto
        assert "items" not in g                     # né i supporti di quel progetto


def test_quick_search_shows_items_without_project_to_everyone(env):
    from app.models import PhysicalAsset
    env["s"].get(PhysicalAsset, env["a1"]).project_id = None
    env["s"].commit()
    staff = env["client_for"]("v@t1.it", 1)
    with staff:
        urls = [r["url"] for r in _groups(staff, "ART25").get("items", [])]
    assert urls == [f"/physical-assets/{env['a1']}"]


# ── α.172.402 — categorie, indice delle impostazioni, palette ─────────

_ROOT = Path(__file__).resolve().parents[1]


def _i18n_line(key):
    src = (_ROOT / "app/static/js/i18n.js").read_text(encoding="utf-8")
    return next((r for r in src.splitlines() if r.strip().startswith(f"'{key}'")), "")


@pytest.mark.parametrize("key", ["nav.group.work", "nav.group.business", "nav.group.library",
                                 "set.group.docs", "set.group.access", "set.group.system",
                                 "set.index", "set.find", "set.none",
                                 "status.quoting", "status.on_hold", "status.invoiced"])
def test_nuove_etichette_in_cinque_lingue(key):
    line = _i18n_line(key)
    assert all(f"{lang}:" in line for lang in ("it", "en", "fr", "de", "es")), (key, line)


def test_ogni_voce_impostazioni_apre_un_pannello_che_esiste():
    from app.services import navigation as nav
    html = (_ROOT / "app/templates/pages/settings.html").read_text(encoding="utf-8")
    panes = [p.href.split("#", 1)[1] for a in nav.AREAS if a.id == "settings"
             for p in a.pages if p.href.startswith("/settings#")]
    assert len(panes) >= 10
    assert [p for p in panes if f'id="pane-{p}"' not in html] == []


def test_ogni_tema_ha_la_sua_terna_di_colori():
    css = (_ROOT / "app/static/css/ui.css").read_text(encoding="utf-8")
    themes = set(re.findall(r"^\.theme-([a-z-]+) \{", (_ROOT / "app/static/css/main.css").read_text(encoding="utf-8"), re.M))
    assert len(themes) >= 14
    rules = [r for r in css.splitlines() if "--cat-work:" in r]
    for t in themes:
        assert any(re.search(rf"\.theme-{t}(?![\w-])", r) and "--cat-business:" in r and "--cat-library:" in r
                   for r in rules), t


def test_nessun_indaco_scritto_a_mano_nelle_pagine():
    """Un colore scritto a mano resta indaco anche con le altre palette."""
    bad = []
    for f in (_ROOT / "app/templates").rglob("*.html"):
        src = f.read_text(encoding="utf-8")
        if re.search(r"extends\s+[\"']base", src) and re.search(r"rgba\(98, ?114, ?245", src):
            bad.append(f.name)
    assert bad == []


def test_testo_libero_nei_gestori_in_linea_passa_da_jsarg():
    """escapeHtml() dentro onclick="f('...')" non protegge: il browser riconverte &#39; in '."""
    bad = []
    rx = re.compile(r"""on(?:click|change|input)="[^"]*'(?:\$\{|' ?\+ ?)[^}"]*(?:escapeHtml|safeName|Esc\b)""")
    for f in [*(_ROOT / "app/templates").rglob("*.html"), *(_ROOT / "app/static/js").glob("*.js")]:
        for i, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            if rx.search(line):
                bad.append(f"{f.name}:{i}")
    assert bad == []
