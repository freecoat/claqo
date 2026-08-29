"""
Aggiunge le quotazioni extra trovate scansionando tutti i preventivi per
Cod. Prog. duplicati sui progetti già importati (richiesta Matteo dopo il
caso Kettice). Ogni voce = una quotazione + job SEPARATI sullo stesso
progetto (stesso pattern Kettice: _create_job_from_quote canonico, niente
merge di righe). Non tocca i booking esistenti (a differenza di Kettice,
qui il job principale ha già match JCL corretti; questi sono extra puntuali
— consuntivo temp cut, noleggio attrezzatura, camera test, teaser Sky — che
Matteo potrà ri-agganciare a mano se identifica i booking specifici).
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from datetime import date

EXTRA_QUOTES = [
    dict(project_code="ART25", pdf="MC_29_26.pdf", client="Small Forward Productions Srl"),
    dict(project_code="ART25", pdf="MC_37_26.pdf", client="Small Forward Productions Srl"),
    dict(project_code="ART25", pdf="MC_49_25.pdf", client="Small Forward Productions Srl"),
    dict(project_code="FUME26", pdf="MC_39_26.pdf", client="Sky Italia Srl"),
]
QUOTES_DIR = r"C:\Users\frico\Downloads\preventivi video\progetti aperti"


def run():
    import scripts.import_planning_pme_2026 as m
    from app.database import SessionLocal
    from app.models import Project, Quote, QuoteLine, QuoteStatus, PriceLevel
    from app.routers.quotes import _recalc_quote, _create_job_from_quote, _next_quote_number_progressive

    db = SessionLocal()
    try:
        for eq in EXTRA_QUOTES:
            project = db.query(Project).filter(Project.code == eq["project_code"]).first()
            if not project:
                print(f"Progetto {eq['project_code']} non trovato, skip")
                continue
            data = m.parse_quote_pdf(os.path.join(QUOTES_DIR, eq["pdf"]))
            client = m.get_or_create_client(db, eq["client"])

            quote = Quote(
                tenant_id=project.tenant_id,
                number=_next_quote_number_progressive(db, project=project, client=client),
                version=1,
                project_id=project.id,
                client_id=client.id,
                title=project.title,
                status=QuoteStatus.approved,
                issue_date=date.today(),
                package_discount=0.0,
                notes=f"Importata da preventivo {eq['pdf']} (quotazione extra trovata "
                      f"scansionando i Cod. Prog. duplicati — 29 ago 2026).",
            )
            db.add(quote)
            db.flush()

            sec_letters = "ABCDEFGHIJ"
            for si, sec in enumerate(data["sections"]):
                sec_label = sec_letters[si]
                for li, ln in enumerate(sec["lines"], start=1):
                    db.add(QuoteLine(
                        quote_id=quote.id, section=sec_label, position=f"{sec_label}.{li}",
                        description=ln["desc"][:255], quantity=ln["qty"],
                        unit=m.normalize_unit(ln["unit"]), price_level=PriceLevel.list_price,
                        unit_price=ln["unit_price"], total=ln["total"],
                        category_override=sec["name"][:100], sort_order=si * 100 + li,
                    ))
            db.flush()
            _recalc_quote(quote)
            db.flush()

            job = _create_job_from_quote(db, quote)
            db.commit()
            print(f"{eq['project_code']}: {eq['pdf']} -> quote {quote.number} "
                  f"({quote.total_after_discount} EUR, client={client.id}) -> job {job.code}")
    finally:
        db.close()


if __name__ == "__main__":
    run()
