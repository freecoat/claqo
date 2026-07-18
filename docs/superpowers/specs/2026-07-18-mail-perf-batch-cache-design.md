# Mail /mail Performance — Gmail Batch API + Local Metadata Cache

> Spec di design. Data: 2026-07-18. Sotto-fase perf del Client email (annunciata come "nota" in
> CHANGELOG v3.5.0-alpha.172.265: "multiselect→cestino lento" e "refresh lista lento").
> Implementa **A1 (batch)** e **A2 (cache)** in una singola iterazione, come da decisione.

## 1. Problema

Due colli di bottiglia confermati in `app/services/gmail.py` (mock singolo a `_gmail_request`, L121-137):

**B1 — refresh lista (`list_threads`, L215-253).**
`GET /threads` (L228) ritorna solo `id` + `snippet` (mai l'oggetto: commento a L189-192 in
`_thread_headers`). Per ogni thread serve `GET /threads/{id}?format=metadata` (L198-200,
`_thread_headers`). Oggi è parallelizzato con `ThreadPoolExecutor(max_workers=8)` (L247-248) — ma
restano N socket HTTP verso Google, solo con concorrenza 8. Con `maxResults=25` (default L216) →
~25 round-trip in gruppi da 8 (~1.2s a freddo, misurato, vedi commento L235-237).

**B2 — azione bulk (`apply_action`, L515-537).**
`for tid in ids:` (L520) sequenziale, un `POST /threads/{id}/modify` o `.../trash` per thread
(via `_thread_simple` L442-451 o `modify_thread` L426-439). Nessun pool: N round-trip in fila
(~20 thread → ~6s). Inoltre `get_valid_access_token(db, user_id, "google")` viene richiamato
**dentro** ogni funzione helper (`_thread_simple` L443, `modify_thread` L429) → una query/refresh
token per thread invece di una sola per l'intera chiamata `apply_action`.

Chiamante: `app/routers/mail.py`
- `GET /mail/api/threads` (L102-107) → `gmail.list_threads(...)` (B1).
- `POST /mail/api/threads/action` (L294-314) → `gmail.apply_action(...)` (B2).

## 2. Soluzione A1 — Gmail Batch endpoint

### 2.1 Endpoint e forma reale (Gmail API, NON inventata)

`POST https://gmail.googleapis.com/batch/gmail/v1`
Un'unica richiesta HTTP `multipart/mixed` con fino a 100 sotto-richieste; risposta anch'essa
`multipart/mixed` con una parte per sotto-richiesta, **nello stesso ordine** delle richieste
(Gmail garantisce l'ordine, ma il matching robusto usa comunque `Content-ID`).

**Richiesta** — `Content-Type: multipart/mixed; boundary=BOUNDARY_X`, corpo:
```
--BOUNDARY_X
Content-Type: application/http
Content-ID: <item1>

GET /gmail/v1/users/me/threads/T1?format=metadata&metadataHeaders=Subject&metadataHeaders=From&metadataHeaders=Date

--BOUNDARY_X
Content-Type: application/http
Content-ID: <item2>

POST /gmail/v1/users/me/threads/T2/modify
Content-Type: application/json

{"addLabelIds": [], "removeLabelIds": ["UNREAD"]}

--BOUNDARY_X--
```
Note reali importanti (fonti: Google Batch API docs + comportamento osservato altri client Gmail):
- Il path di ogni sotto-richiesta è **path assoluto incluso `/gmail/v1/...`**, non relativo a
  `/users/me` come fa `_gmail_request` oggi — va costruito esplicitamente nel batch helper.
- Un solo header `Authorization: Bearer <token>` sulla richiesta batch esterna copre tutte le
  sotto-richieste (stesso utente/token per tutte — vale sempre nel nostro caso, un `apply_action`
  o un `list_threads` sono sempre per un solo `user_id`).
- Ogni sotto-richiesta ha un proprio `Content-ID: <item{N}>` univoco, arbitrario ma stabile
  nell'ordine di invio, usato per correlare la risposta.

**Risposta** — `Content-Type: multipart/mixed; boundary=BOUNDARY_Y` (boundary **diverso**, letto
dall'header `Content-Type` della risposta, MAI riusato quello della richiesta). Ogni parte:
```
--BOUNDARY_Y
Content-Type: application/http
Content-ID: <response-item1>

HTTP/1.1 200 OK
Content-Type: application/json; charset=UTF-8

{"id": "T1", "messages": [...]}

--BOUNDARY_Y
Content-Type: application/http
Content-ID: <response-item2>

HTTP/1.1 404 Not Found
Content-Type: application/json; charset=UTF-8

{"error": {"code": 404, "message": "Requested entity was not found.", ...}}

--BOUNDARY_Y--
```
Punti-trappola noti del progetto (da evitare, esplicitamente richiesto dall'utente):
- Il body di ogni parte è **HTTP/1.1 status-line + header HTTP + riga vuota + JSON**, non un
  JSON nudo. Il parser deve leggere la status line per lo status code, NON assumere 200.
- `Content-ID` nella risposta è tipicamente `<response-item1>` (prefisso `response-` aggiunto da
  Google), va normalizzato per il match (`.removeprefix("response-")` o regex) — NON assumere
  uguaglianza stringa esatta con quello di richiesta.
- Il boundary va **estratto dall'header** `Content-Type` della risposta (`email.message_from_bytes`
  o parsing manuale del parametro `boundary=`), mai hardcoded.
- Errori parziali: una sotto-richiesta può fallire (404/403/500) mentre le altre riescono — il
  batch HTTP esterno risponde comunque 200. Il fallimento va gestito **per sotto-richiesta**, mai
  facendo fallire l'intero batch (coerente col contratto best-effort esistente di `gmail.py`).

### 2.2 Helper `_gmail_batch`

Nuovo, accanto a `_gmail_request` (L121), stesso principio di punto-unico-di-mock:

```python
def _gmail_batch(token: str, requests: list[dict]) -> list[dict]:
    """Esegue N richieste Gmail in UNA chiamata HTTP batch multipart/mixed.
    `requests`: [{"method": "GET"|"POST", "path": "/threads/T1", "params": {...}|None,
                  "body": {...}|None}], `path` relativo a /users/me (come _gmail_request).
    Ritorna lista dict, STESSO ORDINE degli input, uno per richiesta:
    {"status": int, "body": dict} — mai eccezione per singola sotto-richiesta.
    Solleva SOLO se la chiamata batch esterna fallisce (rete/401 sul batch stesso)."""
```
- Punto unico di mock aggiuntivo: i test mockano `_gmail_batch` a livello HTTP (costruendo un
  multipart reale, vedi Task 1) — NON un livello più alto, per evitare la regressione già successa
  con `list_threads`/`_thread_headers` (vedi `tests/test_gmail_thread_list_subject.py`, che esiste
  apposta perché un mock troppo alto aveva nascosto un bug reale).
- Split automatico: se `len(requests) > 100`, l'helper chiama sé stesso a chunk di 100 e concatena
  (limite hard Gmail Batch API).
- Timeout: stesso `timeout=20` di `_gmail_request`, ma applicato all'intera chiamata batch (un
  batch da 25-100 sotto-richieste su un solo socket può impiegare più di una singola GET — va
  monitorato in fase di smoke, non solo assunto).

### 2.3 Chiamanti che cambiano

**`list_threads` (L215-253)**: la fase enrich sostituisce il `ThreadPoolExecutor` (L247-248) con
UNA chiamata `_gmail_batch(token, [{"method": "GET", "path": f"/threads/{tid}", "params": {...}}
for tid in ids])`. Risultato: 1 round-trip invece di ~4 (25 thread / 8 worker). Il parsing dei
messaggi/header per ricavare subject/from/date/message_count/unread/starred riusa la logica già
in `_thread_headers` (L186-212) fattorizzata in una funzione pura `_parse_thread_meta(res: dict)
-> dict` (nuova, estratta da `_thread_headers` righe 201-212) così sia il path singolo (`GET
/mail/api/thread/{id}`, usa ancora `_gmail_request` diretto) sia il path batch condividono lo
stesso codice di normalizzazione (niente duplicazione, niente doppia fonte di verità sulla forma).
Fallimento per singolo thread (status != 200 nella risposta batch) → stesso fallback
`_THREAD_META_EMPTY` (L182-183) già usato oggi, log warning, thread resta in lista.

**`apply_action` (L515-537)**: `token = get_valid_access_token(db, user_id, "google")` va issato
UNA volta prima del loop (fix del secondo bug B2). Il loop costruisce la lista di sotto-richieste
(uno per `tid`, stesso mapping `_ACTION_LABELS`, L502-512) e chiama `_gmail_batch` una volta. Poi
itera sulle risposte nell'ordine per contare `ok`/`failed` (status 200/204 → ok). `trash`/`untrash`
diventano `POST /threads/{id}/trash|untrash` dentro lo stesso batch (oggi via `_thread_simple`,
L442-451, che resta per le chiamate singole non-bulk se servono altrove — verificare usi, L454-459
`trash_thread`/`untrash_thread` restano invariati per compatibilità con `empty_trash`, L487-498,
che chiama `delete_thread_forever` singolarmente per la cancellazione fisica — NON batchizzato in
questa iterazione, resta DELETE fisico uno a uno, fuori scope B2 che riguarda modify/trash).

**Firma pubblica invariata**: `list_threads(...)` e `apply_action(...)` mantengono esattamente
la stessa signature e stesso contratto di ritorno — nessuna modifica al router `mail.py` (L102-107,
L294-314) né al frontend `mail.js`.

### 2.4 Gestione errori/parziali per sotto-richiesta
- Token mancante/invalid → comportamento identico a oggi: `list_threads`/`apply_action` ritornano
  vuoto/`{"ok":0,"failed":N}` PRIMA di tentare il batch (check esistente L217-219, L518+).
- Batch HTTP esterno fallisce (rete, 401 sul batch) → intera operazione degrada come oggi
  (`list_threads` → lista vuota loggata L229-231; `apply_action` → tutti `failed`).
- Singola sotto-richiesta 404/403/400 → quel thread SOLO risulta fallito (`_THREAD_META_EMPTY` per
  list, `failed += 1` per action); gli altri non sono impattati — proprietà chiave del batch vs.
  il rischio "un errore fa fallire tutto" se si sbagliasse il parsing.

## 3. Soluzione A2 — Cache metadata locale

### 3.1 Tabella `MailThreadCache`

Nuovo model in `app/models/models.py`, pattern gemello di `Contact`/`ContactAcquisition`
(L4829-4863), SQLAlchemy 2.0 `Mapped[]`/`mapped_column`:

```python
class MailThreadCache(Base):
    """Cache locale metadata thread Gmail per /mail: elimina l'N+1 ad ogni refresh
    lista. Riempita al primo load, riconciliata via batch (solo nuovi/cambiati) ai
    refresh successivi. NON è storage del contenuto email (niente body/allegati) —
    resta coerente col design 'proxy stateless' di gmail.py: qui si cachea solo
    metadata di visualizzazione, riscrivibile in qualunque momento da Gmail."""
    __tablename__ = "mail_thread_cache"
    __table_args__ = (
        UniqueConstraint("tenant_id", "user_id", "thread_id", name="uq_mail_cache_thread"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    thread_id: Mapped[str] = mapped_column(String(64), index=True)
    subject: Mapped[str] = mapped_column(String(998), default="")   # RFC 2822 max header
    from_addr: Mapped[str] = mapped_column(String(998), default="")
    date_str: Mapped[str] = mapped_column(String(64), default="")
    snippet: Mapped[str] = mapped_column(String(500), default="")
    label_ids: Mapped[Optional[list]] = mapped_column(JSON, nullable=True, default=None)
    unread: Mapped[bool] = mapped_column(Boolean, default=False)
    starred: Mapped[bool] = mapped_column(Boolean, default=False)
    message_count: Mapped[int] = mapped_column(Integer, default=0)
    history_id: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, onupdate=now_utc)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
```
- `tenant_id` + `user_id` scope (project convention, anche se `mail.py` oggi è dichiaratamente
  "per-utente, non tenant-scoped" — la tabella lo è comunque per coerenza con TUTTE le altre
  tabelle del progetto e per isolamento multi-tenant futuro; query filtrano sempre
  `tenant_id == CURRENT_TENANT_FALLBACK` AND `user_id == user.id`).
- Niente FK verso una tabella "thread Gmail" (non esiste lato nostro: Gmail è la fonte di verità).
- `is_active=False` = soft delete per righe di thread rimossi/non più visti nella label corrente
  (mai `DELETE` fisico, convenzione soft-delete del progetto).

### 3.2 Flusso read/reconcile

`list_threads` diventa (nuova versione, stessa firma pubblica):
1. Legge da `MailThreadCache` (filtrata `tenant_id`, `user_id`, eventualmente `label_ids` contains,
   `is_active=True`) → risposta **istantanea** per il render iniziale/back-forward.
2. Chiama `GET /threads` (leggero, id+snippet, come oggi) per ottenere l'elenco **autoritativo**
   di id nella pagina corrente da Gmail.
3. Diff: `new_ids = ids_da_gmail - ids_in_cache`. Per gli id già in cache non c'è modo economico
   di sapere se sono "cambiati" senza `historyId` globale (Gmail `users.history.list`, fuori scope
   — vedi §7 A3). Per questa iterazione: **reconcile solo i nuovi** via batch A1; i thread già
   cachati mostrano i dati cache, aggiornati lazily quando l'utente li apre (`get_thread`) o quando
   un'azione bulk li tocca (§3.3).
4. Scrive/upsert in cache i thread nuovi appena arricchiti.
5. Ordinamento: usare l'ordine restituito da Gmail per la pagina corrente (autoritativo per
   paginazione/`nextPageToken`), NON un `ORDER BY` locale indipendente, altrimenti pagina 1 locale
   diverge da pagina 1 Gmail.

Caso comune (nessun thread nuovo): 1 chiamata leggera `GET /threads` + 0 chiamate metadata.
Caso "N thread nuovi": 1 chiamata batch (A1) invece di N.

### 3.3 Invalidazione su `apply_action`

Dopo il batch di A1 in `apply_action`, per ogni sotto-richiesta riuscita (status 200/204):
aggiorna la riga cache corrispondente (`label_ids`, `unread`, `starred` ricalcolati da
`_ACTION_LABELS`) SENZA una nuova chiamata Gmail. Per `trash`: `is_active=False` (o `label_ids`
+= `TRASH`). Se la sotto-richiesta fallisce per un thread, la riga cache **non** viene toccata.

### 3.4 Migrazione

`scripts/migrate_mail_thread_cache.py`, pattern `migrate_contacts_rubrica.py` (idempotente,
tabella nuova, nessuna colonna esistente da alterare):
```python
def migrate(engine) -> dict:
    from app.models.models import MailThreadCache
    insp = inspect(engine)
    if "mail_thread_cache" in insp.get_table_names():
        return {"tables_created": []}
    MailThreadCache.__table__.create(bind=engine)
    return {"tables_created": ["mail_thread_cache"]}
```
Boot auto-migrate: nuovo blocco in `main.py` `_auto_migrate_columns()` (pattern accanto a
`migrate_contacts_rubrica`). `strumenti.bat`/`strumenti.sh`: nuova voce menu.

## 4. Task list ordinata (TDD, task piccoli)

Ogni task: **test-first (fallisce) → impl minima → verde → verifica**. Nessun task mischia A1 e A2.

**Task 1 — Parser multipart/mixed risposta batch (mock forma REALE, isolato).**
Test `tests/test_gmail_batch_parser.py`: costruisce bytes-string multipart/mixed con boundary,
2-3 parti (200 OK+JSON, 404+JSON errore, caso CRLF vs LF), verifica `_parse_batch_response(raw,
boundary) -> [{"status":200,"body":{...}}, {"status":404,"body":{...}}]` in ordine, con match via
`Content-ID: <response-itemN>` anche fuori ordine. Nessuna rete. Poi impl.

**Task 2 — Costruzione richiesta multipart + `_gmail_batch` end-to-end (mock `urllib`).**
Mocka `urllib.request.urlopen`, ispeziona il body multipart costruito (N parti, boundary coerente,
un solo Authorization). Poi impl `_gmail_batch`.

**Task 3 — Split automatico >100 richieste.** 150 richieste → 2 chiamate batch (100+50).

**Task 4 — Estrarre `_parse_thread_meta` da `_thread_headers` (refactor puro, TDD sicurezza).**
`_thread_headers` diventa `_parse_thread_meta(_gmail_request(...))`. `test_gmail_thread_list_subject.py`
resta interamente verde (zero cambio comportamento).

**Task 5 — `list_threads` enrich via batch invece di `ThreadPoolExecutor`.**
Mocka `_gmail_batch`: 1 sola chiamata, N sotto-richieste, fallimento parziale = `_THREAD_META_EMPTY`.
NB: `list_labels` (L290) usa ancora `ThreadPoolExecutor` per i conteggi — fuori scope, import resta.

**Task 6 — `apply_action` via batch + hoist token.**
`get_valid_access_token` chiamato ESATTAMENTE 1 volta; `_gmail_batch` 1 volta con N sotto-richieste;
preservare caso `label_id` mancante (non parte, resta `failed`).

**Task 7 — Router smoke: nessuna regressione contratto HTTP** per `/mail/api/threads/action`.

*(fine A1 — B1/B2 risolti con 1 round-trip; A2 sotto elimina anche quell'1 quando i dati non cambiano)*

**Task 8 — Model `MailThreadCache` + migrazione idempotente.**
`tests/test_migrate_mail_thread_cache.py`: `migrate(engine)` due volte (idempotenza), colonne attese.
Poi wiring boot.

**Task 9 — Read-through cache in `list_threads` (cache hit, nessun thread nuovo).**
Cache popolata + Gmail ritorna stessi id → `_gmail_batch` NON chiamato (0 sotto-richieste), output
da cache.

**Task 10 — Reconcile-only-new (cache miss parziale).**
Cache 2 thread, Gmail 3 id → `_gmail_batch` con 1 sotto-richiesta (solo il nuovo), riga scritta.

**Task 11 — Invalidazione cache su `apply_action`.**
`read` su thread `unread=True` → post-azione `unread=False` senza chiamata Gmail extra. `trash` →
`is_active=False`. Sotto-richiesta fallita → riga invariata.

**Task 12 — Version bump + CHANGELOG + STATO.md.**
`main.py` → `3.5.0-alpha.172.266`. CHANGELOG voce in testa. STATO.md sezione mail. Commit finale.

## 5. Test plan + smoke plan

**Unit**: Task 1-11, offline, punto singolo `_gmail_batch`/`_gmail_request`.
**Regressione**: `pytest tests/test_gmail_*.py tests/test_migrate_mail_thread_cache.py -v` verde
ad ogni task (Task 4 = refactor, non deve rompere `test_gmail_thread_list_subject.py`).
**Smoke E2E**: DB reale copiato su scratch (mai il reale). Google reale in LETTURA (GET threads,
misura cold vs warm). Azioni mutanti (`apply_action`) NON contro Gmail reale di produzione — stub
`_gmail_batch` o account di test dedicato. Verificare via log `_gmail_batch` chiamato 1 volta.
Cancellare scratch a fine smoke.

## 6. Rischi / domande aperte

- **Ordine risposta batch**: matching via `Content-ID` (Task 1), non solo posizione.
- **Timeout batch grandi**: 100 sotto-richieste su un socket può superare 20s in rete lenta —
  verificare in smoke; timeout dinamico = follow-up non bloccante (25/pagina = caso comune).
- **Cache staleness senza History API**: A2 rileva solo thread nuovi/rimossi dalla pagina corrente;
  NON modifiche a thread già cachati fatte da altro client (es. lettura da telefono Gmail nativo →
  cache mostra "non letto" stantio finché quel thread non viene riaperto/ritoccato da `/mail`).
  Accettabile per questa iterazione (mitigabile con A3), **da comunicare a Matteo prima del merge**.
- **`mail_thread_cache` cresce senza bound**: nessun cleanup in questa iterazione. Follow-up se serve.
- **Tenant scope su `/mail`**: router dichiara "per-utente non tenant-scoped"; tabella ha `tenant_id`
  per coerenza ma filtro di business resta `user_id`.

## 7. Fuori scope

**A3 — Gmail History API** (`users.history.list`, persistere `historyId`, gestire history expiration
~7 giorni): eliminerebbe la `GET /threads` residua di A2. Cambio architettura più profondo, iterazione
separata dopo aver misurato A1+A2.

Nessuna nuova stringa UI (solo performance backend, `/mail` invariata all'utente) → **nessun i18n**.
Se emergesse un indicatore UI (es. "aggiornamento in corso"), 5 lingue nello stesso commit.
