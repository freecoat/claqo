"""
Import una-tantum da Planning PME export (ExportBase_20260824_20261231.xlsx)
+ preventivi PDF (docs cartella "preventivi video") per i 10 progetti in
programmazione decisi da Matteo (29 ago 2026).

Fasi (eseguite in ordine, idempotenti dove possibile):
  1. Snapshot DB.
  2. Risorse: persone + materiali (Planning PME + aggiunte manuali Matteo).
  3. Clienti reali (da intestazione preventivo PDF).
  4. Progetti (code = Cod. Prog. da preventivo).
  5. Quote (parsing preventivo PDF) + conversion Quote->Job (flusso canonico
     _create_job_from_quote).
  6. Booking + BookingAssignment da Planning PME (_All) per i progetti.
  7. Purge totale progetti/job obsoleti non richiesti (TST-* + GLO/DNMHMP/CRIMINI&CUCINE).

Uso:
  .venv/Scripts/python.exe scripts/import_planning_pme_2026.py --dry-run
  .venv/Scripts/python.exe scripts/import_planning_pme_2026.py --commit
"""
import sys
import os
import re
import shutil
import argparse
from datetime import datetime, date
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

EXCEL_PATH = r"C:\Users\frico\Downloads\ExportBase_20260101_20261231.xlsx"
QUOTES_DIR = r"C:\Users\frico\Downloads\preventivi video\progetti aperti"

TENANT_ID = 1
DEPARTMENT_ID = 1  # DI / Video

# ── Progetti target (code, title, client_name, quote_pdf, planning_pro_key(s)) ──
PROJECTS = [
    dict(code="FUME26", title="Fuori Menù", client="Wildside srl",
         quote_pdf="MC_07_26-2.pdf", pro_keys=[8561, 8574]),
    dict(code="ART25", title="ARTF (Artificial)", client="Small Forward Productions Srl",
         quote_pdf="MC_30_25.pdf", pro_keys=[7502]),
    dict(code="KTCE25", title="Kettice", client="DEMBA GROUP Srl",
         quote_pdf="PS_5160_26.pdf", pro_keys=[7428]),
    dict(code="SCZ26Mad_MM", title="Scherzetto", client="MAD Entertainment spa",
         quote_pdf="PS_4928_25.pdf", pro_keys=[8569]),
    dict(code="PP_IIF25", title="Praticamente Perfette", client="IIF srl",
         quote_pdf="PS_4833_PS-2.pdf", pro_keys=[7533]),
    dict(code="ISIDE26", title="Iside", client="Bartlebyfilm",
         quote_pdf="MC_25_26.pdf", pro_keys=[8580]),
    dict(code="SOPRAV25", title="Il Sopravvissuto", client="HT film srl",
         quote_pdf="MC_96_25-2.pdf", pro_keys=[8568]),
    dict(code="DELF26", title="Dov'è la Fiesta", client="Elsinore Film Srl",
         quote_pdf="MC_01bis_26.pdf", pro_keys=[8564, 8565]),
    dict(code="NUPM25", title="Noi un po' meglio", client="Lucky Red srl",
         quote_pdf="MC_33_25.pdf", pro_keys=[7511]),
    dict(code="OCEAN25", title="Philly Ward", client="Remoh LLC",
         quote_pdf="MC_74_25-2.pdf", pro_keys=[8548]),
    dict(code="ALBERI23", title="Alberi Erranti e Naufraghi", client="Viacolvento srl",
         quote_pdf="MC_127_23-2.pdf", pro_keys=[6322]),
    dict(code="DOVE26", title="Dove non mi hai portata", client="Fandango SPA",
         quote_pdf="MC_15_26-2.pdf", pro_keys=[8599]),
]

# ── Risorse persone: nome (Planning PME Res_Label) -> funzione ──
PERSON_ROLE = {
    "PAOLO": "Finishing", "STEFANO": "Finishing", "GIULIO": "Finishing",
    "CLAUDIO": "Color", "VALERIO": "Color", "MARCO VALERIO": "Color",
    "MICHELE": "Conforming", "GIORGIA": "Conforming", "DOMENICO": "Conforming",
    "GIACOMO": "Conforming",
    "ANDREA": "Data Management",
    "CHRISTIAN": "Color",
}
PERSON_EMAIL = {
    "MICHELE": "m.deangelis@frame.it",
}
# RED = Res_Type Esterno (freelance) - Color
EXTERNAL_PERSON_ROLE = {
    "RED": "Color",
}

# ── Materiali: nome -> (tipo, ruolo) ──
# Planning PME originali + aggiunte esplicite Matteo (Cannes, Media Ops x2 extra)
MATERIAL_CONFIG = {
    "TRANSKODER 01": ("equipment", "Data Management"),
    "TRANSKODER 02": ("equipment", "Data Management"),
    "TRANSKODER 03": ("equipment", "Data Management"),
    "MEDIA OPS": ("equipment", "Data Management"),
    "CONFORMING 1": ("studio", "Conforming"),
    "CONFORMING 2": ("studio", "Conforming"),
    "CONFORMING 3": ("studio", "Conforming"),
    "SALA COLOR CINEMA 01": ("studio", "Color"),
    "SALA COLOR CINEMA 02": ("studio", "Color"),
    "SALA COLOR TV 9": ("studio", "Color"),
    "SALA COLOR TV 18": ("studio", "Color"),
    "SALA COLOR/QC 16": ("studio", "Color"),
    "SALA PROIEZIONI UCR": ("studio", "Proiezioni"),
    "BASELIGHT": ("equipment", "Color"),
    "BERLINO": ("equipment", "Color"),
    "TORONTO": ("equipment", "Color"),
    "ROMA": ("equipment", "Color"),
    # Aggiunte esplicite Matteo (non presenti nell'export Planning PME)
    "CANNES": ("equipment", "Color"),
    "MEDIA OPS 2": ("equipment", "Data Management"),
    "MEDIA OPS 3": ("equipment", "Data Management"),
}


def snapshot_db(db_path="mediaflow.db"):
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    dst = os.path.join("db_snapshots", f"snapshot-pre-planning-import-{ts}.db")
    shutil.copy2(db_path, dst)
    print(f"[snapshot] {dst}")
    return dst


# ══════════════════════════════════════════════════════════════
# PDF QUOTE PARSER
# ══════════════════════════════════════════════════════════════

def _to_float(tok):
    tok = tok.replace("€", "").replace(".", "").replace(",", ".").strip()
    try:
        return float(tok)
    except ValueError:
        return None


_FOOTER_MARKERS = (
    "P.I.", "CCIAA", "Capitale Sociale", "Trib.", "frame by frame",
    "www.frame.it", "email:", "Via Valadier",
)


def _is_footer(line_str):
    return any(m in line_str for m in _FOOTER_MARKERS)


def parse_quote_pdf(path):
    """Ritorna dict: {sections: [{name, lines: [{desc,unit,qty,unit_price,total}]}],
    final_price: float, sum_totale: float}"""
    import pdfplumber
    sections = []
    final_price = None

    with pdfplumber.open(path) as pdf:
        all_lines_by_page = []
        for page in pdf.pages:
            words = page.extract_words(use_text_flow=False, keep_blank_chars=False)
            rows = defaultdict(list)
            for w in words:
                rows[round(w["top"])].append(w)
            page_lines = []
            for top in sorted(rows):
                ws = sorted(rows[top], key=lambda w: w["x0"])
                page_lines.append(ws)
            all_lines_by_page.append(page_lines)

        cur_section = None
        unit_x = 260.0  # default, aggiornato da ogni header colonna trovato
        in_totali = False

        for page_lines in all_lines_by_page:
            for ws in page_lines:
                texts = [w["text"] for w in ws]
                line_str = " ".join(texts)

                if _is_footer(line_str):
                    continue
                if line_str.strip() in ("Spett.le:", "C.a.:", "Oggetto", "Descrizione",
                                         "Condizioni Generali"):
                    continue

                # Header colonne tabella
                if texts[0].startswith("Attivit"):
                    header_cols = {w["text"]: w["x0"] for w in ws}
                    unit_x = header_cols.get("Unit�", header_cols.get("Unità", unit_x))
                    continue

                # Nuova sezione: riga tipo "Data management" seguita da "001" isolato a destra
                if len(ws) >= 2 and re.fullmatch(r"00\d", texts[-1]) and ws[-1]["x0"] > 480:
                    sec_name = " ".join(texts[:-1])
                    cur_section = {"name": sec_name, "lines": []}
                    sections.append(cur_section)
                    continue

                # Fine sezione
                if texts[0] == "Totale" and len(texts) > 1 and texts[1] == "Sezione":
                    continue

                if texts[0] == "Totali":
                    in_totali = True
                    continue

                if in_totali and line_str.startswith("Prezzo riservato a voi"):
                    nums = [_to_float(t) for t in texts if _to_float(t) is not None]
                    if nums:
                        final_price = nums[-1]
                    continue

                if in_totali:
                    continue

                if cur_section is None:
                    continue

                # Colonne dati SOLO a destra di unit_x: label può contenere
                # cifre (es. "Apple ProRes 444", "UHD HDR PQ", "Xdcam HD SDR 50'")
                # e non vanno mai scambiate per quantità/prezzo.
                clean = [w for w in ws if w["text"] != "€"]
                label_words = [w["text"] for w in clean if w["x0"] < unit_x - 5]
                right_words = [w for w in clean if w["x0"] >= unit_x - 5]

                numeric = []
                unit_words = []
                for w in right_words:
                    v = _to_float(w["text"])
                    if v is not None and re.fullmatch(r"[\d.,]+", w["text"]):
                        numeric.append((w["x0"], v))
                    else:
                        unit_words.append(w["text"])

                if len(numeric) < 2:
                    continue  # non è una riga voce valida

                numeric.sort(key=lambda t: t[0])
                qty = numeric[0][1]
                # Totale = valore nella colonna più a destra disponibile
                # (per righe con sconto ci sono fino a 5 numeri: qty, prezzo,
                # totale, sconto, finale — il "Totale" di listino è il 3°).
                totale_letto = numeric[2][1] if len(numeric) > 2 else None
                prezzo_letto = numeric[1][1] if len(numeric) > 1 else None

                if totale_letto is not None and qty > 0:
                    total = totale_letto
                    unit_price = round(total / qty, 2)
                elif prezzo_letto is not None:
                    unit_price = prezzo_letto
                    total = round(qty * unit_price, 2)
                else:
                    continue

                desc = " ".join(label_words).strip()
                desc = re.sub(r"\s*\d+\s*Hours$", "", desc)
                desc = desc.replace("texUtlneists", "textless").replace("textlUesns", "textless")
                unit = " ".join(unit_words).strip() or "unit"

                cur_section["lines"].append(dict(
                    desc=desc or cur_section["name"],
                    unit=unit,
                    qty=qty,
                    unit_price=unit_price,
                    total=round(total, 2),
                ))

    sum_totale = sum(ln["total"] for sec in sections for ln in sec["lines"])
    return dict(sections=sections, final_price=final_price, sum_totale=sum_totale)


UNIT_MAP = {
    "week": "week", "hours": "hr", "hour": "hr", "unit": "pc",
}


def normalize_unit(u):
    return UNIT_MAP.get(u.strip().lower(), u.strip().lower())


def dry_run_report():
    print("=" * 70)
    for p in PROJECTS:
        path = os.path.join(QUOTES_DIR, p["quote_pdf"])
        data = parse_quote_pdf(path)
        n_lines = sum(len(s["lines"]) for s in data["sections"])
        disc = None
        if data["final_price"] and data["sum_totale"]:
            disc = 1 - (data["final_price"] / data["sum_totale"])
        print(f"\n### {p['code']} — {p['title']} ({p['client']})")
        disc_str = f"{disc*100:.1f}%" if disc is not None else "?"
        print(f"    sezioni: {len(data['sections'])}, righe: {n_lines}, "
              f"totale listino: {data['sum_totale']:.2f} EUR, "
              f"prezzo finale: {data['final_price']}, sconto pacchetto: {disc_str}")
        for s in data["sections"]:
            print(f"      [{s['name']}]")
            for ln in s["lines"]:
                print(f"        {ln['desc'][:45]:45s} {ln['unit']:8s} qty={ln['qty']:<8g} "
                      f"prezzo={ln['unit_price']:<10.2f} tot={ln['total']:<10.2f}")


# ══════════════════════════════════════════════════════════════
# DB WRITE
# ══════════════════════════════════════════════════════════════

def get_or_create_client(db, name):
    from app.models import Client
    c = db.query(Client).filter(
        Client.tenant_id == TENANT_ID, Client.name.ilike(name)
    ).first()
    if c:
        return c
    c = Client(tenant_id=TENANT_ID, name=name)
    db.add(c)
    db.flush()
    print(f"  [client] creato: {name} (id={c.id})")
    return c


def get_or_create_person(db, label, role, *, external=False, email=None):
    from app.models import Resource, ResourceType
    name = label.strip().title()
    r = db.query(Resource).filter(
        Resource.tenant_id == TENANT_ID, Resource.name.ilike(name)
    ).first()
    if r:
        return r
    r = Resource(
        tenant_id=TENANT_ID,
        department_id=DEPARTMENT_ID,
        name=name,
        type=ResourceType.person_freelance if external else ResourceType.person_internal,
        role=role,
        description=email or None,
    )
    db.add(r)
    db.flush()
    print(f"  [resource] persona creata: {name} ({role}) id={r.id}")
    return r


def get_or_create_material(db, label, rtype, role):
    from app.models import Resource, ResourceType
    name = label.strip().title()
    r = db.query(Resource).filter(
        Resource.tenant_id == TENANT_ID, Resource.name.ilike(name)
    ).first()
    if r:
        return r
    r = Resource(
        tenant_id=TENANT_ID,
        department_id=DEPARTMENT_ID,
        name=name,
        type=ResourceType(rtype),
        role=role,
    )
    db.add(r)
    db.flush()
    print(f"  [resource] materiale creato: {name} ({rtype}/{role}) id={r.id}")
    return r


def import_resources(db):
    print("\n--- IMPORT RISORSE ---")
    resource_by_label = {}
    for label, role in PERSON_ROLE.items():
        email = PERSON_EMAIL.get(label)
        r = get_or_create_person(db, label, role, external=False, email=email)
        resource_by_label[label] = r
    for label, role in EXTERNAL_PERSON_ROLE.items():
        r = get_or_create_person(db, label, role, external=True)
        resource_by_label[label] = r
    for label, (rtype, role) in MATERIAL_CONFIG.items():
        r = get_or_create_material(db, label, rtype, role)
        resource_by_label[label] = r
    db.commit()
    return resource_by_label


def create_project_with_quote(db, pdef):
    from app.models import Project, ProjectStatus, Quote, QuoteLine, QuoteStatus, PriceLevel
    from app.routers.quotes import _next_quote_number_progressive, _create_job_from_quote, _recalc_quote

    client = get_or_create_client(db, pdef["client"])

    project = db.query(Project).filter(
        Project.tenant_id == TENANT_ID, Project.code == pdef["code"]
    ).first()
    if not project:
        project = Project(
            tenant_id=TENANT_ID,
            code=pdef["code"],
            title=pdef["title"],
            client_id=client.id,
            status=ProjectStatus.active,
        )
        db.add(project)
        db.flush()
        print(f"  [project] creato: {pdef['code']} — {pdef['title']} (id={project.id})")
    else:
        print(f"  [project] già esistente: {pdef['code']} (id={project.id})")

    if project.quotes:
        print(f"  [quote] già presente per {pdef['code']}, skip")
        return project, project.quotes[0].job

    data = parse_quote_pdf(os.path.join(QUOTES_DIR, pdef["quote_pdf"]))
    sum_totale = data["sum_totale"]
    final_price = data["final_price"] or sum_totale
    package_discount = -(1 - (final_price / sum_totale)) if sum_totale else 0.0

    quote = Quote(
        tenant_id=TENANT_ID,
        number=_next_quote_number_progressive(db, project=project, client=client),
        version=1,
        project_id=project.id,
        client_id=client.id,
        title=pdef["title"],
        status=QuoteStatus.approved,
        issue_date=date.today(),
        package_discount=round(package_discount, 4),
        notes=f"Importata da preventivo {pdef['quote_pdf']} (Planning PME import 29 ago 2026).",
    )
    db.add(quote)
    db.flush()

    sec_letters = "ABCDEFGHIJ"
    for si, sec in enumerate(data["sections"]):
        sec_label = sec_letters[si] if si < len(sec_letters) else f"S{si}"
        for li, ln in enumerate(sec["lines"], start=1):
            db.add(QuoteLine(
                quote_id=quote.id,
                section=sec_label,
                position=f"{sec_label}.{li}",
                description=ln["desc"][:255],
                quantity=ln["qty"],
                unit=normalize_unit(ln["unit"]),
                price_level=PriceLevel.list_price,
                unit_price=ln["unit_price"],
                total=ln["total"],
                category_override=sec["name"][:100],
                sort_order=si * 100 + li,
            ))
    db.flush()
    _recalc_quote(quote)
    db.flush()

    job = _create_job_from_quote(db, quote)
    db.commit()
    print(f"  [quote+job] {quote.number} -> job {job.code} "
          f"(listino {sum_totale:.0f} EUR, finale {final_price:.0f} EUR, "
          f"sconto {package_discount*-100:.1f}%)")
    return project, job


# ── Booking import da Planning PME (_All) ──

CATEGORY_TO_STATE = {
    "OPZIONALE": "tentative",
    "PIANIFICATO": "confirmed",
    "COMPLETATO": "done",
    "NON COMPLETATO": "not_done",
}


def load_all_sheet_rows(pro_keys_wanted):
    import openpyxl
    wb = openpyxl.load_workbook(EXCEL_PATH, data_only=True)
    ws = wb["_All"]
    headers = [c.value for c in ws[1]]
    rows = []
    for row in ws.iter_rows(min_row=2, values_only=True):
        d = dict(zip(headers, row))
        if d["Pro_Key"] in pro_keys_wanted and d["Res_Type"] in ("Umane", "Materiale", "Esterno"):
            rows.append(d)
    return rows


def import_bookings(db, project_jobs, resource_by_label):
    from app.models import Booking, BookingAssignment, BookingKind, BookingState
    from app.services.booking_state import apply_state_to_booking
    from app.services.resource_assignment_sync import ensure_resources_assigned_to_job

    print("\n--- IMPORT BOOKING ---")
    # Rimuove eventuali booking già importati sui job target (re-run idempotente
    # dopo un export corretto/più ampio): evita duplicati.
    job_ids = [j.id for j in project_jobs.values()]
    existing = db.query(Booking).filter(Booking.job_id.in_(job_ids)).all()
    if existing:
        print(f"  rimuovo {len(existing)} booking pre-esistenti sui job target prima del re-import")
        for b in existing:
            db.delete(b)
        db.commit()

    all_pro_keys = set()
    pk_to_code = {}
    for pdef in PROJECTS:
        for pk in pdef["pro_keys"]:
            all_pro_keys.add(pk)
            pk_to_code[pk] = pdef["code"]

    rows = load_all_sheet_rows(all_pro_keys)
    print(f"  {len(rows)} righe evento trovate nell'export per i progetti target")

    # group by (project_code, Evt_Key) -> list of (resource, start, end)
    groups = defaultdict(list)
    evt_meta = {}
    for d in rows:
        code = pk_to_code[d["Pro_Key"]]
        key = (code, d["Evt_Key"])
        res_label = d["Res_Label"].strip().upper() if d["Res_Label"] else None
        resource = resource_by_label.get(res_label)
        if not resource:
            continue
        sdate, shour = d["Dat_StartDate"], d["Dat_StartHour"]
        edate, ehour = d["Dat_EndDate"], d["Dat_EndHour"]
        start_dt = datetime.combine(sdate.date(), shour) if sdate and shour else sdate
        end_dt = datetime.combine(edate.date(), ehour) if edate and ehour else edate
        if not start_dt or not end_dt:
            continue
        groups[key].append((resource.id, start_dt, end_dt))
        evt_meta[key] = (d["Evt_Label"], d["Evt_Category"], d["Evt_Remark"])

    created = 0
    skipped_no_resource = 0
    for (code, evt_key), assignments in groups.items():
        job = project_jobs.get(code)
        if not job:
            continue
        label, category, remark = evt_meta[(code, evt_key)]
        state_str = CATEGORY_TO_STATE.get(category, "tentative")
        env_start = min(a[1] for a in assignments)
        env_end = max(a[2] for a in assignments)
        b = Booking(
            tenant_id=TENANT_ID,
            job_id=job.id,
            start_datetime=env_start,
            end_datetime=env_end,
            kind=BookingKind.project,
            notes=(remark or label or "")[:2000],
        )
        db.add(b)
        db.flush()
        apply_state_to_booking(b, BookingState(state_str))
        res_ids = []
        for res_id, sdt, edt in assignments:
            db.add(BookingAssignment(
                booking_id=b.id, resource_id=res_id,
                start_datetime=sdt, end_datetime=edt,
            ))
            res_ids.append(res_id)
        db.flush()
        try:
            ensure_resources_assigned_to_job(db, job.id, res_ids)
        except Exception as e:
            print(f"    [warn] auto-assignment job {job.id} failed: {e}")
        created += 1
    db.commit()
    print(f"  {created} booking creati.")


def purge_obsolete_projects(db):
    from app.models import Project, User
    from app.services.soft_delete import soft_delete_project, fetch_project_including_trash

    print("\n--- PURGE PROGETTI NON RICHIESTI ---")
    keep_codes = {p["code"] for p in PROJECTS}
    admin = db.query(User).filter(User.id == 1).first()

    all_projects = db.query(Project).filter(Project.tenant_id == TENANT_ID).all()
    to_purge = [p for p in all_projects if p.code not in keep_codes]
    print(f"  {len(to_purge)} progetti da eliminare: {[p.code for p in to_purge]}")

    for p in to_purge:
        p_full = fetch_project_including_trash(db, p.id)
        try:
            result = soft_delete_project(db, p_full, user=admin, force=True)
            db.commit()
            print(f"  [purge] {p.code} -> {result}")
        except Exception as e:
            db.rollback()
            print(f"  [ERRORE purge] {p.code}: {e}")


def run_commit():
    snapshot_db()
    from app.database import SessionLocal
    db = SessionLocal()
    try:
        resource_by_label = import_resources(db)

        print("\n--- IMPORT PROGETTI + QUOTAZIONI + JOB ---")
        project_jobs = {}
        for pdef in PROJECTS:
            _, job = create_project_with_quote(db, pdef)
            project_jobs[pdef["code"]] = job

        import_bookings(db, project_jobs, resource_by_label)

        purge_obsolete_projects(db)
    finally:
        db.close()
    print("\n=== IMPORT COMPLETATO ===")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--commit", action="store_true")
    args = ap.parse_args()
    if args.dry_run:
        dry_run_report()
    elif args.commit:
        run_commit()
