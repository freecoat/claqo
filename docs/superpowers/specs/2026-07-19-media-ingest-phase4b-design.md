# Media Library — Fase 4b: Nuova consegna da /media + Proposta extra billing — Design

> Estensione del flusso ingest Fase 4a (`docs/superpowers/plans/2026-07-18-media-library-ingest-phase4a.md`, mergiato `3f56c2b`). Fase 4a associa file già presenti su disco a una `JobDeliverable` **esistente**. Fase 4b aggiunge due capacità distinte ma correlate: creare una **nuova** consegna direttamente da `/media`, e segnalare un **extra da fatturare** senza che l'operatore metta un prezzo.

## Goal

L'operatore che sfoglia i file su disco in `/media` a volte trova materiale che non appartiene a nessuna consegna pianificata (es. un master aggiuntivo richiesto a voce dal cliente, non ancora tracciato in planning). Oggi deve uscire da `/media`, andare su `/jobs/{id}` → tab Planning → creare la consegna lì, poi tornare su `/media` per l'ingest. Fase 4b comprime questo flusso in un solo posto:

1. **Crea nuova consegna** direttamente dal modal ingest di `/media` (invece di doverla scegliere da un elenco di consegne esistenti) — la consegna nasce **reale e operativa da subito** (`status=planned`), con i file selezionati già collegati.
2. **Propone un extra da fatturare** collegato a quella consegna (o a un'altra consegna/job) — l'operatore scrive una nota e, se sa già che voce di listino userebbe, la suggerisce. **Non inserisce alcun importo.**
3. Chi decide il prezzo (finance/accounting) rivede la proposta in coda nel Cost Report, la **prezza** (quantità/unità/prezzo unitario) e la **applica** (crea una `JobCostLine` extra reale, che entra nel flusso di billing normale) oppure la **rifiuta** con motivo.

## Non-goal (scope escluso, YAGNI)

Deciso esplicitamente con Matteo — questi punti NON si affrontano in Fase 4b:

- **No auto-pricing AI**: nessuna proposta di prezzo generata da un modello. L'operatore segnala, un umano prezza.
- **No notifiche push**: la coda "Proposte extra" è **pull**: chi lavora il Cost Report la controlla quando ci va. Niente badge in tempo reale, niente email, niente toast cross-utente. (Un badge di conteggio nella UI del Cost Report stesso, popolato al caricamento pagina, è UI locale e non conta come notifica push — vedi Blocco C.)
- **No modifica/supersede di una proposta**: una `ExtraBillingProposal` una volta `applied` o `rejected` è terminale. Per correggere un errore (prezzo sbagliato, voce di listino sbagliata) si **rifiuta** la proposta esistente e se ne **ricrea** una nuova dal punto di ingest. Nessun endpoint di edit, nessuno stato intermedio.
- **Nessun tocco a `JCLBilledSlice` / billing batch**: l'unico effetto di un "Applica" è la creazione di una `JobCostLine` con `is_extra=True`, identica nella forma a quella creata da `POST /api/{job_id}/cost-lines` (`app/routers/jobs.py:354`). Da lì in poi la riga segue **esattamente** il flusso di billing esistente (batch, fatturazione, slice) — Fase 4b non aggiunge né modifica logica di billing.
- **Nessuna capability AI copilot** (`propose_*`): il flusso è manuale, operatore→finance, non passa dal copilot. Può essere aggiunto in una fase successiva se richiesto, ma non è nello scope corrente.
- **Nessuna UI di editing della consegna appena creata**: la nuova consegna nasce con i campi minimi (nome, natura, job). Per arricchirla (spec tecniche, resource, delivery template) l'operatore usa l'editor esistente in `/jobs/{id}` → Planning, che resta lo strumento primario per il dettaglio consegna.

## Architettura

Quattro componenti, in continuità diretta con Fase 4a:

1. **Estensione `app/services/media_ingest.py`**: nuova funzione `create_deliverable_and_ingest()` che, invece di richiedere un `deliverable_id` esistente, accetta i campi minimi per crearne una (nome, natura, job) e poi riusa la stessa pipeline di `ingest()` (validazione path, dedup Asset, `link_asset`). Nasce così una singola operazione "crea consegna + ingest" invece di due chiamate separate, per evitare stati intermedi (consegna creata ma senza file, o file orfani).
2. **Nuovo servizio `app/services/extra_billing.py`**: CRUD ridotto della coda `ExtraBillingProposal` — `create_proposal()` (operatore, da `/media` o volendo da altri punti futuri), `list_proposals()` (filtrabile per stato/job/tenant), `apply_proposal()` (finance: prezza e genera `JobCostLine`), `reject_proposal()` (finance: motivo obbligatorio).
3. **Router**: due endpoint nuovi in `app/routers/media.py` (`POST /media/api/deliverables` per creare la consegna, `POST /media/api/extra-proposals` per proporre l'extra — entrambi gate `manage_assets`) e tre endpoint nuovi in `app/routers/finance.py` (`GET /finance/api/extra-proposals`, `POST /finance/api/extra-proposals/{id}/apply`, `POST /finance/api/extra-proposals/{id}/reject` — gate `view_finance`, coerente con `can_view_finance()` già usato da `add_cost_line`).
4. **UI**: (a) toggle "Nuova consegna" nel modal ingest esistente di `/media` (`media_ingest.js`/`media_library.html`) con campo nota extra opzionale; (b) sezione "Proposte extra" nella pagina Cost Report (`app/templates/pages/cost_report.html`, dentro il dettaglio job esistente, accanto alla card `deliverables-card`) con form di prezzatura per riga.

### Perché un servizio nuovo (`extra_billing.py`) e non l'estensione di `AIAction`

`AIAction` (`app/models/models.py`, usata da `app/routers/ai.py`) è concettualmente accoppiata al copilot: nasce da un turno di conversazione AI, ha un payload JSON generico pensato per azioni eterogenee proposte dal modello, e il suo apply esegue codice dinamico basato sul tipo di capability. `ExtraBillingProposal` è invece un workflow umano-umano (operatore→finance) con campi tipizzati e stabili (job, nota, voce suggerita, stato). Sovrapporre i due significherebbe: (a) forzare `AIAction.payload_json` a portare campi che non sono mai stati proposti da un LLM, (b) legare l'audit di un workflow finance a una tabella pensata per l'audit del copilot, (c) rendere impossibile in futuro estendere `AIAction` senza toccare anche questo flusso. Matteo ha confermato la separazione: tabella dedicata.

### Perché non riusare `POST /api/{job_id}/deliverables` (jobs.py:861) per la creazione da /media

L'endpoint esistente `create_deliverable` ha gate `edit_planning_all` **o** `assign_resources` (jobs.py:889) — permessi di pianificazione. Il flusso Fase 4b deve restare dietro `manage_assets` (stesso gate di tutto `/media`), perché la creazione della consegna qui è motivata da un ritrovamento sul disco, non da un atto di planning. Riusare l'endpoint esistente comporterebbe rilassare il suo gate (rischio: chiunque abbia `manage_assets` ma non `edit_planning_all` potrebbe manipolare planning da `/media`, superficie non voluta) oppure duplicare l'endpoint con gate diverso (confusione su quale usare). La scelta è: **la logica di costruzione `JobDeliverable`** (istanziazione dei campi minimi: `tenant_id`, `job_id`, `name`, `nature`, `status=planned`) viene **replicata in forma ridotta** dentro `media_ingest.py` (solo i campi che servono al caso d'uso "trovato un file, serve una consegna al volo" — niente `delivery_template_id`, `quantity`, `spec_json`, ecc. che sono features di planning strutturato), non condivisa via import diretto della funzione router. I due punti di ingresso restano indipendenti e ciascuno ha il proprio gate coerente con l'intento dell'azione.

## Data model

### Nuova tabella `extra_billing_proposals`

```
ExtraBillingProposal
├── id                        PK
├── tenant_id                 FK tenants.id, default=1, index
├── job_id                    FK jobs.id, index
├── job_deliverable_id        FK job_deliverables.id, nullable, index
├── proposed_by_user_id       FK users.id
├── note                      Text, nullable
├── suggested_price_item_id   FK price_items.id, nullable
├── status                    SAEnum ExtraProposalStatus (proposed|applied|rejected), default=proposed, index
├── applied_cost_line_id      FK job_cost_lines.id, nullable — popolato SOLO all'apply
├── reviewed_by_user_id       FK users.id, nullable
├── reason                    Text, nullable — motivo del reject
├── created_at                DateTime, default=now_utc
└── reviewed_at                DateTime, nullable — popolato ad apply O reject
```

`job_deliverable_id` nullable perché l'operatore può segnalare un extra generico sul job (es. "serve un secondo giro di color, non tracciato ancora come consegna") senza legarlo a una `JobDeliverable` specifica. Quando la proposta nasce dal flusso "crea nuova consegna + ingest" di Fase 4b, `job_deliverable_id` è sempre popolato (si conosce la consegna appena creata).

Nessuna colonna per l'importo: coerente con "l'operatore segnala, finance prezza" — l'unico posto dove compaiono quantità/unità/prezzo è la `JobCostLine` generata dall'apply, non la proposta.

### Nuovo enum `ExtraProposalStatus`

```python
class ExtraProposalStatus(str, enum.Enum):
    proposed = "proposed"
    applied = "applied"
    rejected = "rejected"
```

Nessuna transizione oltre `proposed → applied` e `proposed → rejected` (terminali, vedi Non-goal "no supersede").

## Data flow

```
Operatore (/media, gate manage_assets)
  │
  ├─ [A] Ingest su consegna ESISTENTE (Fase 4a, invariato)
  │
  └─ [B] Toggle "Nuova consegna" nel modal ingest:
         0. Seleziona il JOB di destinazione (progetto → job, riuso di
            GET /media/api/filters che ritorna già projects+jobs — nessun
            nuovo endpoint picker)
         1. Compila nome + natura (digital/physical) invece di scegliere da elenco
         2. Seleziona i file da associare (come in 4a)
         3. POST /media/api/deliverables → crea JobDeliverable(status=planned) + ingest()
            in UNA transazione (nessuno stato intermedio: se l'ingest fallisce,
            rollback anche della consegna appena creata — vedi Error handling)
         4. Opzionale: checkbox "Segnala extra da fatturare" nello stesso modal
            → nota libera + select "voce di listino suggerita" (opzionale, dal
            listino attivo del tenant, stesso pattern search-first del copilot)
            → POST /media/api/extra-proposals (job_deliverable_id = consegna appena creata)
            → ExtraBillingProposal(status=proposed), NESSUN importo

Finance/accounting (Cost Report, gate view_finance)
  │
  └─ Sezione "Proposte extra" nel dettaglio job:
         1. Vede le proposte status=proposed del job (nota, chi le ha fatte, quando,
            voce suggerita se presente)
         2. Per ciascuna, sceglie:
            a. APPLICA: compila quantità + unità + prezzo unitario (precompilati
               dalla voce di listino suggerita se presente, editabili) →
               POST /finance/api/extra-proposals/{id}/apply →
               crea JobCostLine(is_extra=True, quote_line_id=NULL,
                                quantity_quoted=0, total_quoted=0,
                                total_expected=qty*unit_price) →
               proposal.status=applied, applied_cost_line_id=<nuova JCL>,
               reviewed_by_user_id=<finance user>, reviewed_at=now
               → la JCL entra nel Cost Report normale, poi nel flusso di
               billing esistente (batch → fattura), NESSUNA differenza
               rispetto a un extra creato manualmente con add_cost_line
            b. RIFIUTA: motivo obbligatorio →
               POST /finance/api/extra-proposals/{id}/reject →
               proposal.status=rejected, reason=<motivo>,
               reviewed_by_user_id, reviewed_at=now
               (per far valere l'extra, l'operatore ne ricrea una nuova da /media)
```

## RBAC

| Azione | Permesso | Rationale |
|---|---|---|
| Creare nuova consegna da `/media` (+ ingest) | `manage_assets` | Stesso gate di tutto `/media` — concessione deliberata: la consegna è un record operativo (planned + file collegati), non un movimento di denaro. `manager`/`producer` lo hanno già (`rbac.py:172,193`); `accounting` no (coerente: accounting non crea consegne). |
| Creare proposta extra (`POST /media/api/extra-proposals`) | `manage_assets` | Stesso attore del punto sopra — l'operatore che trova il file è lo stesso che segnala l'extra. |
| Listare proposte (`GET /finance/api/extra-proposals`) | `view_finance` | Sola lettura per chi lavora il Cost Report. `manager`/`producer`/`accounting` hanno tutti `view_finance` (`rbac.py:155,183,202`). |
| Applicare / Rifiutare proposta | `view_finance` | Come da decisione esplicita di Matteo — nel sistema attuale `view_finance` è già il permesso che protegge `add_cost_line` (jobs.py:371 usa `can_view_finance`, non un permesso "edit" dedicato), quindi è coerente usarlo anche qui invece di introdurre un nuovo permesso "edit_extra_proposals" che spaccherebbe simmetria con l'endpoint gemello. |

Nota: `accounting` ha `view_finance` ma NON `manage_assets` — può vedere/applicare/rifiutare proposte ma non crearle da `/media` (coerente: la creazione richiede accesso al browser filesystem, fuori perimetro accounting).

## Error handling

- **`POST /media/api/deliverables`**: se la creazione `JobDeliverable` riesce ma l'`ingest()` successivo solleva `PathNotAllowedError`/`PathNotFoundError` (path non più valido tra l'apertura del modal e il submit — race condition rara ma possibile su storage condiviso), l'intera transazione fa **rollback**, inclusa la `JobDeliverable` appena creata: niente consegne "fantasma" senza file. Stesso pattern try/except/rollback di `media_ingest_endpoint` esistente (`media.py:177-191`).
- **`POST /media/api/extra-proposals`**: 404 se `job_id` (o `job_deliverable_id` se fornito) non esiste nel tenant corrente; nessun'altra validazione stretta sul contenuto di `note` (può essere vuota se è presente `suggested_price_item_id`, ma almeno uno dei due campi deve essere valorizzato — altrimenti 400 "proposta vuota", non ha senso una segnalazione senza nota né voce suggerita).
- **`POST /finance/api/extra-proposals/{id}/apply`**: 404 se la proposta non esiste nel tenant o non è `status=proposed` (proposta già chiusa — messaggio esplicito, non un 404 generico, per distinguere "non esiste" da "già gestita da qualcun altro nel frattempo"); 400 se `quantity <= 0` (stesso vincolo di `add_cost_line`, jobs.py:378).
- **`POST /finance/api/extra-proposals/{id}/reject`**: 404 stesse condizioni; 400 se `reason` è vuoto (rifiuto senza motivo non è ammesso — traccia audit).
- Race sul doppio apply/reject concorrente: il filtro `status=proposed` nella query di lookup rende la seconda richiesta un 404 "già gestita", non un doppio side-effect (nessun lock esplicito necessario, SQLite/soft-tenant non ha concorrenza pesante in questo progetto).

## Migrazioni

Nuova tabella, nessuna colonna su tabelle esistenti. Segue il pattern KDM (`app/main.py:1802 _auto_migrate_kdm_tables`, non ALTER ma `CREATE TABLE IF NOT EXISTS` idempotente via `Base.metadata.create_all` mirato):

- `scripts/migrate_extra_billing_proposals.py`: script standalone idempotente (pattern `scripts/migrate_phase1bis.py`) per chi non passa dal reset DB — verifica `extra_billing_proposals` in `inspect(engine).get_table_names()`, se assente crea via `Base.metadata.create_all`.
- `app/main.py`: nuova funzione `_auto_migrate_extra_billing()` (stesso pattern di `_auto_migrate_kdm_tables`, riga 1802) chiamata nel blocco try/except del `lifespan()` (accanto alla chiamata a `_auto_migrate_kdm_tables()`, riga 2054) — chi fa `git pull` senza lanciare lo script manuale non deve incontrare un crash al primo utilizzo della feature.
- `strumenti.bat`/`strumenti.sh`: nuova voce di menu, prossima lettera libera **`W`** (l'ultima usata è `V` → `migrate_mail_thread_cache`), goto `migrate_extra_billing` → `python scripts\migrate_extra_billing_proposals.py`.

## Testing strategy

- **Service (`tests/test_extra_billing_proposals.py`, nuovo)**: `create_proposal` (happy path, tenant scope, 404 job/deliverable inesistente, 400 nota+voce entrambe vuote), `apply_proposal` (crea `JobCostLine` coerente con `add_cost_line`, stato→applied, 404 su proposta non-`proposed`, 400 quantity<=0), `reject_proposal` (stato→rejected, reason obbligatorio, 404 su proposta non-`proposed`), `list_proposals` (filtro job/status/tenant). Pattern identico a `tests/test_media_ingest.py`: `StaticPool` SQLite in-memory, fixture `ctx` con tenant/job/deliverable/price_item.
- **Service (`tests/test_media_ingest.py`, esteso)**: `create_deliverable_and_ingest()` — happy path (crea `JobDeliverable` + Asset + link, in una transazione), rollback su path invalido (nessuna `JobDeliverable` orfana residua), tenant scope.
- **Router (`tests/test_media_api.py`, esteso)**: `POST /media/api/deliverables` (200, 403 viewer, 400 path/ingest fallito con verifica rollback), `POST /media/api/extra-proposals` (200, 403 viewer, 404 job/deliverable inesistente, 400 nota+voce vuote). Pattern JWT-cookie + monkeypatch `SessionLocal` già in uso.
- **Router (`tests/test_finance_extra_proposals.py`, nuovo, o esteso in un file finance esistente se già presente un `tests/test_finance_*` pattern)**: `GET/POST /finance/api/extra-proposals*` — 200 list/apply/reject, 403 per utente senza `view_finance` (es. `operator`), 404 proposta inesistente/già chiusa, verifica che l'apply crei effettivamente la `JobCostLine` con i campi attesi (`is_extra=True`, `quote_line_id=None`, `quantity_quoted=0`, `total_quoted=0`).
- **Smoke E2E Playwright (fine Blocco B e fine Blocco C)**: flusso completo browser reale — apri modal ingest, toggle "Nuova consegna", compila nome, seleziona file, spunta "Segnala extra", scrivi nota, submit → verifica consegna+asset compaiono in `/media` e la proposta compare nella coda del Cost Report; da Cost Report, prezza e applica → verifica `JobCostLine` compare nel report del job; ripeti con rifiuto. Zero errori console JS (`feedback_smoke_e2e_browser`).
