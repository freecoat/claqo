"""Export CSV/Excel senza formule iniettate — v3.5.0-alpha.172.322 (pentest).

Un testo che inizia con = + - @ (o tab / a capo) viene eseguito come
formula da Excel e LibreOffice: un nome o una descrizione come
`=cmd|' /C calc'!A1` diventa un comando sul PC di chi apre l'export.
Si antepone un apostrofo, che il foglio di calcolo mostra come testo.
I numeri veri (int/float/Decimal) restano numeri; un testo numerico come
"-12,50" resta com'è.
"""
from __future__ import annotations

import csv
import re

_DANGEROUS = ("=", "+", "@", "\t", "\r", "\n", "＝", "＋", "＠")
_NUMERIC = re.compile(r"^[-+]?\d[\d.,\s]*%?$")
_OPS = re.compile(r"[-+*/=(|!@^&]")


def safe_cell(v):
    if not isinstance(v, str) or not v:
        return v
    if _NUMERIC.match(v):
        return v
    if v[0] in _DANGEROUS:
        return "'" + v
    # "-24 LKFS" è testo; "-1+cmd|..." è una formula
    if v[0] in ("-", "－") and _OPS.search(v[1:]):
        return "'" + v
    return v


class _SafeWriter:
    def __init__(self, w):
        self._w = w

    def writerow(self, row):
        return self._w.writerow([safe_cell(x) for x in row])

    def writerows(self, rows):
        for r in rows:
            self.writerow(r)

    def __getattr__(self, name):
        return getattr(self._w, name)


def writer(f, *args, **kwargs):
    """Come csv.writer, con le celle neutralizzate."""
    return _SafeWriter(csv.writer(f, *args, **kwargs))


class DictWriter(csv.DictWriter):
    def writerow(self, rowdict):
        return super().writerow({k: safe_cell(v) for k, v in rowdict.items()})

    def writerows(self, rowdicts):
        for r in rowdicts:
            self.writerow(r)


def sanitize_workbook(wb) -> None:
    """Da chiamare prima di wb.save(): neutralizza i testi in tutte le celle.
    Le formule scritte dal codice (es. =SUM) vanno marcate come tali da chi le
    scrive: qui si toccano solo i valori stringa, che sono dati."""
    # In .xlsx una stringa resta testo: diventa formula solo se openpyxl la
    # marca come tale (testo che inizia con "="). La si riporta a testo, senza
    # apostrofi visibili.
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for c in row:
                if c.data_type == "f" and isinstance(c.value, str):
                    c.data_type = "s"
