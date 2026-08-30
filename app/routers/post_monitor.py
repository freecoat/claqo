"""Router Post Monitor — vista sola lettura stato avanzamento generico progetti
(GLOBAL POST CALENDAR). Vedi app/services/post_monitor.py per la logica."""
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app.database import get_db
from app.services.rbac import requires_permission
from app.services import post_monitor as post_monitor_service

router = APIRouter(prefix="/post-monitor", tags=["post_monitor"])

RequireViewPlanning = Depends(requires_permission("view_planning"))


def _tpl():
    from app.main import templates
    return templates


@router.get("/", response_class=HTMLResponse, dependencies=[RequireViewPlanning])
async def post_monitor_page(request: Request, db: Session = Depends(get_db)):
    """Pagina Post Monitor. Read-only, dati calcolati via /api/grid lato client."""
    return _tpl().TemplateResponse("pages/post_monitor.html", {"request": request})


@router.get("/api/grid", dependencies=[RequireViewPlanning])
async def post_monitor_grid(db: Session = Depends(get_db)):
    """Griglia progetti x fasi. Vedi post_monitor.grid_metrics per il formato."""
    return post_monitor_service.grid_metrics(db)
