"""
Collega i booking importati da Planning PME alla JobCostLine (lavorazione)
più adatta, usando l'Evt_Label originale come chiave di match contro le
JCL a tempo (unit='hr') del job. Senza questo link, recompute_for_booking
non accumula nulla nel cost report (vedi cost_line_sync.recompute_for_booking:
skip se booking.job_cost_line_id è None).

Match SOLO su attività a monte ore (Color/Conforming/Quality Check): le
attività deliverable (DCP, export, upload...) restano non agganciate, sono
confermate manualmente lato consegne — non hanno un booking-driven accrual.
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import re
from datetime import datetime, date
from collections import defaultdict

EXCEL_PATH = r"C:\Users\frico\Downloads\ExportBase_20260101_20261231.xlsx"

PRO_KEY_TO_CODE = {
    8561: "FUME26", 8574: "FUME26", 7502: "ART25", 7428: "KTCE25",
    8569: "SCZ26Mad_MM", 7533: "PP_IIF25", 8580: "ISIDE26", 8568: "SOPRAV25",
    8548: "OCEAN25", 8564: "DELF26", 8565: "DELF26", 7511: "NUPM25",
    6322: "ALBERI23", 8599: "DOVE26",
}

# Evt_Label (uppercase) -> keyword da cercare nella description della JCL hr
LABEL_KEYWORDS = {
    "COLOR": ["color"],
    "CONFORMING": ["conform"],
    "QC": ["quality check", "qc"],
}


def build_label_by_envelope():
    """Ritorna {(project_code, start_dt, end_dt): Evt_Label} ricostruendo
    lo stesso raggruppamento fatto in import_planning_pme_2026.import_bookings."""
    import openpyxl
    wb = openpyxl.load_workbook(EXCEL_PATH, data_only=True)
    ws = wb["_All"]
    headers = [c.value for c in ws[1]]
    groups = defaultdict(list)
    labels = {}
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
        labels[key] = (d["Evt_Label"] or "").strip().upper()

    by_envelope = {}
    for key, spans in groups.items():
        env_start = min(s for s, e in spans)
        env_end = max(e for s, e in spans)
        code = key[0]
        by_envelope[(code, env_start, env_end)] = labels[key]
    return by_envelope


def pick_jcl(label, jcl_rows):
    """jcl_rows: list of (id, description). Ritorna id migliore o None."""
    keywords = LABEL_KEYWORDS.get(label)
    if not keywords:
        return None
    candidates = []
    for jid, desc in jcl_rows:
        dl = desc.lower()
        if any(kw in dl for kw in keywords):
            candidates.append((len(desc), jid, desc))
    if not candidates:
        return None
    candidates.sort()  # preferisci description più corta/esatta
    return candidates[0][1]


def run():
    from app.database import SessionLocal
    from app.models import Job, Booking, JobCostLine

    label_by_envelope = build_label_by_envelope()
    print(f"{len(label_by_envelope)} eventi ricostruiti dall'export")

    db = SessionLocal()
    try:
        from app.models import Project
        codes = set(PRO_KEY_TO_CODE.values())
        rows = (db.query(Project.code, Job)
                  .join(Job, Job.project_id == Project.id)
                  .filter(Project.code.in_(codes)).all())
        code_to_job = {pcode: job for pcode, job in rows}
        jobs = list(code_to_job.values())

        matched = 0
        unmatched_labels = defaultdict(int)
        total = 0

        for code, job in code_to_job.items():
            jcl_rows = [(jcl.id, jcl.description) for jcl in
                        db.query(JobCostLine).filter(JobCostLine.job_id == job.id, JobCostLine.unit == "hr")]
            bookings = db.query(Booking).filter(Booking.job_id == job.id).all()
            for b in bookings:
                total += 1
                label = label_by_envelope.get((code, b.start_datetime, b.end_datetime))
                if not label:
                    continue
                jid = pick_jcl(label, jcl_rows)
                if jid:
                    b.job_cost_line_id = jid
                    matched += 1
                else:
                    unmatched_labels[label] += 1
        db.commit()
        print(f"{matched}/{total} booking agganciati a una JobCostLine")
        print("Label non agganciate (nessuna JCL a ore corrispondente), conteggio:")
        for lbl, n in sorted(unmatched_labels.items(), key=lambda x: -x[1]):
            print(f"  {lbl or '(vuota)'}: {n}")

        print("\nRicalcolo JCL per tutti i job...")
        from app.services.cost_line_sync import recompute_for_job
        for job in jobs:
            recompute_for_job(db, job.id)
        db.commit()
        print("Fatto.")
    finally:
        db.close()


if __name__ == "__main__":
    run()
