"""Post Monitor v2 — F6: link in sola lettura della lavagna (v3.5.0-alpha.172.328).

Per produzioni e clienti senza account Claqo. Regole:
- token casuale da 32 byte; nel DB solo l'impronta SHA-256 (il link si vede
  una volta, alla creazione);
- scadenza obbligatoria (1-180 giorni), revoca immediata;
- solo progetti scelti (o tutti quelli con attività, se indicato);
- nella vista pubblica: codice, titolo, cliente, regia, date, tipo
  lavorazione e celle. Mai preventivi, importi, fatturazione, PO, accordi,
  persone, note di cella;
- ogni apertura registrata (ora, IP, browser).
"""
from __future__ import annotations

import hashlib
import secrets
from datetime import date, timedelta
from typing import Optional

from sqlalchemy.orm import Session

from app.services.clock import now_utc

MAX_DAYS = 180
_PUBLIC_PROJECT_KEYS = ("code", "title", "client", "project_type", "director", "dop", "shoot_start", "shoot_end",
                        "post_start", "delivery_deadline")


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _valid_projects(db: Session, tid: int, ids) -> Optional[list]:
    from app.models import Project
    if not ids:
        return None
    ids = sorted({int(i) for i in ids})[:200]
    found = {p.id for p in db.query(Project.id).filter(Project.tenant_id == tid, Project.id.in_(ids),
                                                       Project.deleted_at.is_(None)).all()}
    if found != set(ids):
        raise ValueError("Progetto non trovato")
    return ids


def create(db: Session, tid: int, *, label: str, project_ids, days: int, weeks_back: int = 2,
           weeks_ahead: int = 26, user=None):
    """→ (link, token). Il token in chiaro esce solo qui."""
    from app.models import PostShareLink
    label = (label or "").strip()[:120]
    if not label:
        raise ValueError("Nome obbligatorio")
    if not (1 <= int(days) <= MAX_DAYS):
        raise ValueError(f"Scadenza tra 1 e {MAX_DAYS} giorni")
    if not (0 <= int(weeks_back) <= 26 and 1 <= int(weeks_ahead) <= 104):
        raise ValueError("Periodo non valido")
    token = secrets.token_urlsafe(32)
    link = PostShareLink(tenant_id=tid, token_hash=_hash(token), label=label,
                         project_ids=_valid_projects(db, tid, project_ids), weeks_back=int(weeks_back),
                         weeks_ahead=int(weeks_ahead), expires_at=now_utc() + timedelta(days=int(days)),
                         created_by_user_id=getattr(user, "id", None), access_count=0)
    db.add(link)
    db.flush()
    return link, token


def serialize(link) -> dict:
    now = now_utc()
    state = "revoked" if link.revoked_at else ("expired" if link.expires_at <= now else "active")
    return {"id": link.id, "label": link.label, "project_ids": link.project_ids or [],
            "weeks_back": link.weeks_back, "weeks_ahead": link.weeks_ahead,
            "expires_at": link.expires_at.isoformat(), "created_at": link.created_at.isoformat() if link.created_at else None,
            "revoked_at": link.revoked_at.isoformat() if link.revoked_at else None, "state": state,
            "access_count": link.access_count or 0,
            "last_access_at": link.last_access_at.isoformat() if link.last_access_at else None}


def list_links(db: Session, tid: int) -> list:
    from app.models import PostShareLink
    rows = (db.query(PostShareLink).filter(PostShareLink.tenant_id == tid)
            .order_by(PostShareLink.created_at.desc()).limit(200).all())
    return [serialize(x) for x in rows]


def revoke(db: Session, tid: int, link_id: int):
    from app.models import PostShareLink
    link = db.query(PostShareLink).filter(PostShareLink.id == link_id, PostShareLink.tenant_id == tid).first()
    if not link:
        raise LookupError("Link non trovato")
    if not link.revoked_at:
        link.revoked_at = now_utc()
    db.flush()
    return link


def accesses(db: Session, tid: int, link_id: int) -> list:
    from app.models import PostShareAccess, PostShareLink
    link = db.query(PostShareLink).filter(PostShareLink.id == link_id, PostShareLink.tenant_id == tid).first()
    if not link:
        raise LookupError("Link non trovato")
    rows = (db.query(PostShareAccess).filter(PostShareAccess.link_id == link.id)
            .order_by(PostShareAccess.at.desc()).limit(100).all())
    return [{"at": r.at.isoformat(), "ip": r.ip, "user_agent": r.user_agent} for r in rows]


def resolve(db: Session, token: str):
    """→ (link | None, motivo) — motivo: None | "not_found" | "expired" | "revoked"."""
    from app.models import PostShareLink
    if not token or len(token) > 100:
        return None, "not_found"
    link = db.query(PostShareLink).filter(PostShareLink.token_hash == _hash(token)).first()
    if not link:
        return None, "not_found"
    if link.revoked_at:
        return link, "revoked"
    if link.expires_at <= now_utc():
        return link, "expired"
    return link, None


def record_access(db: Session, link, *, ip: Optional[str], user_agent: Optional[str]) -> None:
    from app.models import PostShareAccess
    link.access_count = (link.access_count or 0) + 1
    link.last_access_at = now_utc()
    db.add(PostShareAccess(link_id=link.id, ip=ip, user_agent=(user_agent or "")[:255] or None))
    db.flush()


def public_board(db: Session, link, *, today: Optional[date] = None) -> dict:
    """Lavagna ridotta per chi non ha un account."""
    from app.services import post_board as pb
    today = today or date.today()
    data = pb.board(db, link.tenant_id, today - timedelta(weeks=link.weeks_back),
                    today + timedelta(weeks=link.weeks_ahead), include_idle=bool(link.project_ids),
                    show_quotes=False)
    allowed = set(link.project_ids or [])
    projects = []
    for p in data["projects"]:
        if allowed and p["id"] not in allowed:
            continue
        out = {k: p.get(k) for k in _PUBLIC_PROJECT_KEYS}
        out["work_type"] = (p.get("sheet") or {}).get("work_type")
        out["cells"] = {wk: {"text": c.get("text"), "tokens": [{"phase": t.get("phase"), "forecast": t.get("forecast")}
                                                                for t in c.get("tokens", [])]}
                        for wk, c in (p.get("cells") or {}).items() if c.get("tokens")}
        projects.append(out)
    return {"label": link.label, "weeks": data["weeks"], "today_week": data["today_week"],
            "expires_at": link.expires_at.isoformat(),
            "phases": [{"name": x["name"], "code": x["code"], "color": x["color"]} for x in data["phases"]],
            "projects": projects}
