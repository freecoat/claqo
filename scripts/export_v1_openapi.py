"""Integrazione PAWS fase C — esporta il contratto /v1 in docs/api/claqo-v1-openapi.json.

Da rigenerare (e consegnare al team PAWS) a ogni modifica del contratto.
Non tocca il DB: legge solo le definizioni delle rotte.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.routers.v1_sync import v1_app  # noqa: E402


def main() -> None:
    spec = v1_app.openapi()
    spec["servers"] = [{"url": "/v1", "description": "Prefisso API di sincronizzazione"}]
    out = ROOT / "docs" / "api" / "claqo-v1-openapi.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(spec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"[export_v1_openapi] {len(spec['paths'])} path -> {out.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
