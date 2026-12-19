"""Fase 4a (spec 2026-07-18) — Media Library ingest via browsing.

Whitelist filesystem = StorageVolume attivi del tenant corrente (NO nuova
tabella). browse() è non ricorsivo (un livello per chiamata). ingest()
associa SOLO a JobDeliverable ESISTENTE (nessuna creazione consegna/billing
in questa fase — vedi Fase 4b).
"""
from __future__ import annotations

import mimetypes
from pathlib import Path
from typing import Optional

from sqlalchemy.orm import Session

from app.context import current_tenant_id
from app.models.models import (
    Asset, AssetProposedState, AssetType, DeliverableNature, DeliverableStatus,
    Job, JobDeliverable, StorageVolume,
)
from app.services.deliverable_assets import link_asset
from app.services.fs_scan import _hash_file


class PathNotAllowedError(Exception):
    """Path fuori dalla whitelist StorageVolume del tenant corrente (403)."""


class PathNotFoundError(Exception):
    """Path inesistente, non leggibile, o di tipo inatteso (400)."""


class MediaIngestError(Exception):
    """Errore applicativo: consegna non trovata/non accessibile (404)."""


def list_browse_roots(db: Session, user) -> list[dict]:
    """StorageVolume attivi del tenant corrente, ordinati per nome."""
    vols = (
        db.query(StorageVolume)
        .filter(StorageVolume.tenant_id == current_tenant_id(),
                StorageVolume.is_active.is_(True))
        .order_by(StorageVolume.name)
        .all()
    )
    # α.172.376 — un volume su una cartella vietata (app, sistema, home) non
    # compare tra le radici, anche se è stato registrato prima del controllo.
    from app.services.storage_paths import is_forbidden
    return [{"id": v.id, "name": v.name, "mount_path": v.mount_path}
            for v in vols if not is_forbidden(v.mount_path)]


def _validate_path(db: Session, user, path: str) -> tuple[Path, StorageVolume]:
    """Risolve `path` e verifica che sia sotto il mount_path (resolved) di
    uno StorageVolume attivo del tenant corrente. Check SEMPRE su
    Path.resolve() finale (non sulla stringa raw): blocca traversal anche
    se il path grezzo sembra "rientrare" per caso."""
    if not path or not path.strip():
        raise PathNotFoundError("Percorso vuoto")
    resolved = Path(path).resolve()
    vols = (
        db.query(StorageVolume)
        .filter(StorageVolume.tenant_id == current_tenant_id(),
                StorageVolume.is_active.is_(True))
        .all()
    )
    for v in vols:
        vol_root = Path(v.mount_path).resolve()
        try:
            resolved.relative_to(vol_root)
        except ValueError:
            continue
        # α.172.376 — anche dentro un volume, mai cartelle dell'app, di
        # sistema o riservate della home (es. volume registrato su C:\Users).
        from app.services.storage_paths import forbidden_reason
        why = forbidden_reason(resolved)
        if why:
            raise PathNotAllowedError(f"Percorso non consentito ({why}): {path}")
        return resolved, v
    raise PathNotAllowedError(f"Percorso non consentito: {path}")


def browse(db: Session, user, path: str) -> dict:
    """Listing non ricorsivo (un livello) di una cartella whitelisted.
    path vuoto -> ritorna i roots (StorageVolume attivi del tenant)."""
    path = (path or "").strip()
    if not path:
        return {"path": "", "parent": None, "roots": list_browse_roots(db, user),
                "folders": [], "files": []}

    resolved, vol = _validate_path(db, user, path)
    if not resolved.exists() or not resolved.is_dir():
        raise PathNotFoundError(f"Percorso non trovato o non è una cartella: {path}")

    vol_root = Path(vol.mount_path).resolve()
    parent = None if resolved == vol_root else str(resolved.parent)

    try:
        entries = sorted(resolved.iterdir(), key=lambda e: e.name.lower())
    except OSError as e:
        raise PathNotFoundError(f"Impossibile leggere la cartella: {e}")

    folders: list[dict] = []
    files: list[dict] = []
    for entry in entries:
        try:
            if entry.is_dir():
                folders.append({"name": entry.name, "path": str(entry)})
            elif entry.is_file():
                st = entry.stat()
                mime, _ = mimetypes.guess_type(entry.name)
                files.append({
                    "name": entry.name, "path": str(entry),
                    "size": st.st_size, "mtime": int(st.st_mtime),
                    "mime": mime or "application/octet-stream",
                })
        except OSError:
            continue  # file inaccessibile: salta invece di 500

    return {"path": str(resolved), "parent": parent, "roots": None,
            "folders": folders, "files": files}


_ASSET_TYPE_BY_PREFIX = {
    "video/": AssetType.video,
    "audio/": AssetType.audio,
    "image/": AssetType.image,
}


def _asset_type_from_mime(mime: Optional[str]) -> AssetType:
    if not mime:
        return AssetType.other
    for prefix, kind in _ASSET_TYPE_BY_PREFIX.items():
        if mime.startswith(prefix):
            return kind
    if mime.startswith("text/") or mime in ("application/pdf",) or "document" in mime:
        return AssetType.document
    return AssetType.other


def _rel_path_in_volume(vol: StorageVolume, resolved: Path) -> Optional[str]:
    try:
        return str(resolved.relative_to(Path(vol.mount_path).resolve())).replace("\\", "/")
    except ValueError:
        return None


def _get_deliverable_for_ingest(db: Session, deliverable_id: int) -> JobDeliverable:
    jd = (
        db.query(JobDeliverable)
        .filter(JobDeliverable.id == deliverable_id,
                JobDeliverable.tenant_id == current_tenant_id(),
                JobDeliverable.deleted_at.is_(None))
        .first()
    )
    if jd is None:
        raise MediaIngestError(f"Consegna #{deliverable_id} non trovata")
    return jd


def ingest(db: Session, user, *, deliverable_id: Optional[int], files: list[dict],
           compute_checksum: bool, projects: Optional[list] = None) -> dict:
    """Associa file già presenti su disco (whitelisted) a una JobDeliverable
    ESISTENTE. Crea/riusa Asset (dedup per checksum se calcolato, altrimenti
    per file_path+file_size), poi link_asset(). NON committa."""
    # α.364 — consegna facoltativa: si può registrare l'asset solo coi
    # progetti (anche più d'uno) o senza niente.
    tid = current_tenant_id()
    projects = list(projects or [])
    jd = _get_deliverable_for_ingest(db, deliverable_id) if deliverable_id else None
    job = db.get(Job, jd.job_id) if (jd and jd.job_id) else None
    project_id = job.project_id if job else (projects[0].id if projects else None)

    created = linked = skipped = 0
    for item in files or []:
        path = (item or {}).get("path")
        if not path:
            continue  # item malformato: salta invece di 500 (pattern media_actions)

        resolved, vol = _validate_path(db, user, path)
        if not resolved.exists() or not resolved.is_file():
            raise PathNotFoundError(f"File non trovato: {path}")

        st = resolved.stat()
        checksum = _hash_file(resolved) if compute_checksum else None
        mime, _ = mimetypes.guess_type(resolved.name)
        mime = mime or "application/octet-stream"

        existing = None
        if checksum:
            existing = (
                db.query(Asset)
                .filter(Asset.tenant_id == tid, Asset.checksum_xxhash == checksum)
                .first()
            )
        if existing is None:
            existing = (
                db.query(Asset)
                .filter(Asset.tenant_id == tid, Asset.file_path == str(resolved),
                        Asset.file_size == st.st_size)
                .first()
            )

        if existing is not None:
            asset = existing
            skipped += 1
        else:
            asset = Asset(
                tenant_id=tid,
                filename=resolved.name,
                original_name=resolved.name,
                file_path=str(resolved),
                rel_path=_rel_path_in_volume(vol, resolved),
                file_size=st.st_size,
                mime_type=mime,
                asset_type=_asset_type_from_mime(mime),
                uploaded_by=user.id,
                project_id=project_id,
                job_id=jd.job_id if jd else None,
                proposed_state=AssetProposedState.confirmed,
                storage_volume_id=vol.id,
                checksum_xxhash=checksum,
                registered_via="ingest",
            )
            db.add(asset)
            db.flush()
            created += 1

        if projects:
            from app.services.watchfolders import set_asset_projects
            from app.services.media_library import _digital_accessible
            # dedup: un asset già esistente si collega solo se l'utente lo
            # vede già (TPN), così non si "prende" un asset di altri progetti.
            if asset is not existing or _digital_accessible(existing, user, db):
                set_asset_projects(db, asset, projects)
        if jd is not None:
            link_asset(db, jd, asset_id=asset.id, source="ingest", user_id=user.id)
            linked += 1

    db.flush()
    return {"created": created, "linked": linked, "skipped_duplicates": skipped,
            "deliverable_id": jd.id if jd else None}


def create_deliverable_and_ingest(db: Session, user, *, job_id: int, name: str,
                                  nature: str, files: list[dict],
                                  compute_checksum: bool, projects: Optional[list] = None) -> dict:
    """Fase 4b — crea una JobDeliverable nuova (status=planned) e associa i
    file selezionati nella STESSA funzione di ingest() (Fase 4a). Nessuno
    stato intermedio: se un file fallisce validazione, la JobDeliverable
    creata qui va in rollback insieme (responsabilita' del chiamante/router,
    come per ingest() — questa funzione non committa mai)."""
    tid = current_tenant_id()
    job = db.query(Job).filter(
        Job.id == job_id, Job.tenant_id == tid
    ).first()
    if job is None:
        raise MediaIngestError(f"Job #{job_id} non trovato")

    try:
        nature_enum = DeliverableNature(nature)
    except ValueError:
        raise MediaIngestError(f"nature invalida: {nature}")

    jd = JobDeliverable(
        tenant_id=tid,
        job_id=job.id,
        name=(name or "").strip()[:255] or "Consegna senza nome",
        nature=nature_enum,
        status=DeliverableStatus.planned,
    )
    db.add(jd)
    db.flush()

    return ingest(db, user, deliverable_id=jd.id, files=files,
                  compute_checksum=compute_checksum, projects=projects)
