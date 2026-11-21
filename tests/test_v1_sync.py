"""Integrazione PAWS fase C — API /v1 di scrittura (docs/INTEGRAZIONE_PAWS.md)."""
import uuid as uuid_mod

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.models.models import (
    Base, User, Role, Tenant, UserRole, Client, Project, PriceItem, ExternalLink,
    Department, DeliverableUnitNature, Quote, QuoteLine, JobCostLine, Job, JobDeliverable,
)
from app.services.api_keys import generate_api_key
from app.services.sync_entities import compare_versions

PAWS_PERMS = ["manage_departments", "edit_resources", "edit_clients", "edit_pricelist",
              "edit_projects", "create_projects", "edit_invoices", "edit_quotes", "view_quotes",
              "edit_cost_lines", "view_cost_report", "edit_deliverables", "view_deliverables"]


def U():
    return str(uuid_mod.uuid4())


@pytest.fixture
def env(monkeypatch):
    import app.database as database
    import app.main as main_mod
    from app.database import get_db
    from app.models import ApiKey
    e = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False},
                      poolclass=StaticPool, future=True)
    Base.metadata.create_all(e)
    S = sessionmaker(bind=e, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(database, "engine", e)
    monkeypatch.setattr(database, "SessionLocal", S)
    s = S()
    s.add(Tenant(id=1, name="T", slug="t", is_active=True,
               paws_integration_enabled=True)); s.flush()
    full = Role(tenant_id=1, code="paws", name="PAWS", permissions=PAWS_PERMS,
                is_system=False, is_active=True)
    ro = Role(tenant_id=1, code="ro", name="Sola lettura", permissions=["view_projects"],
              is_system=False, is_active=True)
    s.add_all([full, ro]); s.flush()
    s.add(User(id=1, tenant_id=1, email="paws@t.local", full_name="PAWS", hashed_password="x",
               role=UserRole.viewer, role_id=full.id, is_active=True))
    s.add(User(id=2, tenant_id=1, email="ro@t.local", full_name="RO", hashed_password="x",
               role=UserRole.viewer, role_id=ro.id, is_active=True))
    keys = {}
    for uid in (1, 2):
        plain, prefix, h = generate_api_key()
        s.add(ApiKey(tenant_id=1, name=f"k{uid}", key_prefix=prefix, key_hash=h, user_id=uid))
        keys[uid] = {"Authorization": f"Bearer {plain}"}
    s.commit()
    main_mod.app.dependency_overrides[get_db] = lambda: s
    # La sotto-app /v1 ha il suo dependency_overrides
    from app.routers.v1_sync import v1_app
    v1_app.dependency_overrides[get_db] = lambda: s
    with TestClient(main_mod.app) as c:
        yield c, s, keys[1], keys[2]
    main_mod.app.dependency_overrides.pop(get_db, None)
    v1_app.dependency_overrides.pop(get_db, None)


def _put(c, h, entity, uid, data, **meta):
    return c.put(f"/v1/{entity}/{uid}", headers=h, json={"data": data, **meta})


def _seed_client(c, h):
    cu = U()
    assert _put(c, h, "clients", cu, {"name": "Fandango", "vat_number": "IT123"}).status_code == 200
    return cu


def test_compare_versions():
    assert compare_versions("10", "9") == 1
    assert compare_versions("9", "10") == -1
    assert compare_versions("2026-11-21T10:00:00", "2026-11-21T09:00:00") == 1
    assert compare_versions("abc", "abc") == 0


def test_create_then_update_client(env):
    c, s, h, _ = env
    cu = U()
    r = _put(c, h, "clients", cu, {"name": "Fandango", "city": "Roma"}, external_id="C-1", version=1)
    assert r.status_code == 200, r.text
    assert r.json()["created"] is True
    cl = s.query(Client).filter(Client.uuid == cu).one()
    assert (cl.name, cl.city, cl.tenant_id) == ("Fandango", "Roma", 1)
    link = s.query(ExternalLink).one()
    assert (link.system, link.entity_type, link.external_id, link.external_version, link.master) == \
        ("paws", "clients", "C-1", "1", "external")
    # Update parziale: solo city
    r = _put(c, h, "clients", cu, {"city": "Milano"}, version=2)
    assert r.json() == {"uuid": cu, "id": cl.id, "created": False, "changed": ["city"],
                        "skipped": None, "dry_run": False}
    s.refresh(cl)
    assert (cl.name, cl.city) == ("Fandango", "Milano")
    # GET restituisce lo stato nel formato contratto
    g = c.get(f"/v1/clients/{cu}", headers=h).json()
    assert g["data"]["city"] == "Milano" and g["uuid"] == cu


def test_versions_stale_and_same(env):
    c, _, h, _ = env
    cu = U()
    _put(c, h, "clients", cu, {"name": "A"}, version=5)
    same = _put(c, h, "clients", cu, {"name": "B"}, version=5)
    assert same.status_code == 200 and same.json()["skipped"]
    stale = _put(c, h, "clients", cu, {"name": "C"}, version=4)
    assert stale.status_code == 409
    assert c.get(f"/v1/clients/{cu}", headers=h).json()["data"]["name"] == "A"


def test_project_requires_existing_client_ref(env):
    c, s, h, _ = env
    pu = U()
    r = _put(c, h, "projects", pu, {"code": "P1", "title": "Film", "client_uuid": U()})
    assert r.status_code == 422 and "non trovato" in r.json()["detail"]
    cu = _seed_client(c, h)
    r = _put(c, h, "projects", pu, {"code": "P1", "title": "Film", "client_uuid": cu,
                                    "status": "active", "delivery_deadline": "2027-03-01"})
    assert r.status_code == 200, r.text
    p = s.query(Project).filter(Project.uuid == pu).one()
    assert p.client_id == s.query(Client).filter(Client.uuid == cu).one().id
    assert str(p.delivery_deadline) == "2027-03-01" and p.status.value == "active"
    assert c.get(f"/v1/projects/{pu}", headers=h).json()["data"]["client_uuid"] == cu


def test_missing_required_and_bad_values(env):
    c, _, h, _ = env
    assert _put(c, h, "clients", U(), {"city": "Roma"}).status_code == 422
    cu = _seed_client(c, h)
    r = _put(c, h, "projects", U(), {"code": "P", "title": "T", "client_uuid": cu, "status": "boh"})
    assert r.status_code == 422
    r = _put(c, h, "clients", cu, {"name": "X", "campo_inventato": 1})
    assert r.status_code == 422


def test_dry_run_writes_nothing(env):
    c, s, h, _ = env
    cu = U()
    r = c.put(f"/v1/clients/{cu}?dry_run=true", headers=h, json={"data": {"name": "Prova"}})
    assert r.status_code == 200 and r.json()["dry_run"] is True and r.json()["created"] is True
    assert s.query(Client).count() == 0
    assert s.query(ExternalLink).count() == 0


def test_unique_conflict_with_local_record_is_409(env):
    """Record già presente in Claqo (stesso code, altro uuid): niente duplicato,
    409 → riconciliazione (fase D)."""
    c, s, h, _ = env
    cu = _seed_client(c, h)
    cl = s.query(Client).one()
    s.add(Project(tenant_id=1, code="P-LOC", title="Locale", client_id=cl.id)); s.commit()
    r = _put(c, h, "projects", U(), {"code": "P-LOC", "title": "Da PAWS", "client_uuid": cu})
    assert r.status_code == 409
    assert s.query(Project).count() == 1


def test_external_id_already_linked_elsewhere(env):
    c, _, h, _ = env
    _put(c, h, "clients", U(), {"name": "A"}, external_id="C-9")
    r = _put(c, h, "clients", U(), {"name": "B"}, external_id="C-9")
    assert r.status_code == 409


def test_price_item_domain_rules(env):
    c, s, h, _ = env
    cat = U()
    assert _put(c, h, "price_categories", cat, {"name": "Color"}).status_code == 200
    iu = U()
    r = _put(c, h, "price_items", iu, {"name": "Grading", "unit": "hr", "price_list": 300,
                                       "category_uuid": cat, "is_deliverable": True})
    assert r.status_code == 200, r.text
    it = s.query(PriceItem).filter(PriceItem.uuid == iu).one()
    # Unità a tempo: mai consegna; unit_nature derivata dall'unità
    assert it.is_deliverable is False
    assert it.unit_nature == DeliverableUnitNature.time_based


def test_delete_soft_and_restore_on_upsert(env):
    c, s, h, _ = env
    cu = _seed_client(c, h)
    pu = U()
    _put(c, h, "projects", pu, {"code": "P2", "title": "Doc", "client_uuid": cu})
    r = c.delete(f"/v1/projects/{pu}", headers=h)
    assert r.status_code == 200 and r.json()["deleted"] is True
    p = s.query(Project).execution_options(include_deleted=True).filter(Project.uuid == pu).one()
    assert p.deleted_at is not None
    assert c.delete(f"/v1/projects/{pu}", headers=h).json()["already_deleted"] is True
    # PAWS lo rimanda vivo → ripristinato, non duplicato
    r = _put(c, h, "projects", pu, {"title": "Doc v2"})
    assert r.status_code == 200 and "deleted_at" in r.json()["changed"]
    s.refresh(p)
    assert p.deleted_at is None and p.title == "Doc v2"
    # Clienti: nessun cestino → DELETE non esposto
    assert c.delete(f"/v1/clients/{cu}", headers=h).status_code == 405


def test_department_delete_is_deactivation(env):
    c, s, h, _ = env
    du = U()
    _put(c, h, "departments", du, {"code": "DI", "name": "DI / Video"})
    c.delete(f"/v1/departments/{du}", headers=h)
    assert s.query(Department).filter(Department.uuid == du).one().is_active is False


def test_permissions_enforced(env):
    c, s, h, ro = env
    r = _put(c, ro, "clients", U(), {"name": "X"})
    assert r.status_code == 403
    assert s.query(Client).count() == 0
    assert c.get("/v1/entities", headers=ro).status_code == 200
    # Lettura: il ruolo RO ha view_projects ma non view_clients
    cu = _seed_client(c, h)
    assert c.get(f"/v1/clients/{cu}", headers=ro).status_code == 403
    pu = U()
    _put(c, h, "projects", pu, {"code": "PR", "title": "T", "client_uuid": cu})
    assert c.get(f"/v1/projects/{pu}", headers=ro).status_code == 200


def test_requires_auth(env):
    c, *_ = env
    assert c.put(f"/v1/clients/{U()}", json={"data": {"name": "X"}}).status_code == 401


def test_openapi_contract_lists_entities(env):
    c, _, h, _ = env
    spec = c.get("/v1/openapi.json", headers=h).json()
    paths = spec["paths"]
    for name in ("departments", "suppliers", "resources", "clients",
                 "price_categories", "price_items", "projects", "quotes", "quote_lines",
                 "jobs", "job_cost_lines", "job_deliverables"):
        assert f"/{name}/{{uuid}}" in paths
    assert "ProjectsData" in spec["components"]["schemas"]
    assert "revision" in spec["components"]["schemas"]["QuotesData"]["properties"]
    # Master Claqo: solo lettura
    for name in ("resources", "job_deliverables"):
        assert set(paths[f"/{name}/{{uuid}}"]) == {"get"}
    # Il contratto /v1 non espone le API interne
    assert not any(p.startswith("/projects/api") for p in paths)


# ── Preventivi (blocco 2) ────────────────────────────────────

def _seed_project(c, h, code="P-Q"):
    cu = _seed_client(c, h)
    pu = U()
    assert _put(c, h, "projects", pu, {"code": code, "title": "Film", "client_uuid": cu}).status_code == 200
    return cu, pu


def _quote(c, h, pu, qu=None, **data):
    qu = qu or U()
    body = {"number": "PAWS-Q-1", "title": "Post", "issue_date": "2026-11-21",
            "project_uuid": pu, "revision": 2, "status": "sent",
            # Totali di PAWS volutamente NON coerenti con la formula Claqo
            "subtotal_gross": 1000, "subtotal": 900,
            "total_after_discount": 850, "total_with_vat": 1037, **data}
    r = _put(c, h, "quotes", qu, body)
    assert r.status_code == 200, r.text
    return qu


def _line(c, h, qu, lu=None, **data):
    lu = lu or U()
    body = {"description": "Color", "quantity": 10, "unit": "hr", "unit_price": 100,
            "total": 777, "quote_uuid": qu, **data}
    r = _put(c, h, "quote_lines", lu, body)
    assert r.status_code == 200, r.text
    return lu


def test_quote_totals_and_number_from_paws(env):
    c, s, h, _ = env
    cu, pu = _seed_project(c, h)
    qu = _quote(c, h, pu)
    lu = _line(c, h, qu)
    _line(c, h, qu, description="Master DCP", quantity=1, unit="pc", unit_price=500,
          total=500, is_deliverable=True)
    q = s.query(Quote).filter(Quote.uuid == qu).one()
    s.refresh(q)
    # Numero, revisione e totali sono quelli di PAWS (nessun ricalcolo)
    assert (q.number, q.version) == ("PAWS-Q-1", 2)
    assert (q.subtotal_gross, q.subtotal, q.total_after_discount, q.total_with_vat) == \
        (1000, 900, 850, 1037)
    line = s.query(QuoteLine).filter(QuoteLine.uuid == lu).one()
    assert line.total == 777 and line.price_item_id is None
    # Cliente denormalizzato dal progetto
    assert q.client_id == s.query(Client).filter(Client.uuid == cu).one().id
    # Split lavorazioni/consegne ricalcolato dalle righe (per il cost report)
    assert (q.subtotal_gross_jcl, q.subtotal_gross_deliverable) == (1000, 500)
    g = c.get(f"/v1/quotes/{qu}", headers=h).json()
    assert g["data"]["revision"] == 2 and g["data"]["project_uuid"] == pu
    assert c.get(f"/v1/quote_lines/{lu}", headers=h).json()["data"]["quote_uuid"] == qu
    # Nessuna conversione automatica in job
    assert s.query(Job).count() == 0


def test_quote_line_time_unit_never_deliverable(env):
    c, s, h, _ = env
    _, pu = _seed_project(c, h)
    qu = _quote(c, h, pu)
    lu = _line(c, h, qu, is_deliverable=True)
    assert s.query(QuoteLine).filter(QuoteLine.uuid == lu).one().is_deliverable is False


def test_quote_follows_project_client(env):
    c, s, h, _ = env
    _, pu = _seed_project(c, h, code="P-A")
    cu2, pu2 = _seed_project(c, h, code="P-B")
    qu = _quote(c, h, pu)
    _put(c, h, "quotes", qu, {"project_uuid": pu2})
    q = s.query(Quote).filter(Quote.uuid == qu).one()
    assert q.client_id == s.query(Client).filter(Client.uuid == cu2).one().id


def test_quote_number_conflict_with_local_quote(env):
    c, s, h, _ = env
    _, pu = _seed_project(c, h)
    _quote(c, h, pu)
    r = _put(c, h, "quotes", U(), {"number": "PAWS-Q-1", "title": "Dup", "issue_date": "2026-11-21",
                                   "project_uuid": pu, "total_after_discount": 1, "total_with_vat": 1})
    assert r.status_code == 409


def test_quote_delete_and_restore(env):
    c, s, h, _ = env
    _, pu = _seed_project(c, h)
    qu = _quote(c, h, pu)
    r = c.delete(f"/v1/quotes/{qu}", headers=h)
    assert r.status_code == 200 and r.json()["deleted"] is True
    q = s.query(Quote).execution_options(include_deleted=True).filter(Quote.uuid == qu).one()
    assert q.deleted_at is not None and q.number.startswith("~B")  # numero liberato
    # Il numero è di nuovo disponibile per un altro preventivo
    _quote(c, h, pu, number="PAWS-Q-1", title="Nuovo")
    s.expire_all()
    # PAWS rimanda quello cancellato con un altro numero → ripristinato
    r = _put(c, h, "quotes", qu, {"number": "PAWS-Q-1b"})
    assert r.status_code == 200 and "deleted_at" in r.json()["changed"]
    q = s.query(Quote).filter(Quote.uuid == qu).one()
    assert q.deleted_at is None and q.number == "PAWS-Q-1b"


def test_quote_line_delete_hard_and_blocked_when_referenced(env):
    c, s, h, _ = env
    cu, pu = _seed_project(c, h)
    qu = _quote(c, h, pu)
    l1 = _line(c, h, qu)
    l2 = _line(c, h, qu, description="Online", unit_price=50, total=500)
    q = s.query(Quote).filter(Quote.uuid == qu).one()
    s.refresh(q)
    assert q.subtotal_gross_jcl == 1500
    # Riga libera: cancellata definitivamente, split aggiornato
    r = c.delete(f"/v1/quote_lines/{l1}", headers=h)
    assert r.status_code == 200, r.text
    assert s.query(QuoteLine).filter(QuoteLine.uuid == l1).count() == 0
    s.refresh(q)
    assert q.subtotal_gross_jcl == 500
    assert c.get(f"/v1/quote_lines/{l1}", headers=h).status_code == 404
    # Riga collegata a una riga di costo: bloccata
    line2 = s.query(QuoteLine).filter(QuoteLine.uuid == l2).one()
    p = s.query(Project).filter(Project.uuid == pu).one()
    job = Job(tenant_id=1, code="J1", title="J", project_id=p.id, client_id=p.client_id)
    s.add(job); s.flush()
    s.add(JobCostLine(tenant_id=1, job_id=job.id, quote_line_id=line2.id, description="x"))
    s.commit()
    r = c.delete(f"/v1/quote_lines/{l2}", headers=h)
    assert r.status_code == 409 and "job_cost_lines" in r.json()["detail"]
    assert s.query(QuoteLine).filter(QuoteLine.uuid == l2).count() == 1


def test_quote_line_move_between_quotes_updates_both_splits(env):
    c, s, h, _ = env
    _, pu = _seed_project(c, h)
    qa = _quote(c, h, pu)
    qb = _quote(c, h, pu, number="PAWS-Q-2")
    lu = _line(c, h, qa)
    _put(c, h, "quote_lines", lu, {"quote_uuid": qb})
    a = s.query(Quote).filter(Quote.uuid == qa).one()
    b = s.query(Quote).filter(Quote.uuid == qb).one()
    s.refresh(a); s.refresh(b)
    assert (a.subtotal_gross_jcl, b.subtotal_gross_jcl) == (0, 1000)


# ── Job, righe di costo, deliverable (blocco 3) ──────────────

def _job(c, h, pu, ju=None, **data):
    ju = ju or U()
    r = _put(c, h, "jobs", ju, {"code": "C_TEST26", "title": "Commessa", "project_uuid": pu, **data})
    assert r.status_code == 200, r.text
    return ju


def test_job_from_commessa(env):
    c, s, h, _ = env
    cu, pu = _seed_project(c, h)
    qu = _quote(c, h, pu)
    ju = _job(c, h, pu, quote_uuid=qu, status="active", budget_quoted=850)
    j = s.query(Job).filter(Job.uuid == ju).one()
    assert j.code == "C_TEST26" and j.status.value == "active"
    assert j.client_id == s.query(Client).filter(Client.uuid == cu).one().id
    assert j.quote_id == s.query(Quote).filter(Quote.uuid == qu).one().id
    # Al più un job per preventivo
    r = _put(c, h, "jobs", U(), {"code": "C_ALTRO", "title": "X", "project_uuid": pu, "quote_uuid": qu})
    assert r.status_code == 409
    # Cancellare = annullare (ore/costi di Claqo conservati)
    r = c.delete(f"/v1/jobs/{ju}", headers=h)
    assert r.status_code == 200 and r.json()["already_deleted"] is False
    s.refresh(j)
    assert j.status.value == "cancelled"


def test_job_cost_line_quoted_only_and_rules(env):
    c, s, h, _ = env
    _, pu = _seed_project(c, h)
    ju = _job(c, h, pu)
    t1, t2 = U(), U()
    r = _put(c, h, "job_cost_lines", t1, {"job_uuid": ju, "description": "COLOR CORRECTION",
                                          "quantity_quoted": 4, "unit": "hr", "unit_price": 150,
                                          "total_quoted": 600})
    assert r.status_code == 200, r.text
    r = _put(c, h, "job_cost_lines", t2, {"job_uuid": ju, "description": "Conversioni",
                                          "quantity_quoted": 1, "unit": "forfait", "unit_price": 900,
                                          "total_quoted": 900})
    assert r.status_code == 200, r.text
    a = s.query(JobCostLine).filter(JobCostLine.uuid == t1).one()
    b = s.query(JobCostLine).filter(JobCostLine.uuid == t2).one()
    assert a.is_lump_sum is False and b.is_lump_sum is True
    assert a.total_expected == 600  # default = quotato
    assert a.quantity_actual == 0 and a.total_accrued == 0
    # Ore svolte e maturato sono di Claqo: non scrivibili da PAWS
    r = _put(c, h, "job_cost_lines", t1, {"quantity_actual": 3})
    assert r.status_code == 422
    # Cambio del quotato → maturato da ricalcolare (cost report)
    a.accrued_stale = False; s.commit()
    _put(c, h, "job_cost_lines", t1, {"quantity_quoted": 6, "total_quoted": 900})
    s.refresh(a)
    assert a.accrued_stale is True


def test_job_cost_line_delete_guarded(env):
    c, s, h, _ = env
    _, pu = _seed_project(c, h)
    ju = _job(c, h, pu)
    t1, t2 = U(), U()
    for t in (t1, t2):
        _put(c, h, "job_cost_lines", t, {"job_uuid": ju, "description": "X", "quantity_quoted": 1,
                                         "unit": "hr"})
    # Usata da un deliverable (creato in Claqo) → bloccata
    job = s.query(Job).filter(Job.uuid == ju).one()
    jcl2 = s.query(JobCostLine).filter(JobCostLine.uuid == t2).one()
    s.add(JobDeliverable(tenant_id=1, job_id=job.id, name="DCP", unit="pc",
                         job_cost_line_id=jcl2.id))
    s.commit()
    r = c.delete(f"/v1/job_cost_lines/{t2}", headers=h)
    assert r.status_code == 409 and "job_deliverables" in r.json()["detail"]
    # Libera → cancellata
    assert c.delete(f"/v1/job_cost_lines/{t1}", headers=h).status_code == 200
    assert s.query(JobCostLine).filter(JobCostLine.uuid == t1).count() == 0


def test_claqo_spawns_deliverables_from_paws_quote(env):
    """Decisione 21/11/2026: i deliverable li crea Claqo dalle righe consegna
    del preventivo PAWS quando arriva la commessa."""
    c, s, h, _ = env
    _, pu = _seed_project(c, h)
    qu = _quote(c, h, pu)
    _line(c, h, qu)  # Color, hr → lavorazione: nessun deliverable
    l2 = _line(c, h, qu, description="Prores 422 HD HQ", quantity=2, unit="pc",
               unit_price=250, total=500, is_deliverable=True)
    assert s.query(JobDeliverable).count() == 0  # nessuna commessa ancora
    ju = _job(c, h, pu, quote_uuid=qu)
    job = s.query(Job).filter(Job.uuid == ju).one()
    dl = s.query(JobDeliverable).filter(JobDeliverable.job_id == job.id).all()
    # pc = deliverable_qty → 1 deliverable per unità
    assert len(dl) == 2 and {d.name for d in dl} == {"Prores 422 HD HQ"}
    assert all(d.total_quoted == 250 and d.unit_nature == DeliverableUnitNature.deliverable_qty
               for d in dl)
    line2 = s.query(QuoteLine).filter(QuoteLine.uuid == l2).one()
    assert all(d.quote_line_id == line2.id for d in dl)
    # Idempotente: rimandare commessa/riga non duplica
    _put(c, h, "jobs", ju, {"title": "Commessa v2"})
    _put(c, h, "quote_lines", l2, {"detail": "note"})
    assert s.query(JobDeliverable).filter(JobDeliverable.job_id == job.id).count() == 2
    # Riga consegna arrivata DOPO la commessa → deliverable creato
    _line(c, h, qu, description="DCP", quantity=1, unit="pc", unit_price=900, total=900,
          is_deliverable=True)
    assert s.query(JobDeliverable).filter(JobDeliverable.job_id == job.id).count() == 3
    # PAWS legge lo stato lavorazioni, non lo scrive
    du = dl[0].uuid
    g = c.get(f"/v1/job_deliverables/{du}", headers=h).json()
    assert g["data"]["job_uuid"] == ju and "status" in g["data"]
    assert c.put(f"/v1/job_deliverables/{du}", headers=h,
                 json={"data": {"name": "x"}}).status_code == 405
    assert c.delete(f"/v1/job_deliverables/{du}", headers=h).status_code == 405


def test_resources_are_claqo_master(env):
    c, s, h, _ = env
    from app.models import Resource, ResourceType
    s.add(Resource(tenant_id=1, name="Sala 2", type=ResourceType.studio)); s.commit()
    r = s.query(Resource).one()
    s.refresh(r)
    assert c.get(f"/v1/resources/{r.uuid}", headers=h).json()["data"]["name"] == "Sala 2"
    assert c.put(f"/v1/resources/{U()}", headers=h,
                 json={"data": {"name": "X", "type": "studio"}}).status_code == 405
    ents = {e["name"]: e for e in c.get("/v1/entities", headers=h).json()}
    assert ents["resources"]["master"] == "claqo" and ents["quotes"]["master"] == "paws"
