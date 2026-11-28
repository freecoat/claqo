"""Amministrazione → Sicurezza — porting Frame MAM, fase 6 (v3.5.0-alpha.172.318).

Politica (inattività, durata sessione, account inutilizzati, ruoli con 2FA
obbligatoria), sessioni aperte con revoca, reimpostazione 2FA, revisione
degli account (CSV da firmare), registro accessi (CSV). Logica in
app/services/security.py.
"""
from __future__ import annotations

import csv
import io
import json
from datetime import datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, Response
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.context import current_tenant_id
from app.database import get_db
from app.models import Role, SecurityEvent, Tenant, User, UserSession
from app.services import security as sec
from app.services.rbac import has_permission, requires_permission

router = APIRouter(prefix="/admin/security", tags=["security_admin"])


def _tpl():
    from app.main import templates
    return templates


def _user_or_404(db: Session, user_id: int) -> User:
    u = db.query(User).filter(User.id == user_id, User.tenant_id == current_tenant_id()).first()
    if not u:
        raise HTTPException(404, "Utente non trovato")
    return u


@router.get("/", response_class=HTMLResponse)
async def security_page(request: Request, _: User = Depends(requires_permission("manage_users"))):
    return _tpl().TemplateResponse("pages/admin_security.html", {"request": request})


# ── Politica ─────────────────────────────────────────────────

@router.get("/api/policy")
async def get_policy(db: Session = Depends(get_db), _: User = Depends(requires_permission("manage_users"))):
    tid = current_tenant_id()
    pol = sec.get_policy(db, tid)
    db.commit()
    roles = db.query(Role).filter(Role.is_active == True, Role.tenant_id == tid).order_by(func.lower(Role.name)).all()  # noqa: E712
    counts = dict(db.query(User.role_id, func.count(User.id)).filter(
        User.tenant_id == tid, User.is_active == True).group_by(User.role_id).all())  # noqa: E712
    no_mfa = dict(db.query(User.role_id, func.count(User.id)).filter(
        User.tenant_id == tid, User.is_active == True, User.mfa_enabled == False  # noqa: E712
    ).group_by(User.role_id).all())
    return {"policy": pol, "limits": sec.LIMITS,
            "roles": [{"id": r.id, "name": r.name, "code": r.code, "mfa_required": bool(r.mfa_required),
                       "users": counts.get(r.id, 0), "users_without_mfa": no_mfa.get(r.id, 0)} for r in roles]}


@router.put("/api/policy")
async def put_policy(
    request: Request,
    idle_minutes: Optional[int] = Form(None),
    session_hours: Optional[int] = Form(None),
    inactive_days: Optional[int] = Form(None),
    mfa_roles_json: Optional[str] = Form(None),  # [role_id, ...] con 2FA obbligatoria
    db: Session = Depends(get_db),
    me: User = Depends(requires_permission("manage_settings_global")),
):
    tid = current_tenant_id()
    vals = {k: v for k, v in (("idle_minutes", idle_minutes), ("session_hours", session_hours),
                              ("inactive_days", inactive_days)) if v is not None}
    changes = []
    try:
        if vals:
            sec.set_policy(db, tid, vals)
            changes.append(", ".join(f"{k}={v}" for k, v in vals.items()))
    except ValueError as e:
        raise HTTPException(400, str(e))
    if mfa_roles_json is not None:
        try:
            ids = {int(x) for x in json.loads(mfa_roles_json)}
        except (ValueError, TypeError):
            raise HTTPException(400, "mfa_roles_json non valido")
        for r in db.query(Role).filter(Role.is_active == True, Role.tenant_id == tid).all():  # noqa: E712
            want = r.id in ids
            if bool(r.mfa_required) != want:
                r.mfa_required = want
                changes.append(f"2FA {'obbligatoria' if want else 'facoltativa'}: {r.name}")
    if changes:
        sec.log_event(db, "policy_changed", tenant_id=tid, user=me, request=request, actor=me,
                      detail="; ".join(changes)[:2000])
    db.commit()
    return await get_policy(db, me)


# ── Accesso con Google (v3.5.0-alpha.172.320) ────────────────

def _sso_payload(db: Session, tid: int) -> dict:
    from app.services import google_login as gl
    linked = db.query(func.count(User.id)).filter(User.tenant_id == tid, User.is_active == True,  # noqa: E712
                                                  User.google_sub.isnot(None)).scalar() or 0
    active = db.query(func.count(User.id)).filter(User.tenant_id == tid, User.is_active == True).scalar() or 0  # noqa: E712
    return {"sso": sec.get_sso(db, tid), "configured": gl.is_configured(), "redirect_uri": gl.redirect_uri(),
            "users_linked": linked, "users_active": active}


@router.get("/api/sso")
async def get_sso(db: Session = Depends(get_db), _: User = Depends(requires_permission("manage_users"))):
    return _sso_payload(db, current_tenant_id())


@router.put("/api/sso")
async def put_sso(
    request: Request,
    google_enabled: Optional[bool] = Form(None),
    google_domains: Optional[str] = Form(None),      # separati da virgola
    password_login: Optional[str] = Form(None),      # all | admins
    google_counts_as_2fa: Optional[bool] = Form(None),
    db: Session = Depends(get_db),
    me: User = Depends(requires_permission("manage_settings_global")),
):
    from app.services import google_login as gl
    tid = current_tenant_id()
    vals = {k: v for k, v in (("google_enabled", google_enabled), ("google_domains", google_domains),
                              ("password_login", password_login),
                              ("google_counts_as_2fa", google_counts_as_2fa)) if v is not None}
    if vals.get("google_enabled") and not gl.is_configured():
        raise HTTPException(400, "Client Google non configurato: GOOGLE_OAUTH_CLIENT_ID/SECRET nel .env")
    before = sec.get_sso(db, tid)
    try:
        after = sec.set_sso(db, tid, vals)
    except ValueError as e:
        raise HTTPException(400, str(e))
    changes = [f"{k}: {before[k]} → {after[k]}" for k in after if before.get(k) != after[k]]
    if changes:
        sec.log_event(db, "policy_changed", tenant_id=tid, user=me, request=request, actor=me,
                      detail=("Accesso con Google — " + "; ".join(changes))[:2000])
    db.commit()
    return _sso_payload(db, tid)


@router.post("/api/users/{user_id}/unlink-google")
async def unlink_google(user_id: int, request: Request, db: Session = Depends(get_db),
                        me: User = Depends(requires_permission("manage_users"))):
    """Scollega l'account Google (es. account sbagliato). Al prossimo accesso
    con Google si ricollega solo se l'email coincide."""
    u = _user_or_404(db, user_id)
    if u.google_sub:
        sec.log_event(db, "google_unlinked", tenant_id=u.tenant_id, user=u, email=u.google_email,
                      request=request, actor=me, method="google", detail="scollegato dall'amministratore")
    u.google_sub = u.google_email = u.google_linked_at = None
    db.commit()
    return {"ok": True}


# ── Directory Google Workspace (v3.5.0-alpha.172.321) ───────

@router.get("/api/directory")
async def get_directory(db: Session = Depends(get_db), _: User = Depends(requires_permission("manage_users"))):
    from app.services import google_directory as gd
    return gd.get_config(db, current_tenant_id())


@router.put("/api/directory")
async def put_directory(
    request: Request,
    admin_email: Optional[str] = Form(None),
    auto: Optional[bool] = Form(None),
    credentials: Optional[UploadFile] = File(None),
    remove_credentials: Optional[bool] = Form(None),
    group_roles_json: Optional[str] = Form(None),   # [{"group": "...", "role_id": n}, ...] in ordine
    db: Session = Depends(get_db),
    me: User = Depends(requires_permission("manage_settings_global")),
):
    from app.services import google_directory as gd
    tid = current_tenant_id()
    changes = []
    group_roles = None
    if group_roles_json is not None:
        try:
            group_roles = json.loads(group_roles_json)
        except ValueError:
            raise HTTPException(400, "group_roles_json non valido")
    try:
        if remove_credentials:
            gd.save_service_account(db, tid, None)
            changes.append("service account rimosso")
            auto = False
        elif credentials is not None and credentials.filename:
            raw = await credentials.read()
            if len(raw) > 64 * 1024:
                raise gd.DirectoryError("File troppo grande")
            gd.save_service_account(db, tid, raw.decode("utf-8", errors="replace"))
            changes.append("service account caricato")
        before = gd.get_config(db, tid)
        after = gd.set_config(db, tid, admin_email=admin_email, auto=auto, group_roles=group_roles)
        for k in ("admin_email", "auto", "group_roles"):
            if before[k] != after[k]:
                changes.append(f"{k}: {before[k]} → {after[k]}")
    except gd.DirectoryError as e:
        db.rollback()
        raise HTTPException(400, str(e))
    if changes:
        sec.log_event(db, "policy_changed", tenant_id=tid, user=me, request=request, actor=me,
                      detail=("Directory Google — " + "; ".join(changes))[:2000])
    db.commit()
    return gd.get_config(db, tid)


@router.post("/api/directory/preview")
async def preview_directory(db: Session = Depends(get_db), _: User = Depends(requires_permission("manage_users"))):
    """Legge la directory e mostra cosa cambierebbe, senza modificare nulla."""
    from app.services import google_directory as gd
    tid = current_tenant_id()
    try:
        directory = gd.fetch_directory(db, tid)
    except gd.DirectoryError as e:
        raise HTTPException(400, str(e))
    return gd.plan(db, tid, directory)


@router.post("/api/directory/apply")
async def apply_directory(request: Request, user_ids_json: str = Form("[]"),
                          role_user_ids_json: str = Form("[]"), db: Session = Depends(get_db),
                          me: User = Depends(requires_permission("manage_users"))):
    """Applica le scelte dell'amministratore dopo l'anteprima: disattivazioni
    e cambi di ruolo spuntati (rilegge la directory: si applica solo ciò che
    risulta ancora valido)."""
    from app.services import google_directory as gd
    try:
        ids = {int(x) for x in json.loads(user_ids_json)}
        role_ids = {int(x) for x in json.loads(role_user_ids_json)}
    except (ValueError, TypeError):
        raise HTTPException(400, "Elenco utenti non valido")
    if role_ids and not has_permission(me, "manage_roles") and not has_permission(me, "manage_settings_global"):
        raise HTTPException(403, "Per cambiare i ruoli serve il permesso di gestione ruoli")
    try:
        res = gd.run(db, current_tenant_id(), automatic=False, only_ids=ids, actor=me, request=request,
                     only_role_ids=role_ids)
    except gd.DirectoryError as e:
        raise HTTPException(400, str(e))
    return res


# ── Sessioni ─────────────────────────────────────────────────

@router.get("/api/sessions")
async def list_sessions(request: Request, db: Session = Depends(get_db),
                        _: User = Depends(requires_permission("manage_users"))):
    rows = sec.active_sessions(db, current_tenant_id())
    users = {u.id: u for u in db.query(User).filter(User.id.in_({s.user_id for s in rows})).all()} if rows else {}
    mine = getattr(request.state, "session_sid", None)
    return [{**sec.session_dict(s, users), "current": s.sid == mine} for s in rows]


@router.post("/api/sessions/{session_id}/revoke")
async def revoke_session(session_id: int, request: Request, db: Session = Depends(get_db),
                         me: User = Depends(requires_permission("manage_users"))):
    s = db.query(UserSession).filter(UserSession.id == session_id,
                                     UserSession.tenant_id == current_tenant_id()).first()
    if not s:
        raise HTTPException(404, "Sessione non trovata")
    sec.revoke(db, s, "admin")
    u = db.get(User, s.user_id)
    sec.log_event(db, "session_revoked", tenant_id=s.tenant_id, user=u, request=request, actor=me,
                  detail=f"sessione {s.id} ({s.ip or '?'})")
    db.commit()
    return {"ok": True}


@router.post("/api/users/{user_id}/revoke-sessions")
async def revoke_user(user_id: int, request: Request, db: Session = Depends(get_db),
                      me: User = Depends(requires_permission("manage_users"))):
    u = _user_or_404(db, user_id)
    n = sec.revoke_user_sessions(db, u.id, "admin",
                                 except_sid=getattr(request.state, "session_sid", None) if u.id == me.id else None)
    sec.log_event(db, "session_revoked", tenant_id=u.tenant_id, user=u, request=request, actor=me,
                  detail=f"chiuse tutte le sessioni ({n})")
    db.commit()
    return {"ok": True, "revoked": n}


@router.post("/api/users/{user_id}/reset-mfa")
async def reset_mfa(user_id: int, request: Request, db: Session = Depends(get_db),
                    me: User = Depends(requires_permission("manage_users"))):
    """Telefono perso/cambiato: azzera la 2FA. Al prossimo accesso l'utente
    la riconfigura (obbligatoria se il ruolo la richiede). Sessioni chiuse."""
    u = _user_or_404(db, user_id)
    u.mfa_secret_encrypted = None
    u.mfa_enabled = False
    u.mfa_enabled_at = None
    u.mfa_last_step = None
    sec.revoke_user_sessions(db, u.id, "admin")
    sec.log_event(db, "mfa_reset", tenant_id=u.tenant_id, user=u, request=request, actor=me)
    db.commit()
    return {"ok": True}


# ── Revisione account ────────────────────────────────────────

@router.get("/api/review")
async def review(db: Session = Depends(get_db), _: User = Depends(requires_permission("manage_users"))):
    rows = sec.account_review(db, current_tenant_id())
    db.commit()
    return rows


@router.get("/api/review.csv")
async def review_csv(request: Request, db: Session = Depends(get_db),
                     me: User = Depends(requires_permission("manage_users"))):
    tid = current_tenant_id()
    rows = sec.account_review(db, tid)
    t = db.get(Tenant, tid)
    sec.log_event(db, "account_review_export", tenant_id=tid, user=me, request=request, actor=me,
                  detail=f"{len(rows)} account")
    db.commit()
    body = sec.account_review_csv(rows, (t.legal_name or t.name) if t else "")
    fname = f"revisione-account-{sec._now():%Y%m%d}.csv"
    return Response(content=body.encode("utf-8"), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{fname}"'})


@router.post("/api/run-inactive")
async def run_inactive(db: Session = Depends(get_db),
                       _: User = Depends(requires_permission("manage_settings_global"))):
    ids = sec.disable_inactive_accounts(db, current_tenant_id())
    return {"disabled": len(ids)}


# ── Registro accessi ─────────────────────────────────────────

def _events_query(db: Session, kind: Optional[str], user_id: Optional[int], q: Optional[str],
                  days: Optional[int]):
    qry = db.query(SecurityEvent).filter(SecurityEvent.tenant_id == current_tenant_id())
    if kind:
        kinds = [k for k in kind.split(",") if k]
        bad = [k for k in kinds if k not in sec.EVENT_KINDS]
        if bad:
            raise HTTPException(400, f"Tipo non valido: {bad[0]}")
        qry = qry.filter(SecurityEvent.kind.in_(kinds))
    if user_id:
        qry = qry.filter(SecurityEvent.user_id == user_id)
    if q:
        like = f"%{q.strip()}%"
        qry = qry.filter(or_(SecurityEvent.email.ilike(like), SecurityEvent.ip.ilike(like),
                             SecurityEvent.detail.ilike(like)))
    if days:
        qry = qry.filter(SecurityEvent.created_at >= sec._now() - timedelta(days=max(1, min(days, 400))))
    return qry.order_by(SecurityEvent.created_at.desc(), SecurityEvent.id.desc())


@router.get("/api/events")
async def events(kind: Optional[str] = None, user_id: Optional[int] = None, q: Optional[str] = None,
                 days: Optional[int] = 30, limit: int = 500, db: Session = Depends(get_db),
                 _: User = Depends(requires_permission("manage_users"))):
    rows = _events_query(db, kind, user_id, q, days).limit(max(1, min(limit, 5000))).all()
    return [sec.event_dict(e) for e in rows]


@router.get("/api/events.csv")
async def events_csv(kind: Optional[str] = None, user_id: Optional[int] = None, q: Optional[str] = None,
                     days: Optional[int] = 90, db: Session = Depends(get_db),
                     _: User = Depends(requires_permission("manage_users"))):
    rows = _events_query(db, kind, user_id, q, days).limit(100000).all()
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(["Data e ora (UTC)", "Evento", "Email", "IP", "Metodo", "Dettaglio", "Browser"])

    def safe(v):
        s = "" if v is None else str(v)
        return "'" + s if s[:1] in ("=", "+", "-", "@") else s
    for e in rows:
        w.writerow([safe(x) for x in (e.created_at.strftime("%Y-%m-%d %H:%M:%S"), e.kind, e.email, e.ip,
                                      e.method, e.detail, e.user_agent)])
    return Response(content=("﻿" + buf.getvalue()).encode("utf-8"), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="registro-accessi-{sec._now():%Y%m%d}.csv"'})
