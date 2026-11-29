"""Fogli di calcolo → testo leggibile dall'assistente (α.172.342).

Usato per i piani di post dei clienti (Excel allegato al Copilot o Google
Sheet scaricato da Drive). Molti piani sono diagrammi a barre: le date stanno
in una riga d'intestazione e le fasi sono celle colorate o celle unite. Per
non perdere quell'informazione:

- ogni riga elenca solo le celle piene con la lettera di colonna
  (`B: COLOR | F: ■`), così le colonne si allineano alla riga delle date;
- una cella vuota ma colorata diventa `■` seguito dal colore (`■cfe2f3`);
- il valore di una cella unita viene ripetuto su tutte le colonne che copre;
- le date diventano AAAA-MM-GG.
"""
from __future__ import annotations

import csv
import io
from datetime import date, datetime, time

MAX_ROWS = 400
MAX_COLS = 120
MAX_CHARS = 50_000


def _fmt(v) -> str:
    if v is None:
        return ""
    if isinstance(v, datetime):
        return v.date().isoformat() if v.time() == time(0) else v.strftime("%Y-%m-%d %H:%M")
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return " ".join(str(v).split())[:200]


def _fill(cell) -> str:
    f = getattr(cell, "fill", None)
    if not f or getattr(f, "fill_type", None) != "solid":
        return ""
    rgb = getattr(getattr(f, "fgColor", None), "rgb", None)
    if not isinstance(rgb, str) or len(rgb) < 6:
        return "■"
    rgb = rgb[-6:].lower()
    return "" if rgb in ("ffffff", "000000") else "■" + rgb


def xlsx_to_text(data: bytes) -> str:
    from openpyxl import load_workbook
    from openpyxl.utils import get_column_letter
    try:
        wb = load_workbook(io.BytesIO(data), data_only=True)
    except Exception as e:
        raise ValueError(f"Il file non è un Excel valido (.xlsx): {e}")
    out: list[str] = []
    for ws in wb.worksheets:
        if getattr(ws, "sheet_state", "visible") != "visible":
            continue
        n_rows, n_cols = min(ws.max_row or 0, MAX_ROWS), min(ws.max_column or 0, MAX_COLS)
        merged = {}
        for rng in ws.merged_cells.ranges:
            top = ws.cell(rng.min_row, rng.min_col).value
            if top is None:
                continue
            for r in range(rng.min_row, min(rng.max_row, n_rows) + 1):
                for c in range(rng.min_col, min(rng.max_col, n_cols) + 1):
                    merged[(r, c)] = top
        lines = []
        for r in range(1, n_rows + 1):
            parts = []
            for c in range(1, n_cols + 1):
                cell = ws.cell(r, c)
                v = cell.value if cell.value is not None else merged.get((r, c))
                txt = _fmt(v) or _fill(cell)
                if txt:
                    parts.append(f"{get_column_letter(c)}: {txt}")
            if parts:
                lines.append(f"r{r} | " + " | ".join(parts))
        if lines:
            note = " (troncato)" if (ws.max_row or 0) > MAX_ROWS or (ws.max_column or 0) > MAX_COLS else ""
            out.append(f"## Foglio: {ws.title} — {ws.max_row} righe × {ws.max_column} colonne{note}")
            out.extend(lines)
    text = "\n".join(out) or "[foglio vuoto]"
    if len(text) > MAX_CHARS:
        text = text[:MAX_CHARS] + f"\n[…troncato a {MAX_CHARS} caratteri]"
    return text


def csv_to_text(data: bytes) -> str:
    raw = data.decode("utf-8-sig", errors="replace")
    try:
        dialect = csv.Sniffer().sniff(raw[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    lines = []
    for i, row in enumerate(csv.reader(io.StringIO(raw), dialect)):
        if i >= MAX_ROWS:
            lines.append("[…altre righe non mostrate]")
            break
        cells = [f"{_col(j)}: {' '.join(v.split())[:200]}" for j, v in enumerate(row[:MAX_COLS]) if v.strip()]
        if cells:
            lines.append(f"r{i + 1} | " + " | ".join(cells))
    text = "\n".join(lines) or "[file vuoto]"
    return text[:MAX_CHARS]


def _col(j: int) -> str:
    s = ""
    j += 1
    while j:
        j, rem = divmod(j - 1, 26)
        s = chr(65 + rem) + s
    return s
