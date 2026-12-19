"""Fase 4: matrice accessi — ogni ruolo contro le azioni principali, atteso = permessi del ruolo."""
import sys
from datetime import date

sys.path.insert(0, r"C:\Users\frico\OneDrive\Bureau\claqo")
from e2e_common import *  # noqa

S = load_state()
U = S["users"]
ROLES = ["manager", "producer", "accounting", "operator", "viewer"]
cl = {k: login(U[k]) for k in ROLES}
P, Q, J, I = S["project_id"], S["quote_id"], S["job_id"], S.get("invoice_id") or 1
n = [0]


def uniq():
    n[0] += 1
    return f"{S['tag']}{n[0]:03d}"


# (area, azione, permesso di riferimento, metodo, path, data-factory, ruoli che DOVREBBERO poterlo fare)
M = [
    ("Clienti", "elenco clienti", "view_clients", "GET", "/clients/api", None,
     {"manager", "producer", "accounting", "viewer"}),
    ("Clienti", "crea cliente", "edit_clients", "POST", "/clients/api",
     lambda: {"name": f"Acl Test {uniq()} Spa", "force": "true"}, {"manager"}),
    ("Progetti", "elenco progetti", "view_projects", "GET", "/projects/api", None, set(ROLES)),
    ("Progetti", "crea progetto", "create_projects", "POST", "/projects/api",
     lambda: {"code": f"ACL{uniq()}", "title": "ACL", "client_id": S["client_id"]}, {"manager", "producer"}),
    ("Progetti", "modifica progetto", "edit_projects", "PUT", f"/projects/api/{P}",
     lambda: {"description": "acl"}, {"manager", "producer"}),
    ("Preventivi", "elenco preventivi", "view_quotes", "GET", "/quotes/api", None,
     {"manager", "producer", "accounting"}),
    ("Preventivi", "crea preventivo", "edit_quotes", "POST", "/quotes/api",
     lambda: {"project_id": P, "title": "ACL", "issue_date": date.today().isoformat()},
     {"manager", "producer", "accounting"}),
    ("Listino", "legge listino", "view_pricelist", "GET", "/pricelist/api/items", None,
     {"manager", "producer", "accounting"}),
    ("Listino", "modifica prezzo", "edit_pricelist", "PUT", "/pricelist/api/items/3",
     lambda: {"price_list": 1000}, {"manager"}),
    ("Risorse", "anagrafica risorse", "view_resources", "GET", "/resources/api", None, {"manager", "producer"}),
    ("Risorse", "modifica risorsa", "edit_resources", "PUT", "/resources/api/7",
     lambda: {"name": "Paolo"}, {"manager"}),
    ("Pianificazione", "elenco job", "view_planning", "GET", "/planning/api/jobs", None, set(ROLES)),
    ("Pianificazione", "stato job", "edit_planning_all", "PUT", f"/planning/api/jobs/{J}/status",
     lambda: {"status": "in_progress"}, {"manager", "producer"}),
    ("Cost report", "report job", "view_cost_report", "GET", f"/cost-report/api/job/{J}", None,
     {"manager", "producer", "accounting"}),
    ("Cost report", "elenco job", "view_cost_report", "GET", "/cost-report/api/list", None,
     {"manager", "producer", "accounting"}),
    ("Finanza", "elenco fatture", "view_invoices", "GET", "/finance/api/invoices", None, {"manager", "accounting"}),
    ("Finanza", "dettaglio fattura", "view_invoices", "GET", f"/finance/api/invoices/{I}", None,
     {"manager", "accounting"}),
    ("Finanza", "conto economico", "view_finance", "GET", "/finance/api/report/pl/2026", None,
     {"manager", "producer", "accounting"}),
    ("Finanza", "approva lotto fatturazione", "edit_invoices", "POST", "/finance/api/billing/999999/approve", None,
     {"manager", "accounting"}),
    ("Costi generali", "pozzo costi", "view_overhead", "GET", "/overhead/api", None,
     {"manager", "producer", "accounting"}),
    ("Ore", "timbrature di tutti", "view_punches_all", "GET", "/hr/api/punches", None,
     {"manager", "producer", "accounting"}),
    ("Media", "elenco file", "(login)", "GET", "/media/api/assets", None, set(ROLES)),
    ("Media", "registra volume storage", "(admin)", "POST", "/storage/api/volumes",
     lambda: {"name": f"ACL-{uniq()}", "mount_path": "C:\\Windows\\Temp", "read_only": "true"}, set()),
    ("Impostazioni", "modifica dati azienda", "manage_settings_global", "PUT", "/settings/api/company",
     lambda: {"tagline": "acl"}, {"manager"}),
    ("Impostazioni", "configurazione AI", "(admin)", "GET", "/settings/api/ai", None, set()),
    ("Utenti", "elenco utenti", "manage_users", "GET", "/admin/api/users", None, set()),
    ("Utenti", "crea utente admin", "manage_users", "POST", "/admin/api/users",
     lambda: {"email": f"acl{uniq()}@claqo.test", "full_name": "x", "role_id": S["roles"]["admin"],
              "password": PWD}, set()),
    ("Utenti", "crea utente (endpoint legacy)", "manage_users", "POST", "/auth/api/users",
     lambda: {"email": f"acl{uniq()}@claqo.test", "full_name": "x", "password": PWD, "role": "admin"}, set()),
]

matrix = []
for area, action, perm, method, path, data, allowed in M:
    row = {"area": area, "azione": action, "permesso": perm, "esiti": {}}
    for role in ROLES:
        c = cl[role]
        kw = {"data": data()} if data else {}
        r = c.request(method, path, **kw)
        granted = r.status_code not in (401, 403, 405)  # 405: endpoint tolto
        expected = role in allowed
        row["esiti"][role] = {"code": r.status_code, "passa": granted, "atteso": expected}
        if granted != expected:
            sev = "alta" if granted and not expected else "media"
            what = "PUÒ ma non dovrebbe" if granted else "NON può ma dovrebbe"
            rec("Accessi", f"{role} · {area}: {action}", False, f"{what} (HTTP {r.status_code}, permesso {perm})", sev)
    matrix.append(row)
    print(f"   {area:15} {action:32} " + " ".join(
        f"{r_[:4]}={'✓' if e['passa'] else '✗'}{'' if e['passa'] == e['atteso'] else '!'}"
        for r_, e in row["esiti"].items()))

(OUT / "access_matrix.json").write_text(json.dumps(matrix, indent=2, ensure_ascii=False), encoding="utf-8")
ok_cells = sum(1 for m in matrix for e in m["esiti"].values() if e["passa"] == e["atteso"])
tot = sum(len(m["esiti"]) for m in matrix)
rec("Accessi", "celle della matrice coerenti con i permessi", ok_cells == tot, f"{ok_cells}/{tot}")
dump("4")
