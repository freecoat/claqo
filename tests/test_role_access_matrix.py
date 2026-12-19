"""Matrice degli accessi per ruolo (α.172.376, fase 1 del piano correzioni E2E).

Ogni ruolo preset (admin, manager, producer, accounting, operator, viewer)
prova le azioni che il test end-to-end del 2026-12-19 ha trovato aperte:

- S1 volumi di storage solo con manage_storage, mai su cartelle vietate
  (app Claqo, sistema, home); niente browse né download da lì;
- S2 modifica progetto, team e milestone solo con edit_projects; campi di
  storage solo con manage_storage;
- S3 clienti: scrittura solo con edit_clients;
- S4 creazione progetti solo con create_projects;
- S5 fatture: elenco, dettaglio, incassi e PDF solo con view_invoices;
- S6 il vecchio POST /auth/api/users non crea più utenti.

α.172.378 (fase 3a, decisioni di Matteo del 19/12), con il nuovo preset
account_manager:

- R1 approvare un preventivo (o toglierne l'approvazione) solo con approve_quotes;
- R2 il producer vede i file di tutti i progetti, anche senza assegnazione;
- R3 il viewer legge i clienti (elenco e scheda), non li modifica;
- R4 dati azienda: solo admin;
- R5 la contabilità non crea preventivi; i clienti li crea l'account manager,
  non il producer.
"""
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.models import Role
from app.models.models import (
    Asset, AssetType, Base, Client, Invoice, Project, Quote, QuoteStatus, StorageVolume, Tenant,
    User, UserRole,
)
from app.services.auth import hash_password
from app.services.rbac import PRESET_PERMISSIONS

PWD = "Segreta-123!"
ROLES = ["admin", "manager", "account_manager", "producer", "accounting", "operator", "viewer"]
APP_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def env(monkeypatch, tmp_path):
    import app.database as database
    import app.main as main_mod
    from app.config import settings
    from app.database import get_db

    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False},
                           poolclass=StaticPool, future=True)
    Base.metadata.create_all(engine)
    TS = sessionmaker(bind=engine, expire_on_commit=True, autoflush=False)
    monkeypatch.setattr(database, "engine", engine)
    monkeypatch.setattr(database, "SessionLocal", TS)
    uploads = tmp_path / "uploads"; uploads.mkdir()
    monkeypatch.setattr(settings, "upload_dir", uploads)
    monkeypatch.setattr(settings, "session_enforcement", True)
    s = TS()
    s.add(Tenant(id=1, name="Frame", slug="t1", is_active=True)); s.flush()
    hp = hash_password(PWD)
    users = {}
    for code in ROLES:
        r = Role(tenant_id=1, code=code, name=code.capitalize(),
                 permissions=list(PRESET_PERMISSIONS[code]), is_system=True, is_active=True)
        s.add(r); s.flush()
        legacy = {"admin": UserRole.admin, "manager": UserRole.manager}.get(code, UserRole.viewer)
        u = User(tenant_id=1, email=f"{code}@t1.it", full_name=code.capitalize(),
                 hashed_password=hp, role=legacy, role_id=r.id, is_active=True)
        s.add(u); s.flush()
        users[code] = u.id
    cl = Client(tenant_id=1, name="Cliente Uno"); s.add(cl); s.flush()
    pr = Project(tenant_id=1, code="P1", title="Titolo originale", client_id=cl.id); s.add(pr); s.flush()
    inv = Invoice(tenant_id=1, number="2026-00001", client_id=cl.id, issue_date=date(2026, 12, 19))
    s.add(inv); s.flush()
    media_dir = tmp_path / "san"; media_dir.mkdir()
    (media_dir / "ok.txt").write_text("ok")
    vol = StorageVolume(tenant_id=1, name="SAN", mount_path=str(media_dir), is_active=True)
    # volume "vecchio" registrato prima dei controlli, sulla cartella dell'app
    bad_vol = StorageVolume(tenant_id=1, name="APP", mount_path=str(APP_ROOT), is_active=True)
    s.add_all([vol, bad_vol]); s.flush()

    def _asset(path):
        a = Asset(tenant_id=1, filename=Path(path).name, original_name=Path(path).name,
                  file_path=str(path), asset_type=AssetType.document, mime_type="text/plain",
                  file_size=1, uploaded_by=users["admin"])
        s.add(a); s.flush()
        return a.id

    ok_asset = _asset(media_dir / "ok.txt")
    bad_asset = _asset(APP_ROOT / "requirements.txt")
    (media_dir / "proj.txt").write_text("proj")
    proj_asset = _asset(media_dir / "proj.txt")
    s.get(Asset, proj_asset).project_id = pr.id
    s.commit()

    def _override():
        yield s

    main_mod.app.dependency_overrides[get_db] = _override
    try:
        yield {"app": main_mod.app, "s": s, "users": users, "client": cl.id, "project": pr.id,
               "invoice": inv.id, "media_dir": media_dir, "vol": vol.id,
               "ok_asset": ok_asset, "bad_asset": bad_asset, "proj_asset": proj_asset,
               "tmp": tmp_path}
    finally:
        main_mod.app.dependency_overrides.pop(get_db, None)
        s.close(); engine.dispose()


_clients: dict = {}


def as_role(env, code) -> TestClient:
    c = TestClient(env["app"], follow_redirects=False)
    r = c.post("/auth/login", data={"email": f"{code}@t1.it", "password": PWD, "next": "/dashboard"})
    assert r.status_code == 303, (code, r.status_code)
    return c


def allowed(status: int) -> bool:
    return status not in (401, 403)


def matrix(env, call, expected_roles):
    """Esegue `call(client)` per ogni ruolo e confronta con chi dovrebbe passare."""
    wrong = {}
    for code in ROLES:
        st = call(as_role(env, code)).status_code
        if allowed(st) != (code in expected_roles):
            wrong[code] = st
    assert not wrong, f"ruoli con esito sbagliato (codice HTTP): {wrong}"


def holders(perm):
    return {code for code in ROLES if perm in PRESET_PERMISSIONS[code]}


# ── S1 volumi e percorsi ───────────────────────────────────

def test_s1_create_volume_requires_manage_storage(env):
    n = iter(range(100))
    matrix(env, lambda c: c.post("/storage/api/volumes",
                                 data={"name": f"V{next(n)}", "mount_path": str(env["tmp"])}),
           holders("manage_storage"))
    assert holders("manage_storage") == {"admin"}


@pytest.mark.parametrize("path_fn", [
    lambda e: str(APP_ROOT),                  # cartella dell'app
    lambda e: str(APP_ROOT.parent),           # una cartella che la contiene
    lambda e: str(Path.home()),               # home dell'utente del server
    lambda e: str(Path.home() / ".ssh"),
])
def test_s1_volume_on_forbidden_path_rejected(env, path_fn):
    c = as_role(env, "admin")
    r = c.post("/storage/api/volumes", data={"name": "X", "mount_path": path_fn(env)})
    assert r.status_code == 400, r.text
    r = c.put(f"/storage/api/volumes/{env['vol']}",
              data={"name": "SAN", "mount_path": path_fn(env)})
    assert r.status_code == 400


def test_s1_browse_skips_forbidden_volume_and_paths(env):
    c = as_role(env, "admin")
    roots = c.get("/media/api/browse").json()["roots"]
    assert [r["name"] for r in roots] == ["SAN"]
    assert c.get("/media/api/browse", params={"path": str(APP_ROOT)}).status_code == 403
    assert c.get("/media/api/browse", params={"path": str(env["media_dir"])}).status_code == 200


def test_s1_download_from_forbidden_path_blocked_even_for_admin(env):
    c = as_role(env, "admin")
    assert c.get(f"/dam/download/{env['bad_asset']}").status_code == 403
    r = c.get(f"/dam/download/{env['ok_asset']}")
    assert r.status_code == 200 and r.content == b"ok"


# ── S2 / S4 progetti ───────────────────────────────────────

def test_s2_update_project_requires_edit_projects(env):
    s = env["s"]
    matrix(env, lambda c: c.put(f"/projects/api/{env['project']}", data={"title": "Cambiato"}),
           holders("edit_projects"))
    s.expire_all()
    assert s.get(Project, env["project"]).title == "Cambiato"   # solo chi può ha scritto
    for code in ROLES:
        if code in holders("edit_projects"):
            continue
        c = as_role(env, code)
        assert c.put(f"/projects/api/{env['project']}", data={"title": f"da {code}"}).status_code == 403
    s.expire_all()
    assert s.get(Project, env["project"]).title == "Cambiato"


def test_s2_project_milestones_require_edit_projects(env):
    matrix(env, lambda c: c.post(f"/projects/api/{env['project']}/milestones",
                                 data={"title": "Consegna", "target_date": "2027-01-10"}),
           holders("edit_projects"))


def test_s2_project_storage_fields_require_manage_storage(env):
    p = env["project"]
    matrix(env, lambda c: c.put(f"/projects/api/{p}", data={"s3_bucket": "bucket-x"}),
           holders("manage_storage"))
    c = as_role(env, "admin")
    assert c.put(f"/projects/api/{p}", data={"storage_root": str(APP_ROOT)}).status_code == 400
    assert c.put(f"/projects/api/{p}",
                 data={"fs_scan_paths_json": f'["{APP_ROOT.as_posix()}"]'}).status_code == 400


def test_s4_create_project_requires_create_projects(env):
    n = iter(range(100))
    matrix(env, lambda c: c.post("/projects/api", data={
        "code": f"NEW{next(n)}", "title": "Nuovo", "client_id": env["client"]}),
        holders("create_projects"))
    assert "accounting" not in holders("create_projects")


# ── S3 clienti ─────────────────────────────────────────────

def test_s3_client_write_requires_edit_clients(env):
    names = iter(["Alfa Film", "Borea Pictures", "Cirro Media", "Delta Studio",
                  "Etna Produzioni", "Fiordo Cinema", "Gemma Lab"])
    matrix(env, lambda c: c.post("/clients/api", data={"name": next(names)}),
           holders("edit_clients"))
    matrix(env, lambda c: c.put(f"/clients/api/{env['client']}", data={"name": "Cliente Uno"}),
           holders("edit_clients"))


# ── S5 fatture ─────────────────────────────────────────────

@pytest.mark.parametrize("url", [
    "/finance/api/invoices",
    "/finance/api/invoices/{inv}",
    "/finance/api/invoices/{inv}/payments",
])
def test_s5_invoices_require_view_invoices(env, url):
    matrix(env, lambda c: c.get(url.format(inv=env["invoice"])), holders("view_invoices"))
    assert "producer" not in holders("view_invoices")


# ── S6 endpoint vecchio di creazione utenti ────────────────

def test_s6_legacy_user_creation_removed(env):
    c = as_role(env, "admin")
    r = c.post("/auth/api/users", data={"email": "x@evil.it", "full_name": "X",
                                         "password": "p", "role": "admin"})
    assert r.status_code == 405
    assert env["s"].query(User).filter_by(email="x@evil.it").first() is None


def test_s6_user_directory_for_anomaly_picker(env):
    matrix(env, lambda c: c.get("/auth/api/users"),
           holders("handle_anomalies") | holders("manage_users"))
    rows = as_role(env, "admin").get("/auth/api/users").json()
    assert {"id", "full_name"} <= set(rows[0]) and "hashed_password" not in rows[0]


# ── α.172.378 fase 3a ──────────────────────────────────────

def _new_quote(env, status=QuoteStatus.draft):
    s = env["s"]
    n = s.query(Quote).count() + 1
    q = Quote(tenant_id=1, number=f"Q-{n:03d}", title="Preventivo", issue_date=date(2026, 12, 19),
              project_id=env["project"], client_id=env["client"], status=status)
    s.add(q); s.commit()
    return q.id


def test_r1_quote_approval_requires_approve_quotes(env):
    expected = holders("approve_quotes") & holders("edit_quotes")
    assert expected == {"admin", "manager", "account_manager"}
    matrix(env, lambda c: c.put(f"/quotes/api/{_new_quote(env)}/status",
                                data={"status": "approved"}), expected)
    # togliere l'approvazione ferma le lavorazioni: stesso permesso
    matrix(env, lambda c: c.put(f"/quotes/api/{_new_quote(env, QuoteStatus.approved)}/status",
                                data={"status": "sent"}), expected)


def test_r1_producer_still_edits_quote_status_short_of_approval(env):
    r = as_role(env, "producer").put(f"/quotes/api/{_new_quote(env)}/status", data={"status": "sent"})
    assert r.status_code == 200, r.text


def test_r1_migrate_job_requires_approve_quotes(env):
    r = as_role(env, "producer").post(f"/quotes/api/{_new_quote(env)}/migrate-job")
    assert r.status_code == 403


def test_r2_producer_sees_files_of_any_project(env):
    url = f"/media/api/asset/digital/{env['proj_asset']}"
    pro = as_role(env, "producer")
    assert pro.get(url).status_code == 200
    assert pro.get(f"/dam/download/{env['proj_asset']}").status_code == 200
    rows = pro.get("/media/api/assets").json()
    ids = {r["id"] for r in (rows.get("items") or rows.get("rows") or [])} if isinstance(rows, dict) \
        else {r["id"] for r in rows}
    assert env["proj_asset"] in ids
    # chi non è assegnato e non ha access_all_projects resta fuori (TPN)
    assert as_role(env, "operator").get(f"/dam/download/{env['proj_asset']}").status_code in (403, 404)


def test_r3_viewer_reads_clients(env):
    readers = holders("view_clients")
    assert "viewer" in readers
    matrix(env, lambda c: c.get("/clients/api"), readers)
    matrix(env, lambda c: c.get(f"/clients/api/{env['client']}"), readers)
    r = as_role(env, "viewer").delete(f"/clients/api/{env['client']}")
    assert r.status_code in (403, 405)


def test_r4_company_data_admin_only(env):
    matrix(env, lambda c: c.put("/settings/api/company", data={"name": "Frame"}), {"admin"})


def test_r5_who_creates_quotes_and_clients(env):
    assert "accounting" not in holders("edit_quotes")
    assert "account_manager" in holders("edit_clients")
    assert "producer" not in holders("edit_clients")
    matrix(env, lambda c: c.post("/quotes/api", data={"project_id": env["project"], "title": "Nuovo"}),
           holders("edit_quotes"))


def test_r1_quotes_page_hides_approval_without_permission(env):
    hide = ".needs-approve { display: none !important; }"
    page = as_role(env, "producer").get("/quotes/")
    assert page.status_code == 200 and hide in page.text
    page = as_role(env, "account_manager").get("/quotes/")
    assert page.status_code == 200 and hide not in page.text


def test_r2_internal_queue_stays_closed_to_producer(env):
    # ok_asset: nessun progetto, caricato dall'admin → coda interna
    pro = as_role(env, "producer")
    assert pro.get(f"/media/api/asset/digital/{env['ok_asset']}").status_code in (403, 404)
    assert pro.get(f"/dam/download/{env['ok_asset']}").status_code in (403, 404)
    rows = pro.get("/media/api/assets").json()
    items = (rows.get("items") or rows.get("rows") or []) if isinstance(rows, dict) else rows
    assert env["ok_asset"] not in {r["id"] for r in items}
    assert as_role(env, "manager").get(f"/media/api/asset/digital/{env['ok_asset']}").status_code == 200


def test_r1_reverse_attach_to_pending_quote_requires_approve_quotes(env):
    r = as_role(env, "producer").post("/quotes/api/reverse-attach", data={
        "mode": "attach_existing", "project_id": env["project"],
        "target_quote_id": _new_quote(env), "price_item_id": 1, "quantity": 1})
    assert r.status_code == 403
