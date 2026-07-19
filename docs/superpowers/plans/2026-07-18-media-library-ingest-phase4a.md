# Media Library — Fase 4a: Ingest via browsing (associa a consegna ESISTENTE) — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Permettere all'operatore di sfogliare le cartelle dei `StorageVolume` attivi del tenant, selezionare uno o più file già presenti su disco, e associarli a una consegna (`JobDeliverable`) **esistente** — senza creare nuove consegne, senza toccare billing.

**Architecture:** Nuovo servizio `app/services/media_ingest.py` con tre responsabilità: (1) whitelist/validazione path basata su `StorageVolume.mount_path` del tenant corrente con check anti-traversal su `Path.resolve()`, (2) browse non ricorsivo di una cartella whitelisted, (3) ingest di file selezionati → crea/riusa `Asset` (dedup per checksum o per path+size) → `link_asset()` verso la `JobDeliverable` scelta. Due nuovi endpoint su `app/routers/media.py` (`GET /media/api/browse`, `POST /media/api/ingest`) dietro il gate `manage_assets` già esistente. UI: modal "Aggiungi asset" in `/media` con browser cartelle + picker consegna esistente (riuso del pattern già presente nel modal Associa).

**Tech Stack:** FastAPI + SQLAlchemy 2.0 (`Mapped[...]`), Jinja2 + vanilla JS (no framework), pytest + `StaticPool` in-memory SQLite per i service/router test, Playwright MCP per lo smoke E2E browser reale.

## Global Constraints

- Tenant filter: ogni query parte da `tenant_id == current_tenant_id()` (import da `app.context`, pattern già usato in `media_library.py`/`media_actions.py`). Nessuna `CURRENT_TENANT = 1` costante locale in questo modulo — si usa sempre `current_tenant_id()`.
- RBAC: tutti gli endpoint nuovi dietro `Depends(requires_manage_assets())` (`app/services/media_gate.py`), stesso gate del resto di `/media`.
- Form-based API: i POST accettano `Form(...)`, non JSON body. Liste (`files`) passano come stringa JSON in un campo `Form`, parsate server-side con lo stesso pattern di `_parse_items()` già in `app/routers/media.py`.
- i18n 5 lingue: ogni stringa UI nuova va in `app/static/js/i18n.js` (chiavi `media.ingest.*`, dizionario `{it, en, fr, de, es}`) + `data-i18n` nei template, nello stesso commit del task che la introduce.
- Cache-buster: `app/main.py` espone `app_version` (riga 2441, `FastAPI(title="Claqo", version="3.5.0-alpha.172.269", ...)`) usato come query string `?v={{ app_version }}` sugli script. Ogni bump di versione invalida la cache browser.
- TDD: test fallito prima del codice, poi implementazione minima, poi verde. Ogni service/router task ha test pytest reali eseguibili.
- Python 3.11+ con priorità 3.14. Nessuna nuova dipendenza esterna: si riusano `fs_scan._hash_file`, `deliverable_assets.link_asset`, i modelli esistenti.
- Riuso obbligatorio: `app.services.fs_scan._hash_file` per il checksum, `app.services.deliverable_assets.link_asset` per il collegamento asset→consegna, `StorageVolume` (nessuna nuova tabella whitelist).
- Soft delete: non applicabile qui (Asset non viene mai cancellato in questo flusso).
- Niente onclick inline con path grezzi: i path filesystem possono contenere backslash/apici (Windows) — la UI usa `data-*` attributes + event delegation, mai interpolazione diretta del path in una stringa `onclick="..."`.

---

## Decisioni & scope (Matteo, verbatim)

1. Whitelist root filesystem = RIUSO `StorageVolume` (NO new table). Le cartelle sfogliabili sono i `mount_path` dei `StorageVolume` attivi del tenant corrente (model a ~riga 3593 di `app/models/models.py`: campi `mount_path` String(512), `watch_dirs` JSON, `read_only`, `is_active`, `tenant_id`). Gestiti in `/storage` (`storage_admin.py`).
2. Extra billing = PROPOSTO, non automatico. MA in Fase 4a NON si crea alcuna nuova consegna e NON si tocca il billing: si associa SOLO a consegna ESISTENTE. La creazione-nuova-consegna+extra è Fase 4b (fuori scope, rimandata).
3. Scope Fase 4a = browse cartelle (root=StorageVolume) + picker su asset già-scansionati + ingest → associa a consegna ESISTENTE via `link_asset`. Nessun billing, nessuna nuova `JobDeliverable`.

**Nota su un endpoint esistente con nome simile**: `app/routers/storage_admin.py` ha già `POST /storage/api/volumes/{vol_id}/browse`, ma è un browse **agent-driven** (accoda un `AgentJob` di tipo `browse` che un agent remoto esegue e riporta via polling — per volumi non montati direttamente sul processo FastAPI). Gli endpoint di questa fase (`GET /media/api/browse`, `POST /media/api/ingest`) sono invece **server-side diretti**: leggono il filesystem del processo FastAPI stesso, sullo stesso pattern documentato in `fs_scan.py` ("il path deve essere accessibile dal processo FastAPI"). Sono due meccanismi complementari per use-case diversi (SAN montata in facility vs storage client-mounted del server web); non si tocca `storage_admin.py` in questa fase.

## Migrazioni

Nessuna nuova colonna o tabella prevista: `Asset` (creazione ingest) e `StorageVolume` (whitelist) hanno già tutti i campi necessari (verificato leggendo `app/models/models.py` righe 3179-3271 e 3593-3611). Nessuna voce da aggiungere a `_auto_migrate_columns()` in `app/main.py`.

## Sicurezza

- **Whitelist filesystem**: unica fonte di verità = `StorageVolume` attivi (`is_active=True`) del tenant corrente. Nessun path è raggiungibile se non è sotto il `mount_path` (resolved) di uno di questi volumi.
- **Path traversal**: la validazione avviene SEMPRE su `Path(input).resolve()` confrontato con `Path(volume.mount_path).resolve()` via `Path.relative_to()`. Non si fa mai un controllo su stringa raw (`"../" in path`) perché aggirabile da symlink/encoding — il resolve() finale è quello che conta.
- **Tenant-scope**: `_validate_path()` interroga solo `StorageVolume.tenant_id == current_tenant_id()`. Un path sotto il mount di un volume di un altro tenant non risolve mai a un match → 403.
- **RBAC**: entrambi gli endpoint dietro `requires_manage_assets()` (stesso gate del resto di Media Library).
- **Limiti**: `browse()` è non-ricorsivo (un livello per volta, no `max_files`/`max_depth` da rispettare qui perché non c'è walk ricorsivo in Fase 4a — resta un'estensione futura con `fs_scan.walk_filesystem` per "ingest intera cartella"). `ingest()` opera solo sui file esplicitamente selezionati dall'utente (lista finita passata dal client), non su walk illimitati.
- **Checksum opzionale**: `compute_checksum` è un flag utente per bilanciare velocità (path+size dedup) vs integrità (xxhash/md5 dedup, via `fs_scan._hash_file`, riuso diretto).
- **Audit**: ogni `Asset` creato via ingest ha `uploaded_by=user.id` e `registered_via="ingest"`; ogni riga `DeliverableAsset` creata da `link_asset(..., source="ingest", user_id=...)` — stessa colonna `confirmed_by_user_id` già usata per audit su tutte le altre fonti (`manual`, `qc_report`, ecc.). Nessuna tabella di audit-log dedicata esiste per Media Library: si riusano i campi already-there, coerente col resto del modulo.

## File Structure

- Create: `app/services/media_ingest.py` — whitelist path, browse, ingest.
- Create: `tests/test_media_ingest.py` — test service `media_ingest` (filesystem reale via `tmp_path`, DB in-memory).
- Modify: `app/routers/media.py` — 2 nuovi endpoint (`GET /api/browse`, `POST /api/ingest`).
- Modify: `tests/test_media_api.py` — test router per i 2 nuovi endpoint (pattern JWT-cookie + monkeypatch `SessionLocal` già in uso nel file).
- Create: `app/static/js/media_ingest.js` — browser cartelle + picker consegna + submit, modal `#media-ingest-modal`.
- Modify: `app/templates/pages/media_library.html` — bottone toolbar "Aggiungi asset" + markup modal + `<script>` tag nuovo file.
- Modify: `app/static/js/i18n.js` — chiavi `media.ingest.*` (5 lingue).
- Modify: `app/main.py` — bump `app_version` (cache-buster), due volte (fine blocco backend, fine blocco frontend).

---

## Blocco A — Backend (servizio + router)

### Task 1: `media_ingest.py` — eccezioni + `list_browse_roots()`

**Files:**
- Create: `app/services/media_ingest.py`
- Test: `tests/test_media_ingest.py`

**Interfaces:**
- Produces: `class PathNotAllowedError(Exception)`, `class PathNotFoundError(Exception)`, `class MediaIngestError(Exception)`, `list_browse_roots(db: Session, user) -> list[dict]` con shape `{"id": int, "name": str, "mount_path": str}`.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_media_ingest.py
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
    job = Job(tenant_id=1, code="J001", title="Job Uno", project_id=project.id)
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_media_ingest.py::test_list_browse_roots_only_active_own_tenant -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'app.services.media_ingest'`

- [ ] **Step 3: Write minimal implementation**

```python
# app/services/media_ingest.py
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
    Asset, AssetProposedState, AssetType, Job, JobDeliverable, StorageVolume,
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
    return [{"id": v.id, "name": v.name, "mount_path": v.mount_path} for v in vols]
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_media_ingest.py::test_list_browse_roots_only_active_own_tenant -v`
Expected: PASS

- [ ] **Step 5: Commit**

```
feat(media): ingest Fase 4a — service scaffold + list_browse_roots

Whitelist filesystem riusa StorageVolume attivi del tenant (nessuna
nuova tabella). Primo mattone del browse/ingest via disco esistente.
```

---

### Task 2: `_validate_path()` — whitelist + anti path-traversal + tenant-scope

**Files:**
- Modify: `app/services/media_ingest.py`
- Test: `tests/test_media_ingest.py`

**Interfaces:**
- Consumes: `PathNotAllowedError`, `PathNotFoundError`, `list_browse_roots` (Task 1).
- Produces: `_validate_path(db: Session, user, path: str) -> tuple[Path, StorageVolume]` — ritorna il path risolto e il volume che lo contiene, o solleva `PathNotFoundError` (path vuoto) / `PathNotAllowedError` (fuori whitelist).

- [ ] **Step 1: Write the failing test**

```python
def test_validate_path_inside_volume_ok(ctx):
    sub = ctx["vol_root"] / "sub"
    sub.mkdir()
    resolved, vol = media_ingest._validate_path(ctx["db"], ctx["admin"], str(sub))
    assert resolved == sub.resolve()
    assert vol.id == ctx["vol"].id


def test_validate_path_traversal_blocked(ctx):
    outside = ctx["tmp_path"] / "outside"
    outside.mkdir()
    # path costruito come "dentro" il volume ma che risale fuori via ".."
    traversal = str(ctx["vol_root"] / ".." / "outside")
    with pytest.raises(media_ingest.PathNotAllowedError):
        media_ingest._validate_path(ctx["db"], ctx["admin"], traversal)


def test_validate_path_other_tenant_volume_not_reachable(ctx):
    with pytest.raises(media_ingest.PathNotAllowedError):
        media_ingest._validate_path(ctx["db"], ctx["admin"], str(ctx["tmp_path"] / "vol_c"))


def test_validate_path_empty_raises_not_found(ctx):
    with pytest.raises(media_ingest.PathNotFoundError):
        media_ingest._validate_path(ctx["db"], ctx["admin"], "")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_media_ingest.py -k validate_path -v`
Expected: FAIL with `AttributeError: module 'app.services.media_ingest' has no attribute '_validate_path'`

- [ ] **Step 3: Write minimal implementation**

```python
# app/services/media_ingest.py — aggiungere dopo list_browse_roots()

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
        return resolved, v
    raise PathNotAllowedError(f"Percorso non consentito: {path}")
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_media_ingest.py -k validate_path -v`
Expected: PASS (4 passed)

- [ ] **Step 5: Commit**

```
feat(media): ingest Fase 4a — _validate_path anti-traversal + tenant-scope

Whitelist check su Path.resolve() finale, non sulla stringa raw:
blocca ../ anche se il path grezzo sembra rientrare nel mount.
Volumi di altri tenant non risolvono mai a un match.
```

---

### Task 3: `browse()` — listing non ricorsivo di una cartella whitelisted

**Files:**
- Modify: `app/services/media_ingest.py`
- Test: `tests/test_media_ingest.py`

**Interfaces:**
- Consumes: `_validate_path`, `list_browse_roots` (Task 1-2).
- Produces: `browse(db: Session, user, path: str) -> dict` con shape `{"path": str, "parent": str|None, "roots": list[dict]|None, "folders": [{"name","path"}], "files": [{"name","path","size","mtime","mime"}]}`.

- [ ] **Step 1: Write the failing test**

```python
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_media_ingest.py -k browse -v`
Expected: FAIL with `AttributeError: module 'app.services.media_ingest' has no attribute 'browse'`

- [ ] **Step 3: Write minimal implementation**

```python
# app/services/media_ingest.py — aggiungere dopo _validate_path()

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
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_media_ingest.py -k browse -v`
Expected: PASS (5 passed)

- [ ] **Step 5: Commit**

```
feat(media): ingest Fase 4a — browse() listing non ricorsivo whitelisted
```

---

### Task 4: `ingest()` — dedup + crea/riusa Asset + link a consegna esistente

**Files:**
- Modify: `app/services/media_ingest.py`
- Test: `tests/test_media_ingest.py`

**Interfaces:**
- Consumes: `_validate_path`, `PathNotFoundError`, `PathNotAllowedError`, `MediaIngestError`, `deliverable_assets.link_asset(db, deliverable, *, asset_id=None, physical_asset_id=None, source="manual", user_id=None, notes=None) -> DeliverableAsset`, `fs_scan._hash_file(path: Path, max_bytes: int = 0) -> Optional[str]`.
- Produces: `ingest(db: Session, user, *, deliverable_id: int, files: list[dict], compute_checksum: bool) -> dict` con shape `{"created": int, "linked": int, "skipped_duplicates": int, "deliverable_id": int}`. Ogni item di `files` ha shape `{"path": str}` (lo stesso path ritornato da `browse()`). NON committa (commit lasciato al router, stesso pattern di `media_actions.associate`).

- [ ] **Step 1: Write the failing test**

```python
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

    # Stesso contenuto, path diverso -> stesso checksum -> riusa l'Asset esistente.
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_media_ingest.py -k ingest_ -v`
Expected: FAIL with `AttributeError: module 'app.services.media_ingest' has no attribute 'ingest'`

- [ ] **Step 3: Write minimal implementation**

```python
# app/services/media_ingest.py — imports aggiuntivi in testa al file
import mimetypes
from pathlib import Path
from typing import Optional

# (Asset, AssetProposedState, AssetType, Job, JobDeliverable, StorageVolume già importati Task 1)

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


def ingest(db: Session, user, *, deliverable_id: int, files: list[dict],
          compute_checksum: bool) -> dict:
    """Associa file già presenti su disco (whitelisted) a una JobDeliverable
    ESISTENTE. Crea/riusa Asset (dedup per checksum se calcolato, altrimenti
    per file_path+file_size), poi link_asset(). NON committa."""
    tid = current_tenant_id()
    jd = _get_deliverable_for_ingest(db, deliverable_id)
    job = db.get(Job, jd.job_id) if jd.job_id else None
    project_id = job.project_id if job else None

    created = linked = skipped = 0
    for item in files or []:
        path = (item or {}).get("path")
        if not path:
            continue  # item malformato: salta invece di 500 (stesso pattern media_actions)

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
                job_id=jd.job_id,
                proposed_state=AssetProposedState.confirmed,
                storage_volume_id=vol.id,
                checksum_xxhash=checksum,
                registered_via="ingest",
            )
            db.add(asset)
            db.flush()
            created += 1

        link_asset(db, jd, asset_id=asset.id, source="ingest", user_id=user.id)
        linked += 1

    db.flush()
    return {"created": created, "linked": linked, "skipped_duplicates": skipped,
            "deliverable_id": jd.id}
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_media_ingest.py -v`
Expected: PASS (all tests in file green)

- [ ] **Step 5: Commit**

```
feat(media): ingest Fase 4a — ingest() dedup + link a consegna esistente

Crea/riusa Asset (dedup per checksum se calcolato, altrimenti
file_path+file_size) e collega via deliverable_assets.link_asset().
Nessuna nuova JobDeliverable, nessun billing: solo consegne esistenti.
```

---

### Task 5: Router — `GET /media/api/browse`

**Files:**
- Modify: `app/routers/media.py`
- Test: `tests/test_media_api.py`

**Interfaces:**
- Consumes: `media_ingest.browse`, `media_ingest.PathNotAllowedError`, `media_ingest.PathNotFoundError` (Task 3).
- Produces: `GET /media/api/browse?path=<str>` → 200 shape identica a `browse()`; 403 se fuori whitelist; 400 se path inesistente.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_media_api.py — aggiungere in fondo al file

def test_browse_ok(client, monkeypatch):
    c, s = client
    import app.routers.media as m
    monkeypatch.setattr(m.media_ingest, "browse",
                        lambda db, u, path: {"path": path, "parent": None,
                                             "roots": None, "folders": [], "files": []})
    r = c.get("/media/api/browse?path=/vol/sub")
    assert r.status_code == 200
    assert r.json()["path"] == "/vol/sub"


def test_browse_outside_whitelist_403(client, monkeypatch):
    c, s = client
    import app.routers.media as m
    def _raise(db, u, path):
        raise m.media_ingest.PathNotAllowedError("nope")
    monkeypatch.setattr(m.media_ingest, "browse", _raise)
    r = c.get("/media/api/browse?path=/etc")
    assert r.status_code == 403


def test_browse_not_found_400(client, monkeypatch):
    c, s = client
    import app.routers.media as m
    def _raise(db, u, path):
        raise m.media_ingest.PathNotFoundError("ghost")
    monkeypatch.setattr(m.media_ingest, "browse", _raise)
    r = c.get("/media/api/browse?path=/vol/ghost")
    assert r.status_code == 400


def test_browse_denied_viewer(client):
    c, s = client
    vc = _viewer_client(s)
    assert vc.get("/media/api/browse?path=").status_code == 403
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_media_api.py -k browse -v`
Expected: FAIL with `404 Not Found` (endpoint non esiste) sul primo assert `status_code == 200`

- [ ] **Step 3: Write minimal implementation**

```python
# app/routers/media.py — import in testa al file
from app.services import media_ingest

# app/routers/media.py — nuovo endpoint, dopo media_deliverables()

@router.get("/api/browse")
async def media_browse(path: str = "", user=_Gate, db: Session = Depends(get_db)):
    try:
        return media_ingest.browse(db, user, path)
    except media_ingest.PathNotAllowedError as e:
        raise HTTPException(403, str(e))
    except media_ingest.PathNotFoundError as e:
        raise HTTPException(400, str(e))
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_media_api.py -k browse -v`
Expected: PASS (4 passed)

- [ ] **Step 5: Commit**

```
feat(media): ingest Fase 4a — router GET /media/api/browse
```

---

### Task 6: Router — `POST /media/api/ingest`

**Files:**
- Modify: `app/routers/media.py`
- Test: `tests/test_media_api.py`

**Interfaces:**
- Consumes: `media_ingest.ingest`, `media_ingest.MediaIngestError`, `media_ingest.PathNotAllowedError`, `media_ingest.PathNotFoundError` (Task 4), `_parse_items` (già in `media.py`).
- Produces: `POST /media/api/ingest` (Form: `deliverable_id`, `files` JSON string, `compute_checksum`) → 200 `{"created", "linked", "skipped_duplicates", "deliverable_id"}`; 404 se consegna non trovata; 403/400 per path; 400 se `files` non è JSON valido (via `_parse_items` esistente).

- [ ] **Step 1: Write the failing test**

```python
# tests/test_media_api.py — aggiungere in fondo al file

def test_ingest_ok(client, monkeypatch):
    c, s = client
    import app.routers.media as m
    monkeypatch.setattr(m.media_ingest, "ingest",
                        lambda db, u, **k: {"created": 1, "linked": 1,
                                            "skipped_duplicates": 0, "deliverable_id": 7})
    r = c.post("/media/api/ingest", data={
        "deliverable_id": "7",
        "files": '[{"path":"/vol/a.mov"}]',
        "compute_checksum": "false",
    })
    assert r.status_code == 200
    assert r.json()["created"] == 1


def test_ingest_deliverable_not_found_404(client, monkeypatch):
    c, s = client
    import app.routers.media as m
    def _raise(db, u, **k):
        raise m.media_ingest.MediaIngestError("Consegna non trovata")
    monkeypatch.setattr(m.media_ingest, "ingest", _raise)
    r = c.post("/media/api/ingest", data={
        "deliverable_id": "999", "files": '[{"path":"/vol/a.mov"}]',
        "compute_checksum": "false",
    })
    assert r.status_code == 404


def test_ingest_path_outside_whitelist_403(client, monkeypatch):
    c, s = client
    import app.routers.media as m
    def _raise(db, u, **k):
        raise m.media_ingest.PathNotAllowedError("nope")
    monkeypatch.setattr(m.media_ingest, "ingest", _raise)
    r = c.post("/media/api/ingest", data={
        "deliverable_id": "1", "files": '[{"path":"/etc/passwd"}]',
        "compute_checksum": "false",
    })
    assert r.status_code == 403


def test_ingest_missing_file_400(client, monkeypatch):
    c, s = client
    import app.routers.media as m
    def _raise(db, u, **k):
        raise m.media_ingest.PathNotFoundError("ghost")
    monkeypatch.setattr(m.media_ingest, "ingest", _raise)
    r = c.post("/media/api/ingest", data={
        "deliverable_id": "1", "files": '[{"path":"/vol/ghost.mov"}]',
        "compute_checksum": "false",
    })
    assert r.status_code == 400


def test_ingest_bad_files_json_400(client):
    c, s = client
    r = c.post("/media/api/ingest", data={
        "deliverable_id": "1", "files": "not-json", "compute_checksum": "false",
    })
    assert r.status_code == 400


def test_ingest_denied_viewer(client):
    c, s = client
    vc = _viewer_client(s)
    r = vc.post("/media/api/ingest", data={
        "deliverable_id": "1", "files": "[]", "compute_checksum": "false",
    })
    assert r.status_code == 403
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_media_api.py -k ingest_ -v`
Expected: FAIL with `404 Not Found` sul primo assert (endpoint non esiste)

- [ ] **Step 3: Write minimal implementation**

```python
# app/routers/media.py — nuovo endpoint, dopo media_browse()

@router.post("/api/ingest")
async def media_ingest_endpoint(
    user=_Gate, db: Session = Depends(get_db),
    deliverable_id: int = Form(...), files: str = Form(...),
    compute_checksum: bool = Form(False),
):
    parsed = _parse_items(files)
    try:
        out = media_ingest.ingest(db, user, deliverable_id=deliverable_id,
                                  files=parsed, compute_checksum=compute_checksum)
        db.commit()
    except media_ingest.MediaIngestError as e:
        db.rollback()
        raise HTTPException(404, str(e))
    except media_ingest.PathNotAllowedError as e:
        db.rollback()
        raise HTTPException(403, str(e))
    except media_ingest.PathNotFoundError as e:
        db.rollback()
        raise HTTPException(400, str(e))
    except Exception:
        db.rollback()
        raise
    return out
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_media_api.py -k ingest_ -v`
Expected: PASS (6 passed)

Run anche l'intera suite media per non-regressione: `pytest tests/test_media_api.py tests/test_media_library.py tests/test_media_ingest.py -v`
Expected: tutti verdi.

- [ ] **Step 5: Commit**

```
feat(media): ingest Fase 4a — router POST /media/api/ingest

Chiude il blocco backend: browse+ingest whitelisted via StorageVolume,
associazione SOLO a consegna esistente, nessun billing.
```

---

### Checkpoint Blocco A — cache-buster + smoke

- [ ] **Step 1: Bump versione in `app/main.py`**

```python
# app/main.py riga 2441 — da:
app = FastAPI(title="Claqo", version="3.5.0-alpha.172.269", lifespan=lifespan)
# a:
app = FastAPI(title="Claqo", version="3.5.0-alpha.172.270", lifespan=lifespan)
```

- [ ] **Step 2: Relaunch uvicorn no-reload, 127.0.0.1**

Uccidere eventuali processi uvicorn precedenti (evita orfani sul socket 8000, `feedback_uvicorn_reload_orphans_smoke`), poi:

Run: `python -m uvicorn app.main:app --host 127.0.0.1 --port 8000` (background, NO `--reload`)
Expected: log di boot senza errori, `[auto-migrate]` non stampa nulla di nuovo (nessuna colonna mancante attesa in questo blocco).

- [ ] **Step 3: Smoke Playwright — solo backend, nessuna UI nuova ancora**

Con Playwright MCP: naviga a `http://127.0.0.1:8000/media`, login admin, verifica che la pagina carichi senza errori console (regressione zero — nessuna modifica UI in questo blocco). Poi verifica i due endpoint via `browser_evaluate` (fetch autenticato dal browser stesso, cookie di sessione già presente):

```js
const r1 = await fetch('/media/api/browse?path=', {credentials: 'include'});
const j1 = await r1.json();
// atteso: {path: "", parent: null, roots: [...], folders: [], files: []}
```

Expected: `r1.status === 200`, `j1.roots` è un array (anche vuoto se Matteo non ha ancora configurato `StorageVolume` sul suo Mac — annotare nel report, non bloccante).

- [ ] **Step 4: Commit versione**

```
chore(media): bump v3.5.0-alpha.172.270 — cache-buster fine blocco backend ingest
```

---

## Blocco B — Frontend (modal ingest + i18n)

### Task 7: i18n — chiavi `media.ingest.*` (5 lingue)

**Files:**
- Modify: `app/static/js/i18n.js`

**Interfaces:**
- Produces: chiavi lette da `mfT('media.ingest.*')` nel nuovo `media_ingest.js` (Task 9) e nel markup (Task 8).

- [ ] **Step 1: Verifica manuale (non c'è test automatico per i18n — file dati puro)**

Cerca nel file `app/static/js/i18n.js` la sezione dove vive `'media.assocTitle'` (riga 133) e conferma lo stesso formato oggetto `{it, en, fr, de, es}` per ogni chiave.

Run: `grep -n "media.assocTitle" app/static/js/i18n.js`
Expected: `133:  'media.assocTitle': ...` (conferma pattern da replicare)

- [ ] **Step 2: Aggiungi le chiavi**

```javascript
// app/static/js/i18n.js — inserire subito dopo il blocco 'media.*' esistente
// (vicino a 'media.assocTitle', stesso oggetto MF_I18N)
'media.ingest.btn':            {it: '+ Aggiungi asset', en: '+ Add asset', fr: '+ Ajouter un asset', de: '+ Asset hinzufügen', es: '+ Añadir asset'},
'media.ingest.title':          {it: 'Aggiungi asset da disco', en: 'Add asset from disk', fr: 'Ajouter un asset depuis le disque', de: 'Asset von Datenträger hinzufügen', es: 'Añadir asset desde disco'},
'media.ingest.root':           {it: 'Volume', en: 'Volume', fr: 'Volume', de: 'Volume', es: 'Volumen'},
'media.ingest.noVolumes':      {it: 'Nessun volume storage attivo. Configuralo in Impostazioni → Storage.', en: 'No active storage volume. Configure it in Settings → Storage.', fr: 'Aucun volume de stockage actif. Configurez-le dans Paramètres → Stockage.', de: 'Kein aktives Speichervolume. In Einstellungen → Storage konfigurieren.', es: 'Ningún volumen de almacenamiento activo. Configúralo en Ajustes → Almacenamiento.'},
'media.ingest.up':             {it: '⬆ Su', en: '⬆ Up', fr: '⬆ Remonter', de: '⬆ Nach oben', es: '⬆ Subir'},
'media.ingest.folders':        {it: 'Cartelle', en: 'Folders', fr: 'Dossiers', de: 'Ordner', es: 'Carpetas'},
'media.ingest.files':          {it: 'File', en: 'Files', fr: 'Fichiers', de: 'Dateien', es: 'Archivos'},
'media.ingest.emptyFolder':    {it: 'Cartella vuota.', en: 'Empty folder.', fr: 'Dossier vide.', de: 'Ordner leer.', es: 'Carpeta vacía.'},
'media.ingest.checksum':       {it: 'Calcola checksum (più lento, dedup affidabile)', en: 'Compute checksum (slower, reliable dedup)', fr: 'Calculer le checksum (plus lent, dédup fiable)', de: 'Checksum berechnen (langsamer, zuverlässige Dedup)', es: 'Calcular checksum (más lento, dedup fiable)'},
'media.ingest.selectedCount':  {it: '{n} file selezionati', en: '{n} files selected', fr: '{n} fichiers sélectionnés', de: '{n} Dateien ausgewählt', es: '{n} archivos seleccionados'},
'media.ingest.pickDeliverable':{it: 'Seleziona una consegna esistente', en: 'Select an existing deliverable', fr: 'Sélectionnez une livraison existante', de: 'Bestehende Lieferung auswählen', es: 'Selecciona una entrega existente'},
'media.ingest.selectFileFirst':{it: 'Seleziona almeno un file', en: 'Select at least one file', fr: 'Sélectionnez au moins un fichier', de: 'Mindestens eine Datei auswählen', es: 'Selecciona al menos un archivo'},
'media.ingest.confirm':        {it: 'Aggiungi e associa', en: 'Add and link', fr: 'Ajouter et lier', de: 'Hinzufügen und verknüpfen', es: 'Añadir y vincular'},
'media.ingest.done':           {it: '{c} nuovi, {s} già presenti, {l} collegati', en: '{c} new, {s} already present, {l} linked', fr: '{c} nouveaux, {s} déjà présents, {l} liés', de: '{c} neu, {s} bereits vorhanden, {l} verknüpft', es: '{c} nuevos, {s} ya presentes, {l} vinculados'},
'media.ingest.error':          {it: 'Errore durante l\'aggiunta asset', en: 'Error adding asset', fr: 'Erreur lors de l\'ajout de l\'asset', de: 'Fehler beim Hinzufügen des Assets', es: 'Error al añadir el asset'},
'media.ingest.browseError':    {it: 'Errore durante la navigazione cartelle', en: 'Error browsing folders', fr: 'Erreur lors de la navigation des dossiers', de: 'Fehler beim Durchsuchen der Ordner', es: 'Error al navegar por las carpetas'},
```

- [ ] **Step 3: Verifica sintassi JS valida**

Run: `node -e "require('./app/static/js/i18n.js'); console.log('ok')"` (se il file non è un modulo CommonJS puro, verificare invece con: `node --check app/static/js/i18n.js`)
Expected: nessun `SyntaxError`.

- [ ] **Step 4: Commit**

```
feat(media): ingest Fase 4a — chiavi i18n media.ingest.* (5 lingue)
```

---

### Task 8: Markup — bottone toolbar + modal `#media-ingest-modal`

**Files:**
- Modify: `app/templates/pages/media_library.html`

**Interfaces:**
- Consumes: chiavi `media.ingest.*` (Task 7).
- Produces: DOM ids consumati da `media_ingest.js` (Task 9): `media-ingest-modal`, `media-ingest-root`, `media-ingest-breadcrumb`, `media-ingest-up`, `media-ingest-list`, `media-ingest-selected-count`, `media-ingest-checksum`, `media-ingest-project`, `media-ingest-search`, `media-ingest-deliverable`, `media-ingest-confirm-btn`.

- [ ] **Step 1: Aggiungi il bottone nella barra filtri esistente**

```html
<!-- app/templates/pages/media_library.html — dentro il div.card.mb-3.media-filters,
     accanto al bottone "Azzera" esistente (riga 22) -->
    <button type="button" class="btn btn-secondary btn-sm" onclick="mfMediaResetFilters()" data-i18n="media.reset">Azzera</button>
    <button type="button" class="btn btn-primary btn-sm" onclick="mfMediaIngestOpen()" data-i18n="media.ingest.btn">+ Aggiungi asset</button>
    <span id="media-count" class="text-sm text-muted"></span>
```

- [ ] **Step 2: Aggiungi il markup del modal (dopo il modal `#media-assoc-modal` esistente, prima di `{% endblock %}`)**

```html
<!-- Modal Ingest — Fase 4a: browse cartelle StorageVolume + associa a consegna ESISTENTE -->
<div id="media-ingest-modal" class="modal-overlay">
  <div class="modal" style="max-width:900px;width:94vw;">
    <div class="modal-header">
      <strong data-i18n="media.ingest.title">Aggiungi asset da disco</strong>
      <button class="btn btn-ghost btn-icon" onclick="closeModal('media-ingest-modal')">✕</button>
    </div>
    <div class="modal-body">
      <div style="display:flex;gap:14px;">
        <div style="flex:1;min-width:0;">
          <label class="text-sm" data-i18n="media.ingest.root">Volume</label>
          <select id="media-ingest-root" class="form-select" onchange="mfMediaIngestSelectRoot()"><option value=""></option></select>
          <div id="media-ingest-breadcrumb" class="text-sm text-muted" style="margin:8px 0 4px;word-break:break-all;"></div>
          <button type="button" id="media-ingest-up" class="btn btn-secondary btn-sm" style="display:none;margin-bottom:8px;"
                  onclick="mfMediaIngestUp()" data-i18n="media.ingest.up">⬆ Su</button>
          <div id="media-ingest-list" style="max-height:340px;overflow-y:auto;border:1px solid var(--border-1,#333);border-radius:6px;"></div>
          <div class="text-sm" style="margin-top:8px;display:flex;align-items:center;gap:6px;">
            <input type="checkbox" id="media-ingest-checksum">
            <span data-i18n="media.ingest.checksum">Calcola checksum (più lento, dedup affidabile)</span>
          </div>
          <div id="media-ingest-selected-count" class="text-sm text-muted" style="margin-top:6px;"></div>
        </div>
        <div style="width:280px;flex-shrink:0;">
          <label class="text-sm" data-i18n="media.fltProject">Progetto</label>
          <select id="media-ingest-project" class="form-select" onchange="mfMediaIngestLoadDeliv()"><option value=""></option></select>
          <label class="text-sm" data-i18n="media.assocSearch">Cerca consegna</label>
          <input type="text" id="media-ingest-search" class="form-input" oninput="mfMediaIngestSearchDebounced()">
          <label class="text-sm" data-i18n="media.assocDeliverable">Consegna</label>
          <select id="media-ingest-deliverable" class="form-select"><option value=""></option></select>
        </div>
      </div>
    </div>
    <div class="modal-footer">
      <button class="btn btn-secondary" onclick="closeModal('media-ingest-modal')" data-i18n="media.cancel">Annulla</button>
      <button id="media-ingest-confirm-btn" class="btn btn-primary" onclick="mfMediaIngestConfirm()" data-i18n="media.ingest.confirm">Aggiungi e associa</button>
    </div>
  </div>
</div>
```

- [ ] **Step 3: Aggiungi il tag script del nuovo file JS**

```html
<!-- app/templates/pages/media_library.html — blocco {% block scripts %} -->
{% block scripts %}
<script src="/static/js/media_library.js?v={{ app_version }}"></script>
<script src="/static/js/media_ingest.js?v={{ app_version }}"></script>
<script>document.addEventListener('DOMContentLoaded', mfMediaInit);</script>
{% endblock %}
```

- [ ] **Step 4: Verifica manuale — nessun test automatico per template Jinja puro**

Run: `python -c "from jinja2 import Environment, FileSystemLoader; e = Environment(loader=FileSystemLoader('app/templates')); e.get_template('pages/media_library.html'); print('ok')"`
Expected: `ok` (nessun `TemplateSyntaxError`)

- [ ] **Step 5: Commit**

```
feat(media): ingest Fase 4a — markup modal + bottone toolbar

Modal browse cartelle + picker consegna esistente. JS wiring in
media_ingest.js (task successivo) — al momento i bottoni chiamano
funzioni non ancora definite (nessun caricamento pagina rotto: script
tag aggiunto in questo stesso commit, funzioni nel prossimo).
```

---

### Task 9: `media_ingest.js` — browse cartelle + selezione file + submit

**Files:**
- Create: `app/static/js/media_ingest.js`

**Interfaces:**
- Consumes: `api(method, url, body)`, `openModal(id)`, `closeModal(id)`, `escapeHtml(s)`, `mfT(key)`, `toast(msg, type)` (tutti in `app/static/js/global.js`/`i18n.js`), endpoint `GET /media/api/browse`, `POST /media/api/ingest`, `GET /media/api/deliverables` (esistente), `GET /media/api/filters` (esistente, per popolare il select progetto).
- Produces: `mfMediaIngestOpen()`, `mfMediaIngestSelectRoot()`, `mfMediaIngestUp()`, `mfMediaIngestLoadDeliv()`, `mfMediaIngestSearchDebounced()`, `mfMediaIngestConfirm()` — tutte globali, referenziate da `onclick`/`onchange`/`oninput` nel markup (Task 8).

- [ ] **Step 1: Nessun test automatico JS in questo progetto (vanilla, no test runner) — verifica via smoke Playwright a fine blocco. Scrivi direttamente il file.**

```javascript
/**
 * Media Library — Fase 4a: ingest via browsing (associa a consegna ESISTENTE).
 * Vanilla JS, stessi helper globali di media_library.js: api(), openModal(),
 * closeModal(), escapeHtml(), mfT(), toast().
 *
 * Path filesystem possono contenere backslash/apici (Windows): non si
 * interpolano MAI dentro un onclick="..." — solo data-* + delegation.
 */

let _mediaIngestCurrentPath = '';   // '' = roots
let _mediaIngestCurrentVolRoot = ''; // path del volume selezionato (per "Su" che non deve uscire dal volume)
let _mediaIngestSelected = new Map(); // path -> {name, path}
let _mediaIngestSearchDebounce = null;

async function mfMediaIngestOpen() {
  _mediaIngestSelected.clear();
  document.getElementById('media-ingest-checksum').checked = false;
  document.getElementById('media-ingest-project').innerHTML = '<option value=""></option>';
  document.getElementById('media-ingest-search').value = '';
  document.getElementById('media-ingest-deliverable').innerHTML = '<option value=""></option>';
  _mediaIngestRenderSelectedCount();
  openModal('media-ingest-modal');

  try {
    const opt = await api('GET', '/media/api/filters');
    const projSel = document.getElementById('media-ingest-project');
    projSel.innerHTML = '<option value=""></option>' + (opt.projects || []).map(p =>
      `<option value="${p.id}">${escapeHtml((p.code ? p.code + ' — ' : '') + (p.title || ''))}</option>`).join('');
  } catch (e) { console.error('ingest filters', e); }

  try {
    const data = await api('GET', '/media/api/browse?path=');
    const rootSel = document.getElementById('media-ingest-root');
    const roots = data.roots || [];
    rootSel.innerHTML = roots.length
      ? '<option value=""></option>' + roots.map(r =>
          `<option value="${escapeHtml(r.mount_path)}">${escapeHtml(r.name)}</option>`).join('')
      : `<option value="">${escapeHtml(mfT('media.ingest.noVolumes'))}</option>`;
  } catch (e) {
    console.error('ingest roots', e);
    toast(mfT('media.ingest.browseError'), 'error');
  }

  document.getElementById('media-ingest-breadcrumb').textContent = '';
  document.getElementById('media-ingest-up').style.display = 'none';
  document.getElementById('media-ingest-list').innerHTML = '';
  mfMediaIngestLoadDeliv();
}

function mfMediaIngestSelectRoot() {
  const path = document.getElementById('media-ingest-root').value;
  if (!path) return;
  _mediaIngestCurrentVolRoot = path;
  mfMediaIngestBrowse(path);
}

async function mfMediaIngestBrowse(path) {
  let data;
  try {
    data = await api('GET', '/media/api/browse?path=' + encodeURIComponent(path));
  } catch (e) {
    console.error('ingest browse', e);
    toast(mfT('media.ingest.browseError'), 'error');
    return;
  }
  _mediaIngestCurrentPath = data.path;
  document.getElementById('media-ingest-breadcrumb').textContent = data.path;
  const upBtn = document.getElementById('media-ingest-up');
  const canGoUp = data.parent != null && data.path !== _mediaIngestCurrentVolRoot;
  upBtn.style.display = canGoUp ? '' : 'none';
  upBtn.dataset.parent = data.parent || '';
  mfMediaIngestRenderList(data.folders || [], data.files || []);
}

function mfMediaIngestUp() {
  const parent = document.getElementById('media-ingest-up').dataset.parent;
  if (parent) mfMediaIngestBrowse(parent);
}

function mfMediaIngestRenderList(folders, files) {
  const el = document.getElementById('media-ingest-list');
  if (!folders.length && !files.length) {
    el.innerHTML = `<div class="text-sm text-muted" style="padding:14px;">${escapeHtml(mfT('media.ingest.emptyFolder'))}</div>`;
    return;
  }
  const folderRows = folders.map(f => `
    <div class="media-ingest-folder-row" data-path="${escapeHtml(f.path)}"
         style="padding:6px 10px;cursor:pointer;display:flex;align-items:center;gap:8px;" role="button">
      <span>📁</span><span>${escapeHtml(f.name)}</span>
    </div>`).join('');
  const fileRows = files.map(f => {
    const checked = _mediaIngestSelected.has(f.path) ? 'checked' : '';
    return `
    <div class="media-ingest-file-row" style="padding:6px 10px;display:flex;align-items:center;gap:8px;">
      <input type="checkbox" class="media-ingest-file-check" data-path="${escapeHtml(f.path)}"
             data-name="${escapeHtml(f.name)}" ${checked}>
      <span>🎞️</span><span style="flex:1;">${escapeHtml(f.name)}</span>
      <span class="text-muted text-sm">${_mediaIngestFmtSize(f.size)}</span>
    </div>`;
  }).join('');
  el.innerHTML = folderRows + fileRows;

  // Event delegation: niente onclick con path grezzi (backslash/apici Windows).
  el.querySelectorAll('.media-ingest-folder-row').forEach(row => {
    row.addEventListener('click', () => mfMediaIngestBrowse(row.dataset.path));
  });
  el.querySelectorAll('.media-ingest-file-check').forEach(cb => {
    cb.addEventListener('change', () => {
      const path = cb.dataset.path;
      if (cb.checked) _mediaIngestSelected.set(path, {name: cb.dataset.name, path});
      else _mediaIngestSelected.delete(path);
      _mediaIngestRenderSelectedCount();
    });
  });
}

function _mediaIngestFmtSize(bytes) {
  if (!bytes && bytes !== 0) return '';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let v = bytes, i = 0;
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
  return v.toFixed(i === 0 ? 0 : 1) + ' ' + units[i];
}

function _mediaIngestRenderSelectedCount() {
  document.getElementById('media-ingest-selected-count').textContent =
    _mediaIngestSelected.size
      ? mfT('media.ingest.selectedCount').replace('{n}', _mediaIngestSelected.size)
      : '';
}

function mfMediaIngestSearchDebounced() {
  clearTimeout(_mediaIngestSearchDebounce);
  _mediaIngestSearchDebounce = setTimeout(mfMediaIngestLoadDeliv, 300);
}

async function mfMediaIngestLoadDeliv() {
  const pid = document.getElementById('media-ingest-project').value;
  const q = document.getElementById('media-ingest-search').value.trim();
  const params = new URLSearchParams();
  if (pid) params.set('project_id', pid);
  if (q) params.set('q', q);
  let list = [];
  try { list = await api('GET', '/media/api/deliverables?' + params.toString()); }
  catch (e) { console.error('ingest deliv', e); }
  const sel = document.getElementById('media-ingest-deliverable');
  sel.innerHTML = '<option value=""></option>' + list.map(d =>
    `<option value="${d.id}">${escapeHtml((d.project ? d.project.code + ' · ' : '') + d.name + ' [' + d.status + ']')}</option>`).join('');
}

async function mfMediaIngestConfirm() {
  const did = document.getElementById('media-ingest-deliverable').value;
  if (!did) { toast(mfT('media.ingest.pickDeliverable'), 'error'); return; }
  if (!_mediaIngestSelected.size) { toast(mfT('media.ingest.selectFileFirst'), 'error'); return; }

  const fd = new FormData();
  fd.append('deliverable_id', did);
  fd.append('files', JSON.stringify(Array.from(_mediaIngestSelected.values()).map(f => ({path: f.path}))));
  fd.append('compute_checksum', document.getElementById('media-ingest-checksum').checked ? 'true' : 'false');

  try {
    const out = await api('POST', '/media/api/ingest', fd);
    toast(mfT('media.ingest.done')
      .replace('{c}', out.created).replace('{s}', out.skipped_duplicates).replace('{l}', out.linked),
      'success');
    closeModal('media-ingest-modal');
    if (typeof mfMediaLoad === 'function') mfMediaLoad(true);
  } catch (e) {
    console.error('ingest confirm', e);
    toast(mfT('media.ingest.error'), 'error');
  }
}
```

- [ ] **Step 2: Verifica sintassi JS valida**

Run: `node --check app/static/js/media_ingest.js`
Expected: nessun output (0 = sintassi valida)

- [ ] **Step 3: Commit**

```
feat(media): ingest Fase 4a — media_ingest.js browse+selezione+submit

Event delegation su data-path (mai onclick con path grezzi: backslash
e apici su Windows spaccherebbero la stringa JS). Riusa il pattern
project->search->deliverable già collaudato nel modal Associa.
```

---

### Task 10: Checkpoint Blocco B — cache-buster + smoke E2E completo

**Files:**
- Modify: `app/main.py`

- [ ] **Step 1: Bump versione**

```python
# app/main.py riga 2441 — da:
app = FastAPI(title="Claqo", version="3.5.0-alpha.172.270", lifespan=lifespan)
# a:
app = FastAPI(title="Claqo", version="3.5.0-alpha.172.271", lifespan=lifespan)
```

- [ ] **Step 2: Regressione pytest completa**

Run: `pytest tests/test_media_ingest.py tests/test_media_api.py tests/test_media_library.py -v`
Expected: tutti verdi, nessuna regressione sui test Fase A/B/C/D esistenti di Media Library.

- [ ] **Step 3: Relaunch uvicorn no-reload, 127.0.0.1**

Uccidere processi uvicorn precedenti (evita orfani sul socket 8000).
Run: `python -m uvicorn app.main:app --host 127.0.0.1 --port 8000` (background)
Expected: boot pulito.

- [ ] **Step 4: Smoke Playwright — flusso completo reale**

Con Playwright MCP (browser reale, non backend-only — `feedback_smoke_e2e_browser`: il backend smoke non cattura `ReferenceError` JS):

1. Naviga a `http://127.0.0.1:8000/media`, login admin. `browser_console_messages` deve essere vuoto di errori.
2. **Precondizione**: se sul DB di test/dev non esiste ancora nessun `StorageVolume` attivo, crearne uno al volo da `/storage` puntando a una cartella locale temporanea con 1-2 file di test (`.mov` fittizi), oppure verificare che ne esista già uno (Matteo ha già `/storage` configurato per la Media Library Fase A/B). Annotare nel report se questo passaggio richiede setup manuale di Matteo.
3. Click `+ Aggiungi asset` (`data-i18n="media.ingest.btn"`) → il modal `#media-ingest-modal` si apre (`browser_snapshot` per conferma).
4. Seleziona un volume dal dropdown `#media-ingest-root` → verifica che `#media-ingest-list` mostri cartelle/file reali (`browser_network_requests` per confermare `GET /media/api/browse?path=...` → 200).
5. Naviga in una sottocartella (click su una riga cartella) → `#media-ingest-breadcrumb` si aggiorna, bottone "⬆ Su" appare.
6. Seleziona un checkbox file → `#media-ingest-selected-count` mostra "1 file selezionati".
7. Seleziona Progetto → verifica che `#media-ingest-deliverable` si popoli con consegne esistenti del progetto (richiede almeno 1 `JobDeliverable` esistente nel seed/demo DB — se assente, annotarlo come precondizione mancante nel report, non bloccante per il codice).
8. Seleziona una consegna, click "Aggiungi e associa" → verifica `POST /media/api/ingest` → 200, toast di successo, modal si chiude, la tabella asset di `/media` si aggiorna e mostra il nuovo asset.
9. Riapri il modal, riseleziona LO STESSO file, stessa consegna, conferma di nuovo → verifica che il toast riporti `created: 0` (dedup per path+size funziona anche da UI).
10. `browser_console_messages` finale: zero errori JS in tutto il flusso.

Expected: tutti gli step passano. Se un errore JS emerge (es. funzione non definita, `mfT` key mancante), fix immediato prima di procedere al commit finale.

- [ ] **Step 5: Commit**

```
chore(media): bump v3.5.0-alpha.172.271 — cache-buster fine Fase 4a

Chiude Fase 4a: ingest via browsing (StorageVolume whitelist) +
associazione a consegna ESISTENTE. Smoke E2E browser reale verde.
Fase 4b (creazione nuova consegna + extra billing proposto) rimandata.
```

---

## Note per l'esecutore

- **Non toccare `app/routers/storage_admin.py`**: il browse agent-driven esistente (`POST /storage/api/volumes/{vol_id}/browse`) è un meccanismo diverso (SAN facility via agent remoto) e resta fuori scope.
- **Non creare `DeliverableAsset` extra-logica di billing**: `link_asset()` esistente basta, non serve estenderlo. Se emerge la tentazione di aggiungere un flag "extra" durante l'esecuzione di questo piano, è un segnale che si sta sconfinando in Fase 4b — fermarsi e chiedere conferma a Matteo.
- **`compute_checksum` di default `False`** lato UI (checkbox non spuntata): coerente con "veloce di default, integrità opzionale" — Matteo può sempre attivarlo per lotti sensibili.
- Se al momento dello smoke Matteo non ha ancora nessun `StorageVolume` attivo configurato in `/storage`, il modal mostrerà `media.ingest.noVolumes` — comportamento atteso, non un bug (Task 9, `mfMediaIngestOpen`).
