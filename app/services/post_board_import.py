"""Importazione della lavagna dal Google Sheet (POST MONITOR) — F1, v3.5.0-alpha.172.325.

Legge il foglio "GLOBAL POST CALENDAR v2" (xlsx scaricato da Google Sheets):
riga "Job ID" = codici lavorazione per colonna (ART25-01, ART25-02, …),
righe con una data in colonna A = settimane, celle = fasi; i commenti delle
celle diventano note. Ogni lavorazione si abbina al progetto Claqo con lo
stesso codice (ART25-01 → ART25); più lavorazioni dello stesso progetto
nella stessa settimana si uniscono in una cella.

Anteprima prima di scrivere: abbinamenti, codici senza progetto (abbinabili a
mano), celle da importare, celle già scritte a mano in Claqo (lasciate come
sono, salvo "sovrascrivi").
"""
from __future__ import annotations

import io
import re
from collections import OrderedDict, defaultdict
from datetime import date, datetime
from typing import Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.services import post_board as pb

MAX_BYTES = 15 * 1024 * 1024
_SUFFIX = re.compile(r"-\d+$")


class ImportError_(Exception):
    pass


def _sheet(wb):
    for ws in wb.worksheets:
        if ws.title.strip().upper().startswith("GLOBAL POST CALENDAR"):
            return ws
    raise ImportError_("Nel file manca il foglio \"GLOBAL POST CALENDAR\"")


def read_sheet(data: bytes) -> dict:
    """{sheet, cells: {(job_id, monday): (testo, nota)}, jobs: [job_id…]}"""
    if len(data) > MAX_BYTES:
        raise ImportError_("File troppo grande (massimo 15 MB)")
    from openpyxl import load_workbook
    try:
        wb = load_workbook(io.BytesIO(data), data_only=True)
    except Exception:
        raise ImportError_("Il file non è un Excel valido (.xlsx)")
    ws = _sheet(wb)
    job_row = None
    for r in range(1, min(ws.max_row, 60) + 1):
        v = ws.cell(r, 1).value
        if isinstance(v, str) and v.strip().lower().startswith("job id"):
            job_row = r
            break
    if not job_row:
        raise ImportError_("Nel foglio manca la riga \"Job ID\"")
    jobs = OrderedDict()
    for c in range(2, ws.max_column + 1):
        v = ws.cell(job_row, c).value
        if isinstance(v, str) and v.strip() and not v.strip().lower().startswith("job id"):
            jobs[c] = v.strip()
    cells = {}
    for r in range(job_row + 1, ws.max_row + 1):
        d = ws.cell(r, 1).value
        if isinstance(d, datetime):
            d = d.date()
        if not isinstance(d, date):
            continue
        wk = pb.monday(d)
        for c, job in jobs.items():
            cell = ws.cell(r, c)
            txt = cell.value
            if txt is None or not str(txt).strip():
                continue
            note = cell.comment.text.strip() if cell.comment and cell.comment.text else None
            cells[(job, wk)] = (str(txt).strip(), note)
    # titoli dal foglio PROGETTI (Job ID in A, Titolo in D): servono ad
    # abbinare i progetti che in Claqo hanno un codice diverso
    titles = {}
    for name in wb.sheetnames:
        if name.strip().upper() == "PROGETTI":
            for row in wb[name].iter_rows(min_row=2, max_col=4, values_only=True):
                if row and row[0] and len(row) > 3 and row[3]:
                    titles.setdefault(project_code(str(row[0])), str(row[3]).strip())
    return {"sheet": ws.title, "jobs": list(jobs.values()), "cells": cells, "titles": titles}


def _norm_title(t: str) -> str:
    import unicodedata
    t = unicodedata.normalize("NFKD", t or "").encode("ascii", "ignore").decode().lower()
    t = re.sub(r"\(.*?\)", " ", t)
    return re.sub(r"[^a-z0-9]+", "", t)


def project_code(job_id: str) -> str:
    return _SUFFIX.sub("", job_id.strip())


def _projects_by_code(db: Session, tid: int) -> dict:
    from app.models import Project
    out = {}
    for p in db.query(Project).filter(Project.tenant_id == tid, Project.deleted_at.is_(None)).all():
        if p.code:
            out.setdefault(p.code.strip().lower(), p)
    return out


def _merge(texts: list) -> str:
    seen, parts = [], []
    for t in texts:
        for part in pb._PLUS.sub("", t).split("/"):
            k = " ".join(part.split()).upper()
            if k and k not in seen:
                seen.append(k)
                parts.append(part.strip())
    return " / ".join(parts)


def plan(db: Session, tid: int, data: bytes, mapping: Optional[dict] = None) -> dict:
    """mapping: {codice: project_id | 0 (ignora)} per i codici scelti a mano."""
    from app.models import PostBoardCell, Project
    sheet = read_sheet(data)
    by_code = _projects_by_code(db, tid)
    by_title = {}
    for p in by_code.values():
        for t in (p.title or "",):
            if _norm_title(t):
                by_title.setdefault(_norm_title(t), p)
    mapping = {str(k).lower(): v for k, v in (mapping or {}).items()}
    codes = OrderedDict()
    for job in sheet["jobs"]:
        codes.setdefault(project_code(job), []).append(job)
    projects = {}
    rows = []
    for code, jobs in codes.items():
        manual = mapping.get(code.lower())
        if manual is not None:
            p = db.query(Project).filter(Project.id == int(manual), Project.tenant_id == tid,
                                         Project.deleted_at.is_(None)).first() if int(manual) else None
            how = "manual" if p else "ignored"
        else:
            p = by_code.get(code.lower())
            how = "code" if p else "none"
            if not p and _norm_title(sheet["titles"].get(code, "")):
                p = by_title.get(_norm_title(sheet["titles"][code]))
                how = "title" if p else "none"
        n = sum(1 for (j, _w) in sheet["cells"] if j in jobs)
        rows.append({"code": code, "title": sheet["titles"].get(code), "jobs": jobs, "cells": n, "match": how,
                     "project_id": p.id if p else None, "project": f"{p.code} · {p.title}" if p else None})
        if p:
            projects[code] = p
    # celle per progetto × settimana
    merged = defaultdict(lambda: {"texts": [], "notes": []})
    for (job, wk), (txt, note) in sheet["cells"].items():
        p = projects.get(project_code(job))
        if not p:
            continue
        m = merged[(p.id, wk)]
        m["texts"].append(txt)
        if note:
            m["notes"].append(f"{job}: {note}")
    existing = set()
    if merged:
        pids = {pid for pid, _ in merged}
        for c in db.query(PostBoardCell).filter(PostBoardCell.tenant_id == tid, PostBoardCell.project_id.in_(pids)).all():
            existing.add((c.project_id, c.week_start))
    weeks = sorted({wk for _, wk in merged})
    return {
        "sheet": sheet["sheet"], "codes": rows,
        "matched": sum(1 for r in rows if r["project_id"]), "unmatched": sum(1 for r in rows if r["match"] == "none"),
        "cells": len(merged), "conflicts": sum(1 for k in merged if k in existing),
        "first_week": weeks[0].isoformat() if weeks else None, "last_week": weeks[-1].isoformat() if weeks else None,
        "all_projects": sorted(({"id": p.id, "label": f"{p.code} · {p.title}"} for p in by_code.values()),
                               key=lambda x: x["label"].lower()),
        "_merged": merged, "_existing": existing,
    }


def apply(db: Session, tid: int, data: bytes, mapping: Optional[dict] = None, *, overwrite: bool = False,
          user=None) -> dict:
    p = plan(db, tid, data, mapping)
    written = skipped = 0
    cat = pb.Catalog(db, tid)
    for (pid, wk), m in p["_merged"].items():
        if (pid, wk) in p["_existing"] and not overwrite:
            skipped += 1
            continue
        pb.set_cell(db, tid, pid, wk, _merge(m["texts"]), user=user,
                    note="\n".join(m["notes"]) if m["notes"] else None, source="import", cat=cat)
        written += 1
    db.flush()
    return {"written": written, "skipped": skipped, "projects": p["matched"], "unmatched": p["unmatched"]}


def public(p: dict) -> dict:
    return {k: v for k, v in p.items() if not k.startswith("_")}
