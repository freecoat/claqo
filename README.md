# Claqo

Piattaforma open-source per **gestione risorse**, **pianificazione**, **rendicontazione finanziaria** e **DAM**.

## Avvio Windows

1. Installa Python 3.11+ da python.org (spunta "Add Python to PATH")
2. Estrai la cartella `claqo`
3. Doppio clic su **`Claqo.bat`** — la prima volta installa tutto, poi avvia il server e apre il browser (`Claqo.bat muto` non apre il browser). Per l'accesso da fuori: `tunnel.bat`. Manutenzione del database: `strumenti.bat`.

Oppure manualmente:
```
.venv\Scripts\activate
pip install -r requirements.txt
python scripts\seed_demo.py
python run.py
```

## Avvio macOS / Linux

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python scripts/seed_demo.py
python run.py
```

## Credenziali demo
- Admin: admin@claqo.it / admin123
- Editor: editor@claqo.it / editor123

## API PDF fattura
GET /finance/api/invoices/{id}/pdf
