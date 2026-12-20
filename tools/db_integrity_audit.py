"""Controllo di integrità del database Claqo (sola lettura).

Uso:
    python tools/db_integrity_audit.py [percorso.db] [--json]

Senza percorso usa il DB configurato (DATABASE_URL / mediaflow.db).
Non scrive nulla: apre la connessione in sola lettura.

Tre livelli di controllo:
1. riferimenti: ogni colonna con chiave esterna punta a una riga esistente
   (anche le colonne aggiunte con ALTER, dove SQLite non ha il vincolo);
2. tenant: una riga figlia sta nello stesso tenant della riga a cui punta;
3. regole di business: totali, stati e collegamenti che devono tornare
   (preventivi, job, righe di costo, lotti di fatturazione, fatture,
   pagamenti, acconti, consegne).

Ogni problema è un dict {check, severity, table, id, detail}.
severity: error (dato incoerente), warn (sospetto o da completare).
"""
from __future__ import annotations

import json
import sqlite3
import sys
from collections import Counter
from pathlib import Path

EPS = 0.011  # tolleranza arrotondamento al centesimo

# FK in cui il tenant può legittimamente differire (anagrafiche globali)
TENANT_EXEMPT_PARENTS = {"users", "tenants", "roles"}


def _tables(c):
    return {r[0] for r in c.execute("select name from sqlite_master where type='table'")}


def _cols(c, t):
    return {r[1] for r in c.execute(f'pragma table_info("{t}")')}


def check_references(c, md, out):
    existing = _tables(c)
    for t in md.tables.values():
        if t.name not in existing:
            out.append(dict(check="schema.missing_table", severity="error", table=t.name, id=None,
                            detail="tabella del modello assente nel DB"))
            continue
        cols = _cols(c, t.name)
        for col in t.columns:
            if col.name not in cols:
                out.append(dict(check="schema.missing_column", severity="error", table=t.name, id=None,
                                detail=f"colonna {col.name} assente nel DB"))
        pk = [k.name for k in t.primary_key.columns]
        pkc = pk[0] if len(pk) == 1 else "rowid"
        for fk in t.foreign_keys:
            ch, pt, pc = fk.parent.name, fk.column.table.name, fk.column.name
            if ch not in cols or pt not in existing:
                continue
            q = (f'select x."{pkc}", x."{ch}" from "{t.name}" x '
                 f'where x."{ch}" is not null and not exists '
                 f'(select 1 from "{pt}" p where p."{pc}" = x."{ch}")')
            for rid, val in c.execute(q):
                out.append(dict(check="ref.orphan", severity="error", table=t.name, id=rid,
                                detail=f"{ch}={val} → {pt}.{pc} inesistente"))
            # tenant coerente
            if "tenant_id" in cols and "tenant_id" in _cols(c, pt) and pt not in TENANT_EXEMPT_PARENTS \
                    and ch != "tenant_id":
                q = (f'select x."{pkc}", x."{ch}", x.tenant_id, p.tenant_id from "{t.name}" x '
                     f'join "{pt}" p on p."{pc}" = x."{ch}" where x.tenant_id is not p.tenant_id and p.tenant_id is not null')
                for rid, val, tc, tp in c.execute(q):
                    out.append(dict(check="tenant.mismatch", severity="error", table=t.name, id=rid,
                                    detail=f"tenant {tc} punta a {pt}#{val} del tenant {tp}"))


def _q(c, sql, *a):
    try:
        return c.execute(sql, a).fetchall()
    except sqlite3.OperationalError as e:  # colonna/tabella assente in DB vecchi
        return [("__sqlerr__", str(e))]


def _rule(out, c, check, severity, table, sql, fmt):
    for row in _q(c, sql):
        if row and row[0] == "__sqlerr__":
            out.append(dict(check=check, severity="warn", table=table, id=None, detail=f"non verificabile: {row[1]}"))
            continue
        out.append(dict(check=check, severity=severity, table=table, id=row[0], detail=fmt(row)))


def check_business(c, out):
    R = lambda *a: _rule(out, c, *a)  # noqa: E731

    # ── progetti / preventivi / job: cliente coerente lungo la catena
    R("chain.quote_client", "warn", "quotes",
      "select q.id, q.client_id, p.client_id from quotes q join projects p on p.id=q.project_id "
      "where q.client_id != p.client_id",
      lambda r: f"cliente preventivo {r[1]} ≠ cliente progetto {r[2]}")
    R("chain.job_client", "warn", "jobs",
      "select j.id, j.client_id, p.client_id from jobs j join projects p on p.id=j.project_id "
      "where j.client_id != p.client_id",
      lambda r: f"cliente job {r[1]} ≠ cliente progetto {r[2]}")
    R("chain.job_quote_project", "error", "jobs",
      "select j.id, j.project_id, q.project_id from jobs j join quotes q on q.id=j.quote_id "
      "where j.project_id != q.project_id",
      lambda r: f"job progetto {r[1]}, preventivo del progetto {r[2]}")
    R("chain.invoice_job_client", "error", "invoices",
      "select i.id, i.client_id, j.client_id from invoices i join jobs j on j.id=i.job_id "
      "where i.client_id != j.client_id",
      lambda r: f"fattura cliente {r[1]} ≠ cliente job {r[2]}")
    R("chain.invoice_project_client", "warn", "invoices",
      "select i.id, i.client_id, p.client_id from invoices i join projects p on p.id=i.project_id "
      "where i.client_id != p.client_id",
      lambda r: f"fattura cliente {r[1]} ≠ cliente progetto {r[2]}")
    R("chain.invoice_job_project", "error", "invoices",
      "select i.id, i.project_id, j.project_id from invoices i join jobs j on j.id=i.job_id "
      "where i.project_id is not null and i.project_id != j.project_id",
      lambda r: f"fattura progetto {r[1]} ≠ progetto job {r[2]}")
    R("chain.quote_line_job", "error", "job_cost_lines",
      "select l.id, ql.quote_id, j.quote_id from job_cost_lines l join jobs j on j.id=l.job_id "
      "join quote_lines ql on ql.id=l.quote_line_id where j.quote_id is not null and ql.quote_id != j.quote_id "
      "and not exists (select 1 from quotes q where q.id=ql.quote_id and q.project_id=j.project_id)",
      lambda r: f"riga costo da preventivo {r[1]} di altro progetto (job preventivo {r[2]})")
    R("project.account_manager", "warn", "projects",
      "select p.id, p.code from projects p where p.account_manager_user_id is null and p.deleted_at is null",
      lambda r: f"progetto {r[1]} senza account manager")

    # ── preventivi: totali
    R("quote.line_total", "error", "quote_lines",
      "select id, total, round(coalesce(quantity,0)*coalesce(unit_price,0)*(1+coalesce(allowance,0))"
      "*(1-coalesce(line_discount_pct,0)),2) v from quote_lines "
      f"where abs(total - round(coalesce(quantity,0)*coalesce(unit_price,0)*(1+coalesce(allowance,0))*(1-coalesce(line_discount_pct,0)),2)) > {EPS}",
      lambda r: f"totale riga {r[1]} ≠ calcolato {r[2]}")
    R("quote.vat_total", "error", "quotes",
      "select id, total_with_vat, round(total_after_discount*(1+vat_rate/100.0),2) from quotes "
      f"where abs(total_with_vat - round(total_after_discount*(1+vat_rate/100.0),2)) > {EPS}",
      lambda r: f"totale IVA {r[1]} ≠ imponibile×IVA {r[2]}")
    R("quote.gross", "error", "quotes",
      "select q.id, q.subtotal_gross, round(coalesce(sum(case when coalesce(l.is_optional,0)=0 then "
      "coalesce(l.quantity,0)*coalesce(l.unit_price,0)*(1+coalesce(l.allowance,0)) end),0),2) s "
      "from quotes q left join quote_lines l on l.quote_id=q.id group by q.id "
      f"having abs(q.subtotal_gross - s) > {EPS}",
      lambda r: f"lordo salvato {r[1]} ≠ somma righe {r[2]}")
    R("quote.gross_split", "error", "quotes",
      "select id, subtotal_gross, subtotal_gross_jcl + subtotal_gross_deliverable from quotes "
      f"where abs(subtotal_gross - subtotal_gross_jcl - subtotal_gross_deliverable) > {EPS} "
      "and (subtotal_gross_jcl != 0 or subtotal_gross_deliverable != 0)",
      lambda r: f"lordo {r[1]} ≠ lavorazioni+consegne {r[2]}")
    R("quote.superseded", "error", "quotes",
      "select q.id, q.superseded_by_id from quotes q join quotes n on n.id=q.superseded_by_id "
      "where n.project_id != q.project_id",
      lambda r: f"sostituito da preventivo {r[1]} di altro progetto")

    # ── righe di costo e consegne: stato di fatturazione
    R("jcl.billed_without_batch", "error", "job_cost_lines",
      "select id, billing_status from job_cost_lines where billing_status in ('billed','invoiced','in_batch') "
      "and billing_batch_id is null and not exists (select 1 from jcl_billed_slices s where s.job_cost_line_id=job_cost_lines.id and s.voided_at is null)",
      lambda r: f"stato {r[1]} ma nessun lotto né quota fatturata")
    R("jcl.batch_other_project", "error", "job_cost_lines",
      "select l.id, j.project_id, b.project_id from job_cost_lines l join jobs j on j.id=l.job_id "
      "join billing_batches b on b.id=l.billing_batch_id where b.project_id is not null and b.project_id != j.project_id",
      lambda r: f"riga del progetto {r[1]} in lotto del progetto {r[2]}")
    R("jcl.accrued", "warn", "job_cost_lines",
      "select id, total_accrued, round(quantity_actual*unit_price,2) from job_cost_lines "
      "where coalesce(is_lump_sum,0)=0 and coalesce(accrued_stale,0)=0 "
      f"and abs(total_accrued - round(quantity_actual*unit_price,2)) > {EPS}",
      lambda r: f"maturato {r[1]} ≠ q.tà effettiva×prezzo {r[2]}")
    R("jcl.overclosed", "error", "job_cost_lines",
      "select l.id, l.total_accrued, coalesce((select sum(s.billed_amount) from jcl_billed_slices s "
      "where s.job_cost_line_id=l.id and s.voided_at is null),0), coalesce((select sum(e.amount) from loss_entries e "
      "where e.job_cost_line_id=l.id),0) from job_cost_lines l where "
      "coalesce((select sum(s.billed_amount) from jcl_billed_slices s where s.job_cost_line_id=l.id and s.voided_at is null),0) "
      "+ coalesce((select sum(e.amount) from loss_entries e where e.job_cost_line_id=l.id),0) > l.total_accrued + 0.011 "
      "and coalesce((select sum(e.amount) from loss_entries e where e.job_cost_line_id=l.id),0) > 0",
      lambda r: f"maturato {r[1]}: fatturato {r[2]} + perso {r[3]} lo superano (sconto rifatturato?)")
    R("dlv.batch_other_project", "error", "job_deliverables",
      "select d.id, j.project_id, b.project_id from job_deliverables d join jobs j on j.id=d.job_id "
      "join billing_batches b on b.id=d.billing_batch_id where b.project_id is not null and b.project_id != j.project_id",
      lambda r: f"consegna del progetto {r[1]} in lotto del progetto {r[2]}")
    R("dlv.delivered_qty", "warn", "job_deliverables",
      "select id, quantity_delivered, quantity_planned from job_deliverables "
      "where deleted_at is null and quantity_delivered > quantity_planned * 1.5 and quantity_planned > 0",
      lambda r: f"consegnato {r[1]} molto oltre il previsto {r[2]}")

    # ── lotti di fatturazione
    R("batch.totals", "error", "billing_batches",
      "select b.id, b.total_proposed, coalesce(sum(l.total_proposed),0), b.total_approved, coalesce(sum(l.total_approved),0) "
      "from billing_batches b left join billing_batch_lines l on l.batch_id=b.id group by b.id "
      f"having abs(b.total_proposed - coalesce(sum(l.total_proposed),0)) > {EPS} "
      f"or abs(b.total_approved - coalesce(sum(l.total_approved),0)) > {EPS}",
      lambda r: f"proposto {r[1]} vs righe {r[2]}; approvato {r[3]} vs righe {r[4]}")
    R("batch.lost", "error", "billing_batches",
      "select id, total_lost, max(0, total_proposed - total_approved) from billing_batches "
      f"where abs(total_lost - max(0, total_proposed - total_approved)) > {EPS}",
      lambda r: f"perso {r[1]} ≠ proposto−approvato {r[2]}")
    R("batch.line_source", "error", "billing_batch_lines",
      "select id from billing_batch_lines where job_cost_line_id is null and job_deliverable_id is null "
      "and coalesce(is_extra,0)=0",
      lambda r: "riga senza riga di costo né consegna")
    R("batch.line_other_project", "error", "billing_batch_lines",
      "select bl.id, b.project_id, j.project_id from billing_batch_lines bl join billing_batches b on b.id=bl.batch_id "
      "join job_cost_lines l on l.id=bl.job_cost_line_id join jobs j on j.id=l.job_id "
      "where b.project_id is not null and b.project_id != j.project_id",
      lambda r: f"lotto del progetto {r[1]} con riga del progetto {r[2]}")
    R("batch.invoiced_without_invoice", "error", "billing_batches",
      "select id, status from billing_batches where status='invoiced' and invoice_id is null",
      lambda r: "lotto fatturato senza fattura")
    R("batch.invoice_cancelled", "error", "billing_batches",
      "select b.id, i.number, i.status from billing_batches b join invoices i on i.id=b.invoice_id "
      "where b.status='invoiced' and i.status in ('cancelled','draft')",
      lambda r: f"lotto fatturato ma fattura {r[1]} in stato {r[2]}")
    R("batch.invoice_client", "warn", "billing_batches",
      "select b.id, i.client_id, p.client_id from billing_batches b join invoices i on i.id=b.invoice_id "
      "join projects p on p.id=b.project_id where i.client_id != p.client_id",
      lambda r: f"fattura al cliente {r[1]}, progetto del cliente {r[2]}")
    R("batch.lines_released", "error", "job_cost_lines",
      "select l.id, b.id, b.status from job_cost_lines l join billing_batches b on b.id=l.billing_batch_id "
      "where b.status in ('cancelled','returned')",
      lambda r: f"riga ancora agganciata al lotto {r[1]} in stato {r[2]}")
    R("batch.dlv_released", "error", "job_deliverables",
      "select d.id, b.id, b.status from job_deliverables d join billing_batches b on b.id=d.billing_batch_id "
      "where b.status in ('cancelled','returned')",
      lambda r: f"consegna ancora agganciata al lotto {r[1]} in stato {r[2]}")
    R("batch.loss_unexplained", "warn", "billing_batches",
      "select b.id, b.total_lost, coalesce((select sum(e.amount) from loss_entries e join billing_batch_lines bl "
      "on bl.id=e.billing_batch_line_id where bl.batch_id=b.id),0) from billing_batches b "
      f"where b.status in ('approved','invoiced') and b.total_lost > {EPS} and coalesce((select sum(e.amount) from loss_entries e join billing_batch_lines bl "
      "on bl.id=e.billing_batch_line_id where bl.batch_id=b.id),0) = 0 "
      "and not exists (select 1 from billing_batch_events ev where ev.batch_id=b.id and ev.kind in ('line_edited','line_deferred','line_referred'))",
      lambda r: f"perdita {r[1]} senza motivo registrato")

    # ── fatture e pagamenti
    R("invoice.subtotal", "error", "invoices",
      "select i.id, i.number, i.subtotal, round(coalesce(sum(l.total),0),2) from invoices i "
      "left join invoice_lines l on l.invoice_id=i.id group by i.id having count(l.id)>0 "
      f"and abs(i.subtotal - round(coalesce(sum(l.total),0),2)) > {EPS}",
      lambda r: f"{r[1]}: imponibile {r[2]} ≠ somma righe {r[3]}")
    R("invoice.total", "error", "invoices",
      "select i.id, i.number, i.total, i.subtotal + round(coalesce(sum(round(l.total*l.vat_rate/100.0,2)),0),2) "
      "from invoices i join invoice_lines l on l.invoice_id=i.id group by i.id "
      f"having abs(i.total - (i.subtotal + round(coalesce(sum(round(l.total*l.vat_rate/100.0,2)),0),2))) > 0.02",
      lambda r: f"{r[1]}: totale {r[2]} ≠ imponibile+IVA righe {r[3]}")
    R("invoice.line_total", "error", "invoice_lines",
      "select id, total, round(quantity*unit_price*(1-coalesce(discount_pct,0)/100.0),2) from invoice_lines "
      f"where abs(total - round(quantity*unit_price*(1-coalesce(discount_pct,0)/100.0),2)) > {EPS} "
      f"and abs(total - round(quantity*unit_price*(1-coalesce(discount_pct,0)),2)) > {EPS}",
      lambda r: f"riga {r[1]} ≠ q.tà×prezzo−sconto {r[2]}")
    R("invoice.no_lines", "warn", "invoices",
      "select i.id, i.number, i.status from invoices i where i.status not in ('draft','cancelled') "
      "and not exists (select 1 from invoice_lines l where l.invoice_id=i.id)",
      lambda r: f"{r[1]} ({r[2]}) senza righe")
    R("invoice.paid_sum", "error", "invoices",
      "select i.id, i.number, i.amount_paid, coalesce((select sum(p.amount) from invoice_payments p where p.invoice_id=i.id),0) "
      "from invoices i where exists (select 1 from invoice_payments p where p.invoice_id=i.id) "
      f"and abs(i.amount_paid - coalesce((select sum(p.amount) from invoice_payments p where p.invoice_id=i.id),0)) > {EPS}",
      lambda r: f"{r[1]}: incassato {r[2]} ≠ somma pagamenti {r[3]}")
    R("invoice.overpaid", "warn", "invoices",
      f"select id, number, amount_paid, total from invoices where amount_paid > abs(total) + {EPS}",
      lambda r: f"{r[1]}: incassato {r[2]} oltre il totale {r[3]}")
    R("invoice.paid_status", "error", "invoices",
      f"select id, number, amount_paid, total from invoices where status='paid' and total > 0 and amount_paid < total - {EPS} "
      "and exists (select 1 from invoice_payments p where p.invoice_id=invoices.id)",
      lambda r: f"{r[1]}: 'pagata' ma incassato {r[2]} su {r[3]}")
    R("invoice.fully_paid_open", "warn", "invoices",
      f"select id, number, status from invoices where status in ('sent','overdue') and total > 0 and amount_paid >= total - {EPS}",
      lambda r: f"{r[1]}: incassata del tutto ma stato {r[2]}")
    R("invoice.number_dup", "error", "invoices",
      "select min(id), tenant_id, number, count(*) from invoices where number is not null and number != '' "
      "group by tenant_id, doc_type, number having count(*) > 1",
      lambda r: f"numero {r[2]} usato {r[3]} volte (tenant {r[1]})")
    R("invoice.due_before_issue", "warn", "invoices",
      "select id, number from invoices where due_date is not null and due_date < issue_date",
      lambda r: f"{r[1]}: scadenza prima dell'emissione")
    R("payment.tenant", "error", "invoice_payments",
      "select p.id, p.tenant_id, i.tenant_id from invoice_payments p join invoices i on i.id=p.invoice_id "
      "where p.tenant_id != i.tenant_id", lambda r: f"tenant {r[1]} ≠ fattura {r[2]}")
    R("payment.non_positive", "warn", "invoice_payments",
      "select id, amount from invoice_payments where amount <= 0", lambda r: f"importo {r[1]}")

    # ── quote fatturate per periodo
    R("slice.amount", "error", "jcl_billed_slices",
      "select id, billed_amount, round(billed_quantity*unit_price_snap,2) from jcl_billed_slices "
      f"where billed_amount > round(billed_quantity*unit_price_snap,2) + {EPS}",
      lambda r: f"importo {r[1]} oltre q.tà×prezzo {r[2]} (gli sconti lo riducono, non lo aumentano)")
    R("slice.period", "error", "jcl_billed_slices",
      "select id, period_start, period_end from jcl_billed_slices where period_end < period_start",
      lambda r: f"periodo invertito {r[1]}→{r[2]}")
    R("slice.overlap", "error", "jcl_billed_slices",
      "select a.id, b.id, a.job_cost_line_id from jcl_billed_slices a join jcl_billed_slices b "
      "on a.job_cost_line_id=b.job_cost_line_id and a.id<b.id and a.voided_at is null and b.voided_at is null "
      "and a.period_start <= b.period_end and b.period_start <= a.period_end",
      lambda r: f"periodo sovrapposto con quota {r[1]} (riga {r[2]}): doppia fatturazione")
    R("slice.voided_invoice", "error", "jcl_billed_slices",
      "select s.id, i.number from jcl_billed_slices s join invoices i on i.id=s.invoice_id "
      "where s.voided_at is null and i.status='cancelled'",
      lambda r: f"quota attiva su fattura annullata {r[1]}")

    # ── acconti
    R("advance.balance", "error", "advance_payments",
      "select a.id, a.balance_remaining, a.amount - coalesce((select sum(c.amount_consumed) from advance_payment_consumptions c "
      "where c.advance_payment_id=a.id),0) from advance_payments a "
      f"where abs(a.balance_remaining - (a.amount - coalesce((select sum(c.amount_consumed) from advance_payment_consumptions c where c.advance_payment_id=a.id),0))) > {EPS}",
      lambda r: f"residuo {r[1]} ≠ importo−consumi {r[2]}")
    R("advance.negative", "error", "advance_payments",
      f"select id, balance_remaining from advance_payments where balance_remaining < -{EPS}",
      lambda r: f"residuo negativo {r[1]}")
    R("advance.consumption_project", "error", "advance_payment_consumptions",
      "select c.id, a.project_id, i.project_id from advance_payment_consumptions c join advance_payments a on a.id=c.advance_payment_id "
      "join invoices i on i.id=c.invoice_id where i.project_id is not null and i.project_id != a.project_id",
      lambda r: f"acconto del progetto {r[1]} scalato da fattura del progetto {r[2]}")
    R("advance.invoice_client", "warn", "advance_payments",
      "select a.id, i.client_id, p.client_id from advance_payments a join invoices i on i.id=a.invoice_id "
      "join projects p on p.id=a.project_id where i.client_id != p.client_id",
      lambda r: f"fattura d'acconto al cliente {r[1]}, progetto del cliente {r[2]}")

    # ── perdite
    R("loss.project", "error", "loss_entries",
      "select e.id, e.project_id, j.project_id from loss_entries e join job_cost_lines l on l.id=e.job_cost_line_id "
      "join jobs j on j.id=l.job_id where e.project_id != j.project_id",
      lambda r: f"perdita sul progetto {r[1]} per riga del progetto {r[2]}")
    R("loss.non_positive", "warn", "loss_entries",
      "select id, amount from loss_entries where amount <= 0", lambda r: f"importo {r[1]}")

    # ── planning
    R("booking.dates", "error", "bookings",
      "select id, start_datetime, end_datetime from bookings where end_datetime < start_datetime",
      lambda r: f"fine {r[2]} prima dell'inizio {r[1]}")
    R("booking.dlv_job", "error", "bookings",
      "select b.id, b.job_id, d.job_id from bookings b join job_deliverables d on d.id=b.job_deliverable_id "
      "where b.job_id is not null and b.job_id != d.job_id",
      lambda r: f"prenotazione job {r[1]} su consegna del job {r[2]}")
    R("booking.jcl_job", "error", "bookings",
      "select b.id, b.job_id, l.job_id from bookings b join job_cost_lines l on l.id=b.job_cost_line_id "
      "where b.job_id is not null and b.job_id != l.job_id",
      lambda r: f"prenotazione job {r[1]} su riga del job {r[2]}")

    # ── configurazione: senza orario predefinito la pausa pranzo non si toglie
    R("config.default_hours", "warn", "tenants",
      "select t.id, t.name from tenants t where not exists (select 1 from working_hours_policies w "
      "where w.tenant_id=t.id and w.is_default=1) and exists (select 1 from resources r where r.tenant_id=t.id)",
      lambda r: f"{r[1]}: nessun orario di lavoro predefinito (9-18 conterebbe 9 ore invece di 8)")
    R("config.general_manager", "warn", "tenants",
      "select id, name from tenants where general_manager_user_id is null and coalesce(is_active,1)=1",
      lambda r: f"{r[1]}: general manager non impostato (nessun sostituto finale dell'account manager)")
    R("config.department_head", "warn", "departments",
      "select id, name from departments where head_user_id is null",
      lambda r: f"reparto {r[1]} senza responsabile")

    # ── utenti / permessi
    R("user.tenant_role", "error", "users",
      "select u.id, u.tenant_id, r.tenant_id from users u join roles r on r.id=u.role_id "
      "where r.tenant_id is not null and r.tenant_id != u.tenant_id",
      lambda r: f"ruolo di altro tenant ({r[2]})")


def run(path: str | None = None):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import logging
    logging.disable(logging.CRITICAL)
    from app.database import Base
    import app.models  # noqa: F401  registra i modelli
    if path is None:
        from app.config import settings
        url = settings.DATABASE_URL
        path = url.split("sqlite:///", 1)[1]
    c = sqlite3.connect(f"file:{Path(path).resolve().as_posix()}?mode=ro", uri=True)
    try:
        return audit_connection(c)
    finally:
        c.close()


def audit_connection(c):
    """Controlla un DB già aperto (sqlite3.Connection). Non chiude la connessione."""
    from app.database import Base
    import app.models  # noqa: F401
    out = []
    ic = c.execute("pragma integrity_check").fetchone()[0]
    if ic != "ok":
        out.append(dict(check="sqlite.integrity", severity="error", table=None, id=None, detail=ic))
    for r in c.execute("pragma foreign_key_check"):
        out.append(dict(check="sqlite.fk", severity="error", table=r[0], id=r[1], detail=f"→ {r[2]}"))
    check_references(c, Base.metadata, out)
    check_business(c, out)
    return out


def summary(out):
    cnt = Counter((f["severity"], f["check"]) for f in out)
    return sorted(cnt.items(), key=lambda kv: (kv[0][0] != "error", kv[0][1]))


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    res = run(args[0] if args else None)
    if "--json" in sys.argv:
        print(json.dumps(res, ensure_ascii=False, default=str, indent=1))
    else:
        for (sev, chk), n in summary(res):
            print(f"{sev:5} {n:5}  {chk}")
            for f in [x for x in res if x["check"] == chk][:4]:
                print(f"           {f['table']}#{f['id']}: {f['detail']}")
        print(f"totale: {sum(1 for f in res if f['severity']=='error')} errori, "
              f"{sum(1 for f in res if f['severity']=='warn')} avvisi")
