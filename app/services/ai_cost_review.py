"""Commento al report costi (α.172.344).

`cost_report_review` legge il Cost Report di un job (stessa funzione della
pagina, quindi stessi numeri) e lo riduce ai fatti che servono per un
commento da project manager:
- avanzamento e previsione a finire rispetto al quotato;
- margini (sul quotato, reale, al netto delle fatture passive);
- righe che sforano o sforeranno, righe quotate ma non ancora pianificate;
- extra e voci non fatturabili con maturato;
- maturato pronto da trasmettere in fatturazione, incongruenze di fatturazione;
- lavorazioni esterne senza fattura passiva, consegne in ritardo;
- risorse con più ore.
L'assistente scrive il commento; il pulsante "✨ Commento AI" del report
costi lo chiede con un clic. Con un progetto analizza tutti i suoi job.
"""
from __future__ import annotations

from datetime import date
from typing import Optional

from sqlalchemy.orm import Session

from app.context import current_tenant_id
from app.models.models import Job
from app.services.ai_capability_registry import ai_capability
from app.services.ai_insights import _find_project, _r, _run_sync
from app.services.ai_lookup import _rank, _status
from app.services.clock import now_utc

_MAX_LINES = 8
_MAX_JOBS = 10


def _find_jobs(db: Session, data: dict) -> list:
    q = db.query(Job).filter(Job.tenant_id == current_tenant_id())
    if data.get("job_id"):
        j = q.filter(Job.id == int(data["job_id"])).first()
        if not j:
            raise ValueError(f"Job #{data['job_id']} non trovato")
        return [j]
    if data.get("job"):
        found, _ = _rank(q.all(), data["job"], lambda j: f"{j.code} {j.title}")
        if not found:
            raise ValueError(f"Nessun job corrisponde a {data['job']!r} (cercalo con search_jobs)")
        if len(found) > 1:
            exact = [j for j in found if (j.code or "").lower() == str(data["job"]).strip().lower()]
            if len(exact) != 1:
                names = ", ".join(f"#{j.id} {j.code} {j.title}" for j in found[:5])
                raise ValueError(f"Più job corrispondono: {names}. Indica job_id.")
            found = exact
        return [found[0]]
    if data.get("project_id") or data.get("project"):
        proj = _find_project(db, data)
        jobs = q.filter(Job.project_id == proj.id).order_by(Job.id).all()
        if not jobs:
            raise ValueError(f"Il progetto {proj.code} non ha job")
        return jobs
    raise ValueError("Indica job_id, job (codice o titolo) oppure il progetto")


def _pct(a: float, b: float) -> Optional[float]:
    return round(a / b * 100, 1) if b else None


def _line(l: dict) -> dict:
    return {"line": (l.get("description") or "").split("\n")[0][:80],
            "department": l.get("department_name"),
            "quoted": _r(l.get("total_quoted")), "accrued": _r(l.get("total_accrued")),
            "expected": _r(l.get("total_expected")),
            "over_under_forecast": _r(l.get("over_under_forecast"))}


def _review_job(db: Session, job: Job, today: date) -> dict:
    from app.routers.cost_report import job_cost_report
    rep = _run_sync(job_cost_report(job.id, db))
    s = rep.get("summary") or {}
    lines = rep.get("cost_lines") or []
    quoted, accrued, expected = (float(s.get(k) or 0) for k in
                                 ("total_quoted", "total_accrued", "total_expected"))
    tol = max(50.0, quoted * 0.02)

    over = sorted((l for l in lines if float(l.get("over_under_forecast") or 0) > tol
                   and not l.get("is_extra")),
                  key=lambda l: -float(l.get("over_under_forecast") or 0))
    over_now = [l for l in lines if (l.get("total_quoted") or 0) > 0
                and float(l.get("total_accrued") or 0) > float(l.get("total_quoted") or 0) + 0.01]
    not_planned = [l for l in lines if (l.get("total_quoted") or 0) > 0
                   and not (l.get("total_expected") or 0) and not (l.get("total_accrued") or 0)]
    under = sorted((l for l in lines if float(l.get("over_under_forecast") or 0) < -tol
                    and (l.get("total_expected") or 0) > 0),
                   key=lambda l: float(l.get("over_under_forecast") or 0))
    extras = [l for l in lines if l.get("is_extra")]
    not_billable = [l for l in lines if not l.get("is_billable") and (l.get("total_accrued") or 0) > 0]
    outsourced_no_invoice = [l for l in lines if l.get("external_outsourced")
                             and (l.get("total_accrued") or 0) > 0 and not (l.get("total_cost_external") or 0)]
    cost_drift = [l for l in lines if float(l.get("cost_drift") or 0) > tol]
    transmittable = [l for l in lines if l.get("transmittable")]
    pending_ot = sum(float(l.get("pending_overtime_hours") or 0) for l in lines)

    dlv = rep.get("deliverables") or []
    late = [d for d in dlv if d.get("target_delivery_date") and d["target_delivery_date"] < today.isoformat()
            and d.get("status") not in ("delivered", "closed")]
    unconfirmed = [d for d in dlv if d.get("status") in ("delivered", "closed") and not d.get("confirmed_at")]

    res = sorted(rep.get("bookings_by_resource") or [],
                 key=lambda r: -float((r.get("breakdown") or {}).get("total_hours") or 0))
    end = job.end_date
    out = {
        "job_id": job.id, "code": job.code, "title": job.title, "status": _status(job.status),
        "client": (rep.get("job") or {}).get("client"),
        "quote": (rep.get("job") or {}).get("quote_number"),
        "end_date": end.isoformat() if end else None,
        "days_to_end": (end - today).days if end else None,
        "numbers": {
            "job_budget": _r(s.get("budget_quoted")),
            "deliverables_quoted": _r(s.get("deliverables_quoted")),
            "deliverables_accrued": _r(s.get("deliverables_accrued")),
            "quoted": _r(quoted), "accrued": _r(accrued), "forecast_at_completion": _r(expected),
            "progress_pct": _pct(accrued, quoted), "forecast_pct_of_quote": _pct(expected, quoted),
            "over_under_now": _r(s.get("over_under_now")),
            "over_under_forecast": _r(s.get("over_under_forecast")),
            "booked_hours": _r(s.get("bookings_hours")), "bookings_cost": _r(s.get("bookings_hours_cost")),
            "expenses": _r(s.get("total_expenses")),
            "margin_on_quote": _r(s.get("margin")),
            "margin_on_quote_pct": _pct(float(s.get("margin") or 0), quoted),
            "internal_cost_accrued": _r(s.get("total_cost_accrued")),
            "real_margin": _r(s.get("real_margin")),
            "supplier_invoices": _r(s.get("total_supplier_invoices")),
            "real_margin_full": _r(s.get("real_margin_full")),
            "invoiced_net": _r(s.get("invoiced_net")), "paid": _r(s.get("paid")),
            "advance_balance": _r(s.get("advance_balance")),
        },
        "lines_over_forecast": [_line(l) for l in over[:_MAX_LINES]],
        "lines_already_over_quote": [_line(l) for l in over_now[:_MAX_LINES]],
        "lines_under_forecast": [_line(l) for l in under[:_MAX_LINES]],
        "lines_quoted_not_planned": [_line(l) for l in not_planned[:_MAX_LINES]],
        "extras": [{**_line(l), "billable": bool(l.get("is_billable")),
                    "billing_status": l.get("billing_status")} for l in extras[:_MAX_LINES]],
        "not_billable_with_work": [_line(l) for l in not_billable[:_MAX_LINES]],
        "billing": {
            "ready_to_transmit": _r(sum(float(l.get("billable_now") or 0) for l in transmittable)),
            "lines_ready_to_transmit": len(transmittable),
            "admin_invoices_not_linked": bool(s.get("admin_flag")),
            "invoices_without_work": int(s.get("fake_billing_count") or 0),
            "advances_over_quote": bool(s.get("advance_overflow_flag")),
        },
        "pending_overtime_hours": _r(pending_ot),
        "outsourced_without_supplier_invoice": [_line(l)["line"] for l in outsourced_no_invoice[:_MAX_LINES]],
        "supplier_cost_above_estimate": [{"line": _line(l)["line"], "drift": _r(l.get("cost_drift"))}
                                         for l in cost_drift[:_MAX_LINES]],
        "deliverables": {"total": len(dlv), "late": [{"name": d["name"], "due": d["target_delivery_date"],
                                                      "status": d.get("status")} for d in late[:_MAX_LINES]],
                         "delivered_not_confirmed": len(unconfirmed)},
        "top_resources": [{"resource": r.get("resource_name"),
                           "hours": _r((r.get("breakdown") or {}).get("total_hours")),
                           "overtime_hours": _r((r.get("breakdown") or {}).get("overtime_hours")),
                           "cost": _r(r.get("cost_estimated"))} for r in res[:5]],
    }
    warnings = []
    if float(s.get("bookings_hours") or 0) > 0 and not float(s.get("bookings_hours_cost") or 0) \
            and not float(s.get("total_cost_accrued") or 0):
        warnings.append("Le risorse prenotate non hanno un costo orario: i margini non includono il costo "
                        "di personale e sale, quindi sono sovrastimati.")
    if not quoted:
        warnings.append("Il job non ha un quotato: il confronto con il preventivo non è possibile.")
    if end and end < today and expected > accrued + 0.01:
        warnings.append("La data di fine è passata ma c'è ancora lavoro previsto oltre il maturato.")
    if warnings:
        out["warnings"] = warnings
    return out


@ai_capability("cost_report_review", category="readonly")
def cost_report_review(db: Session, data: dict, *, user=None) -> dict:
    """Analisi del Cost Report di un job (o di tutti i job di un progetto)
    per scrivere un commento: avanzamento, previsione a finire, sforamenti,
    extra, fatturazione, rischi."""
    today = now_utc().date()
    jobs = _find_jobs(db, data)
    out: dict = {"date": today.isoformat()}
    if len(jobs) == 1:
        out["job"] = _review_job(db, jobs[0], today)
    else:
        out["jobs"] = [_review_job(db, j, today) for j in jobs[:_MAX_JOBS]]
        if len(jobs) > _MAX_JOBS:
            out["jobs_not_shown"] = len(jobs) - _MAX_JOBS
    out["how_to_present"] = (
        "Commento da project manager, in italiano, breve:\n"
        "1) sintesi in due righe: avanzamento (maturato su quotato), previsione a finire rispetto al "
        "quotato, margine;\n"
        "2) cosa sta sforando o rischia di sforare e dove (righe, risorse con più ore e straordinari, extra);\n"
        "3) cose da fare: extra da far approvare o fatturare, maturato pronto da trasmettere, righe quotate "
        "non ancora pianificate, consegne in ritardo, fatture passive mancanti, incongruenze di fatturazione.\n"
        "quoted/accrued/forecast riguardano le lavorazioni; job_budget è il budget del job mostrato nella "
        "pagina (comprende anche le consegne, deliverables_quoted): se differiscono, dillo in una riga.\n"
        "Importi in euro arrotondati, niente tabelle lunghe, ometti le sezioni vuote. Se ci sono avvisi "
        "(es. costi orari mancanti) dillo prima di commentare i margini. Non inventare cause che i dati non mostrano.")
    return out
