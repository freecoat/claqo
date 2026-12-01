"""α.172.348 — Prenotazione richieste KDM dall'assistente: verifica (sala,
server/credenziale, CPL, finestra, doppioni), registrazione in blocco
tutto-o-niente, azienda, registrazione strumenti e permessi."""
from datetime import datetime

import pytest

from app.context import reset_tenant_id, set_tenant_id
from app.models import models as m
from app.services import ai_kdm_booking as kb

UUID = "urn:uuid:11111111-2222-3333-4444-555555555555"


@pytest.fixture
def t1():
    tok = set_tenant_id(1)
    yield
    reset_tenant_id(tok)


def _tenant(db, tid):
    if not db.get(m.Tenant, tid):
        db.add(m.Tenant(id=tid, name=f"T{tid}", slug=f"t{tid}", default_currency="EUR")); db.flush()


def _setup(db):
    _tenant(db, 1); _tenant(db, 2)
    nuovo = m.CinemaFacility(tenant_id=1, name="Cinema Nuovo KB", city="Milano")
    multi = m.CinemaFacility(tenant_id=1, name="Multisala KB", city="Roma")
    spia = m.CinemaFacility(tenant_id=2, name="Cinema Spia KB", city="Milano")
    db.add_all([nuovo, multi, spia]); db.flush()
    srv = m.CinemaServer(tenant_id=1, facility_id=nuovo.id, manufacturer="doremi", serial="DOR123",
                         cert_pem="-----BEGIN CERTIFICATE-----\nX\n-----END CERTIFICATE-----",
                         cert_thumbprint="ABC", cert_expires_at=datetime(2027, 3, 15))
    db.add_all([srv,
                m.CinemaServer(tenant_id=1, facility_id=multi.id, manufacturer="gdc", serial="G1"),
                m.CinemaServer(tenant_id=1, facility_id=multi.id, manufacturer="gdc", serial="G2")])
    cpl = m.DcpCpl(tenant_id=1, cpl_uuid=UUID, content_title_text="FILMKB_FTR_S_IT-XX_51_2K")
    db.add(cpl); db.flush()
    db.commit()
    return nuovo, multi, srv, cpl


def test_check(db, t1):
    nuovo, multi, srv, cpl = _setup(db)
    old = m.KdmRequest(tenant_id=1, requested_title="Film KB", target_facility_id=nuovo.id,
                       valid_from=datetime(2027, 3, 1), valid_to=datetime(2027, 3, 31), status="received")
    db.add(old); db.commit()
    out = kb.check_kdm_requests(db, {"requests": [
        {"title": "Film KB", "cpl_uuid": UUID, "facility": "cinema nuovo kb",
         "valid_from": "2027-03-10", "valid_to": "2027-03-20"},
        {"title": "Film KB", "facility": "Multisala KB", "valid_from": "2027-03-10", "valid_to": "2027-03-12"},
        {"title": "Film KB", "facility": "Cinema Spia KB", "valid_from": "2027-03-10", "valid_to": "2027-03-12"},
        {"title": "Film KB", "facility": "Nuovo KB", "valid_from": "2025-01-01", "valid_to": "2025-01-05"},
    ]})
    a, b, c, d = out["requests"]
    assert a["facility"]["facility_id"] == nuovo.id and a["server_id"] == srv.id
    assert a["valid_to"] == datetime(2027, 3, 20, 23, 59)
    assert a["credential"]["source"] == "server_cert" and a["credential"]["cert_expires_before_window_end"]
    assert a["cpl_auto_link"] and a["cpl_candidates"][0]["dcp_cpl_id"] == cpl.id
    assert a["duplicates"][0]["kdm_request_id"] == old.id and a["status"] == "check"
    assert "server_id" not in b and any("più server" in x for x in b["issues"])
    assert b["credential"]["source"] == "missing"
    assert "facility_new" in c and "facility" not in c          # sala di un'altra azienda invisibile
    assert any("già finita" in x for x in d["issues"])
    with pytest.raises(ValueError):
        kb.check_kdm_requests(db, {"requests": [{"title": "x", "valid_from": "2027-03-10",
                                                 "valid_to": "2027-03-01"}]})


def test_propose(db, t1):
    nuovo, multi, srv, cpl = _setup(db)
    out = kb.propose_kdm_requests(db, {"source": "Re: chiavi Film KB", "requests": [
        {"title": "Film KB", "cpl_uuid": UUID, "facility": "Cinema Nuovo KB",
         "valid_from": "2027-03-10", "valid_to": "2027-03-20"},
        {"title": "Film KB", "facility": "Cinema Torino KB", "city": "Torino", "create_facility": True,
         "serials": ["SN9"], "valid_from": "2027-03-10 14:00", "valid_to": "2027-03-12"},
    ]})
    r1, r2 = (db.get(m.KdmRequest, x["kdm_request_id"]) for x in out["requests"])
    assert r1.status == "matched" and r1.dcp_cpl_id == cpl.id and r1.target_server_id == srv.id
    assert "Re: chiavi Film KB" in r1.notes
    c1 = db.query(m.KdmRequestCertificate).filter_by(kdm_request_id=r1.id).all()
    assert len(c1) == 1 and c1[0].kind == "cert" and c1[0].cert_thumbprint == "ABC"
    ev = {e.event_type for e in db.query(m.KdmRequestEvent).filter_by(kdm_request_id=r1.id)}
    assert ev == {"created", "transition"}
    fac2 = db.get(m.CinemaFacility, r2.target_facility_id)
    assert fac2.name == "Cinema Torino KB" and fac2.tenant_id == 1
    assert r2.status == "received" and r2.valid_from == datetime(2027, 3, 10, 14, 0)
    assert db.query(m.KdmRequestCertificate).filter_by(kdm_request_id=r2.id, kind="serial").one().serial == "SN9"


@pytest.mark.parametrize("req,msg", [
    ({"title": "Film KB", "facility": "Sconosciuto KB", "valid_from": "2027-03-10", "valid_to": "2027-03-12"},
     "create_facility"),
    ({"title": "Film KB", "facility": "Cinema Nuovo KB", "valid_from": "2027-03-10"}, "valid_to"),
    ({"title": "Film KB", "facility": "Cinema Nuovo KB", "valid_from": "2025-01-01", "valid_to": "2025-01-02"},
     "finita"),
    ({"facility": "Cinema Nuovo KB", "valid_from": "2027-03-10", "valid_to": "2027-03-12"}, "titolo"),
    ({"title": "Film KB", "facility": "Cinema Nuovo KB", "valid_from": "2027-03-10", "valid_to": "2027-03-12",
      "delivery_method": "piccione"}, "consegna"),
])
def test_propose_rejects(db, t1, req, msg):
    _setup(db)
    with pytest.raises(ValueError, match=msg):
        kb.propose_kdm_requests(db, {"requests": [req]})


def test_propose_duplicates(db, t1):
    nuovo, *_ = _setup(db)
    one = {"title": "Film KB", "facility": "Cinema Nuovo KB", "valid_from": "2027-03-10", "valid_to": "2027-03-12"}
    with pytest.raises(ValueError, match="stessa proposta"):
        kb.propose_kdm_requests(db, {"requests": [one, one]})
    db.rollback()
    kb.propose_kdm_requests(db, {"requests": [one]}); db.commit()
    with pytest.raises(ValueError, match="allow_duplicate"):
        kb.propose_kdm_requests(db, {"requests": [one]})
    db.rollback()
    out = kb.propose_kdm_requests(db, {"requests": [{**one, "allow_duplicate": True}]})
    assert out["ok"]


def test_registered():
    import app.services.ai_assistant as aa
    from app.services import ai_permissions as ap
    from app.services.ai_tools import to_anthropic_tools
    names = {t["name"] for t in to_anthropic_tools()}
    for n in ("check_kdm_requests", "propose_kdm_requests"):
        assert n in aa._ACTION_HANDLERS and n in names
        assert ap.required(n) == ("manage_kdm",)
