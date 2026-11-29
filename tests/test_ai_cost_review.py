"""α.172.344 — Commento al report costi: analisi di un job (sforamenti,
righe non pianificate, extra, lavorazioni esterne), ricerca job, progetto,
azienda, registrazione e permesso."""
from datetime import date, timedelta

import pytest

from app.context import reset_tenant_id, set_tenant_id
from app.models import models as m
from app.services import ai_cost_review as cr


@pytest.fixture
def t1():
    tok = set_tenant_id(1)
    yield
    reset_tenant_id(tok)


def _tenant(db, tid):
    if not db.get(m.Tenant, tid):
        db.add(m.Tenant(id=tid, name=f"T{tid}", slug=f"t{tid}", default_currency="EUR")); db.flush()


def _setup(db, tid=1, code="CR1"):
    _tenant(db, tid)
    c = m.Client(tenant_id=tid, name="Wildside"); db.add(c); db.flush()
    p = m.Project(tenant_id=tid, code="P" + code, title="Film " + code, client_id=c.id); db.add(p); db.flush()
    j = m.Job(tenant_id=tid, code=code, title="Post " + code, client_id=c.id, project_id=p.id,
              status=m.JobStatus.active, budget_quoted=10000.0,
              end_date=date.today() - timedelta(days=3))
    db.add(j); db.flush()
    return p, j


def _line(db, j, desc, quoted, accrued, expected, **kw):
    l = m.JobCostLine(tenant_id=j.tenant_id, job_id=j.id, description=desc, unit="day", unit_price=500.0,
                      total_quoted=quoted, total_accrued=accrued, total_expected=expected, **kw)
    db.add(l); db.flush()
    return l


def test_review_job(db, t1):
    p, j = _setup(db)
    _line(db, j, "COLOR GRADING", 5000, 6000, 7000)              # sfora già e sforerà
    _line(db, j, "CONFORM", 3000, 1000, 2000)                    # sotto
    _line(db, j, "MIX 5.1", 2000, 0, 0)                          # quotato, non pianificato
    _line(db, j, "VFX extra cielo", 0, 800, 800, is_extra=True)
    _line(db, j, "Subtitling", 0, 300, 300, external_outsourced=True)
    db.commit()

    out = cr.cost_report_review(db, {"job": "cr1"})
    r = out["job"]
    assert r["code"] == "CR1" and r["numbers"]["quoted"] == 10000.0
    assert r["numbers"]["accrued"] == 8100.0
    assert [x["line"] for x in r["lines_over_forecast"]][0] == "COLOR GRADING"
    assert [x["line"] for x in r["lines_already_over_quote"]] == ["COLOR GRADING"]
    assert [x["line"] for x in r["lines_quoted_not_planned"]] == ["MIX 5.1"]
    assert r["lines_under_forecast"][0]["line"] == "CONFORM"
    assert r["extras"][0]["line"] == "VFX extra cielo"
    assert "VFX extra cielo" not in [x["line"] for x in r["lines_over_forecast"]]
    assert r["outsourced_without_supplier_invoice"] == ["Subtitling"]
    assert any("data di fine" in w for w in r["warnings"])
    assert "how_to_present" in out


def test_review_project_and_lookup(db, t1):
    p, j = _setup(db, code="CR2")
    j2 = m.Job(tenant_id=1, code="CR2B", title="Secondo", client_id=j.client_id, project_id=p.id,
               status=m.JobStatus.active, budget_quoted=0.0)
    db.add(j2); db.flush()
    _line(db, j, "COLOR", 1000, 500, 1000)
    db.commit()
    out = cr.cost_report_review(db, {"project_id": p.id})
    assert {x["code"] for x in out["jobs"]} == {"CR2", "CR2B"}
    assert cr.cost_report_review(db, {"job_id": j.id})["job"]["code"] == "CR2"
    assert cr.cost_report_review(db, {"job": "CR2"})["job"]["code"] == "CR2"   # codice esatto vince
    with pytest.raises(ValueError):
        cr.cost_report_review(db, {})


def test_other_tenant_hidden(db, t1):
    _, j = _setup(db, tid=2, code="SEGRETO")
    db.commit()
    with pytest.raises(ValueError):
        cr.cost_report_review(db, {"job_id": j.id})
    with pytest.raises(ValueError):
        cr.cost_report_review(db, {"job": "SEGRETO"})


def test_registered():
    import app.services.ai_assistant as aa
    from app.services import ai_permissions as ap
    from app.services.ai_tools import to_anthropic_tools
    assert "cost_report_review" in aa._ACTION_HANDLERS
    assert "cost_report_review" in {t["name"] for t in to_anthropic_tools()}
    assert ap.required("cost_report_review") == ("view_finance",)
