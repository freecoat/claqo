"""Piano di post del cliente → pianificazione (α.172.342).

Flusso concordato con Matteo (29 nov 2026):
1. l'assistente legge il piano (PDF/Excel/CSV allegato, oppure Google Sheet
   dal link con `read_google_sheet`);
2. `check_post_plan` verifica fase per fase: giorni lavorativi, festività,
   lavorazioni del progetto, prenotazioni già presenti, conflitti e assenze
   delle risorse indicate, risorse alternative libere;
3. l'assistente presenta la proposta con le alternative; solo se l'utente
   l'accetta propone `propose_post_plan`, che dopo la conferma crea in un
   colpo solo i booking (un giorno = un booking, come la pianificazione), le
   celle della lavagna Post Monitor per le fasi senza booking (lato cliente)
   e le milestone del progetto, e segna il piano come ricevuto.

Le fasi con booking compaiono in lavagna da sole (mappa etichetta→fase): non
si scrivono celle manuali per loro, così spostando i booking la lavagna segue.
"""
from __future__ import annotations

import re
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from typing import Optional

from sqlalchemy.orm import Session

from app.context import current_tenant_id
from app.models.models import (
    Booking, BookingAssignment, BookingKind, BookingState, BookingStatus, Job, JobCostLine,
    JobStatus, PriceItem, Project, ProjectMilestone, Resource, ResourceUnavailability,
    UnavailabilityStatus,
)
from app.services.ai_capability_registry import ai_capability
from app.services.ai_lookup import _norm, _rank

MAX_DAYS = 120
_PERSON_TYPES = {"person_internal", "person_freelance", "person", "studio"}


# ── utilità ──────────────────────────────────────────────────────────

def _d(v, what: str) -> date:
    try:
        return date.fromisoformat(str(v)[:10])
    except (TypeError, ValueError):
        raise ValueError(f"{what}: data non valida {v!r} (usa AAAA-MM-GG)")


def _t(v, default: str) -> time:
    try:
        return time.fromisoformat(str(v or default)[:5])
    except ValueError:
        raise ValueError(f"Orario non valido: {v!r} (usa HH:MM)")


def _range(start: date, end: date):
    if end < start:
        raise ValueError(f"La fine ({end}) è prima dell'inizio ({start})")
    if (end - start).days > MAX_DAYS:
        raise ValueError(f"Fase troppo lunga ({(end - start).days} giorni, max {MAX_DAYS})")
    d = start
    while d <= end:
        yield d
        d += timedelta(days=1)


def _holidays(db: Session, start: date, end: date) -> dict:
    from app.services.holidays_service import get_effective_holidays_range
    try:
        return get_effective_holidays_range(db, current_tenant_id(), start.year, end.year)
    except Exception:
        return {}


def _project(db: Session, data: dict) -> Project:
    q = db.query(Project).filter(Project.tenant_id == current_tenant_id())
    if data.get("project_id"):
        p = q.filter(Project.id == int(data["project_id"])).first()
        if not p:
            raise ValueError(f"Progetto #{data['project_id']} non trovato")
        return p
    text = (data.get("project") or "").strip()
    found, _ = _rank(q.all(), text, lambda p: f"{p.code} {p.title}") if text else ([], False)
    exact = [p for p in found if _norm(p.code) == _norm(text)]
    found = exact or found
    if not found:
        raise ValueError("Indica il progetto (project_id, codice o titolo)")
    if len(found) > 1:
        names = ", ".join(f"#{p.id} {p.code} {p.title}" for p in found[:5])
        raise ValueError(f"Più progetti corrispondono: {names}. Indica project_id.")
    return found[0]


def _resource(db: Session, rid=None, name: Optional[str] = None) -> Resource:
    q = db.query(Resource).filter(Resource.tenant_id == current_tenant_id())
    if rid:
        r = q.filter(Resource.id == int(rid)).first()
        if not r:
            raise ValueError(f"Risorsa #{rid} non trovata")
        return r
    rows = q.filter(Resource.is_active == True).all()  # noqa: E712
    exact = [r for r in rows if _norm(r.name) == _norm(name).strip()]
    found = exact or _rank(rows, name, lambda r: f"{r.name} {r.role or ''}")[0]
    if not found:
        raise ValueError(f"Risorsa {name!r} non trovata (usa list_resources)")
    if len(found) > 1:
        names = ", ".join(f"#{r.id} {r.name}" for r in found[:5])
        raise ValueError(f"Più risorse corrispondono a {name!r}: {names}. Indica resource_id.")
    return found[0]


def _catalog(db: Session):
    from app.services.post_board import Catalog
    return Catalog(db, current_tenant_id())


def _board_phase(cat, name: str) -> Optional[str]:
    tok = cat.parse_part(name or "")
    if tok.get("phase") and tok.get("free") is None:
        return tok["phase"]
    ph, _ = cat.map_label(name)
    return ph or tok.get("phase")


def _busy(db: Session, rids: list, start: date, end: date) -> dict:
    """{resource_id: {giorno: [descrizioni]}} da booking e assenze."""
    out: dict = defaultdict(lambda: defaultdict(list))
    if not rids:
        return out
    lo = datetime.combine(start, time.min)
    hi = datetime.combine(end + timedelta(days=1), time.min)
    rows = (db.query(BookingAssignment, Booking, Job)
            .join(Booking, Booking.id == BookingAssignment.booking_id)
            .outerjoin(Job, Job.id == Booking.job_id)
            .filter(Booking.tenant_id == current_tenant_id(),
                    Booking.status != BookingStatus.cancelled,
                    BookingAssignment.resource_id.in_(rids),
                    BookingAssignment.start_datetime < hi,
                    BookingAssignment.end_datetime > lo).all())
    for a, b, j in rows:
        label = ((b.notes or "").split("\n")[0] or "booking").strip()
        what = f"{j.code if j else 'interno'} {label} {a.start_datetime:%H:%M}-{a.end_datetime:%H:%M}"
        d = a.start_datetime.date()
        while d <= (a.end_datetime - timedelta(microseconds=1)).date():
            if start <= d <= end:
                out[a.resource_id][d].append(what)
            d += timedelta(days=1)
    abs_rows = (db.query(ResourceUnavailability)
                .filter(ResourceUnavailability.resource_id.in_(rids),
                        ResourceUnavailability.status != UnavailabilityStatus.rejected,
                        ResourceUnavailability.start_date <= end,
                        ResourceUnavailability.end_date >= start).all())
    for u in abs_rows:
        kind = getattr(u.kind, "value", u.kind)
        st = getattr(u.status, "value", u.status)
        for d in _range(max(u.start_date, start), min(u.end_date, end)):
            out[u.resource_id][d].append(f"assenza {kind} ({st})")
    return out


def _lines(db: Session, project: Project) -> list:
    return (db.query(JobCostLine, Job)
            .join(Job, Job.id == JobCostLine.job_id)
            .filter(Job.project_id == project.id, Job.tenant_id == current_tenant_id(),
                    Job.status != JobStatus.cancelled).all())


# ── 2. verifica ──────────────────────────────────────────────────────

@ai_capability("check_post_plan", category="readonly")
def check_post_plan(db: Session, data: dict, *, user=None) -> dict:
    """Verifica un piano di post fase per fase prima di proporlo."""
    project = _project(db, data)
    phases = data.get("phases") or []
    if not phases:
        raise ValueError("Servono le fasi del piano (phases: nome, inizio, fine)")
    if len(phases) > 40:
        raise ValueError("Troppe fasi in una volta (max 40)")
    cat = _catalog(db)
    lines = _lines(db, project)
    rows = []
    for i, ph in enumerate(phases):
        name = (ph.get("name") or "").strip() or f"fase {i + 1}"
        start, end = _d(ph.get("start"), name), _d(ph.get("end") or ph.get("start"), name)
        days = list(_range(start, end))
        hol = _holidays(db, start, end)
        work = [d for d in days if d.weekday() < 5 and d not in hol]
        board = _board_phase(cat, name)
        row: dict = {
            "phase": name, "board_phase": board, "start": start.isoformat(), "end": end.isoformat(),
            "working_days": len(work),
            "holidays_in_range": [f"{d.isoformat()} {n}" for d, n in sorted(hol.items()) if start <= d <= end],
        }
        if not ph.get("ours", True):
            row["status"] = "client_phase"
            row["note"] = "Fase del cliente: va in lavagna, nessun booking."
            rows.append(row)
            continue
        # lavorazioni del progetto adatte alla fase
        cand = []
        for jcl, job in lines:
            hit, partial = _rank([jcl], name, lambda x: x.description or "")
            if (board and _board_phase(cat, jcl.description) == board) or (hit and not partial):
                cand.append({"job_cost_line_id": jcl.id, "job_id": job.id, "job_code": job.code,
                             "description": jcl.description, "quantity_quoted": jcl.quantity_quoted,
                             "unit": jcl.unit})
        row["cost_lines"] = cand[:5]
        if not cand:
            row["jobs"] = sorted({(j.id, j.code) for _, j in lines})
        # booking del progetto già presenti nel periodo (evita doppioni)
        existing = (db.query(Booking).join(Job, Job.id == Booking.job_id)
                    .filter(Job.project_id == project.id, Booking.tenant_id == current_tenant_id(),
                            Booking.status != BookingStatus.cancelled,
                            Booking.start_datetime < datetime.combine(end + timedelta(days=1), time.min),
                            Booking.end_datetime > datetime.combine(start, time.min)).all())
        same = [b for b in existing if board and _board_phase(cat, (b.notes or "").split("\n")[0]) == board]
        if same:
            row["already_booked_days"] = sorted({b.start_datetime.date().isoformat() for b in same})
        # risorse indicate: conflitti giorno per giorno
        wanted = []
        for rn in ph.get("resources") or []:
            try:
                wanted.append(_resource(db, name=rn) if not str(rn).isdigit() else _resource(db, rid=rn))
            except ValueError as e:
                row.setdefault("errors", []).append(str(e))
        busy = _busy(db, [r.id for r in wanted], start, end)
        row["resources"] = []
        conflicts = False
        for r in wanted:
            clash = {d.isoformat(): busy[r.id][d] for d in work if busy[r.id].get(d)}
            conflicts = conflicts or bool(clash)
            row["resources"].append({"resource_id": r.id, "name": r.name, "role": r.role,
                                     "free_days": len(work) - len(clash), "conflicts": clash})
        # alternative: stesse caratteristiche, libere sul periodo
        if conflicts or not wanted:
            dep_ids = {r.department_id for r in wanted if r.department_id}
            roles = {_norm(r.role) for r in wanted if r.role}
            if not dep_ids and cand:
                pi_ids = [c["job_cost_line_id"] for c in cand]
                deps = (db.query(PriceItem.department_id).join(JobCostLine, JobCostLine.price_item_id == PriceItem.id)
                        .filter(JobCostLine.id.in_(pi_ids)).all())
                dep_ids = {d for (d,) in deps if d}
            pool = db.query(Resource).filter(Resource.tenant_id == current_tenant_id(),
                                             Resource.is_active == True).all()  # noqa: E712
            pool = [r for r in pool if getattr(r.type, "value", r.type) in _PERSON_TYPES
                    and r.id not in {w.id for w in wanted}
                    and ((roles and _norm(r.role) in roles) or (dep_ids and r.department_id in dep_ids))]
            b2 = _busy(db, [r.id for r in pool], start, end)
            alts = []
            for r in pool:
                clash = [d for d in work if b2[r.id].get(d)]
                alts.append({"resource_id": r.id, "name": r.name, "role": r.role,
                             "free_days": len(work) - len(clash),
                             "busy_days": [d.isoformat() for d in clash][:10]})
            alts.sort(key=lambda a: (-a["free_days"], a["name"]))
            row["alternatives"] = alts[:5]
            if not wanted and not alts:
                row["note"] = "Nessuna risorsa indicata e nessuna alternativa trovata per reparto/ruolo: chiedi all'utente o usa list_resources."
        row["status"] = "conflicts" if conflicts else ("ok" if wanted else "no_resource")
        rows.append(row)
    return {
        "project_id": project.id, "project": f"{project.code} {project.title}",
        "phases": rows,
        "summary": {k: sum(1 for r in rows if r["status"] == k)
                    for k in ("ok", "conflicts", "no_resource", "client_phase")},
        "next_step": "Presenta la proposta con conflitti e alternative; dopo l'ok dell'utente usa propose_post_plan.",
    }


# ── 3. applicazione (dopo l'ok) ─────────────────────────────────────

def _job_for(db: Session, project: Project, b: dict, line: Optional[JobCostLine]) -> Job:
    q = db.query(Job).filter(Job.project_id == project.id, Job.tenant_id == current_tenant_id())
    if line:
        return q.filter(Job.id == line.job_id).first()
    if b.get("job_id"):
        j = q.filter(Job.id == int(b["job_id"])).first()
    elif b.get("job_code"):
        j = q.filter(Job.code == b["job_code"]).first()
    else:
        active = q.filter(Job.status != JobStatus.cancelled).all()
        if len(active) != 1:
            codes = ", ".join(j.code for j in active) or "nessuno"
            raise ValueError(f"Indica il job per la fase {b.get('phase')!r} (job del progetto: {codes})")
        j = active[0]
    if not j:
        raise ValueError(f"Job non trovato nel progetto {project.code}")
    return j


def _week_tokens(phases: list) -> dict:
    """{lunedì: [testo token]} con START/END sulle fasi di più settimane."""
    from app.services.post_board import monday
    out: dict = defaultdict(list)
    for ph in phases:
        weeks = sorted({monday(d) for d in _range(ph["start"], ph["end"])})
        for i, w in enumerate(weeks):
            mod = ""
            if len(weeks) > 1 and i == 0:
                mod = " START"
            elif len(weeks) > 1 and i == len(weeks) - 1:
                mod = " END"
            out[w].append(ph["name"] + mod + (" ?" if ph.get("forecast") else ""))
    return out


@ai_capability("propose_post_plan", category="mutation")
def propose_post_plan(db: Session, data: dict, *, user=None) -> dict:
    """Applica il piano accettato: booking giorno per giorno, lavagna per le
    fasi senza booking, milestone. Tutto o niente: un conflitto annulla."""
    from app.services.post_board import monday, set_cell
    from app.services.rbac import has_permission

    project = _project(db, data)
    tid = current_tenant_id()
    cat = _catalog(db)
    created, skipped_days = [], []
    for i, b in enumerate(data.get("bookings") or []):
        phase = (b.get("phase") or "").strip()
        if not phase:
            raise ValueError(f"bookings[{i}]: manca la fase")
        line = None
        if b.get("job_cost_line_id"):
            line = (db.query(JobCostLine).join(Job, Job.id == JobCostLine.job_id)
                    .filter(JobCostLine.id == int(b["job_cost_line_id"]), Job.project_id == project.id,
                            Job.tenant_id == tid).first())
            if not line:
                raise ValueError(f"bookings[{i}]: lavorazione #{b['job_cost_line_id']} non è del progetto")
        job = _job_for(db, project, b, line)
        # una o più risorse (persona + sala) sullo stesso booking, come in pianificazione
        refs = ([(b.get("resource_id"), b.get("resource"))] if (b.get("resource_id") or b.get("resource")) else [])
        refs += [(r, None) if str(r).isdigit() else (None, r) for r in (b.get("resources") or [])]
        if not refs:
            raise ValueError(f"bookings[{i}]: indica la risorsa (resource o resources)")
        ress = list({r.id: r for r in (_resource(db, rid, rn) for rid, rn in refs)}.values())
        start, end = _d(b.get("start"), phase), _d(b.get("end") or b.get("start"), phase)
        t1, t2 = _t(b.get("start_time"), "10:00"), _t(b.get("end_time"), "18:45")
        if t2 <= t1:
            raise ValueError(f"bookings[{i}]: orario di fine prima dell'inizio")
        hol = _holidays(db, start, end)
        busy = _busy(db, [r.id for r in ress], start, end)
        for d in _range(start, end):
            if d.weekday() >= 5 or d in hol:
                continue
            clash = [f"{r.name}: {'; '.join(busy[r.id][d])}" for r in ress if busy[r.id].get(d)]
            if clash:
                if b.get("skip_busy_days"):
                    skipped_days.append(f"{d.isoformat()} — {' | '.join(clash)}")
                    continue
                raise ValueError(f"Conflitto il {d.isoformat()}: {' | '.join(clash)}. "
                                 "Rivedi la proposta (o usa skip_busy_days).")
            sdt, edt = datetime.combine(d, t1), datetime.combine(d, t2)
            bk = Booking(tenant_id=tid, job_id=job.id, job_cost_line_id=line.id if line else None,
                         start_datetime=sdt, end_datetime=edt, status=BookingStatus.tentative,
                         state=BookingState.tentative, kind=BookingKind.project,
                         notes=phase + (f"\n{b['notes']}" if b.get("notes") else "\nda piano di post"))
            db.add(bk)
            db.flush()
            for r in ress:
                db.add(BookingAssignment(booking_id=bk.id, resource_id=r.id, start_datetime=sdt, end_datetime=edt))
            created.append({"date": d.isoformat(), "resources": [r.name for r in ress], "phase": phase,
                            "job": job.code})
    db.flush()

    # lavagna: solo fasi senza booking (lato cliente o non pianificate da noi)
    board_written, board_skipped = [], None
    bphases = []
    for p in data.get("board_phases") or []:
        nm = (p.get("phase") or "").strip()
        if nm:
            s = _d(p.get("start"), nm)
            bphases.append({"name": _board_phase(cat, nm) or nm, "start": s,
                            "end": _d(p.get("end") or p.get("start"), nm), "forecast": bool(p.get("forecast"))})
    if bphases:
        if user is not None and not has_permission(user, "edit_post_monitor"):
            board_skipped = "Lavagna non aggiornata: serve il permesso di modifica del Post Monitor."
        else:
            from app.models import PostBoardCell
            from app.services.post_board import auto_cells
            weeks = _week_tokens(bphases)
            # la cella scritta vince sulle fasi automatiche: le ricopio dentro
            # (booking appena creati compresi) per non nasconderle
            auto = auto_cells(db, tid, cat, [project.id], min(weeks), max(weeks),
                              {project.id: project}).get(project.id, {})
            for w, toks in sorted(weeks.items()):
                cell = db.query(PostBoardCell).filter(PostBoardCell.tenant_id == tid,
                                                      PostBoardCell.project_id == project.id,
                                                      PostBoardCell.week_start == monday(w)).first()
                have = ([x.strip() for x in cell.text.split("/") if x.strip()] if cell
                        else [cat.token_text(t) for t in auto.get(w, [])])
                merged = have + [t for t in toks if t not in have]
                set_cell(db, tid, project.id, w, " / ".join(merged), user=user, source="plan", cat=cat)
                board_written.append(w.isoformat())

    # milestone (niente doppioni con stesso titolo e data)
    ms_created = []
    for m in data.get("milestones") or []:
        title = (m.get("title") or "").strip()[:255]
        if not title:
            continue
        d = _d(m.get("date"), title)
        dup = db.query(ProjectMilestone).filter(ProjectMilestone.project_id == project.id,
                                                ProjectMilestone.title == title,
                                                ProjectMilestone.target_date == d).first()
        if dup:
            continue
        db.add(ProjectMilestone(project_id=project.id, title=title, target_date=d,
                                description=(m.get("description") or "").strip() or None,
                                created_by_user_id=getattr(user, "id", None)))
        ms_created.append(f"{d.isoformat()} {title}")

    # piano segnato come ricevuto nella scheda lavorazione
    src = (data.get("plan_source") or "").strip()
    try:
        from app.models import PostProjectSheet
        sh = db.query(PostProjectSheet).filter(PostProjectSheet.tenant_id == tid,
                                               PostProjectSheet.project_id == project.id).first()
        if not sh:
            sh = PostProjectSheet(tenant_id=tid, project_id=project.id)
            db.add(sh)
        sh.post_plan_status = "yes"
        if re.match(r"^https?://", src):
            sh.post_plan_url = src[:500]
    except Exception:
        pass
    db.flush()

    msg = (f"{project.code}: {len(created)} booking provvisori creati, "
           f"{len(board_written)} settimane in lavagna, {len(ms_created)} milestone.")
    if skipped_days:
        msg += f" Giorni saltati per occupazione: {len(skipped_days)}."
    if board_skipped:
        msg += " " + board_skipped
    return {"ok": True, "project_id": project.id, "bookings": created, "skipped_days": skipped_days,
            "board_weeks": board_written, "milestones": ms_created, "message": msg,
            "url": f"/projects/{project.id}"}


# ── 1. lettura Google Sheet ─────────────────────────────────────────

_ID_RE = re.compile(r"(?:/d/|[?&]id=)([A-Za-z0-9_-]{20,})")
_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_DRIVE = "https://www.googleapis.com/drive/v3/files/"
_CONNECT = "/auth/oauth/google/start?scopes=drive_read"


@ai_capability("read_google_sheet", category="readonly")
def read_google_sheet(db: Session, data: dict, *, user=None) -> dict:
    """Legge un Google Sheet (o un Excel/PDF/CSV su Drive) dal link, con
    l'account Google dell'utente e il permesso Drive in sola lettura."""
    import httpx
    from app.services import oauth_providers as oauth
    from app.services.sheet_text import csv_to_text, xlsx_to_text

    m = _ID_RE.search(data.get("url") or "")
    if not m:
        raise ValueError("Link non riconosciuto: incolla il link del Google Sheet o del file su Drive")
    fid = m.group(1)
    if user is None:
        raise ValueError("Serve un utente collegato a Google")
    row = oauth.get_token(db, user.id, "google")
    if not row or "drive" not in (row.scopes or ""):
        return {"ok": False, "needs_connection": True, "connect_url": _CONNECT,
                "message": "Per leggere i file di Drive attiva la lettura Drive: Impostazioni → Account → "
                           "Google → 'Attiva lettura Drive' (oppure apri " + _CONNECT + "). "
                           "In alternativa scarica il foglio come Excel e allegalo."}
    token = oauth.get_valid_access_token(db, user.id, "google")
    if not token:
        return {"ok": False, "needs_connection": True, "connect_url": _CONNECT,
                "message": "Il collegamento Google è scaduto: ricollegalo da Impostazioni → Account."}
    h = {"Authorization": f"Bearer {token}"}
    with httpx.Client(timeout=30, follow_redirects=True) as cli:
        meta = cli.get(_DRIVE + fid, headers=h,
                       params={"fields": "name,mimeType,size,modifiedTime", "supportsAllDrives": "true"})
        if meta.status_code in (403, 404):
            return {"ok": False, "message": "File non accessibile con il tuo account Google: chiedi al cliente "
                                            "di condividerlo con te, oppure scaricalo e allegalo."}
        meta.raise_for_status()
        info = meta.json()
        mime = info.get("mimeType", "")
        if mime == "application/vnd.google-apps.spreadsheet":
            r = cli.get(_DRIVE + fid + "/export", headers=h, params={"mimeType": _XLSX})
        elif mime in (_XLSX, "text/csv", "application/pdf"):
            if int(info.get("size") or 0) > 20 * 1024 * 1024:
                raise ValueError("File troppo grande (max 20 MB)")
            r = cli.get(_DRIVE + fid, headers=h, params={"alt": "media", "supportsAllDrives": "true"})
        else:
            raise ValueError(f"Tipo di file non supportato: {mime}. Supportati: Google Sheet, Excel, CSV, PDF.")
        r.raise_for_status()
        content = r.content
    if len(content) > 20 * 1024 * 1024:
        raise ValueError("File troppo grande (max 20 MB)")
    if mime == "text/csv":
        text = csv_to_text(content)
    elif mime == "application/pdf":
        import io
        from pypdf import PdfReader
        text = "\n\n".join(f"--- Pagina {i + 1} ---\n{(p.extract_text() or '').strip()}"
                           for i, p in enumerate(PdfReader(io.BytesIO(content)).pages))[:50_000]
    else:
        text = xlsx_to_text(content)
    return {"ok": True, "name": info.get("name"), "modified": info.get("modifiedTime"),
            "url": data.get("url"), "content": text}


POST_PLAN_TOOL_NAMES = ("read_google_sheet", "check_post_plan", "propose_post_plan")
