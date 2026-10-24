"""Cleanup violazioni FK (Pacchetto 2, approvato: cancella le righe figlio orfane).

Elimina le righe figlio che puntano a un genitore inesistente, leggendo
`PRAGMA foreign_key_check`. Ripete finché non restano violazioni (un figlio
cancellato può essere genitore di un altro orfano).

Sicurezza (come migrate_quicktime_canonical):
- default dry-run: nessuna scrittura, solo conteggi per tabella;
- --apply richiede --backup (copia SQLite prima della scrittura);
- il DB reale richiede anche --allow-real-db;
- una sola transazione BEGIN IMMEDIATE, rollback su errore.

Uso:
    python scripts/cleanup_fk_violations.py --db copia.db
    python scripts/cleanup_fk_violations.py --db copia.db --apply --backup copia_pre.db
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REAL_DB = ROOT / "mediaflow.db"
MAX_PASSES = 10


def _summary(rows) -> dict:
    out: dict[str, int] = {}
    for table, _rowid, parent, _fkid in rows:
        key = f"{table}->{parent}"
        out[key] = out.get(key, 0) + 1
    return out


def migrate(db_path: Path, apply: bool = False, backup: Path | None = None,
            allow_real_db: bool = False) -> dict:
    db_path = Path(db_path).resolve()
    if not db_path.exists():
        raise FileNotFoundError(db_path)
    if apply:
        if db_path == REAL_DB.resolve() and not allow_real_db:
            raise PermissionError("DB reale: serve --allow-real-db (e backup dedicato).")
        if backup is None:
            raise ValueError("--apply richiede --backup")

    con = sqlite3.connect(str(db_path), timeout=10, isolation_level=None)
    con.execute("PRAGMA busy_timeout=10000")
    try:
        before = con.execute("PRAGMA foreign_key_check").fetchall()
        report = {
            "db": str(db_path),
            "mode": "APPLY" if apply else "DRY-RUN",
            "before": {"total": len(before), "by_relation": _summary(before)},
        }
        if not apply:
            report["after"] = None
            return report

        if backup is not None:
            dst = sqlite3.connect(str(Path(backup).resolve()))
            try:
                con.backup(dst)
            finally:
                dst.close()
            report["backup"] = str(Path(backup).resolve())

        deleted: dict[str, int] = {}
        con.execute("BEGIN IMMEDIATE")
        try:
            for _ in range(MAX_PASSES):
                rows = con.execute("PRAGMA foreign_key_check").fetchall()
                if not rows:
                    break
                for table, rowid, _parent, _fkid in rows:
                    cur = con.execute(f'DELETE FROM "{table}" WHERE rowid=?', (rowid,))
                    deleted[table] = deleted.get(table, 0) + cur.rowcount
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise
        after = con.execute("PRAGMA foreign_key_check").fetchall()
        report["deleted_by_table"] = deleted
        report["deleted_total"] = sum(deleted.values())
        report["after"] = {"total": len(after), "by_relation": _summary(after)}
        return report
    finally:
        con.close()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", required=True, type=Path)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--backup", type=Path, default=None)
    ap.add_argument("--allow-real-db", action="store_true")
    ap.add_argument("--report", type=Path, default=None)
    args = ap.parse_args(argv)
    try:
        report = migrate(args.db, apply=args.apply, backup=args.backup,
                         allow_real_db=args.allow_real_db)
    except (PermissionError, ValueError, FileNotFoundError) as e:
        print(f"ERRORE: {e}", file=sys.stderr)
        return 2
    text = json.dumps(report, indent=2, ensure_ascii=False)
    print(text)
    if args.report:
        args.report.write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
