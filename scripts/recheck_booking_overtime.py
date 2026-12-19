"""Riallinea lo stato straordinario dei booking e ricalcola le ore (α.172.378).

Dalla α.172.378 le ore fatturate di una persona seguono il suo orario di
lavoro (pausa pranzo tolta) e le ore fuori orario si fatturano solo con
straordinario approvato. Lo script:
- toglie lo "straordinario in attesa" ai booking che non hanno ore fuori
  orario (prima la pausa pranzo contava come fuori orario);
- mette "in attesa" i booking fuori orario mai segnalati, da far approvare;
- con --apply ricalcola le righe job dei booking svolti.

Uso (dalla cartella del progetto):
    python scripts/recheck_booking_overtime.py           # anteprima, non scrive
    python scripts/recheck_booking_overtime.py --apply   # scrive

Fare prima una copia di mediaflow.db.
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.database import SessionLocal  # noqa: E402
from app.services.overtime_recheck import recheck_overtime  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--apply", action="store_true", help="scrive le modifiche")
    ap.add_argument("--json", action="store_true", help="resoconto completo in JSON")
    args = ap.parse_args()
    db = SessionLocal()
    try:
        rep = recheck_overtime(db, apply=args.apply)
        if args.apply:
            db.commit()
        else:
            db.rollback()
    finally:
        db.close()
    if args.json:
        print(json.dumps(rep, indent=2, ensure_ascii=False, default=str))
        return
    print(f"Booking controllati: {rep['checked']}")
    print(f"In attesa senza ore fuori orario (→ nessuno straordinario): {len(rep['pending_to_none'])}")
    print(f"Fuori orario mai segnalati (→ da approvare): {len(rep['none_to_pending'])}")
    for it in rep["none_to_pending"]:
        flag = " (svolto: ore fuori orario escluse finché non approvato)" if it["done"] else ""
        print(f"  booking #{it['booking_id']} job {it['job_id']} {it['start']} → {it['end']}: "
              f"{it['outside_hours']}h fuori orario{flag}")
    if args.apply:
        print(f"Righe job ricalcolate: {rep['cost_lines_recomputed']}")
    else:
        print("Anteprima: niente è stato scritto. Rilancia con --apply per applicare.")


if __name__ == "__main__":
    main()
