"""Fase 1: utenti con ruoli diversi, cliente, progetto, preventivo."""
import sys
from datetime import date

sys.path.insert(0, r"C:\Users\frico\OneDrive\Bureau\claqo")
from e2e_common import *  # noqa

TAG = time.strftime("%H%M%S")
S = load_state()
S["tag"] = TAG

# ── 0. admin di test creato direttamente (non conosciamo la password dell'admin vero)
from app.database import SessionLocal
from app.models.models import User, Role, UserRole
from app.services.auth import hash_password

db = SessionLocal()
ADMIN = "e2e.admin@claqo.test"
u = db.query(User).filter(User.email == ADMIN).first()
role_admin = db.query(Role).filter(Role.code == "admin").first()
if not u:
    u = User(tenant_id=1, email=ADMIN, full_name="E2E Admin", hashed_password=hash_password(PWD),
             role=UserRole.admin, role_id=role_admin.id, is_active=True)
    db.add(u)
else:
    u.hashed_password = hash_password(PWD); u.is_active = True; u.role_id = role_admin.id
for other in db.query(User).filter(User.email.like("e2e.%@claqo.test")).all():
    other.hashed_password = hash_password(PWD)   # riuso utenti dei giri precedenti
db.commit()
roles = {r.code: r.id for r in db.query(Role).all()}
db.close()
S["roles"] = roles

adm = login(ADMIN)
rec("Utenti", "login admin di test", True)

# ── 1. utenti per ruolo via API admin
S["users"] = {"admin": ADMIN}
for code in ["manager", "producer", "accounting", "operator", "viewer"]:
    email = f"e2e.{code}@claqo.test"
    r = adm.post("/admin/api/users", data={"email": email, "full_name": f"E2E {code.title()}",
                                          "role_id": roles[code], "password": PWD})
    if r.status_code == 400 and "già registrata" in r.text:
        rec("Utenti", f"crea {code}", None, "già esistente, riuso")
    else:
        rec("Utenti", f"crea {code}", r.status_code == 200, f"{r.status_code} {short(r, 150)}",
            None if r.status_code == 200 else "alta")
    S["users"][code] = email

for code, email in S["users"].items():
    try:
        c = login(email)
        me = j(c.get("/auth/api/session/status"))
        rec("Utenti", f"login {code}", True, str(me)[:120])
    except Exception as e:
        rec("Utenti", f"login {code}", False, str(e), "alta")

# legacy endpoint di creazione utenti: crea senza role_id e senza controllo "grantable"
r = adm.post("/auth/api/users", data={"email": f"e2e.legacy{TAG}@claqo.test", "full_name": "Legacy",
                                      "password": PWD, "role": "admin"})
rec("Utenti", "endpoint legacy /auth/api/users ancora attivo", None,
    f"{r.status_code} {short(r, 150)} — doppione di /admin/api/users senza controllo dei permessi concedibili")
S["legacy_user"] = (j(r) or {}).get("id")

# ── 2. cliente
def piva(base10):
    """P.IVA italiana con cifra di controllo corretta."""
    s = 0
    for i, ch in enumerate(base10):
        n = int(ch)
        if i % 2 == 1:
            n *= 2
            n = n - 9 if n > 9 else n
        s += n
    return base10 + str((10 - s % 10) % 10)

vat = piva("0" + TAG + "123")[:11]
r = adm.post("/clients/api", data={"name": "P.IVA sbagliata Srl", "vat_number": "12345678901"})
rec("Cliente", "P.IVA non valida rifiutata", r.status_code == 422, f"{r.status_code}")
WORD = "".join("BCDFGLMNPR"[int(ch)] + "aeiou"[int(ch) % 5] for ch in TAG).title()
S["client_name"] = f"{WORD} Pictures Srl"
cli = {"name": S["client_name"], "legal_form": "Srl", "vat_number": vat,
       "sdi_code": "M5UXCR1", "pec": "e2e@pec.it", "address": "Via Roma 1", "zip_code": "00100",
       "city": "Roma", "province": "RM", "country": "IT", "contact_email": "prod@e2e.test"}
r = adm.post("/clients/api", data=cli)
ok = r.status_code == 200 and j(r) and j(r).get("id")
rec("Cliente", "crea cliente con dati fiscali", bool(ok), f"{r.status_code} {short(r, 160)}", None if ok else "alta")
S["client_id"] = j(r).get("id") if ok else None
r = adm.post("/clients/api", data={**cli, "vat_number": None, "name": cli["name"]})
rec("Cliente", "duplicato bloccato (stesso nome)", r.status_code == 409, f"{r.status_code} {short(r, 120)}",
    None if r.status_code == 409 else "media")

# ── 3. progetto
r = adm.post("/projects/api", data={"code": f"E2E{TAG}", "title": f"Film E2E {TAG}",
                                     "client_id": S["client_id"], "project_type": "film",
                                     "length_minutes": 100, "fps": "24",
                                     "delivery_deadline": "2027-03-31"})
ok = r.status_code == 200 and (j(r) or {}).get("id")
rec("Progetto", "crea progetto", bool(ok), f"{r.status_code} {short(r, 160)}", None if ok else "alta")
S["project_id"] = (j(r) or {}).get("id")
S["project_code"] = f"E2E{TAG}"

# ── 4. preventivo
r = adm.post("/quotes/api", data={"project_id": S["project_id"], "title": "Post produzione completa",
                                   "issue_date": date.today().isoformat(), "vat_rate": 22,
                                   "package_discount": 0})
ok = r.status_code == 200 and (j(r) or {}).get("id")
rec("Preventivo", "crea preventivo (numero automatico)", bool(ok), f"{r.status_code} {short(r, 200)}",
    None if ok else "alta")
qid = (j(r) or {}).get("id")
S["quote_id"] = qid

lines = [
    # (price_item_id, descrizione, qty, unit, unit_price, sconto%)
    (3, "Online conform", 5, "day", 1000.0, 0),
    (4, "Color grading SDR", 8, "day", 1650.0, 0.10),
    (6, "Versioning / textless", 3, "version", 400.0, 0),
    (18, "Checksum generation", 1, "allow", 150.0, 0),
    (None, "Supervisione tecnica (riga libera)", 2, "day", 500.0, 0),
]
exp_net = 0.0
for i, (pid, desc, qty, unit, price, disc) in enumerate(lines, 1):
    data = {"description": desc, "section": "A", "position": f"A.{i}", "quantity": qty, "unit": unit,
            "unit_price": price, "line_discount_pct": disc}
    if pid:
        data.update({"price_item_id": pid, "from_listino": 1})
    r = adm.post(f"/quotes/api/{qid}/lines", data=data)
    exp_net += qty * price * (1 - disc)
    rec("Preventivo", f"riga {i}: {desc}", r.status_code == 200, f"{r.status_code} {short(r, 120)}",
        None if r.status_code == 200 else "alta")

# sconto riga fuori scala (10 invece di 0.10): deve essere rifiutato
r = adm.post(f"/quotes/api/{qid}/lines", data={"description": "Sconto 10 (sbagliato)", "quantity": 1,
             "unit": "day", "unit_price": 100, "line_discount_pct": 10})
neg = (j(r) or {}).get("total")
rec("Preventivo", "sconto riga >100% rifiutato", r.status_code in (400, 422),
    f"{r.status_code} totale riga={neg}: il campo è una frazione (0.10) ma si chiama 'pct' e non ha controlli",
    None if r.status_code in (400, 422) else "media")
if r.status_code == 200:
    adm.delete(f"/quotes/api/{qid}/lines/{j(r)['id']}")
q = j(adm.get(f"/quotes/api/{qid}")) or {}
S["quote_number"] = q.get("number")
tot_keys = {k: q.get(k) for k in ("subtotal", "net_total", "total_net", "imponibile", "vat_amount",
                                   "total", "grand_total", "total_with_vat") if k in q}
rec("Preventivo", "totali letti", None, f"numero={q.get('number')} {tot_keys}", data=tot_keys)
S["quote_expected_net"] = round(exp_net, 2)
cands = [v for k, v in tot_keys.items() if k in ("subtotal", "net_total", "total_net", "imponibile")]
okm = any(isinstance(v, (int, float)) and abs(v - exp_net) < 0.01 for v in cands)
rec("Preventivo", "imponibile = somma righe scontate", okm,
    f"atteso {exp_net:.2f}, letto {cands}", None if okm else "alta")
vat_vals = [v for k, v in tot_keys.items() if k == "vat_amount"]
if vat_vals:
    okv = abs(vat_vals[0] - round(exp_net * 0.22, 2)) < 0.011
    rec("Preventivo", "IVA 22% corretta", okv, f"atteso {exp_net*0.22:.2f}, letto {vat_vals[0]}",
        None if okv else "alta")

for fmt, path in (("PDF", f"/quotes/api/{qid}/pdf"), ("XLSX", f"/quotes/api/{qid}/export.xlsx"),
                  ("CSV", f"/quotes/api/{qid}/export.csv")):
    r = adm.get(path)
    ok = r.status_code == 200 and len(r.content) > 500
    rec("Preventivo", f"export {fmt}", ok, f"{r.status_code} {r.headers.get('content-type')} {len(r.content)} byte",
        None if ok else "media")
    if fmt == "PDF" and ok:
        (OUT / "preventivo.pdf").write_bytes(r.content)

r = adm.put(f"/quotes/api/{qid}/status", data={"status": "sent"})
rec("Preventivo", "stato → inviato", r.status_code == 200, f"{r.status_code} {short(r, 120)}")
save_state(S)
dump("1")
