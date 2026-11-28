"""Post Monitor v2 — F5 viste Sale/Personale/Audio, F6 export e link (v3.5.0-alpha.172.328).

Copre: conteggi sale per semestre (lavorati, festivi lavorati, manutenzione da
prenotazione e da indisponibilità, persi/liberi rispetto a oggi), personale
per settimana (progetto, assenza), audio (sale e turni, inizio/fine mix, date
dalla lavagna), API e isolamento tenant, export Excel/PDF (colori, niente
formule, niente importi), link in sola lettura (creazione con permesso, token
solo come impronta, contenuto ridotto, accessi registrati, revoca, scadenza).
"""
import io
from datetime import date, datetime, timedelta

import openpyxl
from fastapi.testclient import TestClient

from app.models.models import (Booking, BookingAssignment, BookingKind, BookingStatus, Job, PostShareLink,
                               Project, Resource, ResourceType, ResourceUnavailability, UnavailabilityKind)
from app.services import post_board as pb
from app.services import post_views as pv
from tests.test_post_board import PWD, env, login  # noqa: F401


def res(env, name, typ=ResourceType.studio, tid=1):
    r = Resource(tenant_id=tid, name=name, type=typ, is_active=True)
    env["s"].add(r); env["s"].commit()
    return r.id


def assign(env, label, rids, start: date, days=1, *, kind=BookingKind.project, job=True):
    s = env["s"]
    st = datetime.combine(start, datetime.min.time()) + timedelta(hours=9)
    en = st + timedelta(days=days - 1, hours=9)
    b = Booking(tenant_id=1, job_id=env["job"] if job else None, notes=label, start_datetime=st, end_datetime=en,
                status=BookingStatus.confirmed, kind=kind)
    s.add(b); s.flush()
    for rid in rids:
        s.add(BookingAssignment(booking_id=b.id, resource_id=rid, start_datetime=st, end_datetime=en))
    s.commit()


def test_rooms_counts(env):
    s = env["s"]
    sala = res(env, "Sala Color 1")
    assign(env, "Color", [sala], date(2026, 3, 2), 2)              # lun-mar: 2 lavorati
    assign(env, "Color", [sala], date(2026, 3, 7))                 # sabato: festivo lavorato
    assign(env, "Manutenzione proiettore", [sala], date(2026, 3, 4), kind=BookingKind.internal_maintenance, job=False)
    s.add(ResourceUnavailability(resource_id=sala, start_date=date(2026, 3, 5), end_date=date(2026, 3, 5),
                                 kind=UnavailabilityKind.other))
    s.commit()
    h1 = pv.rooms(s, 1, 2026, today=date(2026, 3, 9))["rooms"][0]["semesters"]["H1"]
    assert (h1["worked"], h1["holiday_worked"], h1["maintenance"]) == (2, 1, 2)
    assert h1["useful"] + h1["holidays"] == 129                     # lun-ven gen-giu 2026
    # passati (prima del 9/3) non lavorati né in manutenzione = persi; il resto liberi
    assert h1["lost"] + h1["free"] == h1["useful"] - 4
    assert h1["free"] > 0 and h1["lost"] > 0
    assert pv.rooms(s, 2, 2026)["rooms"] == []                     # altro tenant


def test_people_and_absence(env):
    s = env["s"]
    pid = res(env, "Alessio", ResourceType.person_internal)
    assign(env, "Color", [pid], date(2026, 3, 2), 3)
    s.add(ResourceUnavailability(resource_id=pid, start_date=date(2026, 3, 9), end_date=date(2026, 3, 13),
                                 kind=UnavailabilityKind.vacation))
    s.commit()
    out = pv.people(s, 1, date(2026, 3, 2), date(2026, 3, 9))
    row = next(r for r in out["people"] if r["name"] == "Alessio")
    w1 = row["cells"]["2026-03-02"][0]
    assert (w1["label"], w1["kind"], w1["days"], w1["phase"]) == ("Artificial", "project", 3, "COLOR")
    assert row["cells"]["2026-03-09"][0]["label"] == "Ferie" and row["cells"]["2026-03-09"][0]["days"] == 5


def test_audio_rooms_and_board(env):
    s = env["s"]
    mix1, mixer = res(env, "Sala Mix 1"), res(env, "Rodi", ResourceType.person_internal)
    assign(env, "Mix", [mix1, mixer], date(2026, 3, 2), 4)
    other = Project(tenant_id=1, code="DOC1", title="Documentario", client_id=s.get(Job, env["job"]).client_id)
    s.add(other); s.commit()
    pb.set_cell(s, 1, other.id, date(2026, 4, 6), "mx"); s.commit()
    out = pv.audio(s, 1, date(2026, 1, 1), date(2026, 12, 31))
    rows = {r["code"]: r for r in out["projects"]}
    assert rows["ART25"]["rooms"] == {"Sala Mix 1": 4} and rows["ART25"]["mix_start"] == "2026-03-02"
    assert rows["ART25"]["mix_end"] == "2026-03-05" and rows["ART25"]["mixer"] == ["Rodi"]
    assert rows["DOC1"]["source"] == "board" and rows["DOC1"]["mix_start"] == "2026-04-06"
    assert out["totals"] == {"Sala Mix 1": 4}


def test_views_api_permissions_and_tenant(env):
    ro = login(env, "ro@t1.it")
    for v in ("rooms", "people", "audio"):
        assert ro.get(f"/post-monitor/api/views/{v}").status_code == 200
    assert ro.get("/post-monitor/api/views/rooms?year=1800").status_code == 400
    c = TestClient(env["app"], follow_redirects=False)
    c.headers["X-Tenant-Slug"] = "rivale"
    c.post("/auth/login", data={"email": "a@t2.it", "password": PWD, "next": "/"})
    assert c.get("/post-monitor/export/project/%d.pdf" % env["prj"]).status_code == 404


def test_exports(env):
    s = env["s"]
    p = s.get(Project, env["prj"])
    p.title = "=HYPERLINK(\"x\")"
    s.commit()
    sala = res(env, "Sala Color 1")
    assign(env, "Color", [sala], date.today(), 1)
    ro = login(env, "ro@t1.it")
    r = ro.get("/post-monitor/export/board.xlsx")
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    wb = openpyxl.load_workbook(io.BytesIO(r.content))
    ws = wb["Lavagna"]
    assert ws.cell(row=2, column=2).value == "'=HYPERLINK(\"x\")"         # formula neutralizzata
    vals = [c for row in ws.iter_rows(values_only=True) for c in row if c is not None]
    assert "COLOR" in vals
    colored = [c for row in ws.iter_rows() for c in row if c.value == "COLOR"]
    assert colored[0].fill.fgColor.rgb.endswith("CFE2F3")
    assert ro.get("/post-monitor/export/board.xlsx?ids=%d" % env["idle"]).status_code == 200
    assert ro.get("/post-monitor/export/board.xlsx?ids=x").status_code == 400
    assert ro.get("/post-monitor/export/board.pdf").content[:4] == b"%PDF"
    wb2 = openpyxl.load_workbook(io.BytesIO(ro.get("/post-monitor/export/views.xlsx").content))
    assert wb2.sheetnames == ["Sale", "Personale", "Audio"]
    assert ro.get(f"/post-monitor/export/project/{env['prj']}.pdf").content[:4] == b"%PDF"
    assert ro.get("/post-monitor/export/project/99999.pdf").status_code == 404


def test_share_links(env):
    s = env["s"]
    sala = res(env, "Sala Color 1")
    assign(env, "Color", [sala], date.today(), 1)
    pb.set_cell(s, 1, env["prj"], date.today(), "COLOR", note="nota interna riservata"); s.commit()
    ro, ed = login(env, "ro@t1.it"), login(env, "ed@t1.it")
    ed.put(f"/post-monitor/api/sheet/{env['prj']}", data={"po_number": "PO-SEGRETO", "work_type": "POST V+A"})
    assert ro.post("/post-monitor/api/shares", data={"label": "x", "project_ids": str(env["prj"])}).status_code == 403
    assert ed.post("/post-monitor/api/shares", data={"label": "x", "days": 999}).status_code == 400
    assert ed.post("/post-monitor/api/shares", data={"label": "x", "project_ids": "99999"}).status_code == 400
    r = ed.post("/post-monitor/api/shares", data={"label": "Produzione ACME", "project_ids": str(env["prj"]), "days": 7})
    assert r.status_code == 200, r.text
    url = r.json()["url"]
    token = url.rsplit("/", 1)[1]
    link = s.query(PostShareLink).one()
    assert link.token_hash != token and token not in (link.token_hash or "")
    anon = TestClient(env["app"], follow_redirects=False)
    page = anon.get(f"/public/post-board/{token}")
    assert page.status_code == 200 and "Artificial" in page.text and "COLOR" in page.text
    for secret in ("PO-SEGRETO", "nota interna riservata", "Fermo"):
        assert secret not in page.text
    assert "POST V+A" in page.text
    assert page.headers["x-robots-tag"].startswith("noindex")
    assert anon.get(f"/public/post-board/{token}/board.pdf").content[:4] == b"%PDF"
    s.expire_all()
    assert s.query(PostShareLink).one().access_count == 2
    lst = ed.get("/post-monitor/api/shares").json()
    assert lst[0]["state"] == "active" and "url" not in lst[0]
    assert len(ed.get(f"/post-monitor/api/shares/{link.id}/accesses").json()) == 2
    assert anon.get("/public/post-board/nonesiste").status_code == 404
    assert ed.delete(f"/post-monitor/api/shares/{link.id}").json()["state"] == "revoked"
    assert anon.get(f"/public/post-board/{token}").status_code == 410
    # scaduto
    r2 = ed.post("/post-monitor/api/shares", data={"label": "B", "project_ids": str(env["prj"]), "days": 1}).json()
    l2 = s.get(PostShareLink, r2["id"])
    l2.expires_at = datetime.utcnow() - timedelta(minutes=1); s.commit()
    assert anon.get("/public/post-board/" + r2["url"].rsplit("/", 1)[1]).status_code == 410
    # altro tenant non vede né revoca
    c = TestClient(env["app"], follow_redirects=False)
    c.headers["X-Tenant-Slug"] = "rivale"
    c.post("/auth/login", data={"email": "a@t2.it", "password": PWD, "next": "/"})
    assert c.get("/post-monitor/api/shares").json() == []
    assert c.delete(f"/post-monitor/api/shares/{l2.id}").status_code == 404
