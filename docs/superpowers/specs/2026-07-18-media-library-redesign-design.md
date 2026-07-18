# Media Library — Redesign: filtri consegna, viste raggruppate, modal ampio, ingest via browsing

> Spec di design. Data: 2026-07-18. Versione target: v3.5.0-alpha.172.267+ (una fase per alpha, come A/B).
> Segue Fase A (`2026-07-12-media-library-phaseA-design.md`, α.172.244) e Fase B
> (`2026-07-13-media-library-phaseB-design.md`, α.172.245-246, MERGED main non pushato).
> Approccio concordato con Matteo: **uno spec unico, 4 fasi indipendenti** (non 4 spec separati),
> perché condividono lo stesso file di superficie (`media_library.js`) e vanno lette in sequenza.
> Ramo di lavoro: nuovo ramo dedicato (es. `feat/media-library-redesign`), NON continuare su
> `feat/media-library` (già mergiato/chiuso da Fase B).

## Contesto e motivazione

Fase A ha dato un browser globale read-only unificato (`Asset`+`PhysicalAsset`) con 4 gruppi di
filtri e pannello dettaglio 360px. Fase B ha attivato le azioni bulk (associa/archivia/export/unlink)
con la semantica supersede. Il modello dati e il confine servizi (`media_library.py` read,
`media_actions.py` write) sono solidi e **si riusano senza modifiche strutturali**.

Il gap che Matteo ha segnalato è **ergonomia + un salto funzionale**:
1. La barra filtri con ~12 param è densa e non distingue "ricerca quotidiana" da "filtro raro".
2. Manca il filtro più usato in produzione reale: **per quale broadcaster/categoria di consegna**
   (SKY, NBCU, ecc.) sto cercando asset — oggi si può solo passare per `job_id`/`delivery_status`.
3. La lista piatta non regge quando ci sono centinaia di asset di progetti diversi: serve
   **raggruppamento** (per progetto/cliente/consegna/broadcaster).
4. Il pannello dettaglio 360px e il modal Associa (Fase B) sono troppo stretti per mostrare
   tech specs + consegne collegate + storage insieme.
5. **Salto funzionale**: Media Library oggi è solo "guarda/associa asset già registrati". Matteo
   vuole poter **aggiungere** asset sfogliando il filesystem direttamente dalla Media Library,
   non solo passare da `/dam/fs-scan` (Fase C mai fatta) o dall'agent watch.

**Decomposizione concordata**: 4 fasi, **ognuna un ramo/alpha separato**, in quest'ordine (dal
più semplice/isolato al più delicato):

1. **Fase 1** — Barra filtri riorganizzata + nuovi filtri `section_label`/`broadcaster`.
2. **Fase 2** — Raggruppamento viste (Nessuno/Progetto/Cliente/Consegna/Broadcaster).
3. **Fase 3** — Modal dettaglio e modal Associa allargati.
4. **Fase 4** — Ingest via browsing filesystem + creazione consegna al volo + aggancio al billing
   esistente (la più delicata: tocca sicurezza filesystem + macchina extra/consuntivo).

Ogni fase è testabile e shippabile in isolamento; **Fase 4 non blocca 1-3** e può slittare senza
impatto sulle altre.

## Vincoli di progetto (invarianti, riconfermati da A/B)

- **Tenant filter**: ogni query parte da `tenant_id == current_tenant_id()` (`app.context`).
- **Visibilità TPN**: solo progetti accessibili (`accessible_project_ids`/`is_admin`, helper già
  usato in `media_library.py`).
- **RBAC**: gate `requires_manage_assets()` (`app/services/media_gate.py`) su tutte le route
  `/media/*`, read incluso. Nessun nuovo permesso per le fasi 1-3; Fase 4 valuta un permesso
  aggiuntivo per l'ingest (vedi sezione Sicurezza).
- **Form-based API**: POST accettano `Form(...)`, non JSON puro. Liste come stringa JSON in un
  campo Form (pattern già usato in `associate`/`flags`/`unlink`).
- **Soft-delete / storico**: nessun DELETE fisico introdotto da questa spec.
- **i18n**: ogni stringa UI nuova in 5 lingue (`it/en/fr/de/es`) in `app/static/js/i18n.js` con
  `data-i18n`, **stesso commit** della fase che la introduce ([[feedback_i18n_always]]).
- **Cache-buster**: bump `?v={{app_version}}` in `base.html` a fine di ogni fase che tocca
  `media_library.js`/`media_library.html` ([[feedback_cache_buster_static]]).
- **Migrazioni**: idempotenti, ALTER TABLE grezzo + registrazione in `_auto_migrate_columns()` di
  `app/main.py` ([[feedback_auto_migrate_columns]]). Solo Fase 4 introduce colonne nuove (vedi sotto).
- **Riuso obbligatorio, non reinventare**: `fs_scan.walk_filesystem` per il browsing (Fase 4),
  `deliverable_assets.link_asset`/`unlink_asset` per i link, la macchina extra/consuntivo esistente
  (`JobCostLine.is_extra`, flusso refer-to-sales `[EXTRA]`, `deliverable_cost_sync.py`) per il
  billing della Fase 4 — vedi skill `mediaflow-finance-feature-dev` per le convenzioni di dettaglio.

---

## Fase 1 — Barra filtri riorganizzata + categoria consegna/broadcaster

### Obiettivo
Rendere la barra filtri leggibile (ricerca sempre visibile + avanzati collassabili) e aggiungere i
due filtri che mancano per il caso d'uso reale: "dammi tutto quello che è per SKY" / "dammi tutto
quello che è per Netflix", indipendentemente da job/progetto.

### Modifiche backend

**`app/routers/media.py`** — estendere `_FILTER_KEYS`:
```python
_FILTER_KEYS = (
    "nature", "project_id", "client_id", "job_id", "department_id",
    "asset_type", "physical_kind", "delivery_status", "proposed_state",
    "internal_archive", "delivered_external", "linked_to_delivery",
    "volume_id", "q", "checksum",
    "tech_resolution", "tech_codec", "tech_hdr", "tech_frame_rate",
    "section_label", "broadcaster",   # <-- nuovi, Fase 1
)
```

**`app/services/media_library.py::list_assets`** — join aggiuntivo:
- `section_label`: filtro diretto `JobDeliverable.section_label == value` (colonna già indicizzata,
  denormalizzata dalla QuoteLine al convert — nessun join extra necessario oltre al join esistente
  pivot `DeliverableAsset → JobDeliverable` già presente per `delivery_status`/`linked_to_delivery`).
- `broadcaster`: `JobDeliverable.delivery_template_id → DeliveryTemplate.broadcaster`. Richiede un
  outer join aggiuntivo `DeliveryTemplate` (nullable: non tutte le `JobDeliverable` hanno un
  `delivery_template_id` valorizzato — capitolati non sempre linkati strutturalmente).
- Entrambi i filtri sono **best-effort come `department_id`**: un asset senza `JobDeliverable`
  collegato (nessun link attivo in `DeliverableAsset`) resta escluso quando il filtro è attivo,
  stesso pattern già documentato in Fase A per `department`.

**`app/services/media_library.py::filter_options`** — aggiungere:
```python
"section_labels": [...],   # valori distinti di JobDeliverable.section_label per il tenant (non-null)
"broadcasters": [...],     # valori distinti di DeliveryTemplate.broadcaster raggiungibili da almeno un asset del tenant
```
Popolati con valori **effettivamente presenti**, non un enum statico (stesso principio già
applicato ai filtri tech in Fase A — evita divergenza dati/enum, [[feedback_ai_schema_descriptions]]).

**Nessuna migrazione**: entrambe le colonne (`JobDeliverable.section_label`,
`DeliveryTemplate.broadcaster`) esistono già (righe ~3701 e ~791 di `app/models/models.py`).

### Modifiche frontend

**`app/templates/pages/media_library.html`**:
- Riorganizzare la filter bar in due blocchi: **Ricerca** (campo `q` sempre visibile, largo,
  in cima) + **Filtri avanzati** (tutto il resto, dentro un `<details>`/toggle collassabile,
  chiuso di default se nessun filtro avanzato è attivo, aperto se lo è — persistenza in
  URL/query string come oggi).
- Dentro "Filtri avanzati", nuovo sotto-gruppo **Consegna**: dropdown `section_label`
  ("Categoria consegna") + dropdown `broadcaster`, accanto a `delivery_status`.
- Badge conteggio filtri attivi sul toggle "Filtri avanzati (3)" quando collassato, per dare
  feedback che qualcosa è filtrato anche se il pannello è chiuso.

**`app/static/js/media_library.js`**:
- Nuovi stati `_filterState.section_label`/`.broadcaster`, popolamento dropdown da
  `GET /media/api/filters` (già la fonte per gli altri dropdown — nessun endpoint nuovo).
- Persistenza filtri in query string dell'URL pagina (se già presente in A, riusare lo stesso
  meccanismo; se non presente, introdurlo qui come miglioramento minimo — verificare in fase di
  piano se A l'ha già implementato).

### i18n
Chiavi nuove (prefisso `media.filter.*`): `media.filter.advanced` ("Filtri avanzati"),
`media.filter.search_placeholder`, `media.filter.section_label` ("Categoria consegna"),
`media.filter.broadcaster` ("Broadcaster"), `media.filter.active_count` ("{n} attivi").

### Testing
- **Backend** (`tests/test_media_library.py`, estensione): filtro `section_label` isola solo gli
  asset linkati a `JobDeliverable` con quel valore; filtro `broadcaster` attraversa
  `delivery_template_id`; combinazione dei due in AND; `filter_options` ritorna solo valori
  distinti presenti nel tenant corrente (non di altri tenant); asset senza deliverable collegato
  escluso quando il filtro è attivo.
- **Router**: `GET /media/api/assets?section_label=SKY` 200, `GET /media/api/filters` include
  `section_labels`/`broadcasters`.
- **Smoke Playwright**: apri `/media`, toggle "Filtri avanzati", seleziona un broadcaster dal
  seed demo, verifica che la lista si restringe, badge conteggio corretto, 0 errori console.

---

## Fase 2 — Viste multiple con raggruppamento

### Obiettivo
Selettore "Raggruppa per" con 5 opzioni (Nessuno / Progetto / Cliente / Consegna / Broadcaster).
Header di gruppo collassabili con conteggio + dimensione totale, per navigare grandi liste senza
perdere il filtro attivo.

### Modifiche backend

**`app/services/media_library.py::list_assets`** — nuovo parametro opzionale `group_by: str | None`
(`"project" | "client" | "section_label" | "broadcaster" | None`):
- Quando valorizzato, oltre a `rows`/`total`/`next_offset` la risposta include `groups`: lista
  ordinata di `{key, label, count, size_bytes_total}` calcolata con un `GROUP BY` **separato**
  (query di aggregazione leggera, non sulle righe paginate) sugli stessi filtri già applicati.
  Motivo: gli header devono mostrare conteggi/totali sull'**intero risultato filtrato**, non solo
  sulla pagina caricata — serve una query dedicata, non un calcolo lato Python sulle righe già in
  memoria (che sarebbero solo `limit` righe).
- Il raggruppamento **visivo** (assegnare ogni riga al proprio header, gestire collapse/expand)
  resta lato frontend: il backend fornisce solo `groups` (per gli header) + le righe ordinate in
  modo che righe dello stesso gruppo siano contigue (`ORDER BY <group_col>, created_at DESC`).

**`app/routers/media.py`** — `GET /media/api/assets` accetta `group_by` come query param
opzionale, passato a `list_assets`. Nessun nuovo endpoint.

### Modifiche frontend

**`app/templates/pages/media_library.html`**: dropdown "Raggruppa per" nella toolbar sopra la
tabella (accanto agli header ordinabili esistenti).

**`app/static/js/media_library.js`**:
- Quando `group_by` è attivo: render della tabella come sequenza di **header di gruppo**
  (cliccabili per collapse/expand, stato collapse in memoria per sessione pagina, non persistito)
  seguiti dalle righe del gruppo, usando `groups` per l'header e `rows` (già ordinate contigue)
  per il corpo.
- Header di gruppo: `<nome gruppo> · <count> asset · <size formattata>` (riuso helper formattazione
  size già presente per la colonna dimensione).
- Righe più alte/leggibili (Fase 3 amplia ulteriormente lo spazio, ma questo è un primo passo:
  aumentare padding riga anche in vista non raggruppata, decisione indipendente concordata con
  Matteo — "lista espansa" vale per entrambe le viste).
- Paginazione ("Carica altro") continua a funzionare per `offset`/`next_offset` sulle righe; gli
  header restano stabili (ricalcolati solo se cambia il filtro, non ad ogni "Carica altro").
- Select-all rispetta i gruppi collassati? **No** — select-all resta "seleziona tutta la pagina
  caricata" indipendentemente da collapse visivo (semplifica, evita ambiguità su cosa significhi
  "seleziona gruppo" vs "seleziona pagina" — se Matteo lo richiede in seguito, aggiungere
  select-per-gruppo come azione separata).

### i18n
`media.group.label` ("Raggruppa per"), `media.group.none`, `media.group.project`,
`media.group.client`, `media.group.section_label`, `media.group.broadcaster`,
`media.group.header_summary` ("{count} asset · {size}").

### Testing
- **Backend**: `list_assets` con `group_by="section_label"` ritorna `groups` con conteggi corretti
  sul filtro attivo (non sulla pagina); righe ordinate contigue per gruppo; `group_by=None`
  comportamento identico a oggi (nessuna regressione Fase A/B); tenant-scope sui conteggi gruppo.
- **Router**: `GET /media/api/assets?group_by=broadcaster` 200 con `groups` popolato.
- **Smoke Playwright**: seleziona raggruppamento per Progetto → header appaiono con conteggi
  plausibili; collassa un header → righe nascoste, contatore invariato; cambia raggruppamento a
  Nessuno → torna a lista piatta; 0 errori console.

---

## Fase 3 — Modal gestione allargato (dettaglio + Associa)

### Obiettivo
Sostituire il pannello dettaglio 360px e il modal Associa (Fase B) con modal ≥720px più
leggibili, organizzati a sezioni.

### Modifiche backend
Nessuna nuova query strutturale: il contratto `GET /media/api/asset/{nature}/{id}` (Fase A) già
espone tutto il necessario (metadata, `tech_specs_json` completo, deliverable collegati con stato
supersede da Fase B). Verificare in fase di piano se serve arricchire la risposta con
`broadcaster`/`section_label` per deliverable collegato (probabile sì, per la sezione "Consegne
collegate" del nuovo modal — piccola estensione del serializer `asset_detail`, non un endpoint
nuovo).

### Modifiche frontend

**Modal dettaglio** (sostituisce il pannello laterale 360px):
- Layout a sezioni dentro un modal largo (≥720px, riuso pattern `openModal()` esistente con size
  variant più ampio se `global.js` lo supporta, altrimenti classe CSS dedicata `.modal-wide`):
  - **Anagrafica**: nome, natura, tipo, progetto/cliente/job, flags (archivio interno/consegnato
    esterno).
  - **Tecnico**: `tech_specs_json` formattato a tabella (risoluzione/codec/HDR/frame rate/…), non
    JSON grezzo.
  - **Consegne collegate**: tabella deliverable con badge stato + badge "superseduto" (già dato da
    Fase B) + `section_label`/`broadcaster` per riga.
  - **Storage & checksum**: volume, path, checksum, dimensione, `created_at`.
- Click su una riga della tabella principale apre questo modal (sostituisce l'apertura del
  pannello laterale — comportamento cambia da "sidebar" a "modal", coerente con la richiesta di
  Matteo di più spazio).

**Modal Associa** (estende quello di Fase B):
- Allargato a ≥720px. Aggiunge una **tabella degli asset selezionati** in cima al modal (colonne:
  nome, natura, tipo, dimensione) così l'operatore vede esattamente cosa sta per associare prima
  di scegliere la consegna target — oggi il modal mostra solo il conteggio ("3 asset selezionati").
  Utile soprattutto quando la selezione multipla arriva da una vista raggruppata (Fase 2) e non è
  ovvio a colpo d'occhio cosa è stato marcato.
- Anteprima: per asset digitali con `asset_type=image|video` e path accessibile, thumbnail se
  disponibile (**nice-to-have, non bloccante** — se non c'è già un endpoint di preview riusabile,
  mostrare solo l'icona per tipo, senza costruire un nuovo servizio di thumbnailing in questa fase).
- Resto del comportamento (dropdown cascata Progetto→Job→Consegna, ricerca, `reason`, avviso
  supersede, POST `/media/api/associate`) **invariato** da Fase B.

### i18n
`media.detail.section_anagrafica`, `media.detail.section_tech`, `media.detail.section_deliveries`,
`media.detail.section_storage`, `media.assoc.selected_items_table`, `media.assoc.no_preview`.

### Testing
- **Backend**: se si estende `asset_detail` con `section_label`/`broadcaster` per deliverable
  collegato, test che il campo compare correttamente (incluso caso `delivery_template_id` nullo).
- **Smoke Playwright**: click riga → modal dettaglio largo con le 4 sezioni popolate; apri modal
  Associa da selezione multipla → tabella asset selezionati coerente col conteggio; conferma
  associazione → comportamento identico a Fase B (toast, reload, badge superseduto); 0 errori
  console; verificare anche a finestra piccola (nessun overflow orizzontale, cfr. convenzioni
  artifact/responsive del progetto anche se qui è UI server-rendered, non artifact).

---

## Fase 4 — Ingest via browsing filesystem (la più delicata)

### Obiettivo
Permettere di **aggiungere** asset alla Media Library sfogliando direttamente il filesystem da un
modal ingest, invece di passare solo da agent watch o da import esterni mai cablati (Fase C del
piano A→C→B→D non è mai stata fatta — questa Fase 4 la sostituisce con uno scope più mirato:
niente `/dam/fs-scan` generico, ma ingest **finalizzato ad una consegna**).

### Design del flusso

1. Operatore apre modal "Aggiungi asset" da `/media`.
2. Naviga una **root consentita** (whitelist server-side, vedi Sicurezza) tramite
   `GET /media/api/browse?path=...`, che restituisce sottocartelle e file della cartella corrente
   (non ricorsivo — un livello per volta, per restare leggero e navigabile; il ricorsivo esiste già
   come opzione in `walk_filesystem` per lo scan completo, usato quando l'operatore conferma
   l'import di un'intera cartella).
3. Seleziona uno o più file (o un'intera sottocartella → scan ricorsivo on-demand via
   `walk_filesystem(root_path, compute_checksum=<toggle>, max_depth=8, max_files=5000)`).
4. Sceglie il **target consegna**:
   - **Preferenziale — associa a consegna esistente**: stesso picker cascata Progetto→Job→Consegna
     già usato nel modal Associa (Fase B/3), riuso diretto.
   - **Se non esiste** — crea nuova consegna: form minimale (nome, `nature`, job target — vedi
     "Questioni aperte" sotto per come si sceglie il job) che crea una `JobDeliverable` **e**
     riporta la lavorazione in quotazione come consuntivo/extra riusando la macchina esistente
     (non una nuova). Vedi sotto "Aggancio al billing".
5. Conferma → `POST /media/api/ingest` registra gli `Asset`/`PhysicalAsset` (se non già presenti
   per checksum — dedup) e li associa alla consegna target via `deliverable_assets.link_asset`
   (stesso servizio di Fase B, stessa semantica supersede se la consegna ha già un asset attivo
   della stessa natura).

### Modifiche backend

**`app/services/fs_scan.py`** — nessuna modifica di firma: `walk_filesystem` si riusa così com'è
per lo scan ricorsivo di una sottocartella selezionata.

**Nuovo — `app/services/media_ingest.py`** (servizio dedicato, stesso pattern di confine di
`media_actions.py`):
- `browse(root_path: str) -> dict`: valida `root_path` contro la whitelist (vedi Sicurezza), lista
  non ricorsiva di sottocartelle + file con metadata base (size, mtime) — **non** calcola checksum
  qui (troppo costoso per una singola navigazione, il checksum si calcola solo su conferma ingest
  o come toggle esplicito).
- `ingest(db, user, *, deliverable_id: int | None, new_deliverable: dict | None, files: list[dict], compute_checksum: bool) -> dict`:
  - Richiede **esattamente uno** tra `deliverable_id` (consegna esistente) e `new_deliverable`
    (payload per crearne una nuova) — validazione esplicita, 400 se entrambi o nessuno.
  - Se `new_deliverable`: crea `JobDeliverable` (riusando i default già in uso al convert
    quote→job, non un path nuovo) **e** genera la riga di consuntivo extra riusando il flusso
    esistente (vedi sotto "Aggancio al billing" — funzione esatta da individuare in fase di piano,
    verosimilmente un wrapper attorno alla stessa logica di refer-to-sales/`JobCostLine(is_extra=True)`).
  - Per ogni file: dedup per checksum (se calcolato) o per `rel_path`+`size` altrimenti; crea
    `Asset`/`PhysicalAsset` con `proposed_state="confirmed"` (ingest manuale operatore, non
    proposta agent — a differenza del path `pending_review` usato da agent watch); poi
    `link_asset(...)` sulla consegna target.
  - Return `{"created": n, "linked": n, "deliverable_id": int, "skipped_duplicates": n}`.

### Modifiche router

**`app/routers/media.py`**:
| Metodo | Path | Corpo | Note |
|---|---|---|---|
| GET | `/media/api/browse?path=...` | — | gate `manage_assets`; 400 se path fuori whitelist o non esistente; ritorna `{path, parent, folders:[...], files:[...]}` |
| POST | `/media/api/ingest` | `deliverable_id?`, `new_deliverable?` (JSON str), `files` (JSON str), `compute_checksum` | gate `manage_assets` (+ eventuale permesso aggiuntivo, vedi Sicurezza); Form-based come il resto di `/media/*` |

### Modello dati / migrazioni
Nessuna nuova colonna se il target è sempre una `JobDeliverable` esistente o creata con i campi
già presenti. Se in fase di piano emerge la necessità di tracciare "asset arrivato via ingest
Media Library" separatamente da agent watch (per audit), aggiungere un enum value o una colonna
`Asset.registered_via` **solo se non esiste già un campo equivalente** — verificare prima
(`Asset` ha già probabilmente un campo di provenienza dal lavoro Fase A/agent watch; non duplicare).

### Aggancio al billing — riuso, non reinvenzione

Quando l'ingest crea una **nuova consegna** non pianificata, il lavoro corrispondente deve
comparire in cost report come extra. Il progetto ha già la macchina per questo:
- `JobCostLine.is_extra = True` (colonna già esistente, `app/models/models.py` riga ~2249) per
  righe non derivate da una quote line.
- Il flusso "refer-to-sales" (già usato in `quotes.py`/`cost_report.py`/`billing.py`) genera una
  riga marcata `[EXTRA]` collegabile alla quote per riportare il lavoro extra in fase di
  fatturazione, tracciata come `referrals` nel cost report.
- `app/services/deliverable_cost_sync.py` sincronizza costi/consuntivo lato `JobDeliverable`.

Il servizio `media_ingest.ingest` **non deve** costruire una logica di billing propria: deve
chiamare le funzioni esistenti che il flusso refer-to-sales già usa per generare la riga
`JobCostLine(is_extra=True)` collegata alla nuova `JobDeliverable`. La funzione esatta da
richiamare (nome, firma) va identificata leggendo `quotes.py`/`cost_report.py` in fase di piano —
questa spec fissa il **vincolo di riuso**, non il nome della funzione, per evitare di bloccare lo
spec su un dettaglio verificabile solo a piano.

**Domanda aperta esplicita** (vedi sezione Rischi): l'extra viene creato **automaticamente** al
momento dell'ingest, o **proposto** (stato draft, da confermare separatamente in cost report prima
che impatti il fatturato)? Coerenza col principio cardine del progetto — "AI propone, utente
dispone" — suggerisce che anche un'azione umana che genera un impatto finanziario dovrebbe avere
un passaggio di conferma esplicito, ma la creazione consegna+extra in un colpo solo è anche il
comportamento richiesto esplicitamente da Matteo ("riportala in quotazione come consuntivo/extra").
Risolvere in fase di piano, non bloccante per il resto della spec — vedi opzioni proposte sotto.

---

## Sicurezza (Fase 4)

Questa è l'unica fase che espone un browser filesystem lato server-side a un client HTTP, quindi
merita una sezione dedicata anche se lo scope resta interno (nessun accesso pubblico/anonimo:
`/media/*` è sempre dietro auth + RBAC).

- **Whitelist root consentite (obbligatoria)**: `GET /media/api/browse` e `POST /media/api/ingest`
  devono validare che `path` sia sotto una delle root configurate, non un path arbitrario. Pattern
  coerente con `storage_admin.py`/volumi già presenti nel progetto (i volumi DAM hanno già un
  concetto di root registrata) — riusare quella tabella/config se già esiste un elenco di "volumi
  noti" per il tenant, invece di introdurre una configurazione parallela. Se non esiste, nuova
  tabella `AllowedBrowseRoot` (tenant-scoped, `path`, `label`, `is_active`) gestita da admin in
  `/settings` o riuso di `StorageVolume` se il modello già copre root filesystem locali. **Da
  chiarire in fase di piano quale delle due strade è più economica sul modello esistente.**
- **No path traversal**: `Path(user_input).resolve()` e verifica che il risultato sia
  effettivamente `relative_to()` una delle root whitelisted (stesso pattern già usato in
  `fs_scan.walk_filesystem` che fa `Path(root_path).resolve()` — l'endpoint `browse` deve applicare
  lo stesso resolve+contains check anche ai path intermedi di navigazione, non solo alla root
  iniziale).
- **Tenant scope**: le root whitelisted sono per-tenant (non condivise cross-tenant anche in
  soft multi-tenant — un ingest non deve mai poter leggere file "di competenza" di un altro
  tenant anche se tecnicamente sullo stesso disco).
- **RBAC**: gate minimo `manage_assets` come il resto di `/media/*`. Valutare in fase di piano se
  serve un permesso più specifico (es. `manage_assets_ingest`) dato che questa azione, a differenza
  di associare asset già noti, **legge il filesystem del server** e **può generare impatti
  finanziari** (nuova consegna + extra) — separare chi può guardare/associare da chi può anche
  far scan filesystem e generare extra è ragionevole ma va deciso con Matteo, non assunto qui.
- **Limiti operativi**: `max_depth`/`max_files` già presenti in `walk_filesystem` (default 8/5000)
  vanno rispettati anche da `ingest` — nessun ingest "tutto il disco" in un colpo solo. `browse`
  (navigazione singolo livello) non ha bisogno di questi limiti se non ricorsiva.
- **Checksum opzionale**: calcolarlo su richiesta esplicita (toggle), non di default — costoso su
  cartelle grandi, e già trattato come tale in Fase A/B per i filtri `checksum`.
- **Audit**: ogni ingest deve essere tracciabile (chi, quando, quale path, quanti file) — se esiste
  già un audit-log generico nel progetto (cfr. convenzioni finance in
  `mediaflow-finance-feature-dev`), riusarlo invece di loggare solo via `created_by`/`updated_by`
  sui record creati.

## i18n (Fase 4)
`media.ingest.title`, `media.ingest.browse_root`, `media.ingest.select_files`,
`media.ingest.target_existing`, `media.ingest.target_new`, `media.ingest.new_deliverable_name`,
`media.ingest.compute_checksum_toggle`, `media.ingest.confirm`, `media.ingest.duplicates_skipped`,
`media.ingest.extra_created_notice`.

## Testing (Fase 4)

- **Backend** (`tests/test_media_ingest.py`):
  - `browse`: path dentro whitelist → 200 con folders/files; path fuori whitelist → 403/400; path
    con `../` traversal → bloccato anche se il risultato `resolve()` finisce dentro whitelist per caso
    (verificare che il check sia sempre su `resolve()` finale, non sulla stringa raw).
  - `ingest` verso consegna esistente: crea Asset, link attivo, dedup su checksum ripetuto.
  - `ingest` con `new_deliverable`: crea `JobDeliverable` + riga `JobCostLine(is_extra=True)`
    collegata correttamente (o riga "proposta" a seconda della decisione presa in piano); asset
    linkati alla nuova consegna.
  - Tenant-scope: root di un altro tenant non raggiungibile nemmeno con path esplicito.
  - RBAC: utente senza permesso ingest → 403 (se permesso dedicato) o `manage_assets` mancante →
    403 (se gate condiviso).
  - Limiti: `max_files`/`max_depth` rispettati, troncamento loggato non silenzioso.
- **Smoke Playwright**: apri modal ingest, naviga una root demo (fixture con cartella temp nel
  setup smoke), seleziona file, associa a consegna esistente del seed demo → verifica asset
  compare in lista/dettaglio; ripeti creando nuova consegna → verifica comparsa in planning/cost
  report come extra (o come proposta, secondo decisione); 0 errori console.

---

## Rischi / questioni aperte

1. **Whitelist root consentite**: non esiste ancora (verosimilmente) una configurazione di "root
   filesystem consentite per il browsing" nel progetto. Va decisa la forma esatta (nuova tabella
   vs riuso `StorageVolume`) in fase di piano, prima di scrivere `media_ingest.browse`. Rischio se
   ignorato: esposizione dell'intero filesystem del processo FastAPI a chiunque abbia
   `manage_assets` — inaccettabile anche in single-tenant locale.
2. **Come la nuova consegna si aggancia al Job giusto**: quando l'ingest parte dalla Media Library
   **globale** (non dal contesto di un progetto/job specifico), l'operatore deve scegliere
   esplicitamente il Job target prima di poter creare una nuova consegna — non c'è un job
   "corrente" implicito come quando si lavora da dentro `/projects/{id}`. Il modal ingest deve
   quindi replicare il picker cascata Progetto→Job già usato nel modal Associa **anche** per il
   ramo "crea nuova consegna", non solo per "associa a esistente". Se l'ingest parte invece da
   dentro la scheda di un progetto/job (contesto già noto), il job può essere preselezionato — da
   verificare se questa spec deve coprire anche un entry-point "ingest da dentro il job" oltre a
   quello globale da `/media` (Matteo ha chiesto "dalla Media Library", quindi lo scope primario
   resta quello globale; l'entry-point contestuale è un'estensione naturale ma non richiesta qui).
3. **JobCostLine extra automatico vs proposto**: vedi sezione "Aggancio al billing" sopra. Due
   opzioni concrete da portare a Matteo in fase di piano:
   - **(a) Automatico**: `ingest` crea `JobDeliverable` + `JobCostLine(is_extra=True)` in una sola
     transazione, coerente con l'associate di Fase B che è già "immediato" (nessuna conferma
     intermedia per associare un asset). Più veloce, meno frizione. Rischio: se l'operatore
     sbaglia consegna/importo, il disallineamento va corretto a posteriori in cost report invece
     che prevenuto a monte.
   - **(b) Proposto**: `ingest` crea solo `JobDeliverable` (senza costo), e genera una
     **notifica/azione da confermare** in cost report per aggiungere la riga extra — coerente col
     principio "AI propone, utente dispone" esteso anche ad azioni umane con impatto finanziario,
     ma introduce uno stato intermedio "consegna creata, costo non ancora registrato" che può
     confondere se dimenticato.
   Raccomandazione di questa spec (da confermare, non decisione finale): **(a) automatico**, perché
   Matteo ha descritto esplicitamente il comportamento desiderato come un unico gesto
   ("riportala in quotazione come consuntivo/extra"), e il pattern `is_extra=True` è già pensato per
   essere visibile/reversibile in cost report (badge, anomaly detector `over_budget` già lo
   intercetta se fuori budget — non serve un secondo livello di conferma per essere sicuro).
4. **Performance raggruppamento (Fase 2)**: la query di aggregazione per `groups` è separata dalla
   query paginata — due round-trip DB per ogni caricamento con `group_by` attivo. Accettabile ai
   volumi attesi (centinaia-poche migliaia di asset per tenant); da rivalutare solo se il volume
   cresce di ordini di grandezza.
5. **Modal dettaglio: sidebar→modal è un cambio di interazione**, non solo di dimensione — verifica
   con Matteo se preferisce mantenere anche una versione "quick peek" più leggera per i casi in cui
   serve solo un'occhiata veloce (fuori scope esplicito qui, solo annotato).
6. **Retrocompat filtri A/B**: i nuovi filtri (`section_label`, `broadcaster`) e `group_by` sono
   tutti opzionali con default `None`/comportamento identico a oggi — nessuna rottura delle query
   salvate/bookmarked di Fase A/B.

---

## Checklist implementazione

**Fase 1 — Filtri**
- [ ] `_FILTER_KEYS` esteso con `section_label`, `broadcaster` (`app/routers/media.py`)
- [ ] `list_assets` join `DeliveryTemplate` per `broadcaster`, filtro diretto `section_label`
- [ ] `filter_options` espone `section_labels`, `broadcasters` (valori distinti tenant)
- [ ] UI: ricerca sempre visibile + blocco "Filtri avanzati" collassabile con badge conteggio
- [ ] Dropdown Categoria consegna + Broadcaster nel gruppo Consegna
- [ ] i18n `media.filter.*` in 5 lingue
- [ ] Test backend + router + smoke Playwright
- [ ] Cache-buster bump

**Fase 2 — Raggruppamento**
- [ ] `list_assets` accetta `group_by`, ritorna `groups` (conteggio + size totale su tutto il filtro)
- [ ] Router passa `group_by` a `list_assets`
- [ ] UI dropdown "Raggruppa per" + render header collassabili + righe più leggibili
- [ ] Paginazione compatibile con vista raggruppata
- [ ] i18n `media.group.*` in 5 lingue
- [ ] Test backend (conteggi corretti su filtro, non su pagina) + smoke Playwright
- [ ] Cache-buster bump

**Fase 3 — Modal ampio**
- [ ] Modal dettaglio ≥720px a 4 sezioni (Anagrafica/Tecnico/Consegne/Storage)
- [ ] Estensione `asset_detail` con `section_label`/`broadcaster` per deliverable se necessario
- [ ] Modal Associa allargato con tabella asset selezionati + anteprima best-effort
- [ ] i18n sezioni modal in 5 lingue
- [ ] Smoke Playwright (apertura modal, sezioni popolate, associate invariato da Fase B)
- [ ] Cache-buster bump

**Fase 4 — Ingest via browsing**
- [ ] Decisione whitelist root (nuova tabella vs riuso `StorageVolume`) — **da chiudere prima di codificare**
- [ ] Decisione automatico vs proposto per l'extra — **da chiudere prima di codificare**
- [ ] `app/services/media_ingest.py`: `browse()`, `ingest()`
- [ ] `GET /media/api/browse`, `POST /media/api/ingest` (gate RBAC, Form-based, path validation)
- [ ] Riuso `walk_filesystem` per scan ricorsivo sottocartelle
- [ ] Riuso `link_asset` per associazione (stessa semantica supersede di Fase B)
- [ ] Riuso flusso refer-to-sales/`JobCostLine(is_extra=True)` per l'extra — nessuna logica billing nuova
- [ ] Modal ingest UI: browser cartelle + picker già-scansionati + target esistente/nuova consegna
- [ ] i18n `media.ingest.*` in 5 lingue
- [ ] Sezione Sicurezza: whitelist, path traversal, tenant-scope, RBAC, limiti, audit
- [ ] Test backend (browse whitelist/traversal, ingest dedup, ingest+extra, tenant-scope, RBAC) + smoke Playwright
- [ ] Cache-buster bump
- [ ] Migrazione idempotente se emerge nuova colonna/tabella (whitelist root, eventuale `registered_via`)
