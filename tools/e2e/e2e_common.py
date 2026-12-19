"""Helper comuni per la simulazione E2E di Claqo (via HTTP, server già acceso)."""
import json
import os
import tempfile
import sys
import time
from pathlib import Path

import httpx

BASE = "http://localhost:8000"
# Risultati, PDF, XML e state.json fuori dal repository.
OUT = Path(os.environ.get("CLAQO_E2E_OUT") or Path(tempfile.gettempdir()) / "claqo-e2e")
OUT.mkdir(parents=True, exist_ok=True)
PWD = "E2e-Test!2026-pass"
RESULTS = []          # righe del report
STATE_FILE = OUT / "state.json"


def load_state():
    return json.loads(STATE_FILE.read_text(encoding="utf-8")) if STATE_FILE.exists() else {}


def save_state(s):
    STATE_FILE.write_text(json.dumps(s, indent=2, ensure_ascii=False), encoding="utf-8")


def short(r, n=300):
    try:
        t = r.text
    except Exception:
        return "?"
    return t[:n].replace("\n", " ")


def rec(phase, step, ok, detail="", severity=None, data=None):
    """ok: True / False / None (= osservazione). severity per i KO: alta/media/bassa."""
    RESULTS.append({"phase": phase, "step": step, "ok": ok, "detail": detail,
                    "severity": severity, "data": data})
    mark = {True: "OK ", False: "KO ", None: "-- "}[ok]
    sev = f" [{severity}]" if severity else ""
    print(f"{mark}{phase} | {step}{sev} :: {detail}"[:400])
    sys.stdout.flush()


def dump(name):
    p = OUT / f"results_{name}.json"
    p.write_text(json.dumps(RESULTS, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    print(f"\n{sum(1 for r in RESULTS if r['ok'] is True)} OK, "
          f"{sum(1 for r in RESULTS if r['ok'] is False)} KO, "
          f"{sum(1 for r in RESULTS if r['ok'] is None)} osservazioni -> {p}")


def login(email, password=PWD):
    c = httpx.Client(base_url=BASE, follow_redirects=False, timeout=120,
                     headers={"Accept": "application/json"})
    r = c.post("/auth/login", data={"email": email, "password": password, "next": "/dashboard"})
    if r.status_code not in (302, 303) or "access_token" not in c.cookies:
        raise RuntimeError(f"login {email} fallito: {r.status_code} {short(r)}")
    loc = r.headers.get("location", "")
    if "mfa" in loc or "change" in loc:
        raise RuntimeError(f"login {email}: redirect inatteso {loc}")
    return c


def j(r):
    try:
        return r.json()
    except Exception:
        return None
