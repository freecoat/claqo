"""
Correzione dell'errore precedente: MC_44_25 e PS_5160_26 sono DUE quotazioni
separate sullo stesso progetto KTCE25 (Matteo: "vanno gestite come
quotazioni separate dello stesso progetto entrambe approvate"), non righe da
fondere nella stessa quote. Questo script:

1. Revert del merge sbagliato (fix_kettice_quote.py): rimuove le 20 righe
   MC_44_25 dalla quote esistente (trailer, client DEMBA GROUP), ripristina
   client_id progetto/quote/job al valore corretto per la quote trailer.
2. Crea una SECONDA Quote (MC_44_25, client Frenesy Film Company Srl,
   status=approved) con le sue righe, converte a Job via il flusso canonico
   _create_job_from_quote (stesso path usato per gli altri 10 progetti,
   niente logica custom → niente bug di cache stantia).
3. Progetto: client_id primario = Frenesy (cliente principale reale),
   trailer job/quote restano client DEMBA GROUP (relazione reale: sales
   agent committente solo del trailer).
4. Riassegna a Job2 (post-produzione) i booking Color/Conforming/QC/Finishing
   già importati su Job1 (trailer) — erano finiti lì perché al momento
   dell'import esisteva un solo job per il progetto.
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from datetime import date

QUOTE_PDF = r"C:\Users\frico\Downloads\preventivi video\progetti aperti\MC_44_25.pdf"
TRAILER_CLIENT_ID = 7   # DEMBA GROUP Srl
MAIN_CLIENT_NAME = "Frenesy Film Company Srl"


def run():
    import scripts.import_planning_pme_2026 as m
    from app.database import SessionLocal
    from app.models import (
        Project, Quote, QuoteLine, Job, JobCostLine, JobDeliverable,
        QuoteStatus, PriceLevel, Booking,
    )
    from app.routers.quotes import _recalc_quote, _create_job_from_quote, _next_quote_number_progressive

    db = SessionLocal()
    try:
        project = db.query(Project).filter(Project.code == "KTCE25").first()
        trailer_quote = db.query(Quote).filter(Quote.project_id == project.id, Quote.id == 24).first()
        trailer_job = trailer_quote.job

        # ── 1. Revert merge ──
        bad_lines = db.query(QuoteLine).filter(
            QuoteLine.quote_id == trailer_quote.id, QuoteLine.section != "A"
        ).all()
        bad_line_ids = [l.id for l in bad_lines]
        print(f"Rimuovo {len(bad_line_ids)} righe merge-sbagliate dalla quote trailer")
        if bad_line_ids:
            db.query(JobCostLine).filter(JobCostLine.quote_line_id.in_(bad_line_ids)).delete(synchronize_session=False)
            db.query(JobDeliverable).filter(JobDeliverable.quote_line_id.in_(bad_line_ids)).delete(synchronize_session=False)
            db.query(QuoteLine).filter(QuoteLine.id.in_(bad_line_ids)).delete(synchronize_session=False)
        db.flush()
        db.expire(trailer_quote, ["lines"])
        _recalc_quote(trailer_quote)
        trailer_quote.client_id = TRAILER_CLIENT_ID
        trailer_job.client_id = TRAILER_CLIENT_ID
        trailer_job.budget_quoted = trailer_quote.total_after_discount
        db.flush()
        print(f"Quote trailer ripristinata: {trailer_quote.total_after_discount} EUR, client={TRAILER_CLIENT_ID}")

        # ── 2. Nuova quote MC_44_25 ──
        main_client = m.get_or_create_client(db, MAIN_CLIENT_NAME)
        project.client_id = main_client.id  # cliente primario del progetto

        data = m.parse_quote_pdf(QUOTE_PDF)
        new_quote = Quote(
            tenant_id=project.tenant_id,
            number=_next_quote_number_progressive(db, project=project, client=main_client),
            version=1,
            project_id=project.id,
            client_id=main_client.id,
            title=project.title,
            status=QuoteStatus.approved,
            issue_date=date.today(),
            package_discount=0.0,
            notes=f"Importata da preventivo MC_44_25.pdf (post-produzione principale Kettice, "
                  f"cliente reale Frenesy — correzione 29 ago 2026).",
        )
        db.add(new_quote)
        db.flush()

        sec_letters = "ABCDEFGHIJ"
        for si, sec in enumerate(data["sections"]):
            sec_label = sec_letters[si]
            for li, ln in enumerate(sec["lines"], start=1):
                db.add(QuoteLine(
                    quote_id=new_quote.id, section=sec_label, position=f"{sec_label}.{li}",
                    description=ln["desc"][:255], quantity=ln["qty"],
                    unit=m.normalize_unit(ln["unit"]), price_level=PriceLevel.list_price,
                    unit_price=ln["unit_price"], total=ln["total"],
                    category_override=sec["name"][:100], sort_order=si * 100 + li,
                ))
        db.flush()
        _recalc_quote(new_quote)
        db.flush()

        new_job = _create_job_from_quote(db, new_quote)
        db.commit()
        print(f"Nuova quote {new_quote.number} -> job {new_job.code} "
              f"({new_quote.total_after_discount} EUR, client={main_client.id})")

        # ── 3. Riassegna booking Color/Conforming/QC/Finishing/LOOK DEV al job giusto ──
        moved = (db.query(Booking)
                   .filter(Booking.job_id == trailer_job.id)
                   .update({Booking.job_id: new_job.id, Booking.job_cost_line_id: None},
                           synchronize_session=False))
        db.commit()
        print(f"{moved} booking spostati da {trailer_job.code} a {new_job.code}")
    finally:
        db.close()


if __name__ == "__main__":
    run()
