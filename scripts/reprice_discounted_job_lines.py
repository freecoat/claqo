"""Riallinea righe job e consegne al prezzo effettivo del preventivo (α.172.377).

Prima di α.172.377 le righe job copiavano il prezzo di listino: maturato,
lotti e fatture ignoravano mark-up e sconti (riga, categoria, pacchetto).

Uso (dalla cartella del progetto, con il server spento o acceso):
    python scripts/reprice_discounted_job_lines.py           # anteprima, non scrive
    python scripts/reprice_discounted_job_lines.py --apply   # scrive

Fare prima una copia di mediaflow.db. Le righe già fatturate non vengono
toccate: lo script le elenca con la fattura e la stima dell'importo fatturato
in più, da correggere con una nota di credito.
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.database import SessionLocal  # noqa: E402
from app.services.job_repricing import reprice_jobs  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--apply", action="store_true", help="scrive le modifiche")
    ap.add_argument("--json", action="store_true", help="resoconto completo in JSON")
    args = ap.parse_args()
    db = SessionLocal()
    try:
        rep = reprice_jobs(db, apply=args.apply)
        if args.apply:
            db.commit()
        else:
            db.rollback()
    finally:
        db.close()
    if args.json:
        print(json.dumps(rep, indent=2, ensure_ascii=False, default=str))
        return
    mode = "SCRITTO" if args.apply else "ANTEPRIMA (niente scritto, usa --apply)"
    print(f"{mode}")
    print(f"Righe job da riallineare: {len(rep['jcl_repriced'])}")
    for r in rep["jcl_repriced"]:
        print(f"  job {r['job_id']} riga {r['jcl_id']} {r['description'][:40]!r}: "
              f"{r['old_unit_price']:.2f} -> {r['new_unit_price']:.2f}  "
              f"preventivato {r['old_total_quoted']:.2f} -> {r['new_total_quoted']:.2f}")
    print(f"Consegne da riallineare: {len(rep['dlv_repriced'])}")
    for r in rep["dlv_repriced"]:
        print(f"  job {r['job_id']} consegna {r['deliverable_id']} {r['name'][:40]!r}: "
              f"{r['old_unit_price']:.2f} -> {r['new_unit_price']:.2f}")
    if rep["jcl_billed"] or rep["dlv_billed"]:
        print("\nGIA' FATTURATE, non toccate (serve nota di credito):")
        for r in rep["jcl_billed"]:
            print(f"  job {r['job_id']} riga {r['jcl_id']} fattura {r.get('invoice')}: "
                  f"fatturato in piu' circa {r['overbilled_estimate']:.2f} EUR")
        for r in rep["dlv_billed"]:
            print(f"  job {r['job_id']} consegna {r['deliverable_id']} ({r['billing_status']})")


if __name__ == "__main__":
    main()
