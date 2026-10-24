"""Persistenza file capitolato sorgente + cleanup orphan.
Salva i documenti caricati per ri-analisi/audit; pulisce i file non
referenziati da alcun DeliveryTemplate. v3.5.0-alpha.172.228."""
import logging
import os
import time
import uuid
from pathlib import Path

logger = logging.getLogger(__name__)

UPLOAD_DIR = Path("data/capitolato_uploads")
CORPUS_DIR = Path(__file__).resolve().parents[2] / "docs" / "capitolati_esempio"
_ALLOWED_EXT = {".pdf", ".docx", ".doc", ".xlsx", ".txt"}


def save_capitolato_upload(file_bytes: bytes, filename: str) -> str:
    ext = os.path.splitext(filename or "")[1].lower()
    if ext not in _ALLOWED_EXT:
        ext = ".bin"
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    name = f"{uuid.uuid4().hex}{ext}"
    dest = UPLOAD_DIR / name
    dest.write_bytes(file_bytes)
    return f"data/capitolato_uploads/{name}"


def _upload_root() -> Path:
    return UPLOAD_DIR.resolve()


def _is_inside_upload(resolved: Path) -> bool:
    base = _upload_root()
    return resolved == base or base in resolved.parents


def _persisted_path(rel_path: str) -> Path | None:
    """Risolve un path persistito solo se è un file dentro UPLOAD_DIR."""
    if not rel_path:
        return None
    try:
        resolved = Path(rel_path).resolve()
    except (OSError, ValueError):
        return None
    if not _is_inside_upload(resolved) or not resolved.is_file():
        return None
    return resolved


def _validate_source_name(name: str | None) -> str | None:
    """Valida un nome di file del corpus (niente separatori o traversal)."""
    if name is None:
        return None
    if not isinstance(name, str):
        raise ValueError("source_document_name non valido")
    name = name.strip()
    if not name:
        return None
    if "\x00" in name or "/" in name or "\\" in name or name in (".", ".."):
        raise ValueError("source_document_name non valido")
    if Path(name).name != name:
        raise ValueError("source_document_name non valido")
    return name


def normalize_source_reference(
    rel_path: str | None, name: str | None,
) -> tuple[str | None, str | None]:
    """Normalizza/valida i riferimenti al documento sorgente prima del save.

    `source_document_path` deve stare dentro UPLOAD_DIR; `source_document_name`
    deve essere un semplice nome file (niente path traversal). Non richiede che
    il file esista: il save può precedere la materializzazione su disco.
    """
    rel_path = (rel_path or "").strip() or None
    if rel_path:
        try:
            resolved = Path(rel_path).resolve()
        except (OSError, ValueError):
            raise ValueError("source_document_path non valido")
        if not _is_inside_upload(resolved):
            raise ValueError("source_document_path fuori dalla directory upload")
    return rel_path, _validate_source_name(name)


def _read_persisted_bytes(rel_path: str) -> bytes | None:
    """Legge bytes da un file dentro UPLOAD_DIR; None se non valido/mancante."""
    p = _persisted_path(rel_path)
    if p is None:
        return None
    try:
        return p.read_bytes()
    except OSError:
        return None


def read_capitolato_text(rel_path: str) -> str:
    from app.services.deliverables_parser import extract_text_from_file
    p = Path(rel_path)
    try:
        resolved = p.resolve()
    except OSError:
        raise ValueError(f"Path non valido: {rel_path}")
    if not _is_inside_upload(resolved):
        raise ValueError(f"Path outside upload dir: {rel_path}")
    if not resolved.is_file():
        raise FileNotFoundError(rel_path)
    return extract_text_from_file(resolved.read_bytes(), resolved.name)


def resolve_capitolato_path(template) -> Path | None:
    """Path del documento sorgente, con guardia anti-traversal su entrambi i rami.

    Priorità: upload persistito -> corpus docs/capitolati_esempio/.
    """
    rel_path = getattr(template, "source_document_path", None)
    if rel_path:
        p = _persisted_path(rel_path)
        if p is not None:
            return p

    name = getattr(template, "source_document_name", None)
    try:
        safe_name = _validate_source_name(name)
    except ValueError:
        return None
    if safe_name:
        corpus_dir = CORPUS_DIR.resolve()
        try:
            candidate = (corpus_dir / safe_name).resolve()
            candidate.relative_to(corpus_dir)
        except (ValueError, OSError):
            return None
        if candidate.is_file():
            return candidate
    return None


def resolve_capitolato_source(template) -> tuple[bytes, str] | None:
    """Returns (file_bytes, filename) for a template's source document.
    Priority:
      1. Persisted upload (template.source_document_path inside UPLOAD_DIR).
      2. Corpus fallback (template.source_document_name under docs/capitolati_esempio/).
      3. None if neither is available.
    Path-traversal guard applied to both branches.
    """
    path = resolve_capitolato_path(template)
    if path is None:
        return None
    try:
        return (path.read_bytes(), path.name)
    except OSError:
        return None


def sweep_capitolato_uploads(db, max_age_h: int = 24) -> int:
    """Elimina i file più vecchi di max_age_h non referenziati da template.

    Fail-closed: se non riusciamo a leggere i riferimenti dal DB, non
    cancelliamo nulla (prima un errore query diventava set() → purge dei file
    ancora referenziati). Errori di I/O sono loggati, non sollevati.
    """
    from app.models.models import DeliveryTemplate
    if not UPLOAD_DIR.exists():
        return 0
    try:
        rows = (
            db.query(DeliveryTemplate.source_document_path)
            .execution_options(include_deleted=True)
            .filter(DeliveryTemplate.source_document_path.isnot(None))
            .all()
        )
    except Exception as e:
        logger.warning("sweep: query referenced fallita, nessun file eliminato: %s", e)
        return 0

    referenced: set[Path] = set()
    for (value,) in rows:
        if not value:
            continue
        try:
            referenced.add(Path(value).resolve())
        except (OSError, ValueError):
            continue

    cutoff = time.time() - max_age_h * 3600
    removed = 0
    try:
        candidates = list(UPLOAD_DIR.iterdir())
    except OSError as e:
        logger.warning("sweep: lettura UPLOAD_DIR fallita: %s", e)
        return 0
    for f in candidates:
        try:
            if not f.is_file():
                continue
            if f.resolve() in referenced:
                continue
            if f.stat().st_mtime < cutoff:
                f.unlink()
                removed += 1
        except OSError as e:
            logger.warning(f"sweep: unlink {f} fallito: {e}")
    return removed
