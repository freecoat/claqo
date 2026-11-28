"""Post Monitor v2 — lavagna di post-produzione (F1). v3.5.0-alpha.172.325.

Riproduce la lavagna del Google Sheet di Matteo (spec
docs/superpowers/specs/2026-11-28-post-monitor-v2-design.md):
colonne = progetti, righe = settimane (lunedì), cella = una o più fasi.

- Fasi automatiche: dalle prenotazioni della pianificazione. L'etichetta di
  lavorazione (descrizione della riga di costo, altrimenti prima riga delle
  note) passa per la mappa etichetta→fase: corrispondenza esatta, poi per
  inizio etichetta ("Color correction 4k" → COLOR). Riprese dalle date del
  progetto. In una serie di settimane consecutive: prima START, ultima END.
- Fasi manuali: scritte in cella (anche con codici rapidi: mx, cf?, co/mx).
  La cella manuale vince; testo vuoto = cella svuotata. Le differenze con
  quelle automatiche restano visibili.
- Sintassi cella: fasi separate da "/", suffisso START/END, "?" =
  previsione, "+N" finale ignorato in scrittura (è calcolato: N altre fasi).
"""
from __future__ import annotations

import re
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Optional

from sqlalchemy.orm import Session

# ── Catalogo iniziale (IMPOSTAZIONI del foglio) ──────────────
# name, code, color, gruppo, reparto, fatturazione, peso %, descrizione
SEED_PHASES = [
    ("AGREEMENT", "AG", "#00ff00", 10, "Prod", "30%", 0, "Firma accordo (trigger fattura)"),
    ("SHOOTING", "SH", "#d9d2e9", 1, "Prod", None, 0, "Riprese"),
    ("EDITING", "ED", "#d9ead3", 2, "Prod", None, 0, "Montaggio"),
    ("SOFT CONFORM", "SCF", "#d9d9d9", 3, "V", None, 1, None),
    ("CONFORM", "CF", "#b7b7b7", 3, "V", "40%", 23, "Trigger fattura"),
    ("VFX", "VFX", "#f4cccc", 4, "V", None, 11, None),
    ("SOFT COLOR", "SCO", "#cfe2f3", 5, "V", None, 1, None),
    ("COLOR", "CO", "#cfe2f3", 5, "V", None, 27, None),
    ("PREMIX", "PM", "#ead1dc", 6, "A", None, 0, None),
    ("TEMP MIX", "TM", "#ead1dc", 6, "A", None, 0, None),
    ("DOPPIAGGIO", "DP", "#ead1dc", 6, "A", None, 0, None),
    ("FOLEY", "FO", "#ead1dc", 6, "A", None, 0, None),
    ("MIX", "MX", "#ead1dc", 6, "A", "Fattura audio", 0, "Trigger fattura audio"),
    ("SUBTITLES", "SUB", "#d0e0e3", 7, "V", None, 0, None),
    ("CREDITS", "CR", "#d0e0e3", 7, "V", None, 0, "Titoli"),
    ("PRE-FINISHING", "PF", "#9fc5e8", 8, "V", None, 6, "Festival ed eventi"),
    ("FINISHING", "FI", "#9fc5e8", 8, "V", None, 5, None),
    ("DCP", "DCP", "#00ffff", 9, "V", None, 8, None),
    ("DELIVERIES", "DL", "#00ffff", 9, "V+A", "30%", 19, "Trigger fattura saldo"),
    ("ALTRO", "AL", "#efefef", 11, None, None, 0, "Nota in colonna Note"),
]

# MAPPA PME del foglio (+ voci viste nella pianificazione di Claqo)
_INCLUDED = {
    "COLOR": ["color"], "SOFT COLOR": ["pre-color"],
    "CONFORM": ["conforming"], "SOFT CONFORM": ["test conforming"],
    "VFX": ["estrazione vfx", "insert vfx", "download vfx", "proiezione vfx", "vfx"],
    "DCP": ["dcp", "dcp 2k", "dcp 4k", "dcp qc", "dcp trailer", "dcp vf", "cru dcp", "digidelivery dcp",
            "dkdm", "kdm", "export dcdm"],
    "DELIVERIES": ["export master", "export prores", "export xdcam", "export xavc", "export dnx115", "imf",
                   "blu-ray", "dvd", "delivery", "deliveries", "upload", "link mediashuttle", "invio file",
                   "export textless", "export reference file", "download audio", "mixqt"],
    "FINISHING": ["qc", "controllo", "quality check"],
    "PRE-FINISHING": ["proiezione", "proiezioni", "test proiezione", "ucr"],
}
_EXCLUDED = ["dailies", "data management", "dnx", "dnx gfx", "h264", "h265", "mp4", "provini", "consolidate",
             "conversioni", "pull", "selezione ed export clip", "still", "estrazione still", "test su file",
             "export", "download", "call", "riunione", "formazione"]
SEED_MAP = [(lab, ph, True) for ph, labs in _INCLUDED.items() for lab in labs] + \
           [(lab, "ALTRO", False) for lab in _EXCLUDED]

MAX_SHOWN = 2          # fasi mostrate in cella; le altre diventano "+N"
_PLUS = re.compile(r"\s*\+\s*\d+\s*$")


def monday(d: date) -> date:
    return d - timedelta(days=d.weekday())


# ── Catalogo ─────────────────────────────────────────────────

def ensure_seed(db: Session, tid: int) -> None:
    from app.models import PostPhase, PostPhaseMap
    if not db.query(PostPhase.id).filter(PostPhase.tenant_id == tid).first():
        for i, (name, code, color, grp, dept, billing, weight, desc) in enumerate(SEED_PHASES):
            db.add(PostPhase(tenant_id=tid, name=name, code=code, color=color, color_group=grp, department=dept,
                             billing=billing, weight_pct=weight, description=desc, sort_order=i * 10))
    if not db.query(PostPhaseMap.id).filter(PostPhaseMap.tenant_id == tid).first():
        for lab, ph, inc in SEED_MAP:
            db.add(PostPhaseMap(tenant_id=tid, label=lab, phase_name=ph, include=inc))
    db.flush()


class Catalog:
    """Fasi e mappa del tenant, con le tabelle di lettura delle celle."""

    def __init__(self, db: Session, tid: int):
        from app.models import PostPhase, PostPhaseMap
        ensure_seed(db, tid)
        self.phases = (db.query(PostPhase).filter(PostPhase.tenant_id == tid, PostPhase.is_active == True)  # noqa: E712
                       .order_by(PostPhase.sort_order, PostPhase.name).all())
        self.by_name = {p.name: p for p in self.phases}
        self.order = {p.name: i for i, p in enumerate(self.phases)}
        # codici rapidi: CODE → fase, CODE+S → START, CODE+E → END
        self.codes: dict = {}
        for p in self.phases:
            c = (p.code or "").upper()
            if c:
                self.codes.setdefault(c, (p.name, None))
                self.codes.setdefault(c + "S", (p.name, "START"))
                self.codes.setdefault(c + "E", (p.name, "END"))
        maps = db.query(PostPhaseMap).filter(PostPhaseMap.tenant_id == tid).all()
        self.map_exact = {m.label: m for m in maps}
        self.map_prefix = sorted(maps, key=lambda m: -len(m.label))

    # ── etichetta pianificazione → fase ──
    def map_label(self, label: str):
        """(fase | None, nota) — nota: "excluded" | "unmapped" | None."""
        k = (label or "").strip().lower()
        if not k:
            return None, "unmapped"
        m = self.map_exact.get(k) or next((x for x in self.map_prefix if k.startswith(x.label)), None)
        if not m:
            return None, "unmapped"
        if not m.include or m.phase_name not in self.by_name:
            return None, "excluded"
        return m.phase_name, None

    # ── testo cella → token ──
    def _phase_of(self, word: str) -> Optional[str]:
        w = word.upper()
        if w in self.by_name:
            return w
        return None

    def parse_part(self, part: str) -> dict:
        raw = part.strip()
        forecast = raw.endswith("?")
        core = raw.rstrip("?").strip()
        up = re.sub(r"\s+", " ", core.upper())
        mod = None
        for suf in (" START", " END"):
            if up.endswith(suf):
                mod, up = suf.strip(), up[: -len(suf)]
                break
        if up in self.by_name:
            return {"phase": up, "mod": mod, "forecast": forecast}
        code = up.replace(" ", "")
        if mod is None and code in self.codes:
            ph, m = self.codes[code]
            return {"phase": ph, "mod": m, "forecast": forecast}
        if code in self.codes and self.codes[code][1] is None:
            return {"phase": self.codes[code][0], "mod": mod, "forecast": forecast}
        # testo libero: colorato dalla prima parola se è una fase
        first = core.split(" ")[0] if core else ""
        return {"phase": self._phase_of(first), "mod": None, "forecast": forecast, "free": core}

    def parse(self, text: str) -> list:
        t = _PLUS.sub("", (text or "").strip())
        return [self.parse_part(p) for p in t.split("/") if p.strip()]

    @staticmethod
    def token_text(t: dict) -> str:
        if t.get("free") is not None:
            base = t["free"]
        else:
            base = t["phase"] + (f" {t['mod']}" if t.get("mod") else "")
        return base + (" ?" if t.get("forecast") else "")

    def normalize(self, text: str) -> str:
        return " / ".join(self.token_text(t) for t in self.parse(text))


# ── Fasi automatiche dalla pianificazione ────────────────────

def booking_label(b) -> str:
    cl = getattr(b, "cost_line", None)
    if cl is not None and getattr(cl, "description", None):
        return cl.description.split("\n")[0].strip()
    return ((getattr(b, "notes", None) or "").split("\n")[0]).strip()


def _days(start: datetime, end: datetime, lo: date, hi: date):
    """Giorni toccati dalla prenotazione dentro [lo, hi]."""
    s = start.date()
    e = (end - timedelta(microseconds=1)).date() if end > start else s
    d = max(s, lo)
    while d <= min(e, hi):
        yield d
        d += timedelta(days=1)


def auto_cells(db: Session, tid: int, cat: Catalog, project_ids: list, w_from: date, w_to: date,
               projects: dict, unmapped: Optional[dict] = None) -> dict:
    """{project_id: {week: [ {phase, mod, days} ordinati ]}}"""
    from sqlalchemy.orm import joinedload
    from app.models import Booking, BookingStatus, Job
    hi = w_to + timedelta(days=6)
    days = defaultdict(lambda: defaultdict(lambda: defaultdict(int)))   # pid → phase → week → giorni
    if project_ids:
        q = (db.query(Booking, Job.project_id).join(Job, Job.id == Booking.job_id)
             .options(joinedload(Booking.cost_line))
             .filter(Booking.tenant_id == tid, Job.project_id.in_(project_ids),
                     Booking.status != BookingStatus.cancelled,
                     Booking.start_datetime < datetime.combine(hi + timedelta(days=1), datetime.min.time()),
                     Booking.end_datetime >= datetime.combine(w_from, datetime.min.time())))
        for b, pid in q.all():
            label = booking_label(b)
            ph, why = cat.map_label(label)
            if ph is None:
                if why == "unmapped" and unmapped is not None and label:
                    unmapped[label] = unmapped.get(label, 0) + 1
                continue
            for d in _days(b.start_datetime, b.end_datetime, w_from, hi):
                days[pid][ph][monday(d)] += 1
    if "SHOOTING" in cat.by_name:
        for pid in project_ids:
            p = projects.get(pid)
            s, e = getattr(p, "shoot_start", None), getattr(p, "shoot_end", None)
            if s or e:
                s = (s or e).date() if isinstance(s or e, datetime) else (s or e)
                e = (e or s).date() if isinstance(e or s, datetime) else (e or s)
                d = max(s, w_from)
                while d <= min(e, hi):
                    days[pid]["SHOOTING"][monday(d)] += 1
                    d += timedelta(days=1)
    out: dict = {}
    for pid, by_phase in days.items():
        cells = defaultdict(list)
        for ph, weeks in by_phase.items():
            ws = sorted(weeks)
            for i, w in enumerate(ws):
                prev_ = i > 0 and ws[i - 1] == w - timedelta(days=7)
                next_ = i + 1 < len(ws) and ws[i + 1] == w + timedelta(days=7)
                mod = None if (prev_ and next_) or (not prev_ and not next_) else ("START" if next_ else "END")
                cells[w].append({"phase": ph, "mod": mod, "forecast": False, "days": weeks[w]})
        for w, toks in cells.items():
            toks.sort(key=lambda t: (-t["days"], cat.order.get(t["phase"], 999)))
        out[pid] = cells
    return out


# ── Lavagna ──────────────────────────────────────────────────

def _cell_payload(cat: Catalog, tokens: list, *, source: str, auto: list, note=None) -> dict:
    shown = tokens[:MAX_SHOWN]
    hidden = max(0, len(tokens) - MAX_SHOWN)
    toks = [{"phase": t.get("phase"), "text": cat.token_text(t), "forecast": bool(t.get("forecast")),
             "free": t.get("free") is not None} for t in tokens]
    out = {"source": source, "tokens": toks, "shown": len(shown), "hidden": hidden,
           "text": " / ".join(x["text"] for x in toks[:MAX_SHOWN]) + (f" +{hidden}" if hidden else "")}
    if note:
        out["note"] = note
    if source != "auto":
        auto_set = {(t["phase"], t.get("mod")) for t in auto}
        man_set = {(t.get("phase"), t.get("mod")) for t in tokens if not t.get("forecast")}
        out["auto_text"] = " / ".join(cat.token_text(t) for t in auto)
        out["diff"] = bool(auto) and auto_set != man_set
    return out


def project_info(p, *, show_quotes: bool = False) -> dict:
    """show_quotes: preventivi (con importi) solo a chi ha view_quotes/view_finance; altrimenti None."""
    def iso(v):
        return v.isoformat()[:10] if v else None
    quotes = [q for q in (p.quotes or []) if getattr(q, "deleted_at", None) is None]
    return {
        "id": p.id, "code": p.code, "title": p.title,
        "client_id": p.client_id, "client": p.client.name if p.client else None,
        "status": p.status.value if hasattr(p.status, "value") else p.status,
        "project_type": p.project_type.value if hasattr(p.project_type, "value") else p.project_type,
        "director": p.director, "producer": p.producer, "dop": p.dop,
        "shoot_start": iso(p.shoot_start), "shoot_end": iso(p.shoot_end),
        "post_start": iso(p.post_start), "delivery_deadline": iso(p.delivery_deadline),
        "quotes": ([{"number": q.number, "title": q.title,
                     "status": q.status.value if hasattr(q.status, "value") else q.status,
                     "total": float(q.total_after_discount or 0)} for q in quotes][:12] if show_quotes else None),
        "jobs": [{"code": j.code, "title": j.title, "status": j.status.value if hasattr(j.status, "value") else j.status}
                 for j in (p.jobs or [])][:12],
    }


def board(db: Session, tid: int, w_from: date, w_to: date, *, include_idle: bool = False,
          show_quotes: bool = False) -> dict:
    from sqlalchemy.orm import joinedload
    from app.models import PostBoardCell, Project
    w_from, w_to = monday(w_from), monday(w_to)
    if w_to < w_from:
        w_from, w_to = w_to, w_from
    if (w_to - w_from).days > 7 * 160:
        w_to = w_from + timedelta(days=7 * 160)
    cat = Catalog(db, tid)
    weeks = []
    w = w_from
    while w <= w_to:
        weeks.append(w)
        w += timedelta(days=7)
    projects = (db.query(Project).options(joinedload(Project.client), joinedload(Project.quotes), joinedload(Project.jobs))
                .filter(Project.tenant_id == tid, Project.deleted_at.is_(None)).all())
    pmap = {p.id: p for p in projects}
    unmapped: dict = {}
    auto = auto_cells(db, tid, cat, list(pmap), w_from, w_to, pmap, unmapped)
    manual = defaultdict(dict)
    for c in db.query(PostBoardCell).filter(PostBoardCell.tenant_id == tid, PostBoardCell.week_start >= w_from,
                                            PostBoardCell.week_start <= w_to).all():
        manual[c.project_id][c.week_start] = c
    from app.services.post_sheet import sheets_by_project
    sheets = sheets_by_project(db, tid, list(pmap))
    today_w = monday(date.today())
    cols = []
    for p in sorted(projects, key=lambda x: ((x.code or x.title or "").lower())):
        a, m = auto.get(p.id, {}), manual.get(p.id, {})
        status = p.status.value if hasattr(p.status, "value") else p.status
        if not a and not m and not (include_idle and status == "active"):
            continue
        cells = {}
        for wk in set(a) | set(m):
            if wk in m:
                toks = cat.parse(m[wk].text)
                cells[wk.isoformat()] = _cell_payload(cat, toks, source=m[wk].source, auto=a.get(wk, []),
                                                      note=m[wk].note)
                if wk < today_w and any(t.get("forecast") for t in toks):
                    cells[wk.isoformat()]["stale_forecast"] = True
            else:
                cells[wk.isoformat()] = _cell_payload(cat, a[wk], source="auto", auto=a[wk])
        future = sorted(k for k, v in cells.items() if k >= today_w.isoformat() and v["tokens"])
        info = project_info(p, show_quotes=show_quotes)
        info["sheet"] = sheets.get(p.id, {})
        info["next"] = ({"week": future[0], "text": cells[future[0]]["text"]} if future else None)
        cols.append({**info, "cells": cells})
    return {
        "weeks": [w.isoformat() for w in weeks], "today_week": today_w.isoformat(),
        "phases": [{"name": p.name, "code": p.code, "color": p.color, "department": p.department,
                    "group": p.color_group, "billing": p.billing, "description": p.description} for p in cat.phases],
        "projects": cols,
        "unmapped": sorted(({"label": k, "count": v} for k, v in unmapped.items()), key=lambda x: -x["count"])[:50],
    }


def set_cell(db: Session, tid: int, project_id: int, week: date, text: Optional[str], *, user=None,
             note: Optional[str] = None, source: str = "manual", cat: Optional["Catalog"] = None):
    """text None = torna alle fasi automatiche (cancella la cella manuale)."""
    from app.models import PostBoardCell, Project
    p = db.query(Project).filter(Project.id == project_id, Project.tenant_id == tid,
                                 Project.deleted_at.is_(None)).first()
    if not p:
        raise LookupError("Progetto non trovato")
    week = monday(week)
    c = db.query(PostBoardCell).filter(PostBoardCell.tenant_id == tid, PostBoardCell.project_id == project_id,
                                       PostBoardCell.week_start == week).first()
    if text is None:
        if c:
            db.delete(c)
        db.flush()
        return None
    canon = (cat or Catalog(db, tid)).normalize(text)[:300]
    if not c:
        c = PostBoardCell(tenant_id=tid, project_id=project_id, week_start=week)
        db.add(c)
    c.text, c.source = canon, source
    if note is not None:
        c.note = note.strip()[:2000] or None
    c.updated_by_user_id = getattr(user, "id", None)
    db.flush()
    return c
