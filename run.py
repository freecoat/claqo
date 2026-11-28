"""
MediaFlow — avvio rapido
Esegui con: python run.py
"""
import os

import uvicorn
from app.config import settings

if __name__ == "__main__":
    # v3.5.0-alpha.172.323 (pentest) — l'IP del client si legge da
    # X-Forwarded-For SOLO se la connessione arriva da un proxy fidato.
    # FORWARDED_ALLOW_IPS nel .env: l'IP esatto del proxy davanti a Claqo
    # (cloudflared/nginx sulla stessa macchina = 127.0.0.1, default).
    # Senza proxy: lasciare vuoto (FORWARDED_ALLOW_IPS=) → header ignorato.
    # Mai "*": chiunque potrebbe falsificare l'IP nei registri e nelle allowlist.
    fwd = os.getenv("FORWARDED_ALLOW_IPS", "127.0.0.1").strip()
    if fwd == "*":
        raise SystemExit("FORWARDED_ALLOW_IPS=* non è consentito: indica l'IP del proxy")
    uvicorn.run(
        "app.main:app",
        host=settings.host,
        port=settings.port,
        reload=(settings.app_env == "development"),
        log_level="info",
        proxy_headers=bool(fwd),
        forwarded_allow_ips=fwd or None,
    )
