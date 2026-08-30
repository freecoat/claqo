# Post Monitor — GLOBAL POST CALENDAR: vista avanzamento generico progetti

> Spec di design. Data: 2026-08-30. Versione target: v3.5.0-alpha.172.279+.
> Origine: Matteo tiene manualmente `POST MONITOR.xlsx` (5 tab: GLOBAL POST CALENDAR,
> PROGETTI_VIDEO, SALE, PROGETTI AUDIO, PERSONALE) per una vista sintetica dello stato
> lavorazioni di tutti i progetti attivi. Questa spec copre **solo** GLOBAL POST CALENDAR.
> Le altre 4 tab sono sotto-progetti futuri separati, ognuno col suo spec quando servirà.

## Contesto e motivazione

Il foglio Excel reale (ispezionato con openpyxl) **non** è un gantt a colonne-settimana come
inizialmente ipotizzato: è una matrice **progetti (colonne) × milestone (righe)**, ogni cella
= una singola data. Righe fisse: AGREEMENT, Shooting Start/End, Editing, Soft Conform, CONFORM,
VFX START/END, Soft Color, COLOR START/END, Premix, Temp Mix, doppiaggio, montaggio start/end,
MIX START/END, Subtitles, Credits, Pre-finishing, FINISHING, DELIVERIES. ~94 colonne progetto,
1039 righe totali (comprese righe libere/annotazioni gialle).

Compilarla a mano è il problema che Matteo vuole risolvere: MediaFlow ha già Job/Booking reali
per la maggior parte di queste lavorazioni (vedi SAL, Timeline). L'obiettivo è una vista che
**deriva automaticamente** lo stato-fase dai dati già presenti, senza doppia registrazione manuale.

## Decisioni di design (concordate con Matteo)

1. **Righe = progetti** (non milestone), coerente con SAL e resto dell'app — non con
   l'orientamento colonne/righe originale del foglio Excel.
2. **Colonne = 6 fasi macro** (non le ~15 milestone puntuali del foglio):
   Riprese, Editing, Conform, VFX, Color, Audio Mix.
3. **Cella = intervallo date** (min→max derivato dai booking che matchano la fase), non una
   singola data puntuale. Colore = stato calcolato (vedi sotto).
4. **AGREEMENT è omesso in questa v1** — non ha equivalente dati oggi (data firma contratto +
   % anticipo); nessuna mappatura debole forzata.
5. **Derivazione automatica al 100%**, nessun campo manuale nuovo da compilare. Se i dati
   sorgente (booking non pianificati, JCL non linkate) sono incompleti, la cella resta vuota
   — riflette la realtà invece di inventare uno stato.

## Fonte dati per fase

| Fase | Fonte | Note |
|---|---|---|
| Riprese | `Project.shoot_start` → `Project.shoot_end` | Diretto, nessun booking coinvolto |
| Editing | Booking/JCL con lavorazione che matcha keyword `editing`/`montaggio` | |
| Conform | keyword `conform` | |
| VFX | keyword `vfx` | |
| Color | keyword `color`/`grading` | |
| Audio Mix | keyword `mix`/`doppiaggio`/`premix` | |

**Determinazione "lavorazione" di un booking** (stesso principio già usato lato client in
`_tlLavorazioneLabel`/`_tlLavorazioneKey` in `planning.html`, qui reimplementato lato server
in Python perché il grid è renderizzato server-side come SAL):
1. Se il booking ha un `assignment` collegato a una `JobCostLine`, usa `JobCostLine.description`.
2. Altrimenti usa la prima riga di `Booking.notes` (split su `\n`, prima riga = label pulita,
   pattern già stabilito da `scripts/fix_booking_notes_label.py`).
3. Match case-insensitive per substring contro le keyword della fase.

Un booking può matchare **una sola fase** (prima keyword che matcha in ordine Editing→Conform→
VFX→Color→AudioMix; nessuna sovrapposizione, evita double-count nello stesso modo in cui SAL
evita double-count sala+persona).

## Stato/colore cella

Per ogni (progetto, fase), raccolgo i booking non-cancelled che matchano (o le date dirette di
`Project.shoot_start/end` per Riprese) e calcolo:

- **Vuoto** (nessun bordo/colore, testo "—"): nessun booking/dato per questa fase+progetto.
- **Grigio** "pianificata": tutti i booking hanno `execution_status != done` e `min_date > oggi`
  (nessuna data ancora passata).
- **Blu** "in corso": tutti gli altri casi — mix di booking done/non-done, OPPURE tutti non-done
  ma con `min_date <= oggi` (lavorazione partita/in ritardo, non ancora chiusa), OPPURE oggi
  cade dentro `[min_date, max_date]`.
- **Verde** "completata": tutti i booking hanno `execution_status == done` (indipendentemente
  da `max_date` rispetto a oggi — se sono tutti done la fase è chiusa).

Riprese usa la stessa quadripartizione sulle date dirette del progetto (senza execution_status,
solo confronto con la data odierna: `shoot_end < oggi` → verde, `shoot_start <= oggi <= shoot_end`
→ blu, `shoot_start > oggi` → grigio, entrambi null → vuoto).

Tooltip cella: range date leggibile (`12/03 → 24/03`) + conteggio booking (`n. booking: 14`).

## Architettura

- **`app/services/post_monitor.py`** (nuovo) — funzione pura `grid_metrics(db) -> dict`,
  pattern gemello a `sal_metrics.matrix_metrics`. Tenant-scope via `current_tenant_id()`
  (letto dal chiamante, non hardcoded nel modulo). Ritorna:
  ```python
  {
    "phases": ["riprese", "editing", "conform", "vfx", "color", "audio_mix"],
    "projects": [
      {
        "id": 73, "code": "ART25", "title": "ARTF (Artificial)", "client": "...",
        "cells": {
          "riprese": {"status": "empty|planned|in_progress|done",
                       "start": "2026-01-12", "end": "2026-01-30", "count": 14},
          ...
        }
      },
      ...
    ]
  }
  ```
- **Router**: nuovo `app/routers/post_monitor.py` con `GET /post-monitor` (pagina HTML) e
  `GET /post-monitor/api/grid` (JSON, usato per refresh senza reload pagina — pattern già
  usato da `/finance/api/sal/*`). Include in `app/main.py` come gli altri router.
- **Template**: `app/templates/pages/post_monitor.html`, ricalcato da `sal.html` (tabella con
  righe progetto, celle colorate, filtro cliente/reparto opzionale riusando `getFilterParams`
  pattern già esistente se serve in v2 — v1 senza filtri, lista completa).
- **Menu**: nuova voce "Post Monitor" in `base.html`, sezione Operations accanto a Planning/Team.

## Righe incluse

Tutti i `Project` del tenant con `deleted_at IS NULL` (stessa regola di `matrix_metrics`),
ordinati per `Project.title` (coerente con SAL). Nessun filtro su "ha almeno una fase valorizzata"
in v1 — un progetto tutto vuoto è comunque visibile (segnala visivamente "nessuna lavorazione
pianificata", informazione utile quanto le celle piene).

## Fuori scope (v1)

- Click su cella → apertura timeline filtrata per progetto+fase (v2, se richiesto).
- Le altre 4 tab del foglio Excel (PROGETTI_VIDEO, SALE, PROGETTI AUDIO, PERSONALE).
- AGREEMENT / data firma contratto.
- Filtri cliente/reparto/anno sulla griglia (v1 mostra tutti i progetti attivi, non filtrata
  per anno come la tab Temporale del SAL).
- Export CSV/PDF della griglia.

## i18n

Intestazioni colonne (Progetto, Cliente, Riprese, Editing, Conform, VFX, Color, Audio Mix),
etichette stato (Pianificata/In corso/Completata), titolo pagina/menu: tutte nuove stringhe,
tradotte nelle 5 lingue (`it/en/fr/de/es`) in `app/static/js/i18n.js` + `data-i18n` nei template,
stesso commit di questa feature ([[feedback_i18n_always]]).

## Testing

- **Unit** su `grid_metrics`: booking sintetici per progetto con varie lavorazioni/date/
  execution_status → verifica stato calcolato per ognuna delle 4 casistiche (empty/planned/
  in_progress/done) e per Riprese (date dirette progetto).
- **Smoke browser**: `/post-monitor` carica senza errori console, tabella popolata con progetti
  reali del DB demo, tooltip funzionante.

## Convenzioni riconfermate

- Tenant filter: ogni query parte da `tenant_id == current_tenant_id()`.
- Nessuna migrazione DB: tutti i dati derivano da tabelle esistenti (Project, Job, Booking,
  JobCostLine), nessuna colonna/tabella nuova.
- Cache-buster: bump `?v={{app_version}}` in `base.html` se si tocca un file JS statico nuovo
  (v1 probabilmente non ne introduce, la pagina è server-rendered come SAL).
