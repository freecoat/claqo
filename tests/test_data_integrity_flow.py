"""Tenuta del dato lungo tutto il flusso (α.172.388).

Percorre con le API vere, e con il ruolo giusto per ogni passaggio:
cliente → progetto → preventivo → approvazione → job → prenotazioni fatte →
maturato → cost report di periodo → rettifica e validazione → fattura →
incassi parziale e totale; poi un secondo periodo rimandato al producer.

Dopo ogni passaggio esegue `tools/db_integrity_audit.py` sul database del
test (riferimenti, tenant, totali, stati) e verifica che gli importi si
conservino da un passaggio all'altro: quanto preventivato arriva al job,
quanto maturato arriva al lotto, approvato + perso = proposto, la fattura
riporta l'approvato, gli incassi chiudono la fattura.
"""
import json
from datetime import date

import pytest

from tests.test_role_access_matrix import as_role, env  # noqa: F401  (fixture)
from tools.db_integrity_audit import audit_connection

BASE = "/finance/api/billing"


def audit(step):
    """Nessun errore d'integrità nel DB del test dopo `step`."""
    import app.database as database
    raw = database.engine.raw_connection()
    try:
        found = audit_connection(raw.driver_connection)
    finally:
        raw.close()
    errors = [f for f in found if f["severity"] == "error"]
    assert not errors, f"dopo «{step}»: " + "; ".join(
        f"{f['check']} {f['table']}#{f['id']} {f['detail']}" for f in errors[:10])
    return found


def ok(r, *codes):
    if r.status_code not in (codes or (200,)):
        print("FAILCALL", r.request.method, r.request.url.path, r.status_code, r.text[:600])
    assert r.status_code in (codes or (200,)), f"{r.request.method} {r.request.url.path}: {r.status_code} {r.text[:300]}"
    try:
        return r.json()
    except ValueError:
        return {}


@pytest.fixture
def flow(env):  # noqa: F811
    from datetime import time
    from app.models import Resource, Tenant, WorkingHoursPolicy
    s = env["s"]
    # orario come nel DB reale: 9-13 / 14-18, pausa pranzo 13-14 (decisione 19/12)
    s.add(WorkingHoursPolicy(tenant_id=1, name="CCNL", is_default=True, morning_start=time(9),
                             morning_end=time(13), afternoon_start=time(14), afternoon_end=time(18)))
    t = s.get(Tenant, 1)
    for k, v in {"legal_name": "Frame Srl", "vat_number": "IT01234567897", "address": "Via Roma 1",
                 "street_address": "Via Roma 1", "city": "Roma", "zip_code": "00100", "province": "RM",
                 "country": "IT", "fiscal_regime": "RF01", "iban": "IT60X0542811101000000123456"}.items():
        setattr(t, k, v)
    res = Resource(tenant_id=1, name="Colorist", type="person_internal", hourly_rate=100, daily_rate=800,
                   is_active=True, user_id=env["users"]["operator"])
    s.add(res); s.commit()
    return {"res": res.id}


def _booking(c, job_id, jcl_id, res, day):
    ass = json.dumps([{"resource_id": res, "start_datetime": f"{day}T09:00:00",
                       "end_datetime": f"{day}T18:00:00"}])
    d = ok(c.post("/planning/api/bookings", data={
        "assignments": ass, "job_id": job_id, "job_cost_line_id": jcl_id, "kind": "project",
        "status": "confirmed", "force_single_type": "true"}))
    bid = d.get("id") or (d.get("booking") or {}).get("id") or (d.get("bookings") or [{}])[0].get("id")
    assert bid, d
    ok(c.patch(f"/planning/api/bookings/{bid}/state", data={"state": "done"}))
    return bid


def test_full_flow_keeps_data_consistent(env, flow):  # noqa: F811
    from app.models import (BillingBatch, BillingBatchStatus, Invoice, InvoiceStatus, Job, JobCostLine,
                            JCLBillingStatus, JCLBilledSlice, LossEntry, Project, Quote)
    s = env["s"]
    am, prod, acc = as_role(env, "account_manager"), as_role(env, "producer"), as_role(env, "accounting")
    adm = as_role(env, "admin")

    # 1. cliente e progetto (l'account manager crea il cliente; il progetto ha un AM)
    cid = ok(am.post("/clients/api", data={"name": "Studio Flusso Srl", "vat_number": "IT09876543217", "sdi_code": "ABC1234", "address": "Via Po 2", "zip_code": "20100", "city": "Milano", "province": "MI", "country": "IT"}))["id"]
    pid = ok(am.post("/projects/api", data={"code": "FLX", "title": "Film flusso", "client_id": cid,
                                            "account_manager_user_id": env["users"]["account_manager"]}))["id"]
    s.expire_all()
    assert s.get(Project, pid).account_manager_user_id == env["users"]["account_manager"]
    audit("cliente e progetto")

    # 2. preventivo con sconto di riga, riga opzionale e sconto pacchetto
    qid = ok(adm.post("/quotes/api", data={"project_id": pid, "title": "Post", "vat_rate": 22,
                                           "issue_date": "2026-11-02", "package_discount": 0}))["id"]
    lines = [("Conform", 5, "day", 1000.0, 0.0, None), ("Color grading", 8, "day", 1650.0, 0.10, None),
             ("Supervisione", 2, "day", 500.0, 0.0, None), ("Restauro extra", 1, "day", 900.0, 0.0, "1")]
    for i, (desc, qty, unit, price, disc, opt) in enumerate(lines, 1):
        data = {"description": desc, "section": "A", "position": f"A.{i}", "quantity": qty, "unit": unit,
                "unit_price": price, "line_discount_pct": disc}
        if opt:
            data["is_optional"] = opt
        ok(adm.post(f"/quotes/api/{qid}/lines", data=data))
    s.expire_all()
    q = s.get(Quote, qid)
    net = 5 * 1000 + 8 * 1650 * 0.9 + 2 * 500
    opt_line = next(l for l in q.lines if l.description == "Restauro extra")
    if opt_line.is_optional:
        assert q.total_after_discount == pytest.approx(net, abs=0.01)
        assert q.total_with_vat == pytest.approx(round(net * 1.22, 2), abs=0.01)
    audit("preventivo")

    # 3. invio e approvazione (l'AM del progetto approva) → job con righe di costo
    ok(adm.put(f"/quotes/api/{qid}/status", data={"status": "sent"}))
    assert adm.put(f"/quotes/api/{qid}/status", data={"status": "approved"}).status_code == 403
    ok(am.put(f"/quotes/api/{qid}/status", data={"status": "approved"}))
    s.expire_all()
    job = s.query(Job).filter_by(quote_id=qid).one()
    assert job.project_id == pid and job.client_id == cid
    jcls = {l.description: l for l in s.query(JobCostLine).filter_by(job_id=job.id).all()}
    assert {"Conform", "Color grading", "Supervisione"} <= set(jcls)
    quoted = sum(l.total_quoted for d, l in jcls.items() if d != "Restauro extra")
    assert quoted == pytest.approx(net, abs=0.05), "il preventivato non arriva intero al job"
    audit("approvazione e job")

    # 4. lavoro fatto a novembre: 2 giornate di conform, 1 di color
    for day in ("2026-11-03", "2026-11-04"):
        _booking(prod, job.id, jcls["Conform"].id, flow["res"], day)
    _booking(prod, job.id, jcls["Color grading"].id, flow["res"], "2026-11-05")
    ok(adm.post(f"/cost-report/api/job/{job.id}/reconcile-actuals"))
    s.expire_all()
    conform = s.get(JobCostLine, jcls["Conform"].id)
    color = s.get(JobCostLine, jcls["Color grading"].id)
    assert conform.quantity_actual == pytest.approx(2) and color.quantity_actual == pytest.approx(1)
    accrued = conform.total_accrued + color.total_accrued
    assert accrued > 0
    audit("lavoro fatto e maturato")

    # 5. il producer invia il cost report di novembre
    b = ok(prod.post(BASE, data={"project_id": pid, "period_start": "2026-11-01", "period_end": "2026-11-30"}))
    bid = b.get("id") or (b.get("batch") or {}).get("id")
    s.expire_all()
    batch = s.get(BillingBatch, bid)
    assert batch.total_proposed == pytest.approx(accrued, abs=0.01), "il maturato non arriva intero al lotto"
    assert {l.job_cost_line_id for l in batch.lines} == {conform.id, color.id}
    assert all(s.get(JobCostLine, i).billing_batch_id == bid for i in (conform.id, color.id))
    audit("invio cost report")

    # 6. l'AM rettifica una riga (sconto) e valida
    line = next(l for l in batch.lines if l.job_cost_line_id == color.id)
    cut = round(line.total_proposed - 150, 2)
    ok(am.patch(f"{BASE}/{bid}/lines/{line.id}", data={"total_approved": str(cut), "loss_reason": "manager_discount"}))
    ok(am.post(f"{BASE}/{bid}/approve"))
    s.expire_all()
    batch = s.get(BillingBatch, bid)
    assert batch.status == BillingBatchStatus.approved
    assert batch.total_approved + batch.total_lost == pytest.approx(batch.total_proposed, abs=0.01)
    assert batch.total_lost == pytest.approx(150, abs=0.01)
    assert s.query(LossEntry).filter_by(project_id=pid).one().amount == pytest.approx(150, abs=0.01)
    audit("rettifica e validazione")

    # 7. la contabilità emette la fattura
    ok(acc.post(f"{BASE}/{bid}/invoice", data={"issue_date": "2026-12-01", "vat_rate": 22}))
    s.expire_all()
    batch = s.get(BillingBatch, bid)
    inv = s.get(Invoice, batch.invoice_id)
    assert batch.status == BillingBatchStatus.invoiced and inv.status == InvoiceStatus.approved
    assert inv.client_id == cid and inv.subtotal == pytest.approx(batch.total_approved, abs=0.01)
    assert inv.total == pytest.approx(round(inv.subtotal * 1.22, 2), abs=0.02)
    assert s.get(JobCostLine, conform.id).billing_status == JCLBillingStatus.billed
    slices = s.query(JCLBilledSlice).filter(JCLBilledSlice.invoice_id == inv.id).all()
    assert slices and all(sl.voided_at is None for sl in slices)
    audit("emissione fattura")

    # 8. invio e incassi: parziale, poi saldo → pagata
    ok(acc.put(f"/finance/api/invoices/{inv.id}/status", data={"status": "sent"}), 200)
    half = round(inv.total / 2, 2)
    ok(acc.post(f"/finance/api/invoices/{inv.id}/payments", data={"amount": half, "payment_date": "2026-12-10"}))
    audit("incasso parziale")
    s.expire_all()
    assert s.get(Invoice, inv.id).amount_paid == pytest.approx(half)
    rest = round(inv.total - half, 2)
    ok(acc.post(f"/finance/api/invoices/{inv.id}/payments", data={"amount": rest, "payment_date": "2026-12-20"}))
    s.expire_all()
    inv = s.get(Invoice, inv.id)
    assert inv.amount_paid == pytest.approx(inv.total, abs=0.01)
    assert inv.status == InvoiceStatus.paid
    audit("saldo")

    # 9. lo stesso periodo non si fattura due volte: né il fatturato né lo sconto
    #    concesso dall'AM (α.172.388: prima i 150 € scontati tornavano nel lotto)
    again = prod.post(BASE, data={"project_id": pid, "period_start": "2026-11-01", "period_end": "2026-11-30"})
    assert again.status_code >= 400 or not (again.json().get("lines") or []), \
        "lo sconto concesso torna da fatturare (doppio conteggio)"
    audit("nuovo invio sullo stesso periodo")

    # 10. dicembre: nuovo lavoro, l'AM rimanda al producer → righe liberate
    _booking(prod, job.id, jcls["Conform"].id, flow["res"], "2026-12-02")
    ok(adm.post(f"/cost-report/api/job/{job.id}/reconcile-actuals"))
    b2 = ok(prod.post(BASE, data={"project_id": pid, "period_start": "2026-12-01", "period_end": "2026-12-31"}))
    bid2 = b2.get("id") or (b2.get("batch") or {}).get("id")
    ok(am.post(f"{BASE}/{bid2}/return", data={"note": "Manca il dettaglio"}))
    s.expire_all()
    assert s.get(BillingBatch, bid2).status == BillingBatchStatus.returned
    assert s.query(JobCostLine).filter_by(billing_batch_id=bid2).count() == 0
    # la fattura di novembre resta intatta
    assert s.get(Invoice, inv.id).subtotal == pytest.approx(s.get(BillingBatch, bid).total_approved, abs=0.01)
    audit("rimando al producer")

    # 11. reinvio di dicembre: si riprende solo il lavoro non ancora fatturato
    b3 = ok(prod.post(BASE, data={"project_id": pid, "period_start": "2026-12-01", "period_end": "2026-12-31"}))
    bid3 = b3.get("id") or (b3.get("batch") or {}).get("id")
    s.expire_all()
    b3o = s.get(BillingBatch, bid3)
    assert b3o.total_proposed == pytest.approx(conform.unit_price, abs=0.01), \
        f"dicembre deve contenere solo la giornata nuova, non {b3o.total_proposed}"
    audit("reinvio dopo il rimando")


def test_audit_detects_broken_data(env):  # noqa: F811
    """Il controllo trova davvero gli errori (non passa sempre)."""
    from app.models import Invoice, InvoiceLine, InvoicePayment, Job, Project
    s = env["s"]
    inv = s.query(Invoice).first()
    inv.subtotal, inv.total = 100, 122
    s.add(InvoiceLine(invoice_id=inv.id, description="x", quantity=1, unit_price=90, total=90, vat_rate=22))
    s.add(InvoicePayment(tenant_id=1, invoice_id=inv.id, amount=50, payment_date=date(2026, 12, 1)))
    other = Project(tenant_id=1, code="P2", title="Altro", client_id=env["client"]); s.add(other); s.flush()
    s.add(Job(tenant_id=1, code="J-X", title="J", project_id=other.id, client_id=env["client"] + 999))
    s.commit()
    import app.database as database
    raw = database.engine.raw_connection()
    try:
        checks = {f["check"] for f in audit_connection(raw.driver_connection) if f["severity"] == "error"}
    finally:
        raw.close()
    assert {"invoice.subtotal", "invoice.paid_sum", "ref.orphan"} <= checks, checks


@pytest.mark.parametrize("total,price,qty", [(1335.0, 1485.0, 0.8989899), (2000.0, 1000.0, 2.0),
                                             (0.01, 1650.0, 0.00000606), (999.99, 333.33, 3.0)])
def test_invoice_line_qty_matches_sdi_rule(total, price, qty):
    """PrezzoTotale = Quantita × PrezzoUnitario entro 1 centesimo (scarto SDI 00423)."""
    from app.services.invoice_totals import invoice_line_qty
    from app.services.sdi_xml import _fmt_qty, _fmt_unit_price
    q, p = invoice_line_qty(total, price)
    assert abs(float(_fmt_qty(q)) * float(_fmt_unit_price(p)) - total) <= 0.01
    assert q == pytest.approx(qty, rel=1e-6) or (q, p) == (1.0, round(total, 2))


@pytest.mark.parametrize("value,out", [(5, "5.00"), (1, "1.00"), (0.899, "0.899"), (0.8989899, "0.8989899"),
                                       (2.5, "2.50"), (-1, "-1.00")])
def test_sdi_quantity_format(value, out):
    """Quantita FatturaPA: da 2 a 8 decimali (prima usciva "5", formato non valido)."""
    from app.services.sdi_xml import _fmt_qty
    assert _fmt_qty(value) == out
