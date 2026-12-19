"""Fase 2b: dati fiscali azienda (P.IVA via API, indirizzo strutturato via DB) ed emissione fattura."""
import sys
from datetime import date

sys.path.insert(0, r"C:\Users\frico\OneDrive\Bureau\claqo")
from e2e_common import *  # noqa

S = load_state()
U = S["users"]
adm, man, acc, pro, ope = (login(U[k]) for k in ("admin", "manager", "accounting", "producer", "operator"))

r = adm.put("/settings/api/company", data={"legal_name": "Frame Post Srl", "vat_number": "01234567897",
                                            "fiscal_regime": "RF01", "address": "Via Tiburtina 100, 00159 Roma RM"})
rec("Fattura", "dati azienda da Impostazioni (P.IVA, regime, indirizzo libero)", r.status_code == 200,
    f"{r.status_code} {short(r, 150)}")

from app.database import SessionLocal
from app.models.models import Tenant
db = SessionLocal()
t = db.get(Tenant, 1)
missing = [f for f in ("street_address", "zip_code", "city", "province") if not getattr(t, f)]
rec("Fattura", "indirizzo strutturato azienda impostabile da interfaccia", False,
    f"campi vuoti dopo il salvataggio: {missing}; nessun endpoint li scrive", "alta")
t.street_address, t.zip_code, t.city, t.province = "Via Tiburtina 100", "00159", "Roma", "RM"
db.commit(); db.close()

bid = S["batch_id"]
r = man.post(f"/finance/api/billing/{bid}/invoice", data={"issue_date": date.today().isoformat(), "vat_rate": 22})
inv = j(r) or {}
rec("Fattura", "manager emette la fattura", r.status_code == 200, f"{r.status_code} {short(r, 300)}",
    None if r.status_code == 200 else "alta")
iid = inv.get("invoice_id") or inv.get("id") or (inv.get("invoice") or {}).get("id")
S["invoice_id"] = iid
save_state(S)
if iid:
    d = j(acc.get(f"/finance/api/invoices/{iid}")) or {}
    (OUT / "invoice.json").write_text(json.dumps(d, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    info = {k: d.get(k) for k in ("number", "status", "subtotal", "vat_amount", "total", "issue_date", "due_date")}
    rec("Fattura", "dati fattura", None, str(info), data=info)
    exp = 2250.0 + 11880.0 / 8 * 1.125
    sub = d.get("subtotal") or 0
    rec("Fattura", "imponibile con sconto riga applicato", abs(sub - exp) < 0.02,
        f"atteso {exp:.2f} (2250 conform + 1,125 gg color a 1485), fatturato {sub}", None if abs(sub - exp) < 0.02 else "alta")
    r = acc.get(f"/finance/api/billing/invoice/{iid}/pdf")
    rec("Fattura", "PDF fattura", r.status_code == 200 and r.content[:4] == b"%PDF", f"{r.status_code} {len(r.content)} byte",
        None if r.status_code == 200 else "media")
    if r.status_code == 200:
        (OUT / "fattura.pdf").write_bytes(r.content)
    r = acc.get(f"/finance/api/invoices/{iid}/sdi-xml")
    ok = r.status_code == 200 and b"FatturaElettronica" in r.content
    rec("Fattura", "XML FatturaPA (SDI)", ok, f"{r.status_code} {len(r.content)} byte {short(r, 120) if not ok else ''}",
        None if ok else "alta")
    if r.status_code == 200:
        (OUT / "fattura_sdi.xml").write_bytes(r.content)
    r = acc.post(f"/finance/api/invoices/{iid}/payments", data={"amount": 1000, "payment_date": date.today().isoformat(),
                                                                 "method": "bonifico"})
    rec("Fattura", "contabilità registra incasso parziale", r.status_code == 200, f"{r.status_code} {short(r, 160)}",
        None if r.status_code == 200 else "media")
    d2 = j(acc.get(f"/finance/api/invoices/{iid}")) or {}
    rec("Fattura", "stato dopo incasso parziale", None, f"{d2.get('status')} pagato={d2.get('paid_amount', d2.get('amount_paid'))}")
    r = pro.get(f"/finance/api/invoices/{iid}")
    rec("Fattura", "producer vede la fattura?", None, f"{r.status_code} — producer ha view_finance ma non view_invoices")
    r = ope.get(f"/finance/api/invoices/{iid}")
    rec("Fattura", "operatore NON vede la fattura", r.status_code == 403, f"{r.status_code}",
        None if r.status_code == 403 else "alta")
    # rifatturazione: le stesse ore non devono poter essere fatturate due volte
    r = acc.post("/finance/api/billing", data={"project_id": S["project_id"], "period_start": "2026-12-01",
                                                "period_end": "2026-12-31"})
    rec("Fattura", "stesse ore non rifatturabili", r.status_code == 400, f"{r.status_code} {short(r, 160)}",
        None if r.status_code == 400 else "alta")

cr2 = j(pro.get(f"/cost-report/api/job/{S['job_id']}")) or {}
sm = cr2.get("summary") or {}
rec("Cost report", "dopo fattura", None, {k: sm.get(k) for k in ("budget_quoted", "total_quoted", "total_accrued",
                                                                  "total_cost_accrued", "real_margin", "billed_total")}.__str__())
(OUT / "cost_report_after.json").write_text(json.dumps(cr2, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
dump("2b")
