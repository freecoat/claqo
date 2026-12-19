"""Valori di default comuni a tutte le fatture emesse da Claqo (α.172.377).

- Termini di pagamento: quelli del progetto (``Project.billing_terms_days``,
  ereditati dal preventivo), altrimenti quelli dell'azienda
  (``Tenant.payment_terms_default``).
- Scadenza: data di emissione + termini, se chi emette non ne indica una.
  Prima restava vuota, e la FatturaPA usciva senza DataScadenzaPagamento.
- Denominazione del cliente: nome + forma giuridica, senza ripeterla se il
  nome la contiene già ("Frame Post Srl" + "Srl" dava "Frame Post Srl Srl").
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Optional


def payment_terms_for(project=None, tenant=None) -> Optional[int]:
    days = getattr(project, "billing_terms_days", None) if project is not None else None
    if days is None and tenant is not None:
        days = getattr(tenant, "payment_terms_default", None)
    return days


def default_due_date(issue_date: date, due_date: Optional[date], terms_days: Optional[int]) -> Optional[date]:
    if due_date is not None:
        return due_date
    if issue_date is None or terms_days is None:
        return None
    return issue_date + timedelta(days=int(terms_days))


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def client_legal_name(client) -> Optional[str]:
    if client is None:
        return None
    name = (client.name or "").strip()
    form = (getattr(client, "legal_form", None) or "").strip()
    if not name:
        return None
    if not form or _norm(name).endswith(_norm(form)):
        return name
    return f"{name} {form}"
