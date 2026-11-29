"""α.172.347 — Booking dalle email del cliente: verifica a ore (sovrapposizione
parziale, fasce libere, alternative, giorno chiuso, booking del progetto quel
giorno), creazione in blocco tutto-o-niente, azienda, registrazione."""
from datetime import date, datetime

import pytest

from app.context import reset_tenant_id, set_tenant_id
from app.models import models as m
from app.services import ai_mail_booking as mb

TUE = date(2027, 3, 9)      # martedì
SAT = date(2027, 3, 13)


@pytest.fixture
def t1():
    tok = set_tenant_id(1)
    yield
    reset_tenant_id(tok)


def _tenant(db, tid):
    if not db.get(m.Tenant, tid):
        db.add(m.Tenant(id=tid, name=f"T{tid}", slug=f"t{tid}", default_currency="EUR")); db.flush()


def _book(db, job, res, d, h1, h2, label, tid=1):
    b = m.Booking(tenant_id=tid, job_id=job.id, start_datetime=datetime(d.year, d.month, d.day, h1),
                  end_datetime=datetime(d.year, d.month, d.day, h2), status=m.BookingStatus.tentative, notes=label)
    db.add(b); db.flush()
    for r in res:
        db.add(m.BookingAssignment(booking_id=b.id, resource_id=r.id, start_datetime=b.start_datetime,
                                   end_datetime=b.end_datetime))
    db.flush()
    return b


def _setup(db):
    _tenant(db, 1); _tenant(db, 2)
    c = m.Client(tenant_id=1, name="Wild"); db.add(c); db.flush()
    p = m.Project(tenant_id=1, code="MBK1", title="Mail booking", client_id=c.id); db.add(p); db.flush()
    j = m.Job(tenant_id=1, code="MBK1-J1", title="Post", client_id=c.id, project_id=p.id,
              status=m.JobStatus.active, budget_quoted=0.0); db.add(j); db.flush()
    luca = m.Resource(tenant_id=1, name="Luca MBK", type="person_internal", role="Colorist MBK", is_active=True)
    anna = m.Resource(tenant_id=1, name="Anna MBK", type="person_internal", role="Colorist MBK", is_active=True)
    sala = m.Resource(tenant_id=1, name="Sala MBK", type="studio", is_active=True)
    spia = m.Resource(tenant_id=2, name="Spia MBK", type="person_internal", role="Colorist MBK", is_active=True)
    db.add_all([luca, anna, sala, spia]); db.flush()
    p2 = m.Project(tenant_id=1, code="ALTRO1", title="Altro film", client_id=c.id); db.add(p2); db.flush()
    other = m.Job(tenant_id=1, code="ALTRO-J", title="Altro", client_id=c.id, project_id=p2.id,
                  status=m.JobStatus.active,
                  budget_quoted=0.0); db.add(other); db.flush()
    _book(db, other, [luca], TUE, 9, 12, "COLOR altro film")        # mattina occupata
    _book(db, j, [anna], TUE, 15, 17, "CONFORM")                      # booking del progetto quel giorno
    db.commit()
    return p, j, luca, anna, sala


def test_check(db, t1):
    p, j, luca, anna, sala = _setup(db)
    out = mb.check_booking_requests(db, {"project": "MBK1", "requests": [
        {"date": TUE.isoformat(), "start_time": "14:00", "end_time": "18:00", "what": "COLOR con regista",
         "resources": ["Luca MBK", "Sala MBK"]},                     # pomeriggio libero → ok
        {"date": TUE.isoformat(), "start_time": "10:00", "end_time": "13:00", "what": "COLOR",
         "resources": ["Luca MBK"]},                                 # sovrapposizione parziale
        {"date": SAT.isoformat(), "start_time": "10:00", "end_time": "13:00", "what": "MIX",
         "resources": ["Sala MBK"]},
    ]})
    r0, r1, r2 = out["requests"]
    assert r0["status"] == "ok"
    assert r0["project_bookings_that_day"][0]["what"] == "CONFORM"
    assert r1["status"] == "conflicts" and "COLOR altro film" in r1["resources"][0]["conflicts"][0]
    assert r1["resources"][0]["free_slots_that_day"][0] == "12:00-20:00"
    assert [a["name"] for a in r1["alternatives"]] == ["Anna MBK"]   # stesso ruolo, libera 10-13; altra azienda no
    assert r2["status"] == "closed_day"


def test_propose(db, t1):
    p, j, luca, anna, sala = _setup(db)
    out = mb.propose_booking_requests(db, {"project_id": p.id, "source": "Re: sessioni color", "bookings": [
        {"date": TUE.isoformat(), "start_time": "14:00", "end_time": "18:00", "what": "COLOR con regista",
         "resources": ["Luca MBK", "Sala MBK"]}]})
    b = db.get(m.Booking, out["bookings"][0]["booking_id"])
    assert b.job_id == j.id and b.start_datetime.hour == 14 and len(b.assignments) == 2
    assert "da email del cliente: Re: sessioni color" in b.notes
    with pytest.raises(ValueError):                                   # conflitto a ore
        mb.propose_booking_requests(db, {"project_id": p.id, "bookings": [
            {"date": TUE.isoformat(), "start_time": "11:00", "end_time": "13:00", "what": "COLOR",
             "resources": ["Luca MBK"]}]})
    with pytest.raises(ValueError):                                   # conflitto tra richieste della stessa proposta
        mb.propose_booking_requests(db, {"project_id": p.id, "bookings": [
            {"date": "2027-03-10", "start_time": "10:00", "end_time": "13:00", "what": "A", "resources": ["Anna MBK"]},
            {"date": "2027-03-10", "start_time": "12:00", "end_time": "14:00", "what": "B", "resources": ["Anna MBK"]}]})
    with pytest.raises(ValueError):                                   # sabato senza allow_closed_day
        mb.propose_booking_requests(db, {"project_id": p.id, "bookings": [
            {"date": SAT.isoformat(), "what": "MIX", "resources": ["Sala MBK"]}]})
    with pytest.raises(ValueError):                                   # risorsa di un'altra azienda
        mb.propose_booking_requests(db, {"project_id": p.id, "bookings": [
            {"date": "2027-03-11", "what": "COLOR", "resources": ["Spia MBK"]}]})


def test_registered():
    import app.services.ai_assistant as aa
    from app.services import ai_permissions as ap
    from app.services.ai_tools import to_anthropic_tools
    names = {t["name"] for t in to_anthropic_tools()}
    for n in ("check_booking_requests", "propose_booking_requests"):
        assert n in aa._ACTION_HANDLERS and n in names
    assert ap.required("check_booking_requests") == ("view_planning",)
