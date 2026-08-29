"""
Fix dati: Booking.notes fu popolato con Evt_Remark quando presente, scartando
Evt_Label (l'attività pulita: COLOR/CONFORMING/QC/DCP.../ecc.) — vedi
import_planning_pme_2026.py import_bookings(), notes=(remark or label...).
Risultato: raggruppare per "lavorazione" usando notes esplode in decine di
gruppi quasi-unici (un remark libero per booking) invece delle poche attività
reali (bug segnalato da Matteo sulla vista "Per progetto" raggruppata).

Fix: ri-deriva Evt_Label dall'export per (project_code, start, end envelope)
— stessa tecnica di link_bookings_to_jcl.py — e riscrive notes come
"LABEL\n{remark originale}" (prima riga = label pulita per grouping/display,
il remark resta sotto per chi lo vuole leggere).
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from datetime import datetime
from collections import defaultdict

EXCEL_PATH = r"C:\Users\frico\Downloads\ExportBase_20260101_20261231.xlsx"

PRO_KEY_TO_CODE = {
    8561: "FUME26", 8574: "FUME26", 7502: "ART25", 7428: "KTCE25",
    8569: "SCZ26Mad_MM", 7533: "PP_IIF25", 8580: "ISIDE26", 8568: "SOPRAV25",
    8548: "OCEAN25", 8564: "DELF26", 8565: "DELF26", 7511: "NUPM25",
    6322: "ALBERI23", 8599: "DOVE26",
}


def build_label_and_remark_by_envelope():
    import openpyxl
    wb = openpyxl.load_workbook(EXCEL_PATH, data_only=True)
    ws = wb["_All"]
    headers = [c.value for c in ws[1]]
    groups = defaultdict(list)
    meta = {}
    for row in ws.iter_rows(min_row=2, values_only=True):
        d = dict(zip(headers, row))
        pk = d["Pro_Key"]
        if pk not in PRO_KEY_TO_CODE or d["Res_Type"] not in ("Umane", "Materiale", "Esterno"):
            continue
        code = PRO_KEY_TO_CODE[pk]
        key = (code, d["Evt_Key"])
        sdate, shour = d["Dat_StartDate"], d["Dat_StartHour"]
        edate, ehour = d["Dat_EndDate"], d["Dat_EndHour"]
        start_dt = datetime.combine(sdate.date(), shour) if sdate and shour else sdate
        end_dt = datetime.combine(edate.date(), ehour) if edate and ehour else edate
        if not start_dt or not end_dt:
            continue
        groups[key].append((start_dt, end_dt))
        meta[key] = ((d["Evt_Label"] or "").strip(), (d["Evt_Remark"] or "").strip())

    by_envelope = {}
    for key, spans in groups.items():
        env_start = min(s for s, e in spans)
        env_end = max(e for s, e in spans)
        code = key[0]
        by_envelope[(code, env_start, env_end)] = meta[key]
    return by_envelope


def run():
    from app.database import SessionLocal
    from app.models import Job, Project, Booking

    label_map = build_label_and_remark_by_envelope()
    print(f"{len(label_map)} eventi ricostruiti dall'export")

    db = SessionLocal()
    try:
        rows = (db.query(Project.code, Job)
                  .join(Job, Job.project_id == Project.id)
                  .filter(Project.code.in_(set(PRO_KEY_TO_CODE.values()))).all())
        code_to_job = {pcode: job for pcode, job in rows}

        fixed = 0
        unmatched = 0
        for code, job in code_to_job.items():
            bookings = db.query(Booking).filter(Booking.job_id == job.id).all()
            for b in bookings:
                meta = label_map.get((code, b.start_datetime, b.end_datetime))
                if not meta:
                    unmatched += 1
                    continue
                label, remark = meta
                if not label:
                    continue
                if remark and remark != label:
                    new_notes = f"{label}\n{remark}"
                else:
                    new_notes = label
                if b.notes != new_notes:
                    b.notes = new_notes[:2000]
                    fixed += 1
        db.commit()
        print(f"{fixed} booking corretti, {unmatched} senza match (invariati)")
    finally:
        db.close()


if __name__ == "__main__":
    run()
