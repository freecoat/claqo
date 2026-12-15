"""Backup automatico di tutto Claqo (v3.5.0-alpha.172.375).

Matteo 16/12/2026: "ci deve essere una routine di backup periodica di tutto
Claqo". Ogni giorno, all'ora scelta, Claqo scrive nella cartella di backup:

- `claqo-backup-AAAAMMGG-HHMMSS.zip` con il database (copia coerente fatta
  con l'API di backup di SQLite, anche a server acceso) e `metadata.json`;
  `.env` solo se richiesto (contiene le chiavi: senza, al ripristino vanno
  reinserite le chiavi AI e i collegamenti Google);
- `uploads/`: copia speculare dei file caricati in Claqo, aggiornata solo per
  i file nuovi o cambiati. Un file sparito da Claqo non si perde subito: va in
  `uploads_tolti/AAAAMMGG/` e lì resta quanto i backup giornalieri.

Rotazione: restano gli ultimi N backup giornalieri più il primo di ogni mese
per M mesi. Configurazione e stato in due file JSON accanto al database
(`.claqo_backup.json`, `.claqo_backup_status.json`), fuori da uploads.
La cartella di backup dovrebbe stare su un altro disco o su un NAS.
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import tempfile
import time
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

from app.config import settings

DEFAULTS = {
    "enabled": True,
    "dest_dir": "backups",
    "hour": 3,
    "keep_daily": 14,
    "keep_monthly": 12,
    "include_uploads": True,
    "include_env": False,
}
_PREFIX = "claqo-backup-"
# Segna una cartella come "di Claqo": senza, Claqo non scrive, non sposta e
# non cancella niente in una cartella che contiene già altro.
MARKER = ".claqo_backup_dir"
_APP_DIR = Path(__file__).resolve().parents[1]      # app/ (codice, static, template)


# ── percorsi ───────────────────────────────────────────────────

def db_path() -> Optional[Path]:
    url = settings.database_url
    if not url.startswith("sqlite"):
        return None
    raw = url.split(":///", 1)[1] if ":///" in url else ""
    if not raw or raw == ":memory:":
        return None
    return Path(raw).resolve()


def _home() -> Path:
    p = db_path()
    return p.parent if p else Path.cwd()


def _config_file() -> Path:
    return _home() / ".claqo_backup.json"


def _status_file() -> Path:
    return _home() / ".claqo_backup_status.json"


def dest_path(cfg: dict) -> Path:
    d = Path(cfg.get("dest_dir") or DEFAULTS["dest_dir"]).expanduser()
    return d if d.is_absolute() else (_home() / d)


# ── configurazione e stato ────────────────────────────────────

def _read_json(p: Path) -> dict:
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def load_config() -> dict:
    cfg = dict(DEFAULTS)
    cfg.update({k: v for k, v in _read_json(_config_file()).items() if k in DEFAULTS})
    return cfg


def save_config(**changes) -> dict:
    cfg = load_config()
    for k, v in changes.items():
        if k not in DEFAULTS or v is None:
            continue
        cfg[k] = v
    cfg["hour"] = int(cfg["hour"])
    cfg["keep_daily"] = int(cfg["keep_daily"])
    cfg["keep_monthly"] = int(cfg["keep_monthly"])
    if not 0 <= cfg["hour"] <= 23:
        raise ValueError("Ora tra 0 e 23")
    if not 1 <= cfg["keep_daily"] <= 365:
        raise ValueError("Backup giornalieri da tenere: tra 1 e 365")
    if not 0 <= cfg["keep_monthly"] <= 120:
        raise ValueError("Backup mensili da tenere: tra 0 e 120")
    cfg["dest_dir"] = str(cfg["dest_dir"] or "").strip() or DEFAULTS["dest_dir"]
    check_dest(dest_path(cfg))
    _config_file().write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    return cfg


def check_dest(dest: Path) -> None:
    """La cartella di backup non deve essere servita dal web né mescolarsi
    con file non di Claqo (la copia speculare sposta e cancella)."""
    dest = dest.resolve()
    up = Path(settings.upload_dir).resolve()
    for forbidden, msg in ((up, "dentro uploads"), (_APP_DIR, "dentro il programma di Claqo")):
        if dest == forbidden or forbidden in dest.parents or dest in forbidden.parents:
            raise ValueError(f"La cartella di backup non può stare {msg}")
    if dest.exists():
        if not dest.is_dir():
            raise ValueError("Il percorso di backup non è una cartella")
        if not (dest / MARKER).exists() and any(dest.iterdir()):
            raise ValueError("La cartella contiene già altri file: scegline una vuota o nuova")


def _claim_dest(dest: Path) -> None:
    check_dest(dest)
    dest.mkdir(parents=True, exist_ok=True)
    m = dest / MARKER
    if not m.exists():
        m.write_text("Cartella dei backup di Claqo. Non metterci altri file.\n", encoding="utf-8")


def load_status() -> dict:
    return _read_json(_status_file())


def _save_status(st: dict) -> None:
    try:
        _status_file().write_text(json.dumps(st, indent=2), encoding="utf-8")
    except Exception:
        pass


# ── elenco e rotazione ────────────────────────────────────────

def _stamp(p: Path) -> Optional[datetime]:
    try:
        return datetime.strptime(p.stem[len(_PREFIX):], "%Y%m%d-%H%M%S")
    except Exception:
        return None


def list_backups(cfg: Optional[dict] = None) -> list[dict]:
    cfg = cfg or load_config()
    d = dest_path(cfg)
    if not d.is_dir():
        return []
    out = []
    for p in d.glob(_PREFIX + "*.zip"):
        ts = _stamp(p)
        if ts:
            out.append({"name": p.name, "at": ts.isoformat(), "size": p.stat().st_size})
    return sorted(out, key=lambda r: r["at"], reverse=True)


def rotate(dest: Path, keep_daily: int, keep_monthly: int, now: Optional[datetime] = None) -> list[str]:
    """Tiene gli ultimi `keep_daily` backup + il primo di ogni mese per
    `keep_monthly` mesi. Restituisce i nomi cancellati."""
    now = now or datetime.now()
    files = sorted(((p, _stamp(p)) for p in dest.glob(_PREFIX + "*.zip")), key=lambda x: x[1] or datetime.min,
                   reverse=True)
    files = [(p, ts) for p, ts in files if ts]
    keep = {p for p, _ in files[:keep_daily]}
    if keep_monthly:
        first_of_month = {}
        for p, ts in sorted(files, key=lambda x: x[1]):
            first_of_month.setdefault((ts.year, ts.month), p)
        limit = (now.year * 12 + now.month - 1) - keep_monthly
        for (y, m), p in first_of_month.items():
            if y * 12 + m - 1 > limit:
                keep.add(p)
    gone = []
    for p, _ in files:
        if p not in keep:
            try:
                p.unlink()
                gone.append(p.name)
            except Exception:
                pass
    # cartelle dei file tolti da uploads più vecchie dei giorni tenuti
    trash = dest / "uploads_tolti"
    if trash.is_dir():
        cutoff = now - timedelta(days=keep_daily)
        for sub in trash.iterdir():
            try:
                if sub.is_dir() and datetime.strptime(sub.name, "%Y%m%d") < cutoff:
                    shutil.rmtree(sub, ignore_errors=True)
            except ValueError:
                continue
    return gone


# ── copia ─────────────────────────────────────────────────────

def _copy_db(src: Path, dst: Path) -> None:
    """Copia coerente anche con il server acceso (API di backup SQLite)."""
    s = sqlite3.connect(str(src))
    d = sqlite3.connect(str(dst))
    try:
        s.backup(d)
    finally:
        d.close()
        s.close()


def mirror_uploads(src: Path, dst: Path, trash_root: Path, today: str) -> dict:
    """Copia i file nuovi o cambiati; i file spariti da src vanno nel cestino
    del giorno invece di essere cancellati."""
    copied = moved = 0
    src = src.resolve()
    dst.mkdir(parents=True, exist_ok=True)
    seen = set()
    for root, _dirs, files in os.walk(src):
        rp = Path(root)
        for f in files:
            sp = rp / f
            rel = sp.relative_to(src)
            seen.add(rel.as_posix())
            dp = dst / rel
            try:
                st = sp.stat()
                if dp.exists():
                    dt = dp.stat()
                    if dt.st_size == st.st_size and int(dt.st_mtime) >= int(st.st_mtime):
                        continue
                dp.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(sp, dp)
                copied += 1
            except OSError:
                continue
    for root, _dirs, files in os.walk(dst):
        rp = Path(root)
        for f in files:
            dp = rp / f
            rel = dp.relative_to(dst)
            if rel.as_posix() in seen:
                continue
            tp = trash_root / today / rel
            try:
                tp.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(dp), str(tp))
                moved += 1
            except OSError:
                continue
    return {"copied": copied, "moved": moved}


def run_backup(cfg: Optional[dict] = None, now: Optional[datetime] = None,
               app_version: str = "?") -> dict:
    """Esegue un backup completo. Scrive sempre lo stato; solleva in caso di errore."""
    cfg = cfg or load_config()
    now = now or datetime.now()
    t0 = time.time()
    st = load_status()
    st["last_attempt"] = now.isoformat()
    try:
        src = db_path()
        if src is None or not src.exists():
            raise RuntimeError("Database SQLite non trovato")
        dest = dest_path(cfg)
        _claim_dest(dest)
        name = f"{_PREFIX}{now:%Y%m%d-%H%M%S}.zip"
        final = dest / name
        with tempfile.TemporaryDirectory() as tmp:
            tdb = Path(tmp) / src.name
            _copy_db(src, tdb)
            part = dest / (name + ".part")
            with zipfile.ZipFile(part, "w", compression=zipfile.ZIP_DEFLATED) as z:
                z.write(tdb, src.name)
                meta = {"app_version": app_version, "created_at": now.isoformat(),
                        "database": src.name, "include_env": bool(cfg.get("include_env")),
                        "uploads": "uploads/ (copia speculare nella stessa cartella)"
                                   if cfg.get("include_uploads") else None}
                z.writestr("metadata.json", json.dumps(meta, indent=2))
                env = Path.cwd() / ".env"
                if cfg.get("include_env") and env.exists():
                    z.write(env, ".env")
            part.replace(final)
        up = {"copied": 0, "moved": 0}
        if cfg.get("include_uploads"):
            src_up = Path(settings.upload_dir)
            if src_up.is_dir():
                up = mirror_uploads(src_up, dest / "uploads", dest / "uploads_tolti", f"{now:%Y%m%d}")
        removed = rotate(dest, int(cfg["keep_daily"]), int(cfg["keep_monthly"]), now)
        res = {"ok": True, "file": name, "size": final.stat().st_size,
               "seconds": round(time.time() - t0, 1), "uploads": up, "rotated": removed}
        st.update({"last_ok": now.isoformat(), "last_file": name, "last_size": res["size"],
                   "last_seconds": res["seconds"], "last_uploads": up, "last_error": None,
                   "last_error_at": None})
        _save_status(st)
        return res
    except Exception as e:
        st.update({"last_error": str(e)[:500], "last_error_at": now.isoformat()})
        _save_status(st)
        raise


def is_due(cfg: dict, st: dict, now: Optional[datetime] = None) -> bool:
    """Una volta al giorno, dopo l'ora scelta. Dopo un errore riprova
    al massimo ogni ora."""
    if not cfg.get("enabled"):
        return False
    now = now or datetime.now()
    if now.hour < int(cfg["hour"]):
        return False
    last_ok = st.get("last_ok")
    if last_ok and last_ok[:10] == now.date().isoformat():
        return False
    err_at = st.get("last_error_at")
    if err_at:
        try:
            if now - datetime.fromisoformat(err_at) < timedelta(hours=1):
                return False
        except ValueError:
            pass
    return True
