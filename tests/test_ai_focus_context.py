"""Il copilot vede quello che l'utente ha aperto (α.172.390).

Prima il preventivo aperto nell'editor dalla lista non arrivava al copilot
(la pagina lo teneva in una variabile `let`, invisibile da window) e
fatture, lotti, clienti aperti in una finestra di dettaglio non arrivavano
mai. Ora la pagina dichiara l'oggetto (mfSetAIContext) e il server ne mette
il dettaglio nel contesto, rispettando visibilità dei progetti e permessi.
"""
from datetime import date
from pathlib import Path

from tests.test_role_access_matrix import env  # noqa: F401  (fixture)

ROOT = Path(__file__).resolve().parents[1]


def _ctx(env, role, focus):
    from app.models import User
    from app.services.ai_context import build_page_context
    s = env["s"]
    return build_page_context(s, page="/finance/", user=s.get(User, env["users"][role]), focus=focus)


def _setup(env):
    from app.models import (BillingBatch, BillingBatchLine, BillingBatchStatus, Invoice, InvoiceLine,
                            InvoiceStatus, Project, Quote, QuoteLine)
    s = env["s"]
    pr = s.get(Project, env["project"])
    pr.account_manager_user_id = env["users"]["account_manager"]
    q = Quote(tenant_id=1, number="Q-2026-777", title="Finishing serie", project_id=pr.id,
              client_id=env["client"], issue_date=date(2026, 12, 1), vat_rate=22)
    s.add(q); s.flush()
    s.add(QuoteLine(quote_id=q.id, section="A", position="A.1", description="Color grading HDR",
                    quantity=4, unit="day", unit_price=1500, total=6000))
    inv = Invoice(tenant_id=1, number="2026-00042", client_id=env["client"], project_id=pr.id,
                  issue_date=date(2026, 12, 2), status=InvoiceStatus.approved, subtotal=6000, total=7320)
    s.add(inv); s.flush()
    s.add(InvoiceLine(invoice_id=inv.id, description="Color grading HDR", quantity=4, unit_price=1500,
                      total=6000, vat_rate=22))
    b = BillingBatch(tenant_id=1, project_id=pr.id, code="BB-2026-090", period_start=date(2026, 11, 1),
                     period_end=date(2026, 11, 30), status=BillingBatchStatus.draft,
                     total_proposed=6000, total_approved=5500, total_lost=500)
    s.add(b); s.flush()
    s.add(BillingBatchLine(batch_id=b.id, description="Conform", quantity=4, unit="day", unit_price=1500,
                           total_proposed=6000, total_approved=5500))
    s.commit()
    return {"quote": q.id, "invoice": inv.id, "batch": b.id}


def test_open_quote_lines_reach_copilot(env):  # noqa: F811
    ids = _setup(env)
    out = _ctx(env, "admin", {"type": "quote", "id": ids["quote"], "label": "preventivo Q-2026-777"})
    assert "OGGETTO APERTO" in out and "Q-2026-777" in out
    assert "Color grading HDR" in out          # le righe, non solo il titolo


def test_invoice_and_batch_details(env):  # noqa: F811
    ids = _setup(env)
    inv = _ctx(env, "accounting", {"type": "invoice", "id": ids["invoice"], "label": "fattura 2026-00042"})
    assert "FATTURA 2026-00042" in inv and "Color grading HDR" in inv
    bb = _ctx(env, "account_manager", {"type": "billing_batch", "id": ids["batch"], "label": "lotto"})
    assert "BB-2026-090" in bb and "Conform" in bb


def test_client_focus(env):  # noqa: F811
    _setup(env)
    out = _ctx(env, "admin", {"type": "client", "id": env["client"], "label": "cliente Uno"})
    assert "CLIENTE: Cliente Uno" in out and "P1" in out


def test_focus_hidden_without_access(env):  # noqa: F811
    """Un operatore senza accesso al progetto non riceve il lotto né la fattura."""
    ids = _setup(env)
    out = _ctx(env, "operator", {"type": "billing_batch", "id": ids["batch"], "label": "lotto"})
    assert "BB-2026-090" not in out and "non visibile" in out
    out = _ctx(env, "operator", {"type": "quote", "id": ids["quote"], "label": "preventivo"})
    assert "Color grading HDR" not in out


def test_other_tenant_not_loaded(env):  # noqa: F811
    from app.models import Client, Tenant
    s = env["s"]
    s.add(Tenant(id=2, name="Altro", slug="t2", is_active=True)); s.flush()
    c = Client(tenant_id=2, name="Segreto Spa"); s.add(c); s.commit()
    out = _ctx(env, "admin", {"type": "client", "id": c.id, "label": "x"})
    assert "Segreto" not in out


def test_pages_declare_what_is_open():
    """Le aperture di dettaglio dichiarano l'oggetto al copilot."""
    calls = {
        "app/templates/pages/quotes.html": "mfSetAIContext('quote'",
        "app/templates/pages/clients.html": "mfSetAIContext('client'",
        "app/templates/pages/finance.html": "mfSetAIContext('invoice'",
        "app/templates/pages/job_detail.html": "mfSetAIContext('job_cost_line'",
        "app/static/js/planning_page.js": "mfSetAIContext('job'",
    }
    for rel, needle in calls.items():
        assert needle in (ROOT / rel).read_text(encoding="utf-8"), rel
    cp = (ROOT / "app/static/js/copilot.js").read_text(encoding="utf-8")
    assert "mfAIContext" in cp and "entity_type: ctx.entity_type" in cp
    assert "if (w.currentQuoteId)" not in cp


def test_focus_requires_read_permission(env):  # noqa: F811
    """α.172.391 — tipo e id arrivano dal browser: senza il permesso di lettura
    del tipo il copilot non riceve dati (deny di default), per ogni ruolo."""
    from app.services.ai_context import _FOCUS_PERMS
    from app.services.rbac import PRESET_PERMISSIONS
    ids = _setup(env)
    cases = {"client": (env["client"], "Cliente Uno"), "invoice": (ids["invoice"], "2026-00042"),
             "billing_batch": (ids["batch"], "BB-2026-090"), "quote": (ids["quote"], "Color grading HDR")}
    checked = 0
    for role, perms in PRESET_PERMISSIONS.items():
        if role not in env["users"]:
            continue
        for ftype, (fid, secret) in cases.items():
            if any(p in perms for p in _FOCUS_PERMS[ftype]):
                continue
            out = _ctx(env, role, {"type": ftype, "id": fid, "label": "x"})
            assert secret not in out, (role, ftype)
            checked += 1
    assert checked > 0


def test_unknown_type_and_anonymous_get_no_data(env):  # noqa: F811
    from app.models import User
    from app.services.ai_context import build_page_context
    ids = _setup(env)
    s = env["s"]
    out = build_page_context(s, page="/x", user=None,
                             focus={"type": "invoice", "id": ids["invoice"], "label": "x"})
    assert "2026-00042" not in out
    out = build_page_context(s, page="/x", user=s.get(User, env["users"]["admin"]),
                             focus={"type": "users", "id": env["users"]["admin"], "label": "utente"})
    assert "admin@t1.it" not in out
