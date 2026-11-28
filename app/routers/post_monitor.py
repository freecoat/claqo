"""Router Post Monitor.

- v1 (α.172.283): /api/grid — progetti × 6 fasi derivate (Griglia, Gantt).
- v2 F1 (α.172.325): lavagna progetti × settimane (app/services/post_board.py):
  /api/board, /api/cell, /api/settings/*. Lettura: view_planning; scrittura
  celle: edit_post_monitor; fasi e mappa: manage_settings_global.
"""
from datetime import date, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app.context import current_tenant_id
from app.database import get_db
from app.services import post_board as pb
from app.services import post_monitor as post_monitor_service
from app.services.rbac import has_permission, requires_permission

router = APIRouter(prefix="/post-monitor", tags=["post_monitor"])

RequireViewPlanning = Depends(requires_permission("view_planning"))
RequireEditBoard = requires_permission("edit_post_monitor")
RequireSettings = requires_permission("manage_settings_global")


def _tpl():
    from app.main import templates
    return templates


def _date(v: Optional[str], default: date) -> date:
    if not v:
        return default
    try:
        return date.fromisoformat(v[:10])
    except ValueError:
        raise HTTPException(400, f"Data non valida: {v}")


@router.get("/", response_class=HTMLResponse, dependencies=[RequireViewPlanning])
async def post_monitor_page(request: Request):
    user = getattr(request.state, "current_user", None)
    return _tpl().TemplateResponse("pages/post_monitor.html", {
        "request": request,
        "pm_can_edit": bool(user and has_permission(user, "edit_post_monitor")),
        "pm_can_settings": bool(user and has_permission(user, "manage_settings_global")),
    })


@router.get("/api/grid", dependencies=[RequireViewPlanning])
async def post_monitor_grid(db: Session = Depends(get_db)):
    """Griglia progetti x fasi (v1). Vedi post_monitor.grid_metrics."""
    return post_monitor_service.grid_metrics(db)


# ── Lavagna (v2) ─────────────────────────────────────────────

@router.get("/api/board", dependencies=[RequireViewPlanning])
async def board(request: Request, start: Optional[str] = None, end: Optional[str] = None, idle: int = 0,
                db: Session = Depends(get_db)):
    today = date.today()
    user = getattr(request.state, "current_user", None)
    # Preventivi e importi solo a chi può vederli: view_planning da solo non basta.
    show_quotes = bool(user and (has_permission(user, "view_quotes") or has_permission(user, "view_finance")))
    out = pb.board(db, current_tenant_id(), _date(start, today - timedelta(weeks=4)),
                   _date(end, today + timedelta(weeks=26)), include_idle=bool(idle), show_quotes=show_quotes)
    db.commit()   # eventuale seed iniziale del catalogo
    return out


@router.put("/api/cell")
async def put_cell(project_id: int = Form(...), week: str = Form(...), text: str = Form(""),
                   note: Optional[str] = Form(None), db: Session = Depends(get_db),
                   user=Depends(RequireEditBoard)):
    try:
        c = pb.set_cell(db, current_tenant_id(), project_id, _date(week, date.today()), text, user=user, note=note)
    except LookupError as e:
        raise HTTPException(404, str(e))
    db.commit()
    return {"ok": True, "text": c.text if c else None}


@router.delete("/api/cell")
async def delete_cell(project_id: int, week: str, db: Session = Depends(get_db), user=Depends(RequireEditBoard)):
    """Torna alle fasi ricavate dalla pianificazione."""
    try:
        pb.set_cell(db, current_tenant_id(), project_id, _date(week, date.today()), None, user=user)
    except LookupError as e:
        raise HTTPException(404, str(e))
    db.commit()
    return {"ok": True}


@router.get("/api/parse", dependencies=[RequireViewPlanning])
async def parse(text: str = "", db: Session = Depends(get_db)):
    """Anteprima di come verrà letta una cella (codici rapidi, previsioni)."""
    cat = pb.Catalog(db, current_tenant_id())
    db.commit()
    return {"text": cat.normalize(text), "tokens": cat.parse(text)}


# ── Impostazioni: fasi e mappa pianificazione → fase ─────────

def _phase_dict(p) -> dict:
    return {"id": p.id, "name": p.name, "code": p.code, "color": p.color, "color_group": p.color_group,
            "department": p.department, "billing": p.billing, "weight_pct": p.weight_pct,
            "description": p.description, "sort_order": p.sort_order, "is_active": p.is_active}


@router.get("/api/settings", dependencies=[RequireViewPlanning])
async def get_settings(db: Session = Depends(get_db)):
    from app.models import PostPhase, PostPhaseMap
    tid = current_tenant_id()
    pb.ensure_seed(db, tid)
    db.commit()
    phases = db.query(PostPhase).filter(PostPhase.tenant_id == tid).order_by(PostPhase.sort_order, PostPhase.name).all()
    maps = db.query(PostPhaseMap).filter(PostPhaseMap.tenant_id == tid).all()
    return {"phases": [_phase_dict(p) for p in phases],
            "map": sorted(({"id": m.id, "label": m.label, "phase": m.phase_name, "include": m.include} for m in maps),
                          key=lambda x: (x["phase"] or "", x["label"]))}


_HEX = __import__("re").compile(r"^#[0-9a-fA-F]{6}$")


@router.put("/api/settings/phases/{phase_id}")
async def put_phase(phase_id: int, code: Optional[str] = Form(None), color: Optional[str] = Form(None),
                    department: Optional[str] = Form(None), billing: Optional[str] = Form(None),
                    weight_pct: Optional[float] = Form(None), description: Optional[str] = Form(None),
                    sort_order: Optional[int] = Form(None), is_active: Optional[bool] = Form(None),
                    db: Session = Depends(get_db), _=Depends(RequireSettings)):
    from app.models import PostPhase
    tid = current_tenant_id()
    p = db.query(PostPhase).filter(PostPhase.id == phase_id, PostPhase.tenant_id == tid).first()
    if not p:
        raise HTTPException(404, "Fase non trovata")
    if code is not None:
        c = code.strip().upper()
        if not c.isalnum() or len(c) > 6:
            raise HTTPException(400, "Codice rapido: lettere e numeri, al massimo 6")
        if db.query(PostPhase.id).filter(PostPhase.tenant_id == tid, PostPhase.code == c, PostPhase.id != p.id).first():
            raise HTTPException(400, f"Codice già usato: {c}")
        p.code = c
    if color is not None:
        if not _HEX.match(color.strip()):
            raise HTTPException(400, "Colore nel formato #rrggbb")
        p.color = color.strip().lower()
    if department is not None:
        if department not in ("", "Prod", "V", "A", "V+A"):
            raise HTTPException(400, "Reparto: Prod, V, A o V+A")
        p.department = department or None
    if billing is not None:
        p.billing = billing.strip()[:40] or None
    if weight_pct is not None:
        if not 0 <= weight_pct <= 100:
            raise HTTPException(400, "Peso fra 0 e 100")
        p.weight_pct = weight_pct
    if description is not None:
        p.description = description.strip()[:200] or None
    if sort_order is not None:
        p.sort_order = sort_order
    if is_active is not None:
        p.is_active = is_active
    db.commit()
    return _phase_dict(p)


@router.post("/api/settings/map")
async def put_map(label: str = Form(...), phase: Optional[str] = Form(None), include: bool = Form(True),
                  db: Session = Depends(get_db), _=Depends(RequireSettings)):
    """Crea o aggiorna la regola per un'etichetta della pianificazione."""
    from app.models import PostPhase, PostPhaseMap
    tid = current_tenant_id()
    lab = " ".join(label.strip().lower().split())[:120]
    if not lab:
        raise HTTPException(400, "Etichetta obbligatoria")
    if phase and not db.query(PostPhase.id).filter(PostPhase.tenant_id == tid, PostPhase.name == phase).first():
        raise HTTPException(400, f"Fase sconosciuta: {phase}")
    m = db.query(PostPhaseMap).filter(PostPhaseMap.tenant_id == tid, PostPhaseMap.label == lab).first()
    if not m:
        m = PostPhaseMap(tenant_id=tid, label=lab)
        db.add(m)
    m.phase_name, m.include = phase or None, bool(include and phase)
    db.commit()
    return {"id": m.id, "label": m.label, "phase": m.phase_name, "include": m.include}


# ── Importazione dal Google Sheet (anteprima → conferma) ─────

async def _read_upload(file) -> bytes:
    from app.services import post_board_import as pbi
    data = await file.read(pbi.MAX_BYTES + 1)
    if not data:
        raise HTTPException(400, "File vuoto")
    return data


def _mapping(mapping_json: Optional[str]) -> dict:
    import json
    if not mapping_json:
        return {}
    try:
        m = json.loads(mapping_json)
        return {str(k): int(v) for k, v in m.items()}
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(400, "Abbinamenti non validi")


@router.post("/api/import/preview")
async def import_preview(file: UploadFile = File(...), mapping_json: Optional[str] = Form(None),
                         db: Session = Depends(get_db), _=Depends(RequireSettings)):
    from app.services import post_board_import as pbi
    try:
        p = pbi.plan(db, current_tenant_id(), await _read_upload(file), _mapping(mapping_json))
    except pbi.ImportError_ as e:
        raise HTTPException(400, str(e))
    db.commit()
    return pbi.public(p)


@router.post("/api/import/apply")
async def import_apply(file: UploadFile = File(...), mapping_json: Optional[str] = Form(None),
                       overwrite: bool = Form(False), db: Session = Depends(get_db), user=Depends(RequireSettings)):
    from app.services import post_board_import as pbi
    try:
        res = pbi.apply(db, current_tenant_id(), await _read_upload(file), _mapping(mapping_json),
                        overwrite=overwrite, user=user)
    except pbi.ImportError_ as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.commit()
    return res


@router.delete("/api/settings/map/{map_id}")
async def delete_map(map_id: int, db: Session = Depends(get_db), _=Depends(RequireSettings)):
    from app.models import PostPhaseMap
    m = db.query(PostPhaseMap).filter(PostPhaseMap.id == map_id, PostPhaseMap.tenant_id == current_tenant_id()).first()
    if not m:
        raise HTTPException(404, "Regola non trovata")
    db.delete(m)
    db.commit()
    return {"ok": True}


# ── Scheda lavorazione (F2, v3.5.0-alpha.172.327) ────────────

def _money_flags(user) -> tuple:
    """(show_money, show_billing): note economiche con view_quotes/view_finance, fatture solo view_finance."""
    fin = bool(user and has_permission(user, "view_finance"))
    return fin or bool(user and has_permission(user, "view_quotes")), fin


@router.get("/api/sheet/{project_id}", dependencies=[RequireViewPlanning])
async def get_sheet(project_id: int, request: Request, db: Session = Depends(get_db)):
    from app.services import post_sheet as ps
    user = getattr(request.state, "current_user", None)
    money, bill = _money_flags(user)
    try:
        out = ps.get_sheet(db, current_tenant_id(), project_id, show_money=money, show_billing=bill)
    except LookupError as e:
        raise HTTPException(404, str(e))
    can_edit = bool(user and has_permission(user, "edit_post_monitor"))
    out["can_edit"] = can_edit
    out["can_edit_project"] = can_edit and has_permission(user, "edit_projects")
    out["can_edit_billing"] = can_edit and bill
    if can_edit:
        out["resources"] = ps.resources_for_picker(db, current_tenant_id())
    db.commit()   # eventuale seed del catalogo
    return out


@router.put("/api/sheet/{project_id}")
async def save_sheet(project_id: int, request: Request, db: Session = Depends(get_db),
                     user=Depends(RequireEditBoard)):
    """Form: solo i campi inviati vengono aggiornati; persone in `people_json`."""
    import json
    from app.services import post_sheet as ps
    form = await request.form()
    allowed = ("work_type", "po_status", "po_number", "agreement_status", "agreement_signed_at", "paws_status",
               "post_plan_status", "post_plan_url", "notes", "economic_notes") + ps.PROJECT_FIELDS
    data = {k: form.get(k) for k in allowed if k in form}
    if "people_json" in form:
        try:
            people = json.loads(form.get("people_json") or "{}")
            ok = isinstance(people, dict) and all(isinstance(v, list) and all(isinstance(x, dict) for x in v)
                                                  for v in people.values())
        except ValueError:
            ok = False
        if not ok:
            raise HTTPException(400, "Persone non valide")
        data["people"] = people
    money, bill = _money_flags(user)
    try:
        ps.save_sheet(db, current_tenant_id(), project_id, data, user=user,
                      can_edit_project=has_permission(user, "edit_projects"), can_edit_money=money)
    except LookupError as e:
        db.rollback()
        raise HTTPException(404, str(e))
    except PermissionError as e:
        db.rollback()
        raise HTTPException(403, str(e))
    except (ValueError, TypeError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.commit()
    return ps.get_sheet(db, current_tenant_id(), project_id, show_money=money, show_billing=bill)


@router.put("/api/sheet/{project_id}/billing")
async def save_billing(project_id: int, phase: str = Form(...), invoiced_on: Optional[str] = Form(None),
                       invoice_id: Optional[int] = Form(None), note: Optional[str] = Form(None),
                       db: Session = Depends(get_db), user=Depends(RequireEditBoard)):
    from app.services import post_sheet as ps
    if not has_permission(user, "view_finance"):
        raise HTTPException(403, "Permesso view_finance mancante")
    tid = current_tenant_id()
    try:
        ps.set_billing(db, tid, project_id, phase,
                       invoiced_on=_date(invoiced_on, date.today()) if invoiced_on else None,
                       invoice_id=invoice_id or None, note=note, user=user)
    except LookupError as e:
        db.rollback()
        raise HTTPException(404, str(e))
    except ValueError as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.commit()
    return ps.billing(db, tid, ps._project(db, tid, project_id))
