"""
Fix Kettice (KTCE25): la quotazione importata (PS_5160_26, solo "Master Dcp
Trl" 1.500 EUR) era il preventivo trailer, non quello di post-produzione
principale. La quota vera con le ore (Conforming/Color/QC/Finishing) è
MC_44_25 (client Frenesy Film Company Srl, non DEMBA GROUP che era solo il
destinatario del trailer). Segnalato da Matteo mentre testava.

Aggiunge le righe di MC_44_25 alla quote esistente (stesso job, nuove
sezioni), aggiorna il cliente progetto/quote a Frenesy, e ricrea le
JobCostLine/JobDeliverable mancanti così i booking Color/Conforming/QC già
importati per Kettice possono finalmente agganciarsi (vedi
link_bookings_to_jcl.py, richiede ri-esecuzione dopo questo fix).
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from datetime import date

QUOTE_PDF = r"C:\Users\frico\Downloads\preventivi video\progetti aperti\MC_44_25.pdf"
NEW_CLIENT_NAME = "Frenesy Film Company Srl"


def run():
    import scripts.import_planning_pme_2026 as m
    from app.database import SessionLocal
    from app.models import (
        Project, Quote, QuoteLine, Job, JobCostLine, JobDeliverable,
        DeliverableUnitNature, DeliverableBillingStatus, PriceLevel,
    )
    from app.routers.quotes import _recalc_quote
    from app.services.cost_line_sync import unit_nature_for

    data = m.parse_quote_pdf(QUOTE_PDF)
    print(f"Parsed MC_44_25: listino {data['sum_totale']} EUR, finale {data['final_price']} EUR")

    db = SessionLocal()
    try:
        project = db.query(Project).filter(Project.code == "KTCE25").first()
        if not project:
            print("Progetto KTCE25 non trovato, abort")
            return
        quote = project.quotes[0] if project.quotes else None
        job = quote.job if quote else None
        if not quote or not job:
            print("Quote/Job KTCE25 non trovati, abort")
            return

        client = m.get_or_create_client(db, NEW_CLIENT_NAME)
        old_client_id = project.client_id
        project.client_id = client.id
        quote.client_id = client.id
        job.client_id = client.id
        print(f"Client aggiornato: {old_client_id} -> {client.id} ({NEW_CLIENT_NAME})")

        existing_sections = {ln.section for ln in quote.lines}
        sec_letters = [c for c in "ABCDEFGHIJ" if c not in existing_sections]
        new_lines_total = 0.0
        TIME_UNITS = ("hr", "day")

        for si, sec in enumerate(data["sections"]):
            sec_label = sec_letters[si]
            for li, ln in enumerate(sec["lines"], start=1):
                unit = m.normalize_unit(ln["unit"])
                qline = QuoteLine(
                    quote_id=quote.id,
                    section=sec_label,
                    position=f"{sec_label}.{li}",
                    description=ln["desc"][:255],
                    quantity=ln["qty"],
                    unit=unit,
                    price_level=PriceLevel.list_price,
                    unit_price=ln["unit_price"],
                    total=ln["total"],
                    category_override=sec["name"][:100],
                    sort_order=1000 + si * 100 + li,
                )
                db.add(qline)
                db.flush()
                new_lines_total += ln["total"]

                unit_l = unit.strip().lower()
                if unit_l in TIME_UNITS:
                    db.add(JobCostLine(
                        job_id=job.id, quote_line_id=qline.id,
                        description=qline.description,
                        quantity_quoted=qline.quantity, unit=qline.unit,
                        unit_price=qline.unit_price,
                        total_quoted=qline.total, total_expected=qline.total,
                    ))
                else:
                    nature_code = unit_nature_for(unit)
                    nature = DeliverableUnitNature(nature_code)
                    qty_total = qline.quantity
                    up = qline.unit_price
                    if nature_code == "deliverable_qty":
                        n_rows = max(1, int(round(qty_total)))
                        per_row_qty = 1.0
                    else:
                        n_rows = 1
                        per_row_qty = qty_total if qty_total > 0 else 1.0
                    for _ in range(n_rows):
                        db.add(JobDeliverable(
                            tenant_id=job.tenant_id, job_id=job.id,
                            quote_line_id=qline.id, name=qline.description,
                            unit=qline.unit, unit_price=up, unit_nature=nature,
                            quantity_planned=per_row_qty, quantity_delivered=0.0,
                            total_quoted=round(per_row_qty * up, 2),
                            total_accrued=0.0, total_cost_accrued=0.0,
                            billing_status=DeliverableBillingStatus.not_billed,
                        ))
        db.flush()
        _recalc_quote(quote)
        job.budget_quoted = quote.total_after_discount
        db.commit()
        print(f"{sum(len(s['lines']) for s in data['sections'])} righe aggiunte "
              f"({new_lines_total} EUR), quote totale ora {quote.total_after_discount} EUR")

        from app.services.cost_line_sync import recompute_for_job
        recompute_for_job(db, job.id)
        db.commit()
        print("JCL ricalcolate.")
    finally:
        db.close()


if __name__ == "__main__":
    run()
