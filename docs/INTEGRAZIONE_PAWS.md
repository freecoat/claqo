# Integrazione Claqo ↔ PAWS — Specifica (bozza)

> Stato: bozza per revisione CIO — 21 novembre 2026
> Contesto: PAWS è un gestionale analogo a Claqo, usato nella stessa azienda.
> PAWS oggi non ha API: verranno sviluppate. Obiettivo: sincronizzazione
> bidirezionale, il più ampia possibile, in tempo reale dove possibile.

---

## 1. Principio: un contratto unico, implementato da entrambi

Visto che le API di PAWS non esistono ancora, conviene **non** progettare due
API diverse e poi un traduttore, ma definire **un solo contratto** (OpenAPI +
formato eventi) che Claqo e PAWS implementano entrambi:

- stessi endpoint `/v1/...`, stessi schemi JSON, stessa autenticazione;
- stesso formato evento e stesso feed `/v1/events`;
- il connettore che "legge l'altro" è identico nei due sensi.

Claqo pubblica il contratto per primo (base: i modelli già esistenti),
il team PAWS lo implementa lato suo.

## 2. Perimetro dati

Richiesto: progetti, quotazioni, prenotazioni, cost report — "più si
sincronizza meglio è". Queste entità però dipendono da anagrafiche che vanno
sincronizzate per prime, altrimenti i riferimenti non si risolvono.

| Livello | Entità Claqo | Note |
|---|---|---|
| 0 — anagrafiche | `Department`, `Resource`, `Client`, `Supplier`, `PriceCategory`, `PriceItem` | prerequisito per tutto il resto |
| 1 — progetti | `Project` | |
| 2 — quotazioni | `Quote`, `QuoteLine` | |
| 3 — lavorazioni | `Job`, `JobCostLine`, `JobDeliverable` | creati dalla conversione quote → job |
| 4 — prenotazioni | `Booking`, `BookingAssignment`, `Timesheet` | fonte canonica delle ore |
| 5 — costi e fatture | `SupplierInvoice`, `Invoice`, costi reali | input del cost report; fatture emesse solo in PAWS |

**Cost report: si sincronizzano gli input, non il report.** In Claqo il cost
report è calcolato (es. `JobCostLine.quantity_actual` / `total_accrued` derivano
dai `Booking`, vedi `app/services/cost_line_sync.py`). Sincronizzare i valori
calcolati in entrambi i sensi creerebbe sovrascritture incrociate. Ogni
sistema riceve gli input (booking, ore, fatture fornitori) e ricalcola.
Se PAWS calcola diversamente, si espone il report di Claqo in sola lettura
(`GET /v1/cost-reports/{job_id}`).

## 3. Chi comanda su cosa

**Decisione (21 nov 2026, aggiornata): master per area.** Sostituisce la prima
decisione "comanda PAWS su tutto".

- **PAWS → Claqo**: quotazioni e finanza.
- **Claqo → PAWS**: attività, MAM, stato lavorazioni, risorse, personale e
  accessi, ferie e orari. Sono funzioni autogestite dal reparto, compilate in
  Claqo e "integrate" in PAWS man mano.

| Area | Master | Direzione | Entità Claqo |
|---|---|---|---|
| Clienti | PAWS | → Claqo | `clients` |
| Progetti | PAWS | → Claqo | `projects` |
| Reparti | PAWS | → Claqo | `departments` |
| Listino | PAWS | → Claqo | `price_categories`, `price_items` |
| Preventivi | PAWS | → Claqo | `quotes`, `quote_lines` |
| Commessa (testata job, budget) | PAWS | → Claqo | `jobs` |
| Task: parte quotata | PAWS | → Claqo | `job_cost_lines` (quotato) |
| Task: ore svolte, maturato | Claqo | → PAWS | `job_cost_lines` (consuntivo) |
| Fatture attive, acconti, incassi | PAWS | → Claqo | `invoices`, acconti |
| Fornitori e fatture passive | PAWS | → Claqo | `suppliers`, `supplier_invoices` |
| Hard cost collegati alle fatture passive | Claqo | → PAWS | ripartizione fatture passive sui job |
| Personale e accessi (utenti, ruoli) | Claqo | → PAWS | `users`, `roles`, `resources` (persone) |
| Risorse (sale, macchine, freelance) | Claqo | → PAWS | `resources` |
| Prenotazioni (= timeline PAWS) | Claqo | → PAWS | `bookings`, `booking_assignments` |
| Ore lavorate, timesheet, timbrature | Claqo | → PAWS | `timesheets`, `time_punches` |
| Ferie, permessi, orari | Claqo | → PAWS | indisponibilità, orari di lavoro |
| Deliverable e stato lavorazioni, QC | Claqo | → PAWS | `job_deliverables` |
| MAM / asset | Claqo | → PAWS | asset (se servono a PAWS) |

**Deliverable**: li crea Claqo a partire dalle righe dei preventivi PAWS
(righe marcate consegna). Le aggiunte manuali in Claqo tornano a PAWS tramite
prenotazioni/task, cost report e proposte di quotazioni aggiuntive.

**Accessi**: per ora si intendono gli accessi applicativi (utenti, ruoli,
stato attivo). Mai credenziali: PAWS usa il login Google, basta l'identità
(email aziendale). Accessi fisici (badge, porte) esclusi finché non deciso.

Conseguenze:
- In Claqo si bloccano (fase E) solo i record di cui PAWS è master.
- Claqo → PAWS: PAWS legge il registro modifiche di Claqo
  (`GET /v1/events` + `GET /v1/<entità>/<uuid>`), senza attendere le API PAWS.
  Il push attivo verso PAWS arriva quando PAWS avrà le sue API.

**Fatture.** La fattura si emette **solo in PAWS**: Claqo non deve generare né
inviare a SDI le fatture arrivate da PAWS (rischio di doppia emissione
fiscale). Blocco esplicito su emissione SDI e numerazione per i record con
origine PAWS.

### Riferimento: modalità possibili per il futuro bidirezionale

Per ogni entità si sceglie una modalità:

- **Master Claqo** — si modifica solo in Claqo; PAWS riceve in sola lettura.
- **Master PAWS** — viceversa.
- **Bidirezionale** — si modifica ovunque; in caso di conflitto (stesso record
  modificato da entrambe le parti prima della sincronizzazione) **nessuna
  sovrascrittura automatica**: il conflitto va in una coda di revisione e
  l'utente sceglie quale versione tenere (stesso principio "AI propone,
  utente dispone").

Proposta (superata dalla decisione "comanda PAWS", tenuta per il futuro):

| Entità | Modalità proposta | Motivo |
|---|---|---|
| Reparti, risorse, listino | Master Claqo | struttura del listino e reparti già modellata in Claqo |
| Clienti, fornitori | Bidirezionale | inseriti spesso da più persone |
| Progetti | Bidirezionale | |
| Quotazioni | Bidirezionale, bloccate dopo l'accettazione | una quote accettata non deve cambiare da un lato solo |
| Job e righe di costo | Master del sistema che ha convertito la quote | |
| Prenotazioni, ore | Bidirezionale | |
| Fatture fornitori | Da decidere con amministrazione | impatto fiscale |

## 4. Architettura

### 4.1 Identità dei record
- Ogni record sincronizzato riceve un **ID globale (UUID)**, uguale nei due sistemi.
- Tabella `external_links` (entità, id locale, uuid, sistema di origine,
  versione) per riconciliare record creati prima dell'integrazione.

### 4.2 Registro eventi (outbox)
- Ogni modifica a un'entità sincronizzata scrive una riga in
  `integration_events` **nella stessa transazione** (listener SQLAlchemy,
  stesso pattern di `app/services/qc_event_listener.py`). Nessun evento perso.
- Evento: `{id, cursor, entity, uuid, op: create|update|delete, version,
  origin, occurred_at, data}`.
- `origin` evita l'effetto eco: una modifica arrivata da PAWS non viene
  rimandata a PAWS.

### 4.3 Trasporto — periodico + tempo reale sullo stesso registro
1. **Polling** (prima fase): l'altro sistema legge
   `GET /v1/events?after=<cursor>&limit=500` ogni N secondi. Funziona in LAN
   e via internet, robusto, semplice.
2. **Webhook** (seconda fase): ogni evento viene anche spedito subito via
   `POST` firmato HMAC, con retry e backoff. Se un push fallisce, il polling
   recupera comunque: nessuna perdita di dati.

### 4.4 Scrittura
- `POST/PUT/PATCH/DELETE /v1/<entità>` in JSON (le API interne `/api/...`
  di Claqo restano invariate per l'interfaccia web).
- Ogni scrittura porta `version` attesa: se non coincide → `409 Conflict`
  → coda conflitti.
- Header `Idempotency-Key` per rendere sicuri i retry.
- Riusa la logica di business esistente (permessi, tenant, calcoli totali),
  non scrive direttamente su DB.

### 4.5 Sicurezza
- Chiavi API per sistema (`Authorization: Bearer`), salvate in hash, con
  scope per entità (es. `projects:read`, `quotes:write`), revocabili e
  ruotabili, gestite da Impostazioni.
- Log di ogni chiamata (chiave, endpoint, esito).
- LAN: sufficiente. Internet: in più HTTPS obbligatorio, allowlist IP,
  rate limit per chiave, firma HMAC sui webhook.

**Interruttore (v3.5.0-alpha.172.310):** Amministrazione → Chiavi API → "Integrazione PAWS". Default spenta. Spenta: `/v1` → 503, nessun evento registrato, dati PAWS modificabili in Claqo. Riaccensione: elenco dei record PAWS toccati in Claqo nel frattempo e conferma esplicita; PAWS recupera con `updated_since`.

**Implementato (fase A):**
- Amministrazione → Chiavi API (`/admin/api-keys`, permesso `manage_api_keys`).
- Uso: `Authorization: Bearer clq_…` su qualunque endpoint JSON (`/api/`, `/v1/`).
  Esempio: `curl -H "Authorization: Bearer clq_…" http://<host>:8000/projects/api/...`
- La chiave agisce come l'utente collegato: creare un utente dedicato
  ("PAWS integrazione") con un ruolo che abbia solo i permessi necessari.
- Allowlist IP/CIDR e scadenza opzionali; revoca e rigenerazione immediate;
  log di ogni chiamata consultabile dalla pagina.
- Una chiave non può creare o modificare altre chiavi. Pagine HTML non accessibili.
- Allowlist sull'IP del peer diretto: se in futuro Claqo sta dietro un reverse
  proxy, va configurata la fiducia nel proxy (oggi non letto X-Forwarded-For).
- Rate limit per chiave: non ancora (da fare prima dell'esposizione su internet).

## 5. Lavori preliminari emersi dall'analisi del codice

- **`updated_at` mancante** su gran parte delle entità del perimetro
  (`Quote`, `QuoteLine`, `Job`, `JobCostLine`, `Booking`,
  `BookingAssignment`, `Timesheet`, `Resource`, `SupplierInvoice`,
  `Department`). Serve per versioning e conflitti → migrazione.
- **Nessun UUID** sulle entità → colonna `uuid` + backfill.
- **Soft delete non uniforme**: `Client`, `Job`, `Booking`, `QuoteLine` non
  hanno `is_active`/`deleted_at`. Le cancellazioni vanno comunque emesse
  come evento `delete`.
- L'auth attuale legge solo il cookie `access_token` (`app/main.py`):
  va aggiunto il percorso Bearer per `/v1/`.

## 6. Caricamento iniziale e riconciliazione

I dati esistono già in PAWS (e in parte in Claqo). Prima della
sincronizzazione continua:

1. PAWS invia l'intero perimetro via `/v1/` in modalità **dry-run**: Claqo non
   scrive nulla, produce un report di abbinamento (match per codice
   progetto, numero quote, P.IVA cliente, codice voce listino):
   abbinati / nuovi / solo in Claqo / ambigui.
2. Revisione umana del report, risoluzione degli ambigui.
3. Caricamento reale: i record abbinati ricevono l'UUID di PAWS in
   `external_links`, i nuovi vengono creati.
4. Record presenti solo in Claqo: restano locali, segnalati per decisione
   (portarli in PAWS a mano o archiviarli).

Backup del DB Claqo obbligatorio prima del passo 3.

## 7. Fasi (riordinate dopo la decisione "comanda PAWS")

| Fase | Contenuto | Dipende da PAWS? |
|---|---|---|
| A ✅ | Chiavi API + auth Bearer + log chiamate (v3.5.0-alpha.172.303) | No |
| B ✅ | Migrazione `uuid` / `updated_at` / `external_links` (v3.5.0-alpha.172.303; `origin` arriva con il registro eventi, fase F) | No |
| C ◐ | API `/v1/` in **scrittura** (upsert per UUID, idempotenza) + contratto OpenAPI pubblicato al team PAWS. Blocco 1 (v3.5.0-alpha.172.304): anagrafiche + progetti. Blocco 2 (v3.5.0-alpha.172.305): preventivi + righe (totali e numero da PAWS). Blocco 3 (v3.5.0-alpha.172.306): commesse, task, deliverable (§10). Restano timeline/prenotazioni, timesheet, fatture, costi esterni | No |
| D | Dry-run e riconciliazione iniziale (§6) | Sì — PAWS deve inviare |
| E ◐ | Blocco in Claqo dei record gestiti da PAWS a livello ORM (UI, API interne, AI, processi automatici) con 409 leggibile (v3.5.0-alpha.172.309). Restano: badge "gestito da PAWS" e campi disabilitati in UI; blocco emissione SDI quando arriveranno le fatture attive | No |
| F ◐ | Registro modifiche Claqo → PAWS (`GET /v1/events`, outbox nella stessa transazione) + lettura e elenco per data delle entità master Claqo: personale, ruoli, risorse, orari, prenotazioni, assegnazioni, timesheet, timbrature, ferie/permessi, deliverable, consuntivo righe di costo, hard cost sulle fatture passive PAWS (v3.5.0-alpha.172.308) | No |
| G | Webhook in tempo reale + bidirezionale con coda conflitti | Sì |

A, B, C, E, F si possono fare subito. Il contratto della fase C è la
specifica per il team PAWS.

## 8. Decisioni prese (21 nov 2026)

1. ~~Comanda PAWS su tutto il perimetro~~ → master per area (§3): PAWS quotazioni e finanza, Claqo attività, risorse, personale, accessi, ferie e orari.
2. Fatture incluse (emissione solo in PAWS).
3. Dati esistenti in PAWS → caricamento iniziale con riconciliazione (§6).
4. Il team PAWS implementa lo stesso contratto `/v1`.

## 9. Domande ancora aperte

1. Quali dati di Claqo servono a PAWS (DAM, deliverable, QC, KDM…)? Definisce
   il perimetro della fase F.
2. ~~Prenotazioni solo in PAWS?~~ Risolto: master Claqo, → PAWS.

3. ~~Timesheet PAWS → Claqo?~~ Risolto: master Claqo, → PAWS.
4. ~~Costi esterni PAWS?~~ Risolto: hard cost Claqo collegati alle fatture passive PAWS, → PAWS.
5. Accessi fisici (badge, porte: Card manager / Open door in PAWS): inclusi negli "accessi" di Claqo?


## 10. Modello PAWS e corrispondenze (analisi su paws.frame.it, 21 nov 2026)

PAWS v3.10.16. Nessun oggetto "job": il **progetto** (codice tipo
`EBA_VID_26_POST`, cliente, unit, date, N preventivi) ha una **commessa**
(codice tipo `C_EBAVID26`, gestita in /commesse) e dei **task**.

| PAWS | Claqo | Note |
|---|---|---|
| Progetto | `projects` | |
| Preventivo (Quotes/Preventivi) | `quotes` + `quote_lines` | totali e numero da PAWS |
| Commessa del progetto | `jobs` (code = codice commessa) | 1 per progetto, creato all'invio della commessa |
| Task con ore (categoria + voce listino, inizio, ore, stato) | `job_cost_lines` | "Import from quote" in PAWS |
| Task a pezzo/forfait (non contano nelle ore) | `job_deliverables` o riga a corpo | |
| Timeline (giorni pianificati dei task) | `bookings` | blocco 4 |
| Actuals: venduto vs pianificato | calcolato in Claqo | PAWS non registra le ore svolte della post |
| Timesheet settimanali per persona | da decidere (§9.3) | |
| Cost: costi esterni stimati/effettivi | da decidere (§9.4) | costo persone interne non incluso in PAWS |
