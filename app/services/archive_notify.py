"""Notifiche dell'archivio supporti, "Segui" e email riassuntiva —
porting Frame MAM, fase 5 (v3.5.0-alpha.172.317).

Regole (dal MAM, adattate ai ruoli Claqo):
- staff dell'archivio = permesso `manage_assets` (manager, producer, admin).
- Bolle da firmare e copie con errore: solo staff.
- Chi segue una produzione (client), un progetto o un supporto riceve
  ingressi, uscite, bolle firmate, "da riconsegnare" e spostamenti di ciò che
  segue, anche se non è staff.
- Spostamenti: solo per ciò che si segue.
- "Solo ciò che seguo": lo staff non riceve gli eventi di cose non seguite
  (tranne le copie con errore).
- Per ogni tipo l'utente sceglie: nella piattaforma (app), email, avviso sul
  dispositivo (notifica del browser a piattaforma aperta).
- L'email contiene solo il numero di notifiche nuove e il collegamento:
  nessun nome di progetto o contenuto esce dalla piattaforma (TPN).
- L'autore dell'azione non riceve la notifica di ciò che ha fatto lui
  (tranne bolla da firmare e copie con errore, che restano promemoria).
"""
from __future__ import annotations

import logging
import os
from datetime import timedelta
from typing import Callable, Iterable, Optional

from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from app.models import (
    Client, EntityFollow, Notification, NotificationPreference, PhysicalAsset, Project, User,
)
from app.services.clock import now_utc

log = logging.getLogger(__name__)

# kind → (titolo, descrizione, solo staff)
KINDS: dict[str, tuple[str, str, bool]] = {
    "archive_note_to_sign": ("Bolle da firmare", "Una bolla nuova aspetta le firme", True),
    "archive_in": ("Materiali entrati", "Registrato un ingresso (una notifica per bolla)", False),
    "archive_out": ("Materiali usciti", "Registrata un'uscita (una notifica per bolla)", False),
    "archive_note_signed": ("Bolle firmate", "Una bolla è stata firmata e sigillata", False),
    "archive_to_return": ("Supporti da riconsegnare", "Un supporto è segnato da riconsegnare", False),
    "archive_move": ("Spostamenti", "Un supporto che segui cambia location", False),
    "archive_copy_error": ("Copie con errore", "Un report di copia segnala un errore di verifica", True),
}
CHANNELS = ("app", "email", "device")
FOLLOW_TYPES = ("client", "project", "asset")
# Valori predefiniti del canale "nella piattaforma". Lo staff riceve gli eventi
# di tutto l'archivio (ingressi/uscite/firme spenti di default: troppo rumore);
# chi non è staff riceve solo ciò che segue, quindi lì è tutto acceso.
STAFF_DEFAULT_ON = {"archive_note_to_sign", "archive_copy_error", "archive_to_return", "archive_move"}
FOLLOW_DEFAULT_ON = {"archive_in", "archive_out", "archive_note_signed", "archive_to_return", "archive_move"}
ACTOR_INCLUDED = {"archive_note_to_sign", "archive_copy_error"}
DIGEST_MAX_AGE_DAYS = 7


def is_staff(user: User) -> bool:
    from app.services.rbac import has_permission
    return has_permission(user, "manage_assets")


def kinds_for(user: User) -> list[str]:
    staff = is_staff(user)
    return [k for k, (_, _, staff_only) in KINDS.items() if staff or not staff_only]


def defaults(kind: str, *, staff: bool) -> dict:
    app = kind in (STAFF_DEFAULT_ON if staff else FOLLOW_DEFAULT_ON)
    return {"app": bool(app), "email": False, "device": False}


def get_pref(db: Session, user: User) -> Optional[NotificationPreference]:
    return db.query(NotificationPreference).filter(NotificationPreference.user_id == user.id).first()


def channel_cfg(pref: Optional[NotificationPreference], kind: str, *, staff: bool) -> dict:
    cfg = defaults(kind, staff=staff)
    over = ((pref.types or {}) if pref else {}).get(kind) or {}
    for ch in CHANNELS:
        if isinstance(over.get(ch), bool):
            cfg[ch] = over[ch]
    return cfg


# ── Segui ────────────────────────────────────────────────────

def _target_exists(db: Session, tid: int, target_type: str, target_id: int) -> Optional[str]:
    if target_type == "client":
        o = db.query(Client).filter(Client.id == target_id, Client.tenant_id == tid).first()
        return o.name if o else None
    if target_type == "project":
        o = db.query(Project).filter(Project.id == target_id, Project.tenant_id == tid).first()
        return f"{o.code} — {o.title}" if o else None
    if target_type == "asset":
        o = db.query(PhysicalAsset).filter(PhysicalAsset.id == target_id, PhysicalAsset.tenant_id == tid,
                                           PhysicalAsset.deleted_at.is_(None)).first()
        return (o.volume or o.label) if o else None
    return None


def _can_see_client(user: User) -> bool:
    from app.services.rbac import has_any
    return has_any(user, "view_clients", "view_finance")


def _can_see_project(db: Session, user: User, project_id: Optional[int]) -> bool:
    from app.services.project_access import user_can_access_project
    return bool(project_id) and user_can_access_project(user, project_id, db)


def can_follow(db: Session, user: User, tid: int, target_type: str, target_id: int) -> bool:
    """Si segue solo ciò che si può vedere (TPN): lo staff dell'archivio vede
    tutto l'archivio; gli altri servono i permessi/grant del progetto o del
    cliente. Falso anche se l'elemento non esiste o è di un altro tenant."""
    if not _target_exists(db, tid, target_type, target_id):
        return False
    if is_staff(user):
        return True
    if target_type == "client":
        return _can_see_client(user)
    if target_type == "project":
        return _can_see_project(db, user, target_id)
    a = db.get(PhysicalAsset, target_id)
    return a.project_id is None or _can_see_project(db, user, a.project_id)


def _event_visible(db: Session, user: User, client_id, project_id) -> bool:
    """Per chi non è staff: l'evento si consegna solo se può ancora vedere il
    progetto (o, senza progetto, il cliente). Un grant revocato ferma le notifiche."""
    if project_id:
        return _can_see_project(db, user, project_id)
    if client_id:
        return _can_see_client(user)
    return True


def is_following(db: Session, user: User, target_type: str, target_id: int) -> bool:
    return db.query(EntityFollow.id).filter(
        EntityFollow.user_id == user.id, EntityFollow.target_type == target_type,
        EntityFollow.target_id == target_id).first() is not None


def set_follow(db: Session, user: User, tid: int, target_type: str, target_id: int, on: bool) -> bool:
    """Ritorna lo stato finale. Il chiamante fa commit."""
    if target_type not in FOLLOW_TYPES:
        raise ValueError("Tipo non valido")
    f = db.query(EntityFollow).filter(EntityFollow.user_id == user.id, EntityFollow.target_type == target_type,
                                      EntityFollow.target_id == target_id).first()
    if on and not f:
        if not can_follow(db, user, tid, target_type, target_id):
            raise LookupError("Elemento non trovato")  # 404: non rivela l'esistenza
        db.add(EntityFollow(tenant_id=tid, user_id=user.id, target_type=target_type, target_id=target_id))
    elif not on and f:
        db.delete(f)
    return on


def follows_list(db: Session, user: User, tid: int) -> list[dict]:
    rows = db.query(EntityFollow).filter(EntityFollow.user_id == user.id, EntityFollow.tenant_id == tid) \
        .order_by(EntityFollow.target_type, EntityFollow.created_at).all()
    out = []
    for f in rows:
        if not can_follow(db, user, tid, f.target_type, f.target_id):
            # sparito o non più visibile: non ne mostro il nome
            out.append({"type": f.target_type, "id": f.target_id, "name": f"#{f.target_id}", "missing": True})
            continue
        out.append({"type": f.target_type, "id": f.target_id,
                    "name": _target_exists(db, tid, f.target_type, f.target_id), "missing": False})
    return out


# ── Emissione ────────────────────────────────────────────────

def _followers(db: Session, tid: int, client_id, project_id, asset_ids) -> set[int]:
    conds = []
    if client_id:
        conds.append(and_(EntityFollow.target_type == "client", EntityFollow.target_id == client_id))
    if project_id:
        conds.append(and_(EntityFollow.target_type == "project", EntityFollow.target_id == project_id))
    ids = [int(a) for a in (asset_ids or []) if a]
    if ids:
        conds.append(and_(EntityFollow.target_type == "asset", EntityFollow.target_id.in_(ids)))
    if not conds:
        return set()
    return {u for (u,) in db.query(EntityFollow.user_id).filter(EntityFollow.tenant_id == tid, or_(*conds)).all()}


def emit(
    db: Session,
    *,
    tenant_id: int,
    kind: str,
    title: str,
    body: Optional[str] = None,
    link: Optional[str] = None,
    client_id: Optional[int] = None,
    project_id: Optional[int] = None,
    asset_ids: Optional[Iterable[int]] = None,
    actor_user_id: Optional[int] = None,
    severity: str = "info",
) -> list[Notification]:
    """Crea le notifiche per i destinatari giusti (senza commit). Non solleva
    mai: un problema nelle notifiche non deve bloccare bolle/spostamenti."""
    if kind not in KINDS:
        raise ValueError(f"kind sconosciuto: {kind}")
    try:
        return _emit(db, tenant_id=tenant_id, kind=kind, title=title, body=body, link=link,
                     client_id=client_id, project_id=project_id, asset_ids=list(asset_ids or []),
                     actor_user_id=actor_user_id, severity=severity)
    except Exception:  # pragma: no cover — difensivo
        log.exception("archive_notify.emit %s fallita", kind)
        return []


def _emit(db, *, tenant_id, kind, title, body, link, client_id, project_id, asset_ids,
          actor_user_id, severity) -> list[Notification]:
    staff_only = KINDS[kind][2]
    followers = _followers(db, tenant_id, client_id, project_id, asset_ids)
    users = db.query(User).filter(User.tenant_id == tenant_id, User.is_active == True).all()  # noqa: E712
    prefs = {p.user_id: p for p in db.query(NotificationPreference).filter(
        NotificationPreference.user_id.in_([u.id for u in users])).all()} if users else {}
    out = []
    for u in users:
        if actor_user_id and u.id == actor_user_id and kind not in ACTOR_INCLUDED:
            continue
        staff = is_staff(u)
        follows = u.id in followers
        if staff_only and not staff:
            continue
        if not staff and not follows:
            continue
        if not staff and not _event_visible(db, u, client_id, project_id):
            continue
        if kind == "archive_move" and not follows:
            continue
        pref = prefs.get(u.id)
        if staff and pref and pref.only_followed and kind != "archive_copy_error" and not follows:
            continue
        cfg = channel_cfg(pref, kind, staff=staff)
        if not (cfg["app"] or cfg["email"]):
            continue
        n = Notification(
            tenant_id=tenant_id, user_id=u.id, actor_user_id=actor_user_id, kind=kind,
            severity=severity, title=title[:255], body=body, link=link,
            payload={"device": bool(cfg["device"] and cfg["app"]), "followed": follows},
            is_archived=not cfg["app"],    # solo email: non compare nella campanella
            email_pending=bool(cfg["email"]),
        )
        db.add(n)
        out.append(n)
    return out


# ── Eventi dell'archivio ─────────────────────────────────────

def _note_ctx(db: Session, note) -> tuple[str, dict]:
    client = db.get(Client, note.client_id) if note.client_id else None
    proj = db.get(Project, note.project_id) if note.project_id else None
    who = " · ".join(x for x in (client.name if client else None, proj.code if proj else None) if x)
    ctx = {"client_id": note.client_id, "project_id": note.project_id,
           "asset_ids": [l.physical_asset_id for l in note.lines if l.physical_asset_id],
           "link": f"/physical-assets/delivery-notes/{note.id}", "tenant_id": note.tenant_id}
    return who, ctx


def note_created(db: Session, note, actor_user_id: Optional[int]) -> None:
    who, ctx = _note_ctx(db, note)
    n_lines = len(note.lines)
    mat = f"{n_lines} {'materiale' if n_lines == 1 else 'materiali'}"
    common = dict(tenant_id=ctx["tenant_id"], link=ctx["link"], client_id=ctx["client_id"],
                  project_id=ctx["project_id"], asset_ids=ctx["asset_ids"], actor_user_id=actor_user_id)
    emit(db, kind="archive_note_to_sign", title=f"Bolla {note.number} da firmare",
         body=" · ".join(x for x in (who, mat) if x), severity="action_required", **common)
    inbound = note.direction == "in"
    emit(db, kind="archive_in" if inbound else "archive_out",
         title=f"{'Ingresso' if inbound else 'Uscita'} {note.number}: {mat}", body=who or None, **common)


def note_signed(db: Session, note, actor_user_id: Optional[int]) -> None:
    who, ctx = _note_ctx(db, note)
    emit(db, kind="archive_note_signed", tenant_id=ctx["tenant_id"], title=f"Bolla {note.number} firmata",
         body=who or None, link=ctx["link"], client_id=ctx["client_id"], project_id=ctx["project_id"],
         asset_ids=ctx["asset_ids"], actor_user_id=actor_user_id)


def _emit_assets(db: Session, assets: list, *, kind: str, title: str, body: Optional[str], link: str,
                 actor_user_id: Optional[int]) -> None:
    """Un evento su più supporti di progetti diversi: una notifica per gruppo
    progetto (così chi segue un progetto/produzione la riceve)."""
    if not assets:
        return
    groups: dict = {}
    for a in assets:
        groups.setdefault(a.project_id, []).append(a)
    cl = {p.id: p.client_id for p in db.query(Project).filter(
        Project.id.in_([p for p in groups if p])).all()} if any(groups) else {}
    seen_users: set[int] = set()
    for pid, items in groups.items():
        made = emit(db, kind=kind, tenant_id=items[0].tenant_id, title=title, body=body, link=link,
                    client_id=cl.get(pid), project_id=pid, asset_ids=[a.id for a in items],
                    actor_user_id=actor_user_id)
        # stesso utente in più gruppi: tiene solo la prima notifica
        for n in made:
            if n.user_id in seen_users:
                db.expunge(n)
            seen_users.add(n.user_id)


def assets_moved(db: Session, assets: list, location_name: Optional[str], actor_user_id: Optional[int]) -> None:
    if not assets:
        return
    dest = location_name or "da assegnare"
    if len(assets) == 1:
        a = assets[0]
        title = f"{a.volume or a.label} spostato in {dest}"
        link = f"/physical-assets/?open={a.id}"
    else:
        title = f"{len(assets)} supporti spostati in {dest}"
        link = "/physical-assets/board"
    _emit_assets(db, assets, kind="archive_move", title=title, body=None, link=link, actor_user_id=actor_user_id)


def asset_to_return(db: Session, asset, actor_user_id: Optional[int]) -> None:
    _emit_assets(db, [asset], kind="archive_to_return",
                 title=f"{asset.volume or asset.label} da riconsegnare", body=asset.label,
                 link=f"/physical-assets/?open={asset.id}", actor_user_id=actor_user_id)


def copies_with_error(db: Session, tenant_id: int, copies: list, actor_user_id: Optional[int]) -> None:
    bad = [c for c in copies if c.verification == "error"]
    if not bad:
        return
    c = bad[0]
    title = (f"Copia con errore: {c.job_name or c.destination or c.source or '#' + str(c.id)}"
             if len(bad) == 1 else f"{len(bad)} copie con errore di verifica")
    link = f"/physical-assets/copies/?copy={c.id}" if len(bad) == 1 else "/physical-assets/copies/"
    aids = {x for cp in bad for x in (cp.source_asset_id, cp.dest_asset_id) if x}
    pids = {cp.project_id for cp in bad if cp.project_id}
    emit(db, kind="archive_copy_error", tenant_id=tenant_id, title=title, link=link, severity="alert",
         project_id=next(iter(pids)) if len(pids) == 1 else None, asset_ids=aids, actor_user_id=actor_user_id)


# ── Email riassuntiva ────────────────────────────────────────

def smtp_configured() -> bool:
    return bool(os.environ.get("SMTP_HOST", "").strip() and
                (os.environ.get("SMTP_FROM", "").strip() or os.environ.get("SMTP_USER", "").strip()))


def _smtp_send(to: str, subject: str, text: str) -> None:
    import smtplib
    from email.message import EmailMessage
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = os.environ.get("SMTP_FROM", "").strip() or os.environ.get("SMTP_USER", "").strip()
    msg["To"] = to
    msg.set_content(text)
    host = os.environ["SMTP_HOST"].strip()
    port = int(os.environ.get("SMTP_PORT", "587"))
    user = os.environ.get("SMTP_USER", "").strip()
    if port == 465:
        with smtplib.SMTP_SSL(host, port, timeout=20) as s:
            if user:
                s.login(user, os.environ.get("SMTP_PASS", ""))
            s.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=20) as s:
            if os.environ.get("SMTP_USE_TLS", "1") == "1":
                s.starttls()
            if user:
                s.login(user, os.environ.get("SMTP_PASS", ""))
            s.send_message(msg)


def base_url() -> str:
    return (os.environ.get("APP_BASE_URL") or "http://localhost:8000").rstrip("/")


def send_email_digests(db: Session, *, sender: Optional[Callable[[str, str, str], None]] = None) -> dict:
    """Un'email per utente con il numero di notifiche nuove (solo conteggio e
    link). Le notifiche più vecchie di 7 giorni non vengono più inviate.
    Commit incluso. `sender` iniettabile (test); senza sender serve SMTP."""
    if sender is None:
        if not smtp_configured():
            return {"sent": 0, "skipped": "smtp_not_configured"}
        sender = _smtp_send
    now = now_utc()
    cutoff = now - timedelta(days=DIGEST_MAX_AGE_DAYS)
    stale = db.query(Notification).filter(Notification.email_pending == True,  # noqa: E712
                                          Notification.emailed_at.is_(None),
                                          Notification.created_at < cutoff).all()
    for n in stale:
        n.email_pending = False
    db.flush()  # la sessione può avere autoflush=False: le scadute non devono rientrare sotto
    rows = db.query(Notification).filter(Notification.email_pending == True,  # noqa: E712
                                         Notification.emailed_at.is_(None)).all()
    by_user: dict[int, list[Notification]] = {}
    for n in rows:
        by_user.setdefault(n.user_id, []).append(n)
    sent, failed = 0, 0
    url = base_url()
    for uid, items in by_user.items():
        u = db.get(User, uid)
        if not u or not u.is_active or not u.email or "@" not in u.email:
            for n in items:
                n.email_pending = False
            continue
        k = len(items)
        subject = f"Claqo: {k} {'notifica nuova' if k == 1 else 'notifiche nuove'}"
        text = (f"Ciao {u.full_name or ''},\n\n"
                f"hai {k} {'notifica nuova' if k == 1 else 'notifiche nuove'} sull'archivio in Claqo.\n"
                f"Aprile qui: {url}/notifications/\n\n"
                "Per scelta, questa email non contiene dettagli: li trovi solo dentro la piattaforma.\n"
                f"Puoi cambiare cosa ricevere via email da: {url}/notifications/?tab=prefs\n")
        try:
            sender(u.email, subject, text)
        except Exception as e:
            log.warning("email notifiche a utente %s fallita: %s", uid, e)
            failed += 1
            continue  # resta in coda, riprova al giro dopo
        for n in items:
            n.emailed_at = now
            n.email_pending = False
        sent += 1
    db.commit()
    return {"sent": sent, "failed": failed, "expired": len(stale)}
