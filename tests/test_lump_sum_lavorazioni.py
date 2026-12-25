"""v3.5.0-alpha.172.302 — Deliverable SOLO se marcato (listino o riga quote).

Righe non marcate con unità non temporale (forfait, week, pc...) diventano
JobCostLine "a corpo": nessun monte ore, maturato = ore svolte / ore prenotate
× quotato (max 100%), costo = ore reali × costo risorsa. Righe/voci con flag
NULL mantengono la regola legacy (solo hr/day → JCL).
"""
from datetime import datetime

import pytest

from app.services.cost_line_sync import (
    line_is_deliverable, price_item_is_deliverable, recompute_cost_line_actual,
    lump_hours_by_jcl,
)


@pytest.fixture
def quote_ctx(db):
    from app.models import Client, Project, Quote, QuoteStatus
    cli = Client(tenant_id=1, name="ACME")
    db.add(cli); db.flush()
    prj = Project(tenant_id=1, code="P-LMP", title="Lump Project", client_id=cli.id)
    db.add(prj); db.flush()
    q = Quote(tenant_id=1, number="Q-LMP-001", title="Lump", project_id=prj.id,
              client_id=cli.id, status=QuoteStatus.approved,
              issue_date=datetime(2026, 6, 1).date())
    db.add(q); db.flush()
    return q


def _line(db, q, **kw):
    from app.models import QuoteLine
    base = dict(quote_id=q.id, description="Voce", quantity=1.0, unit="pc",
                unit_price=100.0, total=100.0)
    base.update(kw)
    ln = QuoteLine(**base)
    db.add(ln); db.flush()
    return ln


def _convert(db, q):
    from app.routers.quotes import _create_job_from_quote
    db.refresh(q)
    job = _create_job_from_quote(db, q)
    db.flush()
    return job


# ── Regola di risoluzione ────────────────────────────────────────────

class _Obj:
    def __init__(self, **kw):
        self.__dict__.update(kw)


def test_line_flag_wins():
    assert line_is_deliverable(_Obj(is_deliverable=False, unit="pc", price_item=None)) is False
    assert line_is_deliverable(_Obj(is_deliverable=True, unit="pc", price_item=None)) is True


def test_line_null_uses_price_item_flag():
    pi = _Obj(is_deliverable=False, unit="pc")
    assert line_is_deliverable(_Obj(is_deliverable=None, unit="pc", price_item=pi)) is False


def test_line_null_legacy_rule():
    # pre-flag: hr/day → JCL, tutto il resto → deliverable (comportamento storico)
    assert line_is_deliverable(_Obj(is_deliverable=None, unit="day", price_item=None)) is False
    assert line_is_deliverable(_Obj(is_deliverable=None, unit="week", price_item=None)) is True


def test_price_item_legacy_derivation():
    assert price_item_is_deliverable(_Obj(is_deliverable=None, unit="pc")) is True
    assert price_item_is_deliverable(_Obj(is_deliverable=None, unit="day")) is False
    assert price_item_is_deliverable(_Obj(is_deliverable=False, unit="pc")) is False


# ── Spawn quote → job ────────────────────────────────────────────────

def test_unflagged_week_line_spawns_lump_jcl(db, quote_ctx):
    from app.models import JobCostLine, JobDeliverable
    ln = _line(db, quote_ctx, description="Conversioni", unit="week", quantity=2.0,
               unit_price=1000.0, total=2000.0, is_deliverable=False)
    job = _convert(db, quote_ctx)
    jcl = db.query(JobCostLine).filter(JobCostLine.quote_line_id == ln.id).one()
    assert jcl.is_lump_sum is True
    assert jcl.unit == "week"
    assert db.query(JobDeliverable).filter(JobDeliverable.job_id == job.id).count() == 0


def test_flagged_line_spawns_deliverables(db, quote_ctx):
    from app.models import JobCostLine, JobDeliverable
    ln = _line(db, quote_ctx, description="DCP", unit="pc", quantity=3.0,
               total=300.0, is_deliverable=True)
    job = _convert(db, quote_ctx)
    assert db.query(JobDeliverable).filter(JobDeliverable.quote_line_id == ln.id).count() == 3
    assert db.query(JobCostLine).filter(JobCostLine.job_id == job.id).count() == 0


def test_legacy_null_line_unchanged(db, quote_ctx):
    from app.models import JobDeliverable
    ln = _line(db, quote_ctx, description="Proiezioni", unit="pc", quantity=2.0, total=200.0)
    _convert(db, quote_ctx)
    assert db.query(JobDeliverable).filter(JobDeliverable.quote_line_id == ln.id).count() == 2


def test_time_line_is_plain_jcl(db, quote_ctx):
    from app.models import JobCostLine
    ln = _line(db, quote_ctx, description="Color", unit="hr", quantity=10.0, total=1000.0,
               is_deliverable=False)
    _convert(db, quote_ctx)
    jcl = db.query(JobCostLine).filter(JobCostLine.quote_line_id == ln.id).one()
    assert jcl.is_lump_sum is False


# ── Maturato a corpo ─────────────────────────────────────────────────

def _booking(db, jcl, day, h_start, h_end, done, resource):
    from app.models import (
        Booking, BookingAssignment, BookingStatus, BookingExecutionStatus, BookingState,
    )
    s, e = datetime(2026, 6, day, h_start, 0), datetime(2026, 6, day, h_end, 0)
    b = Booking(
        tenant_id=1, job_id=jcl.job_id, job_cost_line_id=jcl.id,
        start_datetime=s, end_datetime=e, status=BookingStatus.confirmed,
        state=BookingState.done if done else BookingState.confirmed,
        execution_status=BookingExecutionStatus.done if done else BookingExecutionStatus.planned,
    )
    db.add(b); db.flush()
    db.add(BookingAssignment(booking_id=b.id, resource_id=resource.id,
                             start_datetime=s, end_datetime=e, cost_rate_snap=50.0))
    db.flush()
    return b


@pytest.fixture
def lump_jcl(db, quote_ctx):
    from app.models import JobCostLine, Resource, ResourceType
    ln = _line(db, quote_ctx, description="Conversioni", unit="week", quantity=2.0,
               unit_price=1000.0, total=2000.0, is_deliverable=False)
    _convert(db, quote_ctx)
    jcl = db.query(JobCostLine).filter(JobCostLine.quote_line_id == ln.id).one()
    res = Resource(tenant_id=1, name="Op", type=ResourceType.person_internal, is_active=True)
    db.add(res); db.flush()
    return jcl, res


def test_lump_no_bookings_zero(db, lump_jcl):
    jcl, _ = lump_jcl
    recompute_cost_line_actual(db, jcl)
    assert jcl.total_accrued == 0.0
    assert jcl.total_expected == 0.0


def test_lump_accrues_by_booking_progress(db, lump_jcl):
    jcl, res = lump_jcl
    _booking(db, jcl, 10, 9, 17, True, res)    # 8h svolte
    _booking(db, jcl, 11, 9, 17, False, res)   # 8h prenotate
    out = recompute_cost_line_actual(db, jcl)
    assert out["lump_sum"] is True
    assert jcl.quantity_actual == pytest.approx(1.0)        # 50% di 2 week
    assert jcl.total_accrued == pytest.approx(1000.0)
    assert jcl.total_expected == pytest.approx(2000.0)
    assert jcl.total_cost_accrued == pytest.approx(400.0)   # 8h × 50
    assert lump_hours_by_jcl(db, [jcl.id])[jcl.id] == {"done": 8.0, "planned": 16.0}


def test_lump_all_done_caps_at_quoted(db, lump_jcl):
    jcl, res = lump_jcl
    _booking(db, jcl, 10, 9, 17, True, res)
    _booking(db, jcl, 11, 9, 19, True, res)
    recompute_cost_line_actual(db, jcl)
    assert jcl.total_accrued == pytest.approx(2000.0)


# ── Riporto dal vecchio cost report (α.172.404) ──────────────────────

def test_opening_hours_replace_past_bookings(db, quote_ctx):
    from datetime import date
    from app.models import JobCostLine, Resource, ResourceType
    ln = _line(db, quote_ctx, description="Color", unit="hr", quantity=40.0,
               unit_price=100.0, total=4000.0, is_deliverable=False)
    _convert(db, quote_ctx)
    jcl = db.query(JobCostLine).filter(JobCostLine.quote_line_id == ln.id).one()
    res = Resource(tenant_id=1, name="Op", type=ResourceType.person_internal, is_active=True)
    db.add(res); db.flush()
    jcl.opening_quantity, jcl.opening_date = 30.0, date(2026, 6, 10)
    recompute_cost_line_actual(db, jcl)
    assert jcl.total_accrued == pytest.approx(3000.0)       # anche senza prenotazioni
    assert jcl.total_expected == pytest.approx(3000.0)
    _booking(db, jcl, 10, 9, 17, True, res)    # già dentro il riporto
    _booking(db, jcl, 11, 9, 17, True, res)    # dopo: si somma
    _booking(db, jcl, 12, 9, 17, False, res)   # dopo, ancora da fare
    recompute_cost_line_actual(db, jcl)
    assert jcl.quantity_actual == pytest.approx(38.0)
    assert jcl.total_expected == pytest.approx(4600.0)
    assert jcl.total_cost_accrued == pytest.approx(800.0)   # costi interni su tutte le svolte


def test_opening_lump_can_exceed_quoted(db, lump_jcl):
    from datetime import date
    jcl, res = lump_jcl
    jcl.opening_quantity, jcl.opening_date = 5.0, date(2026, 6, 10)
    _booking(db, jcl, 9, 9, 17, True, res)
    recompute_cost_line_actual(db, jcl)
    assert jcl.quantity_actual == pytest.approx(5.0)        # quotate 2, fatte 5
    assert jcl.total_expected == pytest.approx(5000.0)
    jcl.opening_quantity = 1.0
    _booking(db, jcl, 11, 9, 17, True, res)
    _booking(db, jcl, 12, 9, 17, False, res)
    recompute_cost_line_actual(db, jcl)
    assert jcl.quantity_actual == pytest.approx(1.5)        # metà della parte restante
    assert jcl.total_expected == pytest.approx(2000.0)


def test_legacy_non_time_jcl_still_zeroed(db, quote_ctx):
    """JCL non-time senza is_lump_sum (legacy pre-restructure): resta azzerata."""
    from app.models import Job, JobCostLine
    job = Job(tenant_id=1, code="J-LEG", title="Leg", project_id=quote_ctx.project_id,
              client_id=quote_ctx.client_id)
    db.add(job); db.flush()
    jcl = JobCostLine(tenant_id=1, job_id=job.id, description="Old", unit="pc",
                      quantity_quoted=1.0, unit_price=100.0, total_accrued=100.0)
    db.add(jcl); db.flush()
    out = recompute_cost_line_actual(db, jcl)
    assert out["mode"] == "non_time_legacy_zeroed"
    assert jcl.total_accrued == 0.0


@pytest.fixture
def api(monkeypatch):
    """Admin su DB :memory: con categoria listino + quote in bozza."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool
    from fastapi.testclient import TestClient
    from app.models.models import Base
    from app.models import User, Role, PriceCategory, Client, Project, Quote, QuoteStatus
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
    role = Role(tenant_id=1, code="admin", name="Admin", permissions=[], is_system=True,
                is_active=True)
    s.add(role); s.flush()
    s.add(User(tenant_id=1, email="admin@test.local", full_name="Admin", hashed_password="x",
               role_id=role.id, is_active=True))
    cat = PriceCategory(tenant_id=1, name="Post")
    cli = Client(tenant_id=1, name="ACME")
    s.add_all([cat, cli]); s.flush()
    prj = Project(tenant_id=1, code="P-API", title="Api", client_id=cli.id)
    s.add(prj); s.flush()
    q = Quote(tenant_id=1, number="Q-API-001", title="Api", project_id=prj.id,
              client_id=cli.id, status=QuoteStatus.draft,
              issue_date=datetime(2026, 6, 1).date())
    s.add(q); s.commit()

    def _db():
        yield s

    main_mod.app.dependency_overrides[get_db] = _db
    tok = create_access_token({"sub": "admin@test.local", "tid": 1})
    try:
        with TestClient(main_mod.app, headers={"Cookie": f"access_token={tok}"}) as c:
            yield {"c": c, "s": s, "cat": cat.id, "quote": q.id}
    finally:
        main_mod.app.dependency_overrides.pop(get_db, None)
        s.close()
        engine.dispose()


def _add_line(api, **data):
    base = {"description": "Voce", "quantity": "1", "unit": "pc", "unit_price": "100"}
    base.update(data)
    r = api["c"].post(f"/quotes/api/{api['quote']}/lines", data=base)
    assert r.status_code == 200, r.text
    return r


def _quote_lines(api):
    r = api["c"].get(f"/quotes/api/{api['quote']}")
    assert r.status_code == 200, r.text
    return {l["description"]: l for l in r.json()["lines"]}


def test_api_pricelist_flag_roundtrip(api):
    c = api["c"]
    r = c.post("/pricelist/api/items", data={
        "category_id": api["cat"], "name": "DCP 4K", "unit": "pc", "is_deliverable": "true"})
    assert r.status_code == 200, r.text
    iid = r.json()["id"]
    assert c.get(f"/pricelist/api/items/{iid}").json()["is_deliverable"] is True
    c.put(f"/pricelist/api/items/{iid}", data={"is_deliverable": "false"})
    assert c.get(f"/pricelist/api/items/{iid}").json()["is_deliverable"] is False
    # unità a tempo: mai consegna
    r = c.post("/pricelist/api/items", data={
        "category_id": api["cat"], "name": "Color", "unit": "hr", "is_deliverable": "true"})
    assert c.get(f"/pricelist/api/items/{r.json()['id']}").json()["is_deliverable"] is False


def test_api_free_line_defaults_to_lump(api):
    _add_line(api, description="Conversioni", unit="week")
    ln = _quote_lines(api)["Conversioni"]
    assert ln["is_deliverable"] is False
    assert ln["is_lump_sum"] is True
    assert ln["unit_nature"] == "time_based"  # tab Lavorazioni


def test_api_line_inherits_listino_flag(api):
    c = api["c"]
    iid = c.post("/pricelist/api/items", data={
        "category_id": api["cat"], "name": "Master UHD", "unit": "pc",
        "is_deliverable": "true", "price_list": "500"}).json()["id"]
    _add_line(api, description="Master UHD", price_item_id=str(iid), unit_price="0",
              from_listino="1")
    assert _quote_lines(api)["Master UHD"]["is_deliverable"] is True


def test_api_toggle_line_deliverable(api):
    _add_line(api, description="Proiezioni", unit="pc")
    lid = _quote_lines(api)["Proiezioni"]["id"]
    r = api["c"].put(f"/quotes/api/{api['quote']}/lines/{lid}", data={"is_deliverable": "true"})
    assert r.status_code == 200, r.text
    ln = _quote_lines(api)["Proiezioni"]
    assert ln["is_deliverable"] is True and ln["unit_nature"] == "deliverable_qty"


def test_lump_jcl_not_legacy_migration_candidate(db, lump_jcl):
    from app.services.jcl_to_deliverable_migrator import scan_legacy_jcl
    jcl, _ = lump_jcl
    assert jcl.id not in {c["jcl_id"] for c in scan_legacy_jcl(db, tenant_id=1)}


def test_job_totals_include_deliverables(db, quote_ctx):
    """Lista e dettaglio cost report: totali = lavorazioni + consegne."""
    import asyncio
    from app.models import JobDeliverable
    from app.routers.cost_report import job_cost_report, list_cost_reports
    _line(db, quote_ctx, description="Forfait", total=1000.0, unit_price=1000.0, is_deliverable=False)
    _line(db, quote_ctx, description="DCP", total=600.0, unit_price=300.0, quantity=2.0, is_deliverable=True)
    job = _convert(db, quote_ctx)
    d = db.query(JobDeliverable).filter(JobDeliverable.job_id == job.id).first()
    d.quantity_delivered, d.total_accrued, d.billed_amount = 1.0, 300.0, 100.0
    db.flush()
    s = asyncio.run(job_cost_report(job.id, db))["summary"]
    r = next(x for x in asyncio.run(list_cost_reports(db)) if x["id"] == job.id)
    for t in (s, r):
        assert t["total_quoted"] == 1600.0
        assert t["total_accrued"] == 300.0
        assert t["billed_locked"] == 100.0
        assert t["accrued_post_period"] == 200.0
        assert t["total_expected"] == s["total_expected"] >= 600.0


def test_cost_report_of_other_tenant_is_404(db, quote_ctx):
    import asyncio
    from fastapi import HTTPException
    from app.models import Tenant
    from app.routers.cost_report import job_booking_summary, job_cost_report
    _line(db, quote_ctx, is_deliverable=False)
    job = _convert(db, quote_ctx)
    other = Tenant(id=99, name="Altra", slug="altra-cr")
    db.add(other); db.flush()
    job.tenant_id = other.id
    db.flush()
    for call in (job_cost_report(job.id, db), job_booking_summary(job.id, db=db)):
        with pytest.raises(HTTPException) as e:
            asyncio.run(call)
        assert e.value.status_code == 404


def test_overrun_price_applies_only_beyond_quoted(db, quote_ctx):
    from datetime import date
    from app.models import JobCostLine
    from app.services.cost_line_sync import line_quantity
    ln = _line(db, quote_ctx, description="Color", unit="hr", quantity=40.0,
               unit_price=80.0, total=3200.0, is_deliverable=False)
    _convert(db, quote_ctx)
    jcl = db.query(JobCostLine).filter(JobCostLine.quote_line_id == ln.id).one()
    jcl.opening_quantity, jcl.opening_date = 50.0, date(2026, 6, 10)
    recompute_cost_line_actual(db, jcl)
    assert jcl.total_accrued == pytest.approx(4000.0)       # senza prezzo extra: come prima
    jcl.overrun_unit_price = 100.0
    recompute_cost_line_actual(db, jcl)
    assert jcl.total_accrued == pytest.approx(4200.0)       # 40 × 80 + 10 × 100
    assert line_quantity(jcl, jcl.total_accrued) == pytest.approx(50.0)
    jcl.opening_quantity = 30.0
    recompute_cost_line_actual(db, jcl)
    assert jcl.total_accrued == pytest.approx(2400.0)
    assert line_quantity(jcl, jcl.total_accrued) == pytest.approx(30.0)


def test_line_detail_hides_prices_without_view_finance(db, quote_ctx, monkeypatch):
    import asyncio
    from app.models import JobCostLine
    from app.routers.jobs import get_cost_line_detail
    from app.services import rbac
    ln = _line(db, quote_ctx, unit="hr", is_deliverable=False)
    job = _convert(db, quote_ctx)
    jcl = db.query(JobCostLine).filter(JobCostLine.quote_line_id == ln.id).one()
    jcl.overrun_unit_price = 120.0
    db.flush()
    monkeypatch.setattr(rbac, "current_user_optional", lambda request: None)
    for allowed in (False, True):
        monkeypatch.setattr(rbac, "can_view_finance", lambda user, ok=allowed: ok)
        line = asyncio.run(get_cost_line_detail(job.id, jcl.id, None, db))["line"]
        assert line["overrun_unit_price"] == (120.0 if allowed else None)
        assert line["unit_price"] == (100.0 if allowed else None)
