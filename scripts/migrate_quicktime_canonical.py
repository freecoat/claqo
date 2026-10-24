"""Migrazione QuickTime canonico (Pacchetto 2 — decisione A).

Crea UN Container globale canonico "QuickTime" (tenant NULL, is_preset_global=1)
e rimappa su di esso i DeliveryItem che puntano a container_id orfano (=1
inesistente) o al duplicato custom tenant (=23). I container duplicati vengono
disattivati (is_active=0), non cancellati.

Sicurezza:
- default dry-run: nessuna scrittura, solo report JSON;
- --apply richiede --backup (copia SQLite prima della scrittura);
- il DB reale (mediaflow.db nella root) richiede anche --allow-real-db;
- transazione BEGIN IMMEDIATE unica, rollback su qualunque errore;
- idempotente: una seconda esecuzione non trova nulla da rimappare.

Uso:
    python scripts/migrate_quicktime_canonical.py --db copia.db
    python scripts/migrate_quicktime_canonical.py --db copia.db --apply --backup copia_pre.db
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REAL_DB = ROOT / "mediaflow.db"
LEGACY_IDS = (1, 23)
CANONICAL = {
    "name": "QuickTime",
    "extension": ".mov",
    "op_pattern": None,
    "is_image_sequence": 0,
    "media_kind": "mixed",
    "description": "Apple QuickTime single-file container. Supporta ProRes/H.264/HEVC/AAC/ALAC.",
    "is_preset_global": 1,
    "is_active": 1,
    "sort_order": 10,
}


def _now() -> str:
    return datetime.now(timezone.utc).replace(tzinfo=None).isoformat(sep=" ")


def _is_quicktime(row) -> bool:
    name = (row["name"] or "").strip().lower()
    ext = (row["extension"] or "").strip().lower().lstrip(".")
    return "quicktime" in name or ext == "mov"


def _fk_summary(con) -> dict:
    out: dict[str, int] = {}
    for table, _rowid, parent, _fkid in con.execute("PRAGMA foreign_key_check").fetchall():
        key = f"{table}->{parent}"
        out[key] = out.get(key, 0) + 1
    return out


def plan(con) -> dict:
    con.row_factory = sqlite3.Row
    containers = {r["id"]: r for r in con.execute("SELECT * FROM delivery_containers")}
    canonical_rows = [
        r for r in containers.values()
        if r["tenant_id"] is None and r["is_preset_global"] == 1 and _is_quicktime(r)
    ]
    if len(canonical_rows) > 1:
        raise RuntimeError(
            "Più QuickTime globali canonici: ambiguità, intervento manuale richiesto: "
            + ", ".join(str(r["id"]) for r in canonical_rows)
        )

    source_ids: list[int] = []
    for cid in LEGACY_IDS:
        row = containers.get(cid)
        if row is None:
            source_ids.append(cid)  # orfano: nessun container con quell'id
        elif _is_quicktime(row):
            source_ids.append(cid)  # duplicato custom QuickTime
        else:
            raise RuntimeError(
                f"container id={cid} esiste ma non è QuickTime ('{row['name']}'): "
                "non rimappo automaticamente."
            )

    marks = ",".join("?" * len(source_ids))
    items = {
        r["container_id"]: r["n"]
        for r in con.execute(
            f"SELECT container_id, COUNT(*) AS n FROM delivery_items "
            f"WHERE container_id IN ({marks}) GROUP BY container_id",
            source_ids,
        )
    }
    return {
        "canonical_existing_id": canonical_rows[0]["id"] if canonical_rows else None,
        "source_container_ids": source_ids,
        "items_to_remap": {str(k): v for k, v in items.items()},
        "items_total": sum(items.values()),
        "containers_to_deactivate": [
            cid for cid in source_ids
            if cid in containers and containers[cid]["is_active"] == 1
        ],
    }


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
        report = {"db": str(db_path), "mode": "APPLY" if apply else "DRY-RUN"}
        con.row_factory = sqlite3.Row
        report["before"] = {"fk_violations": _fk_summary(con)}
        p = plan(con)
        report["plan"] = p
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

        con.execute("PRAGMA foreign_keys=ON")
        con.execute("BEGIN IMMEDIATE")
        try:
            canonical_id = p["canonical_existing_id"]
            if canonical_id is None:
                cols = ["tenant_id", "name", "extension", "op_pattern", "is_image_sequence",
                        "media_kind", "description", "is_preset_global", "is_active",
                        "sort_order", "created_at", "updated_at"]
                values = [None, CANONICAL["name"], CANONICAL["extension"], CANONICAL["op_pattern"],
                          CANONICAL["is_image_sequence"], CANONICAL["media_kind"],
                          CANONICAL["description"], CANONICAL["is_preset_global"],
                          CANONICAL["is_active"], CANONICAL["sort_order"], _now(), _now()]
                cur = con.execute(
                    f"INSERT INTO delivery_containers ({', '.join(cols)}) "
                    f"VALUES ({', '.join('?' * len(cols))})", values)
                canonical_id = cur.lastrowid
            moved = 0
            for cid in p["source_container_ids"]:
                cur = con.execute(
                    "UPDATE delivery_items SET container_id=? WHERE container_id=?",
                    (canonical_id, cid))
                moved += cur.rowcount
            for cid in p["containers_to_deactivate"]:
                if cid != canonical_id:
                    con.execute(
                        "UPDATE delivery_containers SET is_active=0, updated_at=? WHERE id=?",
                        (_now(), cid))
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise
        report["canonical_id"] = canonical_id
        report["items_remapped"] = moved
        report["after"] = {"fk_violations": _fk_summary(con)}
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
    except (PermissionError, ValueError, RuntimeError, FileNotFoundError) as e:
        print(f"ERRORE: {e}", file=sys.stderr)
        return 2
    text = json.dumps(report, indent=2, ensure_ascii=False)
    print(text)
    if args.report:
        args.report.write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
