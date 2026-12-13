"""EMAIL SIMPLE F3 (orari e team, "rispondi entro") e F5 (etichette Gmail)
— v3.5.0-alpha.172.368."""
from datetime import date, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, inspect, text

from app.models.models import Base
from app.services import mail_triage as mt
from tests.test_mail_triage import ME, _rows, client, env  # noqa: F401 (fixture)


# ── migrazione ──────────────────────────────────────────────────────────────

def test_migrazione_aggiunge_colonne():
    from scripts.migrate_mail_triage import migrate
    e = create_engine("sqlite:///:memory:", future=True)
    for t in ("users", "tenants", "clients", "projects"):
        Base.metadata.tables[t].create(e)
    assert migrate(e)["tables_created"] == ["mail_triage", "mail_todos"]
    with e.begin() as c:
        c.execute(text("ALTER TABLE mail_triage DROP COLUMN label_ids"))
        c.execute(text("ALTER TABLE mail_triage DROP COLUMN sender_tz_min"))
    assert sorted(migrate(e)["columns_added"]) == ["label_ids", "sender_tz_min"]
    assert migrate(e)["columns_added"] == []
    cols = {c["name"] for c in inspect(e).get_columns("mail_triage")}
    assert {"label_ids", "sender_tz_min"} <= cols


# ── F3: fuso, orari, "rispondi entro" ───────────────────────────────────────

def test_digest_fuso_mittente_ed_etichette(env):
    d = mt.digest_thread(env["state"]["threads"]["t1"]["raw"], {ME})
    assert d["sender_tz_min"] == 60                       # Date: ... +0100
    assert "INBOX" in d["label_ids"] and "UNREAD" in d["label_ids"]


def _r(**kw):
    base = dict(handled=False, status="da_rispondere", awaiting_reply=True, priority="normale",
                due_date=None, sender_tz_min=0, last_message_at=datetime(2026, 12, 14, 10, 0))
    base.update(kw)
    return SimpleNamespace(**base)


P = {"work_start": "09:00", "work_end": "18:00"}


def test_add_work_hours_salta_sera_e_weekend():
    # venerdì 17:30 + 8 ore lavorative → lunedì 16:30
    assert mt.add_work_hours(datetime(2026, 12, 11, 17, 30), 8, (9, 0), (18, 0)) == datetime(2026, 12, 14, 16, 30)
    # sabato: si parte lunedì alle 9
    assert mt.add_work_hours(datetime(2026, 12, 12, 10, 0), 1, (9, 0), (18, 0)) == datetime(2026, 12, 14, 10, 0)
    # prima dell'orario: si parte alle 9 dello stesso giorno
    assert mt.add_work_hours(datetime(2026, 12, 14, 7, 0), 3, (9, 0), (18, 0)) == datetime(2026, 12, 14, 12, 0)


def test_reply_by_priorita_sollecito_scadenza_fuso():
    assert mt.reply_by(_r(), P) == datetime(2026, 12, 14, 18, 0)                  # lun 10 + 8h
    assert mt.reply_by(_r(priority="urgente"), P) == datetime(2026, 12, 14, 11, 0)
    assert mt.reply_by(_r(status="sollecito", priority="bassa"), P) == datetime(2026, 12, 14, 11, 0)
    # scadenza esplicita accorcia: messaggio lun 15:00, normale → mar 14:00, ma scade lunedì
    r = _r(last_message_at=datetime(2026, 12, 14, 15, 0), due_date=date(2026, 12, 14))
    assert mt.reply_by(r, P) == datetime(2026, 12, 14, 18, 0)
    # mittente a +60: ultimo messaggio 16:30 UTC = 17:30 sua ora → urgente 1h → 9:30 di
    # martedì sua ora = 8:30 UTC
    r = _r(priority="urgente", sender_tz_min=60, last_message_at=datetime(2026, 12, 14, 16, 30))
    assert mt.reply_by(r, P) == datetime(2026, 12, 15, 8, 30)
    # orario personalizzato
    assert mt.reply_by(_r(priority="urgente", last_message_at=datetime(2026, 12, 14, 19, 0)),
                       {"work_start": "08:00", "work_end": "20:00"}) == datetime(2026, 12, 14, 20, 0)


def test_reply_by_none_se_non_serve():
    assert mt.reply_by(_r(status="info"), P) is None
    assert mt.reply_by(_r(handled=True), P) is None
    assert mt.reply_by(_r(awaiting_reply=False), P) is None


def test_parse_team():
    t = mt.parse_team("Giacomo Cappi — DIT — giacomo@frame.it\nMarija | producer | M@Frame.it\n\nSolo Nome")
    assert t[0] == {"name": "Giacomo Cappi", "role": "DIT", "email": "giacomo@frame.it"}
    assert t[1]["email"] == "m@frame.it" and t[2] == {"name": "Solo Nome", "role": "", "email": ""}


def test_vista_reply_by_e_ordine(env):
    s = env["s"]
    mt.run_for_user(s, 1)
    from app.models.models import User
    v = mt.build_view(s, s.get(User, 1))
    items = {it["thread_id"]: it for g in v["groups"] for it in g["items"]}
    assert items["t1"]["reply_by"] and items["t1"]["reply_by"].endswith("Z")   # sollecito aperto
    assert items["t2"]["reply_by"] is None                                     # ultimo messaggio mio
    assert v["first"][0] == "t1"


def test_team_nel_prompt(env):
    s, prov = env["s"], env["prov"]
    seen = {}
    orig = prov.extract_json

    def spy(system, user, max_tokens=3000):
        seen["system"] = system
        return orig(system, user, max_tokens)
    prov.extract_json = spy
    from app.models.models import User
    mt.save_prefs(s, s.get(User, 1), {"team": "Giacomo Cappi — DIT — giacomo@frame.it",
                                      "internal_domains": "frame.it"})
    mt.run_for_user(s, 1, force=True)
    assert "Giacomo Cappi (DIT)" in seen["system"] and "frame.it" in seen["system"]


def test_prefs_orari_validati(env):
    s = env["s"]
    from app.models.models import User
    u = s.get(User, 1)
    with pytest.raises(ValueError):
        mt.save_prefs(s, u, {"work_start": "25:00"})
    s.rollback()
    with pytest.raises(ValueError):
        mt.save_prefs(s, u, {"work_start": "19:00", "work_end": "18:00"})
    s.rollback()
    p = mt.save_prefs(s, u, {"work_start": "8:30", "work_end": "19:00"})
    assert p["work_start"] == "08:30" and p["work_end"] == "19:00"


# ── F5: etichette ───────────────────────────────────────────────────────────

@pytest.fixture
def gm(env, monkeypatch):
    from app.services import gmail
    calls = {"modify": [], "create": []}
    labels = [{"id": "L1", "name": "_PROGETTI/PIE2 Piedone2", "type": "user"},
              {"id": "L2", "name": "ufficio/IT", "type": "user"},
              {"id": "INBOX", "name": "INBOX", "type": "system"}]
    monkeypatch.setattr(gmail, "list_labels", lambda db, uid, counts=False: list(labels))

    def modify(db, uid, tid, add_labels=None, remove_labels=None):
        calls["modify"].append((tid, tuple(add_labels or ()), tuple(remove_labels or ())))
        return True

    def create(db, uid, name, parent=None):
        calls["create"].append(name)
        lab = {"id": "L9", "name": name, "type": "user"}
        labels.append(lab)
        return lab
    monkeypatch.setattr(gmail, "modify_thread", modify)
    monkeypatch.setattr(gmail, "create_label", create)
    return calls


def _user(env):
    from app.models.models import User
    env["s"].expire_all()
    return env["s"].get(User, 1)


def test_quadro_etichette_proposte(env, gm):
    env["state"]["prov"] = type(env["prov"])(project_id=10)
    mt.run_for_user(env["s"], 1)
    ov = mt.labels_overview(env["s"], _user(env))
    g = {r["key"]: r for r in ov["groups"]}
    assert g["p10"]["suggest"] == {"label_id": "L1", "name": "_PROGETTI/PIE2 Piedone2"}
    assert all(l["type"] == "user" for l in ov["labels"])          # niente etichette di sistema


def test_abbina_applica_togli(env, gm):
    s = env["s"]
    env["state"]["prov"] = type(env["prov"])(project_id=10)
    mt.run_for_user(s, 1)
    assert mt.set_label_map(s, _user(env), "p10", "INBOX")["error"] == "bad_label"
    assert mt.set_label_map(s, _user(env), "zzz", "L1")["error"] == "bad_key"
    assert mt.set_label_map(s, _user(env), "p999", "L1")["error"] == "forbidden_project"
    assert mt.set_label_map(s, _user(env), "p10", "L1")["ok"]
    res = mt.apply_group_label(s, _user(env), "p10")
    assert res == {"ok": True, "labeled": 2, "failed": 0}
    assert {c[0] for c in gm["modify"]} == {"t1", "t2"} and all(c[1] == ("L1",) for c in gm["modify"])
    assert "L1" in _rows(s)["t1"].label_ids
    assert mt.apply_group_label(s, _user(env), "p10")["labeled"] == 0        # già fatto
    assert mt.label_thread(s, _user(env), "t1", add=False)["ok"]
    assert "L1" not in _rows(s)["t1"].label_ids
    # nuova etichetta creata in Gmail e abbinata
    r = mt.set_label_map(s, _user(env), "g:IT", create_name="ufficio/Nuova")
    assert r["ok"] and r["label_id"] == "L9" and gm["create"] == ["ufficio/Nuova"]
    # togli abbinamento
    assert mt.set_label_map(s, _user(env), "p10", None)["ok"]
    assert "p10" not in mt.get_prefs(_user(env))["label_map"]


def test_etichetta_automatica_solo_progetti_confermati(env, gm):
    s = env["s"]
    env["state"]["prov"] = type(env["prov"])(project_id=10)
    mt.run_for_user(s, 1)
    mt.set_label_map(s, _user(env), "p10", "L1")
    mt.save_prefs(s, _user(env), {"label_auto": "1"})
    res = mt.run_for_user(s, 1, force=True)
    assert res["labeled"] == 0 and gm["modify"] == []                # solo proposto dall'AI
    mt.set_project(s, _user(env), "t1", 10)
    res = mt.run_for_user(s, 1)
    assert res["labeled"] == 1 and gm["modify"] == [("t1", ("L1",), ())]


def test_gestito_archivia_se_attivo(env, gm):
    s = env["s"]
    mt.run_for_user(s, 1)
    mt.set_handled(s, _user(env), "t1", True)
    assert gm["modify"] == []                                         # opzione spenta
    mt.save_prefs(s, _user(env), {"archive_on_handled": "1"})
    mt.set_handled(s, _user(env), "t1", True)
    mt.set_handled(s, _user(env), "t1", False)
    assert gm["modify"] == [("t1", (), ("INBOX",)), ("t1", ("INBOX",), ())]


# ── API ─────────────────────────────────────────────────────────────────────

def test_api_prefs_ed_etichette(client, env, gm):
    r = client.post("/mail/api/triage/prefs", data={"work_start": "18:00", "work_end": "09:00"})
    assert r.status_code == 400
    r = client.post("/mail/api/triage/prefs", data={"work_start": "08:00", "work_end": "17:00",
                                                    "team": "Ada — PM — ada@x.it", "label_auto": "1",
                                                    "archive_on_handled": "0"})
    p = r.json()["prefs"]
    assert p["work_end"] == "17:00" and p["team"].startswith("Ada") and p["label_auto"] is True
    env["state"]["prov"] = type(env["prov"])(project_id=10)
    assert client.post("/mail/api/triage/refresh").json()["ok"]
    assert client.get("/mail/api/triage/labels").json()["groups"]
    assert client.post("/mail/api/triage/labels/map", data={"key": "p10", "label_id": "INBOX"}).status_code == 400
    assert client.post("/mail/api/triage/labels/apply", data={"key": "p10"}).status_code == 409
    assert client.post("/mail/api/triage/labels/map", data={"key": "p10", "label_id": "L1"}).json()["ok"]
    assert client.post("/mail/api/triage/labels/apply", data={"key": "p10"}).json()["labeled"] == 2
    assert client.post("/mail/api/triage/t1/label", data={"add": "0"}).json()["ok"]
    assert client.post("/mail/api/triage/nope/label", data={"add": "1"}).status_code == 404
    v = client.get("/mail/api/triage").json()
    g = next(g for g in v["groups"] if g["key"] == "p10")
    assert g["label_id"] == "L1" and v["label_prefs"]["label_auto"] is True
