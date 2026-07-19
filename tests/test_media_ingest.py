"""Fase 4a — Media Library ingest via browsing. Service `media_ingest`:
whitelist StorageVolume, browse non ricorsivo, ingest con dedup+link."""
from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.models.models import (
    Base, Tenant, Client, Project, Job, User, UserRole,
    StorageVolume, JobDeliverable, DeliverableStatus, DeliverableNature,
    Asset, AssetType, AssetProposedState,
)
from app.services import media_ingest


def _session():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)()


@pytest.fixture
def ctx(tmp_path):
    db = _session()
    db.add(Tenant(id=1, name="Tenant 1", slug="t1"))
    db.add(Tenant(id=2, name="Tenant 2", slug="t2"))
    db.flush()

    admin = User(id=1, tenant_id=1, email="admin@t.local", full_name="Admin",
                 hashed_password="x", role=UserRole.admin, is_active=True)
    db.add(admin)

    client = Client(tenant_id=1, name="Cliente Uno")
    db.add(client)
    db.flush()
    project = Project(tenant_id=1, code="PRJ001", title="Progetto Uno", client_id=client.id)
    db.add(project)
    db.flush()
    job = Job(tenant_id=1, code="J001", title="Job Uno", project_id=project.id,
              client_id=client.id)
    db.add(job)
    db.flush()
    jd = JobDeliverable(tenant_id=1, job_id=job.id, name="DCP 2K",
                        nature=DeliverableNature.digital, status=DeliverableStatus.planned)
    db.add(jd)
    db.flush()

    vol_root = tmp_path / "vol_a"
    vol_root.mkdir()
    vol = StorageVolume(tenant_id=1, name="Vol A", mount_path=str(vol_root), is_active=True)
    vol_inactive = StorageVolume(tenant_id=1, name="Vol B (inattivo)",
                                 mount_path=str(tmp_path / "vol_b"), is_active=False)
    vol_other_tenant = StorageVolume(tenant_id=2, name="Vol C (tenant2)",
                                     mount_path=str(tmp_path / "vol_c"), is_active=True)
    db.add_all([vol, vol_inactive, vol_other_tenant])
    db.commit()

    return {"db": db, "admin": admin, "project": project, "job": job,
            "deliverable": jd, "vol": vol, "vol_root": vol_root, "tmp_path": tmp_path}


def test_list_browse_roots_only_active_own_tenant(ctx):
    out = media_ingest.list_browse_roots(ctx["db"], ctx["admin"])
    names = [r["name"] for r in out]
    assert names == ["Vol A"]
    assert out[0]["id"] == ctx["vol"].id
    assert out[0]["mount_path"] == str(ctx["vol_root"])


def test_validate_path_inside_volume_ok(ctx):
    sub = ctx["vol_root"] / "sub"
    sub.mkdir()
    resolved, vol = media_ingest._validate_path(ctx["db"], ctx["admin"], str(sub))
    assert resolved == sub.resolve()
    assert vol.id == ctx["vol"].id


def test_validate_path_traversal_blocked(ctx):
    outside = ctx["tmp_path"] / "outside"
    outside.mkdir()
    traversal = str(ctx["vol_root"] / ".." / "outside")
    with pytest.raises(media_ingest.PathNotAllowedError):
        media_ingest._validate_path(ctx["db"], ctx["admin"], traversal)


def test_validate_path_other_tenant_volume_not_reachable(ctx):
    with pytest.raises(media_ingest.PathNotAllowedError):
        media_ingest._validate_path(ctx["db"], ctx["admin"], str(ctx["tmp_path"] / "vol_c"))


def test_validate_path_empty_raises_not_found(ctx):
    with pytest.raises(media_ingest.PathNotFoundError):
        media_ingest._validate_path(ctx["db"], ctx["admin"], "")


def test_browse_empty_path_returns_roots(ctx):
    out = media_ingest.browse(ctx["db"], ctx["admin"], "")
    assert out["path"] == ""
    assert out["parent"] is None
    assert out["roots"] == [{"id": ctx["vol"].id, "name": "Vol A",
                             "mount_path": str(ctx["vol_root"])}]
    assert out["folders"] == []
    assert out["files"] == []


def test_browse_lists_folders_and_files_one_level(ctx):
    (ctx["vol_root"] / "sub1").mkdir()
    (ctx["vol_root"] / "sub2").mkdir()
    (ctx["vol_root"] / "a.mov").write_bytes(b"x" * 10)
    (ctx["vol_root"] / "sub1" / "nested.mov").write_bytes(b"y")  # non deve apparire (1 livello)

    out = media_ingest.browse(ctx["db"], ctx["admin"], str(ctx["vol_root"]))
    assert out["parent"] is None  # è la root del volume
    assert sorted(f["name"] for f in out["folders"]) == ["sub1", "sub2"]
    assert [f["name"] for f in out["files"]] == ["a.mov"]
    assert out["files"][0]["size"] == 10
    assert out["files"][0]["mime"] == "video/quicktime"
    assert out["roots"] is None


def test_browse_parent_set_for_subfolder(ctx):
    sub = ctx["vol_root"] / "sub1"
    sub.mkdir()
    out = media_ingest.browse(ctx["db"], ctx["admin"], str(sub))
    assert out["parent"] == str(ctx["vol_root"].resolve())


def test_browse_nonexistent_path_raises_not_found(ctx):
    with pytest.raises(media_ingest.PathNotFoundError):
        media_ingest.browse(ctx["db"], ctx["admin"], str(ctx["vol_root"] / "ghost"))


def test_browse_path_outside_whitelist_raises_not_allowed(ctx):
    with pytest.raises(media_ingest.PathNotAllowedError):
        media_ingest.browse(ctx["db"], ctx["admin"], str(ctx["tmp_path"] / "vol_c"))


def test_ingest_creates_asset_and_links_to_deliverable(ctx):
    f = ctx["vol_root"] / "master.mov"
    f.write_bytes(b"content-bytes")

    out = media_ingest.ingest(
        ctx["db"], ctx["admin"],
        deliverable_id=ctx["deliverable"].id,
        files=[{"path": str(f)}],
        compute_checksum=False,
    )
    assert out == {"created": 1, "linked": 1, "skipped_duplicates": 0,
                   "deliverable_id": ctx["deliverable"].id}

    asset = ctx["db"].query(Asset).filter(Asset.file_path == str(f.resolve())).first()
    assert asset is not None
    assert asset.tenant_id == 1
    assert asset.project_id == ctx["project"].id
    assert asset.job_id == ctx["job"].id
    assert asset.proposed_state == AssetProposedState.confirmed
    assert asset.registered_via == "ingest"
    assert asset.uploaded_by == ctx["admin"].id

    ctx["db"].refresh(ctx["deliverable"])
    assert ctx["deliverable"].digital_asset_id == asset.id


def test_ingest_computes_checksum_when_requested(ctx):
    f = ctx["vol_root"] / "a.mov"
    f.write_bytes(b"hello world")
    media_ingest.ingest(ctx["db"], ctx["admin"], deliverable_id=ctx["deliverable"].id,
                        files=[{"path": str(f)}], compute_checksum=True)
    asset = ctx["db"].query(Asset).filter(Asset.file_path == str(f.resolve())).first()
    assert asset.checksum_xxhash is not None


def test_ingest_dedups_by_checksum_reuses_existing_asset(ctx):
    f1 = ctx["vol_root"] / "orig.mov"
    f1.write_bytes(b"same-bytes")
    media_ingest.ingest(ctx["db"], ctx["admin"], deliverable_id=ctx["deliverable"].id,
                        files=[{"path": str(f1)}], compute_checksum=True)
    before = ctx["db"].query(Asset).count()

    f2 = ctx["vol_root"] / "copy.mov"
    f2.write_bytes(b"same-bytes")
    out = media_ingest.ingest(ctx["db"], ctx["admin"], deliverable_id=ctx["deliverable"].id,
                              files=[{"path": str(f2)}], compute_checksum=True)
    after = ctx["db"].query(Asset).count()

    assert out["created"] == 0
    assert out["skipped_duplicates"] == 1
    assert out["linked"] == 1
    assert after == before  # nessun nuovo Asset creato


def test_ingest_dedups_by_path_and_size_without_checksum(ctx):
    f = ctx["vol_root"] / "x.mov"
    f.write_bytes(b"12345")
    media_ingest.ingest(ctx["db"], ctx["admin"], deliverable_id=ctx["deliverable"].id,
                        files=[{"path": str(f)}], compute_checksum=False)
    out = media_ingest.ingest(ctx["db"], ctx["admin"], deliverable_id=ctx["deliverable"].id,
                              files=[{"path": str(f)}], compute_checksum=False)
    assert out["created"] == 0
    assert out["skipped_duplicates"] == 1


def test_ingest_deliverable_not_found_raises(ctx):
    f = ctx["vol_root"] / "a.mov"
    f.write_bytes(b"x")
    with pytest.raises(media_ingest.MediaIngestError):
        media_ingest.ingest(ctx["db"], ctx["admin"], deliverable_id=999999,
                            files=[{"path": str(f)}], compute_checksum=False)


def test_ingest_path_outside_whitelist_raises(ctx):
    outside = ctx["tmp_path"] / "outside.mov"
    outside.write_bytes(b"x")
    with pytest.raises(media_ingest.PathNotAllowedError):
        media_ingest.ingest(ctx["db"], ctx["admin"], deliverable_id=ctx["deliverable"].id,
                            files=[{"path": str(outside)}], compute_checksum=False)


def test_ingest_missing_file_raises_not_found(ctx):
    with pytest.raises(media_ingest.PathNotFoundError):
        media_ingest.ingest(ctx["db"], ctx["admin"], deliverable_id=ctx["deliverable"].id,
                            files=[{"path": str(ctx["vol_root"] / "ghost.mov")}],
                            compute_checksum=False)


# ── Fase 4b — create_deliverable_and_ingest ──────────────────────────


def test_create_deliverable_and_ingest_happy_path(ctx):
    f = ctx["vol_root"] / "new_master.mov"
    f.write_bytes(b"bytes")

    out = media_ingest.create_deliverable_and_ingest(
        ctx["db"], ctx["admin"], job_id=ctx["job"].id,
        name="Master aggiuntivo IT", nature="digital",
        files=[{"path": str(f)}], compute_checksum=False,
    )
    assert out["created"] == 1
    assert out["linked"] == 1
    assert out["skipped_duplicates"] == 0

    from app.models.models import JobDeliverable, DeliverableStatus
    jd = ctx["db"].query(JobDeliverable).filter(JobDeliverable.id == out["deliverable_id"]).first()
    assert jd is not None
    assert jd.name == "Master aggiuntivo IT"
    assert jd.status == DeliverableStatus.planned
    assert jd.nature == DeliverableNature.digital
    assert jd.job_id == ctx["job"].id
    assert jd.digital_asset_id is not None


def test_create_deliverable_and_ingest_bad_path_no_orphan_deliverable(ctx):
    outside = ctx["tmp_path"] / "outside.mov"
    outside.write_bytes(b"x")
    from app.models.models import JobDeliverable
    before = ctx["db"].query(JobDeliverable).count()

    with pytest.raises(media_ingest.PathNotAllowedError):
        media_ingest.create_deliverable_and_ingest(
            ctx["db"], ctx["admin"], job_id=ctx["job"].id,
            name="Test", nature="digital",
            files=[{"path": str(outside)}], compute_checksum=False,
        )
    ctx["db"].rollback()  # simula il rollback che farebbe il router
    after = ctx["db"].query(JobDeliverable).count()
    assert after == before  # nessuna JobDeliverable orfana residua


def test_create_deliverable_and_ingest_invalid_nature_raises(ctx):
    f = ctx["vol_root"] / "a.mov"
    f.write_bytes(b"x")
    with pytest.raises(media_ingest.MediaIngestError):
        media_ingest.create_deliverable_and_ingest(
            ctx["db"], ctx["admin"], job_id=ctx["job"].id,
            name="Test", nature="not-a-nature",
            files=[{"path": str(f)}], compute_checksum=False,
        )


def test_create_deliverable_and_ingest_job_not_found_raises(ctx):
    f = ctx["vol_root"] / "a.mov"
    f.write_bytes(b"x")
    with pytest.raises(media_ingest.MediaIngestError):
        media_ingest.create_deliverable_and_ingest(
            ctx["db"], ctx["admin"], job_id=999999,
            name="Test", nature="digital",
            files=[{"path": str(f)}], compute_checksum=False,
        )
