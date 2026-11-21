"""Integrazione PAWS fase E — blocco in Claqo dei record gestiti da PAWS."""
import uuid as uuid_mod

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.models.models import (
    Base, User, Role, Tenant, UserRole, Client, Project, Quote, QuoteLine, Job, JobCostLine,
    SupplierInvoice,
)
from app.services.api_keys import generate_api_key
from app.services.sync_lock import ManagedExternallyError

PERMS = ["edit_clients", "view_clients", "edit_projects", "create_projects", "view_projects",
         "view_finance", "view_quotes", "edit_quotes", "edit_cost_lines", "view_cost_report",
         "edit_invoices", "view_invoices", "manage_api_keys", "manage_settings_global"]


def U():
    return str(uuid_mod.uuid4())


@pytest.fixture
def env(monkeypatch):
    import app.database as database
    import app.main as main_mod
    from app.database import get_db
    from app.models import ApiKey
    from app.routers.v1_sync import v1_app
    e = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False},
                      poolclass=StaticPool, future=True)
    Base.metadata.create_all(e)
    S = sessionmaker(bind=e, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(database, "engine", e)
    monkeypatch.setattr(database, "SessionLocal", S)
    s = S()
    s.add(Tenant(id=1, name="T", slug="t", is_active=True,
               paws_integration_enabled=True)); s.flush()
    role = Role(tenant_id=1, code="mgr", name="Manager", permissions=PERMS, is_active=True)
    s.add(role); s.flush()
    s.add(User(id=1, tenant_id=1, email="m@t.local", full_name="M", hashed_password="x",
               role=UserRole.manager, role_id=role.id))
    plain, prefix, h = generate_api_key()
    s.add(ApiKey(tenant_id=1, name="k", key_prefix=prefix, key_hash=h, user_id=1))
    s.commit()
    main_mod.app.dependency_overrides[get_db] = lambda: s
    v1_app.dependency_overrides[get_db] = lambda: s
    H = {"Authorization": f"Bearer {plain}"}
    with TestClient(main_mod.app) as c:
        # Dati arrivati da PAWS
        cu, pu, qu, lu, ju, tu = (U() for _ in range(6))
        for ent, uid, data in (
            ("clients", cu, {"name": "Cliente PAWS"}),
            ("projects", pu, {"code": "P_PAWS", "title": "Film PAWS", "client_uuid": cu}),
            ("quotes", qu, {"number": "PS_09_26", "title": "Post", "issue_date": "2026-09-17",
                            "project_uuid": pu, "total_after_discount": 1000, "total_with_vat": 1220}),
            ("quote_lines", lu, {"quote_uuid": qu, "description": "Color", "quantity": 10,
                                 "unit": "hr", "unit_price": 100, "total": 1000}),
            ("jobs", ju, {"code": "C_PAWS", "title": "Commessa", "project_uuid": pu, "quote_uuid": qu}),
            ("job_cost_lines", tu, {"job_uuid": ju, "description": "Color",
                                    "quantity_quoted": 10, "unit": "hr"}),
        ):
            r = c.put(f"/v1/{ent}/{uid}", headers=H, json={"data": data})
            assert r.status_code == 200, r.text
        ids = {"client": s.query(Client).filter(Client.uuid == cu).one(),
               "project": s.query(Project).filter(Project.uuid == pu).one(),
               "quote": s.query(Quote).filter(Quote.uuid == qu).one(),
               "line": s.query(QuoteLine).filter(QuoteLine.uuid == lu).one(),
               "job": s.query(Job).filter(Job.uuid == ju).one(),
               "jcl": s.query(JobCostLine).filter(JobCostLine.uuid == tu).one(),
               "uuids": {"quote": qu, "project": pu}}
        yield c, s, H, ids
    main_mod.app.dependency_overrides.pop(get_db, None)
    v1_app.dependency_overrides.pop(get_db, None)


def test_internal_api_cannot_edit_paws_quote(env):
    c, s, H, d = env
    q = d["quote"]
    r = c.put(f"/quotes/api/{q.id}", headers=H, data={"title": "Ritoccato in Claqo"})
    assert r.status_code == 409, r.text
    assert r.json()["managed_by"] == "paws" and "title" in r.json()["detail"]
    s.expire_all()
    assert s.get(Quote, q.id).title == "Post"
    # Niente righe aggiunte da Claqo a un preventivo PAWS (totali di PAWS)
    r = c.post(f"/quotes/api/{q.id}/lines", headers=H,
               data={"description": "Extra", "quantity": 1, "unit": "hr", "unit_price": 50})
    assert r.status_code == 409
    assert s.query(QuoteLine).filter(QuoteLine.quote_id == q.id).count() == 1
    assert s.get(Quote, q.id).total_with_vat == 1220


def test_new_version_of_paws_quote_blocked_in_claqo(env):
    c, s, H, d = env
    q = d["quote"]
    r = c.post(f"/quotes/api/{q.id}/new-version", headers=H)
    assert r.status_code == 409 and "nuove versioni" in r.json()["detail"]
    assert r.json()["detail"].startswith("Il preventivo #")
    s.rollback()
    assert s.query(Quote).count() == 1
    # Le versioni create da PAWS (via /v1) passano
    r = c.put(f"/v1/quotes/{U()}", headers=H, json={"data": {
        "number": "PS_09_26-2", "title": "Post v2", "issue_date": "2026-10-01",
        "project_uuid": d["uuids"]["project"], "parent_quote_uuid": d["uuids"]["quote"],
        "total_after_discount": 900, "total_with_vat": 1098}})
    assert r.status_code == 200, r.text


def test_internal_api_project_locked_but_local_project_free(env):
    c, s, H, d = env
    p = d["project"]
    assert c.put(f"/projects/api/{p.id}", headers=H, data={"title": "X"}).status_code == 409
    s.rollback()  # sessione condivisa dal test: nell'app ogni richiesta ha la sua
    local = Project(tenant_id=1, code="P_LOC", title="Locale", client_id=d["client"].id)
    s.add(local); s.commit()
    assert c.put(f"/projects/api/{local.id}", headers=H, data={"title": "Locale v2"}).status_code == 200


def test_paws_can_still_write(env):
    c, s, H, d = env
    r = c.put(f"/v1/quotes/{d['uuids']['quote']}", headers=H, json={"data": {"title": "Post v2"}})
    assert r.status_code == 200, r.text
    s.expire_all()
    assert s.get(Quote, d["quote"].id).title == "Post v2"


def test_claqo_owned_fields_stay_editable(env):
    c, s, H, d = env
    jcl, job = d["jcl"], d["job"]
    # Consuntivo (Claqo) libero
    jcl.quantity_actual = 3; jcl.total_accrued = 300
    s.commit()
    # Quotato (PAWS) bloccato
    jcl.quantity_quoted = 99
    with pytest.raises(ManagedExternallyError):
        s.commit()
    s.rollback()
    # Lavorazione extra creata in Claqo dentro la commessa PAWS: libera
    s.add(JobCostLine(tenant_id=1, job_id=job.id, description="Extra notturno", is_extra=True))
    s.commit()
    # Campi solo-Claqo del progetto (es. storage) liberi
    d["project"].storage_root = "/mnt/san/P_PAWS"
    s.commit()


def test_hard_cost_link_free_invoice_data_locked(env):
    c, s, H, d = env
    su, iu = U(), U()
    c.put(f"/v1/suppliers/{su}", headers=H, json={"data": {"name": "Freelance"}})
    r = c.put(f"/v1/supplier_invoices/{iu}", headers=H, json={"data": {
        "number": "FP-1", "issue_date": "2026-11-20", "supplier_uuid": su,
        "amount_net": 500, "amount_total": 610}})
    assert r.status_code == 200, r.text
    si = s.query(SupplierInvoice).filter(SupplierInvoice.uuid == iu).one()
    si.job_cost_line_id = d["jcl"].id  # hard cost: deciso in Claqo
    s.commit()
    si.amount_net = 1  # dato fattura: di PAWS
    with pytest.raises(ManagedExternallyError):
        s.commit()
    s.rollback()


def test_delete_of_paws_record_blocked(env):
    c, s, H, d = env
    s.delete(d["line"])
    with pytest.raises(ManagedExternallyError):
        s.commit()
    s.rollback()
    assert s.query(QuoteLine).count() == 1


def test_boot_backfill_keeps_paws_quote_number(env):
    c, s, H, d = env
    import app.main as main_mod
    legacy = Quote(tenant_id=1, number="Q-2026-001", title="Locale", project_id=d["project"].id,
                   client_id=d["client"].id, issue_date=d["quote"].issue_date)
    s.add(legacy); s.commit()
    main_mod._auto_backfill_quote_v1_suffix()
    s.expire_all()
    assert s.get(Quote, d["quote"].id).number == "PS_09_26"  # numero PAWS intatto
    assert s.get(Quote, legacy.id).number == "Q-2026-001-v1"


# ── Interruttore integrazione ────────────────────────────────

def _admin():
    from app.services.auth import create_access_token
    return {"Cookie": f"access_token={create_access_token({'sub': 'm@t.local', 'tid': 1})}"}


def test_switch_off_unlocks_and_stops_api_and_events(env):
    c, s, H, d = env
    from app.models import IntegrationEvent
    A = _admin()
    st = c.get("/admin/api/integration", headers=A).json()
    assert st["enabled"] is True and st["can_manage"] is True
    r = c.post("/admin/api/integration", headers=A, data={"enabled": "false"})
    assert r.status_code == 200 and r.json()["enabled"] is False
    # /v1 spento anche con chiave valida
    r = c.get(f"/v1/quotes/{d['uuids']['quote']}", headers=H)
    assert r.status_code == 503 and "disattivata" in r.json()["detail"]
    # Dati PAWS modificabili in Claqo
    q = d["quote"]
    r = c.put(f"/quotes/api/{q.id}", headers=H, data={"title": "Ritocco a integrazione spenta"})
    assert r.status_code == 200, r.text
    # Nessun evento registrato
    n_events = s.query(IntegrationEvent).count()
    jcl = d["jcl"]
    jcl.quantity_actual = 7
    s.commit()
    assert s.query(IntegrationEvent).count() == n_events
    # Avviso: record PAWS toccati da spenta
    ch = c.get("/admin/api/integration", headers=A).json()["changed_while_disabled"]
    assert ch["count"] >= 1 and any(i["entity"] == "quotes" and i["id"] == q.id for i in ch["items"])


def test_switch_on_requires_confirm_when_records_changed(env):
    c, s, H, d = env
    A = _admin()
    c.post("/admin/api/integration", headers=A, data={"enabled": "false"})
    assert c.put(f"/quotes/api/{d['quote'].id}", headers=H, data={"title": "Toccato"}).status_code == 200
    r = c.post("/admin/api/integration", headers=A, data={"enabled": "true"})
    assert r.status_code == 409 and r.json()["changed_while_disabled"]["count"] >= 1
    assert c.get("/admin/api/integration", headers=A).json()["enabled"] is False
    r = c.post("/admin/api/integration", headers=A, data={"enabled": "true", "confirm": "true"})
    assert r.status_code == 200 and r.json()["enabled"] is True
    # Di nuovo bloccato e /v1 di nuovo attivo
    assert c.put(f"/quotes/api/{d['quote'].id}", headers=H, data={"title": "No"}).status_code == 409
    s.rollback()
    assert c.get(f"/v1/quotes/{d['uuids']['quote']}", headers=H).status_code == 200


def test_switch_not_reachable_with_api_key(env):
    c, s, H, d = env
    assert c.post("/admin/api/integration", headers=H, data={"enabled": "false"}).status_code == 403
    assert c.get("/admin/api/integration", headers=H).status_code == 403


def test_switch_default_off_for_new_tenant(db):
    from app.models import Tenant
    t = Tenant(id=5, name="Nuovo", slug="nuovo")
    db.add(t); db.flush()
    assert t.paws_integration_enabled is False
