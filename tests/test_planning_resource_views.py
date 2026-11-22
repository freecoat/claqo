"""tests/test_planning_resource_views.py — Viste risorse salvate (α.172.300).

Una vista è un elenco di risorse con nome; personale finché non viene
condivisa col team. La modifica/cancella solo il proprietario o un admin.
"""
import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def env(monkeypatch):
    """Due utenti (admin + staff) sullo stesso DB :memory:, tre risorse."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool
    from app.models.models import Base
    from app.models import User, Role, Resource
    from app.models.models import ResourceType
    import app.database as database
    import app.main as main_mod
    from app.services.auth import create_access_token
    from app.database import get_db

    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False},
                           poolclass=StaticPool, future=True)
    Base.metadata.create_all(engine)
    TestSession = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(database, "engine", engine)
    monkeypatch.setattr(database, "SessionLocal", TestSession)

    s = TestSession()
    admin_role = Role(tenant_id=1, code="admin", name="Admin", permissions=["manage_roles"],
                      is_system=True, is_active=True)
    staff_role = Role(tenant_id=1, code="staff", name="Staff", permissions=[],
                      is_system=True, is_active=True)
    s.add_all([admin_role, staff_role])
    s.flush()
    admin = User(tenant_id=1, email="admin@test.local", full_name="Admin", hashed_password="x",
                 role_id=admin_role.id, is_active=True)
    staff = User(tenant_id=1, email="staff@test.local", full_name="Staff Uno", hashed_password="x",
                 role_id=staff_role.id, is_active=True)
    s.add_all([admin, staff])
    for i, role in ((1, "Color"), (2, "Conforming"), (3, "Conforming")):
        s.add(Resource(id=i, tenant_id=1, name=f"R{i}", role=role,
                       type=ResourceType.person, is_active=True))
    s.commit()

    def _db():
        yield s

    main_mod.app.dependency_overrides[get_db] = _db

    def client_for(user):
        tok = create_access_token({"sub": user.email, "tid": 1})
        return TestClient(main_mod.app, headers={"Cookie": f"access_token={tok}"})

    try:
        with client_for(admin) as ca, client_for(staff) as cs:
            yield {"admin": ca, "staff": cs}
    finally:
        main_mod.app.dependency_overrides.pop(get_db, None)
        s.close()
        engine.dispose()


def _create(c, name, ids, shared=False):
    return c.post("/planning/api/resource-views",
                  data={"name": name, "resource_ids": ids, "is_shared": "1" if shared else "0"})


def test_create_and_list_personal(env):
    r = _create(env["staff"], "Solo Conforming", "2,3")
    assert r.status_code == 200, r.text
    v = r.json()
    assert v["resource_ids"] == [2, 3]
    assert v["mine"] and v["can_edit"] and not v["is_shared"]
    lst = env["staff"].get("/planning/api/resource-views").json()["views"]
    assert [x["name"] for x in lst] == ["Solo Conforming"]


def test_personal_view_is_invisible_to_others(env):
    _create(env["staff"], "Mia", "1")
    assert env["admin"].get("/planning/api/resource-views").json()["views"] == []


def test_shared_view_visible_but_not_editable_by_staff(env):
    vid = _create(env["admin"], "Reparto Color", "1", shared=True).json()["id"]
    lst = env["staff"].get("/planning/api/resource-views").json()["views"]
    assert len(lst) == 1 and lst[0]["is_shared"] and not lst[0]["mine"]
    assert not lst[0]["can_edit"]
    assert lst[0]["owner_name"] == "Admin"
    r = env["staff"].put(f"/planning/api/resource-views/{vid}", data={"name": "Rinominata"})
    assert r.status_code == 403
    assert env["staff"].delete(f"/planning/api/resource-views/{vid}").status_code == 403


def test_admin_can_edit_shared_view_of_others(env):
    vid = _create(env["staff"], "Team", "2,3", shared=True).json()["id"]
    r = env["admin"].put(f"/planning/api/resource-views/{vid}", data={"resource_ids": "2"})
    assert r.status_code == 200
    assert r.json()["resource_ids"] == [2]
    assert env["admin"].delete(f"/planning/api/resource-views/{vid}").status_code == 200
    assert env["staff"].get("/planning/api/resource-views").json()["views"] == []


def test_admin_cannot_see_personal_view_by_id(env):
    vid = _create(env["staff"], "Privata", "1").json()["id"]
    assert env["admin"].put(f"/planning/api/resource-views/{vid}", data={"name": "x"}).status_code == 404


def test_validation(env):
    c = env["staff"]
    assert _create(c, "  ", "1").status_code == 400
    assert _create(c, "Vuota", "").status_code == 400
    assert _create(c, "Fantasma", "999").status_code == 400
    # risorse inesistenti scartate, duplicati tolti, ordine mantenuto
    v = _create(c, "Mista", "3,999,1,3").json()
    assert v["resource_ids"] == [3, 1]
    # nome unico fra le proprie viste (case-insensitive)
    assert _create(c, "MISTA", "1").status_code == 409
    # ...ma un altro utente può avere lo stesso nome
    assert _create(env["admin"], "Mista", "1").status_code == 200


def test_toggle_share_and_alphabetical_order(env):
    c = env["staff"]
    _create(c, "zeta", "1")
    vid = _create(c, "Alfa", "2").json()["id"]
    r = c.put(f"/planning/api/resource-views/{vid}", data={"is_shared": "1"})
    assert r.json()["is_shared"] is True
    names = [x["name"] for x in c.get("/planning/api/resource-views").json()["views"]]
    assert names == ["Alfa", "zeta"]


def test_page_wires_resource_views(env):
    """Il selettore è nella sidebar, lo script è incluso, scegliere una vista
    imposta il filtro Risorsa (multi) e il selettore segue i chip."""
    html = env["admin"].get("/planning/?view=canvas").text
    assert 'id="f-res-view"' in html
    assert 'id="modal-res-view"' in html
    assert "planning_resource_views.js" in html
    js = env["admin"].get("/static/js/planning_resource_views.js").text
    assert "_faSetIds('resource'" in js
    assert "'role:'" in js
    page = env["admin"].get("/static/js/planning_page.js").text
    body = page.split("function onFilterChange()", 1)[1].split("\n}\n", 1)[0]
    assert "rvSync()" in body


def test_multi_resource_filter_is_csv_safe(env):
    """Una vista = più risorse nel filtro: ogni lettura del filtro deve
    accettare l'elenco (prima Number("3,5") = NaN svuotava la vista vis, e
    le ferie andavano in 422 sull'endpoint a risorsa singola)."""
    page = env["admin"].get("/static/js/planning_page.js").text
    assert "Number(fp.resource_id) : null" not in page
    # α.172.312 — vista vis rimossa: restano canvas e settimana.
    canvas = env["admin"].get("/static/js/planning_canvas.js").text
    assert "r.id === Number(fp.resource_id)" not in canvas
    assert "includes(',')) uq.set('resource_id'" in canvas
    week = env["admin"].get("/static/js/planning_week.js").text
    assert "includes(',')) uq.set('resource_id'" in week


def test_i18n_keys(env):
    src = env["admin"].get("/static/js/i18n.js").text
    keys = ("label", "all", "by_role", "mine", "shared", "save_title", "delete_title",
            "modal_title", "name", "name_ph", "share", "cancel", "save_new", "update",
            "count", "need_resources", "need_name", "saved", "confirm_delete", "deleted")
    for k in keys:
        line = next(l for l in src.splitlines() if f"'plan.rv.{k}'" in l)
        for lang in ("it:", "en:", "fr:", "de:", "es:"):
            assert lang in line, (k, lang)


def test_requires_auth(env):
    import app.main as main_mod
    with TestClient(main_mod.app) as anon:
        r = anon.get("/planning/api/resource-views")
        assert r.status_code in (401, 303, 307)
