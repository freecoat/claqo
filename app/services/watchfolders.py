"""Cartelle osservate (v3.5.0-alpha.172.363).

Matteo: "vorrei anche dei watchfolder". L'agente (agent/watch.py) sa già
scansionare le cartelle di un volume e proporre i file nuovi; mancava chi
glielo chiedesse con regolarità: prima la scansione partiva solo con
"Scansiona ora". Qui il server accoda una scansione per ogni volume il cui
intervallo è scaduto. I file trovati diventano proposte da confermare
(Asset.proposed_state = pending_review): niente import senza conferma.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Iterable, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.models import Asset, AssetProject, Project, StorageVolume
from app.services.agent_queue import enqueue_scan_if_absent
from app.services.clock import now_utc

INTERVALS = (0, 5, 15, 30, 60, 240, 1440)   # minuti; 0 = solo a mano


def enqueue_due_scans(db: Session, *, now=None) -> list[int]:
    """Accoda la scansione dei volumi con intervallo scaduto. Ritorna gli id."""
    now = now or now_utc()
    due = []
    vols = db.execute(select(StorageVolume).where(
        StorageVolume.is_active.is_(True),
        StorageVolume.watch_interval_min > 0,
    )).scalars().all()
    for v in vols:
        if not (v.watch_dirs or []):
            continue
        if v.last_scan_at and now - v.last_scan_at < timedelta(minutes=v.watch_interval_min):
            continue
        enqueue_scan_if_absent(db, tenant_id=v.tenant_id, volume_id=v.id)
        v.last_scan_at = now
        due.append(v.id)
    db.flush()
    return due


def tenant_projects(db: Session, tenant_id: int, ids: Iterable[int]) -> list[Project]:
    """Progetti del tenant tra gli id dati, nell'ordine dato (doppioni tolti)."""
    want = []
    for i in ids:
        if i not in want:
            want.append(i)
    if not want:
        return []
    found = {p.id: p for p in db.execute(select(Project).where(
        Project.tenant_id == tenant_id, Project.id.in_(want))).scalars()}
    return [found[i] for i in want if i in found]


def set_asset_projects(db: Session, asset: Asset, projects: list[Project],
                       *, replace: bool = False) -> None:
    """Collega l'asset ai progetti. Il primo diventa il progetto principale
    (Asset.project_id) se l'asset non ne ha uno o se replace=True."""
    existing = {ap.project_id: ap for ap in db.execute(select(AssetProject).where(
        AssetProject.asset_id == asset.id)).scalars()}
    keep = {p.id for p in projects}
    if replace:
        for pid, ap in existing.items():
            if pid not in keep:
                db.delete(ap)
    for p in projects:
        if p.id not in existing:
            db.add(AssetProject(tenant_id=asset.tenant_id, asset_id=asset.id, project_id=p.id))
    if projects and (replace or not asset.project_id):
        asset.project_id = projects[0].id
    elif replace and not projects:
        asset.project_id = None
    db.flush()


def asset_project_ids(db: Session, asset_ids: list[int]) -> dict[int, list[int]]:
    """{asset_id: [project_id, ...]} dai collegamenti multipli."""
    out: dict[int, list[int]] = {}
    if not asset_ids:
        return out
    for ap in db.execute(select(AssetProject).where(
            AssetProject.asset_id.in_(asset_ids)).order_by(AssetProject.id)).scalars():
        out.setdefault(ap.asset_id, []).append(ap.project_id)
    return out


def parse_ids(raw: Optional[str]) -> list[int]:
    """'3, 5,x,7' -> [3, 5, 7]; ValueError se c'è qualcosa che non è un numero."""
    out = []
    for part in (raw or "").split(","):
        part = part.strip()
        if not part:
            continue
        if not part.isdigit():
            raise ValueError(part)
        out.append(int(part))
    return out
