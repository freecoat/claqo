"""Fase 2: approvazione → job, task (booking) e stati, cost report, fatturazione."""
import sys
from datetime import date

sys.path.insert(0, r"C:\Users\frico\OneDrive\Bureau\claqo")
from e2e_common import *  # noqa

S = load_state()
U = S["users"]
adm, man, pro, acc, ope, vie = (login(U[k]) for k in
                                ("admin", "manager", "producer", "accounting", "operator", "viewer"))
qid, pid = S["quote_id"], S["project_id"]

# operatore collegato a una risorsa (Stefano, id 8) per vedere/gestire i propri task
from app.database import SessionLocal
from app.models.models import Resource, User
db = SessionLocal()
op_user = db.query(User).filter(User.email == U["operator"]).first()
for r_ in db.query(Resource).filter(Resource.user_id == op_user.id).all():
    r_.user_id = None
db.get(Resource, 8).user_id = op_user.id
db.commit(); db.close()
S["operator_resource"] = 8

# ── A. approvazione
r = acc.put(f"/quotes/api/{qid}/status", data={"status": "approved"})
rec("Job", "contabilità può approvare un preventivo (crea il job)?", None,
    f"{r.status_code} — accounting ha edit_quotes", data=r.status_code)
if r.status_code == 200:   # rimetto in 'sent' per far approvare al manager
    acc.put(f"/quotes/api/{qid}/status", data={"status": "sent"})
r = man.put(f"/quotes/api/{qid}/status", data={"status": "approved"})
body = j(r) or {}
rec("Job", "manager approva il preventivo", r.status_code == 200, f"{r.status_code} {short(r, 200)}",
    None if r.status_code == 200 else "alta")
q = j(adm.get(f"/quotes/api/{qid}")) or {}
job_id = (body.get("job_created") or {}).get("id") or body.get("job_id") or (body.get("job") or {}).get("id") or q.get("job_id") or (q.get("job") or {}).get("id")
rec("Job", "job creato automaticamente", bool(job_id), f"job_id={job_id}", None if job_id else "alta")
S["job_id"] = job_id
job = j(adm.get(f"/jobs/api/{job_id}")) or {}
cls = job.get("cost_lines") or job.get("lines") or []
rec("Job", "codice job", None, f"{job.get('code')} stato={job.get('status')} chiavi={list(job)[:25]}")
# α.172.377 — righe a giornata → JCL, righe a pezzo → consegne; prezzi effettivi
rec("Job", "righe di costo (JCL) per le lavorazioni", len(cls) >= 1,
    f"{len(cls)} JCL: " + "; ".join(f"{c.get('description')}={c.get('unit_price')}x{c.get('quantity_quoted')}" for c in cls)[:300])
S["jcl"] = {c.get("description"): c.get("id") for c in cls}
sum_q = sum((c.get("total_quoted") or 0) for c in cls)
from app.database import SessionLocal as _SL
from app.models import JobDeliverable as _JD
_db = _SL(); sum_d = sum(d.total_quoted or 0 for d in _db.query(_JD).filter_by(job_id=job_id).all()); _db.close()
rec("Job", "JCL + consegne = imponibile preventivo (sconti inclusi)",
    abs(sum_q + sum_d - S["quote_expected_net"]) < 0.05,
    f"JCL {sum_q:.2f} + consegne {sum_d:.2f} vs preventivo {S['quote_expected_net']:.2f}", "alta")
save_state(S)

# ── B. task / booking
def jcl_id(prefix):
    return next((v for k, v in S["jcl"].items() if k and k.startswith(prefix)), None)

def mk_booking(client, jcl, res, day, h0=9, h1=18, who=""):
    ass = json.dumps([{"resource_id": res, "start_datetime": f"{day}T{h0:02d}:00:00",
                       "end_datetime": f"{day}T{h1:02d}:00:00"}])
    r = client.post("/planning/api/bookings", data={"assignments": ass, "job_id": job_id,
                                                     "job_cost_line_id": jcl, "kind": "project",
                                                     "status": "confirmed", "force_single_type": "true"})
    b = j(r) or {}
    return r, b.get("id") or (b.get("booking") or {}).get("id")

# Date dei booking diverse a ogni esecuzione (una settimana passata per giro),
# altrimenti il secondo giro va in conflitto con le stesse risorse.
import datetime as _dt
_mon = _dt.date(2025, 1, 6) + _dt.timedelta(weeks=int(str(S["tag"])[-4:]) % 90)
D = [str(_mon + _dt.timedelta(days=i)) for i in range(4)]
r, b1 = mk_booking(pro, jcl_id("Online"), 7, D[0])
rec("Task", "producer pianifica conform (Paolo, 14/12)", bool(b1), f"{r.status_code} {short(r, 200)}",
    None if b1 else "alta")
r, b1b = mk_booking(pro, jcl_id("Online"), 7, D[1])
r, b2 = mk_booking(pro, jcl_id("Color"), 8, D[2], who="op")
rec("Task", "producer pianifica color (Stefano = operatore, 16/12)", bool(b2), f"{r.status_code} {short(r, 160)}",
    None if b2 else "alta")
r, _ = mk_booking(ope, jcl_id("Color"), 8, D[3])
rec("Task", "operatore NON può creare booking diretti", r.status_code == 403, f"{r.status_code}",
    None if r.status_code == 403 else "media")
r = ope.get("/planning/api/my-bookings")
rec("Task", "operatore vede i propri task", r.status_code == 200, f"{r.status_code} {short(r, 160)}")
r = ope.patch(f"/planning/api/bookings/{b2}/state", data={"state": "done"})
rec("Task", "operatore chiude il proprio task (done)", r.status_code == 200, f"{r.status_code} {short(r, 160)}",
    None if r.status_code == 200 else "media")
r = ope.patch(f"/planning/api/bookings/{b1}/state", data={"state": "done"})
rec("Task", "operatore NON può chiudere task di altri", r.status_code == 403, f"{r.status_code} {short(r, 120)}",
    None if r.status_code == 403 else "alta")
for b in (b1, b1b):
    r = pro.patch(f"/planning/api/bookings/{b}/state", data={"state": "done"})
    rec("Task", f"producer chiude task {b}", r.status_code == 200, f"{r.status_code} {short(r, 120)}",
        None if r.status_code == 200 else "alta")
r = vie.patch(f"/planning/api/bookings/{b1}/state", data={"state": "tentative"})
rec("Task", "viewer NON può cambiare stato", r.status_code in (401, 403), f"{r.status_code}",
    None if r.status_code in (401, 403) else "alta")
S["bookings"] = [b1, b1b, b2]
save_state(S)

# ── C. cost report
r = adm.post(f"/cost-report/api/job/{job_id}/reconcile-actuals")
rec("Cost report", "ricalcolo consuntivi", r.status_code == 200, f"{r.status_code} {short(r, 160)}")
r = pro.get(f"/cost-report/api/job/{job_id}")
cr = j(r) or {}
rec("Cost report", "report del job (producer)", r.status_code == 200, f"{r.status_code} chiavi={list(cr)[:30]}",
    None if r.status_code == 200 else "alta")
(OUT / "cost_report.json").write_text(json.dumps(cr, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
tot = cr.get("totals") or cr.get("summary") or {}
rec("Cost report", "totali", None, str(tot)[:400], data=tot)
for fmt in ("client-pdf", "client-xlsx", "client-csv"):
    r = pro.get(f"/cost-report/api/job/{job_id}/{fmt}")
    rec("Cost report", f"export {fmt}", r.status_code == 200 and len(r.content) > 300,
        f"{r.status_code} {len(r.content)} byte", None if r.status_code == 200 else "media")
r = ope.get(f"/cost-report/api/job/{job_id}")
rec("Cost report", "operatore NON vede il cost report", r.status_code == 403, f"{r.status_code}",
    None if r.status_code == 403 else "alta")

# ── D. fatturazione
r = acc.get("/finance/api/billing/preview", params={"project_id": pid})
pv = j(r) or {}
rec("Fattura", "anteprima trasmissione (contabilità)", r.status_code == 200, f"{r.status_code} chiavi={list(pv)[:20]}",
    None if r.status_code == 200 else "alta")
(OUT / "billing_preview.json").write_text(json.dumps(pv, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
ps = pv.get("period_start") or "2026-12-01"
pe = pv.get("period_end") or "2026-12-31"
r = acc.post("/finance/api/billing", data={"project_id": pid, "period_start": ps, "period_end": pe})
batch = j(r) or {}
bid = batch.get("id")
rec("Fattura", "lotto di fatturazione creato", bool(bid), f"{r.status_code} {short(r, 250)}", None if bid else "alta")
S["batch_id"] = bid
lines = batch.get("lines") or []
rec("Fattura", "righe nel lotto", None,
    "; ".join(f"{l.get('description')}: {l.get('total_approved', l.get('amount'))}" for l in lines)[:400])
r = acc.post(f"/finance/api/billing/{bid}/approve")
rec("Fattura", "contabilità può approvare il lotto?", None, f"{r.status_code} — ha edit_invoices ma serve ruolo manager")
r = man.post(f"/finance/api/billing/{bid}/approve")
rec("Fattura", "manager approva il lotto", r.status_code == 200, f"{r.status_code} {short(r, 150)}",
    None if r.status_code == 200 else "alta")
r = acc.post(f"/finance/api/billing/{bid}/invoice", data={"issue_date": date.today().isoformat(), "vat_rate": 22})
rec("Fattura", "contabilità può emettere la fattura?", None, f"{r.status_code} {short(r, 150)}")
inv = j(r) if r.status_code == 200 else None
if not inv:
    r = man.post(f"/finance/api/billing/{bid}/invoice", data={"issue_date": date.today().isoformat(), "vat_rate": 22})
    inv = j(r) or {}
    rec("Fattura", "manager emette la fattura", r.status_code == 200, f"{r.status_code} {short(r, 250)}",
        None if r.status_code == 200 else "alta")
iid = inv.get("invoice_id") or inv.get("id") or (inv.get("invoice") or {}).get("id")
S["invoice_id"] = iid
save_state(S)
if iid:
    d = j(acc.get(f"/finance/api/invoices/{iid}")) or {}
    (OUT / "invoice.json").write_text(json.dumps(d, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    rec("Fattura", "dati fattura", None, {k: d.get(k) for k in ("number", "status", "subtotal", "vat_amount",
                                                                  "total", "issue_date")}.__str__())
    r = acc.get(f"/finance/api/billing/invoice/{iid}/pdf")
    rec("Fattura", "PDF fattura", r.status_code == 200 and r.content[:4] == b"%PDF", f"{r.status_code} {len(r.content)} byte",
        None if r.status_code == 200 else "media")
    if r.status_code == 200:
        (OUT / "fattura.pdf").write_bytes(r.content)
    r = acc.get(f"/finance/api/invoices/{iid}/sdi-xml")
    ok = r.status_code == 200 and b"FatturaElettronica" in r.content
    rec("Fattura", "XML FatturaPA (SDI)", ok, f"{r.status_code} {len(r.content)} byte", None if ok else "alta")
    if r.status_code == 200:
        (OUT / "fattura_sdi.xml").write_bytes(r.content)
    r = acc.post(f"/finance/api/invoices/{iid}/payments", data={"amount": 1000, "payment_date": date.today().isoformat(),
                                                                 "method": "bonifico"})
    rec("Fattura", "registra incasso parziale", r.status_code == 200, f"{r.status_code} {short(r, 160)}",
        None if r.status_code == 200 else "media")
    r = pro.get(f"/finance/api/invoices/{iid}")
    rec("Fattura", "producer vede la fattura?", None, f"{r.status_code} — producer ha view_finance ma non view_invoices")
    r = ope.get(f"/finance/api/invoices/{iid}")
    rec("Fattura", "operatore NON vede la fattura", r.status_code == 403, f"{r.status_code}",
        None if r.status_code == 403 else "alta")

# cost report dopo fatturazione
cr2 = j(pro.get(f"/cost-report/api/job/{job_id}")) or {}
rec("Cost report", "totali dopo fattura", None, str(cr2.get("totals") or cr2.get("summary"))[:400])
(OUT / "cost_report_after.json").write_text(json.dumps(cr2, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
save_state(S)
dump("2")
