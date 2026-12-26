"""Mappa di navigazione di Claqo (α.172.396): unica fonte di verità.

Il menu laterale mostra le AREE (un livello, un clic). Le pagine di un'area
sono SCHEDE sotto il titolo; le Impostazioni hanno invece un indice a lato. La stessa mappa alimenta la ricerca rapida
(Ctrl+K), quindi una pagina nuova si aggiunge solo qui.

Ogni pagina dichiara `{% set active_page = "<id>" %}`: da lì si ricavano area
e scheda attive. Una scheda si vede solo se l'utente può aprire la pagina;
un'area senza schede visibili sparisce.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional

from app.services import rbac


def _perm(code: str) -> Callable:
    return lambda u: rbac.has_permission(u, code)


def _everyone(_u) -> bool:
    return True


@dataclass(frozen=True)
class Page:
    id: str
    href: str
    key: str            # chiave i18n
    label: str          # testo italiano (sorgente)
    icon: str = "file"
    can: Callable = _everyone
    words: str = ""     # sinonimi per la ricerca rapida
    staff_key: str = ""     # etichetta diversa per gli operatori
    staff_label: str = ""
    group: str = ""         # solo Impostazioni: gruppo nell'indice
    more: bool = False      # uso raro o tecnico: sotto "Altro" (Ctrl+K la trova comunque)


@dataclass(frozen=True)
class Area:
    id: str
    key: str
    label: str
    icon: str
    pages: tuple
    group: str = ""         # categoria del menu: etichetta, linea e colore (ui.css [data-cat])
    footer: bool = False    # in fondo al menu


_finance = rbac.can_view_finance


def _company(u) -> bool:
    return rbac.is_elevated(u) or rbac.is_admin(u)


# Categorie del menu, nell'ordine in cui appaiono. "" = in cima, senza etichetta.
NAV_GROUPS: tuple = (
    ("", "", ""),
    ("work", "nav.group.work", "Lavoro"),
    ("business", "nav.group.business", "Amministrazione"),
    ("library", "nav.group.library", "Materiali"),
)
SETTINGS_GROUPS: tuple = (
    ("me", "set.group.me", "Per me"),
    ("company", "set.group.company", "Per l'azienda"),
    ("docs", "set.group.docs", "Documenti"),
    ("access", "set.group.access", "Persone e accessi"),
    ("system", "set.group.system", "Sistema"),
)

AREAS: tuple[Area, ...] = (
    Area("home", "nav.dashboard", "Dashboard", "layout-dashboard", (
        Page("dashboard", "/dashboard", "nav.dashboard", "Dashboard", "layout-dashboard", words="home inizio oggi"),
    )),
    Area("projects", "nav.projects", "Progetti", "clapperboard", (
        Page("projects", "/projects", "nav.projects", "Progetti", "clapperboard", words="film serie titoli"),
    ), group="work"),
    Area("planning", "nav.area.planning", "Planning", "calendar-range", (
        Page("planning", "/planning", "nav.planning", "Pianificazione", "calendar-range",
             words="booking prenotazioni job timeline sale"),
        Page("post_monitor", "/post-monitor", "nav.post_monitor", "Post Monitor", "layout-grid",
             _perm("view_planning"), "avanzamento lavagna gantt"),
    ), group="work"),
    Area("sales", "nav.area.sales", "Commerciale", "handshake", (
        Page("quotes", "/quotes", "nav.quotes", "Quotazioni", "file-spreadsheet", _finance, "preventivi offerte"),
        Page("acquisitions", "/acquisitions", "nav.acquisitions", "Trattative", "target",
             _perm("view_acquisitions"), "acquisizioni pipeline lead"),
        Page("clients", "/clients", "nav.clients", "Clienti", "building-2", _finance, "anagrafica produzioni"),
        Page("pricelist", "/pricelist", "nav.pricelist", "Listino prezzi", "list-ordered",
             lambda u: _finance(u) and rbac.can_edit_pricelist(u), "tariffe voci"),
    ), group="business"),
    Area("finance", "nav.section.finance", "Finanza", "wallet", (
        Page("finance", "/finance", "nav.finance", "Fatturazione", "receipt-text", _finance, "fatture lotti acconti"),
        Page("cost_report", "/cost-report", "nav.cost_report", "Cost report", "chart-column", _finance,
             "margine maturato consuntivo"),
        Page("sal", "/finance/sal", "nav.sal", "Avanzamento (SAL)", "trending-up", _finance, "stato lavori"),
        Page("suppliers", "/suppliers", "nav.suppliers", "Fornitori", "truck", _finance, "fatture passive", more=True),
        Page("overhead", "/overhead/", "nav.overhead", "Spese aziendali", "piggy-bank", _finance, "costi fissi pozzo", more=True),
        Page("cashflow", "/finance/cashflow", "nav.cashflow", "Cassa e previsioni", "chart-line", _finance,
             "cashflow forecast incassi"),
        Page("finance_reports", "/finance/reports", "nav.finance_reports", "Report annuali", "file-chart-column",
             _finance, "yoy export confronto", more=True),
    ), group="business"),
    Area("people", "nav.area.people", "Persone", "users", (
        Page("hr", "/hr", "nav.hours", "Ore lavoro", "clock", words="timbrature ferie straordinari hr",
             staff_key="nav.my_hours", staff_label="Le mie ore"),
        Page("expenses", "/expenses", "nav.expenses", "Note spese", "receipt",
             words="rimborso scontrino trasferta chilometri giustificativo"),
        Page("team", "/team", "nav.team", "Team", "users", rbac.can_assign_resources, "reparto"),
        Page("resources", "/resources", "nav.resources", "Risorse", "contact-round", rbac.can_assign_resources,
             "sale macchine freelance", more=True),
        Page("holidays", "/hr/holidays", "nav.holidays", "Festività", "calendar-off", rbac.can_assign_resources,
             "calendario chiusure", more=True),
    ), group="business"),
    Area("deliveries", "nav.section.media", "Consegne", "package-check", (
        Page("delivery_templates", "/delivery-templates", "nav.delivery_templates", "Capitolati", "file-output",
             words="specifiche delivery netflix"),
        Page("kdm", "/kdm", "nav.kdm", "KDM/DKDM", "key-round", _perm("manage_kdm"), "chiavi dcp"),
    ), group="work"),
    Area("media", "media.title", "Media", "film", (
        Page("media", "/media", "nav.media_files", "File", "film", words="asset libreria dam digitali"),
        Page("storage", "/storage", "nav.storage", "Storage", "database", words="volumi agent ticket transfer", more=True),
        Page("watchfolders", "/storage/watch", "wf.nav", "Cartelle osservate", "folder-sync",
             _perm("edit_planning_all"), "watchfolder", more=True),
        Page("fs_scan", "/dam/fs-scan", "nav.fs_scan", "Scansione cartelle", "folder-search",
             words="filesystem import", more=True),
    ), group="library"),
    Area("archive", "nav.section.archive", "Archivio", "archive", (
        Page("archive_home", "/physical-assets/home", "arc.nav.home", "Panoramica", "house", words="home archivio"),
        Page("physical_assets", "/physical-assets/", "arc.nav.items", "Supporti", "hard-drive", words="lto raid hdd dischi"),
        Page("assets_inout", "/physical-assets/inout", "arc.nav.moves", "Movimenti", "arrow-left-right",
             words="ingresso uscita spedizioni"),
        Page("delivery_notes", "/physical-assets/delivery-notes/", "arc.nav.notes", "Bolle", "file-text", words="ddt firma"),
        Page("archive_locations", "/physical-assets/board", "arc.nav.locations", "Posizioni", "map-pin",
             words="location scaffali", more=True),
        Page("archive_copies", "/physical-assets/copies/", "arc.nav.copies", "Copie", "copy", words="backup lto", more=True),
        Page("archive_labels", "/physical-assets/labels", "arc.nav.labels", "Etichette QR", "qr-code", more=True),
    ), group="library"),
    Area("inbox", "nav.area.inbox", "Posta e agenda", "mail", (
        Page("mail", "/mail", "nav.mail", "Email", "mail", words="posta gmail"),
        Page("calendar", "/calendar", "nav.calendar", "Calendario", "calendar", _perm("view_calendar"),
             "appuntamenti eventi google"),
        Page("contacts", "/contacts", "nav.contacts", "Rubrica", "contact", _perm("view_clients"), "contatti telefono"),
    )),
    Area("settings", "nav.settings", "Impostazioni", "settings", (
        # href con # = pannello della pagina /settings; gli altri sono pagine a sé
        Page("set_aspect", "/settings#aspect", "set.tab.aspect", "Aspetto", "palette",
             words="tema colori caratteri dimensioni testo grande menu", group="me"),
        Page("set_account", "/settings#account", "set.tab.account", "Account", "user",
             words="password firma google gmail profilo", group="me"),
        Page("set_mfa", "/settings#mfa", "set.tab.mfa", "Verifica in due passaggi", "shield-check",
             words="2fa mfa totp codice", group="me"),
        Page("set_ai", "/settings#ai", "set.tab.ai", "Assistente AI", "bot", rbac.is_admin,
             "chiave api modello claude openai gemini costi", group="me"),
        Page("set_claude", "/settings#claude", "mcp.tab", "Connettore Claude", "plug", words="mcp", group="me"),
        Page("set_company", "/settings#company", "set.tab.company", "Azienda", "building-2", _company,
             "logo ragione sociale partita iva indirizzo", group="company"),
        Page("set_hours", "/settings#hours", "set.tab.hours", "Orari lavorativi", "clock", _company,
             "ferie festività permessi straordinari pausa pranzo ccnl turni", group="company"),
        Page("departments", "/departments", "nav.departments", "Reparti", "layers",
             lambda u: rbac.is_elevated(u) and rbac.can_edit_settings(u), group="company"),
        Page("set_processes", "/settings#processes", "proc.tab", "Processi", "workflow",
             lambda u: _company(u) and rbac.has_any(u, "manage_roles", "view_settings_global"),
             "approvazioni responsabili avvisi", group="company"),
        Page("set_numbering", "/settings#numbering", "set.tab.numbering", "Numerazione documenti", "hash",
             rbac.is_admin, "fatture preventivi numeri formato", group="docs"),
        Page("set_naming", "/settings#naming", "set.tab.naming", "Nomi dei file", "file-type",
             rbac.is_admin, "naming convenzioni", group="docs"),
        Page("set_techsheet", "/settings#techsheet", "set.tab.techsheet", "Scheda tecnica", "list", _company,
             "campi progetto", group="docs"),
        Page("admin_users", "/admin/users", "nav.users", "Utenti", "users", rbac.can_manage_users,
             "account inviti", group="access"),
        Page("admin_roles", "/admin/roles", "nav.roles", "Ruoli e permessi", "user-cog", rbac.can_manage_roles,
             group="access"),
        Page("admin_security", "/admin/security/", "nav.security", "Sicurezza", "lock", _perm("manage_users"),
             "password accessi", group="access"),
        Page("set_lockdown", "/settings#security", "set.tab.lockdown", "Blocco contenuti (TPN)", "shield-alert",
             rbac.is_admin, "lockdown", group="access"),
        Page("admin_audit_log", "/admin/audit-log", "nav.audit_log", "Registro accessi", "scroll-text",
             _perm("manage_users"), "audit tpn log", group="access"),
        Page("set_storage", "/settings#storage", "nav.storage", "Storage", "hard-drive", rbac.is_admin,
             "percorsi s3 cloud dischi", group="system"),
        Page("set_data", "/settings#data", "set.tab.data", "Dati", "database", rbac.is_admin,
             "backup importa esporta ripristina", group="system"),
        Page("admin_api_keys", "/admin/api-keys", "nav.api_keys", "Chiavi API", "key", _perm("manage_api_keys"),
             group="system"),
        Page("set_diag", "/settings#diag", "set.tab.diag", "Diagnostica", "activity", words="log errori",
             group="system"),
        Page("admin_trash", "/admin/cestino", "nav.trash", "Cestino", "trash-2", _perm("view_trash"), "eliminati",
             group="system"),
        Page("platform", "/platform/tenants", "nav.tenants", "Aziende", "server",
             lambda u: bool(getattr(u, "is_platform_admin", False)), "tenant platform", group="system"),
    ), footer=True),
)


def _page_dict(p: Page, user) -> dict:
    staff = bool(p.staff_key) and rbac.is_staff(user)
    return {"id": p.id, "href": p.href, "icon": p.icon, "words": p.words, "group": p.group, "more": p.more,
            "pane": p.href.split("#")[1] if "#" in p.href else "",
            "key": p.staff_key if staff else p.key,
            "label": p.staff_label if staff else p.label}


def nav_for(user, active_page: Optional[str] = None, path: str = "") -> dict:
    """Aree e schede visibili all'utente, con area/scheda attive.

    `is_index` = si è su una pagina del menu (non su una scheda di dettaglio):
    in quel caso il titolo in alto è il nome dell'area.
    """
    areas, current = [], None
    for a in AREAS:
        pages = [_page_dict(p, user) for p in a.pages if user is not None and p.can(user)]
        if not pages:
            continue
        for p in pages:
            p["active"] = p["id"] == active_page
        area = {"id": a.id, "key": a.key, "label": a.label, "icon": a.icon, "footer": a.footer, "group": a.group,
                "href": pages[0]["href"], "pages": pages, "active": a.id == active_page or any(p["active"] for p in pages)}
        if len(pages) == 1:     # una sola pagina: l'area prende il suo nome
            area["key"], area["label"] = pages[0]["key"], pages[0]["label"]
        areas.append(area)
        if area["active"]:
            current = area
    here = path.rstrip("/")
    is_index = bool(current) and any(p["active"] and p["href"].rstrip("/") == here for p in current["pages"])
    groups = [{"id": gid, "key": key, "label": label, "areas": found} for gid, key, label in NAV_GROUPS
              if (found := [a for a in areas if a["group"] == gid and not a["footer"]])]
    settings_index = []
    if current and current["id"] == "settings":
        settings_index = [{"key": key, "label": label, "pages": found,
                           "open": gid not in ("access", "system") or any(p["active"] for p in found)} for gid, key, label in SETTINGS_GROUPS
                          if (found := [p for p in current["pages"] if p["group"] == gid])]
    return {"areas": areas, "groups": groups, "current": current, "is_index": is_index,
            "settings_index": settings_index, "tabs": _levels(current)}


def _levels(area: Optional[dict]) -> dict:
    """Schede dell'area: quelle di tutti i giorni in vista, le altre sotto "Altro".

    La pagina aperta resta sempre in vista; una voce sola non merita un menu."""
    pages = area["pages"] if area else []
    more = [p for p in pages if p["more"] and not p["active"]]
    if len(more) < 2:
        more = []
    return {"main": [p for p in pages if p not in more], "more": more}
