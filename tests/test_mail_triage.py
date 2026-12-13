"""EMAIL SIMPLE fase 1 — analisi AI dei thread (mail_triage)."""
import base64
import json
import re
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.models.models import (Base, Client, MailTriage, Project, ProjectStatus, Tenant,
                               User, UserRole)
from app.services import mail_triage as mt
from app.services.auth import create_access_token

ME = "matteo@frame.it"


# ── helper ──────────────────────────────────────────────────────────────────

def _b64(s):
    return base64.urlsafe_b64encode(s.encode()).decode().rstrip("=")


def _msg(frm, body, ts, subject="PO Wildside", unread=False, to=ME):
    return {"id": f"m{ts}", "internalDate": str(ts * 1000),
            "labelIds": ["INBOX"] + (["UNREAD"] if unread else []),
            "payload": {"mimeType": "text/plain",
                        "headers": [{"name": "From", "value": frm}, {"name": "To", "value": to},
                                    {"name": "Subject", "value": subject},
                                    {"name": "Date", "value": "Thu, 10 Dec 2026 10:22:00 +0100"}],
                        "body": {"data": _b64(body)}}}


class FakeProvider:
    name = "fake"
    model = "fake-1"

    def __init__(self, project_id=None, fail=False):
        self.calls = 0
        self.project_id = project_id
        self.fail = fail
        self.last_extract_diag = None

    def extract_json(self, system, user, max_tokens=3000):
        self.calls += 1
        if self.fail:
            self.last_extract_diag = {"error": "boom"}
            return None
        ids = re.findall(r"=== thread_id: (\S+)", user)
        return {"threads": [{"thread_id": t, "project_id": self.project_id, "group": "IT",
                             "title": f"Titolo {t}", "summary": "Riassunto.", "status": "sollecito",
                             "priority": "alta", "due_date": "2026-12-11",
                             "requests": ["Confermare il PO"]} for t in ids]}


@pytest.fixture
def env(monkeypatch):
    import app.database as database
    import app.main as main_mod
    from app.database import get_db
    e = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False},
                      poolclass=StaticPool, future=True)
    Base.metadata.create_all(e)
    S = sessionmaker(bind=e, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(database, "engine", e)
    monkeypatch.setattr(database, "SessionLocal", S)
    s = S()
    s.add(Tenant(id=1, name="T", slug="t", is_active=True))
    s.add(User(id=1, tenant_id=1, email=ME, full_name="Matteo Lepore",
               hashed_password="x", role=UserRole.admin, is_active=True))
    s.add(Client(id=1, tenant_id=1, name="Wildside"))
    s.add(Project(id=10, tenant_id=1, code="PIE2", title="Piedone2", client_id=1,
                  status=ProjectStatus.active))
    s.add(Project(id=11, tenant_id=1, code="OLD", title="Vecchio", client_id=1,
                  status=ProjectStatus.archived))
    s.commit()

    state = {"threads": {
        "t1": {"history": "100", "raw": {"messages": [
            _msg("Stefano Perrina <s.perrina@wildside.it>", "Ci serve il PO.", 1765000000),
            _msg(f"Matteo <{ME}>", "Verifico.\n\nIl giorno ieri X ha scritto:\n> vecchio", 1765100000),
            _msg("Stefano Perrina <s.perrina@wildside.it>", "Sollecito PO!", 1765200000, unread=True)]}},
        "t2": {"history": "200", "raw": {"messages": [
            _msg("Giulio <g@lab.it>", "Ecco il file", 1765000000, subject="File h264"),
            _msg(f"Matteo <{ME}>", "Grazie", 1765300000, subject="Re: File h264")]}},
    }}
    prov = FakeProvider()
    from app.services import ai_provider, gmail, oauth_providers
    monkeypatch.setattr(oauth_providers, "get_valid_access_token", lambda db, uid, p: "tok")
    monkeypatch.setattr(ai_provider, "get_provider_for_user", lambda uid, db: state.get("prov", prov))

    def fake_request(method, path, token, params=None, body=None):
        assert path == "/threads" and "in:inbox" in params["q"]
        return {"threads": [{"id": k, "historyId": v["history"]} for k, v in state["threads"].items()]}

    def fake_batch(token, reqs):
        return [{"status": 200, "body": state["threads"][r["path"].split("/")[-1]]["raw"]}
                for r in reqs]
    monkeypatch.setattr(gmail, "_gmail_request", fake_request)
    monkeypatch.setattr(gmail, "_gmail_batch", fake_batch)
    return {"s": s, "state": state, "prov": prov, "app": main_mod.app, "get_db": get_db}


@pytest.fixture
def client(env):
    env["app"].dependency_overrides[env["get_db"]] = lambda: env["s"]
    tok = create_access_token({"sub": ME, "tid": 1})
    with TestClient(env["app"], headers={"Cookie": f"access_token={tok}"}) as c:
        yield c
    env["app"].dependency_overrides.pop(env["get_db"], None)


def _rows(s):
    s.expire_all()
    return {r.thread_id: r for r in s.query(MailTriage).all()}


# ── migrazione ──────────────────────────────────────────────────────────────

def test_migrazione_idempotente():
    from scripts.migrate_mail_triage import migrate
    e = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.tables["users"].create(e)
    Base.metadata.tables["tenants"].create(e)
    Base.metadata.tables["clients"].create(e)
    Base.metadata.tables["projects"].create(e)
    assert migrate(e)["tables_created"] == ["mail_triage", "mail_todos"]
    assert migrate(e)["tables_created"] == []
    cols = {c["name"] for c in inspect(e).get_columns("mail_triage")}
    for c in ("tenant_id", "user_id", "thread_id", "history_id", "project_id",
              "project_suggested_id", "project_confirmed", "summary", "status",
              "priority", "due_date", "requests", "handled", "is_active"):
        assert c in cols


# ── funzioni pure ───────────────────────────────────────────────────────────

def test_clean_result_valida_output_ai():
    r = mt.clean_result({"project_id": 999, "group": "", "status": "boh", "priority": "MAX",
                         "due_date": "non so", "requests": ["a", "", 3] * 3,
                         "title": "x" * 400}, {10})
    assert r["project_suggested_id"] is None
    assert r["group_name"] == "Altro"
    assert r["status"] == "info" and r["priority"] == "normale"
    assert r["due_date"] is None
    assert len(r["requests"]) == 5 and "" not in r["requests"]
    assert len(r["title"]) == 300
    ok = mt.clean_result({"project_id": "10", "group": "IT", "status": "Sollecito",
                          "priority": "urgente", "due_date": "2026-12-11"}, {10})
    assert ok["project_suggested_id"] == 10 and ok["group_name"] is None
    assert ok["status"] == "sollecito" and ok["due_date"] == date(2026, 12, 11)


def test_digest_thread(env):
    raw = env["state"]["threads"]["t1"]["raw"]
    d = mt.digest_thread(raw, {ME})
    assert d["subject"] == "PO Wildside"
    assert d["participants"] == "Stefano Perrina"      # io escluso
    assert d["awaiting_reply"] is True and d["unread"] is True
    assert d["message_count"] == 3
    assert "Da: IO" in d["text"] and "vecchio" not in d["text"]   # citazione tolta
    d2 = mt.digest_thread(env["state"]["threads"]["t2"]["raw"], {ME})
    assert d2["awaiting_reply"] is False                # ultimo messaggio mio


# ── esecuzione ──────────────────────────────────────────────────────────────

def test_run_incrementale(env):
    s, state, prov = env["s"], env["state"], env["prov"]
    res = mt.run_for_user(s, 1)
    assert res["ok"] and res["analyzed"] == 2 and prov.calls == 1
    r = _rows(s)["t1"]
    assert r.title == "Titolo t1" and r.status == "sollecito" and r.priority == "alta"
    assert r.requests == ["Confermare il PO"] and r.history_id == "100"
    assert r.awaiting_reply and r.group_name == "IT"
    # nessun cambiamento → nessuna chiamata AI
    res = mt.run_for_user(s, 1)
    assert res["analyzed"] == 0 and res["skipped"] == 2 and prov.calls == 1
    # cambia solo t2 → rianalizzato solo t2
    state["threads"]["t2"]["history"] = "201"
    res = mt.run_for_user(s, 1)
    assert res["analyzed"] == 1 and prov.calls == 2
    # force → tutti
    assert mt.run_for_user(s, 1, force=True)["analyzed"] == 2


def test_run_thread_archiviato_nascosto_e_ripristinato(env):
    s, state = env["s"], env["state"]
    mt.run_for_user(s, 1)
    t2 = state["threads"].pop("t2")
    mt.run_for_user(s, 1)
    assert _rows(s)["t2"].is_active is False
    state["threads"]["t2"] = t2
    res = mt.run_for_user(s, 1)
    assert _rows(s)["t2"].is_active is True and res["analyzed"] == 0  # analisi riusata


def test_run_errore_ai_riprova_dopo(env):
    s = env["s"]
    env["state"]["prov"] = FakeProvider(fail=True)
    res = mt.run_for_user(s, 1)
    assert res["ok"] and res["errors"] == 2
    r = _rows(s)["t1"]
    assert r.error == "boom" and r.history_id is None
    env["state"]["prov"] = env["prov"]
    assert mt.run_for_user(s, 1)["analyzed"] == 2


def test_progetto_proposto_non_confermato(env):
    s = env["s"]
    env["state"]["prov"] = FakeProvider(project_id=10)
    mt.run_for_user(s, 1)
    r = _rows(s)["t1"]
    assert r.project_suggested_id == 10 and r.project_id is None and not r.project_confirmed


def test_progetto_archiviato_non_proposto(env):
    s = env["s"]
    env["state"]["prov"] = FakeProvider(project_id=11)
    mt.run_for_user(s, 1)
    assert _rows(s)["t1"].project_suggested_id is None


def test_gestito_torna_aperto_con_nuovo_messaggio(env):
    s, state = env["s"], env["state"]
    mt.run_for_user(s, 1)
    u = s.get(User, 1)
    assert mt.set_handled(s, u, "t1", True) and mt.set_handled(s, u, "t2", True)
    state["threads"]["t1"]["history"] = "101"   # nuovo messaggio da altri (ultimo non mio)
    state["threads"]["t2"]["history"] = "202"   # ultimo messaggio mio
    mt.run_for_user(s, 1)
    rows = _rows(s)
    assert rows["t1"].handled is False
    assert rows["t2"].handled is True


def test_conferma_progetto_non_sovrascritta(env):
    s = env["s"]
    mt.run_for_user(s, 1)
    u = s.get(User, 1)
    assert mt.set_project(s, u, "t1", 10)["ok"]
    env["state"]["prov"] = FakeProvider(project_id=None)
    mt.run_for_user(s, 1, force=True)
    r = _rows(s)["t1"]
    assert r.project_id == 10 and r.project_confirmed


def test_senza_provider_o_google(env, monkeypatch):
    from app.services import oauth_providers
    s = env["s"]
    env["state"]["prov"] = None
    assert mt.run_for_user(s, 1)["error"] == "no_provider"
    monkeypatch.setattr(oauth_providers, "get_valid_access_token", lambda db, uid, p: None)
    assert mt.run_for_user(s, 1)["error"] == "not_connected"


def test_gmail_giu_non_nasconde_niente(env, monkeypatch):
    from app.services import gmail
    s = env["s"]
    mt.run_for_user(s, 1)

    def boom(*a, **k):
        raise RuntimeError("401")
    monkeypatch.setattr(gmail, "_gmail_request", boom)
    assert mt.run_for_user(s, 1) == {"ok": False, "error": "gmail_failed"}
    assert all(r.is_active for r in _rows(s).values())


def test_build_view(env):
    s = env["s"]
    env["state"]["prov"] = FakeProvider(project_id=10)
    mt.run_for_user(s, 1)
    v = mt.build_view(s, s.get(User, 1))
    assert v["last_run"]["analyzed"] == 2
    assert v["groups"][0]["project_id"] == 10 and v["groups"][0]["code"] == "PIE2"
    assert v["groups"][0]["counts"]["topics"] == 2
    assert set(v["first"]) == {"t1", "t2"}
    assert [p["code"] for p in v["projects"]] == ["PIE2"]   # archiviato escluso


def test_auto_user_ids(env):
    s = env["s"]
    u = s.get(User, 1)
    assert mt.auto_user_ids(s) == []
    mt.save_prefs(s, u, {"triage_enabled": "1"})
    assert mt.auto_user_ids(s) == [1]
    mt.save_prefs(s, u, {"triage_auto": "0"})
    assert mt.auto_user_ids(s) == []


# ── API ─────────────────────────────────────────────────────────────────────

def test_api_refresh_e_vista(client, env):
    r = client.post("/mail/api/triage/refresh").json()
    assert r["ok"] and r["analyzed"] == 2
    assert len(r["view"]["groups"]) == 1
    assert client.get("/mail/api/triage/prefs").json()["prefs"]["triage_enabled"] is True
    v = client.get("/mail/api/triage").json()
    assert v["groups"][0]["items"][0]["title"].startswith("Titolo")


def test_api_gestito_e_progetto(client, env):
    client.post("/mail/api/triage/refresh")
    assert client.post("/mail/api/triage/t1/handled", data={"handled": "1"}).json()["ok"]
    assert client.post("/mail/api/triage/nope/handled", data={"handled": "1"}).status_code == 404
    assert client.post("/mail/api/triage/t1/project", data={"project_id": "10"}).json()["ok"]
    assert client.post("/mail/api/triage/t1/project", data={"project_id": "999"}).status_code == 403
    v = client.get("/mail/api/triage").json()
    it = [i for g in v["groups"] for i in g["items"] if i["thread_id"] == "t1"][0]
    assert it["handled"] and it["project_id"] == 10 and it["project_confirmed"]
    assert "t1" not in v["first"]


def test_api_prefs_limiti(client):
    p = client.post("/mail/api/triage/prefs",
                    data={"triage_days": 999, "triage_max_threads": 1, "triage_query": "-from:noreply"}).json()["prefs"]
    assert p["triage_days"] == 60 and p["triage_max_threads"] == 5
    assert p["triage_query"] == "-from:noreply"
