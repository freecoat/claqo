"""Post Monitor v2 — lavagna (F1, v3.5.0-alpha.172.325).

Copre: lettura celle (codici rapidi, START/END, previsioni, più fasi, +N,
testo libero), mappa pianificazione→fase (esatta, per inizio, esclusa,
non mappata), fasi automatiche per settimana con START/END e riprese,
cella manuale che vince / svuotata / differenze, previsioni scadute,
API (lettura, scrittura con permesso, impostazioni con permesso, tenant).
"""
from datetime import date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.models import Role
from app.models.models import (Base, Booking, BookingStatus, Client, Job, JobCostLine, PostBoardCell, Project,
                               Tenant, User, UserRole)
from app.services import post_board as pb
from app.services.auth import hash_password

PWD = "Segreta-123!"
MON = date(2026, 3, 2)          # lunedì


@pytest.fixture
def env(monkeypatch, tmp_path):
    import app.database as database
    import app.main as main_mod
    from app.config import settings
    from app.database import get_db

    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False},
                           poolclass=StaticPool, future=True)
    Base.metadata.create_all(engine)
    TS = sessionmaker(bind=engine, expire_on_commit=True, autoflush=False)
    monkeypatch.setattr(database, "engine", engine)
    monkeypatch.setattr(database, "SessionLocal", TS)
    monkeypatch.setattr(settings, "upload_dir", tmp_path)
    monkeypatch.setattr(settings, "session_enforcement", True)
    s = TS()
    s.add_all([Tenant(id=1, name="Frame", slug="t1", is_active=True),
               Tenant(id=2, name="Rivale", slug="rivale", is_active=True)])
    s.flush()
    roles = {
        "adm": Role(tenant_id=1, code="pb_adm", name="Admin", permissions=["view_planning", "edit_post_monitor",
                                                                           "manage_settings_global"],
                    is_system=True, is_active=True),
        "ed": Role(tenant_id=1, code="pb_ed", name="Editor", permissions=["view_planning", "edit_post_monitor"],
                   is_system=True, is_active=True),
        "ro": Role(tenant_id=1, code="pb_ro", name="Lettore", permissions=["view_planning"],
                   is_system=True, is_active=True),
        "r2": Role(tenant_id=2, code="pb_r2", name="Admin2", permissions=["view_planning", "edit_post_monitor",
                                                                          "manage_settings_global"],
                   is_system=True, is_active=True),
    }
    s.add_all(roles.values()); s.flush()
    hp = hash_password(PWD)
    for k, tid, em in (("adm", 1, "adm@t1.it"), ("ed", 1, "ed@t1.it"), ("ro", 1, "ro@t1.it"), ("r2", 2, "a@t2.it")):
        s.add(User(tenant_id=tid, email=em, full_name=em, hashed_password=hp, role=UserRole.staff,
                   role_id=roles[k].id, is_active=True))
    cli = Client(tenant_id=1, name="ACME")
    s.add(cli); s.flush()
    prj = Project(tenant_id=1, code="ART25", title="Artificial", client_id=cli.id,
                  shoot_start=datetime(2026, 2, 16), shoot_end=datetime(2026, 2, 20))
    from app.models.models import ProjectStatus
    idle = Project(tenant_id=1, code="IDLE", title="Fermo", client_id=cli.id, status=ProjectStatus.active)
    s.add_all([prj, idle]); s.flush()
    job = Job(tenant_id=1, code="ART25-J1", title="Post", project_id=prj.id, client_id=cli.id)
    s.add(job); s.flush()
    s.commit()

    def _override():
        yield s
    main_mod.app.dependency_overrides[get_db] = _override
    try:
        yield {"app": main_mod.app, "s": s, "prj": prj.id, "idle": idle.id, "job": job.id}
    finally:
        main_mod.app.dependency_overrides.pop(get_db, None)
        s.close(); engine.dispose()


def book(env, label, start: date, days=1, *, on_line=False, status=BookingStatus.confirmed):
    s = env["s"]
    line = None
    if on_line:
        line = JobCostLine(tenant_id=1, job_id=env["job"], description=label, unit="day")
        s.add(line); s.flush()
    st = datetime.combine(start, datetime.min.time()) + timedelta(hours=9)
    s.add(Booking(tenant_id=1, job_id=env["job"], job_cost_line_id=line.id if line else None,
                  notes=None if on_line else label, start_datetime=st,
                  end_datetime=st + timedelta(days=days - 1, hours=9), status=status))
    s.commit()


def login(env, email):
    c = TestClient(env["app"], follow_redirects=False)
    assert c.post("/auth/login", data={"email": email, "password": PWD, "next": "/"}).status_code == 303
    return c


def cat(env):
    return pb.Catalog(env["s"], 1)


# ── Lettura celle ────────────────────────────────────────────

@pytest.mark.parametrize("raw,canon", [
    ("mx", "MIX"), ("mxs", "MIX START"), ("MXE", "MIX END"), ("cf?", "CONFORM ?"),
    ("co/mx", "COLOR / MIX"), ("color end / conform +2", "COLOR END / CONFORM"),
    ("COLOR START ? / CONFORM", "COLOR START ? / CONFORM"), ("dcp per Venezia", "dcp per Venezia"),
    ("  soft   conform  end ", "SOFT CONFORM END"), ("pme", "PREMIX END"), ("", ""),
])
def test_normalize(env, raw, canon):
    assert cat(env).normalize(raw) == canon


def test_free_text_colored_by_first_word(env):
    t = cat(env).parse("DCP per Venezia")[0]
    assert t["phase"] == "DCP" and t["free"] == "DCP per Venezia"
    assert cat(env).parse("pranzo")[0]["phase"] is None


@pytest.mark.parametrize("label,phase,why", [
    ("Conforming", "CONFORM", None), ("Color correction 4k", "COLOR", None), ("Colorist", "COLOR", None),
    ("DCP 2K", "DCP", None), ("Proiezione VFX", "VFX", None), ("Proiezione", "PRE-FINISHING", None),
    ("DAILIES", None, "excluded"), ("Pranzo di lavoro", None, "unmapped"),
])
def test_map_label(env, label, phase, why):
    assert cat(env).map_label(label) == (phase, why)


# ── Fasi automatiche ─────────────────────────────────────────

def test_auto_weeks_start_end_and_shooting(env):
    book(env, "Conforming", MON, 3, on_line=True)
    book(env, "Conforming", MON + timedelta(weeks=1), 2)
    book(env, "Conforming", MON + timedelta(weeks=2), 1)
    book(env, "Color correction 4k", MON + timedelta(weeks=1), 4)
    book(env, "DAILIES", MON, 1)
    book(env, "Annullata", MON, 1, status=BookingStatus.cancelled)
    book(env, "Pranzo", MON, 1)
    b = pb.board(env["s"], 1, date(2026, 2, 9), date(2026, 3, 30))
    col = next(p for p in b["projects"] if p["code"] == "ART25")
    cells = col["cells"]
    assert cells["2026-02-16"]["text"] == "SHOOTING"
    assert cells["2026-03-02"]["text"] == "CONFORM START"
    # settimana centrale: COLOR (4 giorni) prima di CONFORM (2 giorni)
    assert cells["2026-03-09"]["text"] == "COLOR / CONFORM"
    assert cells["2026-03-16"]["text"] == "CONFORM END"
    assert all(c["source"] == "auto" for c in cells.values())
    assert {"label": "Pranzo", "count": 1} in b["unmapped"]
    assert "IDLE" not in [p["code"] for p in b["projects"]]
    assert "IDLE" in [p["code"] for p in pb.board(env["s"], 1, MON, MON, include_idle=True)["projects"]]


def test_hidden_phases_plus_n(env):
    for lab in ("Conforming", "Color correction 4k", "DCP 2K", "QC"):
        book(env, lab, MON, 1)
    cell = pb.board(env["s"], 1, MON, MON)["projects"][0]["cells"]["2026-03-02"]
    assert cell["hidden"] == 2 and cell["text"].endswith("+2") and len(cell["tokens"]) == 4


# ── Celle manuali ────────────────────────────────────────────

def test_manual_wins_diff_and_clear(env):
    book(env, "Conforming", MON, 2)
    pb.set_cell(env["s"], 1, env["prj"], MON + timedelta(days=3), "co?")   # qualsiasi giorno → lunedì
    env["s"].commit()
    cell = pb.board(env["s"], 1, MON, MON)["projects"][0]["cells"]["2026-03-02"]
    assert cell["source"] == "manual" and cell["text"] == "COLOR ?" and cell["tokens"][0]["forecast"]
    assert cell["auto_text"] == "CONFORM" and cell["diff"] is True
    pb.set_cell(env["s"], 1, env["prj"], MON, "cf")
    env["s"].commit()
    assert pb.board(env["s"], 1, MON, MON)["projects"][0]["cells"]["2026-03-02"]["diff"] is False
    pb.set_cell(env["s"], 1, env["prj"], MON, "")                     # svuotata a mano
    env["s"].commit()
    cell = pb.board(env["s"], 1, MON, MON)["projects"][0]["cells"]["2026-03-02"]
    assert cell["tokens"] == [] and cell["source"] == "manual"
    pb.set_cell(env["s"], 1, env["prj"], MON, None)                   # torna automatica
    env["s"].commit()
    assert pb.board(env["s"], 1, MON, MON)["projects"][0]["cells"]["2026-03-02"]["source"] == "auto"


def test_manual_only_project_and_stale_forecast(env):
    past = pb.monday(date.today()) - timedelta(weeks=3)
    pb.set_cell(env["s"], 1, env["idle"], past, "mx?")
    env["s"].commit()
    col = next(p for p in pb.board(env["s"], 1, past, past)["projects"] if p["code"] == "IDLE")
    assert col["cells"][past.isoformat()]["stale_forecast"] is True


def test_next_phase(env):
    nxt = pb.monday(date.today()) + timedelta(weeks=2)
    pb.set_cell(env["s"], 1, env["prj"], nxt, "dl")
    env["s"].commit()
    col = next(p for p in pb.board(env["s"], 1, nxt - timedelta(weeks=4), nxt)["projects"] if p["code"] == "ART25")
    assert col["next"] == {"week": nxt.isoformat(), "text": "DELIVERIES"}


# ── API ──────────────────────────────────────────────────────

def test_api_board_and_permissions(env):
    book(env, "Conforming", MON, 1)
    ro = login(env, "ro@t1.it")
    b = ro.get("/post-monitor/api/board", params={"start": "2026-03-02", "end": "2026-03-09"}).json()
    assert b["weeks"] == ["2026-03-02", "2026-03-09"] and b["projects"][0]["code"] == "ART25"
    assert ro.put("/post-monitor/api/cell", data={"project_id": env["prj"], "week": "2026-03-02",
                                                  "text": "mx"}).status_code == 403
    ed = login(env, "ed@t1.it")
    r = ed.put("/post-monitor/api/cell", data={"project_id": env["prj"], "week": "2026-03-04", "text": "mx/cf?"})
    assert r.status_code == 200 and r.json()["text"] == "MIX / CONFORM ?"
    assert env["s"].query(PostBoardCell).one().week_start == MON
    assert ed.delete("/post-monitor/api/cell", params={"project_id": env["prj"], "week": "2026-03-02"}).json()["ok"]
    assert ed.get("/post-monitor/api/parse", params={"text": "co/mxe"}).json()["text"] == "COLOR / MIX END"
    # impostazioni: solo con manage_settings_global
    st = ro.get("/post-monitor/api/settings").json()
    assert len(st["phases"]) == len(pb.SEED_PHASES) and st["map"]
    mix = next(p for p in st["phases"] if p["name"] == "MIX")
    assert ed.put(f"/post-monitor/api/settings/phases/{mix['id']}", data={"color": "#123456"}).status_code == 403
    adm = login(env, "adm@t1.it")
    assert adm.put(f"/post-monitor/api/settings/phases/{mix['id']}", data={"color": "#123456"}).json()["color"] == "#123456"
    assert adm.put(f"/post-monitor/api/settings/phases/{mix['id']}", data={"code": "CF"}).status_code == 400
    assert adm.put(f"/post-monitor/api/settings/phases/{mix['id']}", data={"color": "rosso"}).status_code == 400
    r = adm.post("/post-monitor/api/settings/map", data={"label": "  Pranzo  di lavoro", "phase": "ALTRO",
                                                         "include": "false"}).json()
    assert r["label"] == "pranzo di lavoro" and r["include"] is False
    assert adm.post("/post-monitor/api/settings/map", data={"label": "x", "phase": "NON ESISTE"}).status_code == 400
    assert adm.delete(f"/post-monitor/api/settings/map/{r['id']}").json()["ok"]


def test_api_quotes_only_with_quote_permission(env):
    """Preventivi e importi nella scheda progetto solo con view_quotes/view_finance."""
    from app.models.models import Quote
    s = env["s"]
    prj = s.get(Project, env["prj"])
    s.add(Quote(tenant_id=1, number="Q-2026-001", title="Post", project_id=prj.id, client_id=prj.client_id,
                issue_date=date(2026, 3, 1)))
    fin = Role(tenant_id=1, code="pb_fin", name="Preventivi", permissions=["view_planning", "view_quotes"],
               is_system=True, is_active=True)
    s.add(fin); s.flush()
    s.add(User(tenant_id=1, email="fin@t1.it", full_name="fin", hashed_password=hash_password(PWD),
               role=UserRole.staff, role_id=fin.id, is_active=True))
    s.commit()
    book(env, "Conforming", MON, 1)
    params = {"start": "2026-03-02", "end": "2026-03-02"}
    col = login(env, "ro@t1.it").get("/post-monitor/api/board", params=params).json()["projects"][0]
    assert col["code"] == "ART25" and col["quotes"] is None
    col = login(env, "fin@t1.it").get("/post-monitor/api/board", params=params).json()["projects"][0]
    assert [q["number"] for q in col["quotes"]] == ["Q-2026-001"] and "total" in col["quotes"][0]


def test_api_tenant_isolation(env):
    pb.set_cell(env["s"], 1, env["prj"], MON, "cf")
    env["s"].commit()
    c = TestClient(env["app"], follow_redirects=False)
    c.headers["X-Tenant-Slug"] = "rivale"
    c.post("/auth/login", data={"email": "a@t2.it", "password": PWD, "next": "/"})
    b = c.get("/post-monitor/api/board", params={"start": "2026-03-02", "end": "2026-03-02"}).json()
    assert b["projects"] == []
    assert c.put("/post-monitor/api/cell", data={"project_id": env["prj"], "week": "2026-03-02",
                                                 "text": "mx"}).status_code == 404
    st = c.get("/post-monitor/api/settings").json()
    t1_map = env["s"].query(pb.Catalog(env["s"], 1).phases[0].__class__).filter_by(tenant_id=1).first()
    assert all(p["id"] != t1_map.id for p in st["phases"])     # catalogo proprio del tenant 2


def test_page_renders(env):
    r = login(env, "ro@t1.it").get("/post-monitor/")
    assert r.status_code == 200


# ── Importazione dal Google Sheet ────────────────────────────

def _sheet_bytes():
    import io
    from openpyxl import Workbook
    from openpyxl.comments import Comment
    wb = Workbook()
    ws = wb.active
    ws.title = "GLOBAL POST CALENDAR v2"
    ws["A1"] = "GLOBAL POST CALENDAR"
    ws["A5"] = "Job ID ▼"
    for col, job in ((4, "ART25-01"), (5, "ART25-02"), (6, "DOVELAFI-01"), (7, "NUOVO26-01")):
        ws.cell(5, col, job)
    ws["A26"] = datetime(2026, 3, 2)
    ws["A27"] = datetime(2026, 3, 9)
    ws["D26"] = "COLOR / CONFORM +1"
    ws["E26"] = "CONFORM / DCP"
    ws["D27"] = "mx?"
    ws["D27"].comment = Comment("solo se il regista conferma", "M")
    ws["F26"] = "DELIVERIES"
    ws["G26"] = "COLOR"
    pr = wb.create_sheet("PROGETTI")
    pr.append(["Job ID", "Stato", "Col", "Titolo"])
    pr.append(["DOVELAFI-01", "Attivo", "", "Il Progetto Fermo!"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_import_plan_and_apply(env):
    from app.services import post_board_import as pbi
    s = env["s"]
    s.get(Project, env["idle"]).title = "Il progetto fermo"      # abbinabile per titolo a DOVELAFI
    s.commit()
    data = _sheet_bytes()
    p = pbi.plan(s, 1, data)
    rows = {r["code"]: r for r in p["codes"]}
    assert rows["ART25"]["match"] == "code" and rows["ART25"]["cells"] == 3
    assert rows["DOVELAFI"]["match"] == "title" and rows["DOVELAFI"]["project_id"] == env["idle"]
    assert rows["NUOVO26"]["match"] == "none"
    assert p["matched"] == 2 and p["unmatched"] == 1 and p["cells"] == 3
    # cella già scritta a mano in Claqo: lasciata, salvo sovrascrivi
    pb.set_cell(s, 1, env["prj"], MON, "vfx")
    s.commit()
    res = pbi.apply(s, 1, data)
    s.commit()
    assert res == {"written": 2, "skipped": 1, "projects": 2, "unmatched": 1}
    cells = {(c.project_id, c.week_start): c for c in s.query(PostBoardCell).all()}
    assert cells[(env["prj"], MON)].text == "VFX"
    c2 = cells[(env["prj"], MON + timedelta(weeks=1))]
    assert c2.text == "MIX ?" and c2.source == "import" and "regista" in c2.note
    pbi.apply(s, 1, data, overwrite=True)
    s.commit()
    s.expire_all()
    # le due lavorazioni ART25-01/02 unite, "+1" tolto
    assert s.query(PostBoardCell).filter_by(project_id=env["prj"], week_start=MON).one().text == \
        "COLOR / CONFORM / DCP"
    # abbinamento a mano: NUOVO26 su IDLE, DOVELAFI ignorato
    p = pbi.plan(s, 1, data, {"NUOVO26": env["idle"], "DOVELAFI": 0})
    rows = {r["code"]: r for r in p["codes"]}
    assert rows["NUOVO26"]["match"] == "manual" and rows["DOVELAFI"]["match"] == "ignored"


@pytest.mark.parametrize("payload,msg", [(b"non excel", "Excel"), (None, "GLOBAL POST CALENDAR")])
def test_import_bad_files(env, payload, msg):
    import io
    from openpyxl import Workbook
    from app.services import post_board_import as pbi
    if payload is None:
        buf = io.BytesIO()
        Workbook().save(buf)
        payload = buf.getvalue()
    with pytest.raises(pbi.ImportError_) as e:
        pbi.plan(env["s"], 1, payload)
    assert msg in str(e.value)


def test_import_api_permissions(env):
    files = {"file": ("pm.xlsx", _sheet_bytes(),
                      "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")}
    assert login(env, "ed@t1.it").post("/post-monitor/api/import/preview", files=files).status_code == 403
    adm = login(env, "adm@t1.it")
    p = adm.post("/post-monitor/api/import/preview", files=files).json()
    assert p["matched"] == 1 and "_merged" not in p and p["all_projects"]
    r = adm.post("/post-monitor/api/import/apply", files=files, data={"mapping_json": "{\"NUOVO26\": 0}"})
    assert r.status_code == 200 and r.json()["written"] == 2
    assert adm.post("/post-monitor/api/import/preview", files=files,
                    data={"mapping_json": "[1,2"}).status_code == 400
