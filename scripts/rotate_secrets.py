"""Rotazione dei segreti di Claqo — v3.5.0-alpha.172.323.

Uso (dalla cartella di Claqo, server FERMO):

    python scripts/rotate_secrets.py --dry-run              # solo controllo
    python scripts/rotate_secrets.py --encryption-key       # nuova AI_KEY_ENCRYPTION_KEY + ricifra il DB
    python scripts/rotate_secrets.py --secret-key           # nuova SECRET_KEY (tutti rifanno il login)
    python scripts/rotate_secrets.py --revoke-google        # revoca i token Google/Microsoft salvati
                                                            # (gli utenti ricollegano gli account)

Le opzioni si possono combinare. Prima di toccare qualcosa:
- copia del database in db_snapshots/pre-rotate-<data>.db
- copia del .env in .env.backup-rotate-<data> (entrambi esclusi da git)

Dati cifrati con AI_KEY_ENCRYPTION_KEY (Fernet):
  users.mfa_secret_encrypted, user_ai_settings.api_key_encrypted,
  user_oauth_tokens.refresh_token_enc, delivery_portals.auth_config_enc,
  app_secrets.value_enc
Se anche un solo valore non si decifra con la chiave attuale, non si scrive
nulla (salvo --skip-undecryptable, che lascia quei valori come sono e li elenca).
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
import sys
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

ROOT = Path(__file__).resolve().parent.parent
ENV = ROOT / ".env"
COLUMNS = [  # tabella, colonna, chiave primaria
    ("users", "mfa_secret_encrypted", "id"),
    ("user_ai_settings", "api_key_encrypted", "id"),
    ("user_oauth_tokens", "refresh_token_enc", "id"),
    ("delivery_portals", "auth_config_enc", "id"),
    ("app_secrets", "value_enc", "key"),
]


def read_env() -> dict:
    out = {}
    for line in ENV.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^\s*([A-Z_][A-Z0-9_]*)\s*=\s*(.*)$", line)
        if m:
            out[m.group(1)] = m.group(2).strip().strip('"').strip("'")
    return out


def set_env(updates: dict) -> None:
    lines = ENV.read_text(encoding="utf-8").splitlines()
    done = set()
    for i, line in enumerate(lines):
        m = re.match(r"^\s*([A-Z_][A-Z0-9_]*)\s*=", line)
        if m and m.group(1) in updates:
            lines[i] = f"{m.group(1)}={updates[m.group(1)]}"
            done.add(m.group(1))
    for k, v in updates.items():
        if k not in done:
            lines.append(f"{k}={v}")
    ENV.write_text("\n".join(lines) + "\n", encoding="utf-8")


def fernets_for(raw: str) -> list:
    """Le due derivazioni usate in Claqo (crypto.py e oauth/portali)."""
    out = []
    if not raw:
        return out
    try:
        out.append(Fernet(raw.encode()))
    except Exception:
        pass
    out.append(Fernet(base64.urlsafe_b64encode(hashlib.sha256(raw.encode()).digest())))
    return out


def try_decrypt(fs: list, token: str):
    for f in fs:
        try:
            return f.decrypt(token.encode()).decode()
        except (InvalidToken, ValueError):
            continue
    return None


def db_path(env: dict) -> Path:
    url = os.environ.get("DATABASE_URL") or env.get("DATABASE_URL") or "sqlite:///./mediaflow.db"
    if not url.startswith("sqlite:///"):
        sys.exit("Solo database SQLite")
    p = Path(url[len("sqlite:///"):])
    return p if p.is_absolute() else (ROOT / p).resolve()


def table_exists(con, t) -> bool:
    return con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (t,)).fetchone() is not None


def column_exists(con, t, c) -> bool:
    return any(r[1] == c for r in con.execute(f"PRAGMA table_info({t})"))


def main() -> None:
    ap = argparse.ArgumentParser(description="Rotazione segreti Claqo")
    ap.add_argument("--encryption-key", action="store_true")
    ap.add_argument("--secret-key", action="store_true")
    ap.add_argument("--revoke-google", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--skip-undecryptable", action="store_true")
    ap.add_argument("--env", help="percorso del .env (default: .env di Claqo)")
    a = ap.parse_args()
    global ENV
    if a.env:
        ENV = Path(a.env).resolve()
    if not (a.encryption_key or a.secret_key or a.revoke_google or a.dry_run):
        ap.print_help()
        return

    env = read_env()
    dbp = db_path(env)
    print(f"Database: {dbp}")
    con = sqlite3.connect(dbp)
    old = fernets_for(env.get("AI_KEY_ENCRYPTION_KEY", ""))

    # 1. inventario: tutto deve decifrarsi con la chiave attuale
    plain, bad = {}, []
    for t, c, pk in COLUMNS:
        if not (table_exists(con, t) and column_exists(con, t, c)):
            continue
        for rid, val in con.execute(f"SELECT {pk}, {c} FROM {t} WHERE {c} IS NOT NULL AND {c} != ''"):
            dec = try_decrypt(old, val)
            if dec is None and t == "delivery_portals":
                try:
                    json.loads(val)       # configurazione salvata in chiaro (senza chiave)
                    dec = val
                except ValueError:
                    pass
            if dec is None:
                bad.append((t, c, rid))
            else:
                plain[(t, c, rid)] = dec
    print(f"Valori cifrati trovati: {len(plain) + len(bad)} · decifrabili: {len(plain)} · non decifrabili: {len(bad)}")
    for t, c, rid in bad:
        print(f"  ! {t}.{c} [{rid}] non si decifra con la chiave attuale")
    if a.dry_run:
        return
    if bad and a.encryption_key and not a.skip_undecryptable:
        sys.exit("Interrotto: valori non decifrabili. Rilancia con --skip-undecryptable per lasciarli invariati.")

    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    snap = ROOT / "db_snapshots" / f"pre-rotate-{ts}.db"
    snap.parent.mkdir(exist_ok=True)
    con.execute("PRAGMA wal_checkpoint(FULL)")
    shutil.copy2(dbp, snap)
    shutil.copy2(ENV, ENV.parent / f"{ENV.name}.backup-rotate-{ts}")
    print(f"Backup: {snap.name} e {ENV.name}.backup-rotate-{ts}")

    env_updates = {}
    try:
        con.execute("BEGIN")
        # 2. revoca dei token OAuth (prima della ricifratura: servono in chiaro)
        if a.revoke_google and table_exists(con, "user_oauth_tokens"):
            rows = con.execute("SELECT id, provider FROM user_oauth_tokens").fetchall()
            for rid, provider in rows:
                tok = plain.get(("user_oauth_tokens", "refresh_token_enc", rid))
                if provider == "google" and tok:
                    try:
                        req = urllib.request.Request(
                            "https://oauth2.googleapis.com/revoke",
                            data=urllib.parse.urlencode({"token": tok}).encode(), method="POST",
                            headers={"Content-Type": "application/x-www-form-urlencoded"})
                        urllib.request.urlopen(req, timeout=15).read()
                        print(f"  token Google {rid}: revocato")
                    except Exception as e:  # già revocato/scaduto: si elimina comunque
                        print(f"  token Google {rid}: revoca non confermata ({e}), eliminato")
                con.execute("DELETE FROM user_oauth_tokens WHERE id = ?", (rid,))
                plain.pop(("user_oauth_tokens", "refresh_token_enc", rid), None)
            print(f"Collegamenti OAuth eliminati: {len(rows)} (gli utenti li ricollegano da Impostazioni)")

        # 3. nuova chiave di cifratura e ricifratura
        if a.encryption_key:
            new_key = Fernet.generate_key().decode()
            nf = Fernet(new_key.encode())
            n = 0
            for (t, c, rid), val in plain.items():
                pk = next(p for tt, cc, p in COLUMNS if tt == t and cc == c)
                con.execute(f"UPDATE {t} SET {c} = ? WHERE {pk} = ?", (nf.encrypt(val.encode()).decode(), rid))
                n += 1
            # verifica prima del commit
            for (t, c, rid), val in plain.items():
                pk = next(p for tt, cc, p in COLUMNS if tt == t and cc == c)
                cur = con.execute(f"SELECT {c} FROM {t} WHERE {pk} = ?", (rid,)).fetchone()[0]
                assert nf.decrypt(cur.encode()).decode() == val
            env_updates["AI_KEY_ENCRYPTION_KEY"] = new_key
            print(f"Ricifrati {n} valori con la nuova chiave (verificati)")
        con.commit()
    except Exception:
        con.rollback()
        print("ERRORE: nessuna modifica al database (rollback). Backup intatto.")
        raise
    finally:
        con.close()

    if a.secret_key:
        env_updates["SECRET_KEY"] = secrets.token_urlsafe(48)
        print("Nuova SECRET_KEY generata: al riavvio tutti rifanno il login")
    if env_updates:
        set_env(env_updates)
        print(f".env aggiornato: {', '.join(sorted(env_updates))}")
    print("Fatto. Riavvia Claqo.")


if __name__ == "__main__":
    main()
