"""Post Monitor v2 — F2 scheda lavorazione (v3.5.0-alpha.172.327).

Copre: salvataggio/lettura campi, persone (risorsa o nome libero), stato dati,
permessi (campi progetto con edit_projects, note economiche con
view_quotes/view_finance, fatturazione con view_finance), validazione,
isolamento tenant, fatturazione per fase-trigger (prevista dalla lavagna,
fattura proposta, collegata, non riusabile, annullata), dati in lavagna.
"""
import json
from datetime import date

from fastapi.testclient import TestClient

from app.models import Role
from app.models.models import Invoice, Resource, ResourceType, User, UserRole
from app.services.auth import hash_password
from tests.test_post_board import MON, PWD, book, env, login  # noqa: F401


def add_user(env, email, perms, tid=1):
    s = env["s"]
    r = Role(tenant_id=tid, code="r_" + email.split("@")[0], name=email, permissions=perms,
             is_system=True, is_active=True)
    s.add(r); s.flush()
    s.add(User(tenant_id=tid, email=email, full_name=email, hashed_password=hash_password(PWD),
               role=UserRole.staff, role_id=r.id, is_active=True))
    s.commit()


def res(env, name, role="Color", tid=1):
    r = Resource(tenant_id=tid, name=name, type=ResourceType.person_internal, role=role, is_active=True)
    env["s"].add(r); env["s"].commit()
    return r.id


def put(c, pid, data):
    return c.put(f"/post-monitor/api/sheet/{pid}", data=data)


def test_sheet_save_read_and_board(env):
    rid = res(env, "Alessio Zanardi")
    ed = login(env, "ed@t1.it")
    people = {"colorist": [{"resource_id": rid}], "post_spv": [{"name": "Brando Taccini"}],
              "producer_v": [{"name": "M. Lepore"}, {"name": "  "}]}
    r = put(ed, env["prj"], {"work_type": " POST V+A ", "po_number": "PO-77", "agreement_signed_at": "2026-02-01",
                             "post_plan_status": "no", "post_plan_url": "https://docs.google.com/x",
                             "notes": "appunti", "people_json": json.dumps(people)})
    assert r.status_code == 200, r.text
    s = r.json()
    assert s["work_type"] == "POST V+A" and s["po_status"] == "yes" and s["agreement_status"] == "yes"
    assert s["people"]["colorist"] == [{"resource_id": rid, "name": None, "label": "Alessio Zanardi"}]
    assert [x["label"] for x in s["people"]["producer_v"]] == ["M. Lepore"]
    assert set(s["missing"]) == {"project_type", "post_plan"}
    assert "economic_notes" not in s and "billing" not in s
    # dal form arriva sempre lo stato: "?" + numero/data → Sì; "No" esplicito resta
    s2 = put(ed, env["prj"], {"po_status": "unknown", "po_number": "PO-77", "agreement_status": "no",
                              "agreement_signed_at": "2026-02-01"}).json()
    assert s2["po_status"] == "yes" and s2["agreement_status"] == "no"
    put(ed, env["prj"], {"agreement_status": "unknown"})
    # aggiornamento parziale: gli altri campi restano
    assert put(ed, env["prj"], {"paws_status": "yes"}).json()["work_type"] == "POST V+A"
    # lavagna: dati leggeri per scheda e filtri
    book(env, "Conforming", MON, 1)
    col = ed.get("/post-monitor/api/board", params={"start": "2026-03-02", "end": "2026-03-02"}).json()["projects"][0]
    assert col["sheet"]["work_type"] == "POST V+A"
    assert col["sheet"]["people"]["post_spv"] == ["Brando Taccini"]


def test_sheet_permissions(env):
    ed, ro = login(env, "ed@t1.it"), login(env, "ro@t1.it")
    assert put(ro, env["prj"], {"work_type": "X"}).status_code == 403
    assert put(ed, env["prj"], {"director": "Tizio"}).status_code == 403          # serve edit_projects
    assert put(ed, env["prj"], {"economic_notes": "35K"}).status_code == 403      # serve view_quotes/finance
    g = ro.get(f"/post-monitor/api/sheet/{env['prj']}").json()
    assert g["can_edit"] is False and "resources" not in g and "billing" not in g
    add_user(env, "pm@t1.it", ["view_planning", "edit_post_monitor", "edit_projects", "view_quotes"])
    pm = login(env, "pm@t1.it")
    r = put(pm, env["prj"], {"director": "Tizio", "project_type": "feature_film", "economic_notes": "35K"})
    assert r.status_code == 200 and r.json()["director"] == "Tizio" and r.json()["economic_notes"] == "35K"
    assert "billing" not in r.json()                                               # fatture solo view_finance
    assert "economic_notes" not in ro.get(f"/post-monitor/api/sheet/{env['prj']}").json()


def test_sheet_validation_and_tenant(env):
    ed = login(env, "ed@t1.it")
    assert put(ed, env["prj"], {"po_status": "forse"}).status_code == 400
    assert put(ed, env["prj"], {"post_plan_url": "javascript:alert(1)"}).status_code == 400
    assert put(ed, env["prj"], {"people_json": "[1]"}).status_code == 400
    assert put(ed, env["prj"], {"people_json": json.dumps({"boss": [{"name": "x"}]})}).status_code == 400
    other = res(env, "Rivale", tid=2)
    assert put(ed, env["prj"], {"people_json": json.dumps({"colorist": [{"resource_id": other}]})}).status_code == 400
    assert put(ed, 99999, {"work_type": "X"}).status_code == 404
    c = TestClient(env["app"], follow_redirects=False)
    c.headers["X-Tenant-Slug"] = "rivale"
    c.post("/auth/login", data={"email": "a@t2.it", "password": PWD, "next": "/"})
    assert c.get(f"/post-monitor/api/sheet/{env['prj']}").status_code == 404
    assert put(c, env["prj"], {"work_type": "X"}).status_code == 404


def test_billing_triggers(env):
    s = env["s"]
    add_user(env, "fin@t1.it", ["view_planning", "edit_post_monitor", "view_finance"])
    fin = login(env, "fin@t1.it")
    book(env, "Conforming", MON, 3)                                  # CONFORM settimana del 2 marzo
    from app.models.models import Job
    job = s.get(Job, env["job"])
    inv = Invoice(tenant_id=1, number="FT-12", client_id=job.client_id, job_id=job.id,
                  issue_date=date(2026, 3, 10), total=4000)
    s.add(inv); s.commit()
    put(fin, env["prj"], {"agreement_signed_at": "2026-01-20"})
    g = fin.get(f"/post-monitor/api/sheet/{env['prj']}").json()
    rows = {b["phase"]: b for b in g["billing"]}
    assert set(rows) == {"AGREEMENT", "CONFORM", "MIX", "DELIVERIES"}
    assert rows["AGREEMENT"]["expected"] == "2026-01-20" and rows["AGREEMENT"]["status"] == "due"
    assert rows["CONFORM"]["expected"] == "2026-03-02" and rows["CONFORM"]["status"] == "due"
    assert rows["CONFORM"]["suggestion"]["number"] == "FT-12"
    assert rows["MIX"]["status"] == "none" and [i["number"] for i in g["invoices"]] == ["FT-12"]
    url = f"/post-monitor/api/sheet/{env['prj']}/billing"
    out = {b["phase"]: b for b in fin.put(url, data={"phase": "CONFORM", "invoice_id": inv.id}).json()}
    assert out["CONFORM"]["status"] == "invoiced" and out["CONFORM"]["invoiced_on"] == "2026-03-10"
    assert out["AGREEMENT"]["suggestion"] is None                      # fattura già usata
    assert fin.put(url, data={"phase": "MIX", "invoice_id": inv.id}).status_code == 400
    assert fin.put(url, data={"phase": "COLOR", "invoiced_on": "2026-03-01"}).status_code == 400
    out = {b["phase"]: b for b in fin.put(url, data={"phase": "AGREEMENT", "invoiced_on": "2026-01-25",
                                                     "note": "acconto 30%"}).json()}
    assert out["AGREEMENT"]["status"] == "invoiced" and out["AGREEMENT"]["note"] == "acconto 30%"
    out = {b["phase"]: b for b in fin.put(url, data={"phase": "CONFORM"}).json()}
    assert out["CONFORM"]["status"] == "due"
    # senza view_finance niente fatturazione
    assert login(env, "ed@t1.it").put(url, data={"phase": "CONFORM", "invoiced_on": "2026-03-01"}).status_code == 403
