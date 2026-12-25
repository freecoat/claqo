"""Impostazioni → Processi (α.172.382, fase 3p).

Decisione di Matteo del 20/12: passaggi proposti da Claqo, per ognuno lo
studio sceglie se è obbligatorio, chi lo esegue (chi ha il permesso, solo
alcune persone, l'account manager del progetto) e chi è avvisato.
"""
from datetime import date

import pytest

from tests.test_role_access_matrix import as_role, env  # noqa: F401  (fixture)

API = "/settings/api/processes"


def _put(c, process, step, **kw):
    data = {"mandatory": "true", "executor_mode": "permission", "executor_user_ids": "",
            "notify_executors": "true", "notify_user_ids": "", "notify_email": "true"}
    data.update({k: str(v) for k, v in kw.items()})
    return c.put(f"{API}/{process}/{step}", data=data)


def test_list_and_defaults(env):  # noqa: F811
    d = as_role(env, "admin").get(API).json()
    assert d["can_edit"] is True
    keys = {(p["key"], s["key"]) for p in d["processes"] for s in p["steps"]}
    assert {("quote", "approve"), ("cost_report", "submit"), ("cost_report", "validate"),
            ("invoice", "emit"), ("invoice", "send"), ("invoice", "payment")} <= keys
    assert ("invoice", "approve_batch") not in keys   # α.172.384: validazione = approvazione
    emit = next(s for p in d["processes"] for s in p["steps"] if s["key"] == "emit")
    assert (emit["executor_mode"], emit["mandatory"], emit["notify_email"]) == ("permission", True, True)
    assert env["users"]["accounting"] in emit["eligible_user_ids"]


def test_only_role_managers_edit(env):  # noqa: F811
    # chi vede le impostazioni legge i processi, ma non li modifica
    v = as_role(env, "viewer")
    assert v.get(API).json()["can_edit"] is False
    assert _put(v, "invoice", "emit").status_code == 403
    mgr = as_role(env, "manager")
    assert mgr.get(API).json()["can_edit"] is False
    assert _put(mgr, "invoice", "emit").status_code == 403


def test_named_people_must_hold_the_permission(env):  # noqa: F811
    admin = as_role(env, "admin")
    r = _put(admin, "invoice", "emit", executor_mode="named",
             executor_user_ids=str(env["users"]["producer"]))
    assert r.status_code == 400 and "permesso" in r.json()["detail"].lower()
    assert _put(admin, "invoice", "emit", executor_mode="named").status_code == 400


def test_named_executor_restricts_emission(env):  # noqa: F811
    from app.services import processes as proc
    admin = as_role(env, "admin")
    r = _put(admin, "invoice", "emit", executor_mode="named",
             executor_user_ids=str(env["users"]["accounting"]))
    assert r.status_code == 200, r.text
    s = env["s"]
    from app.models import User
    s.expire_all()
    mgr, acc = s.get(User, env["users"]["manager"]), s.get(User, env["users"]["accounting"])
    assert proc.can_execute(s, acc, "invoice", "emit")
    assert not proc.can_execute(s, mgr, "invoice", "emit")
    # il manager ha il permesso ma il passaggio è assegnato alla contabilità
    c = as_role(env, "manager")
    r = c.post(f"/finance/api/billing/compose-invoice",
               data={"project_id": env["project"], "issue_date": "2026-12-20"})
    assert r.status_code == 403 and "Processi" in r.json()["detail"]


def test_project_account_manager_mode(env):  # noqa: F811
    from app.models import Project, User
    from app.services import processes as proc
    s = env["s"]
    admin = as_role(env, "admin")
    assert _put(admin, "quote", "approve", executor_mode="project_am").status_code == 200
    s.expire_all()
    am, mgr = s.get(User, env["users"]["account_manager"]), s.get(User, env["users"]["manager"])
    prj = s.get(Project, env["project"])
    # senza account manager sul progetto: chi ha il permesso
    assert proc.can_execute(s, mgr, "quote", "approve", prj)
    # l'admin assegna l'account manager dalla scheda progetto
    r = admin.put(f"/projects/api/{env['project']}", data={"account_manager_user_id": str(am.id)})
    assert r.status_code == 200, r.text
    s.expire_all()
    prj = s.get(Project, env["project"])
    assert prj.account_manager_user_id == am.id
    assert proc.can_execute(s, am, "quote", "approve", prj)
    assert not proc.can_execute(s, mgr, "quote", "approve", prj)
    ids, email = proc.recipients(s, "quote", "approve", prj)
    assert ids == [am.id] and email is True


def test_account_manager_field_guards(env):  # noqa: F811
    prod = as_role(env, "producer")
    r = prod.put(f"/projects/api/{env['project']}",
                 data={"account_manager_user_id": str(env["users"]["account_manager"])})
    assert r.status_code == 403
    admin = as_role(env, "admin")
    # il viewer non approva preventivi né valida cost report: non può essere AM
    r = admin.put(f"/projects/api/{env['project']}",
                  data={"account_manager_user_id": str(env["users"]["viewer"])})
    assert r.status_code == 400
    cands = admin.get(f"/projects/api/{env['project']}").json()["account_manager_candidates"]
    assert env["users"]["account_manager"] in {c["id"] for c in cands}


def test_optional_batch_approval_lets_draft_be_emitted(env, monkeypatch):  # noqa: F811
    import app.services.italian_tax as it
    from app.models import (BillingBatch, BillingBatchLine, BillingBatchStatus, Invoice,
                            InvoiceStatus, Job, JobCostLine, JCLBillingStatus, Quote,
                            QuoteLine, QuoteStatus)
    monkeypatch.setattr(it, "invoice_sdi_compliance_check", lambda **kw: [])
    s = env["s"]
    job = Job(tenant_id=1, code="J-P", title="J", project_id=env["project"], client_id=env["client"])
    s.add(job); s.flush()
    # dentro il preventivo: gli extra vanno comunque approvati (α.172.407)
    q = Quote(tenant_id=1, number="Q-P", title="Q", project_id=env["project"], client_id=env["client"],
              status=QuoteStatus.approved, issue_date=date(2026, 12, 1))
    s.add(q); s.flush()
    ql = QuoteLine(quote_id=q.id, description="Color", quantity=1, unit="day", unit_price=100, total=100)
    s.add(ql); s.flush()
    jcl = JobCostLine(tenant_id=1, job_id=job.id, quote_line_id=ql.id, description="Color", unit="day", unit_price=100,
                      total_quoted=100, total_accrued=100, is_billable=True,
                      billing_status=JCLBillingStatus.in_batch)
    s.add(jcl); s.flush()
    b = BillingBatch(tenant_id=1, project_id=env["project"], code="BB-1",
                     period_start=date(2026, 12, 1), period_end=date(2026, 12, 31),
                     status=BillingBatchStatus.draft, total_proposed=100, total_approved=100)
    s.add(b); s.flush()
    s.add(BillingBatchLine(batch_id=b.id, job_cost_line_id=jcl.id, description="Color",
                           quantity=1, unit="day", unit_price=100, total_proposed=100,
                           total_approved=100))
    s.commit()
    acc = as_role(env, "accounting")
    url = f"/finance/api/billing/{b.id}/invoice"
    assert acc.post(url, data={"issue_date": "2026-12-20"}).status_code == 400   # va approvato
    assert _put(as_role(env, "admin"), "cost_report", "validate", mandatory="false").status_code == 200
    r = acc.post(url, data={"issue_date": "2026-12-20"})
    assert r.status_code == 200, r.text
    assert s.get(Invoice, r.json()["invoice_id"]).status == InvoiceStatus.approved


def test_pages_render(env):  # noqa: F811
    admin = as_role(env, "admin")
    r = admin.get("/settings/", follow_redirects=True)
    assert r.status_code == 200 and "pane-processes" in r.text
    r = admin.get(f"/projects/{env['project']}", follow_redirects=True)
    assert r.status_code == 200 and 'id="e-am"' in r.text
    r = admin.get("/admin/users", follow_redirects=True)
    assert r.status_code == 200 and "revoked_set" in r.text


def test_account_manager_cannot_assign_himself(env):  # noqa: F811
    am = as_role(env, "account_manager")   # approva i preventivi, ma non gestisce i permessi
    r = am.put(f"/projects/api/{env['project']}",
               data={"account_manager_user_id": str(env["users"]["account_manager"])})
    assert r.status_code == 403


def test_manual_invoice_emission_follows_process(env):  # noqa: F811
    from app.models import Invoice, InvoiceStatus
    s = env["s"]
    inv = Invoice(tenant_id=1, number="M-9", client_id=env["client"], status=InvoiceStatus.draft,
                  issue_date=date(2026, 12, 20), subtotal=100, total=122)
    s.add(inv); s.commit()
    admin = as_role(env, "admin")
    assert _put(admin, "invoice", "emit", executor_mode="named",
                executor_user_ids=str(env["users"]["accounting"])).status_code == 200
    r = as_role(env, "manager").put(f"/finance/api/invoices/{inv.id}/status", data={"status": "approved"})
    assert r.status_code == 403
    r = as_role(env, "accounting").put(f"/finance/api/invoices/{inv.id}/status", data={"status": "approved"})
    assert r.status_code == 200, r.text
