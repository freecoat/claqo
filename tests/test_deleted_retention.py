"""v3.5.0-alpha.172.374 — storico dei file eliminati.

Matteo 16/12/2026: la scheda dei file cancellati (non archiviati) resta per
qualche mese (6), poi si cancella anche lo storico.
"""
from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.models.models import (
    Asset, AssetAccessAction, AssetAccessLog, AssetContentState, AssetMembership, AssetProposedState,
    AssetType, Base, DestructionRequest, PhysicalAsset, PhysicalAssetKind,
    Tenant, User, UserRole,
)
from app.services import deleted_retention as dr


@pytest.fixture
def s(monkeypatch, tmp_path):
    from app.config import settings
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False},
                           poolclass=StaticPool, future=True)
    Base.metadata.create_all(engine)
    monkeypatch.setattr(settings, "upload_dir", tmp_path)
    S = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    db = S()
    db.add(Tenant(id=1, name="T1", slug="t1", is_active=True))
    db.flush()
    db.add(User(id=1, tenant_id=1, email="u@t1.it", full_name="U", hashed_password="x",
                role=UserRole.staff, is_active=True))
    db.commit()
    yield db
    db.close()
    engine.dispose()


def _asset(db, name, state, closed=None, thumb=None):
    a = Asset(tenant_id=1, filename=name, original_name=name, file_path=f"/up/{name}",
              file_size=1, mime_type="video/mp4", asset_type=AssetType.video,
              proposed_state=AssetProposedState.confirmed, content_state=state, uploaded_by=1,
              thumbnail_path=thumb)
    db.add(a)
    db.flush()
    if closed:
        db.add(DestructionRequest(tenant_id=1, asset_id=a.id, reason="x", status="done",
                                  closed_at=closed))
    return a


def test_add_months_calendar():
    assert dr._add_months(datetime(2026, 8, 31), 6) == datetime(2027, 2, 28)
    assert dr._add_months(datetime(2026, 1, 15), 6) == datetime(2026, 7, 15)


def test_purge_only_expired_deleted(s, tmp_path):
    now = datetime(2026, 12, 16)
    thumb = tmp_path / "thumb_old.jpg"
    thumb.write_bytes(b"x")
    old = _asset(s, "old.mov", AssetContentState.deleted, closed=datetime(2026, 6, 1), thumb=str(thumb))
    fresh = _asset(s, "fresh.mov", AssetContentState.deleted, closed=datetime(2026, 10, 1))
    archived = _asset(s, "lto.mov", AssetContentState.archived_only, closed=datetime(2025, 1, 1))
    online = _asset(s, "on.mov", AssetContentState.online)
    pa = PhysicalAsset(tenant_id=1, kind=PhysicalAssetKind.hdd, label="HD01")
    s.add(pa)
    s.flush()
    s.add_all([
        AssetMembership(tenant_id=1, physical_asset_id=pa.id, asset_id=old.id),
        AssetAccessLog(tenant_id=1, asset_id=old.id, action=AssetAccessAction.view),
    ])
    s.commit()
    assert dr.expired_asset_ids(s, 1, now) == [old.id]
    assert dr.purge_on(s, fresh).date().isoformat() == "2027-04-01"
    assert dr.purge_on(s, archived) is None and dr.purge_on(s, online) is None

    assert dr.purge_expired(s, now=now) == 1
    s.commit()
    left = {a.filename for a in s.query(Asset).all()}
    assert left == {"fresh.mov", "lto.mov", "on.mov"}
    assert s.query(AssetMembership).count() == 0
    assert s.query(AssetAccessLog).count() == 0
    assert s.query(DestructionRequest).filter_by(asset_id=old.id).count() == 0
    assert not thumb.exists()          # miniatura generata da Claqo: tolta
    assert s.get(PhysicalAsset, pa.id) is not None   # il supporto resta


def test_zero_months_never_purges(s):
    _asset(s, "old.mov", AssetContentState.deleted, closed=datetime(2020, 1, 1))
    dr.set_months(s, 1, 0)
    s.commit()
    assert dr.expired_asset_ids(s, 1, datetime(2026, 12, 16)) == []
    with pytest.raises(ValueError):
        dr.set_months(s, 1, 999)


def test_months_setting_changes_deadline(s):
    a = _asset(s, "a.mov", AssetContentState.deleted, closed=datetime(2026, 10, 1))
    s.commit()
    assert dr.expired_asset_ids(s, 1, datetime(2026, 12, 16)) == []
    dr.set_months(s, 1, 1)
    s.commit()
    assert dr.expired_asset_ids(s, 1, datetime(2026, 12, 16)) == [a.id]


def test_purge_keeps_other_links_without_asset(s):
    a = _asset(s, "old.mov", AssetContentState.deleted, closed=datetime(2026, 1, 1))
    child = _asset(s, "child.mov", AssetContentState.online)
    child.parent_asset_id = a.id
    s.commit()
    dr.purge_expired(s, now=datetime(2026, 12, 16))
    s.commit()
    s.expire_all()
    assert s.get(Asset, child.id).parent_asset_id is None


def test_retention_api_admin_only(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    import app.database as database
    import app.main as main_mod
    from app.config import settings
    from app.database import get_db
    from app.models import Role
    from app.services.auth import create_access_token

    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False},
                           poolclass=StaticPool, future=True)
    Base.metadata.create_all(engine)
    S = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(database, "engine", engine)
    monkeypatch.setattr(database, "SessionLocal", S)
    monkeypatch.setattr(settings, "upload_dir", tmp_path)
    db = S()
    db.add(Tenant(id=1, name="T1", slug="t1", is_active=True))
    db.flush()
    ra = Role(tenant_id=1, code="admin", name="Admin", is_system=True, is_active=True,
              permissions=["manage_roles"])
    rv = Role(tenant_id=1, code="viewer", name="Viewer", is_system=True, is_active=True, permissions=[])
    db.add_all([ra, rv])
    db.flush()
    db.add_all([
        User(tenant_id=1, email="ad@t1.it", full_name="Ada", hashed_password="x",
             role=UserRole.admin, role_id=ra.id, is_active=True),
        User(tenant_id=1, email="vi@t1.it", full_name="Vi", hashed_password="x",
             role=UserRole.viewer, role_id=rv.id, is_active=True),
    ])
    db.commit()

    def _override():
        yield db
    main_mod.app.dependency_overrides[get_db] = _override
    try:
        def cl(email):
            tok = create_access_token({"sub": email, "tid": 1})
            return TestClient(main_mod.app, headers={"Cookie": f"access_token={tok}"}, follow_redirects=False)
        with cl("ad@t1.it") as c:
            assert c.get("/settings/admin/data/retention").json() == {"months": 6}
            assert c.post("/settings/admin/data/retention", data={"months": "12"}).json()["months"] == 12
            assert c.post("/settings/admin/data/retention", data={"months": "-1"}).status_code == 400
            assert c.get("/settings/admin/data/retention").json() == {"months": 12}
        with cl("vi@t1.it") as c:
            assert c.get("/settings/admin/data/retention").status_code == 403
            assert c.post("/settings/admin/data/retention", data={"months": "1"}).status_code == 403
    finally:
        main_mod.app.dependency_overrides.pop(get_db, None)
        db.close()
        engine.dispose()
