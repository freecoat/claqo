"""Prenotazione richieste KDM/DKDM dall'assistente (α.172.348).

Le richieste arrivano per email o messaggio ("il Nuovo di Milano vuole la
chiave di <film> dal 12 al 18, server Doremi serial 123456"). Flusso:
1. l'assistente estrae per ogni richiesta: tipo, titolo/UUID CPL, sala,
   finestra di validità, serial/contatti;
2. `check_kdm_requests` verifica: sala in anagrafica (o da creare), server
   e credenziali (certificato in scadenza prima della fine finestra),
   CPL candidate, finestra valida, partenza entro 48 ore, doppioni con
   richieste già aperte;
3. con l'ok dell'utente `propose_kdm_requests` registra tutte le richieste
   in UNA conferma (tutto o niente): collega la CPL se sicura, copia la
   credenziale del server o aggiunge i serial indicati.
L'emissione resta in KDM Studio; in Claqo la richiesta è il registro.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta
from types import SimpleNamespace

from sqlalchemy.orm import Session

from app.context import current_tenant_id
from app.models.models import (
    FACILITY_KINDS, KDM_DELIVERY_METHODS, CinemaFacility, CinemaServer, Client, DcpCpl,
    KdmRequest, KdmRequestCertificate, KdmRequestEvent,
)
from app.services.ai_capability_registry import ai_capability
from app.services.ai_lookup import _norm, _rank
from app.services.clock import now_utc
from app.services.kdm_match import AUTO_LINK_THRESHOLD, apply_cpl_link, match_request

MAX_REQUESTS = 30
CLOSED = ("rejected", "expired")
LONG_WINDOW_DAYS = 90
MIN_CPL_CONFIDENCE = 50   # sotto è rumore del confronto per titolo


def _now() -> datetime:
    return now_utc().replace(tzinfo=None)


def _dt(v, end: bool, what: str):
    """'AAAA-MM-GG' (inizio 00:00 / fine 23:59) oppure 'AAAA-MM-GG HH:MM'."""
    if v in (None, ""):
        return None
    s = str(v).strip().replace("T", " ")
    try:
        if len(s) <= 10:
            d = datetime.fromisoformat(s[:10])
            return datetime.combine(d.date(), time(23, 59) if end else time(0, 0))
        return datetime.fromisoformat(s[:16])
    except ValueError:
        raise ValueError(f"{what}: data non valida {v!r} (usa AAAA-MM-GG o AAAA-MM-GG HH:MM)")


def _window(r: dict, i: int) -> tuple:
    vf = _dt(r.get("valid_from"), False, f"richiesta {i + 1} valid_from")
    vt = _dt(r.get("valid_to"), True, f"richiesta {i + 1} valid_to")
    if vf and vt and vt <= vf:
        raise ValueError(f"richiesta {i + 1}: la fine validità è prima dell'inizio")
    return vf, vt


def _type(r: dict) -> str:
    t = (r.get("request_type") or "kdm").strip().lower()
    if t not in ("kdm", "dkdm"):
        raise ValueError(f"Tipo richiesta non valido {t!r} (kdm o dkdm)")
    return t


def _facilities(db: Session, r: dict) -> list:
    """Sale candidate: per id, altrimenti per nome (+ città)."""
    q = db.query(CinemaFacility).filter(CinemaFacility.tenant_id == current_tenant_id(),
                                        CinemaFacility.is_active == True)  # noqa: E712
    if r.get("facility_id"):
        f = q.filter(CinemaFacility.id == int(r["facility_id"])).first()
        if not f:
            raise ValueError(f"Sala #{r['facility_id']} non trovata")
        return [f]
    name = (r.get("facility") or "").strip()
    if not name:
        return []
    rows = q.all()
    exact = [f for f in rows if _norm(f.name) == _norm(name)]
    if not exact:
        exact, partial = _rank(rows, name, lambda f: f"{f.name} {f.city or ''}")
        if partial:
            exact = []
    city = _norm(r.get("city"))
    if city and len(exact) > 1:
        exact = [f for f in exact if _norm(f.city) == city] or exact
    return exact


def _servers(db: Session, fac) -> list:
    if not fac:
        return []
    return (db.query(CinemaServer)
            .filter(CinemaServer.tenant_id == current_tenant_id(), CinemaServer.facility_id == fac.id,
                    CinemaServer.is_active == True).order_by(CinemaServer.id).all())  # noqa: E712


def _pick_server(db: Session, r: dict, fac, servers: list):
    if r.get("server_id"):
        s = db.get(CinemaServer, int(r["server_id"]))
        if not s or s.tenant_id != current_tenant_id() or (fac and s.facility_id != fac.id):
            raise ValueError(f"Server #{r['server_id']} non trovato per questa sala")
        return s
    serial = (r.get("server_serial") or "").strip()
    if serial:
        hit = [s for s in servers if (s.serial or "").strip() == serial]
        return hit[0] if hit else None
    return servers[0] if len(servers) == 1 else None


def _serials(r: dict) -> list:
    out = [str(x).strip() for x in (r.get("serials") or []) if str(x).strip()]
    if (r.get("server_serial") or "").strip() and r["server_serial"].strip() not in out:
        out.insert(0, r["server_serial"].strip())
    return out


def _credential(server, serials: list, vt):
    """Come si emette: certificato del server, serial, oppure manca."""
    if server and server.cert_pem:
        late = bool(vt and server.cert_expires_at and server.cert_expires_at < vt)
        return {"source": "server_cert", "thumbprint": server.cert_thumbprint,
                "cert_expires_at": server.cert_expires_at, "cert_expires_before_window_end": late}
    if serials:
        return {"source": "serial", "serials": serials}
    if server and server.serial:
        return {"source": "server_serial", "serials": [server.serial]}
    return {"source": "missing"}


def _cpl_candidates(db: Session, r: dict) -> list:
    probe = SimpleNamespace(requested_cpl_uuid=(r.get("cpl_uuid") or "").strip(),
                            requested_title=(r.get("title") or "").strip())
    return [c for c in match_request(db, probe) if c["confidence"] >= MIN_CPL_CONFIDENCE][:3]


def _duplicates(db: Session, fac, r: dict, cands: list, vf, vt) -> list:
    if not fac:
        return []
    rows = (db.query(KdmRequest)
            .filter(KdmRequest.tenant_id == current_tenant_id(), KdmRequest.deleted_at.is_(None),
                    KdmRequest.target_facility_id == fac.id, ~KdmRequest.status.in_(CLOSED)).all())
    title = _norm(r.get("title"))
    uuid = _norm(r.get("cpl_uuid"))
    best = cands[0]["dcp_cpl_id"] if cands and cands[0]["confidence"] >= AUTO_LINK_THRESHOLD else None
    out = []
    for x in rows:
        same = ((uuid and _norm(x.requested_cpl_uuid) == uuid) or (best and x.dcp_cpl_id == best)
                or (title and _norm(x.requested_title) == title))
        overlap = not (vf and vt and x.valid_from and x.valid_to) or (x.valid_from < vt and x.valid_to > vf)
        if same and overlap:
            out.append({"kdm_request_id": x.id, "status": x.status, "title": x.requested_title,
                        "valid_from": x.valid_from, "valid_to": x.valid_to})
    return out


def _client(db: Session, r: dict):
    q = db.query(Client).filter(Client.tenant_id == current_tenant_id())
    if r.get("client_id"):
        c = q.filter(Client.id == int(r["client_id"])).first()
        if not c:
            raise ValueError(f"Cliente #{r['client_id']} non trovato")
        return c
    name = (r.get("client") or "").strip()
    if not name:
        return None
    found, partial = _rank(q.all(), name, lambda c: c.name)
    if partial or len(found) != 1:
        exact = [c for c in found if _norm(c.name) == _norm(name)]
        if len(exact) == 1:
            return exact[0]
        names = ", ".join(f"#{c.id} {c.name}" for c in found[:5]) or "nessuno"
        raise ValueError(f"Cliente '{name}' non univoco ({names}): indica client_id")
    return found[0]


def _check_list(reqs) -> list:
    if not reqs:
        raise ValueError("Servono le richieste (requests: title o cpl_uuid, facility, valid_from, valid_to)")
    if len(reqs) > MAX_REQUESTS:
        raise ValueError(f"Troppe richieste in una volta (max {MAX_REQUESTS})")
    return reqs


@ai_capability("check_kdm_requests", category="readonly")
def check_kdm_requests(db: Session, data: dict, *, user=None) -> dict:
    """Verifica le richieste KDM/DKDM prima di registrarle."""
    reqs = _check_list(data.get("requests"))
    now = _now()
    rows = []
    for i, r in enumerate(reqs):
        rtype = _type(r)
        vf, vt = _window(r, i)
        row: dict = {"index": i, "request_type": rtype, "title": r.get("title"), "cpl_uuid": r.get("cpl_uuid"),
                     "valid_from": vf, "valid_to": vt, "issues": []}
        if not (r.get("title") or r.get("cpl_uuid")):
            row["issues"].append("manca il titolo o l'UUID della CPL")
        if not (vf and vt):
            row["issues"].append("manca la finestra di validità (valid_from e valid_to)")
        if vt and vt <= now:
            row["issues"].append("la finestra è già finita")
        if vf and vf < now and not (vt and vt <= now):
            row["notes"] = "la finestra è già iniziata: la chiave serve subito"
        if vf and vt and (vt - vf).days > LONG_WINDOW_DAYS:
            row["issues"].append(f"finestra lunga ({(vt - vf).days} giorni): verifica con il richiedente")
        row["starts_within_48h"] = bool(vf and now <= vf <= now + timedelta(hours=48))
        # sala
        facs = _facilities(db, r)
        fac = facs[0] if len(facs) == 1 else None
        if fac:
            row["facility"] = {"facility_id": fac.id, "name": fac.name, "city": fac.city, "kind": fac.kind}
        elif len(facs) > 1:
            row["facility_candidates"] = [{"facility_id": f.id, "name": f.name, "city": f.city} for f in facs[:5]]
            row["issues"].append("più sale corrispondono: indica facility_id")
        elif r.get("facility"):
            row["facility_new"] = {"name": r["facility"], "city": r.get("city")}
        else:
            row["issues"].append("manca la sala destinataria (facility)")
        # server e credenziali
        servers = _servers(db, fac)
        server = _pick_server(db, r, fac, servers)
        row["servers"] = [{"server_id": s.id, "manufacturer": s.manufacturer, "model": s.model, "serial": s.serial,
                           "has_cert": bool(s.cert_pem), "cert_expires_at": s.cert_expires_at} for s in servers]
        if server:
            row["server_id"] = server.id
        elif len(servers) > 1:
            row["issues"].append("la sala ha più server: indica server_id o server_serial")
        cred = _credential(server, _serials(r), vt)
        row["credential"] = cred
        if cred["source"] == "missing":
            row["issues"].append("nessun certificato o serial: andrà chiesto prima di emettere")
        elif cred.get("cert_expires_before_window_end"):
            row["issues"].append("il certificato del server scade prima della fine finestra")
        # CPL
        cands = _cpl_candidates(db, r)
        row["cpl_candidates"] = cands
        row["cpl_auto_link"] = bool(cands and cands[0]["confidence"] >= AUTO_LINK_THRESHOLD)
        if not cands:
            row["issues"].append("nessuna CPL corrispondente in archivio DCP")
        # doppioni
        dup = _duplicates(db, fac, r, cands, vf, vt)
        if dup:
            row["duplicates"] = dup
            row["issues"].append("esiste già una richiesta aperta per la stessa sala e lo stesso titolo")
        row["status"] = "ok" if not row["issues"] else "check"
        rows.append(row)
    return {
        "requests": rows,
        "summary": {"ok": sum(1 for x in rows if x["status"] == "ok"),
                    "check": sum(1 for x in rows if x["status"] == "check"),
                    "starting_within_48h": sum(1 for x in rows if x["starts_within_48h"])},
        "next_step": ("Presenta l'esito richiesta per richiesta (sala, finestra, credenziale, CPL, doppioni, "
                      "urgenze entro 48 ore) e, se servono, le domande da fare al richiedente (certificato, "
                      "serial, server). Dopo l'ok dell'utente usa propose_kdm_requests con le richieste "
                      "confermate (create_facility per le sale nuove, dcp_cpl_id se l'utente ha scelto una CPL)."),
    }


@ai_capability("propose_kdm_requests", category="mutation")
def propose_kdm_requests(db: Session, data: dict, *, user=None) -> dict:
    """Registra in una conferma le richieste KDM/DKDM verificate (tutto o niente)."""
    reqs = _check_list(data.get("requests"))
    tid = current_tenant_id()
    uid = getattr(user, "id", None)
    source = (data.get("source") or "").strip()[:200]
    now = _now()
    created, seen = [], set()
    for i, r in enumerate(reqs):
        n = i + 1
        rtype = _type(r)
        vf, vt = _window(r, i)
        if not (vf and vt):
            raise ValueError(f"richiesta {n}: servono valid_from e valid_to")
        if vt <= now:
            raise ValueError(f"richiesta {n}: la finestra è già finita")
        title = (r.get("title") or "").strip() or None
        uuid = (r.get("cpl_uuid") or "").strip() or None
        if not (title or uuid):
            raise ValueError(f"richiesta {n}: manca il titolo o l'UUID della CPL")
        method = (r.get("delivery_method") or "email").strip().lower()
        if method not in KDM_DELIVERY_METHODS:
            raise ValueError(f"richiesta {n}: consegna {method!r} non valida ({', '.join(KDM_DELIVERY_METHODS)})")
        facs = _facilities(db, r)
        if len(facs) > 1:
            raise ValueError(f"richiesta {n}: più sale corrispondono a '{r.get('facility')}', indica facility_id")
        fac = facs[0] if facs else None
        if not fac:
            if not (r.get("create_facility") and (r.get("facility") or "").strip()):
                raise ValueError(f"richiesta {n}: sala non in anagrafica; conferma create_facility con il nome")
            kind = r.get("facility_kind") or ("distributor" if rtype == "dkdm" else "cinema")
            fac = CinemaFacility(tenant_id=tid, name=r["facility"].strip(),
                                 city=(r.get("city") or "").strip() or None,
                                 kind=kind if kind in FACILITY_KINDS else "cinema",
                                 contact_email=(r.get("cinema_contact_email") or "").strip() or None)
            db.add(fac); db.flush()
        key = (fac.id, _norm(uuid or title), vf, vt)
        if key in seen:
            raise ValueError(f"richiesta {n}: ripetuta nella stessa proposta")
        seen.add(key)
        cands = _cpl_candidates(db, r)
        if not r.get("allow_duplicate"):
            dup = _duplicates(db, fac, r, cands, vf, vt)
            if dup:
                raise ValueError(f"richiesta {n}: già aperta la richiesta #{dup[0]['kdm_request_id']} per "
                                 f"{fac.name}; conferma allow_duplicate se è una richiesta nuova")
        servers = _servers(db, fac)
        server = _pick_server(db, r, fac, servers)
        client = _client(db, r)
        note = "da assistente" + (f" — {source}" if source else "")
        if r.get("notes"):
            note += "\n" + str(r["notes"])[:500]
        req = KdmRequest(
            tenant_id=tid, request_type=rtype, client_id=client.id if client else None,
            requested_title=title, requested_cpl_uuid=uuid,
            target_facility_id=fac.id, target_server_id=server.id if server else None,
            valid_from=vf, valid_to=vt, delivery_method=method, status="received",
            requested_by=(r.get("requested_by") or "").strip()[:255] or None,
            cinema_contact_name=(r.get("cinema_contact_name") or "").strip()[:255] or None,
            cinema_contact_email=(r.get("cinema_contact_email") or "").strip()[:255] or None,
            notes=note,
        )
        db.add(req); db.flush()
        db.add(KdmRequestEvent(kdm_request_id=req.id, event_type="created",
                               payload_json={"via": "assistant", "source": source or None}, user_id=uid))
        # CPL: scelta esplicita o collegamento automatico sicuro
        cpl_info = None
        if r.get("dcp_cpl_id"):
            cpl = db.get(DcpCpl, int(r["dcp_cpl_id"]))
            if not cpl or cpl.tenant_id != tid:
                raise ValueError(f"richiesta {n}: CPL #{r['dcp_cpl_id']} non trovata")
            conf = next((c["confidence"] for c in cands if c["dcp_cpl_id"] == cpl.id), 0)
            apply_cpl_link(db, req, cpl.id, conf, "assistant", user_id=uid)
            cpl_info = cpl.content_title_text or cpl.cpl_uuid
        elif cands and cands[0]["confidence"] >= AUTO_LINK_THRESHOLD:
            apply_cpl_link(db, req, cands[0]["dcp_cpl_id"], cands[0]["confidence"], cands[0]["source"],
                           user_id=uid)
            cpl_info = cands[0]["title"]
        # credenziali
        cred = _credential(server, _serials(r), vt)
        if cred["source"] == "server_cert":
            db.add(KdmRequestCertificate(tenant_id=tid, kdm_request_id=req.id, kind="cert",
                                         label=f"server #{server.id}", cert_pem=server.cert_pem,
                                         cert_thumbprint=server.cert_thumbprint,
                                         cert_expires_at=server.cert_expires_at))
        elif cred["source"] in ("serial", "server_serial"):
            for s in cred["serials"]:
                db.add(KdmRequestCertificate(tenant_id=tid, kdm_request_id=req.id, kind="serial",
                                             serial=s[:128], label="da richiesta"))
        db.flush()
        created.append({"kdm_request_id": req.id, "type": rtype, "title": title or uuid,
                        "facility": fac.name, "valid_from": vf, "valid_to": vt, "status": req.status,
                        "cpl": cpl_info, "credential": cred["source"]})
    return {"ok": True, "requests": created,
            "message": f"{len(created)} richieste KDM registrate.", "url": "/kdm"}
