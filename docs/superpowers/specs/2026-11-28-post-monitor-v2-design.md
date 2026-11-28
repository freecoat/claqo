# Post Monitor v2 — lavagna di post-produzione

> Spec di design. Data: 2026-11-28. Versione di partenza: v3.5.0-alpha.172.324.
> Riferimento: `POST_MONITOR_GSHEETS_PME.xlsx` (Google Sheets di Matteo, 20 set 2026):
> GLOBAL POST CALENDAR v2, PROGETTI, SAL, SAL MENSILE, CONTROLLI, PME, IMPOSTAZIONI.
> Dal file originale `POST MONITOR.xlsx` (30 ago 2026): SALE, PERSONALE, PROGETTI AUDIO.
> Sostituisce la v1 (`2026-08-30-post-monitor-design.md`: 6 fasi fisse derivate).

## Decisioni di Matteo (28 nov 2026)

1. Riferimento = foglio di settembre; dal file di agosto solo SALE, PERSONALE, PROGETTI AUDIO.
2. Fasi **miste**: Claqo le ricava dalla pianificazione; si scrivono/correggono a mano
   (anche previsioni `?`); la scrittura manuale vince; le differenze restano visibili.
3. Colonne della lavagna = **progetti** (le lavorazioni/commesse del progetto sono nella scheda).
4. `+N` in cella = **N altre fasi** nella settimana oltre a quelle mostrate.
5. Richiesti anche: più milestone, interazione (clic, correzioni), export e condivisione,
   filtri, informazioni sul progetto al passaggio del mouse e al clic.

## Il foglio di riferimento (sintesi)

- **Lavagna**: righe = settimane (lunedì, gen 2026 → dic 2028), colonne = lavorazioni;
  intestazione per colonna (righe 4-24): stato, titolo, lavorazione, tipo lav., preventivo,
  importo, PO, accordo firmato, PAWS, formato, piano di post, regista, DOP, colorist,
  re-recording mixer, post SPV, producer Frame V/A, stato dati, prossima fase.
- **Celle**: una o più fasi separate da `/`, suffisso `START`/`END`, `?` = previsione
  (colore della fase, corsivo, bordo tratteggiato), `+N` = altre fasi; testo libero ammesso
  ma segnalato. Codici rapidi: `mx`, `mxs`, `mxe`, `cf?`, `co/mx`.
- **Fasi (IMPOSTAZIONI)**: 21 voci con gruppo colore, reparto (Prod/V/A/V+A), trigger di
  fatturazione e peso per l'avanzamento:

  | Fase | Gruppo | Reparto | Fatturazione | Peso % |
  |---|---|---|---|---|
  | AGREEMENT | 10 | Prod | 30% (firma accordo) | — |
  | SHOOTING | 1 | Prod | | 0 |
  | EDITING | 2 | Prod | | 0 |
  | SOFT CONFORM | 3 | V | | 1 |
  | CONFORM | 3 | V | 40% | 23 |
  | VFX | 4 | V | | 11 |
  | SOFT COLOR | 5 | V | | 1 |
  | COLOR | 5 | V | | 27 |
  | PREMIX, TEMP MIX, DOPPIAGGIO, FOLEY | 6 | A | | |
  | MIX | 6 | A | fattura audio | |
  | SUBTITLES, CREDITS | 7 | V | | |
  | PRE-FINISHING | 8 | V | | 6 |
  | FINISHING | 8 | V | | 5 |
  | DCP | 9 | V | | 8 |
  | DELIVERIES | 9 | V+A | 30% saldo | 19 |
  | ALTRO | 11 | | | |

- **Mappa PME**: etichetta lavorazione della pianificazione → fase lavagna (COLOR→COLOR,
  PRE-COLOR→SOFT COLOR, CONFORMING→CONFORM, TEST CONFORMING→SOFT CONFORM,
  ESTRAZIONE/INSERT/DOWNLOAD/Proiezione VFX→VFX, DCP/DCP 2K/DCP 4K→DCP, …), con flag Includi.
- **PME**: per settimana e lavorazione confronta "in lavagna" e "da PME":
  `scritta` (cella vuota riempita dalla pianificazione) / `manuale: non tocco`.
- **Sale disponibili**: COLOR 5, MIX 4, CONFORM 3 → occupazione per settimana, rosso se oltre.
- **CONTROLLI**: lavorazioni non in lavagna, in lavagna senza fasi, senza PO, senza accordo
  firmato, senza piano di post, senza preventivo/importo, voci non standard, previsioni
  scadute (`?` nel passato), fasi concluse da fatturare, ID ripetuti/assenti, sale oltre
  disponibilità, totale celle e previsioni.
- **SAL / SAL MENSILE**: giorni pianificati/svolti, % avanzamento pesata per fasi, valore,
  % riconosciuta SAL (manuale) e scostamento; per mese: PME vs SAL manuale e Δ cumulato.
- **SALE** (agosto): per sala e semestre giorni utili, lavorati, festività, manutenzione, persi.
- **PERSONALE** (agosto): persona × settimana → progetti.
- **PROGETTI AUDIO** (agosto): sala mix, titolo, tipo, inizio/fine mix, produzione, regia,
  supervisore, turni per sala.

## Fasi di lavoro proposte

Ogni fase: modello + migrazione automatica, API, pagina, i18n 5 lingue, test, prova nel
browser su copia del DB, versione + CHANGELOG + STATO, commit.

- **F1 — Lavagna**: catalogo fasi configurabile (le 21 sopra, colori, codici rapidi, reparto,
  peso, trigger), mappa pianificazione → fase, celle manuali per progetto × settimana,
  celle automatiche dalla pianificazione (la manuale vince, differenza segnalata),
  previsioni `?`, START/END, più fasi e `+N`. Pagina: righe settimane × colonne progetti
  (con inversione), riga "oggi", scheda progetto al passaggio del mouse, pannello al clic,
  modifica cella con codici rapidi, filtri (cliente, stato, tipo lav., reparto, producer,
  periodo, solo con attività). Sostituisce Griglia/Gantt v1 (il Gantt resta come vista).
- **F2 — Scheda lavorazione**: campi mancanti sul progetto (tipo lav., formato, PO, accordo
  firmato, piano di post, colorist, re-rec mixer, post SPV, producer V/A, note economiche,
  stato dati) + date di fatturazione per trigger (da fatture PAWS o manuali).
- **F3 — Controlli e sale**: pagina anomalie con filtri e link alla cella; occupazione sale
  per settimana rispetto alla disponibilità.
- **F4 — Avanzamento**: % pesata per fasi + SAL mensile (manuale vs calcolato), integrato
  con il modulo SAL esistente.
- **F5 — Sale, Personale, Audio**: le tre viste del file di agosto, ricavate da prenotazioni,
  indisponibilità e risorse.
- **F6 — Export e condivisione**: Excel fedele alla lavagna (colori), PDF, link in sola
  lettura con scadenza.

Opzionale: importazione una tantum delle celle già scritte nel Google Sheet.
