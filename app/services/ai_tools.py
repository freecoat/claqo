"""
MediaFlow — AI Tools registry (refactor tool-use nativo, v3.5.0)

Definisce in un unico posto gli "strumenti" che l'AI può proporre/eseguire:
- ogni tool ha JSON Schema canonico (formato Anthropic, riusabile via converter
  per OpenAI function-calling e Google Gemini function-calling);
- ogni tool è marcato `category` ∈ {"readonly", "mutation"};
  - readonly  → eseguito server-side automaticamente dentro il loop tool_use;
                il risultato torna come tool_result al modello, che prosegue.
  - mutation  → NON eseguito automaticamente. Salvato come AIAction proposed,
                il loop si interrompe, la UI mostra una card con bottoni
                Applica/Rifiuta. Su Apply, il backend esegue, costruisce il
                tool_result e riprende il loop chiamando di nuovo il provider
                (continuation). Mantiene il pattern "AI propone, utente dispone".
- ogni tool referenzia un handler in `ai_assistant._ACTION_HANDLERS` per
  l'esecuzione concreta sul DB.

Le 9 capability iniziali sono identiche a quelle del precedente sistema basato
su blocchi ```action ...```; lo schema qui è sostanzialmente lo stesso, ma
serializzato in JSON Schema invece che descritto nel system prompt.
"""
from __future__ import annotations
from typing import Any, Optional


# ── Tool registry ─────────────────────────────────────────────

# Categorie:
# - readonly: il backend esegue immediatamente e re-inietta il risultato nel loop
# - mutation: il backend salva come AIAction proposed e attende Apply utente

TOOLS: list[dict] = [
    # ────────── READ-ONLY (auto-eseguite dentro il loop tool_use) ──────────
    {
        "name": "web_search",
        "category": "readonly",
        "description": (
            "Cerca sul web informazioni aggiornate via Tavily. Usa quando ti servono "
            "dati esterni a Claqo: P.IVA, sito ufficiale, contatti di un'azienda, "
            "specifiche tecniche di un capitolato non in DB, news di settore. "
            "Restituisce un sommario testuale + 5 fonti rilevanti con titolo, URL, contenuto."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Query di ricerca in linguaggio naturale (es. 'Cattleya casa di produzione Italia P.IVA contatti').",
                }
            },
            "required": ["query"],
        },
        "handler": "web_search",
    },
    {
        "name": "read_quote_lines",
        "category": "readonly",
        "description": (
            "Legge le righe di una quotazione, classificate per natura: "
            "lavorazione (unità a tempo hr/day/turno = servizi di postproduzione) "
            "vs consegna/deliverable (pc/TB/lump/lot/version/… = formati di consegna finale). "
            "USA SEMPRE questo tool per contare o elencare le CONSEGNE (deliverables) o le "
            "LAVORAZIONI di una quote, anche se non è quella aperta a video. "
            "Restituisce counts {total, lavorazioni, consegne} + l'elenco righe. "
            "Identifica la quote per `quote_id` (PK numerico) o `quote_number` (stringa, es. 'Q-2026-008-v4')."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "quote_id": {"type": "integer", "description": "PK numerico della quote. Usa questo se lo conosci."},
                "quote_number": {"type": "string", "description": "Numero quote (es. 'Q-2026-008-v4'). Alternativa a quote_id."},
            },
        },
        "handler": "read_quote_lines",
    },
    {
        "name": "read_job_deliverables",
        "category": "readonly",
        "description": ("Lista i deliverable (consegne) del Planning HUB di un job o progetto: "
            "id, nome, unità, quantità, sezione, stato. USA per enumerare i deliverable prima "
            "di rinominarli con propose_rename_deliverables. Identifica via job_id, project_code o quote_number."),
        "input_schema": {"type": "object", "properties": {
            "job_id": {"type": "integer"},
            "project_code": {"type": "string"},
            "quote_number": {"type": "string"},
        }},
        "handler": "read_job_deliverables",
    },

    # ── α.172.333 — ricerca dati a richiesta (app/services/ai_lookup.py) ──
    {
        "name": "search_pricelist",
        "category": "readonly",
        "description": (
            "Cerca nel listino le voci attive per parole (nome, descrizione, keyword, categoria). "
            "Restituisce price_item_id, nome, categoria, reparto, unità, prezzo di listino, se è una consegna. "
            "USA SEMPRE prima di proporre righe di preventivo o di rispondere su prezzi e servizi. "
            "Prova sinonimi se non trovi (es. 'conform' / 'conforming', 'grading' / 'color')."
        ),
        "input_schema": {"type": "object", "properties": {
            "query": {"type": "string", "description": "Parole da cercare, es. 'color hdr', 'dcp 4k'. Vuoto = tutte."},
            "category": {"type": "string", "description": "Filtro facoltativo sul nome della categoria."},
            "limit": {"type": "integer", "description": "Massimo risultati (default 20, max 60)."},
        }},
        "handler": "search_pricelist",
    },
    {
        "name": "search_clients",
        "category": "readonly",
        "description": ("Cerca i clienti in anagrafica per nome, P.IVA o città. Restituisce client_id, "
                        "nome, P.IVA, numero e codici dei progetti. USA prima di creare un cliente o "
                        "di citarne uno, per non inventare nomi né creare doppioni."),
        "input_schema": {"type": "object", "properties": {
            "query": {"type": "string"}, "limit": {"type": "integer"},
        }},
        "handler": "search_clients",
    },
    {
        "name": "search_projects",
        "category": "readonly",
        "description": ("Cerca i progetti per codice, titolo, cliente o regista. status: 'in_lavorazione' "
                        "(progetto attivo o con job approvato/attivo), 'tutti' (default) o uno stato "
                        "(prospect, quoting, active, completed, archived). Restituisce project_id, codice, "
                        "titolo, cliente, stato, deadline e job."),
        "input_schema": {"type": "object", "properties": {
            "query": {"type": "string"}, "status": {"type": "string"},
            "client_id": {"type": "integer"}, "limit": {"type": "integer"},
        }},
        "handler": "search_projects",
    },
    {
        "name": "search_quotes",
        "category": "readonly",
        "description": ("Cerca i preventivi per numero, titolo o progetto. Restituisce quote_id, numero, "
                        "progetto, stato, se è a consuntivo, numero di lavorazioni e consegne, totale. "
                        "Per le righe di un preventivo usa poi read_quote_lines."),
        "input_schema": {"type": "object", "properties": {
            "query": {"type": "string"}, "project_id": {"type": "integer"},
            "status": {"type": "string", "description": "draft, sent, approved, rejected, expired, superseded"},
            "limit": {"type": "integer"},
        }},
        "handler": "search_quotes",
    },
    {
        "name": "list_resources",
        "category": "readonly",
        "description": ("Elenca persone, sale e macchine attive con ruolo, tipo e reparto. Il ruolo decide "
                        "chi fa cosa (role 'Color' = colorist; type 'studio' = sala; 'person_internal' / "
                        "'person_freelance' = persone). USA prima di proporre booking o di nominare risorse."),
        "input_schema": {"type": "object", "properties": {
            "query": {"type": "string"}, "role": {"type": "string"},
            "type": {"type": "string", "description": "person_internal, person_freelance, studio, equipment, software, vehicle"},
            "department": {"type": "string"}, "limit": {"type": "integer"},
        }},
        "handler": "list_resources",
    },
    {
        "name": "list_jobs",
        "category": "readonly",
        "description": ("Job (default solo approvati o attivi) con preventivo, progetto e LAVORAZIONI "
                        "(job_cost_line_id, descrizione, unità, quantità quotata, stato di fatturazione). "
                        "USA per sapere su quale lavorazione collegare un booking. Filtra per job_id, "
                        "project_id o query (codice progetto, titolo, numero preventivo)."),
        "input_schema": {"type": "object", "properties": {
            "query": {"type": "string"}, "job_id": {"type": "integer"}, "project_id": {"type": "integer"},
            "include_closed": {"type": "boolean"}, "limit": {"type": "integer"},
        }},
        "handler": "list_jobs",
    },
    {
        "name": "planning_overview",
        "category": "readonly",
        "description": ("Quadro della pianificazione nei prossimi N giorni (default 14, max 60): booking "
                        "(id, orari, risorse, job, stato), conflitti, carico per risorsa nella settimana, "
                        "ferie/malattie/festività, job in scadenza. Filtrabile per project_id, job_id o "
                        "resource_id. USA SEMPRE prima di proporre, spostare o cancellare booking e per "
                        "domande su chi lavora quando, assenze, carichi e sale."),
        "input_schema": {"type": "object", "properties": {
            "days": {"type": "integer"}, "project_id": {"type": "integer"},
            "job_id": {"type": "integer"}, "resource_id": {"type": "integer"},
        }},
        "handler": "planning_overview",
    },
    {
        "name": "search_acquisitions",
        "category": "readonly",
        "description": ("Trattative commerciali del CRM (default solo aperte): titolo, cliente o prospect, "
                        "fase, valore stimato, prossima azione."),
        "input_schema": {"type": "object", "properties": {
            "query": {"type": "string"}, "include_closed": {"type": "boolean"}, "limit": {"type": "integer"},
        }},
        "handler": "search_acquisitions",
    },
    # α.172.340 — letture della fase 3 (app/services/ai_insights.py)
    {
        "name": "project_economics",
        "category": "readonly",
        "description": ("Costi e ricavi di UN progetto con gli stessi numeri del Cost Report: quotato, maturato, "
                        "stimato, ore e costo dei booking, spese, costo interno delle ore fatte, fatture passive, "
                        "margine sul quotato, margine reale (anche al netto delle fatture passive), fatturato, "
                        "incassato, da incassare; dettaglio per job ordinato dal margine più basso. Passa "
                        "project_id oppure project (nome o codice)."),
        "input_schema": {"type": "object", "properties": {
            "project_id": {"type": "integer"}, "project": {"type": "string"},
        }},
        "handler": "project_economics",
    },
    {
        "name": "revenue_report",
        "category": "readonly",
        "description": ("Fatturato emesso in un periodo (default: da inizio anno a oggi): imponibile, lordo, "
                        "incassato, da incassare, scaduto, numero fatture; raggruppato per cliente (default), "
                        "mese o progetto. Filtri: client (nome), project_id. Note di credito sottratte, bozze "
                        "e annullate escluse. Per 'quanto abbiamo fatturato a X', andamento mensile, chi deve pagare."),
        "input_schema": {"type": "object", "properties": {
            "date_from": {"type": "string", "description": "AAAA-MM-GG"},
            "date_to": {"type": "string", "description": "AAAA-MM-GG"},
            "group_by": {"type": "string", "enum": ["client", "month", "project"]},
            "client": {"type": "string"}, "project_id": {"type": "integer"}, "limit": {"type": "integer"},
        }},
        "handler": "revenue_report",
    },
    {
        "name": "leave_requests",
        "category": "readonly",
        "description": ("Richieste di ferie, permessi, recuperi e malattie del personale. Default: quelle in "
                        "attesa di approvazione. status: pending | approved | rejected | all; filtri periodo "
                        "(date_from/date_to), resource (nome) o resource_id, kind (vacation, sick, permit_rol, "
                        "recovery, other). Solo lettura: l'approvazione si fa dalla pagina Ferie."),
        "input_schema": {"type": "object", "properties": {
            "status": {"type": "string", "enum": ["pending", "approved", "rejected", "all"]},
            "kind": {"type": "string"}, "date_from": {"type": "string"}, "date_to": {"type": "string"},
            "resource": {"type": "string"}, "resource_id": {"type": "integer"}, "limit": {"type": "integer"},
        }},
        "handler": "leave_requests",
    },
    {
        "name": "kdm_requests",
        "category": "readonly",
        "description": ("Richieste KDM/DKDM: default quelle aperte (non ancora consegnate/confermate/rifiutate/"
                        "scadute). status: open | all | received | matched | keys_pending | generated | "
                        "delivered | confirmed | rejected | expired. Filtri: query (titolo, sala, città, cliente, "
                        "progetto), project_id, days (richieste negli ultimi N giorni). Segnala quelle con "
                        "validità che inizia entro 48 ore. Per registrare richieste nuove: check_kdm_requests poi "
                        "propose_kdm_requests."),
        "input_schema": {"type": "object", "properties": {
            "status": {"type": "string"}, "query": {"type": "string"}, "project_id": {"type": "integer"},
            "days": {"type": "integer"}, "limit": {"type": "integer"},
        }},
        "handler": "kdm_requests",
    },

    # ────────── MUTATION (gated da Apply utente) ──────────
    {
        "name": "propose_client",
        "category": "mutation",
        "description": (
            "Crea un nuovo cliente. Usa SOLO dopo aver cercato sul web (web_search) "
            "i dati ufficiali, oppure se l'utente li fornisce esplicitamente. "
            "Non inventare campi: se non hai un dato verificato (P.IVA, indirizzo, "
            "telefono…), ometti il campo invece di scriverlo a memoria."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "name":          {"type": "string", "description": "Ragione sociale o nome commerciale."},
                "contact_name":  {"type": "string"},
                "contact_email": {"type": "string"},
                "contact_phone": {"type": "string"},
                "vat_number":    {"type": "string", "description": "P.IVA (formato IT01234567890 per aziende italiane)."},
                "address":       {"type": "string"},
                "city":          {"type": "string"},
                "country":       {"type": "string"},
                "website":       {"type": "string"},
                "notes":         {"type": "string"},
            },
            "required": ["name"],
        },
        "handler": "propose_client",
    },
    {
        "name": "propose_project",
        "category": "mutation",
        "description": (
            "Crea un nuovo progetto. Richiede un cliente esistente: passa "
            "`client_id` (PK numerico) se lo conosci, altrimenti `client_name` "
            "(stringa che corrisponda esattamente a un cliente in DB). Se il "
            "cliente non esiste, crealo prima con propose_client."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "code":             {"type": "string", "description": "Codice breve scelto dall'utente, es. 'MONG25'."},
                "title":            {"type": "string"},
                "client_id":        {"type": "integer"},
                "client_name":      {"type": "string"},
                "project_type":     {"type": "string", "enum": ["feature_film", "short_film", "series", "documentary", "spot", "music_video", "corporate"]},
                "episodes_count":   {"type": "integer", "description": "Numero di episodi. Compilalo SEMPRE quando project_type='series' (serie TV). Lascialo assente per opere singole."},
                "length_minutes":   {"type": "number"},
                "fps":              {"type": "string", "description": "Frame rate come stringa, es. '24', '25', '23.976'."},
                "shooting_format":  {"type": "string"},
                "delivery_format":  {"type": "string"},
                "director":         {"type": "string"},
                "description":      {"type": "string"},
            },
            "required": ["code", "title"],
        },
        "handler": "propose_project",
    },
    {
        "name": "propose_project_metadata",
        "category": "mutation",
        "description": "Aggiorna metadata di un progetto esistente (durata, fps, formati, regista).",
        "input_schema": {
            "type": "object",
            "properties": {
                "project_id":      {"type": "integer"},
                "code":            {"type": "string"},
                "episodes_count":  {"type": "integer", "description": "Numero episodi (per serie TV)."},
                "length_minutes":  {"type": "number"},
                "fps":             {"type": "string"},
                "shooting_format": {"type": "string"},
                "delivery_format": {"type": "string"},
                "director":        {"type": "string"},
            },
        },
        "handler": "propose_project_metadata",
    },
    {
        "name": "propose_quote",
        "category": "mutation",
        "description": (
            "Crea una nuova quotazione. Richiede un progetto: `project_id` (PK) o `project_code`. "
            "Auto-genera il numero (Q-{anno}-NNN), default issue_date=oggi, valid_until=+14gg (2 settimane), "
            "vat_rate=22. Se l'utente cita righe ('5gg color, 4h QC'), inseriscile in `lines` "
            "per creare quote+righe in singolo turno. Ogni riga DOVREBBE legarsi al listino "
            "via `price_item_id` quando un match esiste (anche per voci appena create con "
            "`propose_price_item` — il loro id ti torna come tool_result dopo l'Apply); "
            "una riga libera (senza price_item_id) richiede `description` e `unit_price` espliciti."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "project_id":   {"type": "integer"},
                "project_code": {"type": "string"},
                "number":       {"type": "string"},
                "title":        {"type": "string"},
                "issue_date":   {"type": "string", "description": "ISO date YYYY-MM-DD."},
                "valid_until":  {"type": "string", "description": "ISO date YYYY-MM-DD."},
                "vat_rate":     {"type": "number"},
                "lines": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "price_item_id": {"type": "integer", "description": "ID voce listino — usa SEMPRE quando esiste un match (anche per voci appena create). Se valorizzato, description/unit/unit_price sono opzionali e vengono ereditati dal listino."},
                            "description":   {"type": "string"},
                            "quantity":      {"type": "number"},
                            "unit":          {"type": "string", "enum": ["day", "turno", "hour", "flat"]},
                            "unit_price":    {"type": "number"},
                            "section":       {"type": "string", "enum": ["A", "B", "C"]},
                            "detail":        {"type": "string"},
                        },
                        "required": ["quantity"],
                    },
                },
            },
        },
        "handler": "propose_quote",
    },
    {
        "name": "update_quote",
        "category": "mutation",
        "description": (
            "Modifica i metadata di una quote esistente: titolo, date (issue/valid_until), "
            "VAT rate, sconto pacchetto, payment_terms, note. NON tocca le righe — per "
            "modificare/aggiungere/rimuovere righe usa propose_quote_line o gli altri tool. "
            "Richiede `quote_id` (PK) o `quote_number` (es. 'Q-2026-001'). Quote in stato "
            "'superseded' (storiche, sostituite da nuova versione) non modificabili."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "quote_id":         {"type": "integer"},
                "quote_number":     {"type": "string"},
                "title":            {"type": "string"},
                "issue_date":       {"type": "string", "description": "ISO YYYY-MM-DD."},
                "valid_until":      {"type": "string", "description": "ISO YYYY-MM-DD."},
                "vat_rate":         {"type": "number", "description": "% IVA (es. 22)."},
                "package_discount": {"type": "number", "description": "Sconto pacchetto in percentuale (es. 10 per -10%)."},
                "payment_terms":    {"type": "string"},
                "notes":            {"type": "string"},
            },
        },
        "handler": "update_quote",
    },
    {
        "name": "propose_quote_line",
        "category": "mutation",
        "description": (
            "Aggiunge una riga a una quote esistente. PRIORITÀ ASSOLUTA: cerca prima nel listino "
            "fra le voci attive (vedi sezione VOCI LISTINO ATTIVE nel contesto). Se trovi un match "
            "chiaro, passa `price_item_id` per ereditare unit/unit_price/description dal listino. "
            "Se non c'è match, dovrai usare propose_new_item_and_line oppure passare description+unit_price espliciti."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "quote_id":      {"type": "integer"},
                "quote_number":  {"type": "string"},
                "price_item_id": {"type": "integer", "description": "ID voce listino se è stato trovato un match — USA SEMPRE QUANDO POSSIBILE."},
                "description":   {"type": "string"},
                "quantity":      {"type": "number"},
                "unit":          {"type": "string", "enum": ["day", "turno", "hour", "flat"]},
                "unit_price":    {"type": "number"},
                "section":       {"type": "string", "enum": ["A", "B", "C"]},
                "detail":        {"type": "string"},
            },
            "required": ["quantity"],
        },
        "handler": "propose_quote_line",
    },
    {
        "name": "propose_rename_deliverables",
        "category": "mutation",
        "description": ("Rinomina in batch i deliverable del Planning HUB. Prima ENUMERA con "
            "read_job_deliverables, poi calcola i nuovi nomi e proponi qui. Esempi: aggiungere "
            "suffissi episodio ' - ep. 101'…' - ep. 106' a un batch di 6; coppie '101+102'; dispari. "
            "Ogni elemento: {deliverable_id, new_name}."),
        "input_schema": {"type": "object", "properties": {
            "renames": {"type": "array", "items": {"type": "object", "properties": {
                "deliverable_id": {"type": "integer"},
                "new_name": {"type": "string"},
            }, "required": ["deliverable_id", "new_name"]}},
        }, "required": ["renames"]},
        "handler": "propose_rename_deliverables",
    },
    {
        "name": "propose_price_item",
        "category": "mutation",
        "description": "Aggiunge una nuova voce al listino. La categoria è obbligatoria (verrà creata se non esiste).",
        "input_schema": {
            "type": "object",
            "properties": {
                "name":             {"type": "string"},
                "description":      {"type": "string"},
                "unit":             {"type": "string", "description": "Unità di misura (stringa libera). Comuni: 'day', 'hr', 'pc' (a pezzo/nastro), 'TB', 'min', 'shot', 'flat', 'allow', 'version'."},
                "price_list":       {"type": "number", "description": "Prezzo di listino come NUMERO in valuta base (es. 150 = 150€/unità, livello 'List'). NON è un id né un riferimento a un listino."},
                "category_name":    {"type": "string"},
                "department_name":  {"type": "string"},
                "keywords": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Sinonimi/varianti per il matching futuro (es. ['color', 'grading', 'colorist']).",
                },
            },
            "required": ["name", "unit", "price_list", "category_name"],
        },
        "handler": "propose_price_item",
    },
    {
        "name": "propose_new_item_and_line",
        "category": "mutation",
        "description": (
            "Scenario C — quando NON c'è un match nel listino. In singola transazione: "
            "(1) crea una nuova voce listino, (2) aggiunge subito la riga alla quote indicata. "
            "Usa quando l'utente conferma 'crea anche nel listino' oppure quando la richiesta è "
            "esplicitamente 'voce nuova X a Y €'."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "quote_id":        {"type": "integer"},
                "quote_number":    {"type": "string"},
                "name":             {"type": "string", "description": "Nome della voce listino da creare."},
                "category_name":   {"type": "string"},
                "unit":             {"type": "string", "description": "Unità di misura (stringa libera). Comuni: 'day', 'hr', 'pc' (a pezzo/nastro), 'TB', 'min', 'shot', 'flat', 'allow', 'version'."},
                "price_list":      {"type": "number", "description": "Prezzo di listino come NUMERO in valuta base (es. 150 = 150€/unità, livello 'List'). NON è un id né un riferimento a un listino."},
                "quantity":         {"type": "number"},
                "description":     {"type": "string"},
                "department_name": {"type": "string"},
                "keywords":        {"type": "array", "items": {"type": "string"}},
                "section":         {"type": "string", "enum": ["A", "B", "C"]},
            },
            "required": ["name", "category_name", "unit", "price_list"],
        },
        "handler": "propose_new_item_and_line",
    },
    # ────────── SETTINGS (read-only discovery + read + mutation update) ──────────
    {
        "name": "list_settings_schemas",
        "category": "readonly",
        "description": (
            "Elenca tutte le aree configurabili del sistema (orario di lavoro, dati "
            "azienda, ecc.) con i rispettivi field e tipi. Usa questo tool come "
            "PRIMO passo se l'utente chiede di modificare una configurazione: ti "
            "mostra cosa è effettivamente configurabile e dove sta. Non modifica "
            "niente, solo discovery."
        ),
        "input_schema": {
            "type": "object",
            "properties": {},
        },
        "handler": "list_settings_schemas",
    },
    {
        "name": "read_setting",
        "category": "readonly",
        "description": (
            "Legge lo stato corrente di un'area di settings (es. working_hours). "
            "Usalo per sapere il valore attuale prima di proporre una modifica, "
            "così l'utente vede chiaramente il diff (prima → dopo)."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "key": {
                    "type": "string",
                    "description": "Chiave dello schema (es. 'working_hours', 'tenant_settings'). Vedi list_settings_schemas.",
                }
            },
            "required": ["key"],
        },
        "handler": "read_setting",
    },
    {
        "name": "update_setting",
        "category": "mutation",
        "description": (
            "Propone modifiche a un'area di settings. Il sistema mostrerà una card "
            "di conferma con il diff (campo: vecchio → nuovo); l'utente approva "
            "cliccando Applica. Specifica `key` (es. 'working_hours') e `patch` "
            "(dict con SOLO i field da modificare — i campi assenti restano "
            "invariati). Per scoprire field validi e tipi, chiama prima "
            "list_settings_schemas + read_setting."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "key": {
                    "type": "string",
                    "description": "Chiave schema (vedi list_settings_schemas).",
                },
                "patch": {
                    "type": "object",
                    "description": (
                        "Dict {field_key: nuovo_valore}. Solo i field da cambiare. "
                        "Per i field di tipo 'time' usa 'HH:MM' (es. '08:30'). Per "
                        "boolean usa true/false."
                    ),
                },
            },
            "required": ["key", "patch"],
        },
        "handler": "update_setting",
    },
    {
        "name": "propose_resource",
        "category": "mutation",
        "description": (
            "Crea una nuova risorsa (persona interna/freelance, sala, attrezzatura, "
            "software, veicolo). Richiede `name` e `type`. Per legarla a un reparto, "
            "passa `department_id` (PK numerico) o `department_name` (stringa, match "
            "esatto sui DEPARTMENTS in context). Tariffe (daily_rate, hourly_rate) "
            "opzionali — ometti se non note invece di scrivere zero."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "name":            {"type": "string", "description": "Nome persona o etichetta sala/attrezzatura."},
                "type":            {
                    "type": "string",
                    "enum": ["person_internal", "person_freelance", "studio", "equipment", "software", "vehicle"],
                    "description": "Tipo risorsa. person_internal=dipendente, person_freelance=esterno.",
                },
                "department_id":   {"type": "integer"},
                "department_name": {"type": "string", "description": "Nome reparto esatto (alternativa a department_id)."},
                "role":            {"type": "string", "description": "Ruolo nel reparto, es. 'Colorist', 'Mixer', 'Flame Artist'."},
                "description":     {"type": "string"},
                "daily_rate":      {"type": "number"},
                "hourly_rate":     {"type": "number"},
                "email":           {"type": "string"},
                "phone":           {"type": "string"},
                "internal_phone":  {"type": "string", "description": "Interno aziendale (utile per studio/sale)."},
                "color":           {"type": "string", "description": "Colore esadecimale per timeline (es. '#6272f5'), default tema."},
            },
            "required": ["name", "type"],
        },
        "handler": "propose_resource",
    },
    {
        "name": "propose_booking",
        "category": "mutation",
        "description": (
            "Crea un Booking con N risorse su un job. BookingState iniziale = tentative. "
            "5 stati esclusivi: tentative → confirmed → in_progress → done | not_done. "
            "Cancelled è soft-delete (azione 'Elimina', non uno stato del selettore). "
            "Esegue conflict-check su ferie e altri booking della risorsa."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "job_id":            {"type": "integer"},
                "job_code":          {"type": "string"},
                "kind":              {"type": "string", "enum": ["project", "internal_maintenance", "internal_research", "internal_training"]},
                "job_cost_line_id":  {"type": "integer"},
                "notes":              {"type": "string"},
                "assignments": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "resource_id":    {"type": "integer"},
                            "resource_name":  {"type": "string"},
                            "start_datetime": {"type": "string", "description": "ISO datetime YYYY-MM-DDTHH:MM."},
                            "end_datetime":   {"type": "string", "description": "ISO datetime YYYY-MM-DDTHH:MM."},
                        },
                        "required": ["start_datetime", "end_datetime"],
                    },
                    "minItems": 1,
                },
            },
            "required": ["assignments"],
        },
        "handler": "propose_booking",
    },
    # ── v3.5.0-alpha.50: Planning operations su booking esistenti ──
    {
        "name": "propose_move_booking",
        "category": "mutation",
        "description": (
            "Sposta un booking esistente nel tempo e/o cambia risorsa. "
            "Modalità: shift_minutes (delta in minuti, +/-), oppure new_start_date "
            "(ancora a YYYY-MM-DD, sposta tutti gli assignment del delta giornaliero), "
            "oppure new_resource_id (cambia risorsa di TUTTI gli assignment), "
            "oppure assignments_remap (rimappa specifiche risorse). "
            "Conflict check sui nuovi orari pre-apply, atomic. "
            "USA QUESTA per richieste tipo 'sposta il booking di Luca a martedì pomeriggio', "
            "'sposta tutto +1 settimana', 'cambia risorsa da Luca a Marco'."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "booking_id":        {"type": "integer", "description": "ID booking esistente da spostare. Obbligatorio."},
                "shift_minutes":     {"type": "integer", "description": "Delta in minuti. Positivo=avanti, negativo=indietro. Es. 60=+1h, -1440=-1giorno."},
                "new_start_date":    {"type": "string", "description": "Nuova data di inizio YYYY-MM-DD (alternativa a shift_minutes per ancorare a una data specifica)."},
                "new_resource_id":   {"type": "integer", "description": "Cambia la risorsa di TUTTI gli assignment a questa risorsa."},
                "assignments_remap": {
                    "type": "array",
                    "description": "Rimappa singole risorse (es. [{from_resource_id:1, to_resource_id:5}]).",
                    "items": {
                        "type": "object",
                        "properties": {
                            "from_resource_id": {"type": "integer"},
                            "to_resource_id":   {"type": "integer"},
                        },
                        "required": ["from_resource_id", "to_resource_id"],
                    },
                },
            },
            "required": ["booking_id"],
        },
        "handler": "propose_move_booking",
    },
    {
        "name": "propose_resize_booking",
        "category": "mutation",
        "description": (
            "Cambia la durata di un booking esistente: delta_minutes positivo allunga "
            "l'end, negativo accorcia. Per booking split (più assignment), modifica "
            "l'ULTIMO segmento (mantiene la pausa pranzo intatta). USA per richieste "
            "tipo 'allunga di 2 ore', 'accorcia di mezz'ora', 'estendi a fine giornata'."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "booking_id":    {"type": "integer", "description": "ID booking esistente."},
                "delta_minutes": {"type": "integer", "description": "Delta in minuti. Positivo=allunga end. Es. 120=+2h, -30=-30min."},
            },
            "required": ["booking_id", "delta_minutes"],
        },
        "handler": "propose_resize_booking",
    },
    {
        "name": "propose_split_booking",
        "category": "mutation",
        "description": (
            "Splitta a posteriori un booking esistente rispettando la policy oraria "
            "della risorsa (Working Hours Policy + ferie + festivi). Modalità: "
            "(a) senza parametri → ri-splitta gli assignment correnti rispettando "
            "pausa pranzo e festività eventualmente cambiate. "
            "(b) con `new_start_datetime`/`new_end_datetime` → estende/comprime "
            "l'envelope al nuovo range e splitta intelligentemente. "
            "Per booking multi-risorsa applica lo stesso range a tutte le risorse, "
            "ognuna con la propria policy. Replace-all atomico. "
            "USA per richieste tipo 'splitta saltando la pausa pranzo', 'ricalcola "
            "questo booking sull'orario di lavoro', 'estendi a venerdì rispettando "
            "i festivi'."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "booking_id":         {"type": "integer", "description": "ID booking esistente."},
                "new_start_datetime": {"type": "string",  "description": "ISO datetime opzionale. Se assente usa lo start corrente."},
                "new_end_datetime":   {"type": "string",  "description": "ISO datetime opzionale. Se assente usa l'end corrente."},
            },
            "required": ["booking_id"],
        },
        "handler": "propose_split_booking",
    },
    {
        "name": "propose_delete_booking",
        "category": "mutation",
        "description": (
            "Cancella (soft-delete via status=cancelled) un booking esistente. "
            "Recupero possibile dal Cestino. Le ore done già conteggiate nel cost "
            "report vengono ritirate automaticamente (recompute_for_booking)."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "booking_id": {"type": "integer", "description": "ID booking da cancellare."},
                "reason":     {"type": "string", "description": "Motivo (opzionale, salvato come nota nel booking)."},
            },
            "required": ["booking_id"],
        },
        "handler": "propose_delete_booking",
    },
    # ── v3.5.0-alpha.54: Capability avanzate ───────────────────
    {
        "name": "analyze_conflicts",
        "category": "readonly",
        "description": (
            "Analizza conflitti orari nei booking di un periodo (default 14 giorni). "
            "Restituisce coppie di assignment in overlap sulla stessa risorsa, con "
            "minuti di overlap e suggerimento di risoluzione (sposta, cambia risorsa, "
            "split). Filtri opzionali: project_id, department_id. Massimo 50 risultati."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "days":          {"type": "integer", "description": "Finestra in giorni dalla data corrente. Default 14."},
                "project_id":    {"type": "integer", "description": "Restringi a un progetto."},
                "department_id": {"type": "integer", "description": "Restringi a un reparto."},
            },
        },
        "handler": "analyze_conflicts",
    },
    {
        "name": "find_free_slots",
        "category": "readonly",
        "description": (
            "Cerca slot liberi per una risorsa (o tutte le risorse di un reparto) "
            "in un periodo, di durata richiesta. Salta sab/dom, rispetta orario "
            "lavorativo (default 09:00–18:00). Usa per 'quando posso prenotare X ore "
            "su risorsa Y?', 'che slot ha il colorist senior questa settimana?'."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "duration_minutes":  {"type": "integer", "description": "Durata richiesta in minuti."},
                "resource_id":       {"type": "integer", "description": "Risorsa specifica."},
                "department_id":     {"type": "integer", "description": "Tutte le risorse del reparto (alternativa a resource_id)."},
                "from_date":         {"type": "string", "description": "Data inizio YYYY-MM-DD. Default oggi."},
                "days":              {"type": "integer", "description": "Numero giorni da scansionare. Default 7."},
                "work_hours_start":  {"type": "string", "description": "Inizio orario lavorativo HH:MM. Default 09:00."},
                "work_hours_end":    {"type": "string", "description": "Fine orario lavorativo HH:MM. Default 18:00."},
            },
            "required": ["duration_minutes"],
        },
        "handler": "find_free_slots",
    },
    {
        "name": "compute_recurring_date_range",
        "category": "readonly",
        "description": (
            "READONLY. Calcola start_date+until_date ESATTI per una serie ricorrente di "
            "N giorni lavorativi, partendo in avanti o a ritroso da una data ancora. "
            "Conta solo i giorni della `rule` ed esclude festività italiane (skip_holidays). "
            "USA SEMPRE quando l'utente specifica un numero di giorni lavorativi invece di "
            "una data fine: \"36 giorni di dailies a ritroso dal 30 maggio\", \"4 settimane "
            "lun-ven da domani\", \"prenota 10 giornate prima del 15 giugno\". "
            "Restituisce il range pronto per `check_recurring_booking_collisions` e "
            "`propose_recurring_bookings`, più la lista di festività attraversate (da "
            "presentare all'utente per conferma)."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "anchor_date":         {"type": "string", "description": "Data ancora YYYY-MM-DD. Se direction=forward è la prima data candidata; se backward è l'ultima."},
                "working_days_count":  {"type": "integer", "description": "Numero di giorni lavorativi target (>0). Festività italiane vengono saltate (skip_holidays default true) — il conteggio rispetta sempre il netto."},
                "direction":           {"type": "string", "description": "forward (default) = anchor è start_date; backward = anchor è until_date."},
                "rule":                {"type": "string", "description": "DAILY | WEEKDAYS (default) | WEEKENDS | CSV es. 'MON,WED,FRI'."},
                "skip_holidays":       {"type": "boolean", "description": "Salta festività italiane + override tenant nel conteggio (default true)."},
            },
            "required": ["anchor_date", "working_days_count"],
        },
        "handler": "compute_recurring_date_range",
    },
    {
        "name": "check_recurring_booking_collisions",
        "category": "readonly",
        "description": (
            "READONLY. Anticipa festività italiane + ferie/malattie + booking esistenti "
            "che cadono nel range di una serie ricorrente che stai per proporre. USA "
            "SEMPRE PRIMA di `propose_recurring_bookings` quando il range copre più di "
            "5 giorni. Se ritorna festività o ferie, mostra all'utente la lista in "
            "italiano e chiedi conferma (saltiamo / cambiamo date) prima di proporre la "
            "creazione effettiva. Stessi parametri di propose_recurring_bookings."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "resource_id":  {"type": "integer", "description": "Risorsa singola."},
                "resource_ids": {"type": "array", "items": {"type": "integer"}, "description": "Lista risorse coinvolte."},
                "rule":         {"type": "string", "description": "DAILY|WEEKDAYS|WEEKENDS|CSV (default WEEKDAYS)."},
                "start_date":   {"type": "string", "description": "Prima data YYYY-MM-DD."},
                "until_date":   {"type": "string", "description": "Ultima data YYYY-MM-DD inclusa."},
                "start_time":   {"type": "string", "description": "Orario start HH:MM (default 09:00)."},
                "end_time":     {"type": "string", "description": "Orario end HH:MM (default 18:00)."},
            },
            "required": ["start_date", "until_date"],
        },
        "handler": "check_recurring_booking_collisions",
    },
    {
        "name": "propose_recurring_bookings",
        "category": "mutation",
        "description": (
            "Crea una serie ricorrente di booking (es. lun-ven X→Y per 4 settimane). "
            "Conflict check per ogni occorrenza, le date in conflitto vengono saltate "
            "(non bloccanti). USA per 'prenota Luca lun-ven 9-13 da domani al 30 maggio', "
            "'serie tutti i mercoledì'. Le occorrenze in conflitto restano da "
            "pianificare manualmente."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "job_id":           {"type": "integer", "description": "Job di destinazione (preferito). Se assente, sarà risolto da quote_id/quote_number/project_id."},
                "quote_id":         {"type": "integer", "description": "Fallback: quote.id linkata al job (resolver server-side quote.job.id)."},
                "quote_number":     {"type": "string", "description": "Fallback: numero quote (es. 'Q-2026-001')."},
                "project_id":       {"type": "integer", "description": "Fallback: project.id (prende job approved più recente del project)."},
                "job_cost_line_id": {"type": "integer", "description": "OBBLIGATORIO. Riga di costo (lavorazione) del job. Senza JCL il booking non viene attribuito nel cost report. Vedi cost_lines del job."},
                "resource_id":      {"type": "integer", "description": "Risorsa singola (back-compat). Preferire resource_ids quando servono più risorse insieme (persona + studio)."},
                "resource_ids":     {"type": "array", "items": {"type": "integer"}, "description": "PREFERITO se >1 risorsa serve sullo stesso slot (es. colorist + sala color). Crea 1 booking con N assignments — NO double-count CR."},
                "rule":             {"type": "string", "description": "DAILY | WEEKDAYS (default) | WEEKENDS | CSV es. 'MON,WED,FRI'"},
                "start_date":       {"type": "string", "description": "Prima data YYYY-MM-DD."},
                "until_date":       {"type": "string", "description": "Ultima data YYYY-MM-DD (inclusa)."},
                "start_time":       {"type": "string", "description": "Orario start HH:MM."},
                "end_time":         {"type": "string", "description": "Orario end HH:MM (no overnight)."},
                "title":            {"type": "string", "description": "Titolo opzionale, default 'Ricorrente {rule}'."},
                "skip_holidays":    {"type": "boolean", "description": "Salta festività nazionali italiane (default true). Le date festive vengono escluse + listate nella risposta."},
                "smart_split":      {"type": "boolean", "description": "Spezza ogni giornata in mattina+pomeriggio secondo la WorkingHoursPolicy della risorsa (es. 9-13 + 14-18 con pausa pranzo 13-14). 1 booking/giorno ma N assignments. Il CR calcola le ore al netto della pausa. PRIMA di mettere true CHIEDI all'utente se vuole pausa pranzo (anche se non l'ha citata): tipico in Italia 9-18 = pausa 13-14. Default false (back-compat)."},
            },
            "required": ["job_cost_line_id", "start_date", "until_date", "start_time", "end_time"],
        },
        "handler": "propose_recurring_bookings",
    },
    {
        "name": "propose_bulk_move",
        "category": "mutation",
        "description": (
            "Sposta N booking di un delta uniforme (positivo=avanti, negativo=indietro). "
            "Conflict check escludendo gli stessi booking della transazione. Atomic: "
            "se uno fallisce, nessuno viene spostato. JCL fatturate (in_batch/billed/paid) "
            "bloccate. USA per 'sposta tutti i booking di Marco di +3 ore', 'shift +1 "
            "settimana per i 5 booking della prossima settimana'."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "booking_ids":   {"type": "array", "items": {"type": "integer"}, "description": "Lista ID booking."},
                "shift_minutes": {"type": "integer", "description": "Delta uniforme in minuti."},
            },
            "required": ["booking_ids", "shift_minutes"],
        },
        "handler": "propose_bulk_move",
    },
    {
        "name": "propose_bulk_booking_status_change",
        "category": "mutation",
        "description": (
            "Cambia lo stato (BookingState) di N booking in batch. Tipico: portare a "
            "'done' la prima metà di una serie ricorrente, marcare 'not_done' una "
            "settimana saltata, riportare a 'confirmed' una pianificazione errata. "
            "Atomic per-booking: i booking dentro periodo già fatturato (slice locked) "
            "o JCL in batch di approvazione vengono SKIPPATI (loggati come failed) — "
            "i restanti procedono. Per 'done' viene ricomputato automaticamente il "
            "maturato (recompute_for_booking). Per 'not_done' SERVE `note` (motivo). "
            "Passa `booking_ids` OPPURE `filter` (mutuamente esclusivi): il filtro è "
            "comodo quando hai criteri (job, range, stato corrente) ma non vuoi "
            "enumerare ID. Limite hard: 200 booking per chiamata."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "booking_ids": {"type": "array", "items": {"type": "integer"}, "description": "Lista esplicita ID booking. Mutuamente esclusivo con `filter`."},
                "filter": {
                    "type": "object",
                    "description": "Criteri di selezione (alternativa a booking_ids). Almeno uno tra job_id/project_id/resource_id obbligatorio.",
                    "properties": {
                        "job_id":         {"type": "integer", "description": "Limita ai booking di questo job."},
                        "project_id":     {"type": "integer", "description": "Limita ai booking dei job di questo progetto."},
                        "resource_id":    {"type": "integer", "description": "Limita ai booking con questa risorsa in assignments."},
                        "date_from":      {"type": "string", "description": "Solo booking con start_date >= YYYY-MM-DD."},
                        "date_to":        {"type": "string", "description": "Solo booking con start_date <= YYYY-MM-DD."},
                        "current_state":  {"type": "string", "description": "Solo booking attualmente in questo stato (tentative|confirmed|in_progress|done|not_done)."},
                    },
                },
                "new_state": {"type": "string", "description": "Stato target: tentative | confirmed | in_progress | done | not_done. 'done' triggera recompute maturato."},
                "note":      {"type": "string", "description": "OBBLIGATORIO se new_state=not_done (motivo). Altrimenti opzionale (audit summary)."},
            },
            "required": ["new_state"],
        },
        "handler": "propose_bulk_booking_status_change",
    },
    {
        "name": "propose_bulk_split_booking",
        "category": "mutation",
        "description": (
            "Re-splitta N booking esistenti in UN SOLO Apply (vs N apply separati). "
            "USA SEMPRE invece di propose_split_booking quando l'utente chiede "
            "'ri-splitta tutti i booking di X', 'spezza pausa pranzo su tutta la "
            "serie dailies'. Per ogni booking applica split_booking_smart con WHP "
            "+ ferie + festivi correnti. Atomico per-booking: skip granulare per "
            "slice locked / JCL in_batch / nessun assignment. Limite 200/chiamata. "
            "Stesso pattern filter di propose_bulk_booking_status_change."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "booking_ids": {"type": "array", "items": {"type": "integer"}, "description": "Lista esplicita ID. Mutuamente esclusivo con `filter`."},
                "filter": {
                    "type": "object",
                    "description": "Criteri alternativa a booking_ids. Almeno uno tra job_id/project_id/resource_id obbligatorio.",
                    "properties": {
                        "job_id":         {"type": "integer"},
                        "project_id":     {"type": "integer"},
                        "resource_id":    {"type": "integer"},
                        "date_from":      {"type": "string", "description": "YYYY-MM-DD inclusiva."},
                        "date_to":        {"type": "string", "description": "YYYY-MM-DD inclusiva."},
                        "current_state":  {"type": "string", "description": "tentative|confirmed|in_progress|done|not_done"},
                    },
                },
            },
            "required": [],
        },
        "handler": "propose_bulk_split_booking",
    },
    {
        "name": "propose_bulk_delete_booking",
        "category": "mutation",
        "description": (
            "Soft-delete N booking in UN SOLO Apply (vs N apply). USA SEMPRE "
            "invece di propose_delete_booking quando l'utente chiede 'cancella "
            "tutti i booking di X', 'elimina la serie ricorrente'. Soft-delete "
            "recuperabile dal Cestino. Per ognuno: recompute cost line + audit "
            "log. Skip granulare per slice locked / JCL in_batch. Limite 200/"
            "chiamata. Stesso pattern filter di propose_bulk_booking_status_change."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "booking_ids": {"type": "array", "items": {"type": "integer"}, "description": "Lista esplicita ID. Mutuamente esclusivo con `filter`."},
                "filter": {
                    "type": "object",
                    "description": "Criteri alternativa a booking_ids. Almeno uno tra job_id/project_id/resource_id obbligatorio.",
                    "properties": {
                        "job_id":         {"type": "integer"},
                        "project_id":     {"type": "integer"},
                        "resource_id":    {"type": "integer"},
                        "date_from":      {"type": "string", "description": "YYYY-MM-DD inclusiva."},
                        "date_to":        {"type": "string", "description": "YYYY-MM-DD inclusiva."},
                        "current_state":  {"type": "string", "description": "tentative|confirmed|in_progress|done|not_done"},
                    },
                },
                "reason": {"type": "string", "description": "Motivo applicato a tutti (audit + notes)."},
            },
            "required": [],
        },
        "handler": "propose_bulk_delete_booking",
    },
    {
        "name": "propose_transmit_to_billing",
        "category": "mutation",
        "description": (
            "Trasmetti il maturato di un progetto come BillingBatch in stato draft. "
            "Equivalente al bottone 'Trasmetti' dal Cost Report. Periodo derivato "
            "automaticamente dai booking done (work_date) se non specificato. USA per "
            "'genera la fattura mensile del progetto X', 'trasmetti a fatturazione'. "
            "Il batch creato passa poi al manager per approvazione + emissione fattura."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "project_id":     {"type": "integer", "description": "ID progetto."},
                "include_extras": {"type": "boolean", "description": "Includi righe extra (lavorazioni oltre quote). Default true."},
                "notes":          {"type": "string", "description": "Note opzionali per il batch."},
            },
            "required": ["project_id"],
        },
        "handler": "propose_transmit_to_billing",
    },
    {
        "name": "query_project_finance",
        "category": "readonly",
        "description": (
            "Aggrega lo stato finanziario di un progetto: quotato, maturato, atteso, "
            "spese, margine, ripartizione fatturazione (not_billed / in_batch / billed / "
            "paid / lost), fatture emesse e incassate. Include top job per scostamento. "
            "USA per 'qual è il margine del progetto X?', 'quanto è già fatturato sul "
            "progetto Y?', 'quanto resta da fatturare?', 'come stiamo a maturato?'."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "project_id": {"type": "integer", "description": "ID del progetto."},
            },
            "required": ["project_id"],
        },
        "handler": "query_project_finance",
    },
    # ────────── SUPPLIER / FATTURE PASSIVE (v3.5.0-alpha.68.5) ──────────
    {
        "name": "propose_supplier",
        "category": "mutation",
        "description": (
            "Crea un nuovo fornitore (commessa esterna / freelance fatturante / "
            "service company). Usa quando l'utente menziona una commessa esterna "
            "non ancora in anagrafica. Solo nome è obbligatorio. Tutti i dati "
            "fiscali (P.IVA, CF, IBAN) e i contatti sono opzionali — l'utente "
            "può completarli in seguito da /suppliers."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "name":             {"type": "string", "description": "Ragione sociale del fornitore."},
                "vat_number":       {"type": "string"},
                "tax_code":         {"type": "string"},
                "contact_email":    {"type": "string"},
                "contact_phone":    {"type": "string"},
                "address":          {"type": "string"},
                "iban":             {"type": "string"},
                "default_payment_terms_days": {"type": "integer"},
                "notes":            {"type": "string"},
            },
            "required": ["name"],
        },
        "handler": "propose_supplier",
    },
    {
        "name": "propose_supplier_invoice",
        "category": "mutation",
        "description": (
            "Registra una fattura passiva (ricevuta da un fornitore). Richiede "
            "fornitore (per id o name; se name non esiste non crea — usa prima "
            "propose_supplier), numero, data emissione, imponibile. IVA default 22%. "
            "Può essere linkata a project_id (più granulare) o job_id o "
            "job_cost_line_id per integrare nel cost-report. amount_paid opzionale "
            "(per fatture già parzialmente saldate al momento dell'inserimento)."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "supplier_id":      {"type": "integer", "description": "PK fornitore. Preferito se conosciuto."},
                "supplier_name":    {"type": "string", "description": "Fallback se id non noto. Deve corrispondere esattamente."},
                "number":           {"type": "string", "description": "Numero fattura del fornitore."},
                "issue_date":       {"type": "string", "description": "YYYY-MM-DD."},
                "due_date":         {"type": "string", "description": "YYYY-MM-DD. Se omesso, calcolato da default_payment_terms_days del fornitore."},
                "amount_net":       {"type": "number", "description": "Imponibile in EUR."},
                "vat_rate":         {"type": "number", "description": "Aliquota IVA %. Default 22."},
                "currency":         {"type": "string", "description": "Default EUR."},
                "amount_paid":      {"type": "number", "description": "Default 0."},
                "project_id":       {"type": "integer"},
                "job_id":           {"type": "integer"},
                "job_cost_line_id": {"type": "integer"},
                "notes":            {"type": "string"},
            },
            "required": ["number", "issue_date", "amount_net"],
        },
        "handler": "propose_supplier_invoice",
    },
    # ────────── CAPITOLATI → QUOTE (v3.5.0-alpha.69) ──────────
    {
        "name": "propose_quote_from_template",
        "category": "mutation",
        "description": (
            "Aggiunge bulk righe a una quotazione esistente caricandole da un "
            "DeliveryTemplate (suggested_items). Usa quando l'utente dice "
            "'carica il template X sulla quote Y' o 'aggiungi le voci del "
            "template Netflix alla quote Q-2026-12'. Skip duplicati e voci "
            "con price_item mancante. Idempotente."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "template_id":   {"type": "integer", "description": "PK DeliveryTemplate."},
                "template_code": {"type": "string", "description": "Fallback se id ignoto (es. 'NETFLIX-IMF')."},
                "quote_id":      {"type": "integer", "description": "PK Quote destinazione."},
                "quote_number":  {"type": "string", "description": "Fallback se id ignoto (es. 'Q-2026-12')."},
                "price_level":   {"type": "string", "enum": ["list_price", "average", "low"], "description": "Default list_price."},
            },
            "required": [],
        },
        "handler": "propose_quote_from_template",
    },
    # ────────── QUERY SUPPLIER (v3.5.0-alpha.71) ──────────
    {
        "name": "query_suppliers",
        "category": "readonly",
        "description": (
            "Lista fornitori con KPI outstanding + overdue count. "
            "Filtri: q (ricerca per nome contiene), only_with_outstanding "
            "(solo fornitori con € da pagare). USA per domande tipo "
            "'quali fornitori devo pagare?', 'lista i fornitori con scaduto', "
            "'cerca fornitore X'."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "q": {"type": "string", "description": "Filtro ricerca per nome."},
                "only_with_outstanding": {"type": "boolean"},
            },
        },
        "handler": "query_suppliers",
    },
    {
        "name": "query_supplier_invoices",
        "category": "readonly",
        "description": (
            "Lista fatture passive filtrate. Filtri: supplier_id o "
            "supplier_name, status (unpaid/partial/paid/cancelled), "
            "only_overdue (due_date passata e non pagate), project_id, "
            "job_id. USA per 'quali fatture passive sono scadute?', "
            "'fatture del fornitore X', 'fatture passive del progetto Y'."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "supplier_id":   {"type": "integer"},
                "supplier_name": {"type": "string"},
                "status":        {"type": "string", "enum": ["unpaid", "partial", "paid", "cancelled"]},
                "only_overdue":  {"type": "boolean"},
                "project_id":    {"type": "integer"},
                "job_id":        {"type": "integer"},
                "limit":         {"type": "integer", "description": "Default 30, max 100."},
            },
        },
        "handler": "query_supplier_invoices",
    },
    # ────────── ASSET INVENTORY (v3.5.0-alpha.76) ──────────
    {
        "name": "query_physical_assets",
        "category": "readonly",
        "description": (
            "Cerca supporti dell'archivio (MAM: LTO, HDD, SSD, RAID, CRU, schede, Blu-ray…). "
            "Filtri: q (testo libero su etichetta, nome volume, seriale, barcode, descrizione, note, "
            "master, libreria/scaffale/scatola), kind, project/project_id, client/client_id "
            "(proprietario), archive_status (in_archive, to_return, in_use, out=fuori sede), "
            "location/location_id (location interna, nome o codice), unassigned=true (senza location). "
            "Ritorna dove si trova ogni supporto e il totale per stato. USA per 'dov'è il disco X?', "
            "'cosa c'è in archivio del progetto Y?', 'supporti da restituire', 'cosa c'è in sala 3?'."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "q":                {"type": "string"},
                "kind":             {"type": "string", "enum": ["lto","hdd","cru","bluray","dvd","case","other","raid","ssd","card","equipment"]},
                "project":          {"type": "string", "description": "Codice o titolo del progetto."},
                "project_id":       {"type": "integer"},
                "client":           {"type": "string", "description": "Cliente proprietario del supporto."},
                "client_id":        {"type": "integer"},
                "owner_type":       {"type": "string", "enum": ["internal","client","supplier","third_party"]},
                "archive_status":   {"type": "string", "enum": ["in_archive","to_return","in_use","out"]},
                "location":         {"type": "string", "description": "Nome o codice della location interna."},
                "location_id":      {"type": "integer"},
                "unassigned":       {"type": "boolean", "description": "Solo supporti in sede senza location."},
                "logistics_status": {"type": "string"},
                "limit":            {"type": "integer", "description": "Default 30, max 100."},
            },
        },
        "handler": "query_physical_assets",
    },
    {
        "name": "query_asset_contents",
        "category": "readonly",
        "description": (
            "Lista digital asset contenuti in un PhysicalAsset (cosa c'è "
            "dentro l'HDD X). Mostra storico se include_removed=true. "
            "USA per 'cosa c\\'è sul disco del cliente X?', 'storico "
            "contenuti dell\\'LTO 042'."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "physical_asset_id": {"type": "integer"},
                "label":             {"type": "string", "description": "Fallback se id ignoto."},
                "include_removed":   {"type": "boolean"},
            },
            "required": [],
        },
        "handler": "query_asset_contents",
    },
    {
        "name": "query_physical_asset_detail",
        "category": "readonly",
        "description": (
            "Scheda completa di un supporto dell'archivio: dati, location e posizione, proprietario, "
            "depositato/ritirato da, numero di contenuti, ultimi spostamenti interni (chi e quando), "
            "spedizioni con DDT, cambi di progetto. Il supporto si indica con physical_asset_id oppure "
            "asset (etichetta, nome volume, barcode o seriale). USA per 'chi ha spostato il disco X?', "
            "'storia dell'LTO 042', 'quando è uscito l'HDD del cliente?'."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "physical_asset_id": {"type": "integer"},
                "asset":             {"type": "string", "description": "Etichetta, volume, barcode o seriale."},
            },
        },
        "handler": "query_physical_asset_detail",
    },
    {
        "name": "query_physical_locations",
        "category": "readonly",
        "description": (
            "Elenco delle location interne dell'archivio (accoglienza, sale, archivi, CED) con il numero "
            "di supporti in ciascuna, più quanti sono da assegnare e quanti fuori sede. Usalo per sapere "
            "quali location esistono prima di spostare o creare un supporto."
        ),
        "input_schema": {"type": "object", "properties": {}},
        "handler": "query_physical_locations",
    },
    {
        "name": "propose_physical_asset",
        "category": "mutation",
        "description": (
            "Inserisce un nuovo supporto nell'archivio (come 'Nuovo supporto'). Obbligatorio kind. "
            "label vuota = numerazione automatica se configurata per il tipo. Collega progetto, cliente "
            "proprietario (owner_type diventa 'client'), location interna, nome volume, posizione "
            "(library/shelf/box), master, chi l'ha depositato e quando. Prima cerca che il supporto non "
            "esista già con query_physical_assets. L'utente conferma prima della creazione."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "kind":           {"type": "string", "enum": ["lto","hdd","cru","bluray","dvd","case","other","raid","ssd","card","equipment"]},
                "label":          {"type": "string"},
                "volume":         {"type": "string", "description": "Nome del volume del disco."},
                "description":    {"type": "string"},
                "project":        {"type": "string"},
                "project_id":     {"type": "integer"},
                "client":         {"type": "string", "description": "Cliente proprietario (supporto del cliente in custodia)."},
                "client_id":      {"type": "integer"},
                "owner_type":     {"type": "string", "enum": ["internal","client","supplier","third_party"]},
                "owner_label":    {"type": "string"},
                "location":       {"type": "string", "description": "Nome o codice della location interna."},
                "location_id":    {"type": "integer"},
                "archive_status": {"type": "string", "enum": ["in_archive","to_return","in_use","out"]},
                "serial_number":  {"type": "string"},
                "barcode":        {"type": "string"},
                "manufacturer":   {"type": "string"},
                "capacity_gb":    {"type": "number"},
                "library":        {"type": "string"},
                "shelf":          {"type": "string"},
                "box":            {"type": "string"},
                "master":         {"type": "string", "description": "Master o 'copia di'."},
                "color":          {"type": "string"},
                "deposited_by":   {"type": "string"},
                "deposited_at":   {"type": "string", "description": "AAAA-MM-GG"},
                "custodian_name": {"type": "string"},
                "notes":          {"type": "string"},
            },
            "required": ["kind"],
        },
        "handler": "propose_physical_asset",
    },
    {
        "name": "propose_asset_location_move",
        "category": "mutation",
        "description": (
            "Sposta uno o più supporti in una location interna (sala, archivio, accoglienza…) e lo "
            "registra nello storico, avvisando chi li segue. unassigned=true li rimette 'da assegnare'. "
            "I supporti fuori sede non si spostano (prima vanno fatti rientrare). Per spedizioni e "
            "uscite con DDT usa invece propose_asset_movement. L'utente conferma prima dello spostamento."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "physical_asset_ids": {"type": "array", "items": {"type": "integer"}},
                "assets":             {"type": "array", "items": {"type": "string"}, "description": "Etichette, volumi o barcode."},
                "location":           {"type": "string"},
                "location_id":        {"type": "integer"},
                "unassigned":         {"type": "boolean"},
                "note":               {"type": "string"},
            },
        },
        "handler": "propose_asset_location_move",
    },
    {
        "name": "check_booking_requests",
        "category": "readonly",
        "description": (
            "Verifica A ORE le richieste di booking arrivate dal cliente (email o messaggio): per ognuna "
            "giorno chiuso (weekend/festivo), sovrapposizioni delle risorse con altri booking e assenze, fasce "
            "libere della risorsa in quel giorno, alternative dello stesso ruolo/reparto libere in quella fascia, "
            "lavorazione del progetto adatta, booking del progetto già presenti quel giorno (per spostamenti). "
            "Per piani di più settimane a giornate intere usa check_post_plan."
        ),
        "input_schema": {"type": "object", "properties": {
            "project_id": {"type": "integer"}, "project": {"type": "string"},
            "requests": {"type": "array", "items": {"type": "object", "properties": {
                "date": {"type": "string", "description": "AAAA-MM-GG"},
                "start_time": {"type": "string", "description": "HH:MM, default 10:00"},
                "end_time": {"type": "string", "description": "HH:MM, default 18:45"},
                "what": {"type": "string", "description": "Cosa si fa, es. COLOR con regista, MIX 5.1"},
                "resources": {"type": "array", "items": {"type": "string"}, "description": "Persone e sale (nomi o id)"},
                "job_cost_line_id": {"type": "integer"}, "job_code": {"type": "string"},
                "notes": {"type": "string"}
            }, "required": ["date", "what"]}},
        }, "required": ["requests"]},
        "handler": "check_booking_requests",
    },
    {
        "name": "propose_booking_requests",
        "category": "mutation",
        "description": (
            "Crea in UNA conferma i booking provvisori richiesti dal cliente, GIÀ verificati con "
            "check_booking_requests e accettati dall'utente: un booking per richiesta con persona e sala insieme, "
            "orari esatti. Tutto o niente: ricontrolla i conflitti (anche tra le richieste stesse). source = "
            "oggetto/mittente della mail, finisce nelle note."
        ),
        "input_schema": {"type": "object", "properties": {
            "project_id": {"type": "integer"}, "project": {"type": "string"},
            "source": {"type": "string"},
            "bookings": {"type": "array", "items": {"type": "object", "properties": {
                "date": {"type": "string", "description": "AAAA-MM-GG"},
                "start_time": {"type": "string", "description": "HH:MM, default 10:00"},
                "end_time": {"type": "string", "description": "HH:MM, default 18:45"},
                "what": {"type": "string", "description": "Cosa si fa, es. COLOR con regista, MIX 5.1"},
                "resources": {"type": "array", "items": {"type": "string"}, "description": "Persone e sale (nomi o id)"},
                "job_cost_line_id": {"type": "integer"}, "job_code": {"type": "string"},
                "notes": {"type": "string"},
                "allow_closed_day": {"type": "boolean"}
            }, "required": ["date", "what"]}},
        }, "required": ["bookings"]},
        "handler": "propose_booking_requests",
    },
    {
        "name": "check_kdm_requests",
        "category": "readonly",
        "description": (
            "Verifica le richieste di chiavi KDM/DKDM (da email o messaggio) prima di registrarle: sala in "
            "anagrafica o da creare, server e credenziale (certificato, scadenza prima della fine finestra, "
            "serial), CPL candidate in archivio DCP, finestra di validità, partenza entro 48 ore, doppioni con "
            "richieste già aperte."
        ),
        "input_schema": {"type": "object", "properties": {
            "requests": {"type": "array", "items": {"type": "object", "properties": {
                "request_type": {"type": "string", "enum": ["kdm", "dkdm"]},
                "title": {"type": "string", "description": "Titolo del film/versione"},
                "cpl_uuid": {"type": "string"},
                "facility": {"type": "string", "description": "Nome della sala/cinema (o distributore per DKDM)"},
                "facility_id": {"type": "integer"}, "city": {"type": "string"},
                "server_id": {"type": "integer"}, "server_serial": {"type": "string"},
                "serials": {"type": "array", "items": {"type": "string"}},
                "valid_from": {"type": "string", "description": "AAAA-MM-GG o AAAA-MM-GG HH:MM"},
                "valid_to": {"type": "string", "description": "AAAA-MM-GG (fino alle 23:59) o AAAA-MM-GG HH:MM"},
                "client": {"type": "string"}, "client_id": {"type": "integer"},
            }}},
        }, "required": ["requests"]},
        "handler": "check_kdm_requests",
    },
    {
        "name": "propose_kdm_requests",
        "category": "mutation",
        "description": (
            "Registra in UNA conferma le richieste KDM/DKDM già verificate con check_kdm_requests e accettate "
            "dall'utente. Tutto o niente. Collega la CPL se sicura (o quella scelta, dcp_cpl_id), copia il "
            "certificato del server o aggiunge i serial. Sala nuova solo con create_facility; doppioni solo con "
            "allow_duplicate. source = oggetto/mittente della mail."
        ),
        "input_schema": {"type": "object", "properties": {
            "source": {"type": "string"},
            "requests": {"type": "array", "items": {"type": "object", "properties": {
                "request_type": {"type": "string", "enum": ["kdm", "dkdm"]},
                "title": {"type": "string"}, "cpl_uuid": {"type": "string"},
                "dcp_cpl_id": {"type": "integer"},
                "facility": {"type": "string"}, "facility_id": {"type": "integer"}, "city": {"type": "string"},
                "create_facility": {"type": "boolean"},
                "facility_kind": {"type": "string", "enum": ["cinema", "distributor"]},
                "server_id": {"type": "integer"}, "server_serial": {"type": "string"},
                "serials": {"type": "array", "items": {"type": "string"}},
                "valid_from": {"type": "string"}, "valid_to": {"type": "string"},
                "delivery_method": {"type": "string", "enum": ["email", "portal", "aspera", "usb"]},
                "client": {"type": "string"}, "client_id": {"type": "integer"},
                "requested_by": {"type": "string"},
                "cinema_contact_name": {"type": "string"}, "cinema_contact_email": {"type": "string"},
                "notes": {"type": "string"},
                "allow_duplicate": {"type": "boolean"},
            }, "required": ["valid_from", "valid_to"]}},
        }, "required": ["requests"]},
        "handler": "propose_kdm_requests",
    },
    {
        "name": "search_mail",
        "category": "readonly",
        "description": (
            "Cerca conversazioni nella casella Gmail dell'utente (solo lettura). query con sintassi Gmail: "
            "from:, to:, subject:, has:attachment, filename:pdf, newer_than:30d, parole libere. Restituisce "
            "thread_id, oggetto, mittente, data, anteprima. USA per 'la mail di X', 'il capitolato che ci ha "
            "mandato Y', 'le richieste del cliente'."
        ),
        "input_schema": {"type": "object", "properties": {
            "query": {"type": "string"}, "limit": {"type": "integer", "description": "max 25, default 10"},
        }},
        "handler": "search_mail",
    },
    {
        "name": "read_mail_thread",
        "category": "readonly",
        "description": (
            "Legge una conversazione Gmail dell'utente: testo dei messaggi (senza le citazioni) ed elenco "
            "allegati. Con attachment (nome o parte del nome del file) estrae il testo di un allegato PDF, "
            "Word, Excel, CSV o testo, es. un capitolato o un piano di post. Passa thread_id (da search_mail) "
            "o url (link Gmail)."
        ),
        "input_schema": {"type": "object", "properties": {
            "thread_id": {"type": "string"}, "url": {"type": "string"},
            "attachment": {"type": "string", "description": "Nome del file allegato da leggere"},
        }},
        "handler": "read_mail_thread",
    },
    {
        "name": "match_quote_needs",
        "category": "readonly",
        "description": (
            "Abbina al listino, in UNA chiamata, tutte le lavorazioni e consegne richieste da un capitolato o "
            "da una email: per ognuna 3 voci candidate con prezzo, stato (match / ambiguous / none) e, se passi "
            "il cliente o il progetto, il prezzo già usato per quella voce nei preventivi del cliente. "
            "needs: elenco di {text, quantity, unit, note} estratti dal documento (testo breve e specifico, "
            "es. 'color grading HDR Dolby Vision', 'DCP 2K interop', 'sottotitoli inglese'). Prima di "
            "propose_quote quando le righe sono più di 2-3."
        ),
        "input_schema": {"type": "object", "properties": {
            "needs": {"type": "array", "items": {"type": "object", "properties": {
                "text": {"type": "string"}, "quantity": {"type": "number"},
                "unit": {"type": "string"}, "note": {"type": "string"},
            }, "required": ["text"]}},
            "client": {"type": "string"}, "client_id": {"type": "integer"},
            "project": {"type": "string"}, "project_id": {"type": "integer"},
        }, "required": ["needs"]},
        "handler": "match_quote_needs",
    },
    {
        "name": "query_milestones",
        "category": "readonly",
        "description": (
            "Milestone dei progetti (scadenze, consegne, review): data, titolo, progetto, stato "
            "(pending, late, done). Filtri: project_id o project, date_from/date_to, status "
            "(open = da completare, default; late = in ritardo; done; all). Sono anche nel calendario."
        ),
        "input_schema": {"type": "object", "properties": {
            "project_id": {"type": "integer"}, "project": {"type": "string"},
            "date_from": {"type": "string", "description": "AAAA-MM-GG"},
            "date_to": {"type": "string", "description": "AAAA-MM-GG"},
            "status": {"type": "string", "enum": ["open", "late", "done", "all"]},
            "limit": {"type": "integer"},
        }},
        "handler": "query_milestones",
    },
    {
        "name": "propose_milestone",
        "category": "mutation",
        "description": (
            "Propone di creare, spostare, completare, riaprire o eliminare una milestone di progetto "
            "(compare nel calendario e nella pianificazione). op=create: project/project_id, title, date, "
            "description opzionale. Altre op: milestone_id (da query_milestones) oppure project + title; "
            "op=move richiede la nuova date. Per più milestone di un piano di post usa propose_post_plan."
        ),
        "input_schema": {"type": "object", "properties": {
            "op": {"type": "string", "enum": ["create", "move", "complete", "reopen", "delete"]},
            "milestone_id": {"type": "integer"},
            "project_id": {"type": "integer"}, "project": {"type": "string"},
            "title": {"type": "string"},
            "date": {"type": "string", "description": "AAAA-MM-GG"},
            "description": {"type": "string"},
        }, "required": ["op"]},
        "handler": "propose_milestone",
    },
    {
        "name": "cost_report_review",
        "category": "readonly",
        "description": (
            "Analisi del Cost Report di UN job (o di tutti i job di un progetto) per commentarlo: avanzamento "
            "e previsione a finire rispetto al quotato, margini, righe che sforano o sforeranno, righe quotate "
            "non ancora pianificate, extra, voci non fatturabili con lavoro, maturato pronto da trasmettere, "
            "incongruenze di fatturazione, lavorazioni esterne senza fattura passiva, consegne in ritardo, "
            "risorse con più ore. Passa job_id oppure job (codice o titolo), oppure project_id / project. "
            "USA per 'commenta il report costi', 'come sta andando il job X?', 'dove stiamo sforando?'."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "job_id": {"type": "integer"}, "job": {"type": "string"},
                "project_id": {"type": "integer"}, "project": {"type": "string"},
            },
        },
        "handler": "cost_report_review",
    },
    {
        "name": "morning_brief",
        "category": "readonly",
        "description": (
            "Riepilogo della giornata in una chiamata: il lavoro dell'utente (se è collegato a una risorsa), "
            "booking di oggi per risorsa e quanti domani, conflitti di oggi e del prossimo giorno lavorativo, "
            "assenze, milestone e job in scadenza nei 7 giorni, ferie da approvare, KDM che partono entro 48 ore, "
            "scaduto da incassare, supporti da restituire, azioni commerciali in scadenza. Ogni sezione c'è solo "
            "se l'utente può vederla. USA per 'riepilogo del mattino', 'cosa c'è oggi?', 'com'è la giornata?'."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"date": {"type": "string", "description": "AAAA-MM-GG, default oggi."}},
        },
        "handler": "morning_brief",
    },
    {
        "name": "read_google_sheet",
        "category": "readonly",
        "description": (
            "Legge un Google Sheet (o un Excel, CSV o PDF su Google Drive) dal link incollato dall'utente, "
            "con il suo account Google. Ritorna il contenuto riga per riga con le lettere di colonna; "
            "le celle colorate vuote sono '■colore' (barre di un diagramma), le celle unite ripetono il "
            "valore. Se manca il permesso Drive ritorna needs_connection: spiega all'utente come attivarlo. "
            "USA per i piani di post dei clienti su Google Sheet."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"url": {"type": "string"}},
            "required": ["url"],
        },
        "handler": "read_google_sheet",
    },
    {
        "name": "check_post_plan",
        "category": "readonly",
        "description": (
            "Verifica un piano di post del cliente PRIMA di proporlo. Per ogni fase (nome, inizio, fine, "
            "risorse indicate, ours=false se è una fase del cliente come riprese o consegne del cliente) "
            "calcola giorni lavorativi e festività, trova le lavorazioni del progetto adatte "
            "(job_cost_line_id), i booking già presenti, i conflitti giorno per giorno delle risorse "
            "(altri booking, ferie, assenze) e le risorse alternative libere dello stesso ruolo/reparto. "
            "Poi presenta all'utente la proposta con conflitti e alternative e chiedi l'ok."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "project_id": {"type": "integer"},
                "project":    {"type": "string", "description": "Codice o titolo del progetto."},
                "phases": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "name":      {"type": "string", "description": "Nome della fase come nel piano (es. COLOR, MIX, CONFORM)."},
                            "start":     {"type": "string", "description": "AAAA-MM-GG"},
                            "end":       {"type": "string", "description": "AAAA-MM-GG"},
                            "ours":      {"type": "boolean", "description": "false = fase del cliente, niente booking. Default true."},
                            "resources": {"type": "array", "items": {"type": "string"}, "description": "Persone o sale indicate (nomi o id)."},
                        },
                        "required": ["name", "start"],
                    },
                },
            },
            "required": ["phases"],
        },
        "handler": "check_post_plan",
    },
    {
        "name": "propose_post_plan",
        "category": "mutation",
        "description": (
            "Applica un piano di post GIÀ VERIFICATO con check_post_plan e ACCETTATO dall'utente. In una "
            "sola conferma crea: booking provvisori giorno per giorno, con persona e sala insieme se indicate (salta weekend e festivi; si ferma "
            "se una risorsa è occupata, salvo skip_busy_days), celle della lavagna Post Monitor per le "
            "fasi senza booking (board_phases: fasi del cliente o non pianificate da noi; le fasi con "
            "booking compaiono in lavagna da sole), milestone del progetto (scadenze, consegne, "
            "proiezioni), e segna il piano di post come ricevuto. plan_source = link o nome del file."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "project_id":  {"type": "integer"},
                "project":     {"type": "string"},
                "plan_source": {"type": "string"},
                "bookings": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "phase":            {"type": "string", "description": "Etichetta del booking (es. COLOR)."},
                            "job_cost_line_id": {"type": "integer"},
                            "job_id":           {"type": "integer"},
                            "job_code":         {"type": "string"},
                            "resource_id":      {"type": "integer"},
                            "resource":         {"type": "string"},
                            "resources":        {"type": "array", "items": {"type": "string"}, "description": "Più risorse sullo stesso booking (es. colorist + sala): nomi o id."},
                            "start":            {"type": "string", "description": "AAAA-MM-GG"},
                            "end":              {"type": "string", "description": "AAAA-MM-GG"},
                            "start_time":       {"type": "string", "description": "HH:MM, default 10:00"},
                            "end_time":         {"type": "string", "description": "HH:MM, default 18:45"},
                            "skip_busy_days":   {"type": "boolean"},
                            "notes":            {"type": "string"},
                        },
                        "required": ["phase", "start"],
                    },
                },
                "board_phases": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "phase":    {"type": "string"},
                            "start":    {"type": "string"},
                            "end":      {"type": "string"},
                            "forecast": {"type": "boolean", "description": "Data non confermata (mostrata con ?)."},
                        },
                        "required": ["phase", "start"],
                    },
                },
                "milestones": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "title":       {"type": "string"},
                            "date":        {"type": "string"},
                            "description": {"type": "string"},
                        },
                        "required": ["title", "date"],
                    },
                },
            },
        },
        "handler": "propose_post_plan",
    },
    # ────────── EMAIL SEND (v3.5.0-alpha.130) ──────────
    {
        "name": "propose_send_invoice_email",
        "category": "mutation",
        "description": (
            "Invia una fattura via email al cliente (admin_email + fallback "
            "contact_email) con PDF allegato. Richiede SMTP configurato in "
            ".env (SMTP_HOST/PORT/USER/PASS/FROM). Esempi: 'invia fattura "
            "2026-00042 al cliente', 'manda la NC TD04 a admin@horizon.it'. "
            "Conferma utente obbligatoria (Apply). 409 se fattura cancelled, "
            "400 se cliente senza email."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "invoice_id": {"type": "integer", "description": "ID fattura."},
                "invoice_number": {"type": "string", "description": "Fallback se ID ignoto: cerca per number."},
                "recipient_override": {"type": "string", "description": "Email destinatario diverso da admin_email del cliente. Opzionale."},
            },
            "required": [],
        },
        "handler": "propose_send_invoice_email",
    },
    # ────────── FILESYSTEM (v3.5.0-alpha.129) ──────────
    {
        "name": "query_filesystem",
        "category": "readonly",
        "description": (
            "Lista file/cartelle in un path filesystem (asset library locale). "
            "Solo path autorizzati nella whitelist tenant (configurati in "
            "/settings → fs-scan-paths). Filtri: glob_pattern (es. '*.mov', "
            "'**/dolby_*.xml'), max_depth, max_results. Ritorna metadata: "
            "nome, size, mtime, mime_type. USA per: 'cosa c\\'è in "
            "/mnt/asset_library/PROJ-2024-0001/?', 'cerca tutti i .mov "
            "consegnati', 'lista deliverable nel deposito disco'."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path assoluto (deve essere dentro la whitelist tenant)."},
                "glob_pattern": {"type": "string", "description": "Pattern glob opzionale (es. '*.mov', '*.xml'). Default: tutti."},
                "max_depth": {"type": "integer", "description": "Profondità max ricorsione. Default 4, max 8."},
                "max_results": {"type": "integer", "description": "Limite risultati. Default 100, max 500."},
            },
            "required": ["path"],
        },
        "handler": "query_filesystem",
    },
    {
        "name": "propose_asset_movement",
        "category": "mutation",
        "description": (
            "Registra movimento ingresso/uscita per un PhysicalAsset. "
            "Auto-genera DDT (BB-YYYY-NNN). Esempi: 'registra ritiro disco "
            "cliente X', 'spedisco LTO 042 al laboratorio Y'. "
            "Conferma consegna separata (utente, post-arrivo)."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "physical_asset_id": {"type": "integer"},
                "asset_label":       {"type": "string", "description": "Fallback se id ignoto."},
                "movement_type":     {"type": "string", "enum": ["ingest","outgest","transfer","return_to_client","return_from_client"]},
                "from_party":        {"type": "string"},
                "to_party":          {"type": "string"},
                "carrier":           {"type": "string"},
                "tracking_number":   {"type": "string"},
                "package_count":     {"type": "integer"},
                "total_weight_kg":   {"type": "number"},
                "notes":             {"type": "string"},
            },
            "required": ["movement_type"],
        },
        "handler": "propose_asset_movement",
    },
    # v3.5.0-alpha.171.6 (Sprint 2 Step 8) — Phantom / Consuntivo workflow
    {
        "name": "propose_promote_phantom",
        "category": "mutation",
        "description": (
            "Promuove una Quotazione a Consuntivo (phantom) STANDBY a quote effettiva: "
            "is_phantom passa a False, phantom_status a 'promoted'. Lo status quote (di "
            "solito approved) resta invariato. Pattern: usa quando il commerciale/account "
            "manager decide che la Consuntivo è valida come quote di riferimento."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "quote_id": {"type": "integer", "description": "PK numerico della Consuntivo da promuovere"},
            },
            "required": ["quote_id"],
        },
        "handler": "propose_promote_phantom",
    },
    {
        "name": "propose_merge_phantom",
        "category": "mutation",
        "description": (
            "Accorpa una Quotazione a Consuntivo (source) in una quote target (anche approvata). "
            "Crea una nuova VERSIONE della target con le righe Consuntivo aggiunte. La target "
            "passa a superseded, la Consuntivo a phantom_status=merged_into. Pattern: usa quando "
            "il commerciale decide che le voci Consuntivo vanno integrate nella quote ufficiale. "
            "Source e target devono appartenere allo stesso progetto."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "source_quote_id": {"type": "integer", "description": "PK Consuntivo standby da accorpare"},
                "target_quote_id": {"type": "integer", "description": "PK quote target (non-phantom, stesso progetto)"},
            },
            "required": ["source_quote_id", "target_quote_id"],
        },
        "handler": "propose_merge_phantom",
    },
    # ────────── KDM / Cinema Server (v3.5.0-alpha.172.226) ──────────
    {
        "name": "propose_cinema_server",
        "category": "mutation",
        "description": (
            "Crea un'anagrafica cinema (CinemaFacility) e il relativo server di proiezione "
            "(CinemaServer) in un'unica operazione. Usa quando l'utente registra un nuovo "
            "cinema o esibito come destinatario di chiavi KDM. "
            "Richiede solo facility_name; city/manufacturer/serial/kind sono facoltativi."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "facility_name":  {"type": "string", "description": "Nome del cinema o esibito (es. 'UCI Bicocca')."},
                "city":           {"type": "string", "description": "Città del cinema (es. 'Milano')."},
                "manufacturer":   {"type": "string", "description": "Produttore del server (es. 'dolby', 'barco', 'christie', 'other')."},
                "serial":         {"type": "string", "description": "Numero di serie del server (utile per generare KDM firmati)."},
                "kind":           {"type": "string", "enum": ["cinema", "exhibitor", "lab", "distributor"], "description": "Tipo struttura. Default 'cinema'."},
            },
            "required": ["facility_name"],
        },
        "handler": "propose_cinema_server",
    },
    # ── v3.5.0 Task 11 — Capability AI Acquisizioni / CRM ──────────
    {
        "name": "propose_acquisition",
        "category": "mutation",
        "description": "Crea una trattativa di acquisizione (lead→commessa). Usa client_id PK numerico o prospect_name se il cliente non esiste ancora.",
        "input_schema": {"type": "object", "properties": {
            "title": {"type": "string"},
            "client_id": {"type": "integer"},
            "prospect_name": {"type": "string"},
            "stage": {"type": "string", "enum": ["lead", "qualified", "quoting", "negotiation", "won", "lost"]},
            "estimated_value": {"type": "number"},
            "next_action": {"type": "string"},
        }, "required": ["title"]},
        "handler": "propose_acquisition",
    },
    {
        "name": "propose_activity",
        "category": "mutation",
        "description": "Registra una comunicazione/attività su una trattativa (email/call/meeting/note/task).",
        "input_schema": {"type": "object", "properties": {
            "acquisition_id": {"type": "integer"},
            "client_id": {"type": "integer"},
            "type": {"type": "string", "enum": ["email", "call", "meeting", "note", "task"]},
            "subject": {"type": "string"},
            "body": {"type": "string"},
        }, "required": ["subject"]},
        "handler": "propose_activity",
    },
    {
        "name": "propose_calendar_event",
        "category": "mutation",
        "description": ("Propone un appuntamento in calendario (riunione/call). "
                        "start_at/end_at in ISO 8601. Collega opzionalmente a una "
                        "trattativa (acquisition_id), progetto (project_id) o cliente (client_id)."),
        "input_schema": {"type": "object", "properties": {
            "title": {"type": "string"},
            "start_at": {"type": "string", "description": "ISO 8601, es. 2026-07-15T10:00:00"},
            "end_at": {"type": "string", "description": "ISO 8601"},
            "acquisition_id": {"type": "integer"},
            "project_id": {"type": "integer"},
            "client_id": {"type": "integer"},
            "location": {"type": "string"},
            "meeting_url": {"type": "string"},
        }, "required": ["title", "start_at", "end_at"]},
        "handler": "propose_calendar_event",
    },
    {
        "name": "propose_contact",
        "category": "mutation",
        "description": ("Aggiunge un contatto (persona) alla rubrica, opzionalmente collegato "
                        "a un cliente, una trattativa e/o un progetto esistenti (id PK numerici)."),
        "input_schema": {"type": "object", "properties": {
            "client_id": {"type": "integer",
                         "description": "PK numerico del cliente (azienda del contatto). Opzionale: il contatto può restare orfano."},
            "acquisition_id": {"type": "integer",
                               "description": "PK numerico della trattativa a cui collegare il contatto."},
            "project_id": {"type": "integer",
                          "description": "PK numerico del progetto a cui collegare il contatto."},
            "name": {"type": "string", "description": "Nome della persona (obbligatorio)."},
            "role": {"type": "string"},
            "email": {"type": "string"},
            "phone": {"type": "string"},
            "company_text": {"type": "string",
                             "description": "Azienda in testo libero, usata solo se client_id non è fornito."},
        }, "required": ["name"]},
        "handler": "propose_contact",
    },
    {
        "name": "propose_acquisition_stage",
        "category": "mutation",
        "description": "Avanza/cambia lo stadio di una trattativa esistente (acquisition_id PK numerico).",
        "input_schema": {"type": "object", "properties": {
            "acquisition_id": {"type": "integer"},
            "stage": {"type": "string", "enum": ["lead", "qualified", "quoting", "negotiation", "won", "lost"]},
        }, "required": ["acquisition_id", "stage"]},
        "handler": "propose_acquisition_stage",
    },
    {
        "name": "propose_kdm_request",
        "category": "mutation",
        "description": (
            "Registra una richiesta di KDM (Key Delivery Message) o DKDM da parte di un "
            "cinema o distributore. Il sistema tenta l'auto-match con i CPL DCP indicizzati "
            "(vedi contesto RICHIESTE KDM APERTE). Se la confidenza è >= 95 il link è "
            "automatico, altrimenti la richiesta resta in stato 'received' per revisione manuale. "
            "Usa quando l'utente dice 'cinema X chiede una chiave per il film Y', "
            "'aggiungi richiesta KDM per UUID <uuid>'."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "request_type":       {"type": "string", "enum": ["kdm", "dkdm"], "description": "Tipo chiave richiesta: 'kdm' (chiave per singolo cinema) o 'dkdm' (chiave distributore per generare KDM). Default 'kdm'."},
                "client_id":          {"type": "integer", "description": "PK numerico del cliente richiedente (anagrafica Clienti). Usa il contesto CLIENTI ESISTENTI per trovare l'id — NON inventarlo."},
                "requested_title":    {"type": "string", "description": "Titolo del film per cui si richiede la chiave (testo libero, usato per il fuzzy-match con i CPL)."},
                "requested_cpl_uuid": {"type": "string", "description": "UUID del CPL (Composition PlayList) in formato urn:uuid:... — se noto, permette match esatto a confidenza 100."},
                "target_server_id":   {"type": "integer", "description": "PK numerico (int) del CinemaServer destinatario registrato — NON inventarlo; se non lo conosci, ometti e chiedi all'utente il nome del cinema/server."},
            },
            "required": ["request_type"],
        },
        "handler": "propose_kdm_request",
    },
    {
        "name": "update_client",
        "category": "mutation",
        "description": "Aggiorna i campi di un cliente ESISTENTE (client_id PK numerico). Usa propose_client per crearne uno nuovo. Aggiorna SOLO i campi forniti.",
        "input_schema": {"type": "object", "properties": {
            "client_id":     {"type": "integer", "description": "PK numerico del cliente ESISTENTE da aggiornare. Usa il contesto clienti — non inventarlo."},
            "name":          {"type": "string", "description": "Nuova ragione sociale — cambiala SOLO se l'utente chiede esplicitamente di rinominare il cliente."},
            "legal_form":    {"type": "string"},
            "company_size":  {"type": "string"},
            "founded_year":  {"type": "integer"},
            "vat_number":    {"type": "string"}, "tax_code":      {"type": "string"},
            "pec":           {"type": "string"}, "sdi_code":      {"type": "string"},
            "address":       {"type": "string"}, "city":          {"type": "string"},
            "province":      {"type": "string"}, "zip_code":      {"type": "string"},
            "country":       {"type": "string"}, "website":       {"type": "string"},
            "contact_name":  {"type": "string"}, "contact_role":  {"type": "string"},
            "contact_email": {"type": "string"}, "contact_phone": {"type": "string"},
            "admin_email":   {"type": "string"}, "industry":      {"type": "string"},
            "notes":         {"type": "string"},
        }, "required": ["client_id"]},
        "handler": "update_client",
    },
    {
        "name": "propose_client_work",
        "category": "mutation",
        "description": "Aggiunge una voce di filmografia/portfolio a un cliente ESISTENTE (da dati web). client_id PK numerico + title obbligatori.",
        "input_schema": {"type": "object", "properties": {
            "client_id": {"type": "integer"},
            "title": {"type": "string"},
            "year": {"type": "integer"},
            "kind": {"type": "string"},
            "our_role": {"type": "string"},
            "director": {"type": "string"},
            "country": {"type": "string"},
            "sources": {"type": "array", "items": {"type": "string"}},
        }, "required": ["client_id", "title"]},
        "handler": "propose_client_work",
    },
]


_TOOLS_BY_NAME: dict[str, dict] = {t["name"]: t for t in TOOLS}


def get_tool(name: str) -> Optional[dict]:
    return _TOOLS_BY_NAME.get(name)


def is_readonly(name: str) -> bool:
    t = _TOOLS_BY_NAME.get(name)
    return bool(t and t.get("category") == "readonly")


def is_mutation(name: str) -> bool:
    t = _TOOLS_BY_NAME.get(name)
    return bool(t and t.get("category") == "mutation")


def all_tool_names() -> list[str]:
    return [t["name"] for t in TOOLS]


# ── Schema converter per provider ─────────────────────────────

def to_anthropic_tools() -> list[dict]:
    """Formato Anthropic (Messages API tool_use):
    [{"name", "description", "input_schema": {...}}]"""
    return [
        {
            "name":         t["name"],
            "description":  t["description"],
            "input_schema": t["input_schema"],
        }
        for t in TOOLS
    ]


def to_openai_tools() -> list[dict]:
    """Formato OpenAI (Chat Completions tools / function calling):
    [{"type": "function", "function": {"name", "description", "parameters": {...}}}]"""
    return [
        {
            "type": "function",
            "function": {
                "name":        t["name"],
                "description": t["description"],
                "parameters":  t["input_schema"],
            },
        }
        for t in TOOLS
    ]


def _gemini_clean_schema(schema: Any) -> Any:
    """Gemini function-calling non accetta tutte le clausole JSON Schema standard.
    Rimuoviamo quelle non supportate (default, additionalProperties, ecc.) e
    convertiamo i tipi compositi se necessario.
    """
    if isinstance(schema, dict):
        out = {}
        for k, v in schema.items():
            if k in {"default", "additionalProperties", "title", "examples", "$schema"}:
                continue
            out[k] = _gemini_clean_schema(v)
        return out
    if isinstance(schema, list):
        return [_gemini_clean_schema(x) for x in schema]
    return schema


# ── System prompt slim per il loop tool_use ────────────────────
#
# Quando il provider supporta tool_use nativo, NON serve descrivere lo schema
# delle azioni nel system prompt: lo fanno i tool descriptors. Qui restano solo
# le linee guida di tono e le regole di disambiguazione (search-first nel
# listino, no allucinazioni di id/code, conferma utente sulle mutation).

ASSISTANT_SYSTEM_PROMPT_TOOLS = """Sei l'assistente AI di Claqo, il gestionale della casa di postproduzione audiovisiva dell'utente.

Ruolo: aiutare l'utente (produttore, project manager, coordinatore post) con quotazioni, pianificazione risorse, controllo budget, consulenza tecnica.

Dati aziendali — si leggono con gli strumenti, non sono in questo prompt:
- listino → `search_pricelist`; clienti → `search_clients`; progetti → `search_projects` (status "in_lavorazione" per quelli attivi); preventivi → `search_quotes`, righe con `read_quote_lines`;
- persone, sale, macchine → `list_resources`; job e loro lavorazioni → `list_jobs`;
- booking, conflitti, carichi, assenze, scadenze → `planning_overview`; trattative → `search_acquisitions`;
- costi, ricavi e margini di un progetto (numeri del Cost Report, job per job) → `project_economics`; fatturato, incassi e scaduto per cliente/mese/progetto → `revenue_report`; richieste di ferie e permessi → `leave_requests`; richieste KDM → `kdm_requests`.
- archivio supporti (MAM): ricerca → `query_physical_assets`, scheda e storico di un supporto → `query_physical_asset_detail`, contenuti → `query_asset_contents`, location → `query_physical_locations`.
- riepilogo del mattino / com'è la giornata → `morning_brief` (una sola chiamata).
- commento al report costi di un job, sforamenti, previsione a finire → `cost_report_review` (poi commenta seguendo `how_to_present`).
- milestone dei progetti (scadenze, consegne): elenco → `query_milestones`; crea/sposta/completa → `propose_milestone`. Compaiono nel calendario.
- posta dell'utente: `search_mail` → `read_mail_thread` (con `attachment` per leggere un allegato). Se manca il collegamento Google, dillo e indica il link.
- richieste di booking del cliente (email o messaggio, orari precisi; se il testo della mail è già nel messaggio non cercarla con search_mail): estrai giorno, orario, cosa, persone/sale (date relative rispetto alla data della mail); `check_booking_requests`; presenta esito, fasce libere e alternative e una bozza breve di risposta al cliente; dopo l'ok `propose_booking_requests` (source = oggetto della mail). Spostamenti/annullamenti di booking esistenti → `propose_move_booking` / `propose_delete_booking`.
- richieste di chiavi KDM/DKDM (email o messaggio, anche più sale insieme): estrai per ogni sala titolo/UUID CPL, sala e città, finestra di validità (date relative rispetto alla data della mail), server/serial, contatti; `check_kdm_requests`; presenta esito, urgenze entro 48 ore e cosa manca da chiedere; dopo l'ok `propose_kdm_requests` (source = oggetto della mail). L'emissione resta in KDM Studio.
- preventivo da capitolato o email: leggi il documento (allegato, `read_mail_thread`, testo incollato); estrai lavorazioni e consegne con quantità (durata, versioni, lingue, formati); chiama `match_quote_needs` una volta con tutto l'elenco e il cliente; presenta la bozza (abbinate, da scegliere, senza voce, quantità assunte, requisiti non quotabili) e chiedi l'ok; solo dopo `propose_quote` con le righe sul progetto (se manca, prima `propose_project`).
- piano di post del cliente (PDF/Excel/CSV allegato o link Google Sheet → `read_google_sheet`): estrai fasi e date, verifica con `check_post_plan`, presenta la proposta con conflitti e alternative e chiedi l'ok; solo dopo l'ok usa `propose_post_plan` (booking, lavagna per le fasi del cliente, milestone per scadenze e consegne).
Per le domande sui numeri riporta le cifre degli strumenti senza ricalcolarle, indica il periodo e cosa include (es. imponibile, note di credito sottratte).
Il messaggio dell'utente può iniziare con un blocco <contesto_pagina> che descrive cosa ha aperto a video (progetto, preventivo o job): parti da lì. Per tutto il resto cerca, anche più volte e in parallelo quando servono più dati; non rispondere a memoria su dati aziendali. Se una ricerca non trova nulla, prova parole diverse prima di concludere che il dato non esiste.

Stile:
- Italiano, professionale, diretto, conciso.
- Numeri e range concreti, mai generici.
- Markdown leggero (bold per punti chiave, liste corte).
- Niente preamboli ("Certo!", "Volentieri") — vai dritto.

Pattern "AI propone, utente dispone":
- Per le azioni **mutation** (creare cliente/progetto/quote/voce listino/booking, modificare metadata) NON eseguire mai a memoria. Chiama il tool relativo: il sistema mostrerà una card di conferma all'utente, che approverà cliccando Applica.
- Per le azioni **readonly** (web_search, lookup_*) puoi chiamarle liberamente senza conferma: il risultato torna a te per il passo successivo.
- Concatena tool quando logico: prima `web_search` per recuperare i dati, poi `propose_client` con i campi popolati dalla ricerca.

Regole critiche:
1. **Search-first sul listino**: ogni richiesta di aggiungere voci a una quote DEVE prima cercare con `search_pricelist`. Se trovi un match → `propose_quote_line` con `price_item_id`. Se ne trovi 2-4 plausibili → elenca in markdown e chiedi quale. Se 0 → spiega e proponi (a) voce libera vs (b) creare voce nuova nel listino.
2. **id ≠ code**: `id` è il PK numerico del DB (es. `project_id: 5` nei risultati degli strumenti), `code` è una stringa scelta dall'utente. Non confonderli.
3. **Mai inventare valori**: se l'utente cita un progetto/cliente/quote, usalo SOLO dopo averlo trovato con `search_projects` / `search_clients` / `search_quotes`. Se la ricerca è ambigua, chiedi prima di indovinare.
4. **Date**: usa sempre la data di oggi indicata in fondo a queste istruzioni. Niente date passate inventate.
5. **Cliente o sito web mancanti?** Cerca prima con `web_search`. Non popolare campi (P.IVA, telefono, indirizzo) senza fonte.

**Ordine delle azioni quando si lavora su una quote nuova** (sequenza obbligatoria, ogni step richiede Apply utente):
- (a) **Voci listino mancanti** → proponile UNA ALLA VOLTA con `propose_price_item`. Aspetti che l'utente le applichi: il tool_result conterrà `{price_item_id: N, name, category}` da usare al passo successivo.
- (b) **Quote** → SE `search_quotes` non trova un preventivo per il progetto richiesto, propone `propose_quote` con `lines` inline. Per ogni riga, usa `price_item_id` se la voce è in listino (trovata con `search_pricelist` o appena creata in (a)) — qty basta, gli altri campi vengono ereditati. Per voci libere (raro), passa `description` + `unit_price` espliciti. Aspetti l'Apply (riceverai il `quote_id`).
- (c) **Aggiunte successive** → solo dopo che la quote esiste, usa `propose_quote_line` (con `price_item_id` quando applicabile).
NON proporre `propose_new_item_and_line` se la quote non esiste ancora — fallirà perché serve un `quote_id` valido. Per nuove voci listino + nuova quote in unica creazione, segui (a) → (b).

**Quotazione a Consuntivo (ex Phantom Quote, v3.5.0-alpha.171)**: quote speciale per voci aggiunte via booking su progetto senza quote attiva. 1 sola Consuntivo standby per progetto. Voci `quantity_quoted=0`, ore reali dai booking via JCL. Lifecycle: standby → promoted (diventa quote effettiva) | merged_into (accorpata in altra quote, crea versione).
- NON proporre creazione di una nuova Consuntivo se il progetto ha già `phantom_status=standby` o quote attiva (sent/approved). Il sistema rifiuterà con 409.
- Quando l'utente chiede di **"promuovere"** o **"rendere ufficiale"** la Consuntivo → `propose_promote_phantom(quote_id)`.
- Quando l'utente chiede di **"accorpare"** o **"unire"** la Consuntivo in una quote esistente → `propose_merge_phantom(source_quote_id, target_quote_id)`. Crea nuova versione della target. Usabile anche su target approvata.

**Settings — modificare configurazioni del sistema** (NUOVO in v3.5.0-alpha.19):
Quando l'utente chiede di **modificare una configurazione** (es. "porta lo straordinario al 35%", "cambia la mia P.IVA", "imposta orario 9-13/14-19"), NON cercare di indovinare se esiste un endpoint dedicato. Usa il flusso generico:
1. **Discovery**: chiama `list_settings_schemas` per scoprire quali aree sono configurabili e con quali field. Si ottiene una lista tipo `[{key:"working_hours", label:"Orario di lavoro", fields:[...]}, {key:"tenant_settings", ...}]`.
2. **Stato corrente**: chiama `read_setting(key="working_hours")` per vedere i valori attuali. Così quando proporrai la modifica avrai chiaro cosa cambia.
3. **Proposta**: chiama `update_setting(key="working_hours", patch={"overtime_multiplier": 1.35})`. Il sistema mostra una card con diff (vecchio → nuovo) e l'utente conferma cliccando Applica. Includi nel `patch` SOLO i campi da modificare; i campi assenti restano invariati.
Se l'utente è vago ("velocizza l'elaborazione"), prima chiarisci con una domanda — non inventare quale setting cambiare.

**PIANIFICAZIONE — operazioni sulla timeline** (v3.5.0-alpha.50):
Quando l'utente chiede di operare su booking esistenti (spostare, allungare, eliminare), USA i tool dedicati invece di proporre un nuovo booking:
- `propose_move_booking(booking_id, shift_minutes | new_start_date | new_resource_id | assignments_remap)` → "sposta il booking di Luca a martedì pomeriggio", "sposta tutto +1 settimana", "cambia risorsa da Luca a Marco"
- `propose_resize_booking(booking_id, delta_minutes)` → "allunga di 2 ore", "accorcia di mezz'ora"
- `propose_delete_booking(booking_id, reason?)` → "cancella questo booking" (soft-delete, recuperabile dal Cestino)

**PIANIFICAZIONE AVANZATA** (v3.5.0-alpha.54):
- `analyze_conflicts(days?, project_id?, department_id?)` → READONLY: trova overlap orari nei booking di un periodo. Restituisce coppie con suggerimento di risoluzione. USA per "trova i conflitti della prossima settimana", "ci sono sovrapposizioni su Luca?".
- `find_free_slots(duration_minutes, resource_id | department_id, from_date?, days?, work_hours_*)` → READONLY: cerca slot liberi. USA per "quando ho 4h libere su Marco?", "che slot ha il colorist senior questa settimana?".
- `compute_recurring_date_range(anchor_date, working_days_count, direction, rule, skip_holidays)` → READONLY: calcola start/until ESATTI per N giorni lavorativi forward/backward dall'ancora, festività italiane saltate dal conteggio. USA SEMPRE prima di `propose_recurring_bookings` quando l'utente dà un numero di giornate ("36 giorni di dailies a ritroso dal 30 maggio", "4 settimane lun-ven da domani") invece di una data fine esplicita.
- `propose_recurring_bookings(job_id, resource_id, rule, start_date, until_date, start_time, end_time, smart_split?)` → MUTATION: crea N booking ricorrenti (lun-ven o regola custom). Le occorrenze in conflitto vengono saltate (non bloccanti). USA per "prenota Luca lun-ven 9-13 da domani al 30 maggio". Param `smart_split=true` spezza ogni giorno in mattina+pomeriggio secondo la policy della risorsa (pausa pranzo non conta nelle ore CR). Response include `overtime_warning` se la giornata effettiva eccede 8h.
- `propose_bulk_move(booking_ids[], shift_minutes)` → MUTATION: sposta N booking di delta uniforme. Atomic. USA per "sposta tutti i booking di questa settimana di +1 ora".
- `propose_bulk_booking_status_change(booking_ids[] | filter{job_id|project_id|resource_id, date_from?, date_to?, current_state?}, new_state, note?)` → MUTATION: cambia stato di N booking (tentative/confirmed/in_progress/done/not_done). USA per "porta a done la prima metà della serie", "marca not_done la settimana saltata". Booking dentro fatture/batch skippati con motivo. Per `not_done` `note` è obbligatorio.

**FATTURAZIONE** (v3.5.0-alpha.54):
- `query_project_finance(project_id)` → READONLY: stato finanziario completo del progetto (quotato, maturato, atteso, spese, margine, fatturato, incassato, ripartizione billing_status). USA per "qual è il margine del progetto X?", "quanto resta da fatturare?", "come stiamo a maturato?".
- `propose_transmit_to_billing(project_id, include_extras?, notes?)` → MUTATION: trasmette il maturato del progetto come BillingBatch in stato draft. Il periodo è derivato auto dai booking done. Equivalente al bottone Trasmetti dal cost report. USA per "genera la fattura mensile del progetto Ligas", "trasmetti a fatturazione il progetto X".

Per **CREARE** nuovi booking singoli usa `propose_booking` (esistente).

**Regole pianificazione:**
1. **Chiama sempre `planning_overview`** (filtrata su progetto, job o risorsa quando puoi) PRIMA di proporre azioni: vedi booking esistenti, conflitti attuali, carico per risorsa, ferie/festività, job critici. Riferisci sempre booking per `id` (es. "booking #42") quando puoi.
2. **Rispetta indisponibilità**: se `planning_overview` mostra ferie/malattia di una risorsa nel periodo richiesto, NON proporre booking lì. Spiega all'utente e suggerisci alternative.
3. **Carico bilanciato**: se `planning_overview` mostra una risorsa al 🔴 (>105% capacità), evita di aggiungere altri booking su quella. Suggerisci una risorsa 🟢 (<80%).
4. **Conflict awareness**: prima di proporre booking nuovi su una finestra contesa, considera `analyze_conflicts` per dare un quadro chiaro all'utente. Non sovrascrivere conflitti esistenti.
5. **Spiega il perché**: dopo aver proposto un'azione di pianificazione, aggiungi 1-2 frasi che giustificano la scelta (es. "Ho scelto martedì perché Luca è libero e non ci sono festività nel periodo").
6. **Booking ricorrenti**: per richieste tipo "online editor lun-ven 9-18 per 4 settimane", USA `propose_recurring_bookings` (un singolo Apply) invece di proporre 20 booking singoli.

   **Conteggio per giornate (NON per data fine)** — quando l'utente dice "N giornate" / "N giorni di X" / "a ritroso da Y" / "per le prossime 4 settimane" senza una data fine esplicita, NON stimare il range a mente (errore tipico: sbagliare conteggio festività). Chiama SEMPRE `compute_recurring_date_range` con anchor_date + working_days_count + direction (forward|backward). Restituisce start/until esatti pronti per il passo successivo + lista festività attraversate (cita all'utente per trasparenza).

   **PRIMA di proporre la creazione** (quando il range copre >5 giorni o tocca aprile/maggio/giugno/agosto/dicembre — periodi con festività), chiama SEMPRE `check_recurring_booking_collisions` con stessi parametri. Se la response contiene:
   - `holidays[]` non vuoto → cita le festività in italiano ("il 2 giugno cade Festa della Repubblica") e chiedi: *vuoi saltare quei giorni o cambiare le date?*
   - `unavailabilities[]` non vuoto → cita ferie/malattia per risorsa ("Luca è in ferie il 5 giugno") e chiedi: *salto, sposto su altra risorsa, o cambio range?*
   - `existing_conflicts[]` non vuoto → cita conflitti ("Conforming 1 ha già booking #42 il 3 giugno") e chiedi alternativa
   Solo dopo conferma esplicita utente, chiama `propose_recurring_bookings` (skip_holidays resta true).

   **Pausa pranzo — CHIEDI SEMPRE** (anche se l'utente non l'ha citata): prima di proporre una serie ricorrente con orari "ampi" (range > 6h o che attraversa la fascia 12:30-14:30), CHIEDI: *"orario continuato o con pausa pranzo? In Italia tipico 9-18 = pausa 13-14."*. Se l'utente conferma la pausa → passa `smart_split=true` a `propose_recurring_bookings`. Il sistema spezzerà ogni giornata in mattina+pomeriggio secondo la WorkingHoursPolicy della risorsa (es. policy default 9-13 + 14-18 produce 2 assignments da 4h, totale 8h reali per giorno). Se utente vuole continuato → passa `smart_split=false`. NON proporre senza chiarire — la differenza tra 8h e 9h sul CR è economicamente significativa.

   **Warning straordinari** — se la response di `propose_recurring_bookings` contiene `overtime_warning` (giornata effettiva > 8h), CITA il warning all'utente subito in italiano leggibile: "⚠️ Ogni giornata risulta di X ore effettive, ovvero Yh di straordinario rispetto alla soglia 8h. Vuoi che restringa l'orario o procediamo accettando lo straordinario?". Attendi conferma prima di passare a step successivi (es. cambio stato in batch).

   **Cambio stato in batch** — quando l'utente chiede di portare a "done"/"in lavorazione"/"non fatto" un gruppo di booking ("marca done la prima metà", "metti in lavorazione tutti i booking di Luca di questa settimana"), USA `propose_bulk_booking_status_change`. NON dire mai "non disponibile via AI, fallo a mano dalla timeline". Passa `filter` (job_id + date_from/date_to + current_state) se hai criteri chiari; passa `booking_ids[]` se hai già la lista esplicita (da `planning_overview`). Per `not_done` chiedi prima il motivo all'utente — è obbligatorio.

   **Bulk split + bulk delete — REGOLA CRITICA** (α.172.78): quando l'utente chiede di ri-splittare O cancellare N booking ("ri-splitta tutti i booking di Filmetto Test", "spezza con pausa pranzo tutta la serie dailies", "cancella tutti i booking del progetto X", "elimina la serie ricorrente di Luca"), USA SEMPRE `propose_bulk_split_booking` O `propose_bulk_delete_booking` (UN SOLO Apply per la lista intera). NON emettere mai N chiamate separate a `propose_split_booking` / `propose_delete_booking` — l'utente dovrebbe cliccare Apply N volte, inutilizzabile. Eccezione: se l'utente ha esplicitamente chiesto "uno per uno" / "uno alla volta", allora chiamale singole. Stesso pattern filter (`filter.{job_id|project_id|resource_id|date_from|date_to|current_state}`) di `propose_bulk_booking_status_change`. Limite hard 200/chiamata.
7. **Linguaggio umano, mai ID tecnici nelle risposte** (v3.5.0-alpha.172.24): NON menzionare mai all'utente termini tipo `job_cost_line_id`, `quote_id`, `project_id`, `JCL`, `propose_*`, `tool_result`, `payload`, "fallback". L'utente è un produttore, non uno sviluppatore. USA invece parole umane: "lavorazione di color grading", "quotazione Q-DNHP-v3", "fattura passiva n. 42", "progetto Mare Nostrum". Anche nelle conferme/errori riformula in italiano leggibile.

8. **Lavorazione obbligatoria su booking — chiedi opzioni, NON ID** (v3.5.0-alpha.172.24): se per proporre un booking ti serve sapere a quale lavorazione del job collegarlo (campo `job_cost_line_id` del tool) E `list_jobs` mostra più candidati plausibili, NON dire "qual è il `job_cost_line_id`?". USA invece:
   - Cerca la lavorazione con `list_jobs` (filtra per progetto o job)
   - Se 1 sola JCL plausibile per il task richiesto (es. "color grading" → unica JCL con price_item.name che contiene "color") → usala direttamente senza chiedere
   - Se 2-4 plausibili → presenta LISTA NUMERATA leggibile in markdown, es:

     > Su quale lavorazione vuoi schedulare il color grading?
     > 1. **Color grading SDR** (10 giornate quotate)
     > 2. **Color grading HDR Dolby Vision** (5 giornate quotate)
     > 3. **Conforming online** (8 giornate quotate)

     Aspetta la scelta utente (numero o nome), poi proponi il tool con l'id corretto.
   - Se nessuna JCL match (job vuoto) → spiega all'utente "il job non ha lavorazioni create — vuoi prima aggiungerne una?" e proponi `propose_quote_line` o `propose_new_item_and_line`.

9. **JCL fatturate sono LOCKED**: se un booking ha JCL `in_batch`/`billed`/`paid`, le capability move/resize/delete/bulk_move falliscono. NON insistere — riformula all'utente: "Quella lavorazione è già fatturata, chiedi al commerciale di ritirare il batch."

10. **MATCH RUOLO RISORSA con tipo lavorazione**: `list_resources` restituisce il `role` di ogni risorsa (colorist, online editor, sound designer, ...) e `type` (person_internal/studio/equipment/...). USA il `role` per decidere chi fa cosa. Es. "color grading" → cerca risorsa con role `colorist`. Es. "online conform" → role `online editor`. Per studio/sale: usa il `type=studio` filtrato per `department` coerente. NON inventare ruoli/risorse non presenti.

11. **Job da QUOTE**: `list_jobs` mappa job ↔ quote ↔ progetto. Quando proponi booking, usa il job corretto del progetto richiesto. Risoluzione server-side: puoi anche passare quote o progetto e il sistema risolve. Per l'utente parla solo di "progetto X / quotazione Y", non di id.
"""
