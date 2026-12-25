"""Fatture intestate al cliente del preventivo e sforamenti a listino (α.172.406)."""
from datetime import date

import pytest

from tests.test_role_access_matrix import as_role, env  # noqa: F401  (fixture)
from tests.test_lump_sum_lavorazioni import _convert, _line, quote_ctx  # noqa: F401  (fixture)

BASE = "/finance/api/billing"
FISCAL = dict(vat_number="01234567897", sdi_code="ABCDEFG", address="Via Roma 1",
              zip_code="00100", city="Roma", province="RM", country="IT")


@pytest.fixture
def two_quotes(env):  # noqa: F811
    """Un progetto, due preventivi: uno del cliente del progetto, uno di un altro."""
    from app.models import (BillingBatch, BillingBatchLine, BillingBatchStatus, Client, Job,
                            JobCostLine, JCLBillingStatus, Quote, QuoteStatus, Tenant)
    s = env["s"]
    t = s.get(Tenant, 1)
    for k, v in dict(vat_number="01234567897", fiscal_regime="RF01", legal_name="Frame",
                     street_address="Via Po 2", zip_code="00100", city="Roma",
                     province="RM").items():
        setattr(t, k, v)
    other = Client(tenant_id=1, name="Distributore", **FISCAL)
    s.add(other)
    main = s.get(Client, env["client"])
    for k, v in FISCAL.items():
        setattr(main, k, v)
    s.flush()
    out = {"main": main.id, "other": other.id}
    for key, cid in (("main", main.id), ("other", other.id)):
        q = Quote(tenant_id=1, number=f"Q-{key}", title=key, project_id=env["project"],
                  client_id=cid, status=QuoteStatus.approved, issue_date=date(2026, 12, 1))
        s.add(q); s.flush()
        # il job porta apposta il cliente del progetto: decide il preventivo
        job = Job(tenant_id=1, code=f"J-{key}", title=key, project_id=env["project"],
                  client_id=main.id, quote_id=q.id)
        s.add(job); s.flush()
        for n, st in (("batch", JCLBillingStatus.in_batch), ("free", JCLBillingStatus.not_billed)):
            j = JobCostLine(tenant_id=1, job_id=job.id, description=n, unit="hr", unit_price=100,
                            quantity_quoted=10, quantity_actual=10, total_quoted=1000,
                            total_accrued=1000, is_billable=True, billing_status=st)
            s.add(j); s.flush()
            out[f"{key}_{n}"] = j.id
        b = BillingBatch(tenant_id=1, project_id=env["project"], code=f"BB-{key}",
                         period_start=date(2026, 12, 1), period_end=date(2026, 12, 31),
                         status=BillingBatchStatus.approved, total_proposed=1000,
                         total_approved=1000)
        s.add(b); s.flush()
        s.add(BillingBatchLine(batch_id=b.id, job_cost_line_id=out[f"{key}_batch"],
                               description=key, quantity=10, unit="hr", unit_price=100,
                               total_proposed=1000, total_approved=1000))
        out[f"bb_{key}"] = b.id
    s.commit()
    return out


def test_invoice_goes_to_quote_client(env, two_quotes):  # noqa: F811
    from app.models import Invoice
    acc = as_role(env, "admin")
    assert acc.get(f"{BASE}/{two_quotes['bb_other']}").json()["client_name"] == "Distributore"
    for key in ("other", "main"):
        r = acc.post(f"{BASE}/{two_quotes['bb_' + key]}/invoice", data={"issue_date": "2026-12-25"})
        assert r.status_code == 200, r.text
        inv = env["s"].get(Invoice, r.json()["invoice_id"])
        assert inv.client_id == two_quotes[key]
        if key == "other":
            assert inv.client_legal_name_snap.startswith("Distributore")


def test_list_filter_uses_quote_client(env, two_quotes):  # noqa: F811
    r = as_role(env, "admin").get(BASE, params={"client_id": two_quotes["other"]})
    assert [b["id"] for b in r.json()] == [two_quotes["bb_other"]]


def test_mixed_clients_cannot_share_an_invoice(env, two_quotes):  # noqa: F811
    from app.models import Invoice
    adm = as_role(env, "admin")
    pid = str(env["project"])
    assert adm.get(f"{BASE}/composable-batches", params={"project_id": pid}).json()["mixed_clients"] is True
    r = adm.post(f"{BASE}/compose-invoice", data={"project_id": pid, "issue_date": "2026-12-25"})
    assert r.status_code == 400 and "Distributore" in r.text
    r = adm.post(f"{BASE}/compose-invoice", data={"project_id": pid, "issue_date": "2026-12-25",
                                                  "batch_ids": str(two_quotes["bb_other"])})
    assert r.status_code == 200, r.text
    assert env["s"].get(Invoice, r.json()["invoice_id"]).client_id == two_quotes["other"]


def test_transmit_refuses_mixed_clients(env, two_quotes):  # noqa: F811
    adm = as_role(env, "admin")
    data = {"project_id": str(env["project"]), "period_start": "2026-12-01",
            "period_end": "2026-12-31",
            "jcl_ids": f"{two_quotes['main_free']},{two_quotes['other_free']}"}
    r = adm.post(BASE, data=data)
    assert r.status_code == 400 and "Distributore (J-other)" in r.text
    r = adm.post(BASE, data={**data, "jcl_ids": str(two_quotes["other_free"])})
    assert r.status_code == 200, r.text
    assert r.json()["client_id"] == two_quotes["other"]


def test_new_quote_overrun_at_list_price(db, quote_ctx):  # noqa: F811
    from app.models import JobCostLine
    from app.services.cost_line_sync import recompute_cost_line_actual
    quote_ctx.package_discount = -0.25
    ln = _line(db, quote_ctx, unit="hr", quantity=10.0, unit_price=100.0, is_deliverable=False)
    _convert(db, quote_ctx)
    jcl = db.query(JobCostLine).filter(JobCostLine.quote_line_id == ln.id).one()
    assert (jcl.unit_price, jcl.overrun_unit_price) == (75.0, 100.0)
    jcl.opening_quantity, jcl.opening_date = 12.0, date(2026, 6, 10)
    recompute_cost_line_actual(db, jcl)
    assert jcl.total_accrued == pytest.approx(950.0)   # 10 × 75 + 2 × 100


def test_no_overrun_price_without_discount(db, quote_ctx):  # noqa: F811
    from app.models import JobCostLine
    ln = _line(db, quote_ctx, unit="hr", quantity=10.0, unit_price=100.0, is_deliverable=False)
    up = _line(db, quote_ctx, unit="hr", quantity=1.0, unit_price=100.0, allowance=0.1,
               is_deliverable=False)
    _convert(db, quote_ctx)
    for x in (ln, up):
        jcl = db.query(JobCostLine).filter(JobCostLine.quote_line_id == x.id).one()
        assert jcl.overrun_unit_price is None
