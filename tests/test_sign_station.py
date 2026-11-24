"""Postazione firma su tablet — porting Frame MAM, fase 8 (v3.5.0-alpha.172.319)."""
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
    Base, Client, DeliveryNote, PhysicalAsset, PhysicalAssetKind, Project, SecurityEvent, SignRequest,
    SignStation, Tenant, User, UserRole,
)
from app.services.clock import now_utc

SUB = {"endpoint": "https://web.push.apple.com/abc", "keys": {"p256dh": "BPk", "auth": "xyz"}}


def _png() -> str:
    import io
    from PIL import Image, ImageDraw
    im = Image.new("RGBA", (80, 30), (0, 0, 0, 0))
    ImageDraw.Draw(im).line([(5, 20), (70, 8)], fill=(0, 0, 0, 255), width=3)
    b = io.BytesIO(); im.save(b, "PNG")
    return "data:image/png;base64," + base64.b64encode(b.getvalue()).decode()


SIG = _png()


class _Resp:
    def __init__(self, code):
        self.status_code = code


@pytest.fixture
def env(monkeypatch, tmp_path):
    import app.database as database
    import app.main as main_mod
    import pywebpush
    from app.config import settings
    from app.database import get_db
    from app.routers import sign_station as router_mod
    from app.services import sign_station as svc
    from app.services.auth import create_access_token

    svc._vapid_cache.clear()
    router_mod._PAIR_FAILS.clear()
    pushes = []
    state = {"fail": None}

    def fake_webpush(subscription_info, data=None, **kw):
        if state["fail"]:
            raise pywebpush.WebPushException("gone", response=_Resp(state["fail"]))
        pushes.append({"sub": subscription_info, "data": json.loads(data), **kw})

    monkeypatch.setattr(pywebpush, "webpush", fake_webpush)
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
    admin_perms = ["edit_planning_all", "assign_resources", "manage_assets", "manage_settings_global",
                   "view_clients", "view_finance"]
    r_admin = Role(tenant_id=1, code="ss_admin", name="Admin", permissions=admin_perms, is_system=True, is_active=True)
    r_mag = Role(tenant_id=1, code="ss_mag", name="Magazzino", permissions=["assign_resources", "manage_assets"],
                 is_system=True, is_active=True)
    r_view = Role(tenant_id=1, code="ss_view", name="Viewer", permissions=[], is_system=True, is_active=True)
    r_t2 = Role(tenant_id=2, code="ss_t2", name="Admin", permissions=admin_perms, is_system=True, is_active=True)
    s.add_all([r_admin, r_mag, r_view, r_t2]); s.flush()
    users = dict(
        admin=User(tenant_id=1, email="a@t1.it", full_name="Anna Admin", hashed_password="x",
                   role=UserRole.admin, role_id=r_admin.id, is_active=True),
        mag=User(tenant_id=1, email="m@t1.it", full_name="Marco Magazzino", hashed_password="x",
                 role=UserRole.viewer, role_id=r_mag.id, is_active=True),
        view=User(tenant_id=1, email="v@t1.it", full_name="Vera Viewer", hashed_password="x",
                  role=UserRole.viewer, role_id=r_view.id, is_active=True),
        t2=User(tenant_id=2, email="a@t2.it", full_name="Altro", hashed_password="x",
                role=UserRole.admin, role_id=r_t2.id, is_active=True),
    )
    s.add_all(users.values()); s.flush()
    cli = Client(tenant_id=1, name="Produzione Uno")
    s.add(cli); s.flush()
    prj = Project(tenant_id=1, code="ART25", title="Arte Segreta", client_id=cli.id)
    s.add(prj); s.flush()
    a1 = PhysicalAsset(tenant_id=1, kind=PhysicalAssetKind.raid, label="R00001", volume="ART25_RAW",
                       project_id=prj.id, qr_code_token="q1", archive_status="in_archive")
    s.add(a1); s.commit()

    def _override():
        yield s

    main_mod.app.dependency_overrides[get_db] = _override

    def client_for(who=None):
        if who is None:
            return TestClient(main_mod.app, follow_redirects=False)
        u = users[who]
        tok = create_access_token({"sub": u.email, "tid": u.tenant_id})
        return TestClient(main_mod.app, headers={"Cookie": f"access_token={tok}"}, follow_redirects=False)

    try:
        with client_for("admin") as c:
            yield {"c": c, "as": client_for, "s": s, "pushes": pushes, "push_state": state,
                   "cli": cli.id, "prj": prj.id, "a1": a1.id}
    finally:
        main_mod.app.dependency_overrides.pop(get_db, None)
        s.close(); engine.dispose()


def _note(env, direction="out", asset=False):
    # un supporto può uscire una volta sola: le altre bolle usano righe libere
    line = {"physical_asset_id": env["a1"], "contents": "girato"} if asset \
        else {"item_label": "HDD cliente 2TB", "contents": "girato"}
    r = env["as"]("mag").post("/physical-assets/delivery-notes/api", data={
        "direction": direction, "client_id": env["cli"], "project_id": env["prj"],
        "note_date": "2026-11-24T10:00", "referent": "Carla Cliente",
        "lines_json": json.dumps([line])})
    assert r.status_code == 200, r.text
    return r.json()


def _station(env, name="Reception"):
    r = env["c"].post("/physical-assets/sign-stations/api/stations", data={"name": name})
    assert r.status_code == 200, r.text
    return r.json()


def _pair(env, code, sub=SUB):
    data = {"code": code}
    if sub is not None:
        data["subscription"] = json.dumps(sub)
    return env["as"]().post("/public/sign-station/api/pair", data=data)


def _paired(env, name="Reception"):
    st = _station(env, name)
    r = _pair(env, st["pair_code"])
    assert r.status_code == 200, r.text
    return st, r.json()["token"]


def _tab(env, token):
    return {"X-Station-Token": token}


def _send(env, note_id, station_id, who="mag"):
    return env["as"](who).post("/physical-assets/sign-stations/api/requests",
                               data={"note_id": note_id, "station_id": station_id})


# ── Gestione postazioni ────────────────────────────────────────────────

def test_only_admin_manages_stations(env):
    assert env["as"]("mag").post("/physical-assets/sign-stations/api/stations", data={"name": "X"}).status_code == 403
    assert env["as"]("mag").get("/physical-assets/sign-stations/api/stations?all=1").status_code == 403
    st = _station(env)
    assert len(st["pair_code"]) == 8 and st["paired"] is False
    # il codice non è salvato in chiaro
    row = env["s"].get(SignStation, st["id"])
    assert row.pair_code_hash and st["pair_code"] not in (row.pair_code_hash or "")
    # personale senza permessi archivio: niente elenco postazioni
    assert env["as"]("view").get("/physical-assets/sign-stations/api/stations").status_code == 403


def test_pair_code_single_use_and_token_hashed(env):
    st = _station(env)
    assert _pair(env, "ZZZZZZZZ").status_code == 400
    r = _pair(env, st["pair_code"].lower())          # maiuscole/minuscole indifferenti
    assert r.status_code == 200, r.text
    token = r.json()["token"]
    row = env["s"].get(SignStation, st["id"])
    assert row.token_hash and token not in row.token_hash and row.push_subscription["endpoint"] == SUB["endpoint"]
    assert _pair(env, st["pair_code"]).status_code == 400          # già usato
    kinds = [e.kind for e in env["s"].query(SecurityEvent).all()]
    assert "sign_station_paired" in kinds and "sign_station_pair_failed" in kinds


def test_pair_code_expires(env):
    st = _station(env)
    row = env["s"].get(SignStation, st["id"])
    row.pair_code_expires_at = now_utc() - timedelta(seconds=1)
    env["s"].commit()
    assert _pair(env, st["pair_code"]).status_code == 400


def test_pair_throttled_after_failures(env):
    for _ in range(10):
        assert _pair(env, "AAAAAAAA").status_code == 400
    assert _pair(env, "AAAAAAAA").status_code == 429


def test_station_needs_token(env):
    c = env["as"]()
    assert c.get("/public/sign-station/api/pending").status_code == 401
    assert c.get("/public/sign-station/api/pending", headers=_tab(env, "nope")).status_code == 401
    _, token = _paired(env)
    r = c.get("/public/sign-station/api/pending", headers=_tab(env, token))
    assert r.status_code == 200 and r.json()["request"] is None and r.json()["station"]["name"] == "Reception"
    # il token non apre il resto di Claqo
    assert c.get("/physical-assets/delivery-notes/api", headers=_tab(env, token)).status_code in (401, 302, 303)


def test_public_pages_without_login(env):
    c = env["as"]()
    assert c.get("/public/sign-station/").status_code == 200
    sw = c.get("/public/sign-station/sw.js")
    assert sw.status_code == 200 and "notificationclick" in sw.text
    assert c.get("/public/sign-station/manifest.webmanifest").json()["start_url"] == "/public/sign-station/"
    key = c.get("/public/sign-station/api/vapid").json()["public_key"]
    assert len(key) > 80 and c.get("/public/sign-station/api/vapid").json()["public_key"] == key


# ── Richieste e firma ──────────────────────────────────────────────────

def test_full_flow_station_signs_then_company_seals(env):
    st, token = _paired(env)
    n = _note(env, asset=True)
    r = _send(env, n["id"], st["id"])
    assert r.status_code == 200, r.text
    req = r.json()
    assert req["status"] == "pending" and req["push_sent"] is True
    push = env["pushes"][-1]
    assert push["data"]["url"] == f"/public/sign-station/?r={req['id']}" and n["number"] in push["data"]["title"]
    assert push["sub"]["endpoint"] == SUB["endpoint"] and push["ttl"] == 900

    tab = env["as"]()
    view = tab.get("/public/sign-station/api/pending", headers=_tab(env, token)).json()["request"]
    assert view["request_id"] == req["id"] and view["party"] == "client"
    assert view["note"]["number"] == n["number"] and view["note"]["referent"] == "Carla Cliente"
    assert [l["item_label"] for l in view["note"]["lines"]]
    dumped = json.dumps(view)
    for leak in ("client_id", "project_id", "physical_asset_id", "hash_sha256", "operator"):
        assert leak not in dumped

    s = tab.post("/public/sign-station/api/sign", headers=_tab(env, token),
                 data={"request_id": req["id"], "signer_name": "Carla Cliente", "image_png": SIG})
    assert s.status_code == 200, s.text
    assert s.json() == {"number": n["number"], "sealed": False}
    assert env["as"]("mag").get(f"/physical-assets/sign-stations/api/requests/{req['id']}").json()["status"] == "signed"
    note = env["c"].get(f"/physical-assets/delivery-notes/api/{n['id']}").json()
    sig = [x for x in note["signatures"] if x["party"] == "client"][0]
    assert sig["signer_name"] == "Carla Cliente"
    row = env["s"].query(SignRequest).get(req["id"])
    assert row.status == "signed" and row.closed_at
    # la richiesta non si riusa
    again = tab.post("/public/sign-station/api/sign", headers=_tab(env, token),
                     data={"request_id": req["id"], "signer_name": "X", "image_png": SIG})
    assert again.status_code == 409
    # firma azienda dal personale → sigillo
    f = env["c"].post(f"/physical-assets/delivery-notes/api/{n['id']}/sign",
                      data={"party": "company", "signer_name": "Anna Admin", "image_png": SIG})
    assert f.status_code == 200 and f.json()["is_signed"] is True
    assert env["c"].get(f"/physical-assets/delivery-notes/api/{n['id']}/verify").json()["intact"] is True


def test_station_signature_seals_when_company_signed_first(env):
    st, token = _paired(env)
    n = _note(env)
    env["c"].post(f"/physical-assets/delivery-notes/api/{n['id']}/sign",
                  data={"party": "company", "signer_name": "Anna Admin", "image_png": SIG})
    req = _send(env, n["id"], st["id"]).json()
    view = env["as"]().get("/public/sign-station/api/pending", headers=_tab(env, token)).json()["request"]
    assert view["note"]["other_signatures"][0]["signer_name"] == "Anna Admin"
    s = env["as"]().post("/public/sign-station/api/sign", headers=_tab(env, token),
                         data={"request_id": req["id"], "signer_name": "Carla", "image_png": SIG})
    assert s.json()["sealed"] is True
    dn = env["s"].get(DeliveryNote, n["id"])
    env["s"].refresh(dn)
    assert dn.is_signed and dn.hash_sha256


def test_cannot_send_when_client_already_signed_or_cancelled(env):
    st, _ = _paired(env)
    n = _note(env)
    env["c"].post(f"/physical-assets/delivery-notes/api/{n['id']}/sign",
                  data={"party": "client", "signer_name": "Carla", "image_png": SIG})
    assert _send(env, n["id"], st["id"]).status_code == 409
    n2 = _note(env)
    env["c"].post(f"/physical-assets/delivery-notes/api/{n2['id']}/cancel", data={"reason": "errore"})
    assert _send(env, n2["id"], st["id"]).status_code == 409


def test_unpaired_station_refused_and_viewer_cannot_send(env):
    st = _station(env)
    n = _note(env)
    assert _send(env, n["id"], st["id"]).status_code == 409
    st2, _ = _paired(env, "Sala 2")
    assert _send(env, n["id"], st2["id"], who="view").status_code == 403
    # elenco per il personale: solo postazioni abbinate e attive
    names = [x["name"] for x in env["as"]("mag").get("/physical-assets/sign-stations/api/stations").json()]
    assert names == ["Sala 2"]


def test_new_request_cancels_previous_on_same_station(env):
    st, token = _paired(env)
    n1, n2 = _note(env), _note(env)
    r1 = _send(env, n1["id"], st["id"]).json()
    r2 = _send(env, n2["id"], st["id"]).json()
    mag = env["as"]("mag")
    assert mag.get(f"/physical-assets/sign-stations/api/requests/{r1['id']}").json()["status"] == "cancelled"
    view = env["as"]().get("/public/sign-station/api/pending", headers=_tab(env, token)).json()["request"]
    assert view["request_id"] == r2["id"]
    bad = env["as"]().post("/public/sign-station/api/sign", headers=_tab(env, token),
                           data={"request_id": r1["id"], "signer_name": "X", "image_png": SIG})
    assert bad.status_code == 409
    # avviso ripristinabile dalla bolla
    assert mag.get(f"/physical-assets/sign-stations/api/notes/{n2['id']}/pending").json()["id"] == r2["id"]
    assert mag.get(f"/physical-assets/sign-stations/api/notes/{n1['id']}/pending").json() is None


def test_request_expires_after_15_minutes(env):
    st, token = _paired(env)
    n = _note(env)
    req = _send(env, n["id"], st["id"]).json()
    row = env["s"].query(SignRequest).get(req["id"])
    row.expires_at = now_utc() - timedelta(seconds=1)
    env["s"].commit()
    assert env["as"]().get("/public/sign-station/api/pending", headers=_tab(env, token)).json()["request"] is None
    assert env["as"]("mag").get(f"/physical-assets/sign-stations/api/requests/{req['id']}").json()["status"] == "expired"
    s = env["as"]().post("/public/sign-station/api/sign", headers=_tab(env, token),
                         data={"request_id": req["id"], "signer_name": "X", "image_png": SIG})
    assert s.status_code == 409


def test_staff_cancel_request(env):
    st, token = _paired(env)
    n = _note(env)
    req = _send(env, n["id"], st["id"]).json()
    r = env["as"]("mag").post(f"/physical-assets/sign-stations/api/requests/{req['id']}/cancel")
    assert r.json()["status"] == "cancelled"
    assert env["as"]().get("/public/sign-station/api/pending", headers=_tab(env, token)).json()["request"] is None


def test_station_cannot_sign_other_stations_request(env):
    st1, tok1 = _paired(env, "A")
    st2, tok2 = _paired(env, "B")
    n = _note(env)
    req = _send(env, n["id"], st1["id"]).json()
    s = env["as"]().post("/public/sign-station/api/sign", headers=_tab(env, tok2),
                         data={"request_id": req["id"], "signer_name": "X", "image_png": SIG})
    assert s.status_code == 409


def test_bad_signature_rejected(env):
    st, token = _paired(env)
    n = _note(env)
    req = _send(env, n["id"], st["id"]).json()
    tab = env["as"]()
    assert tab.post("/public/sign-station/api/sign", headers=_tab(env, token),
                    data={"request_id": req["id"], "signer_name": "X", "image_png": "data:image/png;base64,AAAA"}).status_code == 400
    assert tab.post("/public/sign-station/api/sign", headers=_tab(env, token),
                    data={"request_id": req["id"], "signer_name": "  ", "image_png": SIG}).status_code == 400
    # la richiesta resta valida dopo un errore
    assert tab.get("/public/sign-station/api/pending", headers=_tab(env, token)).json()["request"]["request_id"] == req["id"]


def test_disable_station_revokes_tablet(env):
    st, token = _paired(env)
    n = _note(env)
    req = _send(env, n["id"], st["id"]).json()
    r = env["c"].put(f"/physical-assets/sign-stations/api/stations/{st['id']}", data={"is_active": "0"})
    assert r.status_code == 200 and r.json()["is_active"] is False and r.json()["paired"] is False
    assert env["as"]().get("/public/sign-station/api/pending", headers=_tab(env, token)).status_code == 401
    assert env["as"]("mag").get(f"/physical-assets/sign-stations/api/requests/{req['id']}").json()["status"] == "cancelled"
    # riattivata: serve un nuovo abbinamento
    env["c"].put(f"/physical-assets/sign-stations/api/stations/{st['id']}", data={"is_active": "1"})
    code = env["c"].post(f"/physical-assets/sign-stations/api/stations/{st['id']}/pair-code").json()["pair_code"]
    assert _pair(env, code).status_code == 200


def test_repairing_replaces_previous_tablet(env):
    st, old = _paired(env)
    code = env["c"].post(f"/physical-assets/sign-stations/api/stations/{st['id']}/pair-code").json()["pair_code"]
    new = _pair(env, code).json()["token"]
    c = env["as"]()
    assert c.get("/public/sign-station/api/pending", headers=_tab(env, old)).status_code == 401
    assert c.get("/public/sign-station/api/pending", headers=_tab(env, new)).status_code == 200


def test_push_gone_clears_subscription_but_request_stands(env):
    st, token = _paired(env)
    n = _note(env)
    env["push_state"]["fail"] = 410
    req = _send(env, n["id"], st["id"]).json()
    assert req["push_sent"] is False and "riattivarle" in req["push_error"]
    row = env["s"].get(SignStation, st["id"])
    assert row.push_subscription is None
    # il tablet con la pagina aperta la vede comunque
    assert env["as"]().get("/public/sign-station/api/pending", headers=_tab(env, token)).json()["request"]
    # nuova sottoscrizione dal tablet
    env["push_state"]["fail"] = None
    r = env["as"]().post("/public/sign-station/api/subscription", headers=_tab(env, token),
                         data={"subscription": json.dumps(SUB)})
    assert r.status_code == 200 and r.json()["push_ok"] is True


def test_pair_without_notifications(env):
    st = _station(env)
    r = _pair(env, st["pair_code"], sub=None)
    assert r.status_code == 200 and r.json()["station"]["push_ok"] is False
    st2 = _station(env, "B")
    # solo servizi push dei browser (niente SSRF verso host scelti dal tablet)
    for ep in ("http://web.push.apple.com/x", "https://169.254.169.254/latest", "https://localhost/x",
               "https://web.push.apple.com.evil.test/x", "https://evilweb.push.apple.com/x",
               "https://fcm.googleapis.com:8443/x", "https://user@fcm.googleapis.com/x"):
        bad = {"endpoint": ep, "keys": {"p256dh": "a", "auth": "b"}}
        assert _pair(env, st2["pair_code"], sub=bad).status_code == 400, ep
    ok = {"endpoint": "https://wns2-db5p.notify.windows.com/w/?token=x", "keys": {"p256dh": "a", "auth": "b"}}
    assert _pair(env, st2["pair_code"], sub=ok).status_code == 200


def test_tenant_isolation(env):
    st, _ = _paired(env)
    t2 = env["as"]("t2")
    assert t2.get("/physical-assets/sign-stations/api/stations?all=1").json() == []
    assert t2.post(f"/physical-assets/sign-stations/api/stations/{st['id']}/pair-code").status_code == 404
    n = _note(env)
    req = _send(env, n["id"], st["id"]).json()
    assert t2.get(f"/physical-assets/sign-stations/api/requests/{req['id']}").status_code == 404
