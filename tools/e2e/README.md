# Simulazione end-to-end di Claqo

Script che percorrono via HTTP l'intera filiera, con utenti di ruoli diversi:
cliente → preventivo → job → task e booking → cost report → lotto di
fatturazione → fattura (PDF e XML FatturaPA) → Media (volume, ingest,
lettura, download) → matrice degli accessi.

Nati dal test del 2026-12-19 (report "Claqo: test end-to-end e piano
correzioni"). I controlli dei permessi stabili sono anche in
`tests/test_role_access_matrix.py`, che gira con la suite normale.

## Attenzione

Gli script **scrivono nel DB del server a cui si collegano**: creano utenti
`e2e.*@claqo.test` con una password nota, clienti, progetti, preventivi,
una fattura numerata e volumi di storage. Usarli solo su un DB di prova, e
fare prima una copia di `mediaflow.db`.

## Come si eseguono

1. Server Claqo acceso su `http://localhost:8000`.
2. Media di prova in `<OUT>/e2e_media/PRJ_E2E/consegne/` (OUT è la cartella
   dei risultati, vedi sotto). Bastano pochi file generati con ffmpeg:

   ```
   ffmpeg -f lavfi -i testsrc2=size=1920x1080:rate=25 -t 5 -pix_fmt yuv420p E2E_MASTER_1080p25.mp4
   ffmpeg -f lavfi -i sine=frequency=1000:duration=5 -ac 2 E2E_MIX_STEREO.wav
   ```

3. Dalla cartella del progetto, con il Python del `.venv`:

   ```
   set DATABASE_URL=sqlite:///C:/percorso/claqo/mediaflow.db
   set PYTHONIOENCODING=utf-8
   .venv\Scripts\python tools\e2e\e2e_1_setup_quote.py
   .venv\Scripts\python tools\e2e\e2e_2_job_billing.py
   .venv\Scripts\python tools\e2e\e2e_2b_invoice.py
   .venv\Scripts\python tools\e2e\e2e_3_media.py
   .venv\Scripts\python tools\e2e\e2e_3c_media_read.py
   .venv\Scripts\python tools\e2e\e2e_4_access.py
   .venv\Scripts\python tools\e2e\e2e_4b_verify.py
   .venv\Scripts\python tools\e2e\e2e_5_storage_fix.py
   ```

   `e2e_3b_probe.py` riproduce la lettura di file del server tramite un
   volume (problema S1): dopo la correzione α.172.376 deve fallire con 403/400.

`DATABASE_URL` serve solo a `e2e_1`, che crea o reimposta gli utenti di
prova direttamente nel DB.

## Risultati

In `CLAQO_E2E_OUT` se impostata, altrimenti in `%TEMP%\claqo-e2e`:
`results_*.json`, `access_matrix.json`, `cost_report*.json`,
`preventivo.pdf`, `fattura.pdf`, `fattura_sdi.xml`, `state.json` (gli id
creati, che le fasi successive riusano).
