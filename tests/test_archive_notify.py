"""Notifiche archivio, "Segui", preferenze ed email riassuntiva —
porting Frame MAM, fase 5 (v3.5.0-alpha.172.317).
"""
import base64
import json
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.models import Role
from app.models.models import (
    Base, Client, EntityFollow, Notification, PhysicalAsset, PhysicalAssetKind, PhysicalLocation,
    Project, Tenant, User, UserRole,
)
from app.services import archive_notify as an
from app.services.clock import now_utc


def _png() -> str:
    import io
    from PIL import Image, ImageDraw
    im = Image.new("RGBA", (80, 30), (0, 0, 0, 0))
    ImageDraw.Draw(im).line([(5, 20), (70, 8)], fill=(0, 0, 0, 255), width=3)
    b = io.BytesIO(); im.save(b, "PNG")
    return "data:image/png;base64," + base64.b64encode(b.getvalue()).decode()


SIG = _png()


@pytest.fixture
def env(monkeypatch, tmp_path):
    import app.database as database
    import app.main as main_mod
    from app.config import settings
    from app.database import get_db
    from app.services.auth import create_access_token

    for k in ("SMTP_HOST", "SMTP_FROM", "SMTP_USER"):
        monkeypatch.delenv(k, raising=False)
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False},
                           poolclass=StaticPool, future=True)
    Base.metadata.create_all(engine)
    TS = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(database, "engine", engine)
    monkeypatch.setattr(database, "SessionLocal", TS)
    monkeypatch.setattr(settings, "upload_dir", tmp_path)
    s = TS()
    s.add_all([Tenant(id=1, name="Frame", slug="t1", is_active=True, legal_name="Frame S.p.A."),
               Tenant(id=2, name="Altro", slug="t2", is_active=True)])
    s.flush()
    staff_perms = ["edit_planning_all", "assign_resources", "manage_assets", "manage_settings_global", "view_clients", "view_finance"]
    r_admin = Role(tenant_id=1, code="an_admin", name="Admin", permissions=staff_perms, is_system=True, is_active=True)
    r_mag = Role(tenant_id=1, code="an_mag", name="Magazzino", permissions=["assign_resources", "manage_assets"],
                 is_system=True, is_active=True)
    r_view = Role(tenant_id=1, code="an_view", name="Viewer", permissions=[], is_system=True, is_active=True)
    r_cli = Role(tenant_id=1, code="an_cli", name="Contatti", permissions=["view_clients"], is_system=True, is_active=True)
    r_t2 = Role(tenant_id=2, code="an_t2", name="Admin", permissions=staff_perms, is_system=True, is_active=True)
    s.add_all([r_admin, r_mag, r_view, r_cli, r_t2]); s.flush()
    users = dict(
        admin=User(tenant_id=1, email="a@t1.it", full_name="Anna Admin", hashed_password="x",
                   role=UserRole.admin, role_id=r_admin.id, is_active=True),
        mag=User(tenant_id=1, email="m@t1.it", full_name="Marco Magazzino", hashed_password="x",
                 role=UserRole.viewer, role_id=r_mag.id, is_active=True),
        prod=User(tenant_id=1, email="p@t1.it", full_name="Paola Producer", hashed_password="x",
                  role=UserRole.viewer, role_id=r_view.id, is_active=True),
        idle=User(tenant_id=1, email="i@t1.it", full_name="Ivo", hashed_password="x",
                  role=UserRole.viewer, role_id=r_cli.id, is_active=True),
        off=User(tenant_id=1, email="o@t1.it", full_name="Spento", hashed_password="x",
                 role=UserRole.viewer, role_id=r_mag.id, is_active=False),
        t2=User(tenant_id=2, email="a@t2.it", full_name="Altro", hashed_password="x",
                role=UserRole.admin, role_id=r_t2.id, is_active=True),
    )
    s.add_all(users.values()); s.flush()
    cli = Client(tenant_id=1, name="Produzione Uno")
    cli_b = Client(tenant_id=1, name="Produzione Due")
    s.add_all([cli, cli_b]); s.flush()
    prj = Project(tenant_id=1, code="ART25", title="Arte Segreta", client_id=cli.id)
    prj_b = Project(tenant_id=1, code="MARE", title="Mare", client_id=cli_b.id)
    prj_c = Project(tenant_id=1, code="RISERVATO", title="Progetto riservato", client_id=cli_b.id)
    s.add_all([prj, prj_b, prj_c]); s.flush()
    # TPN: la producer vede ART25 e MARE (grant), non RISERVATO
    from app.models.models import ProjectAccessGrant
    s.add_all([ProjectAccessGrant(tenant_id=1, project_id=p.id, user_id=users["prod"].id) for p in (prj, prj_b)])
    s.flush()
    l1 = PhysicalLocation(tenant_id=1, code="LOC01", name="Front Desk", kind="reception")
    l2 = PhysicalLocation(tenant_id=1, code="LOC02", name="Archivio A", kind="archive")
    s.add_all([l1, l2]); s.flush()
    a1 = PhysicalAsset(tenant_id=1, kind=PhysicalAssetKind.raid, label="R00001", volume="ART25_RAW",
                       project_id=prj.id, qr_code_token="q1", archive_status="in_archive", location_id=l1.id)
    a2 = PhysicalAsset(tenant_id=1, kind=PhysicalAssetKind.lto, label="L00001", volume="MARE_LTO",
                       project_id=prj_b.id, qr_code_token="q2", archive_status="in_archive", location_id=l1.id)
    s.add_all([a1, a2]); s.commit()

    def _override():
        yield s

    main_mod.app.dependency_overrides[get_db] = _override

    def client_for(who):
        u = users[who]
        tok = create_access_token({"sub": u.email, "tid": u.tenant_id})
        return TestClient(main_mod.app, headers={"Cookie": f"access_token={tok}"}, follow_redirects=False)

    c = client_for("admin")
    try:
        with c:
            yield {"c": c, "as": client_for, "s": s, "u": {k: v.id for k, v in users.items()},
                   "cli": cli.id, "cli_b": cli_b.id, "prj": prj.id, "prj_b": prj_b.id, "prj_c": prj_c.id,
                   "l1": l1.id, "l2": l2.id, "a1": a1.id, "a2": a2.id}
    finally:
        main_mod.app.dependency_overrides.pop(get_db, None)
        s.close(); engine.dispose()


def _notifs(env, who, kind=None, archived=None):
    q = env["s"].query(Notification).filter(Notification.user_id == env["u"][who])
    if kind:
        q = q.filter(Notification.kind == kind)
    if archived is not None:
        q = q.filter(Notification.is_archived == archived)
    return q.all()


def _follow(env, who, type_, id_, on=True):
    return env["as"](who).post("/notifications/api/follow", data={"type": type_, "id": str(id_), "on": str(on).lower()})


def _note(env, who="admin", direction="out", assets=("a1",)):
    lines = [{"physical_asset_id": env[a], "contents": "x"} for a in assets]
    r = env["as"](who).post("/physical-assets/delivery-notes/api", data={
        "direction": direction, "client_id": env["cli"], "project_id": env["prj"],
        "note_date": "2026-11-23T10:00", "lines_json": json.dumps(lines)})
    assert r.status_code == 200, r.text
    return r.json()


def _prefs(env, who, types=None, only=None):
    data = {}
    if types is not None:
        data["types_json"] = json.dumps(types)
    if only is not None:
        data["only_followed"] = str(only).lower()
    return env["as"](who).put("/notifications/api/preferences", data=data)


# ── Bolle ───────────────────────────────────────────────────

def test_note_created_defaults(env):
    _note(env, who="mag")
    # staff: "da firmare" acceso di default (anche per l'autore), ingressi/uscite spenti
    assert len(_notifs(env, "admin", "archive_note_to_sign")) == 1
    assert len(_notifs(env, "mag", "archive_note_to_sign")) == 1
    assert _notifs(env, "admin", "archive_out") == []
    n = _notifs(env, "admin", "archive_note_to_sign")[0]
    assert n.severity == "action_required" and n.link.startswith("/physical-assets/delivery-notes/")
    assert "Produzione Uno" in n.body and "1 materiale" in n.body
    # chi non è staff e non segue niente: nulla; utenti disattivati e altro tenant: nulla
    for who in ("prod", "idle", "off", "t2"):
        assert _notifs(env, who) == []


def test_follower_gets_in_out_and_signed_but_not_to_sign(env):
    assert _follow(env, "prod", "project", env["prj"]).json()["following"] is True
    note = _note(env, who="admin")
    assert len(_notifs(env, "prod", "archive_out")) == 1
    assert _notifs(env, "prod", "archive_note_to_sign") == []    # solo staff
    assert _notifs(env, "admin", "archive_out") == []            # autore escluso
    c = env["c"]
    for party in ("company", "client"):
        r = c.post(f"/physical-assets/delivery-notes/api/{note['id']}/sign",
                   data={"party": party, "signer_name": "Firma", "image_png": SIG})
        assert r.status_code == 200, r.text
    signed = _notifs(env, "prod", "archive_note_signed")
    assert len(signed) == 1 and note["number"] in signed[0].title


def test_follow_client_and_asset(env):
    _follow(env, "idle", "client", env["cli"])
    _follow(env, "prod", "asset", env["a1"])
    _note(env, direction="out")
    assert len(_notifs(env, "prod", "archive_out")) == 1
    # segue il cliente ma non ha accesso al progetto della bolla (TPN): niente
    assert _notifs(env, "idle", "archive_out") == []
    from app.models.models import ProjectAccessGrant
    env["s"].add(ProjectAccessGrant(tenant_id=1, project_id=env["prj"], user_id=env["u"]["idle"]))
    env["s"].commit()
    _note(env, direction="in")
    assert len(_notifs(env, "idle", "archive_in")) == 1


# ── Spostamenti / da riconsegnare ───────────────────────────

def test_move_only_for_followers(env):
    _follow(env, "prod", "asset", env["a1"])
    r = env["c"].post("/physical-assets/archive/api/move",
                      data={"asset_ids": f"{env['a1']},{env['a2']}", "location_id": str(env["l2"])})
    assert r.json()["moved"] == 2
    mv = _notifs(env, "prod", "archive_move")
    assert len(mv) == 1 and "Archivio A" in mv[0].title
    # lo staff ha "spostamenti" acceso ma riceve solo ciò che segue
    assert _notifs(env, "mag", "archive_move") == []


def test_bulk_move_one_notification_per_user(env):
    _follow(env, "prod", "asset", env["a1"])
    _follow(env, "prod", "asset", env["a2"])
    env["c"].post("/physical-assets/archive/api/move",
                  data={"asset_ids": f"{env['a1']},{env['a2']}", "location_id": str(env["l2"])})
    env["s"].commit()
    mv = _notifs(env, "prod", "archive_move")
    assert len(mv) == 1 and mv[0].title == "2 supporti spostati in Archivio A"


def test_move_from_edit_and_to_return(env):
    _follow(env, "prod", "project", env["prj"])
    r = env["c"].put(f"/physical-assets/api/{env['a1']}",
                     data={"location_id": str(env["l2"]), "archive_status": "to_return"})
    assert r.status_code == 200, r.text
    assert len(_notifs(env, "prod", "archive_move")) == 1
    assert len(_notifs(env, "prod", "archive_to_return")) == 1
    assert len(_notifs(env, "mag", "archive_to_return")) == 1    # staff: acceso di default
    # di nuovo "to_return": nessuna notifica doppia
    env["c"].put(f"/physical-assets/api/{env['a1']}", data={"archive_status": "to_return"})
    assert len(_notifs(env, "mag", "archive_to_return")) == 1


# ── Copie con errore ────────────────────────────────────────

def test_copy_error_notifies_staff_including_actor(env):
    table = ("Date\tJob\tSource\tDestination\tStatus\n"
             "2026-11-19 14:00\tJ-1\tR00001\tL00001\tChecksum error\n"
             "2026-11-19 15:00\tJ-2\tR00001\tL00001\tVerified\n")
    r = env["as"]("mag").post("/physical-assets/copies/api/paste", data={"text": table})
    assert r.status_code == 200, r.text
    for who in ("admin", "mag"):
        ns = _notifs(env, who, "archive_copy_error")
        assert len(ns) == 1 and ns[0].title == "Copia con errore: J-1" and ns[0].severity == "alert"
    assert _notifs(env, "prod", "archive_copy_error") == []
    # modifica manuale a "errore" → nuova notifica
    cid = env["c"].get("/physical-assets/copies/api?q=J-2").json()[0]["id"]
    env["as"]("mag").put(f"/physical-assets/copies/api/{cid}", data={"verification": "error"})
    assert len(_notifs(env, "admin", "archive_copy_error")) == 2


# ── Preferenze ──────────────────────────────────────────────

def test_preferences_api_and_channels(env):
    c = env["as"]("admin")
    j = c.get("/notifications/api/preferences").json()
    kinds = {t["kind"]: t for t in j["types"]}
    assert j["staff"] is True and len(kinds) == 7
    assert kinds["archive_note_to_sign"]["app"] is True and kinds["archive_in"]["app"] is False
    assert j["email_configured"] is False
    # non staff: niente tipi riservati allo staff
    jp = env["as"]("prod").get("/notifications/api/preferences").json()
    assert {t["kind"] for t in jp["types"]} == {"archive_in", "archive_out", "archive_note_signed",
                                                 "archive_to_return", "archive_move"}
    assert _prefs(env, "prod", {"archive_copy_error": {"app": True}}).status_code == 400
    assert _prefs(env, "admin", {"nope": {"app": True}}).status_code == 400
    assert _prefs(env, "admin", {"archive_in": {"app": "si"}}).status_code == 400
    assert _prefs(env, "admin", types=None).status_code == 200

    # admin: "da firmare" solo email + uscite in app con avviso sul dispositivo
    r = _prefs(env, "admin", {"archive_note_to_sign": {"app": False, "email": True},
                              "archive_out": {"app": True, "device": True}})
    assert r.status_code == 200
    k2 = {t["kind"]: t for t in r.json()["types"]}
    assert k2["archive_note_to_sign"] == {**k2["archive_note_to_sign"], "app": False, "email": True}
    _note(env, who="mag")
    ts = _notifs(env, "admin", "archive_note_to_sign")[0]
    assert ts.is_archived is True and ts.email_pending is True     # solo email: fuori dalla campanella
    out = _notifs(env, "admin", "archive_out")[0]
    assert out.is_archived is False and out.payload["device"] is True
    lst = c.get("/notifications/api/list").json()
    assert [n["kind"] for n in lst] == ["archive_out"]


def test_only_followed(env):
    assert _prefs(env, "mag", only=True).json()["only_followed"] is True
    env["c"].put(f"/physical-assets/api/{env['a2']}", data={"archive_status": "to_return"})
    assert _notifs(env, "mag", "archive_to_return") == []
    _follow(env, "mag", "project", env["prj"])
    env["c"].put(f"/physical-assets/api/{env['a1']}", data={"archive_status": "to_return"})
    assert len(_notifs(env, "mag", "archive_to_return")) == 1
    # le copie con errore arrivano comunque
    env["as"]("admin").post("/physical-assets/copies/api/paste",
                            data={"text": "Job\tSource\tStatus\nX\tY\terror\n"})
    assert len(_notifs(env, "mag", "archive_copy_error")) == 1


# ── Segui ───────────────────────────────────────────────────

def test_follow_api(env):
    c = env["as"]("prod")
    assert c.get(f"/notifications/api/follow?type=project&id={env['prj']}").json()["following"] is False
    assert _follow(env, "prod", "project", env["prj"]).json()["following"] is True
    assert _follow(env, "prod", "project", env["prj"]).status_code == 200      # idempotente
    assert env["s"].query(EntityFollow).filter_by(user_id=env["u"]["prod"]).count() == 1
    f = c.get("/notifications/api/preferences").json()["follows"]
    assert f == [{"type": "project", "id": env["prj"], "name": "ART25 — Arte Segreta", "missing": False}]
    assert _follow(env, "prod", "project", env["prj"], on=False).json()["following"] is False
    assert _follow(env, "prod", "bogus", 1).status_code == 400
    assert _follow(env, "prod", "asset", 99999).status_code == 404
    # elemento di un altro tenant
    t2 = env["as"]("t2")
    assert t2.post("/notifications/api/follow", data={"type": "project", "id": str(env["prj"]), "on": "true"}).status_code == 404


def test_follow_requires_visibility(env):
    """TPN: si segue solo ciò che si può vedere; niente notifiche se il grant
    viene revocato; nell'elenco "Cosa segui" il nome sparisce."""
    from app.models.models import Project, ProjectAccessGrant
    s = env["s"]
    # progetto senza grant: 404 (come se non esistesse)
    assert _follow(env, "prod", "project", env["prj_c"]).status_code == 404
    # cliente: serve view_clients/view_finance
    assert _follow(env, "prod", "client", env["cli"]).status_code == 404
    assert _follow(env, "idle", "client", env["cli"]).json()["following"] is True
    # supporto di un progetto non visibile
    a3 = PhysicalAsset(tenant_id=1, kind=PhysicalAssetKind.raid, label="R00009", volume="SEGRETO",
                       project_id=env["prj_c"], qr_code_token="q9")
    s.add(a3); s.commit()
    assert _follow(env, "prod", "asset", a3.id).status_code == 404
    # lo staff segue tutto l'archivio
    assert _follow(env, "mag", "project", env["prj_c"]).json()["following"] is True

    # grant revocato: il follow resta ma l'evento non arriva e il nome non si vede
    _follow(env, "prod", "project", env["prj"])
    g = s.query(ProjectAccessGrant).filter_by(user_id=env["u"]["prod"], project_id=env["prj"]).one()
    g.revoked_at = now_utc(); s.commit()
    _note(env, direction="out")
    assert _notifs(env, "prod", "archive_out") == []
    f = env["as"]("prod").get("/notifications/api/preferences").json()["follows"]
    assert f == [{"type": "project", "id": env["prj"], "name": f"#{env['prj']}", "missing": True}]


# ── Email riassuntiva ───────────────────────────────────────

def test_email_digest(env):
    _prefs(env, "admin", {"archive_note_to_sign": {"email": True}})
    _prefs(env, "mag", {"archive_note_to_sign": {"email": True}})
    _note(env, who="mag")
    _note(env, who="mag", direction="in")   # rientro dello stesso supporto
    s = env["s"]
    # notifica vecchia di 8 giorni: scade senza email
    old = _notifs(env, "mag", "archive_note_to_sign")[0]
    old.created_at = now_utc() - timedelta(days=8)
    s.commit()
    assert an.send_email_digests(s) == {"sent": 0, "skipped": "smtp_not_configured"}

    sent = []
    r = an.send_email_digests(s, sender=lambda to, subj, text: sent.append((to, subj, text)))
    assert r == {"sent": 2, "failed": 0, "expired": 1}
    by = {to: (subj, text) for to, subj, text in sent}
    assert by["a@t1.it"][0] == "Claqo: 2 notifiche nuove"
    assert by["m@t1.it"][0] == "Claqo: 1 notifica nuova"
    for subj, text in by.values():
        # nessun dato dell'archivio nell'email
        assert "ART25" not in text and "Arte" not in text and "Produzione" not in text and "DDT" not in text
        assert "/notifications/" in text
    assert all(n.emailed_at for n in _notifs(env, "admin", "archive_note_to_sign"))
    sent.clear()
    assert an.send_email_digests(s, sender=lambda *a: sent.append(a))["sent"] == 0 and sent == []


def test_email_digest_failure_keeps_queue(env):
    _prefs(env, "admin", {"archive_note_to_sign": {"email": True}})
    _note(env, who="mag")

    def boom(*a):
        raise OSError("smtp giù")
    r = an.send_email_digests(env["s"], sender=boom)
    assert r["failed"] == 1 and r["sent"] == 0
    assert _notifs(env, "admin", "archive_note_to_sign")[0].email_pending is True
    ok = []
    assert an.send_email_digests(env["s"], sender=lambda *a: ok.append(a))["sent"] == 1


def test_run_digest_endpoint_permissions(env):
    assert env["as"]("prod").post("/notifications/api/email-digest/run").status_code == 403
    r = env["as"]("admin").post("/notifications/api/email-digest/run")
    assert r.status_code == 200 and r.json()["skipped"] == "smtp_not_configured"


# ── Pagine ──────────────────────────────────────────────────

def test_pages(env):
    r = env["c"].get("/notifications/")
    assert r.status_code == 200 and 'id="nt-types"' in r.text and "/static/js/follow.js" in r.text
    t = env["c"].get(f"/projects/{env['prj']}").text
    assert 'id="follow-project-btn"' in t
    assert 'id="pa-follow-btn"' in env["c"].get("/physical-assets/").text
    assert 'id="cd-follow-btn"' in env["c"].get("/clients/").text
