"""Audit capitolati: le tracce job-owned non sono false positive."""
from app.models.models import AudioTrackSpec
from scripts import audit_capitolati as audit_mod


def _run(db):
    audit_mod.findings.clear()
    audit_mod.audit(db)
    return list(audit_mod.findings)


def test_job_owned_track_is_not_reported_as_item_dangling(db):
    db.add(AudioTrackSpec(job_deliverable_id=999, track_label="Mix 5.1"))
    db.commit()
    findings = _run(db)
    assert any(
        "job_deliverable_id 999 dangling" in msg
        for _sev, _scope, msg in findings
    )
    assert not any(
        "delivery_item_id None dangling" in msg
        for _sev, _scope, msg in findings
    )


def test_existing_job_deliverable_parent_is_not_dangling(db):
    from sqlalchemy import text
    db.execute(text(
        "INSERT INTO job_deliverables (id,tenant_id,job_id,name,nature,status,created_at,updated_at,"
        "unit_price,unit_nature,quantity_planned,quantity_delivered,total_quoted,total_accrued,"
        "total_cost_accrued,accrued_stale,billing_status) VALUES (5,1,1,'D','digital','planned',"
        "'2026-01-01 00:00:00','2026-01-01 00:00:00',0,'deliverable_qty',1,0,0,0,0,0,'not_billed')"
    ))
    db.add(AudioTrackSpec(job_deliverable_id=5, track_label="Mix"))
    db.commit()
    findings = _run(db)
    assert not any("job_deliverable_id 5 dangling" in msg for _sev, _scope, msg in findings)


def test_track_without_or_with_both_parents_is_error(db):
    db.add_all([
        AudioTrackSpec(track_label="Orfana"),
        AudioTrackSpec(delivery_item_id=1, job_deliverable_id=2, track_label="Doppia"),
    ])
    db.commit()
    findings = _run(db)
    assert sum(
        1 for _sev, _scope, msg in findings
        if "esattamente un parent" in msg
    ) == 2
