"""Prezzo effettivo di una riga di preventivo, per righe job e consegne.

Il preventivo applica in cascata (vedi ``quotes._recalc_quote``):
mark-up di riga (allowance), sconto di riga, sconto di categoria, sconto
pacchetto. Fino ad α.172.376 la riga job copiava il solo prezzo di listino,
quindi maturato, lotto e fattura ignoravano tutti gli sconti (F1 del test
end-to-end del 19/12: fattura 4.106,25 € invece di 3.920,62 €).

Da α.172.377 righe job e consegne nascono con il prezzo unitario effettivo:
la somma dei loro totali preventivati coincide con ``total_after_discount``
del preventivo (righe opzionali escluse), e la fattura riporta ciò che il
cliente ha accettato.
"""
from __future__ import annotations

import math

CATEGORY_FALLBACK = "Altro"


def _category(line) -> str:
    override = (getattr(line, "category_override", None) or "").strip()
    if override:
        return override
    pi = getattr(line, "price_item", None)
    if pi is not None and getattr(pi, "category", None) is not None and pi.category.name:
        return pi.category.name
    return CATEGORY_FALLBACK


def discount_changed(new: float, old) -> bool:
    """True se lo sconto cambia. NaN conta come cambiato: ogni confronto con
    NaN è falso, quindi `abs(new - old) > eps` lo lascerebbe passare."""
    return not math.isclose(new, float(old or 0.0), rel_tol=0.0, abs_tol=1e-9)


def discount_factor(line, quote=None) -> float:
    """Moltiplicatore da prezzo di listino a prezzo effettivo per ``line``."""
    q = quote if quote is not None else getattr(line, "quote", None)
    f = (1 + float(line.allowance or 0.0)) * (1 - float(line.line_discount_pct or 0.0))
    if q is not None:
        cat = (q.category_discounts or {}).get(_category(line), 0.0)
        f *= (1 - float(cat or 0.0)) * (1 + float(q.package_discount or 0.0))
    return f


def effective_unit_price(line, quote=None) -> float:
    """Prezzo unitario effettivo (4 decimali: evita scarti di arrotondamento
    sul totale quando la quantità è grande)."""
    return round(float(line.unit_price or 0.0) * discount_factor(line, quote), 4)


def overrun_unit_price(line, quote=None):
    """Prezzo della quantità oltre il quotato: il listino della riga, senza
    sconti (α.172.406, decisione di Matteo; è la clausola "secondo il corrente
    listino" dei preventivi). None se non supera il prezzo concordato: in quel
    caso vale il prezzo concordato anche oltre il quotato."""
    listino = round(float(line.unit_price or 0.0), 4)
    return listino if listino > effective_unit_price(line, quote) + 0.00005 else None


def effective_line_total(line, quote=None) -> float:
    return round(float(line.quantity or 0.0) * effective_unit_price(line, quote), 2)
