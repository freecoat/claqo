"""Branding del tenant nell'interfaccia (v3.5.0-alpha.172.356, passo C).

Decisioni di Matteo: logo dell'azienda + "powered by Claqo" piccolo; il colore
del tenant non cambia l'accento dell'interfaccia interna, solo portale cliente
(e PDF). Senza logo l'interfaccia resta quella di Claqo.
"""
from fastapi.testclient import TestClient

from app.models.models import SignStation, Tenant
from app.services.branding import ui_branding
from tests.test_tenant_branding import _png, env  # noqa: F401 (fixture)


def _upload(client):
    r = client.post("/settings/api/company/logo", files={"file": ("logo.png", _png(), "image/png")})
    assert r.status_code == 200, r.text


def _anon():
    import app.main as main_mod
    return TestClient(main_mod.app, follow_redirects=False)


def test_ui_branding_without_logo_keeps_claqo(env):
    s = env["s"]
    b = ui_branding(s, 1)
    assert b["branded"] is False and b["logo_url"] is None
    assert b["name"] == "Uno"
    # "Default" (nome tecnico del tenant di partenza) lascia il posto alla ragione sociale
    s.get(Tenant, 1).name = "Default"
    s.commit()
    assert ui_branding(s, 1)["name"] == "Uno S.r.l."


def test_public_logo_served_without_login(env):
    anon = _anon()
    assert anon.get("/public/branding/2/logo").status_code == 404
    _upload(env["c2"])
    env["s"].expire_all()
    r = anon.get("/public/branding/2/logo")
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    assert r.content == _png()
    assert anon.get("/public/branding/1/logo").status_code == 404
    url = ui_branding(env["s"], 2)["logo_url"]
    assert url.startswith("/public/branding/2/logo?v=")


def test_public_logo_refuses_path_outside_tenant_folder(env):
    s, tmp = env["s"], env["tmp"]
    (tmp / "segreto.png").write_bytes(_png())
    (tmp / "uploads/tenant/1").mkdir(parents=True, exist_ok=True)
    s.get(Tenant, 1).logo_path = "segreto.png"
    s.commit()
    assert _anon().get("/public/branding/1/logo").status_code == 404
    # Logo di un altro tenant: non va servito come logo del tenant 1
    _upload(env["c2"])
    s.get(Tenant, 1).logo_path = "uploads/tenant/2/logo.png"
    s.commit()
    assert _anon().get("/public/branding/1/logo").status_code == 404


def test_sidebar_and_login_show_tenant_logo(env):
    c1, c2 = env["c1"], env["c2"]
    _upload(c2)
    h2 = c2.get("/manuale").text
    assert "sidebar-logo--tenant" in h2 and "/public/branding/2/logo?v=" in h2
    assert 'data-i18n="brand.powered_by"' in h2
    h1 = c1.get("/manuale").text
    assert "sidebar-logo--tenant" not in h1 and "claqo-app-icon.svg" in h1
    # Accento dell'interfaccia interna invariato (decisione Matteo)
    env["s"].get(Tenant, 2).brand_color = "#ff0000"
    env["s"].commit()
    assert "--indigo: #ff0000" not in c2.get("/manuale").text
    # Login: tenant della richiesta (anonima → tenant 1, senza logo)
    login = _anon().get("/auth/login").text
    assert "claqo-app-icon.svg" in login and "/public/branding/" not in login
    _upload(c1)
    env["s"].expire_all()
    login = _anon().get("/auth/login").text
    assert "/public/branding/1/logo?v=" in login and "brand.powered_by" in login


def test_portal_uses_tenant_color_and_logo(env):
    s = env["s"]
    s.get(Tenant, 1).brand_color = "#cc3300"
    s.commit()
    html = _anon().get("/portal/login").text
    assert "--indigo: #cc3300" in html
    assert "Uno" in html and "powered by Claqo" in html
    _upload(env["c1"])
    s.expire_all()
    assert "/public/branding/1/logo?v=" in _anon().get("/portal/login").text


def test_sign_station_dict_carries_brand_of_its_tenant(env):
    from app.services.sign_station import station_dict
    s = env["s"]
    _upload(env["c2"])
    st = SignStation(tenant_id=2, name="Banco")
    s.add(st)
    s.commit()
    d = station_dict(st)
    assert d["brand"]["name"] == "Due"
    assert d["brand"]["logo_url"].startswith("/public/branding/2/logo")
    assert "brand" not in station_dict(st, admin=True)
    html = _anon().get("/public/sign-station/").text
    assert "BRAND0" in html and "logoHtml()" in html
