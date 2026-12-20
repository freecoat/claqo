"""Flusso del cost report di periodo (α.172.384, fase 3d).

Decisioni di Matteo del 19-20/12: il producer invia il cost report del
periodo (= lotto di fatturazione); l'account manager lo valida (= approva il
lotto), oppure lo rimanda al producer con un commento, oppure lo corregge e
lo passa all'amministrazione; ogni rettifica in negativo resta tracciata; la
contabilità emette la fattura. Avvisi in Claqo (+ email riassuntiva).
"""
from datetime import date

import pytest

from tests.test_role_access_matrix import as_role, env  # noqa: F401  (fixture)

BASE = "/finance/api/billing"


@pytest.fixture
def batch(env):  # noqa: F811
    from app.models import (BillingBatch, BillingBatchLine, BillingBatchStatus, Job, JobCostLine,
                            JCLBillingStatus, Project)
    s = env["s"]
    s.get(Project, env["project"]).account_manager_user_id = env["users"]["account_manager"]
    job = Job(tenant_id=1, code="J-3D", title="J", project_id=env["project"], client_id=env["client"])
    s.add(job); s.flush()
    jcl = JobCostLine(tenant_id=1, job_id=job.id, description="Color grading", unit="day",
                      unit_price=1000, total_quoted=1000, total_accrued=1000, is_billable=True,
                      billing_status=JCLBillingStatus.in_batch)
    s.add(jcl); s.flush()
    b = BillingBatch(tenant_id=1, project_id=env["project"], code="BB-3D",
                     period_start=date(2026, 12, 1), period_end=date(2026, 12, 31),
                     status=BillingBatchStatus.draft, total_proposed=1000, total_approved=1000,
                     transmitted_by_user_id=env["users"]["producer"])
    s.add(b); s.flush()
    jcl.billing_batch_id = b.id
    line = BillingBatchLine(batch_id=b.id, job_cost_line_id=jcl.id, description="Color grading",
                            quantity=1, unit="day", unit_price=1000, total_proposed=1000,
                            total_approved=1000)
    s.add(line)
    s.commit()
    return {"id": b.id, "line": line.id, "jcl": jcl.id}


def _notified(env, kind):
    from app.models import Notification
    env["s"].expire_all()
    return {n.user_id for n in env["s"].query(Notification).filter_by(kind=kind).all()}


def test_submit_needs_submit_permission(env):  # noqa: F811
    data = {"project_id": str(env["project"]), "period_start": "2026-12-01",
            "period_end": "2026-12-31"}
    # la contabilità non invia cost report
    assert as_role(env, "accounting").post(BASE, data=data).status_code == 403
    # il producer sì (qui nessuna riga da inviare: errore di contenuto, non di permesso)
    assert as_role(env, "producer").post(BASE, data=data).status_code != 403


def test_only_account_manager_validates(env, batch):  # noqa: F811
    url = f"{BASE}/{batch['id']}/approve"
    # il manager ha il permesso ma il progetto ha un account manager
    assert as_role(env, "manager").post(url).status_code == 403
    assert as_role(env, "producer").post(url).status_code == 403
    am = as_role(env, "account_manager")
    d = am.get(f"{BASE}/{batch['id']}").json()
    assert d["actions"]["validate"] is True and d["referent"]["reason"] == "assigned"
    assert as_role(env, "accounting").get(f"{BASE}/{batch['id']}").json()["actions"]["emit"] is False


def test_adjust_validate_tracks_losses_and_notifies(env, batch):  # noqa: F811
    from app.models import BillingBatch, BillingBatchStatus, LossEntry
    s = env["s"]
    am = as_role(env, "account_manager")
    line_url = f"{BASE}/{batch['id']}/lines/{batch['line']}"
    assert am.patch(line_url, data={"total_approved": "900", "loss_reason": "manager_discount",
                                    "notes": "sconto concordato"}).status_code == 200
    assert am.patch(line_url, data={"total_approved": "800", "loss_reason": "written_off"}).status_code == 200
    r = am.post(f"{BASE}/{batch['id']}/approve")
    assert r.status_code == 200, r.text
    s.expire_all()
    b = s.get(BillingBatch, batch["id"])
    assert b.status == BillingBatchStatus.approved and b.total_lost == pytest.approx(200)
    assert s.query(LossEntry).filter_by(billing_batch_line_id=batch["line"]).one().amount == pytest.approx(200)
    # lo storico conserva entrambe le rettifiche, non solo l'ultima
    ev = as_role(env, "accounting").get(f"{BASE}/{batch['id']}").json()
    edits = [e for e in ev["events"] if e["kind"] == "line_edited"]
    assert [(e["detail"]["old_approved"], e["detail"]["new_approved"], e["detail"]["reason"]) for e in edits] == \
        [(1000, 900, "manager_discount"), (900, 800, "written_off")]
    assert edits[0]["note"] == "sconto concordato"
    assert ev["events"][-1]["kind"] == "validated" and ev["actions"]["emit"] is True
    # avvisati: chi emette (contabilità) e il producer che l'ha inviato
    who = _notified(env, "cost_report_validated")
    assert {env["users"]["accounting"], env["users"]["producer"]} <= who
    assert env["users"]["account_manager"] not in who


def test_return_to_producer_with_comment(env, batch):  # noqa: F811
    from app.models import BillingBatch, BillingBatchStatus, JobCostLine, JCLBillingStatus, LossEntry
    s = env["s"]
    am = as_role(env, "account_manager")
    am.patch(f"{BASE}/{batch['id']}/lines/{batch['line']}", data={"total_approved": "500"})
    assert am.post(f"{BASE}/{batch['id']}/return", data={"note": "  "}).status_code in (400, 422)
    r = am.post(f"{BASE}/{batch['id']}/return", data={"note": "Manca la giornata di conform"})
    assert r.status_code == 200, r.text
    s.expire_all()
    b = s.get(BillingBatch, batch["id"])
    assert b.status == BillingBatchStatus.returned and b.returned_note.startswith("Manca")
    jcl = s.get(JobCostLine, batch["jcl"])
    assert jcl.billing_status == JCLBillingStatus.not_billed and jcl.billing_batch_id is None
    assert s.query(LossEntry).count() == 0
    kinds = [e["kind"] for e in am.get(f"{BASE}/{batch['id']}").json()["events"]]
    assert kinds == ["line_edited", "returned"]
    assert env["users"]["producer"] in _notified(env, "cost_report_returned")
    # non si valida né si rimanda di nuovo
    assert am.post(f"{BASE}/{batch['id']}/approve").status_code == 400


def test_producer_withdraws_own_draft_only(env, batch):  # noqa: F811
    from app.models import BillingBatch
    s = env["s"]
    s.get(BillingBatch, batch["id"]).transmitted_by_user_id = env["users"]["manager"]
    s.commit()
    assert as_role(env, "producer").post(f"{BASE}/{batch['id']}/cancel").status_code == 403
    s.get(BillingBatch, batch["id"]).transmitted_by_user_id = env["users"]["producer"]
    s.commit()
    assert as_role(env, "producer").post(f"{BASE}/{batch['id']}/cancel").status_code == 200


def test_substitute_validates_when_am_absent(env, batch):  # noqa: F811
    from app.models import Tenant, User
    s = env["s"]
    s.get(User, env["users"]["account_manager"]).is_active = False
    s.get(Tenant, 1).general_manager_user_id = env["users"]["manager"]
    s.commit()
    assert as_role(env, "manager").post(f"{BASE}/{batch['id']}/approve").status_code == 200


def test_invoice_send_follows_process(env):  # noqa: F811
    from app.models import Invoice, InvoiceStatus
    s = env["s"]
    s.get(Invoice, env["invoice"]).status = InvoiceStatus.approved
    s.commit()
    admin = as_role(env, "admin")
    r = admin.put(f"/settings/api/processes/invoice/send",
                  data={"mandatory": "true", "executor_mode": "named",
                        "executor_user_ids": str(env["users"]["admin"]), "notify_executors": "true",
                        "notify_user_ids": "", "notify_email": "false"})
    assert r.status_code == 200, r.text
    url = f"/finance/api/invoices/{env['invoice']}/status"
    assert as_role(env, "accounting").put(url, data={"status": "sent"}).status_code == 403
    assert admin.put(url, data={"status": "sent"}).status_code == 200


def test_finance_page_renders(env):  # noqa: F811
    r = as_role(env, "admin").get("/finance/", follow_redirects=True)
    assert r.status_code == 200 and "function returnBatch" in r.text and "renderBatchHistory" in r.text
