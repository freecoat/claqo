# Piano — portare la timeline su canvas senza perdere funzioni

> Stato: proposta, 25 ottobre 2026 (v3.5.0-alpha.172.294).
> Avanzamento: **fasi 0-4 fatte** in v3.5.0-alpha.172.295 (26 ott), più nudge e drag
> sulla selezione dalla fase 5. In α.172.296 il **look della vista vis** è
> stato riportato sulla canvas (preferenze ⚙ e stile label condivisi, barre,
> stati, reparti, asse): la tabella della sezione 2 descrive il look canvas
> PRIMA di quel giro ed è superata. Dalla fase 7 fatti reparti + ordine
> risorse. In α.172.297 **fase 5 fatta** (resize), in α.172.298 **fase 6**
> (ferie, timbrature, milestone), in α.172.299 **fase 7** (per progetto),
> in α.172.301 **fase 8** (contorno). Resta solo la 9 (rimozione di vis),
> **da fare solo su conferma di Matteo** dopo l'uso reale.
> Contesto: la vista `⚡ Timeline (canvas)` (`?view=canvas`) convive con
> `🧭 Timeline risorse` (vis-timeline). Questo documento è l'inventario di cosa
> fa oggi la vista vis e il piano per portarlo sulla canvas.

---

## 1. Il punto di partenza

La vista canvas oggi fa: griglia risorse × tempo, navigazione (preset
giorno/settimana/2 settimane/mese/trimestre, pan, zoom sul cursore, "Oggi"),
hover con tooltip, click → modal booking, drag per spostare (tempo e/o
risorsa) con le guardie ferie/festivo/reparto, colore per
risorsa/stato/progetto, "nascondi risorse vuote", weekend e festivi, linea
"adesso", banner di errore e di periodo vuoto.

Non fa ancora: **selezione multipla, copia/incolla, menu contestuale,
undo/redo, resize, bulk edit, sfondi ferie/timbrature, milestone,
raggruppamento per progetto, ordine risorse**.

Misure di riferimento (Chrome, copia del DB reale, luglio 2026):
814 assegnazioni caricate, 381 barre in dettaglio, paint 9,8 ms, heap 26 MB,
DOM 2 nodi. Negli stessi punti la vista vis mostra l'heatmap aggregata.

---

## 2. Il look resta questo

Non è una riscrittura grafica: il linguaggio visivo sviluppato va considerato
**congelato**, e ogni funzione nuova ci si adatta.

| elemento | regola attuale — da mantenere |
|---|---|
| barra | riempimento pieno col colore della risorsa (o stato/progetto a scelta), angoli 3px, altezza 22px su riga 34px |
| stato | banda sinistra 3px: ⏳ tentative ambra + bordo tratteggiato e opacità 0,72 · ▶ in corso arancio · ✓ fatto verde · ✗ non fatto rosso |
| priorità banda | lock viola **>** cross-reparto ambra **>** stato: una sola banda, l'allarme più grave vince |
| etichetta | progressiva: >110px codice job + lavorazione · >26px solo codice · sotto, niente (resta il tooltip) |
| testo barra | bianco con ombra scura sotto, clippato dentro la barra |
| sfondo | weekend `rgba(255,255,255,0.055)`, festivi `rgba(239,68,68,0.10)`, righe alternate `0.016`, linea "adesso" rossa 1,5px |
| gutter | 190px, barretta colore risorsa a sinistra, nome in 600/12px, sottotitolo ruolo · n° · ore in 10px |
| tooltip | un solo nodo DOM riusato, titolo + risorsa + orari + durata + stato + badge + riga hint |
| banner | rosso per errore di caricamento, neutro per "nessun booking", centrato in alto nell'area grafico |

Regole di metodo che vengono dal design attuale e vanno rispettate dalle fasi
nuove: **niente DOM proporzionale ai dati** (tutto dipinto, salvo tooltip e
menu), **niente soglie che degradano la vista**, **niente ricostruzioni**
(ogni interazione è un ridisegno su `requestAnimationFrame`).

---

## 3. L'idea che evita di riscrivere tutto

Analizzando `planning_page.js` (10.157 righe, di cui ~3.500 legate a vis), la
maggior parte del codice delle funzioni che mancano **non dipende da
vis-timeline**. Dipende da tre sole cose:

1. `window._tlInstance.getSelection() / setSelection()` — la selezione
2. `window._tlBookings` — i dati nella forma `/api/bookings`
3. `renderTimeline(true)` — il refresh

Esempi verificati nel codice:

- `tlContextMenu()` (136 righe, menu + submenu) è **DOM puro**, zero vis;
- `tlOpenBulkModal()`, `tlBulkDeleteSelection()` toccano vis solo per leggere
  la selezione;
- `tlPushUndo/tlPerformUndo/tlPerformRedo`, `tlInstantPaste`, `tlBulkPaste`,
  `_tlDoMove`, `_tlDoDuplicate`, `_tlApplyMultiMove`, il modal booking
  (`tlb*`, ~1.700 righe), il modal "Ordina risorse" sono tutti indipendenti;
- il modal dettaglio (`todoOpenDetail`) è **già** riusato dalla canvas.

Quindi: invece di riscrivere, si introduce un **adattatore** che la canvas e
la vista vis implementano entrambe, e il codice condiviso smette di parlare
con vis.

### Contratto `window.PlanningView`

```js
window.PlanningView = {
  id,                      // 'canvas' | 'timeline'
  getSelection(),          // -> [assignment_id, …]  (numerici, non 'aN')
  setSelection(ids),       // + ridisegno/sync UI
  getWindow(),             // -> {from: Date, to: Date}
  setWindow(from, to),
  refresh(preserveWindow), // -> Promise
  async getFullBookings(assignmentIds),   // forma /api/bookings
  timeAt(clientX), rowAt(clientY),        // per i drop del paste-mode
};
```

`getFullBookings()` è il pezzo che tiene insieme le due cose: la canvas
disegna dal payload compatto (`/planning/api/bookings/compact`, 59-64× più
leggero) e, **solo quando serve agire** su una selezione (incolla, bulk,
duplica), chiede i record pieni con una sola `GET /planning/api/bookings?booking_id=…`.
Verificato: `tlInstantPaste` usa `extendedProps.{resource_id, kind, job_id,
job_cost_line_id, notes}`, campi che nel compatto non ci sono per scelta.
Le selezioni sono decine di item, non migliaia: una chiamata, nessun costo.

Lavoro di adeguamento sul codice esistente: sostituire ~15 riferimenti diretti
a `_tlInstance`/`_tlBookings`/`renderTimeline` con le chiamate all'adattatore.
Nessun cambio di comportamento per la vista vis, che resta la seconda
implementazione dello stesso contratto finché non la togliamo.

---

## 4. Fasi

Ordine scelto per dipendenze reali e per dare presto le cose che Matteo ha
chiesto per nome (selezione multipla, copia/incolla, multipaste).

### Fase 0 — Adattatore (mezza giornata)

- `window.PlanningView` + registrazione da canvas e da vis.
- Generalizzare `_tlSetSel`, `tlOnSelectionChange`, la guardia della tastiera
  (oggi `view.dataset.view !== 'timeline'` → qualunque vista registrata),
  `tlOpenBulkModal`, `tlBulkDeleteSelection`, undo/redo, paste.
- `getFullBookings()` sul compatto.

Non si vede niente di nuovo a schermo, ma sblocca tutto il resto. **Da fare per primo.**

### Fase 1 — Selezione multipla (1 giorno)

- `st.selection` come `Set` di `assignment_id`; disegno: bordo bianco 2px +
  schiarita del riempimento (coerente con l'hover attuale).
- Click = seleziona uno. **Ctrl/⌘+click** = aggiungi/togli. **Shift+click** =
  intervallo sulla stessa riga. Click sul vuoto = azzera.
- **📦 Area**: trascinamento sul vuoto con modificatore (o toggle dalla
  toolbar, come oggi, tasto `S`) → rettangolo di selezione dipinto sul canvas;
  le aree successive si sommano. Sulla canvas è molto più semplice di oggi:
  niente overlay `position:fixed` da riposizionare su scroll/resize, è un
  rettangolo e un test di intersezione.
- Riuso immediato: bottoni ✏ Bulk e 🗑 Elimina in toolbar, modal bulk-edit,
  pannello selezione, contatori.
- `Esc` azzera, `Canc` elimina in blocco (una call atomica, come oggi).

### Fase 2 — Copia / incolla / multipaste (mezza giornata)

- **Ctrl+C**: copia la selezione (via `getFullBookings`) in `_tlClipboard`,
  toast con il conteggio. Clipboard condiviso fra le due viste.
- **Ctrl+V**: incolla immediato sulla stessa risorsa, +1 giorno, con ricerca
  del primo giorno libero fra +1 e +7 al conflitto (logica `tlInstantPaste`
  già scritta, riusata senza modifiche).
- **Ctrl+Shift+V**: paste-mode interattivo. Qui la canvas **migliora**
  l'esistente: invece di un cursore e un toast, si disegna l'**anteprima
  completa delle N barre** che atterrerebbero, agganciata al mouse, con le
  righe di destinazione evidenziate e il rosso sui conflitti/ferie prima del
  click. Click = incolla, `Esc` = esce.
- Menu contestuale sul vuoto: `📋 Incolla qui (N)`.

### Fase 3 — Menu contestuale (mezza giornata)

Riuso integrale di `tlContextMenu` (è DOM puro).

- Su barra: Modifica… · Stato ▸ (submenu 5 stati) · Duplica qui · Duplica
  giorno dopo · Duplica settimana dopo · Sposta su altra risorsa… · Elimina.
- Su vuoto: + Nuovo booking qui… · Incolla qui (N).
- Le azioni (`_tlDoMove`, `_tlDoDuplicate`, `_tlApplyMultiMove`) sono già
  scritte e indipendenti da vis: serve solo passare dall'adattatore.

### Fase 4 — Undo / redo (un quarto di giornata)

Lo stack (`tlPushUndo`, `tlPerformUndo/Redo`, toast con "Annulla", bottoni
toolbar, Ctrl+Z / Ctrl+Y) esiste ed è persistente. Serve solo che le mutazioni
della canvas lo alimentino e che il refresh passi dall'adattatore.

### Fase 5 — Resize e nudge (mezza giornata)

- Maniglie ai bordi della barra: hit-test ±6px, cursore `ew-resize`, ghost
  tratteggiato come il drag attuale, snap 15 min sotto i 3 giorni di vista.
- Frecce ←/→ = ±15 min. Oggi funziona **solo su un item**: sulla canvas si fa
  su tutta la selezione con una sola `multi-move` (l'endpoint esiste già).

### Fase 6 — Sfondi e milestone (tre quarti di giornata)

- **Ferie / malattia**: già scaricate (servono alle guardie del drag) ma non
  disegnate. Banda sulla riga della risorsa, tratteggio 45°, sotto le barre.
- **Festività**: già disegnate a tutta altezza, restano.
- **Timbrature HR**: sottobanda bassa nella riga, opzionale da preferenze
  (come oggi `show_punches`).
- **⭐ Milestones**: riga fissa in cima, pin con colore progetto, toggle in
  toolbar; click → modal milestone esistente.

### Fase 7 — Raggruppamento e ordinamento (mezza giornata)

- **Per progetto**: le righe diventano progetti. Il payload compatto ha già
  `project_id` in `bk`, quindi è solo un diverso raggruppamento delle stesse
  barre — nessuna chiamata nuova, nessuna heatmap di ripiego.
- **🔀 Ordina risorse** (alfabetico / categoria / manuale): il modal esiste
  ed è DOM puro, basta richiamarlo e rileggere l'ordine.

### Fase 8 — Contorno (mezza giornata)

"Vai a" data · ⛶ finestra standalone · 🏷 legenda · `?` scorciatoie ·
contatore risorse visibili · preferenze (altezza riga, stile etichette) ·
popover dettaglio risorsa al click sul gutter.

### Fase 9 — Rimozione di vis (mezza giornata)

Solo dopo che Matteo conferma che la canvas copre il quotidiano:

- via `vis-timeline-graph2d-7.7.3.min.js` (556 KB) e il CSS relativo;
- via ~3.500 righe di `planning_page.js`;
- la vista `🧭 Timeline risorse` sparisce dai tab, `?view=timeline` reindirizza
  a `?view=canvas`.

**Totale: ~5 giorni**, consegnabili uno alla volta, ciascuno verificabile da
solo.

---

## 5. Cosa NON portare

Queste funzioni esistono per compensare vis-timeline. Sulla canvas non hanno
senso, e portarle sarebbe esattamente l'appesantimento da evitare:

| funzione | perché sparisce |
|---|---|
| 🪶 **Light mode** | disattiva lo stacking O(N²) e gli sfondi. Sulla canvas le lane si calcolano una volta all'ingest: non c'è niente da disattivare |
| **Heatmap per densità** | è il ripiego che toglie il dettaglio sopra 250-600 item. La canvas disegna 381 barre in 9,8 ms. Eventualmente resta come *vista scelta*, mai come degrado automatico |
| **Coalescing dei rebuild** | non ci sono rebuild |
| **Pad di prefetch a tier, `tlPickDetailWindow`** | la finestra caricata è vista ± 60%, punto |
| **Refresh in-place incrementale** (`tlRefreshInPlace`, ~250 righe) | serviva a non ricostruire il DOM: non c'è DOM |
| **`zoomMax` e guardie anti-loop su `rangechanged`** | il limite di zoom è una costante, il pan non innesca eventi a cascata |
| **Tint CSS iniettati per risorsa/progetto** (`_tlInjectResourceTints`) | i colori si passano al contesto 2D |
| **Auto-light su N item** | niente soglie |

---

## 6. Rischi e cose da decidere

- **Accessibilità**: il canvas non è navigabile da screen reader. Oggi la
  vista vis lo è a metà (gli item sono `div` con `title`). Se serve, la strada
  è una tabella nascosta parallela — da decidere se è un requisito reale.
- **Testabilità**: le asserzioni sul canvas passano per lo stato
  (`window._pcState`, contatori, hit-test) e per il campionamento dei pixel,
  non per il DOM. I 12 test attuali seguono già questo schema; va tenuto.
- **Stampa / export PNG**: oggi non esiste su nessuna delle due viste.
  Sulla canvas sarebbe quasi gratis (`toDataURL`) — se interessa, mezza
  giornata nella Fase 8.
- **Firefox**: tutte le misure sono su Chrome. Il collo di bottiglia che
  Matteo vede è su Firefox, dove il DOM churn costa 3-10×. La canvas elimina
  proprio quello, ma **la conferma deve arrivare da una prova sua** prima di
  investire le 5 giornate.

---

## 7. Ordine consigliato

1. **Fase 0 + 1 + 2** — adattatore, selezione multipla, copia/incolla.
   È il blocco che Matteo ha chiesto per nome e che rende la canvas usabile
   davvero nel quotidiano.
2. **Fase 3 + 4** — menu contestuale e undo: a quel punto la canvas fa tutto
   quello che si fa ogni giorno.
3. Verifica sul campo. Se regge, **Fase 5-8**, poi **Fase 9**.
