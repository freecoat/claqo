"""Cartelle del server che Claqo non deve mai rendere raggiungibili.

Un volume di storage apre al browsing, all'ingest e al download tutto ciò
che contiene. Senza limiti, chi può registrarne uno può leggere la cartella
dell'applicazione (``.env``, ``mediaflow.db``), le cartelle di sistema o la
home dell'utente che esegue il server.

Il controllo vale in tre punti: registrazione/modifica di un volume,
validazione dei percorsi di Media (browse/ingest) e download di un asset
locale. Così anche un volume già registrato su un percorso vietato non
espone nulla.
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Optional

from app.config import settings

APP_ROOT = Path(__file__).resolve().parent.parent.parent

# Sottocartelle della home con credenziali o dati di programma.
_HOME_SENSITIVE = (".ssh", ".aws", ".azure", ".config", ".gnupg", ".kube", ".docker",
                   "AppData", "Library")
_POSIX_SYSTEM = ("/etc", "/usr", "/bin", "/sbin", "/lib", "/lib64", "/var", "/boot",
                 "/proc", "/sys", "/dev", "/root", "/opt", "/System", "/Library",
                 "/private", "/Applications")


def _resolve(p) -> Optional[Path]:
    try:
        return Path(p).expanduser().resolve()
    except (OSError, RuntimeError, ValueError):
        return None


def _inside(path: Path, root: Optional[Path]) -> bool:
    return root is not None and (path == root or root in path.parents)


def _allowed_roots() -> list[Path]:
    roots = [_resolve(settings.upload_dir), _resolve(tempfile.gettempdir())]
    return [r for r in roots if r is not None]


def _system_roots() -> list[Path]:
    roots = []
    for var in ("SystemRoot", "windir", "ProgramFiles", "ProgramFiles(x86)", "ProgramData"):
        v = os.environ.get(var)
        if v:
            roots.append(_resolve(v))
    if os.name != "nt":
        roots.extend(_resolve(p) for p in _POSIX_SYSTEM)
    return [r for r in roots if r is not None]


def forbidden_reason(path) -> Optional[str]:
    """Motivo per cui ``path`` non può essere esposto, o None se è consentito."""
    r = _resolve(path)
    if r is None:
        return "percorso non valido"
    # Uploads di Claqo e cartella temporanea: aree di lavoro previste.
    if any(_inside(r, a) for a in _allowed_roots()):
        return None
    if _inside(r, APP_ROOT) or r in APP_ROOT.parents:
        return "cartella dell'applicazione Claqo (o una che la contiene)"
    home = _resolve(Path.home())
    if home is not None:
        if r == home or r in home.parents:
            return "cartella utente del server (o una che la contiene)"
        for sub in _HOME_SENSITIVE:
            if _inside(r, home / sub):
                return f"cartella riservata della home ({sub})"
    for s in _system_roots():
        if _inside(r, s):
            return "cartella di sistema"
    return None


def is_forbidden(path) -> bool:
    return forbidden_reason(path) is not None
