"""Permessi delle capability AI — v3.5.0-alpha.172.329 (programma AI, fase 0).

Prima l'assistente non guardava i permessi di chi lo usava: un utente che
poteva aprire il copilot leggeva le cifre di finanza (`query_project_finance`)
e poteva applicare qualunque azione proposta (cancellare prenotazioni,
registrare fatture passive, cambiare impostazioni).

Ora ogni capability dichiara i permessi richiesti, gli stessi delle pagine
equivalenti. Si controlla in tre punti:
1. strumenti offerti al modello (`filter_tools`): il modello non vede ciò che
   l'utente non può fare;
2. esecuzione delle letture nel loop (`ai_loop._exec_readonly`);
3. proposta e applicazione delle modifiche (`ai_loop` / router `/ai`).

Capability non in elenco = negata (fail closed). Un test verifica che ogni
capability registrata abbia una voce qui.
"""
from __future__ import annotations

from typing import Iterable, Optional

_PLANNING_EDIT = ("view_planning", "edit_planning_all")
_FIN_READ = ("view_finance",)
_FIN_WRITE = ("view_finance", "edit_invoices")

# capability → permessi tutti richiesti ( () = basta poter usare il copilot )
CAPABILITY_PERMISSIONS: dict[str, tuple[str, ...]] = {
    # anagrafica
    "propose_client": ("edit_clients",),
    "update_client": ("edit_clients",),
    "propose_client_work": ("edit_clients",),
    "propose_project": ("create_projects",),
    "propose_project_metadata": ("edit_projects",),
    "propose_contact": ("edit_clients",),
    # trattative / calendario
    "propose_acquisition": ("manage_acquisitions",),
    "propose_activity": ("manage_acquisitions",),
    "propose_acquisition_stage": ("manage_acquisitions",),
    "propose_calendar_event": ("manage_calendar",),
    # listino e preventivi
    "propose_price_item": ("edit_pricelist",),
    "propose_quote": ("view_quotes", "edit_quotes"),
    "update_quote": ("view_quotes", "edit_quotes"),
    "propose_quote_line": ("view_quotes", "edit_quotes"),
    "propose_new_item_and_line": ("view_quotes", "edit_quotes", "edit_pricelist"),
    "propose_quote_from_template": ("view_quotes", "edit_quotes"),
    "read_quote_lines": ("view_quotes",),
    "propose_promote_phantom": ("view_quotes", "edit_quotes"),
    "propose_merge_phantom": ("view_quotes", "edit_quotes"),
    # consegne / QC / KDM
    "read_job_deliverables": ("view_deliverables",),
    "propose_deliverable_specs": ("edit_deliverables",),
    "propose_qc_report_summary": ("edit_deliverables",),
    "propose_rename_deliverables": ("edit_deliverables",),
    "propose_cinema_server": ("manage_kdm",),
    "propose_kdm_request": ("manage_kdm",),
    # risorse e pianificazione
    "propose_resource": ("edit_resources",),
    "analyze_conflicts": ("view_planning",),
    "find_free_slots": ("view_planning",),
    "compute_recurring_date_range": ("view_planning",),
    "check_recurring_booking_collisions": ("view_planning",),
    "propose_booking": _PLANNING_EDIT,
    "propose_move_booking": _PLANNING_EDIT,
    "propose_resize_booking": _PLANNING_EDIT,
    "propose_split_booking": _PLANNING_EDIT,
    "propose_delete_booking": _PLANNING_EDIT,
    "propose_recurring_bookings": _PLANNING_EDIT,
    "propose_bulk_move": _PLANNING_EDIT,
    "propose_bulk_booking_status_change": _PLANNING_EDIT,
    "propose_bulk_split_booking": _PLANNING_EDIT,
    "propose_bulk_delete_booking": _PLANNING_EDIT,
    # finanza
    "query_project_finance": _FIN_READ,
    "query_suppliers": _FIN_READ,
    "query_supplier_invoices": _FIN_READ,
    "propose_supplier": _FIN_WRITE,
    "propose_supplier_invoice": _FIN_WRITE,
    "propose_send_invoice_email": _FIN_WRITE,
    "propose_transmit_to_billing": ("view_finance", "edit_cost_lines"),
    # archivio fisico e file
    "query_physical_assets": ("manage_assets",),
    "query_asset_contents": ("manage_assets",),
    "propose_asset_movement": ("manage_assets",),
    "query_physical_asset_detail": ("manage_assets",),
    "query_physical_locations": ("manage_assets",),
    "propose_physical_asset": ("manage_assets",),
    "propose_asset_location_move": ("manage_assets",),
    "read_google_sheet": ("view_planning",),
    "check_post_plan": ("view_planning",),
    "propose_post_plan": _PLANNING_EDIT,
    "morning_brief": (),          # sezioni filtrate per permesso dentro lo strumento
    "query_filesystem": ("manage_assets",),
    # impostazioni
    "list_settings_schemas": ("view_settings_global",),
    "read_setting": ("view_settings_global",),
    "update_setting": ("manage_settings_global",),
    "propose_ccnl_params": ("manage_settings_global",),
    "propose_holiday_set": ("manage_settings_global",),
    # ricerca dati a richiesta (α.172.333, app/services/ai_lookup.py)
    "search_pricelist": ("view_pricelist",),
    "search_clients": ("view_clients",),
    "search_projects": ("view_projects",),
    "search_quotes": ("view_quotes",),
    "list_resources": ("view_resources",),
    "list_jobs": ("view_projects",),
    "planning_overview": ("view_planning",),
    "search_acquisitions": ("view_acquisitions",),
    # letture fase 3 (α.172.340, app/services/ai_insights.py)
    "project_economics": _FIN_READ,
    "revenue_report": _FIN_READ,
    "cost_report_review": _FIN_READ,  # α.172.344
    "query_milestones": ("view_projects",),          # α.172.345
    "propose_milestone": ("view_projects", "edit_projects"),
    # α.172.346 — la posta è quella dell'utente collegato (token suo): nessun permesso extra
    "search_mail": (),
    "read_mail_thread": (),
    "match_quote_needs": ("view_pricelist",),
    "check_booking_requests": ("view_planning",),   # α.172.347
    "propose_booking_requests": _PLANNING_EDIT,
    "leave_requests": ("approve_unavailability",),
    "kdm_requests": ("manage_kdm",),
    "check_kdm_requests": ("manage_kdm",),          # α.172.348
    "propose_kdm_requests": ("manage_kdm",),
    # ricerca web: nessun dato aziendale
    "web_search": (),
}


def required(name: str) -> Optional[tuple[str, ...]]:
    """Permessi richiesti, None se la capability non è censita."""
    return CAPABILITY_PERMISSIONS.get(name)


def allowed(user, name: str) -> bool:
    from app.services.rbac import has_permission
    need = required(name)
    if need is None or user is None:
        return False
    return all(has_permission(user, p) for p in need)


def missing(user, name: str) -> list[str]:
    from app.services.rbac import has_permission
    need = required(name)
    if need is None:
        return ["capability non censita"]
    if user is None:
        return list(need) or ["utente"]
    return [p for p in need if not has_permission(user, p)]


def denied_message(user, name: str) -> str:
    miss = ", ".join(missing(user, name))
    return f"Permesso negato per '{name}' (manca: {miss})."


def filter_tools(user, tools: Iterable[dict]) -> list[dict]:
    """Solo gli strumenti che l'utente può usare (formato Anthropic o OpenAI)."""
    out = []
    for t in tools:
        name = t.get("name") or (t.get("function") or {}).get("name")
        if name and allowed(user, name):
            out.append(t)
    return out
