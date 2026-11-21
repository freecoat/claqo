"""Integrazione PAWS fase F — registro modifiche Claqo → PAWS (docs/INTEGRAZIONE_PAWS.md)."""
import uuid as uuid_mod
from datetime import datetime, date, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.models.models import (
    Base, User, Role, Tenant, UserRole, Resource, ResourceType, Booking, BookingAssignment,
    JobCostLine, ResourceUnavailability, IntegrationEvent, SupplierInvoice,
)
from app.services.api_keys import generate_api_key

FULL = ["view_planning", "manage_users", "manage_roles", "view_punches_all",
        "approve_unavailability", "view_settings_global", "view_resources",
        "edit_cost_lines", "view_cost_report", "edit_clients", "edit_projects",
        "create_projects", "view_deliverables", "edit_invoices", "view_invoices"]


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
    full = Role(tenant_id=1, code="paws", name="PAWS", permissions=FULL, is_active=True)
    ro = Role(tenant_id=1, code="ro", name="Solo progetti", permissions=["view_projects"], is_active=True)
    s.add_all([full, ro]); s.flush()
    s.add(User(id=1, tenant_id=1, email="paws@t.local", full_name="PAWS", hashed_password="segreto",
               role=UserRole.viewer, role_id=full.id))
    s.add(User(id=2, tenant_id=1, email="ro@t.local", full_name="RO", hashed_password="x",
               role=UserRole.viewer, role_id=ro.id))
    keys = {}
    for uid in (1, 2):
        plain, prefix, h = generate_api_key()
        s.add(ApiKey(tenant_id=1, name=f"k{uid}", key_prefix=prefix, key_hash=h, user_id=uid))
        keys[uid] = {"Authorization": f"Bearer {plain}"}
    s.commit()
    main_mod.app.dependency_overrides[get_db] = lambda: s
    v1_app.dependency_overrides[get_db] = lambda: s
    with TestClient(main_mod.app) as c:
        # Riparte da registro vuoto: il setup sopra ha generato eventi (utenti, ruoli)
        s.query(IntegrationEvent).delete(); s.commit()
        yield c, s, keys[1], keys[2]
    main_mod.app.dependency_overrides.pop(get_db, None)
    v1_app.dependency_overrides.pop(get_db, None)


def _events(c, h, **params):
    r = c.get("/v1/events", headers=h, params=params)
    assert r.status_code == 200, r.text
    return r.json()


def _booking(s, resource=None):
    start = datetime(2026, 12, 3, 9, 0)
    b = Booking(tenant_id=1, start_datetime=start, end_datetime=start + timedelta(hours=9))
    s.add(b); s.flush()
    if resource is not None:
        s.add(BookingAssignment(booking_id=b.id, resource_id=resource.id,
                                start_datetime=b.start_datetime, end_datetime=b.end_datetime))
    s.commit()
    return b


def test_claqo_changes_are_logged_and_readable(env):
    c, s, h, _ = env
    r = Resource(tenant_id=1, name="Sala 2", type=ResourceType.studio)
    s.add(r); s.commit()
    b = _booking(s, r)
    ev = _events(c, h)["events"]
    kinds = [(e["entity"], e["op"], e["origin"]) for e in ev]
    assert ("resources", "create", "claqo") in kinds
    assert ("bookings", "create", "claqo") in kinds
    assert ("booking_assignments", "create", "claqo") in kinds
    bev = next(e for e in ev if e["entity"] == "bookings")
    assert bev["uuid"] == b.uuid
    rec = c.get(f"/v1/bookings/{b.uuid}", headers=h).json()
    assert rec["data"]["start_datetime"] == "2026-12-03T09:00:00"
    a = c.get(f"/v1/booking_assignments/{s.query(BookingAssignment).one().uuid}", headers=h).json()
    assert a["data"]["booking_uuid"] == b.uuid and a["data"]["resource_uuid"] == r.uuid


def test_update_only_for_contract_fields(env):
    c, s, h, _ = env
    u = s.get(User, 2)
    u.last_login = datetime(2026, 11, 21, 10, 0)  # login: non è nel contratto
    s.commit()
    assert _events(c, h)["events"] == []
    u.full_name = "Mario Rossi"
    s.commit()
    ev = _events(c, h)["events"]
    assert [(e["entity"], e["op"], e["changed_fields"]) for e in ev] == \
        [("users", "update", ["full_name"])]
    rec = c.get(f"/v1/users/{u.uuid}", headers=h).json()
    assert rec["data"]["full_name"] == "Mario Rossi"
    assert "hashed_password" not in rec["data"] and "segreto" not in str(rec)


def test_delete_event_and_cursor(env):
    c, s, h, _ = env
    b = _booking(s)
    first = _events(c, h)
    cursor = first["next_after"]
    buuid = b.uuid
    s.delete(b); s.commit()
    page = _events(c, h, after=cursor)
    assert [(e["entity"], e["op"], e["uuid"]) for e in page["events"]] == [("bookings", "delete", buuid)]
    assert _events(c, h, after=page["next_after"])["events"] == []


def test_paws_writes_are_marked_as_echo_and_actuals_flow_back(env):
    c, s, h, _ = env
    cu, pu, ju, tu = U(), U(), U(), U()
    c.put(f"/v1/clients/{cu}", headers=h, json={"data": {"name": "C"}})
    c.put(f"/v1/projects/{pu}", headers=h, json={"data": {"code": "P", "title": "T", "client_uuid": cu}})
    from app.models import Role as R
    s.query(R).filter(R.code == "paws").one().permissions = FULL + ["edit_cost_lines"]
    s.commit()
    r = c.put(f"/v1/jobs/{ju}", headers=h, json={"data": {"code": "C_X", "title": "J", "project_uuid": pu}})
    assert r.status_code == 200, r.text
    r = c.put(f"/v1/job_cost_lines/{tu}", headers=h, json={"data": {
        "job_uuid": ju, "description": "Color", "quantity_quoted": 4, "unit": "hr"}})
    assert r.status_code == 200, r.text
    ev = _events(c, h, entity="job_cost_lines")["events"]
    assert [(e["op"], e["origin"]) for e in ev] == [("create", "paws")]
    # Claqo matura le ore (dalle prenotazioni) → evento "claqo" verso PAWS
    jcl = s.query(JobCostLine).filter(JobCostLine.uuid == tu).one()
    jcl.quantity_actual = 2.5; jcl.total_accrued = 375
    s.commit()
    ev = _events(c, h, entity="job_cost_lines", after=ev[-1]["id"])["events"]
    assert [(e["op"], e["origin"], e["changed_fields"]) for e in ev] == \
        [("update", "claqo", ["quantity_actual", "total_accrued"])]
    rec = c.get(f"/v1/job_cost_lines/{tu}", headers=h).json()
    assert rec["data"]["quantity_actual"] == 2.5 and rec["data"]["total_accrued"] == 375
    # Il consuntivo resta di Claqo: PAWS non lo può scrivere
    assert c.put(f"/v1/job_cost_lines/{tu}", headers=h,
                 json={"data": {"quantity_actual": 9}}).status_code == 422


def test_events_filtered_by_permissions(env):
    c, s, h, ro = env
    _booking(s)
    assert _events(c, h)["events"]
    assert _events(c, ro)["events"] == []  # niente view_planning
    assert c.get("/v1/bookings", headers=ro).status_code == 403


def test_unavailability_without_tenant_column(env):
    c, s, h, _ = env
    r = Resource(tenant_id=1, name="Anna", type=ResourceType.person_internal)
    s.add(r); s.flush()
    s.add(ResourceUnavailability(resource_id=r.id, start_date=date(2026, 12, 24),
                                 end_date=date(2026, 12, 31)))
    s.commit()
    ev = _events(c, h, entity="resource_unavailabilities")["events"]
    assert len(ev) == 1
    assert s.get(IntegrationEvent, ev[0]["id"]).tenant_id == 1
    rec = c.get(f"/v1/resource_unavailabilities/{ev[0]['uuid']}", headers=h).json()
    assert rec["data"]["resource_uuid"] == r.uuid and rec["data"]["end_date"] == "2026-12-31"


def test_list_by_updated_since_and_pagination(env):
    c, s, h, _ = env
    for i in range(5):
        s.add(Resource(tenant_id=1, name=f"R{i}", type=ResourceType.equipment))
    s.commit()
    p1 = c.get("/v1/resources", headers=h, params={"limit": 3}).json()
    assert len(p1["items"]) == 3 and p1["has_more"] is True
    p2 = c.get("/v1/resources", headers=h, params={"limit": 3, "after_id": p1["next_after_id"]}).json()
    assert len(p2["items"]) == 2 and p2["has_more"] is False
    future = (datetime.utcnow() + timedelta(days=1)).isoformat()
    assert c.get("/v1/resources", headers=h, params={"updated_since": future}).json()["items"] == []


def test_supplier_invoice_data_from_paws_hard_cost_link_from_claqo(env):
    c, s, h, _ = env
    su, cu, pu, ju, tu, iu = U(), U(), U(), U(), U(), U()
    assert c.put(f"/v1/suppliers/{su}", headers=h, json={"data": {"name": "Freelance Srl"}}).status_code == 200
    c.put(f"/v1/clients/{cu}", headers=h, json={"data": {"name": "C"}})
    c.put(f"/v1/projects/{pu}", headers=h, json={"data": {"code": "P", "title": "T", "client_uuid": cu}})
    c.put(f"/v1/jobs/{ju}", headers=h, json={"data": {"code": "C_X", "title": "J", "project_uuid": pu}})
    c.put(f"/v1/job_cost_lines/{tu}", headers=h, json={"data": {
        "job_uuid": ju, "description": "Online esterno", "quantity_quoted": 1, "unit": "forfait"}})
    # PAWS: dati fattura passiva (Account Payable)
    r = c.put(f"/v1/supplier_invoices/{iu}", headers=h, json={"data": {
        "number": "FP-12", "issue_date": "2026-11-20", "supplier_uuid": su,
        "amount_net": 1000, "vat_rate": 22, "amount_vat": 220, "amount_total": 1220}})
    assert r.status_code == 200, r.text
    # Il collegamento hard cost NON è scrivibile da PAWS
    assert c.put(f"/v1/supplier_invoices/{iu}", headers=h,
                 json={"data": {"job_cost_line_uuid": tu}}).status_code == 422
    cursor = _events(c, h, entity="supplier_invoices")["next_after"]
    # Claqo collega la fattura alla riga di costo → evento verso PAWS
    si = s.query(SupplierInvoice).filter(SupplierInvoice.uuid == iu).one()
    jcl = s.query(JobCostLine).filter(JobCostLine.uuid == tu).one()
    si.job_cost_line_id = jcl.id; si.job_id = jcl.job_id
    s.commit()
    ev = _events(c, h, entity="supplier_invoices", after=cursor)["events"]
    assert [(e["op"], e["origin"], e["changed_fields"]) for e in ev] == \
        [("update", "claqo", ["job_cost_line_uuid", "job_uuid"])]
    rec = c.get(f"/v1/supplier_invoices/{iu}", headers=h).json()
    assert rec["data"]["job_cost_line_uuid"] == tu and rec["data"]["job_uuid"] == ju
    assert rec["data"]["amount_total"] == 1220
    # PAWS cambia l'importo → costo esterno della riga da ricalcolare
    jcl.accrued_stale = False; s.commit()
    c.put(f"/v1/supplier_invoices/{iu}", headers=h, json={"data": {"amount_net": 1100, "amount_total": 1342}})
    s.refresh(jcl)
    assert jcl.accrued_stale is True
    # Cancellazione PAWS: cestino + ricalcolo
    jcl.accrued_stale = False; s.commit()
    assert c.delete(f"/v1/supplier_invoices/{iu}", headers=h).status_code == 200
    s.refresh(si); s.refresh(jcl)
    assert si.deleted_at is not None and jcl.accrued_stale is True


def test_event_logging_is_fail_soft(env, monkeypatch):
    c, s, h, _ = env
    import app.services.sync_events as se_ev

    def boom(session):
        raise RuntimeError("registro rotto")
    monkeypatch.setattr(se_ev, "collect_events", boom)
    s.add(Resource(tenant_id=1, name="Sala 9", type=ResourceType.studio))
    s.commit()  # la modifica dell'utente non si blocca
    assert s.query(Resource).filter(Resource.name == "Sala 9").count() == 1
