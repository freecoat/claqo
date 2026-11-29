"""Milestone dei progetti per l'assistente (α.172.345).

Le milestone compaiono nel calendario (e nella pianificazione). Qui:
- `query_milestones`: elenco per progetto e periodo, anche solo quelle in
  ritardo o da completare;
- `propose_milestone`: crea, sposta, completa, riapre o elimina una
  milestone (passa dalla conferma dell'utente come ogni azione).
"""
from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy.orm import Session

from app.context import current_tenant_id
from app.models.models import Project, ProjectMilestone
from app.services.ai_capability_registry import ai_capability
from app.services.ai_insights import _d, _find_project
from app.services.ai_lookup import _clamp, _rank
from app.services.clock import now_utc

_OPS = ("create", "move", "complete", "reopen", "delete")


def _status(m: ProjectMilestone, today: date) -> str:
    if m.is_completed:
        return "done"
    return "late" if m.target_date < today else "pending"


def _row(m: ProjectMilestone, p: Project, today: date) -> dict:
    return {"milestone_id": m.id, "date": m.target_date.isoformat(), "title": m.title,
            "project_id": p.id, "project": p.code, "project_title": p.title,
            "status": _status(m, today), "description": m.description}


@ai_capability("query_milestones", category="readonly")
def query_milestones(db: Session, data: dict, *, user=None) -> dict:
    """Milestone dei progetti per periodo e progetto; filtro stato."""
    today = now_utc().date()
    q = (db.query(ProjectMilestone, Project).join(Project, Project.id == ProjectMilestone.project_id)
         .filter(Project.tenant_id == current_tenant_id()))
    if data.get("project_id") or data.get("project"):
        q = q.filter(Project.id == _find_project(db, data).id)
    status = data.get("status") or "open"
    if status in ("open", "late"):
        q = q.filter(ProjectMilestone.is_completed == False)  # noqa: E712
    elif status == "done":
        q = q.filter(ProjectMilestone.is_completed == True)  # noqa: E712
    if status == "late":
        q = q.filter(ProjectMilestone.target_date < today)
    d_from, d_to = _d(data.get("date_from")), _d(data.get("date_to"))
    if d_from:
        q = q.filter(ProjectMilestone.target_date >= d_from)
    if d_to:
        q = q.filter(ProjectMilestone.target_date <= d_to)
    rows = q.order_by(ProjectMilestone.target_date).all()
    lim = _clamp(data.get("limit"), 50, 1, 200)
    return {"total": len(rows), "today": today.isoformat(),
            "milestones": [_row(m, p, today) for m, p in rows[:lim]],
            "note": "Le milestone sono visibili nel calendario (◆) e nella pianificazione."}


def _find_milestone(db: Session, data: dict) -> tuple:
    q = (db.query(ProjectMilestone, Project).join(Project, Project.id == ProjectMilestone.project_id)
         .filter(Project.tenant_id == current_tenant_id()))
    if data.get("milestone_id"):
        row = q.filter(ProjectMilestone.id == int(data["milestone_id"])).first()
        if not row:
            raise ValueError(f"Milestone #{data['milestone_id']} non trovata")
        return row
    if not data.get("title"):
        raise ValueError("Indica milestone_id oppure progetto e titolo della milestone")
    if data.get("project_id") or data.get("project"):
        q = q.filter(Project.id == _find_project(db, data).id)
    rows = q.all()
    found, _ = _rank(rows, data["title"], lambda r: r[0].title)
    if not found:
        raise ValueError(f"Nessuna milestone corrisponde a {data['title']!r} (cercala con query_milestones)")
    if len(found) > 1:
        exact = [r for r in found if r[0].title.strip().lower() == str(data["title"]).strip().lower()]
        if len(exact) != 1:
            names = ", ".join(f"#{m.id} {p.code} {m.title} {m.target_date}" for m, p in found[:5])
            raise ValueError(f"Più milestone corrispondono: {names}. Indica milestone_id.")
        found = exact
    return found[0]


@ai_capability("propose_milestone", category="mutation")
def propose_milestone(db: Session, data: dict, *, user=None) -> dict:
    """Crea, sposta, completa, riapre o elimina una milestone di progetto."""
    op = (data.get("op") or "create").lower()
    if op not in _OPS:
        raise ValueError(f"op non valida: {op!r} (usa {', '.join(_OPS)})")
    today = now_utc().date()
    if op == "create":
        proj = _find_project(db, data)
        title = (data.get("title") or "").strip()
        when = _d(data.get("date"))
        if not title or not when:
            raise ValueError("Per creare una milestone servono title e date (AAAA-MM-GG)")
        if when < today - timedelta(days=365) or when > today + timedelta(days=3 * 365):
            raise ValueError(f"Data fuori intervallo ragionevole: {when}")
        dup = db.query(ProjectMilestone).filter(ProjectMilestone.project_id == proj.id,
                                                ProjectMilestone.title == title,
                                                ProjectMilestone.target_date == when).first()
        if dup:
            return {"ok": True, "milestone_id": dup.id, "message": "Milestone già presente", "url": f"/projects/{proj.id}"}
        m = ProjectMilestone(project_id=proj.id, title=title[:255], target_date=when,
                             description=(data.get("description") or None),
                             color=(str(data["color"]).lstrip("#")[:6] if data.get("color") else None),
                             created_by_user_id=getattr(user, "id", None))
        db.add(m); db.flush()
        return {"ok": True, "milestone_id": m.id, "project": proj.code,
                "message": f"Milestone «{m.title}» il {when.isoformat()} su {proj.code}", "url": "/calendar"}

    m, proj = _find_milestone(db, data)
    if op == "move":
        when = _d(data.get("date"))
        if not when:
            raise ValueError("Per spostare una milestone serve la nuova date (AAAA-MM-GG)")
        old = m.target_date
        m.target_date = when
        msg = f"Milestone «{m.title}» spostata dal {old.isoformat()} al {when.isoformat()}"
    elif op == "complete":
        m.is_completed, m.completed_at = True, now_utc()
        msg = f"Milestone «{m.title}» completata"
    elif op == "reopen":
        m.is_completed, m.completed_at = False, None
        msg = f"Milestone «{m.title}» riaperta"
    else:
        title = m.title
        db.delete(m); db.flush()
        return {"ok": True, "message": f"Milestone «{title}» eliminata da {proj.code}"}
    db.flush()
    return {"ok": True, "milestone_id": m.id, "project": proj.code, "message": msg, "url": "/calendar"}
