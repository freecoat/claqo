"""EMAIL SIMPLE F4 — to-do della posta (v3.5.0-alpha.172.370)."""
from datetime import date, timedelta

import pytest

from app.models.models import MailTodo, Project, ProjectStatus, User
from app.services import mail_todos as mtd
from app.services import mail_triage as mt
from tests.test_mail_triage import _rows, client, env  # noqa: F401 (fixture)


def _user(env):
    env["s"].expire_all()
    return env["s"].get(User, 1)


def _todos(s):
    s.expire_all()
    return s.query(MailTodo).order_by(MailTodo.id).all()


class SentProvider:
    """Risponde all'estrazione degli impegni dalle mail inviate."""
    name = "fake"
    model = "fake-1"

    def __init__(self, todos=None):
        self.calls = 0
        self.todos = todos if todos is not None else [
            {"text": "Mandare a Giulio il DCP corretto", "due_date": "2026-12-18"},
            {"text": "", "due_date": None}, "spazzatura", {"text": "Richiamare Stefano", "due_date": "boh"}]
        self.last = None

    def extract_json(self, system, user, max_tokens=800):
        self.calls += 1
        self.last = (system, user)
        return {"todos": self.todos}


# ── manuali ─────────────────────────────────────────────────────────────────

def test_crea_modifica_completa_elimina(env):
    s = env["s"]
    u = _user(env)
    assert mtd.create(s, u, "   ")["error"] == "empty"
    r = mtd.create(s, u, "  Preparare   preventivo  DI  ", due_date="2026-12-20")
    t = _todos(s)[0]
    assert r["ok"] and t.text == "Preparare preventivo DI" and t.due_date == date(2026, 12, 20)
    assert t.source == "manual" and t.user_id == 1 and t.tenant_id == 1
    assert mtd.update(s, u, t.id, text="Preparare preventivo", due_date=None)["ok"]
    assert _todos(s)[0].due_date is None
    assert mtd.update(s, u, t.id, done=True)["ok"] and _todos(s)[0].done_at is not None
    assert mtd.update(s, u, t.id, done=False)["ok"] and _todos(s)[0].done_at is None
    assert mtd.delete(s, u, t.id)["ok"] and _todos(s)[0].is_active is False
    assert mtd.update(s, u, t.id, done=True)["error"] == "not_found"


def test_progetto_solo_se_visibile(env):
    s = env["s"]
    u = _user(env)
    assert mtd.create(s, u, "x", project_id=999)["error"] == "forbidden_project"
    assert mtd.create(s, u, "x", project_id=10)["ok"]
    t = _todos(s)[0]
    assert mtd.update(s, u, t.id, project_id=999)["error"] == "forbidden_project"


def test_progetto_dal_thread_solo_se_confermato(env):
    s = env["s"]
    env["state"]["prov"] = type(env["prov"])(project_id=10)
    mt.run_for_user(s, 1)
    u = _user(env)
    mtd.create(s, u, "a", thread_id="t1")
    assert _todos(s)[0].project_id is None                 # solo proposto dall'AI
    mt.set_project(s, u, "t1", 10)
    mtd.create(s, u, "b", thread_id="t1")
    assert _todos(s)[1].project_id == 10


def test_elenco_ordine_e_conteggi(env):
    s = env["s"]
    u = _user(env)
    today = date.today()
    mtd.create(s, u, "senza data")
    mtd.create(s, u, "domani", due_date=today + timedelta(days=1))
    mtd.create(s, u, "scaduta", due_date=today - timedelta(days=2))
    mtd.create(s, u, "oggi", due_date=today)
    mtd.create(s, u, "fatta")
    mtd.update(s, u, _todos(s)[-1].id, done=True)
    v = mtd.list_todos(s, u)
    assert [t["text"] for t in v["open"]] == ["scaduta", "oggi", "domani", "senza data"]
    assert [t["text"] for t in v["done"]] == ["fatta"]
    assert v["counts"] == {"open": 4, "overdue": 1, "today": 1}


def test_fatte_vecchie_nascoste(env):
    s = env["s"]
    u = _user(env)
    mtd.create(s, u, "vecchia")
    t = _todos(s)[0]
    t.done, t.done_at = True, mtd._utcnow() - timedelta(days=30)
    s.commit()
    assert mtd.list_todos(s, u)["done"] == []


def test_altro_utente_non_vede(env):
    s = env["s"]
    s.add(User(id=2, tenant_id=1, email="altro@frame.it", full_name="Altro", hashed_password="x",
               role=_user(env).role, is_active=True))
    s.commit()
    mtd.create(s, _user(env), "mia")
    altro = s.get(User, 2)
    assert mtd.list_todos(s, altro)["open"] == []
    assert mtd.update(s, altro, _todos(s)[0].id, done=True)["error"] == "not_found"
    assert mtd.delete(s, altro, _todos(s)[0].id)["error"] == "not_found"


# ── dalle mail ricevute ─────────────────────────────────────────────────────

def test_da_ricevute_solo_se_attivo_e_senza_doppioni(env):
    s = env["s"]
    mt.run_for_user(s, 1)
    assert _todos(s) == []                                   # spento di base
    mt.save_prefs(s, _user(env), {"todo_from_received": "1"})
    res = mt.run_for_user(s, 1, force=True)
    # t1 e t2: status "sollecito" con una richiesta ciascuno (FakeProvider)
    assert res["todos"] == 2
    t = _todos(s)
    assert {x.thread_id for x in t} == {"t1", "t2"} and all(x.source == "received" for x in t)
    assert t[0].due_date == date(2026, 12, 11)
    assert mt.run_for_user(s, 1, force=True)["todos"] == 0   # già presenti


def test_da_ricevute_salta_gestiti_e_info(env):
    s = env["s"]
    mt.run_for_user(s, 1)
    r = _rows(s)
    r["t1"].handled = True
    r["t2"].status = "info"
    s.commit()
    assert mtd.from_received(s, _user(env), [r["t1"], r["t2"]]) == 0


# ── dalle mail inviate ──────────────────────────────────────────────────────

def test_da_inviate_estrae_impegni(env, monkeypatch):
    s = env["s"]
    prov = SentProvider()
    monkeypatch.setattr("app.services.ai_provider.get_provider_for_user", lambda uid, db: prov)
    n = mtd.from_sent(s, 1, subject="Re: DCP", to="giulio@lab.it", thread_id="t2", message_id="m99",
                      body_html="<p>Ciao Giulio, ti mando il DCP corretto entro venerdì.</p>"
                                "<blockquote>Il giorno ieri X ha scritto:</blockquote>")
    assert n == 2 and prov.calls == 1
    t = _todos(s)
    assert [x.text for x in t] == ["Mandare a Giulio il DCP corretto", "Richiamare Stefano"]
    assert t[0].due_date == date(2026, 12, 18) and t[1].due_date is None
    assert all(x.source == "sent" and x.message_id == "m99" and x.thread_id == "t2" for x in t)
    assert "giulio@lab.it" in prov.last[1] and "IMPEGNI" in prov.last[0]
    # stesso messaggio: niente doppioni, niente nuova chiamata
    assert mtd.from_sent(s, 1, subject="x", to="y", thread_id="t2", message_id="m99",
                         body_html="<p>Testo abbastanza lungo da analizzare.</p>") == 0
    assert prov.calls == 1


def test_da_inviate_spento_o_testo_corto(env, monkeypatch):
    s = env["s"]
    prov = SentProvider()
    monkeypatch.setattr("app.services.ai_provider.get_provider_for_user", lambda uid, db: prov)
    assert mtd.from_sent(s, 1, subject="", to="", thread_id=None, message_id="a", body_html="ok") == 0
    mt.save_prefs(s, _user(env), {"todo_from_sent": "0"})
    assert mtd.from_sent(s, 1, subject="", to="", thread_id=None, message_id="b",
                         body_html="<p>Ti mando tutto domani mattina, promesso.</p>") == 0
    assert prov.calls == 0


def test_da_inviate_errore_ai_non_rompe(env, monkeypatch):
    s = env["s"]

    class Boom:
        def extract_json(self, *a, **k):
            raise RuntimeError("giù")
    monkeypatch.setattr("app.services.ai_provider.get_provider_for_user", lambda uid, db: Boom())
    assert mtd.from_sent(s, 1, subject="", to="", thread_id=None, message_id="c",
                         body_html="<p>Ti mando tutto domani mattina, promesso.</p>") == 0


# ── API ─────────────────────────────────────────────────────────────────────

def test_api_todos(client, env):
    c = client
    assert c.post("/mail/api/todos", data={"text": " "}).status_code == 400
    assert c.post("/mail/api/todos", data={"text": "x", "project_id": "abc"}).status_code == 400
    assert c.post("/mail/api/todos", data={"text": "x", "project_id": "999"}).status_code == 403
    r = c.post("/mail/api/todos", data={"text": "Chiamare il lab", "due_date": "2026-12-20",
                                        "project_id": "10"}).json()
    tid = r["id"]
    v = c.get("/mail/api/todos").json()
    assert v["open"][0]["text"] == "Chiamare il lab" and v["open"][0]["project"] == "PIE2"
    assert c.post(f"/mail/api/todos/{tid}", data={"clear": "due_date"}).json()["ok"]
    assert c.get("/mail/api/todos").json()["open"][0]["due_date"] is None
    assert c.post(f"/mail/api/todos/{tid}", data={"done": "1"}).json()["ok"]
    assert c.get("/mail/api/todos").json()["done"][0]["id"] == tid
    assert c.delete(f"/mail/api/todos/{tid}").json()["ok"]
    assert c.delete(f"/mail/api/todos/{tid}").status_code == 404
    p = c.post("/mail/api/triage/prefs", data={"todo_from_sent": "0", "todo_side": "0",
                                              "todo_from_received": "1"}).json()["prefs"]
    assert p["todo_from_sent"] is False and p["todo_side"] is False and p["todo_from_received"] is True


def test_invio_avvia_estrazione_in_background(client, env, monkeypatch):
    from app.services import gmail
    started = {}
    monkeypatch.setattr(gmail, "send_message", lambda db, uid, **kw: {"id": "m1", "threadId": "t9"})
    monkeypatch.setattr(mtd, "from_sent_background", lambda uid, **kw: started.update(uid=uid, **kw))
    r = client.post("/mail/api/send", data={"to": "g@lab.it", "subject": "Re: x", "body": "<p>ciao</p>"})
    assert r.json()["ok"] and started["uid"] == 1
    assert started["thread_id"] == "t9" and started["message_id"] == "m1"
    started.clear()
    client.post("/mail/api/triage/prefs", data={"todo_from_sent": "0"})
    client.post("/mail/api/send", data={"to": "g@lab.it", "subject": "Re: x", "body": "<p>ciao</p>"})
    assert started == {}


def test_background_usa_sessione_propria(env, monkeypatch):
    calls = {}

    def fake_from_sent(db, uid, **kw):
        calls["uid"] = uid
        calls["db_is_env"] = db is env["s"]
    monkeypatch.setattr(mtd, "from_sent", fake_from_sent)
    import threading
    th = []
    real = threading.Thread

    def spy(*a, **k):
        t = real(*a, **k)
        th.append(t)
        return t
    monkeypatch.setattr(mtd.threading, "Thread", spy)
    mtd.from_sent_background(1, subject="", body_html="", to="", thread_id=None, message_id=None)
    th[0].join(5)
    assert calls == {"uid": 1, "db_is_env": False}


def test_api_prefs_svuota_campi_di_testo(client):
    client.post("/mail/api/triage/prefs", data={"team": "Ada — PM — ada@x.it", "internal_domains": "x.it"})
    p = client.post("/mail/api/triage/prefs",
                    data={"work_start": "09:00", "clear": "team,internal_domains,bogus"}).json()["prefs"]
    assert p["team"] == "" and p["internal_domains"] == ""
