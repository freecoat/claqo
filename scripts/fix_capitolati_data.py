"""v3.5.0-alpha.172.294 — Manutenzione dati capitolati (dry-run di default).

Tre azioni, nate dall'audit del 25 ottobre 2026 su `scripts/audit_capitolati.py`
(0 ERROR, 14 WARN) e dal controllo di completezza:

  colorspace   12 voci con `color_space` wide/HDR (es. "Rec.2020 PQ") ma
               `hdr_format='SDR'`: contraddizione. Per 2 voci il NOME dice
               "SDR" (NBCU "UHD SDR Master") → il colorspace va riportato a
               SDR. Per le altre 10 (RAI UHDTV) il nome non dice nulla:
               restano da decidere, si toccano solo con --assume.

  pricelist    Voci senza `suggested_price_item_id`. Oggi: PARAMOUNT-SCRIPTED-
               EP-V3, 21 su 21 — l'unico capitolato attivo del tutto scollegato
               dal listino (gli altri sono al 100%), quindi da lì non si quota.
               Usa il matcher esistente (euristico se l'AI non è configurata);
               --apply scrive SOLO sopra la soglia di confidenza.

  templates    Capitolati attivi senza alcuna voce: inutili in produzione e
               rumorosi nei menu (EXAMPLE-THEATRICAL è la demo,
               NBCU-LONGFORM-UHD-HDR10 è un doppione vuoto di NBCU).
               --apply li archivia (is_active=False, recuperabili).

Sicurezza (stesso schema di cleanup_fk_violations.py):
- default dry-run: nessuna scrittura, solo il report;
- --apply richiede --backup (copia SQLite prima della scrittura);
- sul DB reale serve anche --allow-real-db;
- una transazione sola, rollback su errore.

Uso:
    python scripts/fix_capitolati_data.py --db copia.db colorspace
    python scripts/fix_capitolati_data.py --db copia.db colorspace --assume sdr
    python scripts/fix_capitolati_data.py --db copia.db pricelist --min-confidence 0.5
    python scripts/fix_capitolati_data.py --db copia.db templates \\
        --apply --backup copia_pre.db
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REAL_DB = ROOT / "mediaflow.db"

# Gamut "wide"/HDR che non possono convivere con hdr_format=SDR.
_WIDE_MARKERS = ("pq", "hlg", "2020", "2100")
# Riscrittura verso SDR: si toglie il transfer, resta il gamut.
_TO_SDR = {
    "rec.2020 pq": "Rec.2020",
    "rec.2020 hlg": "Rec.2020",
    "bt.2020 pq": "BT.2020",
    "bt.2020 hlg": "BT.2020",
    "rec.2100 pq": "Rec.2020",
    "rec.2100 hlg": "Rec.2020",
}
# Riscrittura verso HDR: si tiene il colorspace, cambia hdr_format.
_PQ_TO_HDR = "HDR10"
_HLG_TO_HDR = "HLG"


def _connect(db_path: Path, apply: bool, backup: Path | None,
             allow_real_db: bool) -> sqlite3.Connection:
    db_path = Path(db_path).resolve()
    if not db_path.exists():
        raise FileNotFoundError(db_path)
    if apply:
        if db_path == REAL_DB.resolve() and not allow_real_db:
            raise PermissionError("DB reale: serve --allow-real-db (e un backup dedicato).")
        if not backup:
            raise ValueError("--apply richiede --backup <file>")
        backup = Path(backup).resolve()
        if backup.exists():
            raise FileExistsError(f"backup già esistente: {backup}")
        src = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
        dst = sqlite3.connect(backup)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        print(f"backup: {backup}")
    uri = f"file:{db_path.as_posix()}" + ("" if apply else "?mode=ro")
    con = sqlite3.connect(uri, uri=True)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    return con


# ── colorspace ─────────────────────────────────────────────────────────

def _is_wide(cs: str) -> bool:
    low = (cs or "").lower()
    return any(m in low for m in _WIDE_MARKERS)


def action_colorspace(con: sqlite3.Connection, apply: bool, assume: str | None) -> int:
    rows = con.execute("""
        SELECT i.id, i.name, i.color_space, i.hdr_format, t.code
        FROM delivery_items i JOIN delivery_templates t ON t.id = i.delivery_template_id
        WHERE i.is_active = 1 AND i.hdr_format = 'SDR'
          AND i.color_space IS NOT NULL AND i.color_space <> ''
        ORDER BY t.code, i.id
    """).fetchall()
    targets = [r for r in rows if _is_wide(r["color_space"])]
    if not targets:
        print("colorspace: nessuna contraddizione.")
        return 0

    planned, ambiguous = [], []
    for r in targets:
        name_says_sdr = "sdr" in (r["name"] or "").lower()
        low = (r["color_space"] or "").lower()
        if name_says_sdr or assume == "sdr":
            new_cs = _TO_SDR.get(low)
            if not new_cs:
                # gamut non mappato: togli solo il transfer dal descrittore
                new_cs = (r["color_space"].replace("PQ", "").replace("HLG", "").strip()
                          or r["color_space"])
            planned.append((r, "color_space", new_cs,
                            "nome dice SDR" if name_says_sdr else "--assume sdr"))
        elif assume == "hdr":
            new_hdr = _HLG_TO_HDR if "hlg" in low else _PQ_TO_HDR
            planned.append((r, "hdr_format", new_hdr, "--assume hdr"))
        else:
            ambiguous.append(r)

    print(f"colorspace: {len(targets)} voci contraddittorie "
          f"({len(planned)} risolvibili, {len(ambiguous)} da decidere)")
    for r, field, value, why in planned:
        old = r["color_space"] if field == "color_space" else r["hdr_format"]
        print(f"  #{r['id']:>3} {r['code']:<26} {r['name'][:38]:<38} "
              f"{field}: {old!r} -> {value!r}   [{why}]")
    for r in ambiguous:
        print(f"  #{r['id']:>3} {r['code']:<26} {r['name'][:38]:<38} "
              f"cs={r['color_space']!r} hdr={r['hdr_format']!r}   [serve --assume sdr|hdr]")

    if not apply or not planned:
        if planned:
            print("  (dry-run: nessuna scrittura)")
        return len(planned)

    con.execute("BEGIN IMMEDIATE")
    try:
        for r, field, value, _why in planned:
            con.execute(
                f"UPDATE delivery_items SET {field} = ?, updated_at = CURRENT_TIMESTAMP "
                "WHERE id = ?",
                (value, r["id"]),
            )
        con.commit()
    except Exception:
        con.rollback()
        raise
    print(f"  applicate {len(planned)} correzioni.")
    return len(planned)


# ── templates vuoti ────────────────────────────────────────────────────

def action_templates(con: sqlite3.Connection, apply: bool) -> int:
    rows = con.execute("""
        SELECT t.id, t.code, t.name, t.broadcaster,
               (SELECT COUNT(*) FROM delivery_items i
                 WHERE i.delivery_template_id = t.id AND i.is_active = 1) AS n
        FROM delivery_templates t
        WHERE t.is_active = 1
        ORDER BY t.code
    """).fetchall()
    empty = [r for r in rows if r["n"] == 0]
    print(f"templates: {len(empty)} capitolati attivi senza voci")
    for r in empty:
        print(f"  #{r['id']:>2} {r['code']:<30} {r['name'][:44]}")

    # Doppioni per emittente: segnalati, mai archiviati in automatico — quale
    # sia il capitolato "buono" è una decisione di dominio.
    dups = con.execute("""
        SELECT broadcaster, COUNT(*) n, GROUP_CONCAT(code, ' | ') codes
        FROM delivery_templates WHERE is_active = 1 AND broadcaster IS NOT NULL
        GROUP BY broadcaster HAVING n > 1
    """).fetchall()
    if dups:
        print("  sovrapposizioni per emittente (solo segnalazione):")
        for d in dups:
            print(f"    {d['broadcaster'][:40]:<40} {d['n']}x  {d['codes']}")

    if not apply or not empty:
        if empty:
            print("  (dry-run: nessuna scrittura)")
        return len(empty)

    con.execute("BEGIN IMMEDIATE")
    try:
        for r in empty:
            con.execute(
                "UPDATE delivery_templates SET is_active = 0, updated_at = CURRENT_TIMESTAMP "
                "WHERE id = ?", (r["id"],)
            )
        con.commit()
    except Exception:
        con.rollback()
        raise
    print(f"  archiviati {len(empty)} capitolati (recuperabili da /delivery-templates).")
    return len(empty)


# ── pricelist ──────────────────────────────────────────────────────────

def action_pricelist(db_path: Path, apply: bool, min_confidence: float,
                     template_code: str | None) -> int:
    """Usa il matcher applicativo (AI se configurata, altrimenti euristico).

    Gira sull'ORM e non sulla connessione sqlite grezza perché il matcher
    lavora sui modelli; il DB è quello passato con --db.
    """
    os.environ["DATABASE_URL"] = f"sqlite:///{Path(db_path).resolve().as_posix()}"
    os.environ.setdefault("APP_ENV", "staging")
    sys.path.insert(0, str(ROOT))
    from app.database import SessionLocal
    from app.models.models import DeliveryItem, DeliveryTemplate, PriceItem
    from app.services.delivery_item_pricelist_match import match_pricelist_for_item

    db = SessionLocal()
    try:
        q = (
            db.query(DeliveryItem, DeliveryTemplate)
            .join(DeliveryTemplate, DeliveryTemplate.id == DeliveryItem.delivery_template_id)
            .filter(DeliveryItem.is_active == True,  # noqa: E712
                    DeliveryTemplate.is_active == True,  # noqa: E712
                    DeliveryItem.suggested_price_item_id.is_(None))
        )
        if template_code:
            q = q.filter(DeliveryTemplate.code == template_code)
        rows = q.order_by(DeliveryTemplate.code, DeliveryItem.sort_order).all()
        if not rows:
            print("pricelist: nessuna voce scollegata.")
            return 0

        print(f"pricelist: {len(rows)} voci senza collegamento al listino "
              f"(soglia confidenza {min_confidence})")
        writes = []
        for it, tpl in rows:
            res = match_pricelist_for_item(db, it, tpl.tenant_id, provider=None)
            top = (res.get("matches") or [None])[0]
            if not top:
                print(f"  #{it.id:>3} {tpl.code:<26} {it.name[:40]:<40} → nessun candidato")
                continue
            pi = db.get(PriceItem, top["price_item_id"])
            mark = "*" if top["confidence"] >= min_confidence else " "
            print(f"  #{it.id:>3} {tpl.code:<26} {it.name[:40]:<40} {mark} "
                  f"{top['confidence']:.2f}  {pi.name if pi else '?'}")
            if top["confidence"] >= min_confidence:
                writes.append((it, top["price_item_id"]))

        print(f"  sopra soglia: {len(writes)}/{len(rows)}")
        if not apply or not writes:
            if writes:
                print("  (dry-run: nessuna scrittura)")
            return len(writes)
        for it, pid in writes:
            it.suggested_price_item_id = pid
        db.commit()
        print(f"  collegate {len(writes)} voci.")
        return len(writes)
    finally:
        db.close()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("action", choices=["colorspace", "pricelist", "templates", "all"])
    ap.add_argument("--db", default=str(REAL_DB), help="percorso del database")
    ap.add_argument("--apply", action="store_true", help="scrive (default: dry-run)")
    ap.add_argument("--backup", help="copia di sicurezza, obbligatoria con --apply")
    ap.add_argument("--allow-real-db", action="store_true",
                    help="consente --apply sul DB reale")
    ap.add_argument("--assume", choices=["sdr", "hdr"],
                    help="colorspace: risolve anche le voci ambigue in quella direzione")
    ap.add_argument("--min-confidence", type=float, default=0.5,
                    help="pricelist: soglia per scrivere il collegamento")
    ap.add_argument("--template", help="pricelist: limita a un code di capitolato")
    args = ap.parse_args()

    db_path = Path(args.db)
    actions = ["colorspace", "templates", "pricelist"] if args.action == "all" else [args.action]

    # `pricelist` passa dall'ORM e apre la sua sessione; le altre usano sqlite.
    sqlite_actions = [a for a in actions if a in ("colorspace", "templates")]
    if sqlite_actions:
        con = _connect(db_path, args.apply, Path(args.backup) if args.backup else None,
                       args.allow_real_db)
        try:
            for a in sqlite_actions:
                if a == "colorspace":
                    action_colorspace(con, args.apply, args.assume)
                else:
                    action_templates(con, args.apply)
                print()
        finally:
            con.close()
    if "pricelist" in actions:
        if args.apply and db_path.resolve() == REAL_DB.resolve() and not args.allow_real_db:
            raise PermissionError("DB reale: serve --allow-real-db.")
        action_pricelist(db_path, args.apply, args.min_confidence, args.template)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
