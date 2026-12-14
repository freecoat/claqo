"""v3.5.0-alpha.172.371 — pagina unica "Media" (Asset Library + Media Library).

Matteo 14/12/2026: tutti i file da una parte, i supporti da un'altra. Qui:
disponibilità del contenuto (online / solo archivio / eliminato, eliminati
nascosti di base), numero di supporti che contengono il file, file
scaricabili solo se Claqo li ha davvero, pagina e menu."""
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.models.models import (
    Base, Tenant, Client, Project, Asset, AssetType, AssetProposedState, AssetContentState,
    AssetMembership, PhysicalAsset, PhysicalAssetKind, StorageVolume, User, UserRole,
)
from app.services import media_library

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def ctx():
    e = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False},
                      poolclass=StaticPool, future=True)
    Base.metadata.create_all(e)
    db = sessionmaker(bind=e, expire_on_commit=False)()
    db.add(Tenant(id=1, name="T", slug="t"))
    db.flush()
    cli = Client(tenant_id=1, name="C")
    db.add(cli)
    db.flush()
    prj = Project(tenant_id=1, code="P1", title="Uno", client_id=cli.id)
    admin = User(id=1, tenant_id=1, email="a@t.local", full_name="A",
                 hashed_password="x", role=UserRole.admin, is_active=True)
    db.add_all([prj, admin])
    db.flush()
    now = datetime.now(UTC).replace(tzinfo=None)

    def asset(name, state, i, **kw):
        a = Asset(tenant_id=1, filename=name, original_name=name, file_path=f"/up/{name}",
                  file_size=10, mime_type="video/quicktime", asset_type=AssetType.video,
                  uploaded_by=1, project_id=prj.id, proposed_state=AssetProposedState.confirmed,
                  content_state=state, created_at=now + timedelta(seconds=i), **kw)
        db.add(a)
        return a

    on = asset("online.mov", AssetContentState.online, 1)
    arch = asset("lto_only.mov", AssetContentState.archived_only, 2)
    gone = asset("gone.mov", AssetContentState.deleted, 3)
    vol = StorageVolume(tenant_id=1, name="SAN", mount_path="/san")
    db.add(vol)
    db.flush()
    stor = asset("on_san.mov", AssetContentState.online, 4, storage_volume_id=vol.id)
    lto1 = PhysicalAsset(tenant_id=1, kind=PhysicalAssetKind.lto, label="LTO-1")
    lto2 = PhysicalAsset(tenant_id=1, kind=PhysicalAssetKind.lto, label="LTO-2")
    db.add_all([lto1, lto2])
    db.flush()
    db.add_all([
        AssetMembership(tenant_id=1, physical_asset_id=lto1.id, asset_id=arch.id),
        AssetMembership(tenant_id=1, physical_asset_id=lto2.id, asset_id=arch.id),
        # tolto dal supporto: non conta
        AssetMembership(tenant_id=1, physical_asset_id=lto1.id, asset_id=on.id, removed_at=now),
    ])
    db.commit()
    return {"db": db, "admin": admin, "on": on, "arch": arch, "gone": gone, "stor": stor}


def _names(out):
    return {r["name"] for r in out["rows"]}


def test_deleted_hidden_by_default(ctx):
    out = media_library.list_assets(ctx["db"], ctx["admin"], {"nature": "digital"})
    assert _names(out) == {"online.mov", "lto_only.mov", "on_san.mov"}
    assert out["total"] == 3


@pytest.mark.parametrize("state,expected", [
    ("online", {"online.mov", "on_san.mov"}),
    ("archived_only", {"lto_only.mov"}),
    ("deleted", {"gone.mov"}),
    ("all", {"online.mov", "lto_only.mov", "gone.mov", "on_san.mov"}),
])
def test_content_state_filter(ctx, state, expected):
    out = media_library.list_assets(ctx["db"], ctx["admin"],
                                    {"nature": "digital", "content_state": state})
    assert _names(out) == expected


def test_row_has_state_and_media_count(ctx):
    out = media_library.list_assets(ctx["db"], ctx["admin"],
                                    {"nature": "digital", "content_state": "all"})
    rows = {r["name"]: r for r in out["rows"]}
    assert rows["lto_only.mov"]["content_state"] == "archived_only"
    assert rows["lto_only.mov"]["media_count"] == 2
    assert rows["online.mov"]["media_count"] == 0   # membership chiusa non conta
    assert rows["gone.mov"]["content_state"] == "deleted"


def test_detail_downloadable_only_for_claqo_files(ctx):
    db, admin = ctx["db"], ctx["admin"]
    d = media_library.asset_detail(db, admin, "digital", ctx["on"].id)
    assert d["downloadable"] is True
    assert media_library.asset_detail(db, admin, "digital", ctx["stor"].id)["downloadable"] is False
    assert media_library.asset_detail(db, admin, "digital", ctx["arch"].id)["downloadable"] is False
    d = media_library.asset_detail(db, admin, "digital", ctx["arch"].id)
    assert d["media_count"] == 2


def test_template_and_nav():
    tpl = (ROOT / "app/templates/pages/media_library.html").read_text(encoding="utf-8")
    assert 'id="media-f-content_state"' in tpl
    assert 'id="media-f-nature"' not in tpl and 'id="media-f-physical_kind"' not in tpl
    assert 'id="media-upload-modal"' in tpl and "media_upload.js" in tpl
    base = (ROOT / "app/templates/base.html").read_text(encoding="utf-8")
    assert 'href="/dam"' not in base
    assert not (ROOT / "app/templates/pages/dam.html").exists()


def test_new_i18n_keys_in_five_languages():
    import re
    src = (ROOT / "app/static/js/i18n.js").read_text(encoding="utf-8")
    files = [ROOT / "app/templates/pages/media_library.html", ROOT / "app/static/js/media_upload.js",
             ROOT / "app/static/js/media_library.js", ROOT / "app/static/js/media_detail.js"]
    keys = set()
    for f in files:
        t = f.read_text(encoding="utf-8")
        keys |= set(re.findall(r"(media\.(?:avail|up|onMedia|download)[A-Za-z_.]*)", t))
    keys = {k.rstrip(".") for k in keys if not k.endswith(".")}
    keys |= {f"media.avail.{s}" for s in ("online", "archived_only", "deleted")}
    for k in sorted(keys):
        line = next((ln for ln in src.splitlines() if ln.lstrip().startswith(f"'{k}':")), None)
        assert line, k
        for lang in ("it:", "en:", "fr:", "de:", "es:"):
            assert lang in line, (k, lang)
