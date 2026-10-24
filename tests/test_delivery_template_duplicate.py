"""Duplicazione/update template: code univoco e copia TC/timeline/preset."""
import asyncio

import pytest
from fastapi import HTTPException

from app.models.models import (
    AudioConfigPreset, DeliveryTemplate, Tenant,
)
from app.routers.delivery_templates import (
    duplicate_template, save_template, update_template,
)


@pytest.fixture
def seeded(db):
    db.add_all([
        Tenant(id=1, name="T1", slug="t1"),
        Tenant(id=2, name="T2", slug="t2"),
    ])
    src = DeliveryTemplate(
        tenant_id=1,
        code="SRC",
        name="Source",
        default_tc_start="01:00:00:00",
        default_program_start="01:00:00:00",
        default_timeline_segments=[{"kind": "bars", "tc_in": "00:59:30:00"}],
        video_specs={"resolution": "1920x1080"},
    )
    db.add(src)
    db.flush()
    db.add(AudioConfigPreset(
        tenant_id=1, delivery_template_id=src.id, code="8T07",
        name="Otto tracce", track_layout=[{"track_label": "Mix 5.1"}],
    ))
    db.commit()
    return src


def test_duplicate_copies_tc_timeline_and_audio_presets(seeded, db):
    result = asyncio.run(duplicate_template(seeded.id, db))
    assert result["code"] == "SRC-copy"
    assert result["default_tc_start"] == "01:00:00:00"
    assert result["default_program_start"] == "01:00:00:00"
    assert result["default_timeline_segments"] == [
        {"kind": "bars", "tc_in": "00:59:30:00"}
    ]

    new = db.get(DeliveryTemplate, result["id"])
    assert new.source_document_name is None
    assert new.source_document_path is None
    presets = db.query(AudioConfigPreset).filter(
        AudioConfigPreset.delivery_template_id == new.id
    ).all()
    assert len(presets) == 1
    assert presets[0].code == "8T07"
    assert presets[0].track_layout == [{"track_label": "Mix 5.1"}]


def test_duplicate_generates_progressive_unique_codes(seeded, db):
    first = asyncio.run(duplicate_template(seeded.id, db))
    second = asyncio.run(duplicate_template(seeded.id, db))
    assert first["code"] == "SRC-copy"
    assert second["code"] == "SRC-copy2"


def _update(db, template_id, **overrides):
    """Chiama l'endpoint diretto passando TUTTI i Form default.

    Fuori dalla dependency injection di FastAPI i parametri omessi restano
    oggetti `Form(...)`, non None.
    """
    kwargs = dict(
        request=None, code=None, name=None, broadcaster=None, version=None,
        description=None, video_specs=None, audio_specs=None, text_specs=None,
        head_format=None, textless_format=None, naming_convention=None,
        archive_specs=None, metadata_requirements=None, suggested_items=None,
        is_active=None, default_tc_start=None, default_program_start=None,
        default_timeline_segments=None, db=db,
    )
    kwargs.update(overrides)
    return asyncio.run(update_template(template_id, **kwargs))


def test_update_rejects_duplicate_code(seeded, db):
    other = DeliveryTemplate(tenant_id=1, code="OTHER", name="Other")
    db.add(other)
    db.commit()

    with pytest.raises(HTTPException) as exc:
        _update(db, other.id, code="SRC")
    assert exc.value.status_code == 409

    # aggiornare un template mantenendo il proprio code è invece lecito
    out = _update(db, other.id, code="OTHER")
    assert out["code"] == "OTHER"


def test_update_rejects_empty_code_and_name(seeded, db):
    with pytest.raises(HTTPException) as exc:
        _update(db, seeded.id, code="  ")
    assert exc.value.status_code == 400
    with pytest.raises(HTTPException) as exc:
        _update(db, seeded.id, name="  ")
    assert exc.value.status_code == 400


def test_save_rejects_existing_code_even_if_inactive(seeded, db):
    seeded.is_active = False
    db.commit()
    with pytest.raises(HTTPException) as exc:
        asyncio.run(save_template(request=None, code="SRC", name="Dup", db=db))
    assert exc.value.status_code == 409
