"""Booking dalle email del cliente (α.172.347).

Le email chiedono orari precisi ("color con il regista martedì 10-13,
giovedì pomeriggio mix"). Flusso:
1. l'assistente legge la mail (`read_mail_thread` o testo incollato) ed
   estrae le richieste: giorno, orario, cosa, chi/che sala;
2. `check_booking_requests` le verifica a livello di ORE: giorno chiuso
   (weekend/festivo), sovrapposizioni con altri booking e assenze, buchi
   liberi della risorsa in quel giorno, alternative dello stesso ruolo o
   reparto libere in quella fascia, lavorazione del progetto adatta,
   booking del progetto già presenti quel giorno (per gli spostamenti);
3. l'assistente presenta l'esito e una bozza di risposta al cliente; con
   l'ok usa `propose_booking_requests`, che in UNA conferma crea tutti i
   booking provvisori (tutto o niente, ricontrollando i conflitti).
Spostamenti e cancellazioni di booking esistenti restano su
`propose_move_booking` / `propose_delete_booking`.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Optional

from sqlalchemy.orm import Session

from app.context import current_tenant_id
from app.models.models import (
    Booking, BookingAssignment, BookingKind, BookingState, BookingStatus, Job, JobCostLine,
    PriceItem, Resource, ResourceUnavailability, UnavailabilityStatus,
)
from app.services.ai_capability_registry import ai_capability
from app.services.ai_lookup import _norm, _rank
from app.services.ai_post_plan import (
    _PERSON_TYPES, _board_phase, _catalog, _d, _holidays, _job_for, _lines, _project, _resource, _t,
)

MAX_REQUESTS = 30
DAY_START, DAY_END = time(9, 0), time(20, 0)


def _slots(db: Session, rids: list, day: date) -> dict:
    """{resource_id: [(inizio, fine, descrizione)]} del giorno: booking e assenze."""
    out: dict = {r: [] for r in rids}
    if not rids:
        return out
    lo, hi = datetime.combine(day, time.min), datetime.combine(day + timedelta(days=1), time.min)
    rows = (db.query(BookingAssignment, Booking, Job)
            .join(Booking, Booking.id == BookingAssignment.booking_id)
            .outerjoin(Job, Job.id == Booking.job_id)
            .filter(Booking.tenant_id == current_tenant_id(), Booking.status != BookingStatus.cancelled,
                    BookingAssignment.resource_id.in_(rids),
                    BookingAssignment.start_datetime < hi, BookingAssignment.end_datetime > lo).all())
    for a, b, j in rows:
        label = ((b.notes or "").split("\n")[0] or "booking").strip()
        out[a.resource_id].append((max(a.start_datetime, lo), min(a.end_datetime, hi),
                                   f"#{b.id} {j.code if j else 'interno'} {label} "
                                   f"{a.start_datetime:%H:%M}-{a.end_datetime:%H:%M}"))
    for u in (db.query(ResourceUnavailability)
              .filter(ResourceUnavailability.resource_id.in_(rids),
                      ResourceUnavailability.status != UnavailabilityStatus.rejected,
                      ResourceUnavailability.start_date <= day, ResourceUnavailability.end_date >= day).all()):
        out[u.resource_id].append((lo, hi, f"assenza {getattr(u.kind, 'value', u.kind)} "
                                           f"({getattr(u.status, 'value', u.status)})"))
    return out


def _clash(busy: list, s: datetime, e: datetime) -> list:
    return [d for bs, be, d in busy if bs < e and be > s]


def _free(busy: list, day: date) -> list:
    """Fasce libere nell'orario di lavoro (09-20), almeno 1 ora."""
    cur, end = datetime.combine(day, DAY_START), datetime.combine(day, DAY_END)
    out = []
    for bs, be, _ in sorted(busy):
        if bs > cur and (bs - cur) >= timedelta(hours=1):
            out.append(f"{cur:%H:%M}-{min(bs, end):%H:%M}")
        cur = max(cur, be)
        if cur >= end:
            break
    if end - cur >= timedelta(hours=1):
        out.append(f"{cur:%H:%M}-{end:%H:%M}")
    return out


def _req_times(r: dict, i: int) -> tuple:
    day = _d(r.get("date"), f"richiesta {i + 1}")
    t1, t2 = _t(r.get("start_time"), "10:00"), _t(r.get("end_time"), "18:45")
    if t2 <= t1:
        raise ValueError(f"richiesta {i + 1}: orario di fine prima dell'inizio")
    return day, datetime.combine(day, t1), datetime.combine(day, t2)


def _refs(r: dict) -> list:
    refs = [x for x in (r.get("resources") or []) if str(x).strip()]
    if r.get("resource"):
        refs.insert(0, r["resource"])
    return refs


@ai_capability("check_booking_requests", category="readonly")
def check_booking_requests(db: Session, data: dict, *, user=None) -> dict:
    """Verifica a ore le richieste di booking arrivate per email."""
    project = _project(db, data)
    reqs = data.get("requests") or []
    if not reqs:
        raise ValueError("Servono le richieste (requests: date, start_time, end_time, what, resources)")
    if len(reqs) > MAX_REQUESTS:
        raise ValueError(f"Troppe richieste in una volta (max {MAX_REQUESTS})")
    cat = _catalog(db)
    lines = _lines(db, project)
    tid = current_tenant_id()
    pool = [r for r in db.query(Resource).filter(Resource.tenant_id == tid, Resource.is_active == True).all()  # noqa: E712
            if getattr(r.type, "value", r.type) in _PERSON_TYPES]
    rows = []
    for i, r in enumerate(reqs):
        day, s, e = _req_times(r, i)
        what = (r.get("what") or "").strip()
        row: dict = {"index": i, "date": day.isoformat(),
                     "weekday": ["lun", "mar", "mer", "gio", "ven", "sab", "dom"][day.weekday()],
                     "time": f"{s:%H:%M}-{e:%H:%M}", "what": what}
        hol = _holidays(db, day, day)
        if day.weekday() >= 5 or day in hol:
            row["closed_day"] = hol.get(day) or "weekend"
        # lavorazione adatta
        board = _board_phase(cat, what) if what else None
        cand = []
        for jcl, job in lines:
            hit, partial = _rank([jcl], what, lambda x: x.description or "") if what else ([], True)
            if (board and _board_phase(cat, jcl.description) == board) or (hit and not partial):
                cand.append({"job_cost_line_id": jcl.id, "job_code": job.code, "description": jcl.description})
        row["cost_lines"] = cand[:3]
        # booking del progetto quel giorno (possibili spostamenti)
        lo, hi = datetime.combine(day, time.min), datetime.combine(day + timedelta(days=1), time.min)
        same = (db.query(Booking).join(Job, Job.id == Booking.job_id)
                .filter(Job.project_id == project.id, Booking.tenant_id == tid,
                        Booking.status != BookingStatus.cancelled,
                        Booking.start_datetime < hi, Booking.end_datetime > lo).all())
        if same:
            row["project_bookings_that_day"] = [
                {"booking_id": b.id, "time": f"{b.start_datetime:%H:%M}-{b.end_datetime:%H:%M}",
                 "what": ((b.notes or "").split("\n")[0]).strip(),
                 "resources": [a.resource.name for a in b.assignments if a.resource]} for b in same]
        # risorse richieste
        wanted = []
        for ref in _refs(r):
            try:
                wanted.append(_resource(db, rid=ref) if str(ref).isdigit() else _resource(db, name=str(ref)))
            except ValueError as ex:
                row.setdefault("errors", []).append(str(ex))
        busy = _slots(db, [w.id for w in wanted], day)
        row["resources"] = []
        conflict = False
        for w in wanted:
            cl = _clash(busy[w.id], s, e)
            conflict = conflict or bool(cl)
            row["resources"].append({"resource_id": w.id, "name": w.name, "role": w.role,
                                     "free": not cl, "conflicts": cl, "free_slots_that_day": _free(busy[w.id], day)})
        # alternative libere in QUELLA fascia (stesso ruolo o reparto)
        if conflict or not wanted:
            roles = {_norm(w.role) for w in wanted if w.role}
            deps = {w.department_id for w in wanted if w.department_id}
            if not deps and cand:
                deps = {d for (d,) in db.query(PriceItem.department_id)
                        .join(JobCostLine, JobCostLine.price_item_id == PriceItem.id)
                        .filter(JobCostLine.id.in_([c["job_cost_line_id"] for c in cand])).all() if d}
            others = [p for p in pool if p.id not in {w.id for w in wanted}
                      and ((roles and _norm(p.role) in roles) or (deps and p.department_id in deps))]
            b2 = _slots(db, [o.id for o in others], day)
            row["alternatives"] = [{"resource_id": o.id, "name": o.name, "role": o.role}
                                   for o in sorted(others, key=lambda o: o.name)
                                   if not _clash(b2[o.id], s, e)][:5]
        row["status"] = ("closed_day" if row.get("closed_day") else
                         "conflicts" if conflict else "ok" if wanted else "no_resource")
        rows.append(row)
    return {
        "project_id": project.id, "project": f"{project.code} {project.title}",
        "requests": rows,
        "summary": {k: sum(1 for x in rows if x["status"] == k)
                    for k in ("ok", "conflicts", "no_resource", "closed_day")},
        "next_step": ("Presenta l'esito richiesta per richiesta (ok, conflitti con le fasce libere dello stesso "
                      "giorno e le alternative, giorni chiusi) e una bozza breve di risposta al cliente. Dopo "
                      "l'ok dell'utente usa propose_booking_requests con le richieste confermate. Per spostare "
                      "o annullare booking esistenti usa propose_move_booking / propose_delete_booking."),
    }


@ai_capability("propose_booking_requests", category="mutation")
def propose_booking_requests(db: Session, data: dict, *, user=None) -> dict:
    """Crea in una conferma i booking provvisori richiesti dal cliente (tutto o niente)."""
    project = _project(db, data)
    reqs = data.get("bookings") or []
    if not reqs:
        raise ValueError("Servono i booking da creare (bookings)")
    if len(reqs) > MAX_REQUESTS:
        raise ValueError(f"Troppi booking in una volta (max {MAX_REQUESTS})")
    tid = current_tenant_id()
    source = (data.get("source") or "").strip()[:200]
    created, planned = [], []
    for i, r in enumerate(reqs):
        day, s, e = _req_times(r, i)
        what = (r.get("what") or "").strip()
        if not what:
            raise ValueError(f"booking {i + 1}: manca cosa si fa (what)")
        hol = _holidays(db, day, day)
        if (day.weekday() >= 5 or day in hol) and not r.get("allow_closed_day"):
            raise ValueError(f"booking {i + 1}: il {day.isoformat()} è chiuso ({hol.get(day) or 'weekend'}); "
                             "conferma con allow_closed_day se è voluto")
        refs = _refs(r)
        if not refs:
            raise ValueError(f"booking {i + 1}: indica la risorsa (resource o resources)")
        ress = list({x.id: x for x in (_resource(db, rid=ref) if str(ref).isdigit()
                                         else _resource(db, name=str(ref)) for ref in refs)}.values())
        line = None
        if r.get("job_cost_line_id"):
            line = (db.query(JobCostLine).join(Job, Job.id == JobCostLine.job_id)
                    .filter(JobCostLine.id == int(r["job_cost_line_id"]), Job.project_id == project.id,
                            Job.tenant_id == tid).first())
            if not line:
                raise ValueError(f"booking {i + 1}: lavorazione #{r['job_cost_line_id']} non è del progetto")
        job = _job_for(db, project, {**r, "phase": what}, line)
        busy = _slots(db, [x.id for x in ress], day)
        clash = [f"{x.name}: {'; '.join(_clash(busy[x.id], s, e))}" for x in ress if _clash(busy[x.id], s, e)]
        # anche contro i booking di questa stessa proposta
        clash += [f"{x.name}: richiesta {j + 1} della stessa proposta" for x in ress
                  for j, (rid, ps, pe) in enumerate(planned) if rid == x.id and ps < e and pe > s]
        if clash:
            raise ValueError(f"Conflitto il {day.isoformat()} {s:%H:%M}-{e:%H:%M}: {' | '.join(clash)}. "
                             "Rivedi la proposta.")
        planned += [(x.id, s, e) for x in ress]
        note = what + "\n" + (f"da email del cliente: {source}" if source else "da email del cliente")
        if r.get("notes"):
            note += "\n" + str(r["notes"])[:500]
        bk = Booking(tenant_id=tid, job_id=job.id, job_cost_line_id=line.id if line else None,
                     start_datetime=s, end_datetime=e, status=BookingStatus.tentative,
                     state=BookingState.tentative, kind=BookingKind.project, notes=note)
        db.add(bk); db.flush()
        for x in ress:
            db.add(BookingAssignment(booking_id=bk.id, resource_id=x.id, start_datetime=s, end_datetime=e))
        created.append({"booking_id": bk.id, "date": day.isoformat(), "time": f"{s:%H:%M}-{e:%H:%M}",
                        "what": what, "resources": [x.name for x in ress], "job": job.code})
    db.flush()
    return {"ok": True, "project_id": project.id, "bookings": created,
            "message": f"{project.code}: {len(created)} booking provvisori creati dalla richiesta del cliente.",
            "url": "/planning"}
