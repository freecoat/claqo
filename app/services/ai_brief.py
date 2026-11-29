"""Riepilogo del mattino (α.172.343).

Un solo strumento, `morning_brief`, raccoglie la giornata dell'utente e
dell'azienda. Ogni sezione compare solo se l'utente ha il permesso per
vederla (stessi permessi degli strumenti dedicati), così un tecnico vede il
suo lavoro e i conflitti, l'amministrazione vede anche ferie da approvare e
scaduto. L'assistente lo trasforma in un riepilogo breve; il pulsante
"☀ Riepilogo" della dashboard lo chiede con un clic.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, time, timedelta
from typing import Optional

from sqlalchemy.orm import Session

from app.context import current_tenant_id
from app.models.models import (
    Acquisition, AcquisitionStage, Booking, BookingAssignment, BookingStatus, Job, JobStatus,
    Project, ProjectMilestone, Resource, ResourceUnavailability, UnavailabilityKind,
    UnavailabilityStatus,
)
from app.services.ai_capability_registry import ai_capability
from app.services.clock import now_utc


def _can(user, perm: str) -> bool:
    if user is None:          # fail-closed: senza utente nessuna sezione
        return False
    from app.services.rbac import has_permission
    return has_permission(user, perm)


def _label(b: Booking) -> str:
    cl = getattr(b, "cost_line", None)
    if cl is not None and getattr(cl, "description", None):
        return cl.description.split("\n")[0].strip()
    return ((b.notes or "").split("\n")[0]).strip() or "booking"


def _day_bookings(db: Session, day: date, resource_ids: Optional[list] = None) -> list:
    lo, hi = datetime.combine(day, time.min), datetime.combine(day + timedelta(days=1), time.min)
    q = (db.query(BookingAssignment, Booking, Resource, Job)
         .join(Booking, Booking.id == BookingAssignment.booking_id)
         .join(Resource, Resource.id == BookingAssignment.resource_id)
         .outerjoin(Job, Job.id == Booking.job_id)
         .filter(Booking.tenant_id == current_tenant_id(), Booking.status != BookingStatus.cancelled,
                 BookingAssignment.start_datetime < hi, BookingAssignment.end_datetime > lo))
    if resource_ids is not None:
        q = q.filter(BookingAssignment.resource_id.in_(resource_ids or [0]))
    return q.order_by(BookingAssignment.start_datetime).all()


def _conflicts(rows: list) -> list:
    by_res = defaultdict(list)
    for a, b, r, j in rows:
        by_res[r.id].append((a, b, r, j))
    out = []
    for lst in by_res.values():
        lst.sort(key=lambda x: x[0].start_datetime)
        for (a1, b1, r, j1), (a2, b2, _, j2) in zip(lst, lst[1:]):
            if a2.start_datetime < a1.end_datetime:
                out.append({"resource": r.name,
                            "a": f"{j1.code if j1 else 'interno'} {_label(b1)} {a1.start_datetime:%H:%M}-{a1.end_datetime:%H:%M}",
                            "b": f"{j2.code if j2 else 'interno'} {_label(b2)} {a2.start_datetime:%H:%M}-{a2.end_datetime:%H:%M}"})
    return out


@ai_capability("morning_brief", category="readonly")
def morning_brief(db: Session, data: dict, *, user=None) -> dict:
    """La giornata in un colpo: il mio lavoro, la pianificazione di oggi e
    domani, conflitti, assenze, scadenze, cose da approvare o da sistemare."""
    if user is None:
        raise ValueError("Il riepilogo richiede un utente collegato")
    tid = current_tenant_id()
    today = now_utc().date()
    if data.get("date"):
        today = date.fromisoformat(str(data["date"])[:10])
    nxt = today + timedelta(days=1)
    while nxt.weekday() >= 5:       # domani lavorativo
        nxt += timedelta(days=1)
    out: dict = {"date": today.isoformat(), "weekday": ["lunedì", "martedì", "mercoledì", "giovedì",
                                                          "venerdì", "sabato", "domenica"][today.weekday()],
                 "next_working_day": nxt.isoformat()}
    hidden = []

    # il mio lavoro (risorsa collegata all'utente)
    mine = []
    if user is not None:
        mine = db.query(Resource).filter(Resource.tenant_id == tid, Resource.user_id == user.id).all()
    if mine:
        ids = [r.id for r in mine]
        out["my_day"] = {d.isoformat(): [{"time": f"{a.start_datetime:%H:%M}-{a.end_datetime:%H:%M}",
                                          "what": _label(b), "job": j.code if j else "interno",
                                          "resource": r.name}
                                         for a, b, r, j in _day_bookings(db, d, ids)]
                         for d in (today, nxt)}

    if _can(user, "view_planning"):
        rows_t, rows_n = _day_bookings(db, today), _day_bookings(db, nxt)
        busy = defaultdict(list)
        for a, b, r, j in rows_t:
            busy[r.name].append(f"{a.start_datetime:%H:%M}-{a.end_datetime:%H:%M} {j.code if j else 'interno'} {_label(b)}")
        out["planning_today"] = {"bookings": len({b.id for _, b, _, _ in rows_t}),
                                 "resources_busy": len(busy), "by_resource": dict(sorted(busy.items()))}
        out["planning_next_day"] = {"bookings": len({b.id for _, b, _, _ in rows_n}),
                                    "resources_busy": len({r.id for _, _, r, _ in rows_n})}
        out["conflicts"] = {"today": _conflicts(rows_t), "next_day": _conflicts(rows_n)}
        out["tentative_today"] = len({b.id for _, b, _, _ in rows_t
                                      if getattr(b.status, "value", b.status) == "tentative"})
        absent = (db.query(ResourceUnavailability, Resource)
                  .join(Resource, Resource.id == ResourceUnavailability.resource_id)
                  .filter(Resource.tenant_id == tid, ResourceUnavailability.status == UnavailabilityStatus.approved,
                          ResourceUnavailability.kind != UnavailabilityKind.holiday,
                          ResourceUnavailability.start_date <= nxt, ResourceUnavailability.end_date >= today).all())
        out["absences"] = [{"resource": r.name, "kind": getattr(u.kind, "value", u.kind),
                            "from": u.start_date.isoformat(), "to": u.end_date.isoformat(),
                            "today": u.start_date <= today <= u.end_date} for u, r in absent]
        week = today + timedelta(days=7)
        ms = (db.query(ProjectMilestone, Project).join(Project, Project.id == ProjectMilestone.project_id)
              .filter(Project.tenant_id == tid, ProjectMilestone.is_completed == False,  # noqa: E712
                      ProjectMilestone.target_date <= week)
              .order_by(ProjectMilestone.target_date).limit(20).all())
        out["milestones_7d"] = [{"date": m.target_date.isoformat(), "title": m.title, "project": p.code,
                                 "late": m.target_date < today} for m, p in ms]
        jobs = (db.query(Job).filter(Job.tenant_id == tid, Job.end_date.isnot(None),
                                     Job.end_date >= today, Job.end_date <= week,
                                     Job.status.in_([JobStatus.approved, JobStatus.active]))
                .order_by(Job.end_date).limit(20).all())
        out["jobs_ending_7d"] = [{"date": j.end_date.isoformat(), "code": j.code, "title": j.title} for j in jobs]
    else:
        hidden.append("pianificazione")

    if _can(user, "approve_unavailability"):
        from app.services.ai_insights import leave_requests
        lr = leave_requests(db, {"limit": 10})
        out["leave_to_approve"] = {"total": lr["total"], "requests": [
            {k: x.get(k) for k in ("resource", "kind", "start_date", "end_date", "days")} for x in lr["requests"][:10]]}
    if _can(user, "manage_kdm"):
        from app.services.ai_insights import kdm_requests
        kr = kdm_requests(db, {"limit": 50})
        soon = [x for x in kr["requests"] if x.get("starts_within_48h")]
        out["kdm"] = {"open": kr["total"], "starting_within_48h": [
            {k: x.get(k) for k in ("title", "facility", "status", "valid_from")} for x in soon[:10]]}
    if _can(user, "view_finance"):
        from app.services.ai_insights import revenue_report
        tot = revenue_report(db, {"date_from": "2000-01-01", "date_to": today.isoformat()})["totals"]
        out["finance"] = {"overdue": tot.get("overdue"), "to_collect": tot.get("to_collect")}
    else:
        hidden.append("finanza")
    if _can(user, "manage_assets"):
        from app.services.ai_mam import query_physical_assets
        ret = query_physical_assets(db, {"archive_status": "to_return", "limit": 10})
        una = query_physical_assets(db, {"unassigned": True, "limit": 1})
        out["archive"] = {"to_return": ret["total"], "to_return_list": [a["label"] for a in ret["assets"]],
                          "without_location": una["total"]}
    if _can(user, "view_acquisitions"):
        acq = (db.query(Acquisition).filter(Acquisition.tenant_id == tid, Acquisition.is_active == True,  # noqa: E712
                                            Acquisition.next_action_date.isnot(None),
                                            Acquisition.next_action_date <= today,
                                            ~Acquisition.stage.in_([AcquisitionStage.won, AcquisitionStage.lost]))
               .order_by(Acquisition.next_action_date).limit(10).all())
        out["crm_actions_due"] = [{"title": a.title, "next_action": a.next_action,
                                   "date": str(a.next_action_date)[:10]} for a in acq]
    if hidden:
        out["not_visible"] = hidden
    out["how_to_present"] = ("Riepilogo breve in italiano: prima le cose da fare o risolvere oggi (conflitti, "
                             "approvazioni, scadenze in ritardo), poi la giornata, poi domani. Ometti le sezioni vuote.")
    return out
