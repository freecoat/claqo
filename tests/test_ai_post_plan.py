"""α.172.342 — Piano di post del cliente: lettura fogli (Excel/CSV allegati,
Google Sheet da Drive), verifica con conflitti e alternative, applicazione
(booking giorno per giorno, lavagna per le fasi del cliente, milestone)."""
import io
from datetime import date, datetime

import pytest

from app.context import reset_tenant_id, set_tenant_id
from app.models import models as m
from app.services import ai_post_plan as pp
from app.services.sheet_text import csv_to_text, xlsx_to_text

MON = date(2027, 3, 1)          # lunedì, nessuna festività nazionale vicina


@pytest.fixture
def t1():
    tok = set_tenant_id(1)
    yield
    reset_tenant_id(tok)


def _tenant(db, tid):
    if not db.get(m.Tenant, tid):
        db.add(m.Tenant(id=tid, name=f"T{tid}", slug=f"t{tid}", default_currency="EUR")); db.flush()


def _setup(db, tid=1):
    _tenant(db, tid)
    c = m.Client(tenant_id=tid, name="Wildside"); db.add(c); db.flush()
    p = m.Project(tenant_id=tid, code="DOVE26", title="Dove", client_id=c.id); db.add(p); db.flush()
    j = m.Job(tenant_id=tid, code="J-DOVE", title="Post", client_id=c.id, project_id=p.id,
              status=m.JobStatus.approved, budget_quoted=0.0); db.add(j); db.flush()
    line = m.JobCostLine(tenant_id=tid, job_id=j.id, description="Color correction 4K",
                         quantity_quoted=10, unit="day"); db.add(line); db.flush()
    res = {}
    for n in ("Marco", "Giulia", "Paolo"):
        r = m.Resource(tenant_id=tid, name=n, type="person_internal", role="Colorist", is_active=True)
        db.add(r); db.flush(); res[n] = r
    return p, j, line, res


def _book(db, j, r, d, tid=1):
    b = m.Booking(tenant_id=tid, job_id=j.id, start_datetime=datetime(d.year, d.month, d.day, 10),
                  end_datetime=datetime(d.year, d.month, d.day, 13), status=m.BookingStatus.tentative,
                  notes="DAILIES")
    db.add(b); db.flush()
    db.add(m.BookingAssignment(booking_id=b.id, resource_id=r.id, start_datetime=b.start_datetime,
                               end_datetime=b.end_datetime)); db.flush()


# ── lettura ──────────────────────────────────────────────────────────

def test_xlsx_gantt_to_text():
    from openpyxl import Workbook
    from openpyxl.styles import PatternFill
    wb = Workbook(); ws = wb.active; ws.title = "Piano"
    ws["A1"] = "Fase"; ws["B1"] = datetime(2027, 3, 1); ws["C1"] = datetime(2027, 3, 8); ws["D1"] = datetime(2027, 3, 15)
    ws["A2"] = "COLOR"; ws["B2"] = "COLOR"; ws.merge_cells("B2:C2")
    ws["A3"] = "MIX"; ws["D3"].fill = PatternFill("solid", fgColor="FFEAD1DC")
    buf = io.BytesIO(); wb.save(buf)
    out = xlsx_to_text(buf.getvalue())
    assert "## Foglio: Piano" in out and "B: 2027-03-01" in out
    assert "r2 | A: COLOR | B: COLOR | C: COLOR" in out        # cella unita ripetuta
    assert "D: ■ead1dc" in out                                 # barra colorata
    with pytest.raises(ValueError):
        xlsx_to_text(b"non un excel")
    assert "B: COLOR" in csv_to_text("Fase;Fase2\nX;COLOR\n".encode())


def test_copilot_accepts_xlsx(tmp_path, monkeypatch):
    from openpyxl import Workbook
    from app.services import copilot_attachments as ca
    monkeypatch.setattr(ca, "ATTACHMENT_DIR", tmp_path)
    wb = Workbook(); wb.active["A1"] = "GRADING"; buf = io.BytesIO(); wb.save(buf)
    meta = ca.save_attachment("piano.xlsx", buf.getvalue(), user_id=7)
    assert meta["kind"] == "text" and "A: GRADING" in meta["extracted_text"]
    with pytest.raises(ValueError):
        ca.save_attachment("finto.xlsx", b"%PDF-1.4", user_id=7)


def test_read_google_sheet(db, t1, monkeypatch):
    import httpx
    from openpyxl import Workbook
    from app.services import oauth_providers as oauth
    u = type("U", (), {"id": 5})()
    assert pp.read_google_sheet(db, {"url": "https://docs.google.com/spreadsheets/d/" + "a" * 30 + "/edit"},
                                user=u)["needs_connection"] is True
    with pytest.raises(ValueError):
        pp.read_google_sheet(db, {"url": "https://example.com/foglio"}, user=u)

    monkeypatch.setattr(oauth, "get_token", lambda *a: type("T", (), {"scopes": "x/auth/drive.readonly"})())
    monkeypatch.setattr(oauth, "get_valid_access_token", lambda *a: "tok")
    wb = Workbook(); wb.active["A1"] = "MIX"; buf = io.BytesIO(); wb.save(buf)
    seen = []

    def handler(req):
        seen.append(req)
        assert req.headers["Authorization"] == "Bearer tok"
        if req.url.path.endswith("/export"):
            return httpx.Response(200, content=buf.getvalue())
        return httpx.Response(200, json={"name": "Piano Dove", "mimeType": "application/vnd.google-apps.spreadsheet"})

    real = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    out = pp.read_google_sheet(db, {"url": "https://docs.google.com/spreadsheets/d/" + "b" * 30 + "/edit#gid=0"}, user=u)
    assert out["ok"] and out["name"] == "Piano Dove" and "A: MIX" in out["content"]
    assert "b" * 30 in str(seen[0].url)


# ── verifica ─────────────────────────────────────────────────────────

def test_check_conflicts_and_alternatives(db, t1):
    p, j, line, res = _setup(db)
    _book(db, j, res["Marco"], date(2027, 3, 3))
    db.add(m.ResourceUnavailability(resource_id=res["Marco"].id, start_date=date(2027, 3, 4),
                                    end_date=date(2027, 3, 4), kind=m.UnavailabilityKind.vacation,
                                    status=m.UnavailabilityStatus.approved))
    _book(db, j, res["Giulia"], date(2027, 3, 2))
    db.commit()
    out = pp.check_post_plan(db, {"project": "dove26", "phases": [
        {"name": "COLOR", "start": "2027-03-01", "end": "2027-03-07", "resources": ["Marco"]},
        {"name": "SHOOTING", "start": "2027-02-01", "end": "2027-02-10", "ours": False},
    ]})
    color = out["phases"][0]
    assert color["status"] == "conflicts" and color["working_days"] == 5
    assert color["board_phase"] == "COLOR"
    assert color["cost_lines"][0]["job_cost_line_id"] == line.id
    conf = color["resources"][0]["conflicts"]
    assert set(conf) == {"2027-03-03", "2027-03-04"} and "assenza vacation" in conf["2027-03-04"][0]
    alts = [a["name"] for a in color["alternatives"]]
    assert alts == ["Paolo", "Giulia"]                         # Paolo libero tutti i giorni
    assert out["phases"][1]["status"] == "client_phase"
    assert out["summary"] == {"ok": 0, "conflicts": 1, "no_resource": 0, "client_phase": 1}


def test_check_other_tenant_project_hidden(db, t1):
    p, *_ = _setup(db, tid=2)
    db.commit()
    with pytest.raises(ValueError):
        pp.check_post_plan(db, {"project_id": p.id, "phases": [{"name": "MIX", "start": "2027-03-01"}]})


# ── applicazione ─────────────────────────────────────────────────────

def test_apply_plan(db, t1):
    p, j, line, res = _setup(db)
    db.commit()
    out = pp.propose_post_plan(db, {
        "project_id": p.id, "plan_source": "https://docs.google.com/spreadsheets/d/xyz",
        "bookings": [{"phase": "COLOR", "job_cost_line_id": line.id, "resource": "Paolo",
                      "start": "2027-03-04", "end": "2027-03-09"}],
        "board_phases": [{"phase": "SHOOTING", "start": "2027-02-01", "end": "2027-02-17"},
                         {"phase": "deliveries", "start": "2027-04-05", "forecast": True}],
        "milestones": [{"title": "Consegna DCP", "date": "2027-04-09"}],
    })
    db.commit()
    days = [b["date"] for b in out["bookings"]]
    assert days == ["2027-03-04", "2027-03-05", "2027-03-08", "2027-03-09"]     # weekend saltato
    bks = db.query(m.Booking).filter(m.Booking.job_id == j.id).all()
    assert all(b.job_cost_line_id == line.id and b.notes.startswith("COLOR") for b in bks)
    cells = {c.week_start: c.text for c in db.query(m.PostBoardCell).filter_by(project_id=p.id)}
    assert cells[date(2027, 2, 1)] == "SHOOTING START" and cells[date(2027, 2, 15)] == "SHOOTING END"
    assert cells[date(2027, 4, 5)] == "DELIVERIES ?"
    assert db.query(m.ProjectMilestone).filter_by(project_id=p.id, title="Consegna DCP").count() == 1
    sheet = db.query(m.PostProjectSheet).filter_by(project_id=p.id).one()
    assert sheet.post_plan_status == "yes" and sheet.post_plan_url.endswith("/xyz")

    # stesso giorno di nuovo → conflitto, tutto o niente
    with pytest.raises(ValueError, match="Conflitto"):
        pp.propose_post_plan(db, {"project_id": p.id, "bookings": [
            {"phase": "COLOR", "resource": "Paolo", "start": "2027-03-09", "end": "2027-03-09"}]})
    skipped = pp.propose_post_plan(db, {"project_id": p.id, "bookings": [
        {"phase": "COLOR", "resource": "Paolo", "start": "2027-03-09", "end": "2027-03-10", "skip_busy_days": True}]})
    assert [b["date"] for b in skipped["bookings"]] == ["2027-03-10"] and len(skipped["skipped_days"]) == 1

    # fase del cliente nella stessa settimana di un booking: la cella tiene anche COLOR
    pp.propose_post_plan(db, {"project_id": p.id, "board_phases": [
        {"phase": "VFX", "start": "2027-03-08", "end": "2027-03-08"}]})
    cell = db.query(m.PostBoardCell).filter_by(project_id=p.id, week_start=date(2027, 3, 8)).one()
    assert cell.text.startswith("COLOR") and cell.text.endswith("VFX")

    # persona + sala sullo stesso booking
    sala = m.Resource(tenant_id=1, name="Sala Color 1", type="studio", is_active=True); db.add(sala); db.commit()
    two = pp.propose_post_plan(db, {"project_id": p.id, "bookings": [
        {"phase": "COLOR", "resource": "Giulia", "resources": ["Sala Color 1"], "start": "2027-03-15"}]})
    bk = db.query(m.Booking).filter(m.Booking.start_datetime >= datetime(2027, 3, 15)).one()
    assert two["bookings"][0]["resources"] == ["Giulia", "Sala Color 1"]
    assert db.query(m.BookingAssignment).filter_by(booking_id=bk.id).count() == 2


def test_apply_needs_job_when_ambiguous(db, t1):
    p, j, line, res = _setup(db)
    db.add(m.Job(tenant_id=1, code="J-DOVE-2", title="Audio", client_id=p.client_id, project_id=p.id,
                 status=m.JobStatus.approved, budget_quoted=0.0))
    db.commit()
    with pytest.raises(ValueError, match="Indica il job"):
        pp.propose_post_plan(db, {"project_id": p.id, "bookings": [
            {"phase": "MIX", "resource": "Paolo", "start": "2027-03-01"}]})
