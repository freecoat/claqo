"""
Ticket Matteo (30 ago 2026): nella quotazione ARTF (progetto ART25) "color" e
"assistant colorist" erano state accorpate nel listino generico "Color grading
SDR/HDR", ma sono lavorazioni con costo diverso: Grading Assistant è risorsa
interna, Colorist è freelance esterno a 800€/h. Le JobCostLine erano righe a
testo libero (price_item_id NULL) -> finivano nel bucket "Altro" invece che
Color nella vista per-reparto del SAL.

Questo script:
1. Crea 2 PriceItem distinti in dept "DI / Video" (cat "PICTURE / DI"):
   - "Grading Assistant" (interno, hardcosts=None — costo da Resource)
   - "Colorist" (esterno freelance, hardcosts=800/h — dato fornito da Matteo)
2. Collega le JobCostLine esistenti di ART25 (job J009/J021/J023) che hanno
   description "GRADING ASSISTANT" o "Colorist" ai due PriceItem sopra, così
   il SAL per-reparto le attribuisce a DI/Video invece che "Altro".

Idempotente: se i PriceItem esistono già (per nome+tenant) non li riduplica.
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def run():
    from app.database import SessionLocal
    from app.models import PriceItem, JobCostLine, Job, Project

    db = SessionLocal()
    try:
        tenant_id = 1
        color_dept_id = 1  # DI / Video
        color_category_id = 2  # PICTURE / DI (stesso di "Color grading SDR/HDR")

        def get_or_create(name, hardcosts, keywords):
            item = db.query(PriceItem).filter(
                PriceItem.tenant_id == tenant_id,
                PriceItem.name == name,
            ).first()
            if item:
                print(f"[skip] PriceItem '{name}' già esistente (id={item.id})")
                return item
            item = PriceItem(
                tenant_id=tenant_id,
                category_id=color_category_id,
                department_id=color_dept_id,
                name=name,
                unit_pre="per",
                unit="hr",
                unit_nature="time_based",
                price_list=None,
                price_average=None,
                price_low=None,
                hardcosts=hardcosts,
                keywords=keywords,
                is_active=True,
            )
            db.add(item)
            db.flush()
            print(f"[created] PriceItem '{name}' id={item.id} hardcosts={hardcosts}")
            return item

        grading_assistant = get_or_create(
            "Grading Assistant", None,
            ["grading", "assistant", "colorist assistant", "color"],
        )
        colorist = get_or_create(
            "Colorist", 800.0,
            ["colorist", "color", "grading", "freelance"],
        )

        project = db.query(Project).filter(Project.code == "ART25").first()
        if not project:
            print("[error] progetto ART25 non trovato, esco.")
            return
        job_ids = [j.id for j in db.query(Job).filter(Job.project_id == project.id).all()]

        linked = 0
        jcls = db.query(JobCostLine).filter(JobCostLine.job_id.in_(job_ids)).all()
        for jcl in jcls:
            desc = (jcl.description or "").strip().lower()
            if jcl.price_item_id:
                continue  # già linkata, non tocco
            if desc == "grading assistant":
                jcl.price_item_id = grading_assistant.id
                linked += 1
            elif desc == "colorist":
                jcl.price_item_id = colorist.id
                linked += 1

        db.commit()
        print(f"[done] {linked} JobCostLine collegate ai nuovi PriceItem.")
    finally:
        db.close()


if __name__ == "__main__":
    run()
