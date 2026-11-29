"""α.172.341 — Strumenti AI dell'archivio supporti (MAM): ricerca con filtri
d'archivio, scheda, location, creazione e spostamento. Azienda e permessi."""
import pytest

from app.context import reset_tenant_id, set_tenant_id
from app.models import models as m
from app.services import ai_mam as mam
from app.services import ai_permissions as ap


@pytest.fixture
def t1():
    tok = set_tenant_id(1)
    yield
    reset_tenant_id(tok)


def _tenant(db, tid):
    if not db.get(m.Tenant, tid):
        db.add(m.Tenant(id=tid, name=f"T{tid}", slug=f"t{tid}", default_currency="EUR")); db.flush()


def _loc(db, name, code, tid=1, active=True):
    _tenant(db, tid)
    l = m.PhysicalLocation(tenant_id=tid, name=name, code=code, kind="archive", is_active=active)
    db.add(l); db.flush()
    return l


def _asset(db, label, *, tid=1, kind=m.PhysicalAssetKind.hdd, **kw):
    _tenant(db, tid)
    a = m.PhysicalAsset(tenant_id=tid, label=label, kind=kind, **kw)
    db.add(a); db.flush()
    return a


def test_registered_with_permissions():
    import app.services.ai_assistant as aa
    from app.services.ai_tools import to_anthropic_tools
    names = {t["name"] for t in to_anthropic_tools()}
    for n in mam.MAM_TOOL_NAMES:
        assert n in aa._ACTION_HANDLERS and n in names
        assert ap.required(n) == ("manage_assets",)
    assert aa._ACTION_HANDLERS["query_physical_assets"] is mam.query_physical_assets


def test_search_text_before_limit_and_filters(db, t1):
    arch = _loc(db, "Archivio piano -1", "LOC01")
    c = m.Client(tenant_id=1, name="Wildside"); db.add(c); db.flush()
    p = m.Project(tenant_id=1, code="DOVE26", title="Dove", client_id=c.id); db.add(p); db.flush()
    target = _asset(db, "HDD 001", volume="DOVE_GRADING", project_id=p.id, location_id=arch.id,
                    box="B12", owner_type=m.AssetOwnerType.client, owner_client_id=c.id)
    for i in range(40):                                   # più recenti del target
        _asset(db, f"HDD {100 + i}", volume=f"ALTRO_{i}")
    _asset(db, "HDD 999", volume="DOVE_GRADING_OLD", archive_status="out")
    _asset(db, "HDD X", tid=2, volume="DOVE_GRADING")     # altra azienda
    db.commit()

    out = mam.query_physical_assets(db, {"q": "dove grading", "limit": 5})
    assert {r["label"] for r in out["assets"]} == {"HDD 001", "HDD 999"}
    assert mam.query_physical_assets(db, {"project": "dove26"})["total"] == 1
    assert mam.query_physical_assets(db, {"client": "wildside"})["assets"][0]["id"] == target.id
    row = mam.query_physical_assets(db, {"location": "loc01"})["assets"][0]
    assert row["location"] == "Archivio piano -1" and row["position"] == "B12"
    assert mam.query_physical_assets(db, {"archive_status": "out"})["total"] == 1
    assert mam.query_physical_assets(db, {"unassigned": True})["total"] == 40
    with pytest.raises(ValueError):
        mam.query_physical_assets(db, {"archive_status": "boh"})
    with pytest.raises(ValueError):
        mam.query_physical_assets(db, {"location": "inesistente"})


def test_detail_and_locations(db, t1):
    l1, l2 = _loc(db, "Accoglienza", "LOC01"), _loc(db, "Sala 3", "LOC02")
    a = _asset(db, "LTO 042", kind=m.PhysicalAssetKind.lto, location_id=l1.id)
    db.commit()
    mam.propose_asset_location_move(db, {"assets": ["lto 042"], "location": "sala 3"})
    db.commit()
    d = mam.query_physical_asset_detail(db, {"asset": "LTO 042"})
    assert d["id"] == a.id and d["location"] == "Sala 3"
    assert d["location_moves"][0]["from"] == "Accoglienza" and d["location_moves"][0]["to"] == "Sala 3"
    locs = {r["name"]: r["assets"] for r in mam.query_physical_locations(db, {})["locations"]}
    assert locs == {"Accoglienza": 0, "Sala 3": 1}


def test_create_asset(db, t1):
    _loc(db, "Archivio", "LOC01")
    c = m.Client(tenant_id=1, name="Fandango"); db.add(c); db.flush()
    db.commit()
    out = mam.propose_physical_asset(db, {"kind": "ssd", "label": "SSD Fandango 01", "client": "fandango",
                                          "location": "archivio", "box": "B3", "deposited_at": "2026-11-20"})
    db.commit()
    a = db.get(m.PhysicalAsset, out["physical_asset_id"])
    assert a.tenant_id == 1 and a.owner_type == m.AssetOwnerType.client and a.owner_client_id == c.id
    assert a.location_id and a.qr_code_token and a.box == "B3"
    assert db.query(m.PhysicalAssetLocationMove).filter_by(physical_asset_id=a.id).count() == 1
    with pytest.raises(ValueError):
        mam.propose_physical_asset(db, {"kind": "floppy", "label": "x"})


def test_move_skips_out_and_other_tenant(db, t1):
    l = _loc(db, "Sala 1", "LOC01")
    _loc(db, "Disattivata", "LOC09", active=False)
    a = _asset(db, "HDD A")
    b = _asset(db, "HDD B", archive_status="out")
    x = _asset(db, "HDD Z", tid=2)
    db.commit()
    out = mam.propose_asset_location_move(db, {"physical_asset_ids": [a.id, b.id], "location_id": l.id})
    assert out["moved"] == ["HDD A"] and out["skipped_out"] == ["HDD B"]
    with pytest.raises(ValueError):
        mam.propose_asset_location_move(db, {"physical_asset_ids": [x.id], "location_id": l.id})
    with pytest.raises(ValueError):
        mam.propose_asset_location_move(db, {"physical_asset_ids": [a.id], "location": "disattivata"})
