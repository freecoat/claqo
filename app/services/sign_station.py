"""Postazione firma su tablet — porting Frame MAM, fase 8 (v3.5.0-alpha.172.319).

Flusso:
1. L'admin crea una postazione (nome) e ottiene un codice di abbinamento
   (8 caratteri, 15 minuti).
2. Sul tablet si apre /public/sign-station/ (aggiunta alla schermata Home),
   si scrive il codice e si consentono le notifiche: il tablet riceve un token
   di dispositivo (in DB solo l'hash SHA-256) e registra la sottoscrizione push.
3. Dalla bolla il personale preme "Invia alla postazione firma": nasce una
   SignRequest (15 min, una sola in attesa per postazione) e parte una notifica
   push. Il tocco sulla notifica apre la pagina di firma della bolla.
4. Il tablet, con il suo token, vede solo i dati della bolla di quella
   richiesta e può aggiungere solo la firma del cliente.

Il tablet non ha un account Claqo né una sessione: niente eccezioni alla
politica di inattività della fase 6.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import secrets
from datetime import timedelta
from typing import Optional

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.models import AppSecret, DeliveryNote, SignRequest, SignStation
from app.services.clock import now_utc

logger = logging.getLogger(__name__)

REQUEST_TTL = timedelta(minutes=15)
PAIR_CODE_TTL = timedelta(minutes=15)
PAIR_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"   # niente 0/O/1/I
PAIR_CODE_LEN = 8
STATION_PARTY = "client"                               # decisione Matteo: solo firma cliente
SEEN_WRITE_EVERY = timedelta(seconds=60)


def _sha(v: str) -> str:
    return hashlib.sha256(v.encode("utf-8")).hexdigest()


def normalize_code(code: str) -> str:
    return "".join(ch for ch in (code or "").upper() if ch.isalnum())


# ── Chiavi VAPID (generate una volta, cifrate in app_secrets) ───────────

_VAPID_KEY = "vapid_private_pem"
_vapid_cache: dict = {}


def _vapid(db: Session):
    from py_vapid import Vapid02
    if "v" in _vapid_cache:
        return _vapid_cache["v"]
    from app.services.crypto import decrypt_secret, encrypt_secret
    row = db.get(AppSecret, _VAPID_KEY)
    pem = decrypt_secret(row.value_enc) if row else None
    if pem:
        v = Vapid02.from_pem(pem.encode("ascii"))
    else:
        v = Vapid02()
        v.generate_keys()
        pem = v.private_pem().decode("ascii")
        if row:
            row.value_enc = encrypt_secret(pem)   # chiave Fernet cambiata: rigenera
        else:
            db.add(AppSecret(key=_VAPID_KEY, value_enc=encrypt_secret(pem)))
        db.flush()
    _vapid_cache["v"] = v
    return v


def vapid_public_key(db: Session) -> str:
    from cryptography.hazmat.primitives import serialization
    from py_vapid.utils import b64urlencode
    pub = _vapid(db).public_key.public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return b64urlencode(pub)


def _vapid_subject() -> str:
    base = (os.environ.get("APP_BASE_URL") or "").strip().rstrip("/")
    if base.startswith("https://"):
        return base
    return os.environ.get("VAPID_SUBJECT") or "mailto:archivio@localhost"


def send_push(db: Session, station: SignStation, payload: dict) -> bool:
    """Invia una notifica al tablet. False (con push_error) se non riesce;
    410/404 = sottoscrizione scaduta → va rifatto l'abbinamento notifiche."""
    sub = station.push_subscription
    if not sub or not _push_host_allowed(str(sub.get("endpoint") or "")):
        station.push_error = "Notifiche non attive sul tablet"
        return False
    try:
        from pywebpush import WebPushException, webpush
    except ImportError:  # pragma: no cover - dipendenza mancante
        station.push_error = "pywebpush non installato"
        return False
    try:
        webpush(subscription_info=sub, data=json.dumps(payload), vapid_private_key=_vapid(db),
                vapid_claims={"sub": _vapid_subject()}, ttl=int(REQUEST_TTL.total_seconds()),
                timeout=8)
        station.push_error = None
        return True
    except WebPushException as e:
        code = getattr(getattr(e, "response", None), "status_code", None)
        if code in (404, 410):
            station.push_subscription = None
            station.push_error = "Notifiche scadute sul tablet: riattivarle dalla postazione"
        else:
            station.push_error = "Invio notifica non riuscito"
        logger.warning("[sign-station] push %s fallita: %s", station.id, e)
        return False
    except Exception as e:  # rete, timeout
        station.push_error = "Invio notifica non riuscito (rete)"
        logger.warning("[sign-station] push %s fallita: %s", station.id, e)
        return False


# ── Postazioni (lato admin) ─────────────────────────────────────────────

def new_pair_code(station: SignStation) -> str:
    code = "".join(secrets.choice(PAIR_ALPHABET) for _ in range(PAIR_CODE_LEN))
    station.pair_code_hash = _sha(code)
    station.pair_code_expires_at = now_utc() + PAIR_CODE_TTL
    return code


def station_dict(s: SignStation, *, admin: bool = False) -> dict:
    d = {"id": s.id, "name": s.name, "is_active": s.is_active,
         "paired": bool(s.token_hash), "push_ok": bool(s.push_subscription) and not s.push_error}
    if not admin:
        # α.172.356 — logo dell'azienda a cui appartiene la postazione (il tablet
        # non ha sessione: il tenant giusto è quello della postazione).
        from sqlalchemy.orm import object_session
        from app.services.branding import ui_branding
        sess = object_session(s)
        if sess is not None:
            b = ui_branding(sess, s.tenant_id)
            d["brand"] = {"name": b["name"], "logo_url": b["logo_url"]}
    if admin:
        d.update({
            "push_error": s.push_error, "device": s.device,
            "paired_at": _iso(s.paired_at), "last_seen_at": _iso(s.last_seen_at),
            "pair_code_expires_at": _iso(s.pair_code_expires_at)
            if s.pair_code_hash and s.pair_code_expires_at and s.pair_code_expires_at > now_utc() else None,
        })
    return d


def _iso(v) -> Optional[str]:
    return v.isoformat() + "Z" if v else None


def get_station(db: Session, tenant_id: int, station_id: int) -> SignStation:
    s = db.query(SignStation).filter(SignStation.id == station_id,
                                     SignStation.tenant_id == tenant_id).first()
    if not s:
        raise HTTPException(404, "Postazione non trovata")
    return s


# ── Abbinamento e token (lato tablet) ───────────────────────────────────

def pair(db: Session, tenant_id: Optional[int], code: str, subscription: Optional[dict],
         device: Optional[str]) -> tuple[SignStation, str]:
    c = normalize_code(code)
    if len(c) != PAIR_CODE_LEN:
        raise HTTPException(400, "Codice non valido")
    q = db.query(SignStation).filter(SignStation.pair_code_hash == _sha(c),
                                     SignStation.is_active == True)  # noqa: E712
    if tenant_id is not None:
        q = q.filter(SignStation.tenant_id == tenant_id)
    s = q.first()
    if not s or not s.pair_code_expires_at or s.pair_code_expires_at < now_utc():
        raise HTTPException(400, "Codice non valido o scaduto: generane uno nuovo")
    token = secrets.token_urlsafe(32)
    s.token_hash = _sha(token)          # un nuovo abbinamento sostituisce il tablet precedente
    s.pair_code_hash = None
    s.pair_code_expires_at = None
    s.paired_at = s.last_seen_at = now_utc()
    s.device = (device or "")[:200] or None
    set_subscription(s, subscription)
    _cancel_pending(db, s)
    return s, token


# Il server invia richieste HTTP all'endpoint della sottoscrizione: solo i
# servizi push dei browser, mai un host scelto da chi abbina il tablet (SSRF).
PUSH_HOSTS = ("web.push.apple.com", "fcm.googleapis.com", "android.googleapis.com",
              "updates.push.services.mozilla.com", "notify.windows.com")


def _push_host_allowed(endpoint: str) -> bool:
    from urllib.parse import urlparse
    try:
        u = urlparse(endpoint)
    except ValueError:
        return False
    host = (u.hostname or "").rstrip(".").lower()
    if u.scheme != "https" or not host or u.port not in (None, 443) or u.username or u.password:
        return False
    return any(host == h or host.endswith("." + h) for h in PUSH_HOSTS)


def set_subscription(s: SignStation, subscription: Optional[dict]) -> None:
    if subscription is None:
        return
    if (not isinstance(subscription, dict) or not _push_host_allowed(str(subscription.get("endpoint", "")))
            or not isinstance(subscription.get("keys"), dict)
            or not subscription["keys"].get("p256dh") or not subscription["keys"].get("auth")):
        raise HTTPException(400, "Sottoscrizione notifiche non valida")
    s.push_subscription = {"endpoint": subscription["endpoint"][:1000],
                           "keys": {"p256dh": str(subscription["keys"]["p256dh"])[:200],
                                    "auth": str(subscription["keys"]["auth"])[:100]}}
    s.push_error = None


def station_from_token(db: Session, token: Optional[str], tenant_id: Optional[int]) -> SignStation:
    if not token or len(token) > 200:
        raise HTTPException(401, "Postazione non abbinata")
    s = db.query(SignStation).filter(SignStation.token_hash == _sha(token)).first()
    if not s or not s.is_active or (tenant_id is not None and s.tenant_id != tenant_id):
        raise HTTPException(401, "Postazione non abbinata o disattivata")
    now = now_utc()
    if not s.last_seen_at or now - s.last_seen_at >= SEEN_WRITE_EVERY:
        s.last_seen_at = now
    return s


# ── Richieste di firma ──────────────────────────────────────────────────

def effective_status(r: SignRequest) -> str:
    if r.status == "pending" and r.expires_at < now_utc():
        return "expired"
    return r.status


def _cancel_pending(db: Session, station: SignStation, *, note_id: Optional[int] = None) -> None:
    q = db.query(SignRequest).filter(SignRequest.status == "pending")
    q = q.filter(SignRequest.note_id == note_id) if note_id is not None \
        else q.filter(SignRequest.station_id == station.id)
    for r in q.all():
        r.status = "cancelled"
        r.closed_at = now_utc()


def _assert_signable(n: DeliveryNote) -> None:
    if n.is_cancelled:
        raise HTTPException(409, f"La bolla {n.number} è annullata")
    if n.is_signed:
        raise HTTPException(409, f"La bolla {n.number} è già firmata")
    if any(s.party == STATION_PARTY for s in n.signatures):
        raise HTTPException(409, "Il cliente ha già firmato questa bolla")


def create_request(db: Session, n: DeliveryNote, station: SignStation, user) -> SignRequest:
    _assert_signable(n)
    if not station.is_active or not station.token_hash:
        raise HTTPException(409, "Postazione non abbinata o disattivata")
    # una sola richiesta in attesa per postazione e per bolla
    _cancel_pending(db, station)
    _cancel_pending(db, station, note_id=n.id)
    now = now_utc()
    r = SignRequest(tenant_id=n.tenant_id, note_id=n.id, station_id=station.id, party=STATION_PARTY,
                    status="pending", created_by_user_id=getattr(user, "id", None),
                    created_by_name=(getattr(user, "full_name", None) or getattr(user, "email", None) or "")[:160] or None,
                    created_at=now, expires_at=now + REQUEST_TTL)
    db.add(r)
    db.flush()
    r.push_sent = send_push(db, station, {
        "title": f"Bolla {n.number} da firmare",
        "body": (n.recipient or {}).get("name") or "",
        "url": f"/public/sign-station/?r={r.id}",
        "tag": "claqo-sign",
    })
    return r


def request_dict(r: SignRequest, station: Optional[SignStation] = None) -> dict:
    return {"id": r.id, "note_id": r.note_id, "station_id": r.station_id,
            "station_name": station.name if station else None, "status": effective_status(r),
            "push_sent": r.push_sent, "push_error": station.push_error if station else None,
            "expires_at": _iso(r.expires_at)}


def pending_for_station(db: Session, station: SignStation) -> Optional[SignRequest]:
    r = (db.query(SignRequest)
         .filter(SignRequest.station_id == station.id, SignRequest.status == "pending",
                 SignRequest.expires_at > now_utc())
         .order_by(SignRequest.id.desc()).first())
    if not r:
        return None
    n = db.get(DeliveryNote, r.note_id)
    if not n or n.is_cancelled or n.is_signed:
        return None
    return r


def station_view(db: Session, r: SignRequest) -> dict:
    """Solo i dati del documento da firmare: niente id interni di supporti,
    clienti o progetti."""
    from app.models import PhysicalAsset, Project
    n = db.get(DeliveryNote, r.note_id)
    proj = db.get(Project, n.project_id) if n.project_id else None
    lines = []
    for ln in sorted(n.lines, key=lambda x: x.pos):
        a = db.get(PhysicalAsset, ln.physical_asset_id) if ln.physical_asset_id else None
        code = getattr(a, "label", None) if a else None
        lines.append({"pos": ln.pos, "item_label": ln.item_label, "contents": ln.contents,
                      "code": code if code and code != ln.item_label else None})
    other = [{"party": s.party, "signer_name": s.signer_name, "signed_at": _iso(s.signed_at)}
             for s in n.signatures if s.party != r.party]
    return {
        "request_id": r.id, "party": r.party, "expires_at": _iso(r.expires_at),
        "note": {"number": n.number, "direction": n.direction, "note_date": _iso(n.note_date),
                 "sender_name": (n.sender or {}).get("name"), "recipient_name": (n.recipient or {}).get("name"),
                 "project": f"{proj.code} — {proj.title}" if proj else None,
                 "po": n.po, "referent": n.referent, "lines": lines, "other_signatures": other},
    }


def sign_from_station(db: Session, station: SignStation, request_id: int, *, signer_name: str,
                      image_png: str, device: Optional[str], ip: Optional[str]) -> dict:
    from app.services import delivery_notes as dn
    r = db.query(SignRequest).filter(SignRequest.id == request_id,
                                     SignRequest.station_id == station.id).first()
    if not r or effective_status(r) != "pending":
        raise HTTPException(409, "Richiesta di firma non più valida")
    n = db.query(DeliveryNote).filter(DeliveryNote.id == r.note_id,
                                      DeliveryNote.tenant_id == station.tenant_id).first()
    if not n:
        raise HTTPException(404, "Bolla non trovata")
    _assert_signable(n)
    dev = f"Postazione firma «{station.name}» · {device or ''}"
    dn.sign(db, n, party=r.party, signer_name=signer_name, image_png=image_png, user=None,
            device=dev[:200], ip=ip)
    r.status = "signed"
    r.closed_at = now_utc()
    if n.is_signed:
        from app.services import archive_notify
        archive_notify.note_signed(db, n, r.created_by_user_id)
    return {"number": n.number, "sealed": n.is_signed}
