"""Claqo v3 — entrypoint FastAPI con AI e gerarchia Client→Project→Quote."""
from app.services.clock import now_utc
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from contextlib import asynccontextmanager
from pathlib import Path
from app.config import settings
from app.database import create_tables
from app.routers import (
    auth, resources, planning, finance, dam,
    pricelist, quotes, cost_report as cr,
    clients, projects, ai, departments, settings as settings_router,
    hr, jobs, admin, notifications as notifications_router,
    tech_sheets, team, admin_data, help as help_router,
    billing,
    planning_diag, planning_unavailabilities,
    post_monitor,  # v3.5.0-alpha.172.279 — GLOBAL POST CALENDAR, stato avanzamento generico
    delivery_templates,
    suppliers as suppliers_router,
    overhead,  # v3.5.0-alpha.87 — Pozzo costi generici / Spese aziendali
    anomalies,  # v3.5.0-alpha.89 — Workflow anomalie fatturazione (sprint S4)
    portal,    # v3.5.0-alpha.97 — Portale cliente (#10 fase A)
    platform,  # v3.5.0-alpha.104 — Super-admin platform tenant management
    holidays as holidays_router,  # v3.5.0-alpha.172.29 — Festività custom + leave balance
    tech_sheet_options,  # v3.5.0-alpha.172.34 — Dropdown options scheda tecnica + seed Netflix
    qc,  # v3.5.0-alpha.172.98 (Bundle L Stack 2) — QC event-sourced workflow
    delivery_items,  # v3.5.0-alpha.172.114 (Tier 2.1) — DeliveryItem + taxonomy router
    mobile as mobile_router,  # v3.5.0-alpha.172.158 — PWA companion staff /m
    agent_api,  # v3.5.0-alpha.172.210 (F1) — API facility-side per Claqo Agent
    storage_admin,  # v3.5.0-alpha.172.211 (F1) — Admin storage: volumi/agent/job/proposte
    kdm as kdm_router,  # v3.5.0-alpha.172.226 — KDM/DKDM request tracking
    kdm_public,  # Task 18 — Form pubblico no-auth KDM/DKDM (token capability)
    acquisitions,  # feat/acquisizioni-fase1 — Pipeline commerciale CRUD + summary + agenda
    contacts,  # feat/acquisizioni-fase1 Task 10 — Contatti multipli per cliente
    calendar as calendar_router,  # feat/calendar-phaseB Task 3 — CRUD eventi + marcatori
    documents as documents_router,  # feat/calendar-phaseB Fase D Task 3 — documenti Drive collegati
    mail as mail_router,  # feat/mail-client-phase1 — /mail webmail standalone
    email_links as email_links_router,  # feat/mail-client-phase2 — email agganciate CRM
)


def _auto_migrate_columns():
    """Auto-fix difensivo per colonne aggiunte di recente al modello.

    Idempotente. Evita crash se l'utente ha pull-ato il codice senza
    eseguire la migrazione corrispondente (caso reale single-user dev DB).
    Per cambi maggiori (nuove tabelle, FK pesanti) preferisci sempre lo
    script `scripts/migrate_*.py` esplicito. Le NUOVE tabelle introdotte
    da Base.metadata.create_all() vengono create automaticamente da
    create_tables() prima di questa funzione.
    """
    from sqlalchemy import inspect, text
    from app.database import engine
    insp = inspect(engine)
    if "users" in insp.get_table_names():
        cols = {c["name"] for c in insp.get_columns("users")}
        if "extra_permissions" not in cols:
            print("[auto-migrate] users.extra_permissions mancante -> ALTER TABLE")
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE users ADD COLUMN extra_permissions TEXT NULL"))
        # v3.5.0-alpha.70.4 — MFA TOTP
        mfa_alter = [
            ("mfa_secret_encrypted", "TEXT NULL"),
            ("mfa_enabled", "BOOLEAN NOT NULL DEFAULT 0"),
            ("mfa_enabled_at", "DATETIME NULL"),
        ]
        with engine.begin() as conn:
            for col, ddl in mfa_alter:
                if col not in cols:
                    print(f"[auto-migrate] users.{col} mancante -> ALTER TABLE")
                    conn.execute(text(f"ALTER TABLE users ADD COLUMN {col} {ddl}"))
        # v3.5.0-alpha.172.234 — motore parsing capitolati esplicito
        if "parse_ai_provider" not in cols:
            print("[auto-migrate] users.parse_ai_provider mancante -> ALTER TABLE")
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE users ADD COLUMN parse_ai_provider VARCHAR(32) NULL"))
        # v3.5.0-alpha.172.251 — firma email per-utente
        if "email_signature" not in cols:
            print("[auto-migrate] users.email_signature mancante -> ALTER TABLE")
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE users ADD COLUMN email_signature TEXT NULL"))
        # v3.5.0-alpha.172.252 — preferenze client email (JSON)
        if "mail_prefs" not in cols:
            print("[auto-migrate] users.mail_prefs mancante -> ALTER TABLE")
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE users ADD COLUMN mail_prefs JSON NULL"))
        # v3.5.0-alpha.101 — Multi-tenant HARD R-MT1: users.tenant_id FK.
        # Default=1 (tenant Default). UNIQUE switch da email globale a
        # (tenant_id, email): per SQLite serve DROP+CREATE table; qui faccio
        # solo ADD COLUMN, lo switch UNIQUE è gestito separatamente al boot
        # con CREATE INDEX UNIQUE composito (SQLite supporta multi-index).
        if "tenant_id" not in cols:
            print("[auto-migrate] users.tenant_id mancante -> ALTER TABLE")
            with engine.begin() as conn:
                conn.execute(text(
                    "ALTER TABLE users ADD COLUMN tenant_id INTEGER NOT NULL "
                    "DEFAULT 1 REFERENCES tenants(id)"
                ))
        # v3.5.0-alpha.104 — Platform admin flag
        if "is_platform_admin" not in cols:
            print("[auto-migrate] users.is_platform_admin mancante -> ALTER TABLE")
            with engine.begin() as conn:
                conn.execute(text(
                    "ALTER TABLE users ADD COLUMN is_platform_admin "
                    "BOOLEAN NOT NULL DEFAULT 0"
                ))
        # v3.5.0-alpha.109 — Bootstrap idempotente platform admin per admin
        # tenant Default. Esegue SEMPRE (no gate sul `not in cols`) per
        # gestire il caso DB importato da export ZIP che ha colonna già
        # presente ma flag mai aggiornato. Idempotente: UPDATE no-op se
        # gli admin sono già platform_admin.
        with engine.begin() as conn:
            try:
                # Check colonna esiste (post ALTER se necessario)
                cols_now = {c["name"] for c in inspect(engine).get_columns("users")}
                if "is_platform_admin" in cols_now:
                    res = conn.execute(text(
                        "UPDATE users SET is_platform_admin = 1 "
                        "WHERE tenant_id = 1 AND role = 'admin' "
                        "AND is_platform_admin = 0"
                    ))
                    if res.rowcount > 0:
                        print(f"[auto-migrate] promoted {res.rowcount} admin(s) tenant=1 to platform_admin")
            except Exception as e:
                print(f"[auto-migrate] platform_admin bootstrap FAILED: {e}")
        # Index UNIQUE composito (tenant_id, email). Sostituisce de facto il
        # vecchio UNIQUE su solo email — SQLite tiene entrambi, ma se il
        # vecchio UNIQUE è ancora attivo bloccherà inserimenti duplicati su
        # email globale anche se tenant_id diverso. Si elimina solo via
        # script di migration esplicito (scripts/migrate_user_email_unique.py).
        # Per ora aggiungo solo l'indice composto.
        with engine.begin() as conn:
            try:
                conn.execute(text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS uq_user_tenant_email "
                    "ON users(tenant_id, email)"
                ))
            except Exception as e:
                print(f"[auto-migrate] uq_user_tenant_email FAILED: {e}")
            # Drop vecchio UNIQUE su email globale (SQLite auto-named).
            # Cerca indici unique su sola colonna email.
            try:
                rows = conn.execute(text(
                    "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='users' "
                    "AND sql LIKE '%CREATE UNIQUE INDEX%' AND sql LIKE '%(email)%' "
                    "AND name != 'uq_user_tenant_email'"
                )).fetchall()
                for row in rows:
                    idx_name = row[0]
                    print(f"[auto-migrate] drop old UNIQUE index {idx_name} (email globale)")
                    conn.execute(text(f"DROP INDEX IF EXISTS {idx_name}"))
            except Exception as e:
                print(f"[auto-migrate] drop old email UNIQUE FAILED (non-bloccante): {e}")
    # v3.5.0-alpha.172.195 — Content Lockdown (TPN). Megaswitch egress cloud.
    # Default OPEN + sub True = retrocompat (tenant esistenti restano aperti).
    if "tenants" in insp.get_table_names():
        tcols = {c["name"] for c in insp.get_columns("tenants")}
        lockdown_alter = [
            ("lockdown_master", "VARCHAR(10) NOT NULL DEFAULT 'OPEN'"),
            ("cloud_ai_enabled", "BOOLEAN NOT NULL DEFAULT 1"),
            ("web_search_enabled", "BOOLEAN NOT NULL DEFAULT 1"),
            ("enrichment_enabled", "BOOLEAN NOT NULL DEFAULT 1"),
            ("lockdown_at", "DATETIME NULL"),
            ("lockdown_by", "INTEGER NULL"),
            ("lockdown_reason", "VARCHAR(255) NULL"),
            # v3.5.0-alpha.172.212 (F6 Task 3) — TPN transfer whitelist
            ("transfer_destination_whitelist", "TEXT NULL"),
        ]
        with engine.begin() as conn:
            for col, ddl in lockdown_alter:
                if col not in tcols:
                    print(f"[auto-migrate] tenants.{col} mancante -> ALTER TABLE")
                    conn.execute(text(f"ALTER TABLE tenants ADD COLUMN {col} {ddl}"))
    # v3.4.32 — Booking esecutivo (priority/execution_status/overtime_status/...)
    if "bookings" in insp.get_table_names():
        bcols = {c["name"] for c in insp.get_columns("bookings")}
        booking_alter = [
            ("priority", "VARCHAR(16) NOT NULL DEFAULT 'normal'"),
            ("execution_status", "VARCHAR(16) NOT NULL DEFAULT 'planned'"),
            ("not_done_reason", "TEXT NULL"),
            ("count_in_costs", "BOOLEAN NOT NULL DEFAULT 0"),
            ("overtime_status", "VARCHAR(16) NOT NULL DEFAULT 'none'"),
            ("original_end_datetime", "DATETIME NULL"),
            # v3.5.0-alpha.172.179 — policy ore fatturabili per-booking
            ("billable_hours_mode", "VARCHAR(16) NOT NULL DEFAULT 'max'"),
            ("billable_hours_resource_id", "INTEGER NULL REFERENCES resources(id)"),
            ("billable_hours_manual", "FLOAT NULL"),
        ]
        with engine.begin() as conn:
            for col, ddl in booking_alter:
                if col not in bcols:
                    print(f"[auto-migrate] bookings.{col} mancante -> ALTER TABLE")
                    conn.execute(text(f"ALTER TABLE bookings ADD COLUMN {col} {ddl}"))
    # v3.4.32.2 — WorkingHoursPolicy: overtime_brackets JSON + ccnl_label
    # v3.5.0-alpha.111.19 — permit_multiplier ROL ore di permesso
    if "working_hours_policies" in insp.get_table_names():
        wcols = {c["name"] for c in insp.get_columns("working_hours_policies")}
        whp_alter = [
            ("overtime_brackets", "TEXT NULL"),
            ("ccnl_label", "VARCHAR(120) NULL"),
            ("permit_multiplier", "FLOAT NOT NULL DEFAULT 1.0"),
        ]
        with engine.begin() as conn:
            for col, ddl in whp_alter:
                if col not in wcols:
                    print(f"[auto-migrate] working_hours_policies.{col} mancante -> ALTER TABLE")
                    conn.execute(text(f"ALTER TABLE working_hours_policies ADD COLUMN {col} {ddl}"))
    # v3.4.34 — Quote: category_order JSON nullable
    if "quotes" in insp.get_table_names():
        qcols = {c["name"] for c in insp.get_columns("quotes")}
        if "category_order" not in qcols:
            print("[auto-migrate] quotes.category_order mancante -> ALTER TABLE")
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE quotes ADD COLUMN category_order TEXT NULL"))
        # v3.4.50.1 — Versioning quote
        # v3.5.0-alpha.66.15.0 — sprint R1: tenant_id per scope multi-tenant
        quote_alter = [
            ("parent_quote_id", "INTEGER NULL REFERENCES quotes(id)"),
            ("superseded_by_id", "INTEGER NULL REFERENCES quotes(id)"),
            # v3.4.52 — phantom quote (reverse-flow)
            ("is_phantom", "BOOLEAN NOT NULL DEFAULT 0"),
            # α.172.415 — quotazione a consuntivo di soli extra
            ("is_extras", "BOOLEAN NOT NULL DEFAULT 0"),
            # v3.5.0-alpha.66.15.0 — tenant scope (R1)
            ("tenant_id", "INTEGER NOT NULL DEFAULT 1"),
            # v3.5.0-alpha.106 — Clausola ricarico spedizioni in quote
            ("shipping_markup_pct", "REAL NOT NULL DEFAULT 15.0"),
            # v3.5.0-alpha.171 (Sprint 2 phantom redesign): stato workflow phantom
            # + accorpamento. NULL per quote normali.
            ("phantom_status", "VARCHAR(20) NULL"),
            ("merged_into_quote_id", "INTEGER NULL REFERENCES quotes(id)"),
        ]
        with engine.begin() as conn:
            for col, ddl in quote_alter:
                if col not in qcols:
                    print(f"[auto-migrate] quotes.{col} mancante -> ALTER TABLE")
                    conn.execute(text(f"ALTER TABLE quotes ADD COLUMN {col} {ddl}"))
            # v3.5.0-alpha.171 — backfill standby + partial unique index
            # (idempotente: WHERE phantom_status IS NULL filtra solo prime esecuzioni)
            conn.execute(text(
                "UPDATE quotes SET phantom_status='standby' "
                "WHERE is_phantom = 1 AND phantom_status IS NULL"
            ))
            idx_rows = conn.execute(text(
                "SELECT name FROM sqlite_master WHERE type='index' "
                "AND name='uq_phantom_standby_per_project'"
            )).fetchall()
            if not idx_rows:
                conn.execute(text(
                    "CREATE UNIQUE INDEX uq_phantom_standby_per_project "
                    "ON quotes(tenant_id, project_id) "
                    "WHERE is_phantom = 1 AND phantom_status = 'standby' "
                    "AND deleted_at IS NULL"
                ))
                print("[auto-migrate] CREATE UNIQUE INDEX uq_phantom_standby_per_project")
            idx_rows = conn.execute(text(
                "SELECT name FROM sqlite_master WHERE type='index' "
                "AND name='ix_quotes_phantom_status'"
            )).fetchall()
            if not idx_rows:
                conn.execute(text("CREATE INDEX ix_quotes_phantom_status ON quotes(phantom_status)"))
                print("[auto-migrate] CREATE INDEX ix_quotes_phantom_status")
    # v3.4.50.1 — QuoteLine: parent_line_id per eredità righe in versioning
    # v3.5.0-alpha.27 — QuoteLine: is_optional + section_label
    # v3.5.0-alpha.64 — QuoteLine: referred_from_jcl_id (link a JCL d'origine
    # per righe [EXTRA] generate da refer-to-sales)
    if "quote_lines" in insp.get_table_names():
        qlcols = {c["name"] for c in insp.get_columns("quote_lines")}
        ql_alter = [
            ("parent_line_id", "INTEGER NULL REFERENCES quote_lines(id)"),
            ("is_optional", "BOOLEAN NOT NULL DEFAULT 0"),
            ("section_label", "VARCHAR(120) NULL"),
            ("referred_from_jcl_id", "INTEGER NULL REFERENCES job_cost_lines(id)"),
            ("extra_jcl_id", "INTEGER NULL REFERENCES job_cost_lines(id)"),
            ("extra_deliverable_id", "INTEGER NULL REFERENCES job_deliverables(id)"),
            ("extra_amount", "FLOAT NULL"),
            ("delivery_item_id", "INTEGER NULL REFERENCES delivery_items(id)"),
        ]
        with engine.begin() as conn:
            for col, ddl in ql_alter:
                if col not in qlcols:
                    print(f"[auto-migrate] quote_lines.{col} mancante -> ALTER TABLE")
                    conn.execute(text(f"ALTER TABLE quote_lines ADD COLUMN {col} {ddl}"))
    # v3.5.0 — AI tool-use nativo: stato del loop su conversazione + binding
    # tool_use_id ↔ AIAction per riprendere il loop dopo Apply.
    if "ai_conversations" in insp.get_table_names():
        accols = {c["name"] for c in insp.get_columns("ai_conversations")}
        if "tool_state" not in accols:
            print("[auto-migrate] ai_conversations.tool_state mancante -> ALTER TABLE")
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE ai_conversations ADD COLUMN tool_state TEXT NULL"))
    if "ai_actions" in insp.get_table_names():
        aacols = {c["name"] for c in insp.get_columns("ai_actions")}
        if "tool_use_id" not in aacols:
            print("[auto-migrate] ai_actions.tool_use_id mancante -> ALTER TABLE")
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE ai_actions ADD COLUMN tool_use_id VARCHAR(128) NULL"))
    # v3.5.0-alpha.28 — ClientWork: campi estesi (synopsis, release_date,
    # funding_public, cast_crew, external_links, awards)
    if "client_works" in insp.get_table_names():
        cwcols = {c["name"] for c in insp.get_columns("client_works")}
        cw_alter = [
            ("synopsis", "TEXT NULL"),
            ("release_date", "DATE NULL"),
            ("funding_public", "TEXT NULL"),
            ("cast_crew", "TEXT NULL"),
            ("external_links", "TEXT NULL"),
            ("awards", "TEXT NULL"),
        ]
        with engine.begin() as conn:
            for col, ddl in cw_alter:
                if col not in cwcols:
                    print(f"[auto-migrate] client_works.{col} mancante -> ALTER TABLE")
                    conn.execute(text(f"ALTER TABLE client_works ADD COLUMN {col} {ddl}"))
    # v3.5.0-alpha.22 — TimePunch.break_minutes (pausa pranzo opzionale)
    if "time_punches" in insp.get_table_names():
        tpcols = {c["name"] for c in insp.get_columns("time_punches")}
        if "break_minutes" not in tpcols:
            print("[auto-migrate] time_punches.break_minutes mancante -> ALTER TABLE")
            with engine.begin() as conn:
                conn.execute(text(
                    "ALTER TABLE time_punches ADD COLUMN break_minutes "
                    "INTEGER NOT NULL DEFAULT 0"))
    # v3.5.0-alpha.172.147 — Project: episodes_count (numero episodi serie)
    if "projects" in insp.get_table_names():
        pcols = {c["name"] for c in insp.get_columns("projects")}
        if "episodes_count" not in pcols:
            print("[auto-migrate] projects.episodes_count mancante -> ALTER TABLE")
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE projects ADD COLUMN episodes_count INTEGER NULL"))
    # v3.5.0-alpha.7 — Soft-delete cestino: deleted_at + deleted_by_user_id
    # su Quote. v3.5.0-alpha.8 estende a Project.
    soft_alter = [
        ("deleted_at",         "DATETIME NULL"),
        ("deleted_by_user_id", "INTEGER NULL REFERENCES users(id)"),
    ]
    for table_name in ("quotes", "projects"):
        if table_name not in insp.get_table_names():
            continue
        cols = {c["name"] for c in insp.get_columns(table_name)}
        with engine.begin() as conn:
            for col, ddl in soft_alter:
                if col not in cols:
                    print(f"[auto-migrate] {table_name}.{col} mancante -> ALTER TABLE")
                    conn.execute(text(f"ALTER TABLE {table_name} ADD COLUMN {col} {ddl}"))
    # v3.5.0-alpha.172.232 — KdmRequestLink: nome + durata/scadenza link.
    if "kdm_request_links" in insp.get_table_names():
        kcols = {c["name"] for c in insp.get_columns("kdm_request_links")}
        kdm_link_alter = [
            ("label",         "VARCHAR(255) NULL"),
            ("duration_days", "INTEGER NULL"),
            ("expires_at",    "DATETIME NULL"),
        ]
        with engine.begin() as conn:
            for col, ddl in kdm_link_alter:
                if col not in kcols:
                    print(f"[auto-migrate] kdm_request_links.{col} mancante -> ALTER TABLE")
                    conn.execute(text(f"ALTER TABLE kdm_request_links ADD COLUMN {col} {ddl}"))
    # v3.5.0-alpha.172.160 — Soft-delete categoria listino (force-delete soft).
    if "price_categories" in insp.get_table_names():
        pccols = {c["name"] for c in insp.get_columns("price_categories")}
        if "is_active" not in pccols:
            print("[auto-migrate] price_categories.is_active mancante -> ALTER TABLE")
            with engine.begin() as conn:
                conn.execute(text(
                    "ALTER TABLE price_categories ADD COLUMN is_active "
                    "BOOLEAN NOT NULL DEFAULT 1"
                ))
    # v3.5.0-alpha.46 — Cost report → Billing flow: estensione JobCostLine
    # con stato fatturazione (billing_status, billing_batch_id, billed_amount).
    # Le NUOVE tabelle billing_batches, billing_batch_lines, loss_entries vengono
    # create automaticamente da Base.metadata.create_all() prima di questo step.
    if "job_cost_lines" in insp.get_table_names():
        jclcols = {c["name"] for c in insp.get_columns("job_cost_lines")}
        jcl_alter = [
            ("billing_status",   "VARCHAR(16) NOT NULL DEFAULT 'not_billed'"),
            ("billing_batch_id", "INTEGER NULL REFERENCES billing_batches(id)"),
            ("billed_amount",    "REAL NULL"),
        ]
        with engine.begin() as conn:
            for col, ddl in jcl_alter:
                if col not in jclcols:
                    print(f"[auto-migrate] job_cost_lines.{col} mancante -> ALTER TABLE")
                    conn.execute(text(f"ALTER TABLE job_cost_lines ADD COLUMN {col} {ddl}"))
    # v3.5.0-alpha.52 — Fattura PDF formale: dati fiscali estesi su tenant,
    # client, invoice (con snapshot al momento emissione), invoice_line.
    if "tenants" in insp.get_table_names():
        tcols = {c["name"] for c in insp.get_columns("tenants")}
        t_alter = [
            ("tax_code",                "VARCHAR(50) NULL"),
            ("iban",                    "VARCHAR(40) NULL"),
            ("sdi_code",                "VARCHAR(20) NULL"),
            ("rea_number",              "VARCHAR(40) NULL"),
            ("fiscal_capital",          "VARCHAR(80) NULL"),
            ("fiscal_regime",           "VARCHAR(8) NOT NULL DEFAULT 'RF01'"),
            ("payment_terms_default",   "INTEGER NOT NULL DEFAULT 30"),
            ("payment_method_default",  "VARCHAR(80) NOT NULL DEFAULT 'Bonifico bancario'"),
            ("invoice_footer",          "TEXT NULL"),
            # v3.5.0-alpha.66.13 — Branding aziendale
            ("tagline",                 "VARCHAR(255) NULL"),
            ("brand_color",             "VARCHAR(7) NULL"),
            ("show_powered_by",         "BOOLEAN NOT NULL DEFAULT 1"),
            ("document_header",         "TEXT NULL"),
            # v3.5.0-alpha.172.365 — carattere dei PDF
            ("pdf_font",                "VARCHAR(20) NULL"),
            # v3.5.0-alpha.87 — Soglia auto-CAPEX per OverheadCost
            ("capex_threshold_eur",     "FLOAT NOT NULL DEFAULT 500.0"),
            # v3.5.0-alpha.96 — Filesystem scan whitelist path autorizzati
            ("fs_scan_allowed_paths",   "TEXT NULL"),
            # v3.5.0-alpha.172.60 — Sede strutturata + IscrizioneREA per FatturaPA
            ("street_address",          "VARCHAR(255) NULL"),
            ("zip_code",                "VARCHAR(20) NULL"),
            ("city",                    "VARCHAR(100) NULL"),
            ("province",                "VARCHAR(4) NULL"),
            ("country",                 "VARCHAR(2) NOT NULL DEFAULT 'IT'"),
            ("rea_office",              "VARCHAR(4) NULL"),
            ("rea_capital_eur",         "FLOAT NULL"),
            ("socio_unico",             "VARCHAR(2) NULL"),
            ("stato_liquidazione",      "VARCHAR(2) NOT NULL DEFAULT 'LN'"),
        ]
        with engine.begin() as conn:
            for col, ddl in t_alter:
                if col not in tcols:
                    print(f"[auto-migrate] tenants.{col} mancante -> ALTER TABLE")
                    conn.execute(text(f"ALTER TABLE tenants ADD COLUMN {col} {ddl}"))
    if "clients" in insp.get_table_names():
        ccols = {c["name"] for c in insp.get_columns("clients")}
        c_alter = [
            ("zip_code", "VARCHAR(20) NULL"),
            ("province", "VARCHAR(4) NULL"),
        ]
        with engine.begin() as conn:
            for col, ddl in c_alter:
                if col not in ccols:
                    print(f"[auto-migrate] clients.{col} mancante -> ALTER TABLE")
                    conn.execute(text(f"ALTER TABLE clients ADD COLUMN {col} {ddl}"))
    if "invoices" in insp.get_table_names():
        icols = {c["name"] for c in insp.get_columns("invoices")}
        i_alter = [
            ("doc_type",                    "VARCHAR(8) NOT NULL DEFAULT 'TD01'"),
            ("payment_method",              "VARCHAR(80) NULL"),
            ("payment_terms_days",          "INTEGER NULL"),
            ("iban_snapshot",               "VARCHAR(40) NULL"),
            ("client_legal_name_snap",      "VARCHAR(255) NULL"),
            ("client_vat_snap",             "VARCHAR(50) NULL"),
            ("client_tax_code_snap",        "VARCHAR(50) NULL"),
            ("client_pec_snap",             "VARCHAR(255) NULL"),
            ("client_sdi_snap",             "VARCHAR(20) NULL"),
            ("client_address_snap",         "TEXT NULL"),
            ("client_zip_snap",             "VARCHAR(20) NULL"),
            ("client_city_snap",            "VARCHAR(100) NULL"),
            ("client_province_snap",        "VARCHAR(4) NULL"),
            ("client_country_snap",         "VARCHAR(100) NULL"),
            ("tenant_legal_name_snap",      "VARCHAR(255) NULL"),
            ("tenant_vat_snap",             "VARCHAR(50) NULL"),
            ("tenant_tax_code_snap",        "VARCHAR(50) NULL"),
            ("tenant_address_snap",         "TEXT NULL"),
            ("tenant_email_snap",           "VARCHAR(255) NULL"),
            ("tenant_phone_snap",           "VARCHAR(50) NULL"),
            ("tenant_iban_snap",            "VARCHAR(40) NULL"),
            ("tenant_sdi_snap",             "VARCHAR(20) NULL"),
            ("tenant_rea_snap",             "VARCHAR(40) NULL"),
            ("tenant_fiscal_capital_snap",  "VARCHAR(80) NULL"),
            ("tenant_fiscal_regime_snap",   "VARCHAR(8) NULL"),
            # v3.5.0-alpha.172 (currency Task 9) — valuta display + tasso congelato emissione
            ("currency",                    "VARCHAR(3) NOT NULL DEFAULT 'EUR'"),
            ("fx_rate_to_base",             "REAL NOT NULL DEFAULT 1.0"),
            ("fx_rate_fixed_at",            "DATETIME NULL"),
        ]
        with engine.begin() as conn:
            for col, ddl in i_alter:
                if col not in icols:
                    print(f"[auto-migrate] invoices.{col} mancante -> ALTER TABLE")
                    conn.execute(text(f"ALTER TABLE invoices ADD COLUMN {col} {ddl}"))
    if "invoice_lines" in insp.get_table_names():
        ilcols = {c["name"] for c in insp.get_columns("invoice_lines")}
        il_alter = [
            ("vat_rate",     "REAL NOT NULL DEFAULT 22.0"),
            ("discount_pct", "REAL NOT NULL DEFAULT 0.0"),
        ]
        with engine.begin() as conn:
            for col, ddl in il_alter:
                if col not in ilcols:
                    print(f"[auto-migrate] invoice_lines.{col} mancante -> ALTER TABLE")
                    conn.execute(text(f"ALTER TABLE invoice_lines ADD COLUMN {col} {ddl}"))
    # v3.5.0-alpha.66.21 — α.67 cost-side: JobCostLine.total_cost_accrued.
    # v3.5.0-alpha.115 — total_cost_external (Σ supplier invoices) + accrued_stale flag
    if "job_cost_lines" in insp.get_table_names():
        jclcols = {c["name"] for c in insp.get_columns("job_cost_lines")}
        jcl_alter_115 = [
            ("total_cost_accrued", "REAL NOT NULL DEFAULT 0"),
            ("total_cost_external", "REAL NOT NULL DEFAULT 0"),
            ("accrued_stale", "BOOLEAN NOT NULL DEFAULT 0"),
            # v3.5.0-alpha.171.11 — Lavorazione interamente delegata a fornitore esterno.
            ("external_outsourced", "BOOLEAN NOT NULL DEFAULT 0"),
        ]
        with engine.begin() as conn:
            for col, ddl in jcl_alter_115:
                if col not in jclcols:
                    print(f"[auto-migrate] job_cost_lines.{col} mancante -> ALTER TABLE")
                    conn.execute(text(f"ALTER TABLE job_cost_lines ADD COLUMN {col} {ddl}"))
    # v3.5.0-alpha.66.20 — Pagamenti fattura (cashflow revenue-side).
    # Tabella invoice_payments creata automaticamente da create_all() su DB nuovi;
    # qui solo l'ALTER per la colonna denormalizzata sulla tabella esistente.
    if "invoices" in insp.get_table_names():
        icols = {c["name"] for c in insp.get_columns("invoices")}
        if "amount_paid" not in icols:
            print("[auto-migrate] invoices.amount_paid mancante -> ALTER TABLE")
            with engine.begin() as conn:
                conn.execute(text(
                    "ALTER TABLE invoices ADD COLUMN amount_paid "
                    "REAL NOT NULL DEFAULT 0"
                ))
        # v3.5.0-alpha.112 — Closing invoice flag + project link
        # v3.5.0-alpha.113 — Client admin email snapshot
        # v3.5.0-alpha.136 — Invoice.kind (regular/advance/balance) + project_id
        inv_alter_112 = [
            ("is_closing", "BOOLEAN NOT NULL DEFAULT 0"),
            ("closing_project_id", "INTEGER NULL REFERENCES projects(id)"),
            ("client_admin_email_snap", "VARCHAR(255) NULL"),
            ("kind", "VARCHAR(16) NOT NULL DEFAULT 'regular'"),
            ("project_id", "INTEGER NULL REFERENCES projects(id)"),
        ]
        with engine.begin() as conn:
            for col, ddl in inv_alter_112:
                if col not in icols:
                    print(f"[auto-migrate] invoices.{col} mancante -> ALTER TABLE")
                    conn.execute(text(f"ALTER TABLE invoices ADD COLUMN {col} {ddl}"))
    # v3.5.0-alpha.112 — Project finance closure
    if "projects" in insp.get_table_names():
        pcols = {c["name"] for c in insp.get_columns("projects")}
        proj_alter_112 = [
            ("finance_status", "VARCHAR(20) NOT NULL DEFAULT 'active'"),
            ("finance_closed_at", "DATETIME NULL"),
            ("finance_closing_invoice_id", "INTEGER NULL REFERENCES invoices(id)"),
        ]
        with engine.begin() as conn:
            for col, ddl in proj_alter_112:
                if col not in pcols:
                    print(f"[auto-migrate] projects.{col} mancante -> ALTER TABLE")
                    conn.execute(text(f"ALTER TABLE projects ADD COLUMN {col} {ddl}"))
    # v3.5.0-alpha.166 — AdvancePaymentAllocation.sort_order (preset fill_sequential)
    if "advance_payment_allocations" in insp.get_table_names():
        apacols = {c["name"] for c in insp.get_columns("advance_payment_allocations")}
        if "sort_order" not in apacols:
            print("[auto-migrate] advance_payment_allocations.sort_order mancante -> ALTER TABLE")
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE advance_payment_allocations ADD COLUMN sort_order INTEGER NULL"))
    # v3.5.0-alpha.167 — BookingAssignment.cost_rate_snap (snapshot tariffa oraria)
    if "booking_assignments" in insp.get_table_names():
        bacols = {c["name"] for c in insp.get_columns("booking_assignments")}
        if "cost_rate_snap" not in bacols:
            print("[auto-migrate] booking_assignments.cost_rate_snap mancante -> ALTER TABLE")
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE booking_assignments ADD COLUMN cost_rate_snap FLOAT NULL"))
        # v3.5.0-alpha.172.147 — BookingAssignment.response_status (risposta staff accetta/rifiuta)
        if "response_status" not in bacols:
            print("[auto-migrate] booking_assignments.response_status mancante -> ALTER TABLE")
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE booking_assignments ADD COLUMN response_status VARCHAR(16) NULL"))
    # v3.5.0-alpha.113 — SupplierInvoice.resource_id + Resource.supplier_id +
    # Client.admin_email (intestazione fattura)
    if "supplier_invoices" in insp.get_table_names():
        sicols = {c["name"] for c in insp.get_columns("supplier_invoices")}
        if "resource_id" not in sicols:
            print("[auto-migrate] supplier_invoices.resource_id mancante -> ALTER TABLE")
            with engine.begin() as conn:
                conn.execute(text(
                    "ALTER TABLE supplier_invoices ADD COLUMN resource_id "
                    "INTEGER NULL REFERENCES resources(id)"
                ))
    if "resources" in insp.get_table_names():
        rcols = {c["name"] for c in insp.get_columns("resources")}
        if "supplier_id" not in rcols:
            print("[auto-migrate] resources.supplier_id mancante -> ALTER TABLE")
            with engine.begin() as conn:
                conn.execute(text(
                    "ALTER TABLE resources ADD COLUMN supplier_id "
                    "INTEGER NULL REFERENCES suppliers(id)"
                ))
    if "clients" in insp.get_table_names():
        ccols = {c["name"] for c in insp.get_columns("clients")}
        if "admin_email" not in ccols:
            print("[auto-migrate] clients.admin_email mancante -> ALTER TABLE")
            with engine.begin() as conn:
                conn.execute(text(
                    "ALTER TABLE clients ADD COLUMN admin_email VARCHAR(255) NULL"
                ))
    # v3.5.0-alpha.69.1 — Backfill InvoicePayment per fatture legacy pagate
    # senza riga di pagamento. Senza questo backfill, /finance/cashflow
    # mostra 0 incassato per fatture marcate paid pre-α.66.20 (rotture
    # silenziose di /finance/cashflow su DB pre-storici).
    # Idempotente: skip se già processato (presenza payment con reference
    # 'BACKFILL_AUTOMIGRATE' indica run precedente).
    if "invoice_payments" in insp.get_table_names() and "invoices" in insp.get_table_names():
        with engine.begin() as conn:
            # Invoices non ha tenant_id (modello single-tenant per ora), uso default 1.
            backfill_rows = conn.execute(text("""
                SELECT i.id, i.total, i.issue_date
                FROM invoices i
                WHERE i.status = 'paid'
                  AND i.amount_paid = 0
                  AND NOT EXISTS (
                    SELECT 1 FROM invoice_payments p WHERE p.invoice_id = i.id
                  )
            """)).all()
            for inv_id, total, issue_date in backfill_rows:
                if not total or total <= 0:
                    continue
                conn.execute(text("""
                    INSERT INTO invoice_payments
                    (tenant_id, invoice_id, amount, payment_date, method, notes,
                     reference, recorded_by_user_id, created_at)
                    VALUES
                    (1, :iid, :amt, :pdate, NULL,
                     'Backfill auto-migrate v3.5.0-alpha.69.1 (legacy paid invoice)',
                     'BACKFILL_AUTOMIGRATE', NULL, datetime('now'))
                """), {
                    "iid": inv_id,
                    "amt": total,
                    "pdate": issue_date,
                })
                conn.execute(text(
                    "UPDATE invoices SET amount_paid = :amt WHERE id = :iid"
                ), {"amt": total, "iid": inv_id})
            if backfill_rows:
                print(f"[auto-migrate] backfill InvoicePayment per {len(backfill_rows)} "
                      f"fatture legacy paid (cashflow ora le conteggia)")
    # v3.5.0-alpha.77 — Quote forecast fields
    if "quotes" in insp.get_table_names():
        qcols = {c["name"] for c in insp.get_columns("quotes")}
        q_alter = [
            ("win_probability_pct", "REAL NULL"),
            ("expected_close_date", "DATE NULL"),
        ]
        with engine.begin() as conn:
            for col, ddl in q_alter:
                if col not in qcols:
                    print(f"[auto-migrate] quotes.{col} mancante -> ALTER TABLE")
                    conn.execute(text(f"ALTER TABLE quotes ADD COLUMN {col} {ddl}"))
    # v3.5.0-alpha.73 — AssetMovement extension digital + ingest_batch
    # SQLite NOT NULL su physical_asset_id (era required in α.72.0) → richiede
    # table rebuild se DB esistente con righe. Approccio: skip rebuild se 0
    # righe (DB nuovo), altrimenti 12-step manual migration. Per ora rebuild
    # solo se 0 righe (workflow attuale Matteo).
    if "asset_movements" in insp.get_table_names():
        amcols = {c["name"]: c for c in insp.get_columns("asset_movements")}
        needs_rebuild = (
            amcols.get("physical_asset_id", {}).get("nullable") is False
            and ("asset_id" not in amcols or "ingest_batch_id" not in amcols)
        )
        with engine.begin() as conn:
            row_count = conn.execute(text("SELECT COUNT(*) FROM asset_movements")).scalar() or 0
            if needs_rebuild:
                if row_count == 0:
                    print("[auto-migrate] asset_movements rebuild (0 rows): DROP+CREATE")
                    conn.execute(text("DROP TABLE asset_movements"))
                    # create_tables() più sotto ricrea con nuovo schema
                else:
                    print(f"[auto-migrate] asset_movements: {row_count} rows, "
                          "rebuild manuale necessario (vedi script futuro)")
                    # Fallback: aggiungi colonne nullable, lascia constraint
                    am_alter = [
                        ("asset_id", "INTEGER NULL REFERENCES assets(id)"),
                        ("ingest_batch_id", "INTEGER NULL REFERENCES ingest_batches(id)"),
                    ]
                    for col, ddl in am_alter:
                        if col not in amcols:
                            print(f"[auto-migrate] asset_movements.{col} ALTER (preserve)")
                            conn.execute(text(f"ALTER TABLE asset_movements ADD COLUMN {col} {ddl}"))
    # v3.5.0-alpha.72.1 — Tenant asset_numbering_config
    if "tenants" in insp.get_table_names():
        tcols = {c["name"] for c in insp.get_columns("tenants")}
        if "asset_numbering_config" not in tcols:
            print("[auto-migrate] tenants.asset_numbering_config mancante -> ALTER TABLE")
            with engine.begin() as conn:
                conn.execute(text(
                    "ALTER TABLE tenants ADD COLUMN asset_numbering_config TEXT NULL"
                ))
    # v3.5.0-alpha.172.318 — sicurezza TPN (porting Frame MAM, fase 6)
    for _tbl, _cols in (("users", (("mfa_last_step", "INTEGER NULL"),
                                   # v3.5.0-alpha.172.320 — accesso con Google
                                   ("google_sub", "VARCHAR(64) NULL"),
                                   ("google_email", "VARCHAR(255) NULL"),
                                   ("google_linked_at", "DATETIME NULL"))),
                        ("roles", (("mfa_required", "BOOLEAN NOT NULL DEFAULT 0"),)),
                        ("tenants", (("security_policy", "JSON NULL"),))):
        if _tbl in insp.get_table_names():
            _have = {c["name"] for c in insp.get_columns(_tbl)}
            with engine.begin() as conn:
                for col, ddl in _cols:
                    if col not in _have:
                        print(f"[auto-migrate] {_tbl}.{col} mancante -> ALTER TABLE")
                        conn.execute(text(f"ALTER TABLE {_tbl} ADD COLUMN {col} {ddl}"))
    # v3.5.0-alpha.172.317 — email riassuntiva notifiche (porting Frame MAM, fase 5)
    if "notifications" in insp.get_table_names():
        ncols = {c["name"] for c in insp.get_columns("notifications")}
        with engine.begin() as conn:
            for col, ddl in (("email_pending", "BOOLEAN NOT NULL DEFAULT 0"), ("emailed_at", "DATETIME NULL")):
                if col not in ncols:
                    print(f"[auto-migrate] notifications.{col} mancante -> ALTER TABLE")
                    conn.execute(text(f"ALTER TABLE notifications ADD COLUMN {col} {ddl}"))
    # v3.5.0-alpha.72 — PhysicalAsset ownership + QR
    if "physical_assets" in insp.get_table_names():
        pacols = {c["name"] for c in insp.get_columns("physical_assets")}
        pa_alter = [
            ("owner_type", "VARCHAR(20) NOT NULL DEFAULT 'internal'"),
            ("owner_client_id", "INTEGER NULL REFERENCES clients(id)"),
            ("owner_supplier_id", "INTEGER NULL REFERENCES suppliers(id)"),
            ("owner_label", "VARCHAR(255) NULL"),
            ("qr_code_token", "VARCHAR(64) NULL"),
            ("logistics_status", "VARCHAR(40) NULL"),
            # v3.5.0-alpha.172.313 — archivio supporti (porting Frame MAM, fase 1)
            ("location_id", "INTEGER NULL REFERENCES physical_locations(id)"),
            ("archive_status", "VARCHAR(20) NOT NULL DEFAULT 'in_archive'"),
            ("volume", "VARCHAR(160) NULL"),
            ("library", "VARCHAR(80) NULL"),
            ("shelf", "VARCHAR(80) NULL"),
            ("box", "VARCHAR(80) NULL"),
            ("master", "VARCHAR(120) NULL"),
            ("color", "VARCHAR(40) NULL"),
            ("deposited_by", "VARCHAR(160) NULL"),
            ("deposited_at", "DATE NULL"),
            ("withdrawn_by", "VARCHAR(160) NULL"),
            ("withdrawn_at", "DATE NULL"),
            ("custodian_name", "VARCHAR(160) NULL"),
        ]
        with engine.begin() as conn:
            for col, ddl in pa_alter:
                if col not in pacols:
                    print(f"[auto-migrate] physical_assets.{col} mancante -> ALTER TABLE")
                    conn.execute(text(f"ALTER TABLE physical_assets ADD COLUMN {col} {ddl}"))
            # Populate qr_code_token per asset esistenti senza token
            import uuid as _uuid
            rows = conn.execute(text(
                "SELECT id FROM physical_assets WHERE qr_code_token IS NULL"
            )).all()
            for (aid,) in rows:
                conn.execute(text(
                    "UPDATE physical_assets SET qr_code_token = :tk WHERE id = :id"
                ), {"tk": _uuid.uuid4().hex, "id": aid})
            if rows:
                print(f"[auto-migrate] populated qr_code_token su {len(rows)} physical_assets")
            # v3.5.0-alpha.172.313 — supporti già consegnati fuori: stato "out"
            if "archive_status" not in pacols:
                n = conn.execute(text(
                    "UPDATE physical_assets SET archive_status = 'out' "
                    "WHERE logistics_status = 'delivered_external'"
                )).rowcount
                if n:
                    print(f"[auto-migrate] archive_status='out' su {n} physical_assets consegnati")
    # v3.5.0-alpha.70.3 — TPN security policy fields su projects.
    if "projects" in insp.get_table_names():
        pcols = {c["name"] for c in insp.get_columns("projects")}
        proj_alter = [
            ("ip_allowlist", "TEXT NULL"),
            ("mfa_required", "BOOLEAN NOT NULL DEFAULT 0"),
            ("min_role_for_access", "VARCHAR(40) NULL"),
            # v3.5.0-alpha.90 — Accrual billing: periodicità per project
            ("billing_frequency", "VARCHAR(20) NOT NULL DEFAULT 'monthly'"),
            # v3.5.0-alpha.94 — Markup % spedizioni riaddebitate al cliente
            ("shipping_markup_pct", "REAL NOT NULL DEFAULT 15.0"),
            # v3.5.0-alpha.105 — Storage per-project (TPN compartimentazione)
            ("storage_backend", "VARCHAR(20) NULL"),
            ("storage_root",    "VARCHAR(512) NULL"),
            ("s3_bucket",       "VARCHAR(255) NULL"),
            ("fs_scan_paths",   "TEXT NULL"),
        ]
        with engine.begin() as conn:
            for col, ddl in proj_alter:
                if col not in pcols:
                    print(f"[auto-migrate] projects.{col} mancante -> ALTER TABLE")
                    conn.execute(text(f"ALTER TABLE projects ADD COLUMN {col} {ddl}"))
    # v3.5.0-alpha.93 — Shipment fields su IngestBatch (carrier, costo, payer,
    # pickup_mode, billable_to_project_id, auto_billed_jcl_id).
    # v3.5.0-alpha.106 — Department shipping_address per spedizioni dirette a reparto
    if "departments" in insp.get_table_names():
        dcols = {c["name"] for c in insp.get_columns("departments")}
        d_alter = [
            ("shipping_address", "TEXT NULL"),
            ("shipping_contact", "VARCHAR(255) NULL"),
        ]
        with engine.begin() as conn:
            for col, ddl in d_alter:
                if col not in dcols:
                    print(f"[auto-migrate] departments.{col} mancante -> ALTER TABLE")
                    conn.execute(text(f"ALTER TABLE departments ADD COLUMN {col} {ddl}"))
    # v3.5.0-alpha.163 — PriceItem cross_dept + additional_department_ids
    if "price_items" in insp.get_table_names():
        picols = {c["name"] for c in insp.get_columns("price_items")}
        pi_alter = [
            ("cross_dept", "BOOLEAN NOT NULL DEFAULT 0"),
            ("additional_department_ids", "TEXT NULL"),
        ]
        with engine.begin() as conn:
            for col, ddl in pi_alter:
                if col not in picols:
                    print(f"[auto-migrate] price_items.{col} mancante -> ALTER TABLE")
                    conn.execute(text(f"ALTER TABLE price_items ADD COLUMN {col} {ddl}"))
            # v3.5.0-alpha.163 — Backfill: voci listino senza department_id =
            # candidate trasversali → set cross_dept=1 idempotente.
            try:
                conn.execute(text(
                    "UPDATE price_items SET cross_dept=1 "
                    "WHERE cross_dept=0 AND department_id IS NULL"
                ))
            except Exception as e:
                print(f"[auto-migrate] price_items cross_dept backfill FAILED: {e}")
    if "ingest_batches" in insp.get_table_names():
        ibcols = {c["name"] for c in insp.get_columns("ingest_batches")}
        ib_alter = [
            ("carrier",                "VARCHAR(80) NULL"),
            ("tracking_number",        "VARCHAR(120) NULL"),
            ("shipping_cost",          "FLOAT NULL"),
            ("shipping_payer",         "VARCHAR(30) NULL"),
            ("pickup_mode",            "VARCHAR(30) NULL"),
            ("billable_to_project_id", "INTEGER NULL REFERENCES projects(id)"),
            ("auto_billed_jcl_id",     "INTEGER NULL REFERENCES job_cost_lines(id)"),
        ]
        with engine.begin() as conn:
            for col, ddl in ib_alter:
                if col not in ibcols:
                    print(f"[auto-migrate] ingest_batches.{col} mancante -> ALTER TABLE")
                    conn.execute(text(f"ALTER TABLE ingest_batches ADD COLUMN {col} {ddl}"))
    # v3.5.0-alpha.65 — Pass-through OT al cliente (opt-in per progetto).
    if "jobs" in insp.get_table_names():
        jcols = {c["name"] for c in insp.get_columns("jobs")}
        if "weighted_revenue" not in jcols:
            print("[auto-migrate] jobs.weighted_revenue mancante -> ALTER TABLE")
            with engine.begin() as conn:
                conn.execute(text(
                    "ALTER TABLE jobs ADD COLUMN weighted_revenue "
                    "BOOLEAN NOT NULL DEFAULT 0"
                ))
    # v3.5.0-alpha.66.9 — JobDeliverable + cost-rate Resource + DAM physical.
    # Le NUOVE tabelle job_deliverables e physical_assets vengono create
    # automaticamente da Base.metadata.create_all() prima di questa funzione.
    # Qui solo le ALTER TABLE per le colonne aggiunte a tabelle esistenti.
    if "bookings" in insp.get_table_names():
        bcols = {c["name"] for c in insp.get_columns("bookings")}
        if "job_deliverable_id" not in bcols:
            print("[auto-migrate] bookings.job_deliverable_id mancante -> ALTER TABLE")
            with engine.begin() as conn:
                conn.execute(text(
                    "ALTER TABLE bookings ADD COLUMN job_deliverable_id INTEGER NULL "
                    "REFERENCES job_deliverables(id)"
                ))
    if "assets" in insp.get_table_names():
        acols = {c["name"] for c in insp.get_columns("assets")}
        asset_alter = [
            ("job_deliverable_id",     "INTEGER NULL REFERENCES job_deliverables(id)"),
            ("is_internal_archive",    "BOOLEAN NOT NULL DEFAULT 0"),
            ("is_delivered_external",  "BOOLEAN NOT NULL DEFAULT 0"),
            ("delivered_at",           "DATETIME NULL"),
            ("delivered_to",           "VARCHAR(255) NULL"),
            ("delivery_method",        "VARCHAR(80) NULL"),
            ("delivery_tracking",      "VARCHAR(255) NULL"),
        ]
        with engine.begin() as conn:
            for col, ddl in asset_alter:
                if col not in acols:
                    print(f"[auto-migrate] assets.{col} mancante -> ALTER TABLE")
                    conn.execute(text(f"ALTER TABLE assets ADD COLUMN {col} {ddl}"))
    if "resources" in insp.get_table_names():
        rcols = {c["name"] for c in insp.get_columns("resources")}
        resource_alter = [
            ("cost_type",                "VARCHAR(20) NULL"),
            ("monthly_gross_salary",     "REAL NULL"),
            ("annual_bonus_months",      "REAL NULL"),
            ("cost_multiplier_oneri",    "REAL NULL"),
            ("annual_working_hours",     "REAL NULL"),
            ("freelance_hourly_cost",    "REAL NULL"),
            ("studio_hourly_cost",       "REAL NULL"),
        ]
        with engine.begin() as conn:
            for col, ddl in resource_alter:
                if col not in rcols:
                    print(f"[auto-migrate] resources.{col} mancante -> ALTER TABLE")
                    conn.execute(text(f"ALTER TABLE resources ADD COLUMN {col} {ddl}"))

    # v3.5.0-alpha.66.5 — Stato unificato booking (BookingState canonico).
    # Aggiunge bookings.state e popola dai legacy (status + execution_status).
    if "bookings" in insp.get_table_names():
        bcols = {c["name"] for c in insp.get_columns("bookings")}
        if "state" not in bcols:
            print("[auto-migrate] bookings.state mancante -> ALTER TABLE + populate")
            with engine.begin() as conn:
                conn.execute(text(
                    "ALTER TABLE bookings ADD COLUMN state VARCHAR(20) "
                    "NOT NULL DEFAULT 'tentative'"
                ))
                # Popola: cancelled → cancelled; tentative → tentative;
                # confirmed + execution → in_progress/done/not_done o confirmed
                conn.execute(text("""
                    UPDATE bookings
                    SET state = CASE
                        WHEN status = 'cancelled' THEN 'cancelled'
                        WHEN status = 'tentative' THEN 'tentative'
                        WHEN execution_status = 'in_progress' THEN 'in_progress'
                        WHEN execution_status = 'done' THEN 'done'
                        WHEN execution_status = 'not_done' THEN 'not_done'
                        ELSE 'confirmed'
                    END
                """))

    # v3.5.0-alpha.66.15.0 — Sprint R1: tenant scope per modelli orfani.
    # Audit HIGH #1: Quote/Job/JobCostLine/Asset non avevano tenant_id.
    # Aggiunto come INTEGER NOT NULL DEFAULT 1 → backfill automatico per i
    # record esistenti. Multi-tenant hard sarà attivato in Fase 7 quando
    # tenant_id sarà popolato durante il login. Project già ce l'ha.
    for tbl in ("jobs", "job_cost_lines", "assets"):
        if tbl in insp.get_table_names():
            tcols = {c["name"] for c in insp.get_columns(tbl)}
            if "tenant_id" not in tcols:
                print(f"[auto-migrate] {tbl}.tenant_id mancante -> ALTER TABLE (R1)")
                with engine.begin() as conn:
                    conn.execute(text(
                        f"ALTER TABLE {tbl} ADD COLUMN tenant_id INTEGER NOT NULL DEFAULT 1"
                    ))

    # v3.5.0-alpha.111 — Storno fattura: voided_at + voided_by_invoice_id su slice
    if "jcl_billed_slices" in insp.get_table_names():
        scols = {c["name"] for c in insp.get_columns("jcl_billed_slices")}
        slice_alter = [
            ("voided_at", "DATETIME NULL"),
            ("voided_by_invoice_id", "INTEGER NULL"),
        ]
        with engine.begin() as conn:
            for col, ddl in slice_alter:
                if col not in scols:
                    print(f"[auto-migrate] jcl_billed_slices.{col} mancante -> ALTER TABLE (α.111 storno)")
                    conn.execute(text(f"ALTER TABLE jcl_billed_slices ADD COLUMN {col} {ddl}"))

    # v3.5.0-alpha.111 — Quote: billing_frequency + billing_terms_days mirror Project
    # v3.5.0-alpha.137 — Quote: currency + fx_rate_to_base + fx_rate_fixed_at
    if "quotes" in insp.get_table_names():
        qcols = {c["name"] for c in insp.get_columns("quotes")}
        quote_alter = [
            ("billing_frequency", "VARCHAR(20) NULL"),
            ("billing_terms_days", "INTEGER NULL"),
            ("currency", "VARCHAR(3) NOT NULL DEFAULT 'EUR'"),
            ("fx_rate_to_base", "REAL NOT NULL DEFAULT 1.0"),
            ("fx_rate_fixed_at", "DATETIME NULL"),
        ]
        with engine.begin() as conn:
            for col, ddl in quote_alter:
                if col not in qcols:
                    print(f"[auto-migrate] quotes.{col} mancante -> ALTER TABLE")
                    conn.execute(text(f"ALTER TABLE quotes ADD COLUMN {col} {ddl}"))
    # v3.5.0-alpha.144 — AdvancePayment: workflow stateful (pending al converti
    # quote→job) richiede invoice_id NULLABLE + nuovi campi origine schedule.
    if "advance_payments" in insp.get_table_names():
        apcols_info = insp.get_columns("advance_payments")
        apcols = {c["name"] for c in apcols_info}
        ap_alter = [
            ("quote_advance_schedule_id", "INTEGER NULL REFERENCES quote_advance_schedules(id)"),
            ("scheduled_due_date", "DATE NULL"),
            ("label", "VARCHAR(120) NULL"),
        ]
        with engine.begin() as conn:
            for col, ddl in ap_alter:
                if col not in apcols:
                    print(f"[auto-migrate] advance_payments.{col} mancante -> ALTER TABLE")
                    conn.execute(text(f"ALTER TABLE advance_payments ADD COLUMN {col} {ddl}"))
        # v3.5.0-alpha.144 — invoice_id era NOT NULL UNIQUE in α.136. Workflow
        # nuovo richiede NULLABLE (AP pending non ha ancora Invoice). SQLite
        # non supporta ALTER COLUMN → rebuild tabella se la colonna è ancora NOT NULL.
        inv_col = next((c for c in apcols_info if c["name"] == "invoice_id"), None)
        if inv_col is not None and not inv_col.get("nullable", True):
            print("[auto-migrate] advance_payments.invoice_id: rebuild table per NULLABLE")
            with engine.begin() as conn:
                # Verifica esistenza tabella temp da rebuild precedente fallito
                conn.execute(text("DROP TABLE IF EXISTS _ap_new"))
                conn.execute(text("""
                    CREATE TABLE _ap_new (
                      id INTEGER PRIMARY KEY,
                      tenant_id INTEGER NOT NULL DEFAULT 1 REFERENCES tenants(id),
                      project_id INTEGER NOT NULL REFERENCES projects(id),
                      invoice_id INTEGER NULL REFERENCES invoices(id),
                      amount REAL NOT NULL DEFAULT 0,
                      balance_remaining REAL NOT NULL DEFAULT 0,
                      status VARCHAR(16) NOT NULL DEFAULT 'pending',
                      quote_advance_schedule_id INTEGER NULL REFERENCES quote_advance_schedules(id),
                      scheduled_due_date DATE NULL,
                      label VARCHAR(120) NULL,
                      notes TEXT NULL,
                      created_by_user_id INTEGER NULL REFERENCES users(id),
                      created_at DATETIME
                    )
                """))
                conn.execute(text("""
                    INSERT INTO _ap_new (id, tenant_id, project_id, invoice_id, amount,
                      balance_remaining, status, quote_advance_schedule_id,
                      scheduled_due_date, label, notes, created_by_user_id, created_at)
                    SELECT id, tenant_id, project_id, invoice_id, amount,
                      balance_remaining, status, quote_advance_schedule_id,
                      scheduled_due_date, label, notes, created_by_user_id, created_at
                    FROM advance_payments
                """))
                conn.execute(text("DROP TABLE advance_payments"))
                conn.execute(text("ALTER TABLE _ap_new RENAME TO advance_payments"))
                conn.execute(text("CREATE INDEX ix_advance_payments_tenant_id ON advance_payments(tenant_id)"))
                conn.execute(text("CREATE INDEX ix_advance_payments_project_id ON advance_payments(project_id)"))
                conn.execute(text("CREATE INDEX ix_advance_payments_invoice_id ON advance_payments(invoice_id)"))
                conn.execute(text("CREATE INDEX ix_advance_payments_status ON advance_payments(status)"))
                conn.execute(text("CREATE INDEX ix_advance_payments_quote_advance_schedule_id ON advance_payments(quote_advance_schedule_id)"))
            print("[auto-migrate] advance_payments rebuilt: invoice_id NULLABLE")
        # α.172.411 — intestatario degli scaglioni fatturati fuori da Claqo (dopo l'eventuale rebuild)
        have = {c["name"] for c in inspect(engine).get_columns("advance_payments")}
        for col, ddl in (("client_id", "INTEGER NULL REFERENCES clients(id)"), ("outside_paid", "FLOAT NULL"),
                         ("outside_date", "DATE NULL")):
            if col not in have:
                print(f"[auto-migrate] advance_payments.{col} mancante -> ALTER TABLE")
                with engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE advance_payments ADD COLUMN {col} {ddl}"))

    # v3.5.0-alpha.111 — Project: billing_terms_days (scadenza gg dal cliente)
    if "projects" in insp.get_table_names():
        pcols = {c["name"] for c in insp.get_columns("projects")}
        if "billing_terms_days" not in pcols:
            print("[auto-migrate] projects.billing_terms_days mancante -> ALTER TABLE (α.111)")
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE projects ADD COLUMN billing_terms_days INTEGER NULL"))

    # v3.5.0-alpha.91 audit fix P0: UNIQUE constraint su anomaly_entries
    # (tenant_id, dedup_key). create_tables() la crea solo se la tabella è
    # nuova; per DB esistenti (chi ha lanciato detect prima del fix) aggiungo
    # qui l'indice. Idempotente via IF NOT EXISTS.
    if "anomaly_entries" in insp.get_table_names():
        idx_names = {ix["name"] for ix in insp.get_indexes("anomaly_entries")}
        if "uq_anomaly_tenant_dedup" not in idx_names:
            print("[auto-migrate] CREATE UNIQUE INDEX uq_anomaly_tenant_dedup")
            with engine.begin() as conn:
                # Pulizia eventuali duplicati esistenti prima della UNIQUE
                conn.execute(text(
                    "DELETE FROM anomaly_entries WHERE id NOT IN ("
                    "  SELECT MIN(id) FROM anomaly_entries GROUP BY tenant_id, dedup_key"
                    ")"
                ))
                conn.execute(text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS uq_anomaly_tenant_dedup "
                    "ON anomaly_entries (tenant_id, dedup_key)"
                ))

    # v3.5.0-alpha.172.33 — Holiday scope_policy_id (refactor scope C)
    if "holidays" in insp.get_table_names():
        hcols = {c["name"] for c in insp.get_columns("holidays")}
        if "scope_policy_id" not in hcols:
            print("[auto-migrate] holidays.scope_policy_id mancante -> ALTER TABLE (alpha.172.33)")
            with engine.begin() as conn:
                conn.execute(text(
                    "ALTER TABLE holidays ADD COLUMN scope_policy_id INTEGER NULL "
                    "REFERENCES working_hours_policies(id)"
                ))

    # v3.5.0-alpha.172.29 — Assenze a ore + festività custom + CCNL accrual
    if "resource_unavailabilities" in insp.get_table_names():
        rucols = {c["name"] for c in insp.get_columns("resource_unavailabilities")}
        ru_alter = [
            ("start_time", "TIME NULL"),
            ("end_time", "TIME NULL"),
            ("hours_duration", "FLOAT NULL"),
        ]
        with engine.begin() as conn:
            for col, ddl in ru_alter:
                if col not in rucols:
                    print(f"[auto-migrate] resource_unavailabilities.{col} mancante -> ALTER TABLE (alpha.172.29)")
                    conn.execute(text(f"ALTER TABLE resource_unavailabilities ADD COLUMN {col} {ddl}"))
    if "resources" in insp.get_table_names():
        rcols = {c["name"] for c in insp.get_columns("resources")}
        r_alter = [
            ("location_tag", "VARCHAR(100) NULL"),
            ("annual_leave_days_override", "FLOAT NULL"),
            ("monthly_rol_hours_override", "FLOAT NULL"),
            ("monthly_permit_hours_override", "FLOAT NULL"),
        ]
        with engine.begin() as conn:
            for col, ddl in r_alter:
                if col not in rcols:
                    print(f"[auto-migrate] resources.{col} mancante -> ALTER TABLE (alpha.172.29)")
                    conn.execute(text(f"ALTER TABLE resources ADD COLUMN {col} {ddl}"))
    if "tenants" in insp.get_table_names():
        tcols = {c["name"] for c in insp.get_columns("tenants")}
        t_alter = [
            ("use_national_holidays", "BOOLEAN NOT NULL DEFAULT 1"),
            ("holidays_country_code", "VARCHAR(8) NOT NULL DEFAULT 'IT'"),
        ]
        with engine.begin() as conn:
            for col, ddl in t_alter:
                if col not in tcols:
                    print(f"[auto-migrate] tenants.{col} mancante -> ALTER TABLE (alpha.172.29)")
                    conn.execute(text(f"ALTER TABLE tenants ADD COLUMN {col} {ddl}"))
    if "working_hours_policies" in insp.get_table_names():
        wcols = {c["name"] for c in insp.get_columns("working_hours_policies")}
        w_alter = [
            ("annual_leave_days_default", "FLOAT NOT NULL DEFAULT 26.0"),
            ("monthly_rol_hours_accrual", "FLOAT NOT NULL DEFAULT 8.0"),
            ("monthly_permit_hours_accrual", "FLOAT NOT NULL DEFAULT 8.0"),
        ]
        with engine.begin() as conn:
            for col, ddl in w_alter:
                if col not in wcols:
                    print(f"[auto-migrate] working_hours_policies.{col} mancante -> ALTER TABLE (alpha.172.29)")
                    conn.execute(text(f"ALTER TABLE working_hours_policies ADD COLUMN {col} {ddl}"))

    # v3.5.0-alpha.172.28 — Scheda tecnica: link pubblico EDITABILE
    if "project_tech_sheets" in insp.get_table_names():
        tcols = {c["name"] for c in insp.get_columns("project_tech_sheets")}
        ts_alter = [
            ("edit_token", "VARCHAR(64) NULL"),
            ("is_public_edit_enabled", "BOOLEAN NOT NULL DEFAULT 0"),
            ("edit_expires_at", "DATETIME NULL"),
            ("edit_published_at", "DATETIME NULL"),
        ]
        with engine.begin() as conn:
            for col, ddl in ts_alter:
                if col not in tcols:
                    print(f"[auto-migrate] project_tech_sheets.{col} mancante -> ALTER TABLE (alpha.172.28)")
                    conn.execute(text(f"ALTER TABLE project_tech_sheets ADD COLUMN {col} {ddl}"))
        idx_names = {ix["name"] for ix in insp.get_indexes("project_tech_sheets")}
        if "ix_project_tech_sheets_edit_token" not in idx_names:
            with engine.begin() as conn:
                try:
                    conn.execute(text(
                        "CREATE UNIQUE INDEX IF NOT EXISTS ix_project_tech_sheets_edit_token "
                        "ON project_tech_sheets(edit_token) WHERE edit_token IS NOT NULL"
                    ))
                except Exception as e:
                    print(f"[auto-migrate] ix edit_token FAILED (non-bloccante): {e}")

    # v3.5.0-alpha.172.40 (Sprint 5.D BLOCCO 6) — INDEX su FK hot-path
    # (audit: 22 FK senza index, qui i top 8 più trafficati). Idempotente.
    fk_indexes = [
        ("projects", "client_id"),
        ("quotes", "project_id"),
        ("quotes", "client_id"),
        ("quote_lines", "quote_id"),
        ("quote_lines", "price_item_id"),
        ("jobs", "project_id"),
        ("jobs", "client_id"),
        ("job_cost_lines", "job_id"),
        ("job_cost_lines", "quote_line_id"),
        ("job_cost_lines", "price_item_id"),
        ("invoices", "client_id"),
        ("invoices", "job_id"),
        ("invoices", "quote_id"),
        ("invoice_lines", "invoice_id"),
    ]
    with engine.begin() as conn:
        for tname, colname in fk_indexes:
            if tname not in insp.get_table_names():
                continue
            ixname = f"ix_{tname}_{colname}"
            try:
                conn.execute(text(
                    f"CREATE INDEX IF NOT EXISTS {ixname} ON {tname}({colname})"
                ))
            except Exception as e:
                print(f"[auto-migrate] {ixname} FAILED: {e}")

    # v3.5.0-alpha.172.40 (Sprint 5.C BLOCCO 6) — Tag.tenant_id + FXRate.tenant_id.
    # Entrambi avevano scope globale → leak cross-tenant. Aggiunti col +
    # UNIQUE composito (tenant_id, name/pair).
    for tname, ucname, ucols in [
        ("tags", "uq_tag_tenant_name", ["tenant_id", "name"]),
        ("fx_rates", "uq_fx_tenant_pair", ["tenant_id", "from_currency", "to_currency"]),
    ]:
        if tname not in insp.get_table_names():
            continue
        cols = {c["name"] for c in insp.get_columns(tname)}
        if "tenant_id" not in cols:
            print(f"[auto-migrate] {tname}.tenant_id mancante -> ALTER TABLE")
            with engine.begin() as conn:
                conn.execute(text(
                    f"ALTER TABLE {tname} ADD COLUMN tenant_id INTEGER NOT NULL "
                    f"DEFAULT 1 REFERENCES tenants(id)"
                ))
        with engine.begin() as conn:
            try:
                cols_csv = ", ".join(ucols)
                conn.execute(text(
                    f"CREATE UNIQUE INDEX IF NOT EXISTS {ucname} ON {tname}({cols_csv})"
                ))
                conn.execute(text(
                    f"CREATE INDEX IF NOT EXISTS ix_{tname}_tenant_id ON {tname}(tenant_id)"
                ))
            except Exception as e:
                print(f"[auto-migrate] {ucname} FAILED: {e}")

    # v3.5.0-alpha.172.37 (Sprint 3.E BLOCCO 4) — Invoice.tenant_id +
    # composite UNIQUE(tenant_id, number).
    if "invoices" in insp.get_table_names():
        inv_cols = {c["name"] for c in insp.get_columns("invoices")}
        if "tenant_id" not in inv_cols:
            print("[auto-migrate] invoices.tenant_id mancante -> ALTER TABLE")
            with engine.begin() as conn:
                conn.execute(text(
                    "ALTER TABLE invoices ADD COLUMN tenant_id INTEGER NOT NULL "
                    "DEFAULT 1 REFERENCES tenants(id)"
                ))
                # Backfill da Client.tenant_id
                res = conn.execute(text(
                    "UPDATE invoices SET tenant_id = "
                    "(SELECT tenant_id FROM clients WHERE clients.id = invoices.client_id) "
                    "WHERE EXISTS (SELECT 1 FROM clients WHERE clients.id = invoices.client_id)"
                ))
                if res.rowcount:
                    print(f"[auto-migrate] backfilled {res.rowcount} invoice.tenant_id")
        # CREATE UNIQUE INDEX composto (idempotente)
        with engine.begin() as conn:
            try:
                conn.execute(text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS uq_invoice_tenant_number "
                    "ON invoices(tenant_id, number)"
                ))
                conn.execute(text(
                    "CREATE INDEX IF NOT EXISTS ix_invoices_tenant_id "
                    "ON invoices(tenant_id)"
                ))
            except Exception as e:
                print(f"[auto-migrate] uq_invoice_tenant_number FAILED: {e}")

    # v3.5.0-alpha.172.127 — timeline/TC + audio_config_presets (boot safety).
    insp2 = inspect(engine)
    if "delivery_items" in insp2.get_table_names():
        di_cols = {c["name"] for c in insp2.get_columns("delivery_items")}
        di_add = [
            ("tc_start", "VARCHAR(20) NULL"),
            ("program_start", "VARCHAR(20) NULL"),
            ("timeline_segments", "JSON NULL"),
            ("audio_config_preset_id", "INTEGER NULL"),
            ("audio_config_code", "VARCHAR(40) NULL"),
            ("color_primaries", "VARCHAR(40) NULL"),  # α.172.163
            ("requires_physical", "BOOLEAN NOT NULL DEFAULT 0"),  # α.172.205
            ("physical_media_kind", "VARCHAR(20) NULL"),  # α.172.205
        ]
        with engine.begin() as conn:
            for col, ddl in di_add:
                if col not in di_cols:
                    print(f"[auto-migrate] delivery_items.{col} -> ALTER")
                    conn.execute(text(f"ALTER TABLE delivery_items ADD COLUMN {col} {ddl}"))
    if "delivery_templates" in insp2.get_table_names():
        dt_cols = {c["name"] for c in insp2.get_columns("delivery_templates")}
        dt_add = [
            ("default_tc_start", "VARCHAR(20) NULL"),
            ("default_program_start", "VARCHAR(20) NULL"),
            ("default_timeline_segments", "JSON NULL"),
            # v3.5.0-alpha.172.235 — estrazione item AI in background
            ("items_extraction_status", "VARCHAR(16) NULL"),
            ("items_extraction_msg", "TEXT NULL"),
            ("items_extraction_at", "DATETIME NULL"),
        ]
        with engine.begin() as conn:
            for col, ddl in dt_add:
                if col not in dt_cols:
                    print(f"[auto-migrate] delivery_templates.{col} -> ALTER")
                    conn.execute(text(f"ALTER TABLE delivery_templates ADD COLUMN {col} {ddl}"))

    # v3.5.0-alpha.172.182 — inspector fresco: Inspector.get_columns() è cached
    # per-tabella, riusare `insp` darebbe la lista colonne pre-ALTER (footgun).
    insp_nc = inspect(engine)
    # v3.5.0-alpha.172.182 — naming convention (tenant default + item override)
    if "tenants" in insp_nc.get_table_names():
        tcols = {c["name"] for c in insp_nc.get_columns("tenants")}
        if "naming_conventions" not in tcols:
            print("[auto-migrate] tenants.naming_conventions mancante -> ALTER TABLE")
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE tenants ADD COLUMN naming_conventions TEXT NULL"))
        if "web_sources" not in tcols:
            print("[auto-migrate] tenants.web_sources mancante -> ALTER TABLE")
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE tenants ADD COLUMN web_sources JSON NULL"))
    if "delivery_items" in insp_nc.get_table_names():
        dicols = {c["name"] for c in insp_nc.get_columns("delivery_items")}
        if "naming_convention" not in dicols:
            print("[auto-migrate] delivery_items.naming_convention mancante -> ALTER TABLE")
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE delivery_items ADD COLUMN naming_convention TEXT NULL"))

    # v3.5.0-alpha.172.202 — Deliverable audio override + etichetta ereditata +
    # link capitolato robusto. Colonne additive + rebuild di
    # delivery_audio_track_specs (rilassa NOT NULL su delivery_item_id). Delega
    # allo script di migrazione per evitare duplicazione e includere il rebuild.
    try:
        from scripts.migrate_deliverable_audio_label import migrate as _mig_dl_audio
        _res = _mig_dl_audio(engine)
        if _res.get("columns_added") or _res.get("audio_track_table_rebuilt"):
            print(f"[auto-migrate] deliverable audio/label: {_res}")
    except Exception as e:
        print(f"[auto-migrate] deliverable audio/label FAILED: {e}")

    # v3.5.0-alpha.172.246 — Client email F3: Rubrica Contatti (contacts.client_id
    # nullable + company_text/source + contact_acquisitions/contact_projects).
    try:
        from scripts.migrate_contacts_rubrica import migrate as _mig_contacts_rubrica
        _res = _mig_contacts_rubrica(engine)
        if _res.get("columns_added") or _res.get("contacts_rebuilt") or _res.get("tables_created"):
            print(f"[auto-migrate] contacts rubrica: {_res}")
    except Exception as e:
        print(f"[auto-migrate] contacts rubrica FAILED: {e}")

    # v3.5.0-alpha.172.266 — Mail perf A2: cache metadata thread (mail_thread_cache).
    try:
        from scripts.migrate_mail_thread_cache import migrate as _mig_mail_cache
        _res = _mig_mail_cache(engine)
        if _res.get("tables_created"):
            print(f"[auto-migrate] mail thread cache: {_res}")
    except Exception as e:
        print(f"[auto-migrate] mail thread cache FAILED: {e}")

    # v3.5.0-alpha.172.353 — EMAIL SIMPLE: analisi AI dei thread (mail_triage).
    try:
        from scripts.migrate_mail_triage import migrate as _mig_mail_triage
        _res = _mig_mail_triage(engine)
        if _res.get("tables_created") or _res.get("columns_added"):
            print(f"[auto-migrate] mail triage: {_res}")
    except Exception as e:
        print(f"[auto-migrate] mail triage FAILED: {e}")

    # v3.5.0-alpha.172.206 — deliverable_assets.tenant_id (unificazione link, B).
    # Solo ADD COLUMN + backfill al boot; il reconcile pivot gira via script.
    try:
        from scripts.migrate_deliverable_asset_unify import add_tenant_column
        if add_tenant_column(engine):
            print("[auto-migrate] deliverable_assets.tenant_id aggiunta + backfill")
    except Exception as e:
        print(f"[auto-migrate] deliverable_assets.tenant_id FAILED: {e}")

    # ── F1 (spec 2026-06-10) — Asset registry metadata-only ──
    # Inspector fresco: insp è cached e potrebbe non vedere le colonne aggiunte
    # nel blocco assets precedente (riga ~757). storage_volumes è già creata da
    # create_tables() prima di questa funzione, quindi la FK è sicura su SQLite.
    insp_f1 = inspect(engine)
    if "assets" in insp_f1.get_table_names():
        cols = {c["name"] for c in insp_f1.get_columns("assets")}
        f1_alter = [
            ("storage_volume_id", "INTEGER NULL REFERENCES storage_volumes(id)"),
            ("rel_path", "VARCHAR(1024) NULL"),
            ("content_state", "VARCHAR(20) NOT NULL DEFAULT 'online'"),
            ("proposed_state", "VARCHAR(20) NOT NULL DEFAULT 'confirmed'"),
            ("checksum_xxhash", "VARCHAR(32) NULL"),
            ("mhl_ref", "VARCHAR(512) NULL"),
            ("registered_via", "VARCHAR(30) NULL"),
            ("matched_deliverable_id", "INTEGER NULL REFERENCES job_deliverables(id)"),
        ]
        with engine.begin() as conn:
            for col, ddl in f1_alter:
                if col not in cols:
                    print(f"[auto-migrate] assets.{col} mancante -> ALTER TABLE")
                    conn.execute(text(f"ALTER TABLE assets ADD COLUMN {col} {ddl}"))

    # ── F3 (spec 2026-06-11) — Preview QC proxy su Asset + auto_preview su StorageVolume ──
    insp_f3 = inspect(engine)
    if "assets" in insp_f3.get_table_names():
        cols_f3 = {c["name"] for c in insp_f3.get_columns("assets")}
        f3_asset_alter = [
            ("preview_status",       "VARCHAR(20) NOT NULL DEFAULT 'none'"),
            ("preview_path",         "VARCHAR(500) NULL"),
            ("preview_storage",      "VARCHAR(10) NULL"),
            ("preview_error",        "TEXT NULL"),
            ("preview_meta",         "JSON NULL"),
            ("preview_generated_at", "DATETIME NULL"),
        ]
        with engine.begin() as conn:
            for col, ddl in f3_asset_alter:
                if col not in cols_f3:
                    print(f"[auto-migrate] assets.{col} mancante -> ALTER TABLE")
                    conn.execute(text(f"ALTER TABLE assets ADD COLUMN {col} {ddl}"))
    if "storage_volumes" in insp_f3.get_table_names():
        sv_cols = {c["name"] for c in insp_f3.get_columns("storage_volumes")}
        if "auto_preview" not in sv_cols:
            print("[auto-migrate] storage_volumes.auto_preview mancante -> ALTER TABLE")
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE storage_volumes ADD COLUMN auto_preview BOOLEAN NOT NULL DEFAULT 0"))
        # v3.5.0-alpha.172.363 — cartelle osservate (scansione periodica)
        with engine.begin() as conn:
            for col, ddl in (("watch_interval_min", "INTEGER NULL"), ("last_scan_at", "DATETIME NULL")):
                if col not in sv_cols:
                    print(f"[auto-migrate] storage_volumes.{col} mancante -> ALTER TABLE")
                    conn.execute(text(f"ALTER TABLE storage_volumes ADD COLUMN {col} {ddl}"))

    # ── F4 (2026-06-11) — AssetMembership.asset_id nullable (membership orfane) ──
    _rebuild_asset_memberships_nullable(engine)

    # Fase A (2026-07-04) — colonne sync calendario su user_oauth_tokens
    if "user_oauth_tokens" in insp.get_table_names():
        oc = {c["name"] for c in insp.get_columns("user_oauth_tokens")}
        oauth_alters = [
            ("auto_sync_calendar", "BOOLEAN NOT NULL DEFAULT 0"),
            ("claqo_calendar_id", "VARCHAR(255) NULL"),
        ]
        with engine.begin() as conn:
            for col, ddl in oauth_alters:
                if col not in oc:
                    print(f"[auto-migrate] user_oauth_tokens.{col} mancante -> ALTER TABLE")
                    conn.execute(text(f"ALTER TABLE user_oauth_tokens ADD COLUMN {col} {ddl}"))

    # v3.5.0-alpha.172.245 — Fase B Media Library: supersede su deliverable_assets
    if "deliverable_assets" in insp.get_table_names():
        da_cols = {c["name"] for c in insp.get_columns("deliverable_assets")}
        da_alter = [
            ("superseded_at", "DATETIME NULL"),
            ("superseded_by_id", "INTEGER NULL REFERENCES deliverable_assets(id)"),
            ("supersede_reason", "VARCHAR(255) NULL"),
        ]
        with engine.begin() as conn:
            for col, ddl in da_alter:
                if col not in da_cols:
                    print(f"[auto-migrate] deliverable_assets.{col} mancante -> ALTER TABLE")
                    conn.execute(text(f"ALTER TABLE deliverable_assets ADD COLUMN {col} {ddl}"))

    # v3.5.0-alpha.172.302 — Deliverable solo se marcato: flag su listino e riga
    # quote (NULL = regola legacy da unità), voce di costo "a corpo" sui job.
    for table, col, ddl in (
        # v3.5.0-alpha.172.373 — proposta di togliere la copia online dopo LTO
        ("archive_tickets", "online_copy", "VARCHAR(10) NULL"),
        ("archive_tickets", "online_decided_by_user_id", "INTEGER NULL REFERENCES users(id)"),
        ("archive_tickets", "online_decided_at", "DATETIME NULL"),
        # v3.5.0-alpha.172.374 — storico file eliminati
        ("tenants", "deleted_history_months", "INTEGER NOT NULL DEFAULT 6"),
        ("price_items", "is_deliverable", "BOOLEAN NULL"),
        ("quote_lines", "is_deliverable", "BOOLEAN NULL"),
        ("job_cost_lines", "is_lump_sum", "BOOLEAN NOT NULL DEFAULT 0"),
        # v3.5.0-alpha.172.404 — riporto dal vecchio cost report
        ("job_cost_lines", "opening_quantity", "FLOAT NULL"),
        ("job_cost_lines", "opening_date", "DATE NULL"),
        ("billing_batches", "extras_quote_id", "INTEGER NULL REFERENCES quotes(id)"),  # α.172.415
        # v3.5.0-alpha.172.405 — prezzo oltre il quotato
        ("job_cost_lines", "overrun_unit_price", "FLOAT NULL"),
    ):
        if table not in insp.get_table_names():
            continue
        if col not in {c["name"] for c in insp.get_columns(table)}:
            with engine.begin() as conn:
                print(f"[auto-migrate] {table}.{col} mancante -> ALTER TABLE")
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}"))


def _rebuild_asset_memberships_nullable(engine=None):
    """F4 (2026-06-11) — Rende AssetMembership.asset_id nullable per supportare
    membership orfane da catalogo LTO/YoYotta (asset non ancora importato nel DB).

    SQLite non supporta ALTER COLUMN → table rebuild se asset_id ha notnull=1.
    Idempotente: no-op se il constraint è già assente. Preserva dati e indici.
    """
    import re as _re
    from sqlalchemy import inspect as _inspect, text as _text
    if engine is None:
        from app.database import engine as _default_engine
        engine = _default_engine

    if "asset_memberships" not in _inspect(engine).get_table_names():
        return

    with engine.connect() as conn:
        rows = conn.execute(_text("PRAGMA table_info(asset_memberships)")).fetchall()
    # PRAGMA table_info: (cid, name, type, notnull, dflt_value, pk)
    col_map = {r[1]: r for r in rows}
    if not col_map.get("asset_id") or col_map["asset_id"][3] == 0:
        return  # già nullable → no-op

    with engine.begin() as conn:
        create_sql = conn.execute(_text(
            "SELECT sql FROM sqlite_master WHERE type='table' "
            "AND name='asset_memberships'"
        )).scalar()
        if not create_sql:
            return
        index_sqls = [
            row[0] for row in conn.execute(_text(
                "SELECT sql FROM sqlite_master WHERE type='index' "
                "AND tbl_name='asset_memberships' AND sql IS NOT NULL"
            )).fetchall()
        ]

        # Rimuovi NOT NULL SOLO da asset_id (lookbehind negativo per non
        # toccare physical_asset_id che contiene "asset_id" come suffisso).
        new_create = _re.sub(
            r'(?<!\w)("?asset_id"?\s+INTEGER)\s+NOT\s+NULL',
            r'\1',
            create_sql,
            count=1,
            flags=_re.IGNORECASE,
        )
        if new_create == create_sql:
            raise RuntimeError(
                "_rebuild_asset_memberships_nullable: impossibile localizzare "
                "NOT NULL su asset_id nello schema; rebuild annullato per sicurezza."
            )
        new_create = new_create.replace(
            "asset_memberships",
            "asset_memberships_new",
            1,
        )

        cols = [r[1] for r in conn.execute(
            _text("PRAGMA table_info(asset_memberships)")).fetchall()]
        col_list = ", ".join(f'"{c}"' for c in cols)

        conn.execute(_text("PRAGMA foreign_keys=OFF"))
        conn.execute(_text(new_create))
        conn.execute(_text(
            f"INSERT INTO asset_memberships_new ({col_list}) "
            f"SELECT {col_list} FROM asset_memberships"
        ))
        conn.execute(_text("DROP TABLE asset_memberships"))
        conn.execute(_text("ALTER TABLE asset_memberships_new RENAME TO asset_memberships"))
        for isql in index_sqls:
            conn.execute(_text(isql))
        # Indici per i FK principali (IF NOT EXISTS → idempotente)
        conn.execute(_text(
            "CREATE INDEX IF NOT EXISTS ix_asset_memberships_asset_id "
            "ON asset_memberships(asset_id)"))
        conn.execute(_text(
            "CREATE INDEX IF NOT EXISTS ix_asset_memberships_physical_asset_id "
            "ON asset_memberships(physical_asset_id)"))
        conn.execute(_text(
            "CREATE INDEX IF NOT EXISTS ix_asset_memberships_tenant_id "
            "ON asset_memberships(tenant_id)"))
        conn.execute(_text("PRAGMA foreign_keys=ON"))
    print("[auto-migrate] asset_memberships.asset_id NOT NULL rilassato (F4)")


def _backfill_resource_assignments():
    """v3.5.0-alpha.111 — Backfill JobResourceAssignment per booking
    storici. Risolve il caso reportato da Matteo: cost report mostra molte
    risorse nei booking per fascia ma poche nell'assignment del progetto.

    Causa: booking creati prima di α.55 (quando l'auto-assignment è stato
    introdotto). SQL idempotente: insert solo per (job_id, resource_id) non
    già presenti in JobResourceAssignment.
    """
    from sqlalchemy import text
    from app.database import engine
    try:
        with engine.begin() as conn:
            # Verifica colonne (per evitare errore su DB pre-α.55)
            jra_cols = {r[1] for r in conn.execute(text("PRAGMA table_info(job_resource_assignments)"))}
            res_cols = {r[1] for r in conn.execute(text("PRAGMA table_info(resources)"))}
            if "role_in_project" not in jra_cols:
                return
            select_role = "r.role" if "role" in res_cols else "NULL"
            select_daily = "r.daily_rate" if "daily_rate" in res_cols else "NULL"
            select_hourly = "r.hourly_rate" if "hourly_rate" in res_cols else "NULL"
            # v3.5.0-alpha.172.319 — created_at esplicito: la colonna è NOT NULL
            # e il default del modello vale solo via ORM. Senza, l'INSERT falliva
            # a ogni avvio appena c'era una coppia da ricostruire (job 14 KTCE25,
            # booking spostati da scripts/fix_kettice_quote_v2.py senza assignment).
            from app.services.clock import now_utc
            sql = text(f"""
                INSERT INTO job_resource_assignments
                  (job_id, resource_id, role_in_project, agreed_daily_rate, agreed_hourly_rate,
                   created_at)
                SELECT DISTINCT b.job_id, ba.resource_id,
                       {select_role}, {select_daily}, {select_hourly}, :now
                FROM booking_assignments ba
                JOIN bookings b ON b.id = ba.booking_id
                LEFT JOIN resources r ON r.id = ba.resource_id
                WHERE b.job_id IS NOT NULL
                  AND NOT EXISTS (
                    SELECT 1 FROM job_resource_assignments jra
                    WHERE jra.job_id = b.job_id
                      AND jra.resource_id = ba.resource_id
                  )
            """)
            result = conn.execute(sql, {"now": now_utc()})
            inserted = result.rowcount
            if inserted and inserted > 0:
                print(f"[backfill] {inserted} JobResourceAssignment ricostruiti da booking storici")
    except Exception as e:
        print(f"[backfill] resource_assignments failed: {e}")


def _auto_migrate_user_permission_exceptions():
    """α.172.381 (3p) — users.revoked_permissions e roles.permissions_seen."""
    from sqlalchemy import text as _text
    from app.database import engine
    with engine.begin() as conn:
        def cols(table):
            return {r[1] for r in conn.execute(_text(f"PRAGMA table_info({table})"))}
        if cols("users") and "revoked_permissions" not in cols("users"):
            conn.execute(_text("ALTER TABLE users ADD COLUMN revoked_permissions JSON"))
        if cols("roles") and "permissions_seen" not in cols("roles"):
            conn.execute(_text("ALTER TABLE roles ADD COLUMN permissions_seen JSON"))
        # α.172.384 — cost report rimandato al producer
        if cols("billing_batches"):
            have = cols("billing_batches")
            for c, ddl in (("returned_note", "TEXT"), ("returned_at", "DATETIME"),
                           ("returned_by_user_id", "INTEGER REFERENCES users(id)")):
                if c not in have:
                    conn.execute(_text(f"ALTER TABLE billing_batches ADD COLUMN {c} {ddl}"))
        # α.172.383 — general manager
        if cols("tenants") and "general_manager_user_id" not in cols("tenants"):
            conn.execute(_text("ALTER TABLE tenants ADD COLUMN general_manager_user_id "
                               "INTEGER REFERENCES users(id)"))
        # α.172.382 — account manager del progetto
        if cols("projects") and "account_manager_user_id" not in cols("projects"):
            conn.execute(_text("ALTER TABLE projects ADD COLUMN account_manager_user_id "
                               "INTEGER REFERENCES users(id)"))


def _auto_migrate_batch_line_deliverable():
    """α.172.380 (3c) — billing_batch_lines: job_cost_line_id diventa
    facoltativo e nasce job_deliverable_id (le consegne entrano nel lotto).
    SQLite non toglie un NOT NULL con ALTER: ricostruisco la tabella dallo
    schema del modello, copiando i dati. Idempotente."""
    from sqlalchemy import inspect, text as _text
    from sqlalchemy.schema import CreateIndex, CreateTable
    from app.database import engine
    from app.models.models import BillingBatchLine
    insp = inspect(engine)
    if "billing_batch_lines" not in insp.get_table_names():
        return
    cols = [c["name"] for c in insp.get_columns("billing_batch_lines")]
    if "job_deliverable_id" in cols:
        return
    print("[auto-migrate] billing_batch_lines: consegne nel lotto -> rebuild tabella")
    table = BillingBatchLine.__table__
    ddl = str(CreateTable(table).compile(engine)).replace(
        "CREATE TABLE billing_batch_lines", "CREATE TABLE billing_batch_lines_new", 1)
    col_list = ", ".join(f'"{c}"' for c in cols)
    with engine.begin() as conn:
        conn.execute(_text("PRAGMA foreign_keys=OFF"))
        conn.execute(_text(ddl))
        conn.execute(_text(
            f"INSERT INTO billing_batch_lines_new ({col_list}) "
            f"SELECT {col_list} FROM billing_batch_lines"))
        conn.execute(_text("DROP TABLE billing_batch_lines"))
        conn.execute(_text("ALTER TABLE billing_batch_lines_new RENAME TO billing_batch_lines"))
        for idx in table.indexes:
            conn.execute(_text(str(CreateIndex(idx, if_not_exists=True).compile(engine))))
        conn.execute(_text("PRAGMA foreign_keys=ON"))


def _auto_migrate_restructure_phase1():
    """v3.5.0-alpha.172 — Auto-fix colonne Sprint 1 Restructure (memory
    `feedback_auto_migrate_columns`). Idempotente: ALTER TABLE ADD COLUMN
    solo se mancanti. Per nuove tabelle (booking_deliverables,
    deliverable_*, vfx_shots, pricelist_units, advance_payment_deliverable_
    allocations) si appoggia a `Base.metadata.create_all()` chiamato da
    `create_tables()` poco prima.

    Per backfill dati (pricelist_units seed, unit_nature, autospawn JCL→
    Deliverable) preferisci sempre `scripts/migrate_restructure_phase1.py`
    esplicito. Qui solo schema-level guardrail anti-crash.
    """
    from sqlalchemy import text
    from app.database import engine
    try:
        with engine.begin() as conn:
            def cols(table):
                return {r[1] for r in conn.execute(text(f"PRAGMA table_info({table})"))}
            jd_cols = cols("job_deliverables")
            jd_alters = [
                ("quote_line_id",        "INTEGER REFERENCES quote_lines(id)"),
                ("unit",                 "VARCHAR(20)"),
                ("unit_price",           "FLOAT NOT NULL DEFAULT 0"),
                ("unit_nature",          "VARCHAR(32) NOT NULL DEFAULT 'deliverable_qty'"),
                ("quantity_planned",     "FLOAT NOT NULL DEFAULT 1"),
                ("quantity_delivered",   "FLOAT NOT NULL DEFAULT 0"),
                ("total_quoted",         "FLOAT NOT NULL DEFAULT 0"),
                ("total_accrued",        "FLOAT NOT NULL DEFAULT 0"),
                ("total_cost_accrued",   "FLOAT NOT NULL DEFAULT 0"),
                ("accrued_stale",        "BOOLEAN NOT NULL DEFAULT 0"),
                ("confirmed_at",         "DATETIME"),
                ("confirmed_by_user_id", "INTEGER REFERENCES users(id)"),
                ("billing_status",       "VARCHAR(32) NOT NULL DEFAULT 'not_billed'"),
                ("billing_batch_id",     "INTEGER REFERENCES billing_batches(id)"),
                ("billed_amount",        "FLOAT"),
                ("deleted_by_user_id",   "INTEGER REFERENCES users(id)"),
                # v3.5.0-alpha.172.115 (Tier 2.5) — FK al DeliveryItem strutturato
                ("delivery_item_id",     "INTEGER REFERENCES delivery_items(id)"),
            ]
            for col, ddl in jd_alters:
                if col not in jd_cols:
                    print(f"[auto-migrate-a172] job_deliverables.{col} -> ALTER")
                    conn.execute(text(f"ALTER TABLE job_deliverables ADD COLUMN {col} {ddl}"))

            q_cols = cols("quotes")
            for col, ddl in [
                ("subtotal_gross_jcl",         "FLOAT NOT NULL DEFAULT 0"),
                ("subtotal_gross_deliverable", "FLOAT NOT NULL DEFAULT 0"),
            ]:
                if col not in q_cols:
                    print(f"[auto-migrate-a172] quotes.{col} -> ALTER")
                    conn.execute(text(f"ALTER TABLE quotes ADD COLUMN {col} {ddl}"))

            pi_cols = cols("price_items")
            if "unit_nature" not in pi_cols:
                print("[auto-migrate-a172] price_items.unit_nature -> ALTER")
                conn.execute(text(
                    "ALTER TABLE price_items ADD COLUMN unit_nature VARCHAR(32) "
                    "NOT NULL DEFAULT 'deliverable_qty'"
                ))
    except Exception as e:
        print(f"[auto-migrate-a172] failed: {e}")


def _auto_migrate_bundle_i():
    """v3.5.0-alpha.172.89 (Bundle I) — Stati nested deliverable + cascade QC.
    Idempotente: ALTER + UPDATE solo se mancano colonne / status legacy.
    Per backfill dati pulito preferisci `scripts/migrate_phase_i_deliverable_status.py`.
    """
    from sqlalchemy import text
    from app.database import engine
    try:
        with engine.begin() as conn:
            def cols(table):
                return {r[1] for r in conn.execute(text(f"PRAGMA table_info({table})"))}
            jd_cols = cols("job_deliverables")
            if "qc_substatus" not in jd_cols:
                print("[auto-migrate-bundle-i] job_deliverables.qc_substatus -> ALTER")
                conn.execute(text(
                    "ALTER TABLE job_deliverables ADD COLUMN qc_substatus VARCHAR(20) NULL"
                ))
            a_cols = cols("assets")
            if "status" not in a_cols:
                print("[auto-migrate-bundle-i] assets.status -> ALTER")
                conn.execute(text(
                    "ALTER TABLE assets ADD COLUMN status VARCHAR(20) NOT NULL DEFAULT 'planned'"
                ))
            # Mapping legacy status (idempotente: WHERE status IN (...))
            status_map = [
                ("in_production", "in_progress", None),
                ("file_attached", "in_progress", None),
                ("qc_running",    "qc",          "in_progress"),
                ("qc_passed",     "qc",          "passed"),
                ("qc_failed",     "qc",          "rejected"),
                ("accepted",      "closed",      None),
                ("rejected",      "delivered",   None),
            ]
            for old, new_main, new_sub in status_map:
                if new_sub:
                    res = conn.execute(text(
                        "UPDATE job_deliverables SET status=:new_main, qc_substatus=:new_sub "
                        "WHERE status=:old"
                    ), {"new_main": new_main, "new_sub": new_sub, "old": old})
                else:
                    res = conn.execute(text(
                        "UPDATE job_deliverables SET status=:new_main, qc_substatus=NULL "
                        "WHERE status=:old"
                    ), {"new_main": new_main, "old": old})
                if res.rowcount:
                    print(f"[auto-migrate-bundle-i] {res.rowcount}x deliverable.status {old} -> {new_main}"
                          + (f"+{new_sub}" if new_sub else ""))
            # Asset.status backfill: file_path valorizzato -> uploaded
            res = conn.execute(text(
                "UPDATE assets SET status='uploaded' "
                "WHERE status='planned' AND file_path IS NOT NULL AND file_path != ''"
            ))
            if res.rowcount:
                print(f"[auto-migrate-bundle-i] {res.rowcount}x asset.status planned -> uploaded")
            # Indici (idempotenti via IF NOT EXISTS)
            conn.execute(text(
                "CREATE INDEX IF NOT EXISTS ix_deliverables_status_substatus "
                "ON job_deliverables(status, qc_substatus)"
            ))
            conn.execute(text(
                "CREATE INDEX IF NOT EXISTS ix_assets_tenant_status "
                "ON assets(tenant_id, status)"
            ))
    except Exception as e:
        print(f"[auto-migrate-bundle-i] failed: {e}")


def _auto_reclassify_physical_deliverables():
    """v3.5.0-alpha.172.93 (Bundle K2) — Reclassify deliverable digital→physical
    per LTO/HDD/CRU/Blu-Ray/DVD/tape/nastro/USB-drive. Match keyword su
    PriceItem.name + PriceItem.keywords (JSON). Idempotente: skip se già
    physical. Esegue UPDATE in singola transazione.
    """
    from sqlalchemy import text
    from app.database import engine
    PATTERNS = (
        "lto", "hdd", "cru", "tape", "nastro", "nastri",
        "blu-ray", "bluray", "blu ray", "dvd",
        "shuttle", "usb drive", "harddisk", "hard disk", "hard-disk",
        "drive consegna", "disco rigido", "supporto fisico",
    )
    try:
        with engine.begin() as conn:
            # Trova price_items che matchano (case-insensitive substring)
            ors = " OR ".join(
                ["LOWER(name) LIKE :p" + str(i)
                 + " OR LOWER(COALESCE(description,'')) LIKE :p" + str(i)
                 + " OR LOWER(COALESCE(keywords,'')) LIKE :p" + str(i)
                 for i, _ in enumerate(PATTERNS)]
            )
            params = {f"p{i}": f"%{p}%" for i, p in enumerate(PATTERNS)}
            rows = conn.execute(text(
                f"SELECT id FROM price_items WHERE {ors}"
            ), params).fetchall()
            pi_ids = [r[0] for r in rows]
            if not pi_ids:
                return
            # Update deliverable digital→physical per quei price_item.
            placeholders = ",".join([f":id{i}" for i, _ in enumerate(pi_ids)])
            res = conn.execute(text(
                f"UPDATE job_deliverables SET nature='physical' "
                f"WHERE nature='digital' AND price_item_id IN ({placeholders})"
            ), {f"id{i}": v for i, v in enumerate(pi_ids)})
            if res.rowcount:
                print(f"[auto-reclassify-bundle-k2] {res.rowcount}x deliverable digital -> physical "
                      f"(matched {len(pi_ids)} price_items)")
    except Exception as e:
        print(f"[auto-reclassify-bundle-k2] failed: {e}")


def _auto_migrate_bundle_l_stack1():
    """v3.5.0-alpha.172.95 (Bundle L Stack 1) — Schema migrations per:
    - job_deliverables.variant_id + variant_language/territory/format
    - assets.tech_specs_json + tech_specs_extractor + tech_specs_extracted_at + tech_specs_schema_version
    - tabelle variant_schema_versions + delivery_variants (via create_tables se non esistono).

    Idempotente: ALTER + CREATE solo se mancanti.
    """
    from sqlalchemy import text
    from app.database import engine
    try:
        with engine.begin() as conn:
            def cols(table):
                return {r[1] for r in conn.execute(text(f"PRAGMA table_info({table})"))}

            jd_cols = cols("job_deliverables")
            for col, decl in [
                ("variant_id", "INTEGER NULL REFERENCES delivery_variants(id)"),
                ("variant_language", "VARCHAR(10) NULL"),
                ("variant_territory", "VARCHAR(10) NULL"),
                ("variant_format", "VARCHAR(20) NULL"),
            ]:
                if col not in jd_cols:
                    print(f"[auto-migrate-bundle-l] job_deliverables.{col} -> ALTER")
                    conn.execute(text(f"ALTER TABLE job_deliverables ADD COLUMN {col} {decl}"))

            a_cols = cols("assets")
            for col, decl in [
                ("tech_specs_json", "TEXT NULL"),  # SQLite JSON stored as TEXT
                ("tech_specs_extractor", "VARCHAR(40) NULL"),
                ("tech_specs_extracted_at", "DATETIME NULL"),
                ("tech_specs_schema_version", "VARCHAR(20) NULL"),
            ]:
                if col not in a_cols:
                    print(f"[auto-migrate-bundle-l] assets.{col} -> ALTER")
                    conn.execute(text(f"ALTER TABLE assets ADD COLUMN {col} {decl}"))

            conn.execute(text(
                "CREATE INDEX IF NOT EXISTS ix_jd_variant_id ON job_deliverables(variant_id)"
            ))
    except Exception as e:
        print(f"[auto-migrate-bundle-l] failed: {e}")


def _seed_variant_schema_v1():
    """v3.5.0-alpha.172.95 (Bundle L Stack 1) — Carica schemas/variant_v1.json
    in VariantSchemaVersion(version='v1', is_active=True) se non esiste.
    Idempotente.
    """
    import json as _json
    from pathlib import Path
    from app.database import SessionLocal
    from app.models.variant import VariantSchemaVersion
    schema_path = Path(__file__).resolve().parent.parent / "schemas" / "variant_v1.json"
    if not schema_path.exists():
        print(f"[seed-variant-schema] schema file mancante: {schema_path}")
        return
    db = SessionLocal()
    try:
        existing = db.query(VariantSchemaVersion).filter(VariantSchemaVersion.version == "v1").first()
        if existing:
            return
        with schema_path.open("r", encoding="utf-8") as f:
            schema = _json.load(f)
        db.add(VariantSchemaVersion(
            version="v1",
            schema_json=schema,
            description="Canonical schema v1 (Bundle L Stack 1)",
            is_active=True,
        ))
        db.commit()
        print("[seed-variant-schema] v1 caricato da schemas/variant_v1.json")
    except Exception as e:
        print(f"[seed-variant-schema] failed: {e}")
    finally:
        db.close()


def _auto_backfill_jd_variant_match():
    """v3.5.0-alpha.172.96 (Bundle L Stack 1) — Best-effort backfill:
    per ogni JobDeliverable con variant_id NULL, prova matching via keyword
    su `name` vs DeliveryVariant.name del catalog tenant. Idempotente.

    Strategy LITE (no AI): tokenize entrambi, score Jaccard. Soglia 0.6
    minima per assegnare. Variant migliore vince. Stack 4 introdurrà
    suggest_variants_for_job capability AI per i casi rimasti NULL.
    """
    from app.database import SessionLocal
    from app.models.models import JobDeliverable
    from app.models.variant import DeliveryVariant

    def _tokens(s: str) -> set[str]:
        import re as _re
        return {t for t in _re.split(r"[^a-z0-9]+", (s or "").lower()) if t and len(t) >= 3}

    db = SessionLocal()
    try:
        candidates = db.query(JobDeliverable).filter(JobDeliverable.variant_id.is_(None)).all()
        if not candidates:
            return
        variants = db.query(DeliveryVariant).filter(DeliveryVariant.is_active == True).all()  # noqa: E712
        if not variants:
            return
        var_tokens = [(v, _tokens(v.name)) for v in variants]
        matched = 0
        for d in candidates:
            d_t = _tokens(d.name)
            if not d_t:
                continue
            best_score = 0.0
            best_v = None
            for v, vt in var_tokens:
                if v.tenant_id != d.tenant_id:
                    continue
                union = d_t | vt
                inter = d_t & vt
                if not union:
                    continue
                score = len(inter) / len(union)
                if score > best_score:
                    best_score = score
                    best_v = v
            if best_v and best_score >= 0.6:
                d.variant_id = best_v.id
                d.variant_language = best_v.language
                d.variant_territory = best_v.territory
                d.variant_format = best_v.delivery_format
                matched += 1
        if matched:
            db.commit()
            print(f"[auto-backfill-bundle-l] {matched} JobDeliverable → variant_id assegnato (Jaccard ≥0.6)")
    except Exception as e:
        print(f"[auto-backfill-bundle-l] failed: {e}")
    finally:
        db.close()


def _auto_migrate_bundle_l_stack2():
    """v3.5.0-alpha.172.98 (Bundle L Stack 2) — ALTER tenants per aggiungere
    `tech_specs_refresh_days` se mancante. Le nuove tabelle qc_events +
    qc_reports sono create da `create_tables()` (Base.metadata.create_all).

    Idempotente: skip se la colonna esiste gia'.
    """
    from sqlalchemy import inspect, text
    from app.database import engine
    try:
        insp = inspect(engine)
        cols = {c["name"] for c in insp.get_columns("tenants")}
        if "tech_specs_refresh_days" not in cols:
            with engine.begin() as conn:
                conn.execute(text(
                    "ALTER TABLE tenants ADD COLUMN tech_specs_refresh_days "
                    "INTEGER NOT NULL DEFAULT 30"
                ))
            print("[auto-migrate-stack2] tenants.tech_specs_refresh_days added")
    except Exception as e:
        print(f"[auto-migrate-stack2] failed: {e}")


def _auto_migrate_kdm_tables():
    """Crea le tabelle KDM (v3.5.0-alpha.172.226) se mancanti. Idempotente.
    Tutto in tabelle nuove: nessuna ALTER su tabelle esistenti."""
    from app.database import create_tables
    from sqlalchemy import inspect as _inspect
    from app.database import engine
    insp = _inspect(engine)
    needed = {"dcp_cpls", "cinema_facilities", "cinema_servers",
              "kdm_requests", "kdm_request_events", "kdm_request_links"}
    if not needed.issubset(set(insp.get_table_names())):
        create_tables()  # Base.metadata.create_all — crea solo le mancanti


def _auto_migrate_extra_billing():
    """Crea extra_billing_proposals (v3.5.0-alpha.172.272, Fase 4b) se mancante.
    Idempotente: nessuna ALTER, solo tabella nuova."""
    from app.database import create_tables
    from sqlalchemy import inspect as _inspect
    from app.database import engine
    insp = _inspect(engine)
    if "extra_billing_proposals" not in set(insp.get_table_names()):
        create_tables()


def _auto_migrate_sync_identity():
    """Integrazione PAWS fase B: uuid + updated_at sul perimetro di sync.
    Idempotente; logica in app/services/sync_identity_migration.py."""
    from app.database import engine
    from app.services.sync_identity_migration import migrate_sync_identity, migrate_integration_switch
    for col in migrate_integration_switch(engine):
        print(f"[auto-migrate] tenants.{col} mancante -> ALTER TABLE")
    for table, info in migrate_sync_identity(engine).items():
        print(f"[auto-migrate] {table}: colonne {info['added'] or '-'}, uuid assegnati {info['uuid_filled']}")


def _auto_backfill_qc_events_stack2():
    """v3.5.0-alpha.172.98 (Bundle L Stack 2) — Backfill synthetic QCEvent
    stream per JobDeliverable legacy con qc_substatus != NULL (Bundle I).

    Strategia unificata (scenari A/B/C):
    - Skip se QCReport gia' esiste per il deliverable (idempotente).
    - Per deliverable con qc_substatus in (in_progress, passed, rejected):
      spawn qc_started + (qc_passed | qc_failed) con payload_json = legacy
      qc_report_json (se presente, altrimenti dict vuoto + nota).
    - source="legacy_backfill" per audit trail.
    """
    from app.database import SessionLocal
    from app.models.models import JobDeliverable, QCEvent, QCReport, QCEventType, QCSubstatus
    db = SessionLocal()
    try:
        candidates = (
            db.query(JobDeliverable)
            .filter(JobDeliverable.qc_substatus.isnot(None))
            .all()
        )
        if not candidates:
            return
        spawned = 0
        for d in candidates:
            # Idempotenza: se gia' c'e' un QCReport (o eventi), skip.
            has_report = db.query(QCReport).filter(
                QCReport.deliverable_id == d.id
            ).first() is not None
            has_events = db.query(QCEvent).filter(
                QCEvent.deliverable_id == d.id
            ).first() is not None
            if has_report or has_events:
                continue

            occurred = d.qc_run_at or d.updated_at or now_utc()
            base_payload = dict(d.qc_report_json or {})
            base_payload.setdefault("note", "Legacy backfill da JobDeliverable.qc_substatus")

            # qc_started
            db.add(QCEvent(
                tenant_id=d.tenant_id,
                deliverable_id=d.id,
                qc_number=1,
                sequence=1,
                event_type=QCEventType.qc_started,
                payload_json={"qc_number": 1, "source": "legacy_backfill"},
                operator_id=d.qc_run_by_user_id,
                occurred_at=occurred,
                source="legacy_backfill",
            ))

            # Terminal event coerente con qc_substatus
            if d.qc_substatus == QCSubstatus.passed:
                term_event = QCEventType.qc_passed
            elif d.qc_substatus == QCSubstatus.rejected:
                term_event = QCEventType.qc_failed
                base_payload.setdefault("primary_cause", "Legacy: imported as rejected")
            else:  # in_progress: niente terminal event
                term_event = None

            if term_event is not None:
                db.add(QCEvent(
                    tenant_id=d.tenant_id,
                    deliverable_id=d.id,
                    qc_number=1,
                    sequence=2,
                    event_type=term_event,
                    payload_json=base_payload,
                    operator_id=d.qc_run_by_user_id,
                    occurred_at=occurred,
                    source="legacy_backfill",
                ))
            spawned += 1
        if spawned:
            db.commit()
            print(f"[auto-backfill-stack2] {spawned} deliverable -> QCEvent stream synthetic")
    except Exception as e:
        print(f"[auto-backfill-stack2] failed: {e}")
        db.rollback()
    finally:
        db.close()


def _auto_backfill_quote_v1_suffix():
    """v3.5.0-alpha.172.97 — Backfill suffix `-v1` su Quote.number legacy.

    Folder-view UI raggruppa le quote per base_code = number senza suffix
    `-vN`. Per uniformita', ogni quote esistente senza suffix viene rinominata
    aggiungendo `-v1`. Idempotente: salta quelle gia' con suffix.

    Gestisce:
      - Quote attive (`Q-2026-001` → `Q-2026-001-v1`)
      - Quote cestinate con bin-prefix (`~B5~Q-2026-001` → `~B5~Q-2026-001-v1`)
      - Collision: se il target esiste, append `_R<id>` come salvagente
        (caso patologico, non dovrebbe mai capitare).

    Bypassa il soft-delete filter via `include_deleted=True`.
    """
    import re
    from app.database import SessionLocal
    from app.models.models import Quote
    from app.services.soft_delete import _BIN_PREFIX_RE
    SUFFIX_RE = re.compile(r"-v\d+$")
    db = SessionLocal()
    try:
        rows = (
            db.query(Quote)
            .execution_options(include_deleted=True)
            .all()
        )
        # Pre-calcola index di tutti i number esistenti per collision check O(1)
        existing_numbers = {r.number for r in rows if r.number}
        # Integrazione PAWS: il numero dei preventivi PAWS è di PAWS, mai rinominare
        from app.models import ExternalLink
        paws_quote_ids = {lid for (lid,) in db.query(ExternalLink.local_id).filter(
            ExternalLink.entity_type == "quotes", ExternalLink.master == "external")}
        renamed = 0
        for q in rows:
            if not q.number or q.id in paws_quote_ids:
                continue
            # Strip bin-prefix (se cestinata) per ispezionare il core
            bin_match = _BIN_PREFIX_RE.match(q.number)
            core = q.number[bin_match.end():] if bin_match else q.number
            prefix = q.number[:bin_match.end()] if bin_match else ""
            # Skip se gia' ha suffix -vN
            if SUFFIX_RE.search(core):
                continue
            new_core = f"{core}-v1"
            new_number = prefix + new_core
            # Collision guard
            if new_number in existing_numbers:
                new_number = f"{new_number}_R{q.id}"
            existing_numbers.discard(q.number)
            existing_numbers.add(new_number)
            q.number = new_number
            renamed += 1
        if renamed:
            db.commit()
            print(f"[auto-migrate-α.172.97] backfilled -v1 suffix on {renamed} legacy quotes")
    except Exception as e:
        print(f"[auto-backfill-v1] failed: {e}")
        db.rollback()
    finally:
        db.close()


def _auto_bin_prefix_deleted_quotes():
    """v3.5.0-alpha.172.97 — Backfill: rinomina `number` delle Quote gia' in
    cestino con prefisso bin (`~B<id>~<original>`) per liberare il number
    originale a nuove quote/versioni. Idempotente: salta quelle gia' bin-prefixed.

    Bypassa il soft-delete filter via `include_deleted=True`.
    """
    from app.database import SessionLocal
    from app.models.models import Quote
    from app.services.soft_delete import _bin_number, _BIN_PREFIX_RE
    db = SessionLocal()
    try:
        deleted = (
            db.query(Quote)
            .execution_options(include_deleted=True)
            .filter(Quote.deleted_at.isnot(None))
            .all()
        )
        renamed = 0
        for q in deleted:
            if not q.number:
                continue
            if _BIN_PREFIX_RE.match(q.number):
                continue
            q.number = _bin_number(q.id, q.number)
            renamed += 1
        if renamed:
            db.commit()
            print(f"[auto-bin-prefix] {renamed} Quote cestinate rinominate con prefisso bin")
    except Exception as e:
        print(f"[auto-bin-prefix] failed: {e}")
        db.rollback()
    finally:
        db.close()


@asynccontextmanager
async def lifespan(app: FastAPI):
    # v3.5.0-alpha.172.142 — fail-closed: rifiuta l'avvio se app_env=production
    # con secret/auth insicuri (no-op in development).
    from app.config import assert_production_security
    assert_production_security()
    create_tables()
    # Integrazione PAWS fase B — uuid/updated_at sulle entità del perimetro di
    # sync. PRIMA di ogni altro step: i backfill successivi usano l'ORM, che
    # seleziona già le nuove colonne.
    try:
        _auto_migrate_sync_identity()
    except Exception as e:
        print(f"[lifespan] _auto_migrate_sync_identity failed: {e}")
    # Auto-fix colonne aggiunte di recente (v3.4.27.1) — evita crash se
    # l'utente ha pull-ato senza lanciare la migrazione [K]
    try:
        _auto_migrate_columns()
    except Exception as e:
        print(f"[lifespan] _auto_migrate_columns failed: {e}")
    # α.172.381 (3p) — eccezioni di permesso per utente
    try:
        _auto_migrate_user_permission_exceptions()
    except Exception as e:
        print(f"[lifespan] _auto_migrate_user_permission_exceptions failed: {e}")
    # α.172.380 (3c) — consegne nel lotto di fatturazione
    try:
        _auto_migrate_batch_line_deliverable()
    except Exception as e:
        print(f"[lifespan] _auto_migrate_batch_line_deliverable failed: {e}")
    # v3.5.0-alpha.172 — Auto-fix colonne Sprint 1 Restructure
    try:
        _auto_migrate_restructure_phase1()
    except Exception as e:
        print(f"[lifespan] _auto_migrate_restructure_phase1 failed: {e}")
    # v3.5.0-alpha.172.89 — Auto-fix Bundle I (stati nested deliverable)
    try:
        _auto_migrate_bundle_i()
    except Exception as e:
        print(f"[lifespan] _auto_migrate_bundle_i failed: {e}")
    # v3.5.0-alpha.172.93 — Bundle K2: reclassify LTO/HDD/CRU/Blu-Ray digital→physical
    try:
        _auto_reclassify_physical_deliverables()
    except Exception as e:
        print(f"[lifespan] _auto_reclassify_physical_deliverables failed: {e}")
    # v3.5.0-alpha.172.95 — Bundle L Stack 1: schema migrations + seed
    try:
        _auto_migrate_bundle_l_stack1()
    except Exception as e:
        print(f"[lifespan] _auto_migrate_bundle_l_stack1 failed: {e}")
    try:
        _seed_variant_schema_v1()
    except Exception as e:
        print(f"[lifespan] _seed_variant_schema_v1 failed: {e}")
    try:
        _auto_backfill_jd_variant_match()
    except Exception as e:
        print(f"[lifespan] _auto_backfill_jd_variant_match failed: {e}")
    # v3.5.0-alpha.172.97 — Bin-prefix retroattivo su Quote.number cestinate
    # per liberare UNIQUE constraint (vedi soft_delete._bin_number).
    try:
        _auto_bin_prefix_deleted_quotes()
    except Exception as e:
        print(f"[lifespan] _auto_bin_prefix_deleted_quotes failed: {e}")
    # v3.5.0-alpha.172.97 — Backfill suffix -v1 su Quote.number legacy per
    # uniformare il numbering al folder-view (raggruppa per base_code).
    try:
        _auto_backfill_quote_v1_suffix()
    except Exception as e:
        print(f"[lifespan] _auto_backfill_quote_v1_suffix failed: {e}")
    # v3.5.0-alpha.172.98 (Bundle L Stack 2) — ALTER tenants + register listener
    # + backfill QCEvent stream da JobDeliverable.qc_substatus legacy.
    try:
        _auto_migrate_bundle_l_stack2()
    except Exception as e:
        print(f"[lifespan] _auto_migrate_bundle_l_stack2 failed: {e}")
    # v3.5.0-alpha.172.226 — KDM/DKDM request tracking tables.
    try:
        _auto_migrate_kdm_tables()
    except Exception as e:
        print(f"[lifespan] _auto_migrate_kdm_tables failed: {e}")
    # v3.5.0-alpha.172.272 — Fase 4b extra billing proposals table.
    try:
        _auto_migrate_extra_billing()
    except Exception as e:
        print(f"[lifespan] _auto_migrate_extra_billing failed: {e}")
    try:
        from app.services.qc_event_listener import init_qc_event_listeners
        init_qc_event_listeners()
    except Exception as e:
        print(f"[lifespan] init_qc_event_listeners failed: {e}")
    try:
        _auto_backfill_qc_events_stack2()
    except Exception as e:
        print(f"[lifespan] _auto_backfill_qc_events_stack2 failed: {e}")
    # v3.5.0-alpha.111 — Backfill JobResourceAssignment da booking storici
    try:
        _backfill_resource_assignments()
    except Exception as e:
        print(f"[lifespan] _backfill_resource_assignments failed: {e}")
    # v3.5.0-alpha.7 — Registra event listener per soft-delete (Quote).
    # Filtra automaticamente i record con deleted_at != NULL su tutte le
    # query SELECT, salvo execution_options(include_deleted=True).
    try:
        from app.services.soft_delete import _install_soft_delete_filter
        _install_soft_delete_filter()
    except Exception as e:
        print(f"[lifespan] soft-delete listener init failed: {e}")
    # v3.5.0-alpha.166 — Auto-sync pct derivato su AdvancePaymentAllocation.
    # Listener garantisce pct = amount/AP.amount dopo insert/update.
    try:
        from app.services import advance_alloc_listener  # noqa: F401
        advance_alloc_listener.install()
    except Exception as e:
        print(f"[lifespan] advance_alloc_listener init failed: {e}")
    # v3.5.0-alpha.167 — Snapshot cost_rate su BookingAssignment al
    # create/update. Cambio tariffa Resource futura non impatta storia.
    try:
        from app.services import booking_assignment_listener  # noqa: F401
        booking_assignment_listener.install()
    except Exception as e:
        print(f"[lifespan] booking_assignment_listener init failed: {e}")
    # v3.5.0-alpha.172.9 (Sprint 5 T2) — Check JCL legacy non-time-based al
    # boot e notifica admin se trovate. Idempotente: skip se già pending.
    try:
        from app.database import SessionLocal
        from app.services.jcl_to_deliverable_migrator import notify_admins_if_legacy
        _db = SessionLocal()
        try:
            res = notify_admins_if_legacy(_db)
            _db.commit()
            if res.get("notified"):
                print(f"[lifespan] legacy_jcl_non_time notify: {res['count']} JCL su {res['jobs']} job")
        finally:
            _db.close()
    except Exception as e:
        print(f"[lifespan] notify_admins_if_legacy failed: {e}")
    # v3.5.0-alpha.172.19 — Backfill silent unit_nature su PriceItem +
    # JobDeliverable. Idempotente, safe-to-rerun. Corregge default sbagliato
    # post-migration α.172.1 (tutti deliverable_qty) e mantiene allineato il
    # mapping unit → nature in caso di update PriceItem senza UI.
    try:
        from app.database import SessionLocal
        from scripts.migrate_backfill_unit_nature import run_silent_backfill
        _db = SessionLocal()
        try:
            res = run_silent_backfill(_db)
            _db.commit()
            if res["price_items_fixed"] or res["deliverables_fixed"]:
                print(
                    f"[lifespan] unit_nature backfill: "
                    f"PriceItem={res['price_items_fixed']}, "
                    f"Deliverable={res['deliverables_fixed']}"
                )
        finally:
            _db.close()
    except Exception as e:
        print(f"[lifespan] unit_nature backfill failed: {e}")
    settings.upload_dir.mkdir(parents=True, exist_ok=True)
    (settings.upload_dir / "assets").mkdir(exist_ok=True)
    (settings.upload_dir / "thumbnails").mkdir(exist_ok=True)
    # Bootstrap ruoli built-in (v3.4.27)
    try:
        from app.database import SessionLocal
        from app.services.rbac import ensure_built_in_roles
        _db = SessionLocal()
        try:
            ensure_built_in_roles(_db)
        finally:
            _db.close()
    except Exception as e:
        print(f"[lifespan] ensure_built_in_roles failed: {e}")
    # v3.5.0-alpha.66.7 — Bootstrap preset listino built-in. I file in
    # app/data/pricelist_presets/*.json vengono caricati come
    # PricelistSnapshot kind=preset al boot, una volta per tenant.
    # Idempotente: se già esiste uno snapshot preset con stesso nome
    # derivato dal filename, viene saltato. I preset NON vengono mai
    # applicati automaticamente al listino — sono solo "pronti all'uso"
    # nella UI di /pricelist → 📦 Snapshot → Preset.
    try:
        from app.database import SessionLocal
        from app.models import (
            PricelistSnapshot, PricelistSnapshotKind, Tenant,
        )
        from app.services import pricelist_snapshot as _plsnap
        _db = SessionLocal()
        try:
            tenants = _db.query(Tenant).all()
            preset_files = _plsnap.list_preset_files()
            loaded = 0
            for tenant in tenants:
                for preset_path in preset_files:
                    preset_name = f"Preset: {preset_path.stem}"
                    existing = (
                        _db.query(PricelistSnapshot)
                        .filter(
                            PricelistSnapshot.tenant_id == tenant.id,
                            PricelistSnapshot.kind == PricelistSnapshotKind.preset,
                            PricelistSnapshot.name == preset_name,
                            PricelistSnapshot.deleted_at.is_(None),
                        )
                        .first()
                    )
                    if existing:
                        continue
                    try:
                        payload = _plsnap.load_preset_payload(preset_path.name)
                        _plsnap.create_snapshot_record(
                            _db,
                            tenant_id=tenant.id,
                            name=preset_name,
                            description=payload.get("description") or f"Preset {preset_path.name}",
                            kind=PricelistSnapshotKind.preset,
                            user_id=None,
                            payload=payload,
                        )
                        loaded += 1
                    except Exception as inner_e:
                        print(f"[lifespan] preset {preset_path.name} skipped: {inner_e}")
            if loaded:
                _db.commit()
                print(f"[lifespan] pricelist presets bootstrapped: {loaded}")
        finally:
            _db.close()
    except Exception as e:
        print(f"[lifespan] bootstrap pricelist presets failed: {e}")
    # Check deadline job al boot (v3.4.28) — emette notifiche per job con
    # end_date imminente, idempotente (dedup 14 giorni)
    try:
        from app.database import SessionLocal
        from app.services.job_deadline_check import check_job_deadlines
        _db = SessionLocal()
        try:
            n = check_job_deadlines(_db)
            if n:
                print(f"[lifespan] check_job_deadlines: {n} notifiche emesse")
        finally:
            _db.close()
    except Exception as e:
        print(f"[lifespan] check_job_deadlines failed: {e}")
    # v3.5.0-alpha.51 — Cleanup attachments copilot vecchi (> 7gg)
    try:
        from app.services.copilot_attachments import cleanup_old_attachments
        n = cleanup_old_attachments()
        if n:
            print(f"[lifespan] cleanup_old_attachments: {n} file copilot eliminati")
    except Exception as e:
        print(f"[lifespan] cleanup_old_attachments failed: {e}")
    # v3.5.0-alpha.51.1 fix C1 — Backfill JobCostLine.work_date dai booking
    # done. Le JCL pre-α.51.1 hanno work_date NULL, quindi billing.preview
    # cade nel fallback "current_month". Eseguito una volta sola: marker file
    # uploads/.work_date_backfilled per evitare re-run a ogni boot.
    try:
        marker = Path("uploads") / ".work_date_backfilled_v1"
        if not marker.exists():
            from app.database import SessionLocal
            from app.models import JobCostLine
            from app.services.cost_line_sync import recompute_cost_line_actual
            _db = SessionLocal()
            try:
                jcls = _db.query(JobCostLine).filter(JobCostLine.work_date.is_(None)).all()
                touched = 0
                for jcl in jcls:
                    r = recompute_cost_line_actual(_db, jcl)
                    if r.get("updated"):
                        touched += 1
                _db.commit()
                marker.write_text("ok")
                if touched:
                    print(f"[lifespan] backfill JCL.work_date: {touched}/{len(jcls)} righe popolate")
            finally:
                _db.close()
    except Exception as e:
        print(f"[lifespan] backfill JCL.work_date failed: {e}")
    # v3.5.0-alpha.55 — Backfill JobCostLine.total_expected dai booking.
    # Pre-α.55 total_expected era riempito solo da edit manuale, quindi
    # in molti DB esistenti vale = total_quoted e Over/Under viene 0.
    # Eseguito una volta sola: marker file uploads/.total_expected_backfilled_v1.
    try:
        marker = Path("uploads") / ".total_expected_backfilled_v1"
        if not marker.exists():
            from app.database import SessionLocal
            from app.models import JobCostLine
            from app.services.cost_line_sync import recompute_cost_line_actual
            _db = SessionLocal()
            try:
                jcls = _db.query(JobCostLine).all()
                touched = 0
                for jcl in jcls:
                    r = recompute_cost_line_actual(_db, jcl)
                    if r.get("updated"):
                        touched += 1
                _db.commit()
                marker.write_text("ok")
                if touched:
                    print(f"[lifespan] backfill JCL.total_expected: {touched}/{len(jcls)} righe ricalcolate")
            finally:
                _db.close()
    except Exception as e:
        print(f"[lifespan] backfill JCL.total_expected failed: {e}")
    # v3.5.0-alpha.172.325 — nuovo permesso "edit_post_monitor" (lavagna):
    # una volta sola ai ruoli che già modificano la pianificazione di tutti
    # (l'admin lo riceve comunque). Dopo, decide l'amministratore.
    try:
        marker = Path(settings.upload_dir) / ".grant_edit_post_monitor_v1"
        if not marker.exists():
            from app.database import SessionLocal
            from app.models import Role as _Role
            _db = SessionLocal()
            try:
                n = 0
                for r in _db.query(_Role).all():
                    perms = list(r.permissions or [])
                    if "edit_planning_all" in perms and "edit_post_monitor" not in perms:
                        r.permissions = perms + ["edit_post_monitor"]
                        n += 1
                _db.commit()
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.write_text("ok")
                if n:
                    print(f"[lifespan] permesso edit_post_monitor concesso a {n} ruoli")
            finally:
                _db.close()
    except Exception as e:
        print(f"[lifespan] grant edit_post_monitor failed: {e}")
    # v3.5.0-alpha.172.374 — nuovo permesso "delete_assets" (chiedere
    # l'eliminazione di file): una volta sola ai ruoli che già gestiscono i
    # media, così nessuno perde ciò che faceva. Dopo decide l'amministratore.
    try:
        marker = Path(settings.upload_dir) / ".grant_delete_assets_v1"
        if not marker.exists():
            from app.database import SessionLocal
            from app.models import Role as _Role
            _db = SessionLocal()
            try:
                n = 0
                for r in _db.query(_Role).all():
                    perms = list(r.permissions or [])
                    if "manage_assets" in perms and "delete_assets" not in perms:
                        r.permissions = perms + ["delete_assets"]
                        n += 1
                _db.commit()
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.write_text("ok")
                if n:
                    print(f"[lifespan] permesso delete_assets concesso a {n} ruoli")
            finally:
                _db.close()
    except Exception as e:
        print(f"[lifespan] grant delete_assets failed: {e}")
    # v3.5.0-alpha.58 — Backfill JCLBilledSlice da BillingBatch già fatturati.
    # Foundation per α.59 (hard-block backedit booking dentro periodo slice-ato)
    # e α.60 (cost report 3 colonne). Per ogni BillingBatchLine appartenente a
    # un batch invoiced con total_approved > 0 si crea uno slice retroattivo
    # con periodo del batch e snapshot quantità/importo della line.
    # Eseguito una volta sola: marker file uploads/.billed_slices_backfilled_v1.
    try:
        marker = Path("uploads") / ".billed_slices_backfilled_v1"
        if not marker.exists():
            from app.database import SessionLocal
            from app.models import (
                BillingBatch, BillingBatchLine, BillingBatchStatus,
                JCLBilledSlice,
            )
            _db = SessionLocal()
            try:
                batches = _db.query(BillingBatch).filter(
                    BillingBatch.status == BillingBatchStatus.invoiced
                ).all()
                created = 0
                skipped = 0
                for batch in batches:
                    for line in batch.lines:
                        if (line.total_approved or 0) <= 0.001:
                            continue
                        existing = _db.query(JCLBilledSlice).filter(
                            JCLBilledSlice.billing_batch_line_id == line.id
                        ).first()
                        if existing:
                            skipped += 1
                            continue
                        slice_ = JCLBilledSlice(
                            tenant_id=batch.tenant_id or 1,
                            job_cost_line_id=line.job_cost_line_id,
                            billing_batch_line_id=line.id,
                            invoice_id=batch.invoice_id,
                            period_start=batch.period_start,
                            period_end=batch.period_end,
                            billed_quantity=line.quantity or 0.0,
                            billed_amount=line.total_approved or 0.0,
                            unit_price_snap=line.unit_price or 0.0,
                        )
                        _db.add(slice_)
                        created += 1
                _db.commit()
                marker.write_text("ok")
                if created or skipped:
                    print(
                        f"[lifespan] backfill JCLBilledSlice: "
                        f"{created} creati, {skipped} già presenti, "
                        f"{len(batches)} batch invoiced scansionati"
                    )
            finally:
                _db.close()
    except Exception as e:
        print(f"[lifespan] backfill JCLBilledSlice failed: {e}")

    # v3.5.0-alpha.111.18 — Backfill JCL.billing_status da JCLBilledSlice +
    # Invoice.status. Causa diagnosticata: user vedeva "Da fatturare" su CR
    # mentre fatture risultavano "pagate". JCLBilledSlice backfill (precedente)
    # creava slice ma non aggiornava JCL.billing_status → restava not_billed.
    # Inoltre transizione paid (nuova α.111.18) non si applicava a fatture
    # già paid.
    # Logica per ogni JCL con almeno 1 slice:
    #   - se TUTTE le invoice linkate sono paid → JCL.billing_status = paid
    #   - altrimenti se almeno 1 slice esiste → JCL.billing_status = billed
    # Idempotente: marker uploads/.jcl_status_backfilled_v1.
    try:
        # v3.5.0-alpha.172.125 — rimosso `from pathlib import Path` locale:
        # rendeva Path una variabile locale per TUTTO il lifespan → i backfill
        # precedenti (work_date/total_expected/JCLBilledSlice) crashavano con
        # "cannot access local variable 'Path'". Usa il Path globale (riga 7).
        marker = Path("uploads") / ".jcl_status_backfilled_v1"
        if not marker.exists():
            marker.parent.mkdir(parents=True, exist_ok=True)
            from app.database import SessionLocal
            from app.models.models import (
                JCLBilledSlice, JobCostLine, Invoice, InvoiceStatus,
                JCLBillingStatus,
            )
            _db = SessionLocal()
            try:
                slices = _db.query(JCLBilledSlice).all()
                # Map jcl_id → set di invoice status
                jcl_to_inv_statuses = {}
                for s in slices:
                    if not s.job_cost_line_id or not s.invoice_id:
                        continue
                    inv = _db.query(Invoice).filter(Invoice.id == s.invoice_id).first()
                    if not inv:
                        continue
                    jcl_to_inv_statuses.setdefault(s.job_cost_line_id, []).append(inv.status)
                touched_paid = 0
                touched_billed = 0
                for jcl_id, statuses in jcl_to_inv_statuses.items():
                    jcl = _db.query(JobCostLine).filter(JobCostLine.id == jcl_id).first()
                    if not jcl:
                        continue
                    all_paid = bool(statuses) and all(st == InvoiceStatus.paid for st in statuses)
                    if all_paid:
                        if jcl.billing_status != JCLBillingStatus.paid:
                            jcl.billing_status = JCLBillingStatus.paid
                            touched_paid += 1
                    else:
                        if jcl.billing_status not in (JCLBillingStatus.billed, JCLBillingStatus.paid):
                            jcl.billing_status = JCLBillingStatus.billed
                            touched_billed += 1
                _db.commit()
                marker.write_text("ok")
                if touched_paid or touched_billed:
                    print(
                        f"[lifespan] backfill JCL.billing_status: "
                        f"{touched_paid} → paid, {touched_billed} → billed "
                        f"({len(jcl_to_inv_statuses)} JCL scansionati)"
                    )
            finally:
                _db.close()
    except Exception as e:
        print(f"[lifespan] backfill JCL paid failed: {e}")

    # v3.5.0-alpha.111.26 — Notifica producer ultimo giorno del mese per
    # verifica CR completati da trasmettere a fatturazione.
    # Idempotente via marker file per anno-mese (boot multipli stesso giorno
    # non rinotificano).
    try:
        from datetime import date as _date
        today = _date.today()
        # Ultimo giorno del mese: today.month != (today + 1d).month
        from datetime import timedelta as _td
        is_last_day = (today + _td(days=1)).month != today.month
        # Oppure primo giorno del mese (catch boot tardivo)
        is_first_day = today.day == 1
        if is_last_day or is_first_day:
            ref_month = today if is_last_day else (today - _td(days=1))
            marker = Path("uploads") / f".crcheck_notif_{ref_month.year:04d}-{ref_month.month:02d}.flag"
            if not marker.exists():
                marker.parent.mkdir(parents=True, exist_ok=True)
                from app.database import SessionLocal
                from app.services import notifications as notif_svc
                from app.models import NotificationKind, NotificationSeverity
                _db = SessionLocal()
                try:
                    mese_lbl = f"{ref_month.year}-{ref_month.month:02d}"
                    # α.172.385 (3d): a chi invia i cost report (Impostazioni → Processi)
                    from app.services import processes as _proc
                    _proc.notify_step(
                        _db, "cost_report", "submit", None,
                        kind=NotificationKind.cr_eom_review.value,
                        severity=NotificationSeverity.action_required.value,
                        title=f"📅 Verifica CR fine mese {mese_lbl}",
                        body=(
                            "Ultimo giorno del mese: verifica i Cost Report "
                            "dei progetti completati da trasmettere a "
                            "fatturazione. Le voci che hanno raggiunto il "
                            "quotato sono pronte; le voci sotto-quotato "
                            "richiedono conferma esplicita nel batch."
                        ),
                        link="/finance#billing",
                        payload={"reference_month": mese_lbl},
                    )
                    _db.commit()
                    marker.write_text("ok")
                    print(f"[lifespan] notifica CR EOM emessa per {mese_lbl}")
                finally:
                    _db.close()
    except Exception as e:
        print(f"[lifespan] notifica CR EOM failed: {e}")

    # v3.5.0-alpha.172.317 — email riassuntiva delle notifiche (porting Frame
    # MAM, fase 5): ogni 10 minuti, solo se SMTP è configurato in .env.
    import asyncio as _asyncio
    _digest_task = None

    async def _digest_loop():
        from app.database import SessionLocal
        from app.services.archive_notify import send_email_digests

        def _run():
            _db = SessionLocal()
            try:
                return send_email_digests(_db)
            finally:
                _db.close()
        while True:
            await _asyncio.sleep(600)
            try:
                r = await _asyncio.to_thread(_run)
                if r.get("sent") or r.get("failed"):
                    print(f"[digest] email notifiche: {r}")
            except Exception as e:  # mai fermare il loop
                print(f"[digest] errore: {e}")

    try:
        from app.services.archive_notify import smtp_configured
        if smtp_configured():
            _digest_task = _asyncio.create_task(_digest_loop())
    except Exception as e:
        print(f"[lifespan] digest loop non avviato: {e}")

    # v3.5.0-alpha.172.318 — sicurezza TPN: account inutilizzati da N giorni
    # disattivati, registro accessi oltre 13 mesi e sessioni vecchie puliti.
    # All'avvio e poi ogni 6 ore.
    def _security_maintenance():
        from app.database import SessionLocal
        from app.models import Tenant as _T
        from app.services import security as _sec
        _db = SessionLocal()
        try:
            out = {}
            for (tid,) in _db.query(_T.id).filter(_T.is_active == True).all():  # noqa: E712
                ids = _sec.disable_inactive_accounts(_db, tid)
                if ids:
                    out[tid] = len(ids)
            cl = _sec.cleanup(_db)
            return out, cl
        finally:
            _db.close()

    async def _security_loop():
        while True:
            try:
                dis, cl = await _asyncio.to_thread(_security_maintenance)
                if dis or cl.get("events") or cl.get("sessions"):
                    print(f"[security] account disattivati {dis} · pulizia {cl}")
            except Exception as e:
                print(f"[security] manutenzione fallita: {e}")
            await _asyncio.sleep(6 * 3600)

    # v3.5.0-alpha.172.321 — directory Google Workspace: account sospesi o
    # eliminati in Google disattivati anche in Claqo (solo tenant con
    # sincronizzazione automatica accesa). Ogni 30 minuti.
    def _directory_sync():
        from app.database import SessionLocal
        from app.services import google_directory as _gd
        _db = SessionLocal()
        out = {}
        try:
            for tid in _gd.auto_tenants(_db):
                try:
                    r = _gd.run(_db, tid, automatic=True)
                    if r["disabled"] or r["blocked"]:
                        out[tid] = {"disattivati": r["disabled"], "bloccato": r["blocked"]}
                except _gd.DirectoryError as e:
                    out[tid] = {"errore": str(e)}
            return out
        finally:
            _db.close()

    async def _directory_loop():
        while True:
            try:
                res = await _asyncio.to_thread(_directory_sync)
                if res:
                    print(f"[directory] {res}")
            except Exception as e:
                print(f"[directory] sincronizzazione fallita: {e}")
            await _asyncio.sleep(30 * 60)

    # nei test (session_enforcement=False) non gira: lavorerebbe in un thread
    # sullo stesso DB in memoria del test
    _security_task = _asyncio.create_task(_security_loop()) if settings.session_enforcement else None
    _directory_task = _asyncio.create_task(_directory_loop()) if settings.session_enforcement else None

    # v3.5.0-alpha.172.330 — catalogo modelli AI: elenco letto dai fornitori
    # 2 minuti dopo l'avvio e poi ogni 24 ore (app/services/ai_models_catalog.py).
    def _ai_catalog_run():
        from app.database import SessionLocal
        from app.services.ai_models_catalog import refresh_all
        _db = SessionLocal()
        try:
            return refresh_all(_db)
        finally:
            _db.close()

    async def _ai_catalog_loop():
        await _asyncio.sleep(120)
        while True:
            try:
                res = await _asyncio.to_thread(_ai_catalog_run)
                changes = {k: {"nuovi": v.get("new"), "dismessi": v.get("retired")}
                           for k, v in res.items() if v.get("new") or v.get("retired")}
                print(f"[ai-catalog] aggiornato {sorted(res)}" + (f" — {changes}" if changes else ""))
            except Exception as e:
                print(f"[ai-catalog] aggiornamento fallito: {e}")
            await _asyncio.sleep(24 * 3600)

    _ai_catalog_task = _asyncio.create_task(_ai_catalog_loop()) if settings.session_enforcement else None

    # v3.5.0-alpha.172.353 — EMAIL SIMPLE: analisi AI della posta ogni 30
    # minuti, solo per chi ha attivato la vista Semplice con aggiornamento
    # automatico; incrementale (solo thread nuovi o cambiati).
    def _mail_triage_run():
        from app.database import SessionLocal
        from app.services.mail_triage import run_all
        _db = SessionLocal()
        try:
            return run_all(_db)
        finally:
            _db.close()

    async def _mail_triage_loop():
        await _asyncio.sleep(180)
        while True:
            try:
                res = await _asyncio.to_thread(_mail_triage_run)
                if res:
                    print(f"[mail-triage] {res}")
            except Exception as e:
                print(f"[mail-triage] aggiornamento fallito: {e}")
            await _asyncio.sleep(30 * 60)

    _mail_triage_task = _asyncio.create_task(_mail_triage_loop()) if settings.session_enforcement else None

    # v3.5.0-alpha.172.363 — cartelle osservate: ogni minuto accoda la
    # scansione dei volumi con intervallo scaduto (app/services/watchfolders.py).
    def _watch_run():
        from app.database import SessionLocal
        from app.services.watchfolders import enqueue_due_scans
        _db = SessionLocal()
        try:
            ids = enqueue_due_scans(_db)
            _db.commit()
            return ids
        finally:
            _db.close()

    async def _watch_loop():
        await _asyncio.sleep(30)
        while True:
            try:
                await _asyncio.to_thread(_watch_run)
            except Exception as e:
                print(f"[watchfolders] scansione periodica fallita: {e}")
            await _asyncio.sleep(60)

    _watch_task = _asyncio.create_task(_watch_loop()) if settings.session_enforcement else None

    # v3.5.0-alpha.172.374 — una volta al giorno cancella le schede dei file
    # eliminati da più dei mesi impostati (app/services/deleted_retention.py).
    def _retention_run():
        from app.database import SessionLocal
        from app.services.deleted_retention import purge_expired
        _db = SessionLocal()
        try:
            n = purge_expired(_db)
            _db.commit()
            return n
        finally:
            _db.close()

    async def _retention_loop():
        await _asyncio.sleep(10 * 60)
        while True:
            try:
                n = await _asyncio.to_thread(_retention_run)
                if n:
                    print(f"[retention] cancellate {n} schede di file eliminati")
            except Exception as e:
                print(f"[retention] pulizia storico fallita: {e}")
            await _asyncio.sleep(24 * 3600)

    _retention_task = _asyncio.create_task(_retention_loop()) if settings.session_enforcement else None

    # v3.5.0-alpha.172.375 — backup automatico di tutto Claqo (app/services/backup.py):
    # ogni 10 minuti controlla se è ora; in caso di errore avvisa gli admin
    # (una volta al giorno).
    def _backup_run():
        from app.services import backup
        cfg = backup.load_config()
        if not backup.is_due(cfg, backup.load_status()):
            return None
        try:
            return backup.run_backup(cfg, app_version=app.version)
        except Exception as e:
            st = backup.load_status()
            from datetime import datetime as _dt
            today = _dt.now().date().isoformat()
            if st.get("notified_day") != today:
                from app.database import SessionLocal
                from app.services.notifications import notify_permission
                _db = SessionLocal()
                try:
                    notify_permission(_db, permission="manage_roles", kind="backup_failed",
                                      severity="error", title="Backup di Claqo non riuscito",
                                      body=str(e)[:300], link="/settings#data")
                finally:
                    _db.close()
                st["notified_day"] = today
                backup._save_status(st)
            raise

    async def _backup_loop():
        await _asyncio.sleep(5 * 60)
        while True:
            try:
                res = await _asyncio.to_thread(_backup_run)
                if res:
                    print(f"[backup] {res['file']} ({res['size'] // 1024} KB, {res['seconds']} s)")
            except Exception as e:
                print(f"[backup] non riuscito: {e}")
            await _asyncio.sleep(10 * 60)

    _backup_task = _asyncio.create_task(_backup_loop()) if settings.session_enforcement else None

    # α.172.415 — gli scaglioni raggiunti passano da soli ad amministrazione e commerciale
    def _steps_run():
        from app.database import SessionLocal
        from app.services import step_passages
        _db = SessionLocal()
        try:
            n = step_passages.run(_db)
            _db.commit()
            return n
        finally:
            _db.close()

    async def _steps_loop():
        await _asyncio.sleep(60)
        while True:
            try:
                n = await _asyncio.to_thread(_steps_run)
                if n:
                    print(f"[scaglioni] passati {n}")
            except Exception as e:
                print(f"[scaglioni] passaggio non riuscito: {e}")
            await _asyncio.sleep(10 * 60)

    _steps_task = _asyncio.create_task(_steps_loop()) if settings.session_enforcement else None

    yield

    if _retention_task:
        _retention_task.cancel()
    if _backup_task:
        _backup_task.cancel()
    if _steps_task:
        _steps_task.cancel()
    if _watch_task:
        _watch_task.cancel()
    if _mail_triage_task:
        _mail_triage_task.cancel()
    if _ai_catalog_task:
        _ai_catalog_task.cancel()

    if _security_task:
        _security_task.cancel()
    if _directory_task:
        _directory_task.cancel()
    if _digest_task:
        _digest_task.cancel()


# v3.5.0-alpha.172.322 (pentest) — documentazione API interna non pubblica in produzione
_DOCS_ON = settings.app_env != "production"
app = FastAPI(title="Claqo", version="3.5.0-alpha.172.415", lifespan=lifespan,
              docs_url="/docs" if _DOCS_ON else None, redoc_url="/redoc" if _DOCS_ON else None,
              openapi_url="/openapi.json" if _DOCS_ON else None)

# v3.5.0-alpha.172.294 — Compressione HTTP. Prima nessuna risposta era
# compressa: planning_page.js (480 KB) + vis-timeline (556 KB) viaggiavano in
# chiaro a ogni cold load, e /planning/api/bookings su una finestra mese+pad
# misura 1,17 MB di JSON (1.216 item). minimum_size=1024 lascia stare le
# risposte piccole (il costo CPU non si ripaga sotto il KB).
from fastapi.middleware.gzip import GZipMiddleware

app.add_middleware(GZipMiddleware, minimum_size=1024)

BASE_DIR = Path(__file__).parent
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")


# v3.5.0-alpha.172.195 — Content Lockdown: EgressLocked → 403 pulito.
# Evita il 500 nudo (plain-text Starlette) quando un vettore cloud è bloccato.
from app.services.egress_guard import EgressLocked as _EgressLocked


_EGRESS_VECTOR_LABEL = {
    "cloud_ai": "AI cloud",
    "web_search": "ricerca web",
    "enrichment": "arricchimento clienti/progetti",
}


@app.exception_handler(_EgressLocked)
async def _egress_locked_handler(request, exc: _EgressLocked):
    from fastapi.responses import JSONResponse
    # v3.5.0-alpha.172.199 — includi la MOTIVAZIONE del lockdown nel 403, così
    # il popup lato UI può spiegare il "perché". Best-effort: se la lettura del
    # tenant fallisce, restiamo sul messaggio generico.
    reason = None
    try:
        from app.database import SessionLocal
        from app.models.models import Tenant
        _db = SessionLocal()
        try:
            t = _db.query(Tenant).filter(Tenant.id == (exc.tenant_id or 1)).first()
            reason = (t.lockdown_reason if t else None) or None
        finally:
            _db.close()
    except Exception:
        pass
    vlabel = _EGRESS_VECTOR_LABEL.get(exc.vector, exc.vector)
    return JSONResponse(
        status_code=403,
        content={
            "error": "content_lockdown",
            "vector": exc.vector,
            "vector_label": vlabel,
            "reason": reason,
            "detail": f"{vlabel.capitalize()} disattivato dal Content Lockdown (TPN). "
                      f"Riattiva da Impostazioni → Sicurezza.",
        },
    )


# v3.5.0-alpha.172.144 — i browser richiedono /favicon.ico di default → era 404
# su ogni pagina (audit). Redirect all'icona app SVG (già in PUBLIC_PATHS).
@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    from fastapi.responses import RedirectResponse
    return RedirectResponse(url="/static/img/claqo-app-icon.svg", status_code=301)
# v3.5.0-alpha.51 — Mount /uploads per servire allegati copilot (immagini
# caricate vengono linkate via URL pubblico). Cleanup auto > 7 giorni
# (vedi copilot_attachments.cleanup_old_attachments).
_uploads_dir = Path("uploads")
_uploads_dir.mkdir(exist_ok=True)
(_uploads_dir / "copilot").mkdir(exist_ok=True)


class _UploadsFiles(StaticFiles):
    """α.172.408 — i giustificativi delle note spese si aprono solo dalla loro
    rotta, che controlla chi li chiede."""
    def lookup_path(self, path):
        import os
        if os.path.normpath(path).replace("\\", "/").lower().split("/")[0].rstrip(". ") == "expenses":
            return "", None
        return super().lookup_path(path)


app.mount("/uploads", _UploadsFiles(directory=_uploads_dir), name="uploads")
templates = Jinja2Templates(directory=BASE_DIR / "templates")
# α.172.130 — in dev abilita auto_reload: i template inline-JS modificati vengono
# riletti a ogni request senza restart server (OneDrive rompe il watcher uvicorn,
# quindi i .py reload sono inaffidabili; questo evita di servire template stale).
if settings.app_env == "development":
    templates.env.auto_reload = True
    templates.env.cache = {}

# Espone helpers RBAC ai template Jinja per condizionali UI
from app.services import rbac as _rbac
templates.env.globals["is_admin"] = _rbac.is_admin
templates.env.globals["is_manager"] = _rbac.is_manager
templates.env.globals["is_producer"] = _rbac.is_producer
templates.env.globals["is_staff"] = _rbac.is_staff
templates.env.globals["is_elevated"] = _rbac.is_elevated
templates.env.globals["can_view_finance"] = _rbac.can_view_finance
templates.env.globals["can_edit_cost_actuals"] = _rbac.can_edit_cost_actuals
templates.env.globals["can_edit_settings"] = _rbac.can_edit_settings
templates.env.globals["can_view_settings"] = _rbac.can_view_settings
templates.env.globals["can_edit_pricelist"] = _rbac.can_edit_pricelist
templates.env.globals["can_assign_resources"] = _rbac.can_assign_resources
templates.env.globals["can_create_booking"] = _rbac.can_create_booking
templates.env.globals["can_approve_unavailability"] = _rbac.can_approve_unavailability
templates.env.globals["can_manage_users"] = _rbac.can_manage_users
templates.env.globals["can_manage_roles"] = _rbac.can_manage_roles
templates.env.globals["can_edit_projects"] = lambda u: _rbac.has_permission(u, "edit_projects")
templates.env.globals["has_permission"] = _rbac.has_permission

# v3.5.0-alpha.172.39 (Sprint 4.F BLOCCO 5) — cache-buster automatico via
# app_version. Memo `feedback_cache_buster_static.md`: modificare static
# senza bumpare ?v= = fix non arriva al browser. Soluzione: tutti gli
# static `?v={{ app_version }}` invece di stringhe hardcoded per file.
# Bump app version una volta = invalida TUTTI gli static in un colpo.
templates.env.globals["app_version"] = app.version
templates.env.globals["app_env"] = settings.app_env  # v3.5.0-alpha.172.318 — es. credenziali demo solo in sviluppo
# v3.5.0-alpha.172.356 — branding del tenant nell'interfaccia (logo + "powered by Claqo")
from app.services.branding import ui_branding as _ui_branding
templates.env.globals["ui_branding"] = _ui_branding
# α.172.396 — menu e schede (app/services/navigation.py)
from app.services.navigation import nav_for as _nav_for
templates.env.globals["nav_for"] = _nav_for

# v3.5.0-alpha.172.40 (Sprint 5.A BLOCCO 6) — JCLBilledSlice immutability
# event listener model-level. Defense-in-depth: nessuna modifica ORM ai
# campi finanziari snapshot, indipendente dal punto di ingresso (router /
# script / batch / AI tool-use). Storno via NC TD04 resta consentito su
# voided_at/voided_by_invoice_id.
from app.services.billing_slice_immutability import register_immutability_listener
register_immutability_listener()


# Middleware: forza no-cache sulle risposte HTML.
# Risolve il caso in cui il browser serve il template vecchio dopo un deploy.
# Gli static (/static/*) restano cacheabili, hanno query string ?v=X.Y.Z per il bust.
@app.middleware("http")
async def no_cache_html(request: Request, call_next):
    response = await call_next(request)
    ct = response.headers.get("content-type", "")
    if ct.startswith("text/html"):
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    # v3.5.0-alpha.172.322 (pentest) — intestazioni di sicurezza: nessun sito
    # esterno può incorniciare Claqo (clickjacking), niente sniffing dei tipi,
    # referrer ridotto, HTTPS forzato in produzione. Chi le imposta già
    # (es. postazione firma con DENY) le mantiene.
    h = response.headers
    h.setdefault("X-Frame-Options", "SAMEORIGIN")
    h.setdefault("Content-Security-Policy", "frame-ancestors 'self'")
    h.setdefault("X-Content-Type-Options", "nosniff")
    h.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    if settings.app_env == "production":
        h.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return response


# ── Mobile redirect (v3.5.0-alpha.172.166) ────────────────────────────────
# Su smartphone, le pagine di navigazione HTML fuori da /m vengono dirottate
# alla PWA mobile /m. Escape: cookie `prefer_desktop=1` (link "versione desktop"
# nel drawer mobile → /prefer-desktop). Solo navigazioni GET HTML; API/static/
# auth/uploads/portal e le richieste fetch (Accept non-HTML) NON sono toccate,
# così il sito desktop resta pienamente usabile da chi sceglie "versione desktop".
import re as _re_mod
_MOBILE_UA = _re_mod.compile(r"(Mobi|iPhone|iPod|Windows Phone|BlackBerry|Opera Mini)", _re_mod.I)
_MOBILE_REDIR_EXEMPT = (
    "/m", "/static", "/auth", "/api", "/uploads", "/portal", "/health",
    "/favicon", "/docs", "/openapi", "/redoc", "/public",
    "/prefer-desktop", "/prefer-mobile", "/sw.js", "/manifest",
    "/expenses",  # α.172.413 — la foto dello scontrino si fa dal telefono
    "/mail", "/acquisitions",  # v.246 — isole desktop-responsive raggiungibili da telefono
    "/oauth", "/.well-known", "/mcp",  # α.172.334 — connettore Claude (consenso OAuth da telefono)
)


@app.middleware("http")
async def mobile_force_view(request: Request, call_next):
    if request.method == "GET":
        path = request.url.path
        if (not any(path == p or path.startswith(p + "/") or path == p for p in _MOBILE_REDIR_EXEMPT)
                and "/api/" not in path
                and request.cookies.get("prefer_desktop") != "1"):
            ua = request.headers.get("user-agent", "")
            accept = request.headers.get("accept", "")
            # solo navigazioni HTML reali da smartphone (non fetch/xhr/asset)
            if "text/html" in accept and _MOBILE_UA.search(ua):
                from fastapi.responses import RedirectResponse as _RR
                return _RR(url="/m", status_code=302)
    return await call_next(request)


@app.get("/prefer-desktop")
async def prefer_desktop(next: str = "/"):
    """Imposta la preferenza 'versione desktop' (1 anno) e torna alla pagina."""
    from fastapi.responses import RedirectResponse as _RR
    safe = next if next.startswith("/") and not next.startswith("//") else "/"
    resp = _RR(url=safe, status_code=302)
    resp.set_cookie("prefer_desktop", "1", max_age=31536000, samesite="lax", path="/")
    return resp


@app.get("/prefer-mobile")
async def prefer_mobile():
    """Rimuove la preferenza desktop → torna alla PWA mobile."""
    from fastapi.responses import RedirectResponse as _RR
    resp = _RR(url="/m", status_code=302)
    resp.delete_cookie("prefer_desktop", path="/")
    return resp


# ── Auth guard (v3.4.27.1) ─────────────────────────────────────
# Redirect a /auth/login se cookie access_token mancante/invalido per
# pagine HTML. API (path /api/* o accept JSON) ricevono 401 JSON.
# v3.5.0-alpha.51.1: /uploads/ NON più public — il mount StaticFiles era
# auth-bypass su DAM e capitolati copilot. Il browser di un utente loggato
# manda automaticamente il cookie access_token, quindi gli URL /uploads/*
# inline nei template continuano a funzionare. Senza login → redirect /auth.
# v3.5.0-alpha.172.210 (F1): /agent-api/ ha auth propria (header X-Agent-Token →
# AgentNode sha256, 401 se invalido). Bypassa il middleware admin: l'agent
# facility non è un utente, non ha cookie JWT. Vedi app/routers/agent_api.py.
# α.172.413: la documentazione interna (/docs, /redoc, /openapi.json) chiede il login come il resto.
PUBLIC_PATHS = ("/auth/", "/static/", "/health", "/favicon.ico", "/public/", "/agent-api/",
                # α.172.334 — connettore MCP: auth propria (Bearer mcp_…, OAuth)
                "/mcp", "/oauth/", "/.well-known/oauth-")
# v3.5.0-alpha.97: portale cliente — auth proprio (cookie portal_token).
# Path UI portale bypassano il middleware admin. Endpoint /portal/api/access*
# restano protetti dal middleware admin (servono a creare/revocare accessi).
# v3.5.0-alpha.172.318 — percorsi /auth/ consentiti a una sessione che deve
# ancora passare la 2FA obbligatoria del ruolo (tutto il resto: 403/redirect).
_MFA_PENDING_ALLOWED = ("/auth/login", "/auth/logout", "/auth/mfa-required", "/auth/mfa-challenge",
                        "/auth/mfa-verify", "/auth/api/mfa/", "/auth/api/session/")
PORTAL_PUBLIC_PATHS = ("/portal/login", "/portal/logout", "/portal/", "/portal/project/", "/portal/api/me")


def _resolve_user_from_token(token: str, method: str = "GET", path: str = "/"):
    """Apre una sessione DB minima e ritorna (utente, sessione_info, motivo).
    utente None se token invalido, utente disabilitato o sessione non valida.

    v3.5.0-alpha.172.318 — sessioni lato server (porting Frame MAM, fase 6):
    con settings.session_enforcement il token deve portare `sid` di una
    sessione aperta (non revocata, non scaduta, non inattiva). sessione_info =
    {"sid", "mfa_verified"}; motivo = perché la sessione non vale (idle, ...).
    """
    if not token:
        return None, None, None
    from app.services.auth import decode_token
    payload = decode_token(token)
    if not payload or payload.get("mfa_pending"):
        return None, None, None
    email = payload.get("sub")
    if not email:
        return None, None, None
    from app.database import SessionLocal
    from app.models import User
    from sqlalchemy.orm import joinedload
    db = SessionLocal()
    try:
        q = db.query(User).options(joinedload(User.role_obj)).filter(
            User.email == email, User.is_active == True  # noqa: E712
        )
        if payload.get("tid") is not None:
            q = q.filter(User.tenant_id == int(payload["tid"]))
        u = q.first()
        if not u:
            return None, None, None
        # Forza il caricamento dei permessi prima del detach
        _ = u.role_obj.permissions if u.role_obj else None
        _ = u.role_obj.mfa_required if u.role_obj else None
        info = None
        if settings.session_enforcement:
            from app.services.security import check_session
            s, why = check_session(db, u, payload.get("sid"), method=method, path=path)
            if s is None:
                return None, None, why
            info = {"sid": s.sid, "mfa_verified": bool(s.mfa_verified)}
            # check_session può fare commit: con expire_on_commit l'utente
            # tornerebbe "scaduto" e, staccato dalla sessione, inutilizzabile
            db.refresh(u)
            if u.role_obj:
                _ = u.role_obj.permissions, u.role_obj.mfa_required
        return u, info, None
    finally:
        db.close()


def _api_key_tenant(plain: str):
    """Tenant della chiave API (attiva), None se sconosciuta."""
    from app.database import SessionLocal
    from app.models import ApiKey
    from app.services.api_keys import hash_api_key
    db = SessionLocal()
    try:
        key = db.query(ApiKey).filter(ApiKey.key_hash == hash_api_key(plain)).first()
        return key.tenant_id if key and key.is_active else None
    finally:
        db.close()


def _resolve_user_from_api_key(plain: str, ip):
    """Integrazione PAWS fase A. Ritorna (user, api_key_id, motivo_rifiuto).
    user è l'utente collegato alla chiave, con permessi pre-caricati come in
    _resolve_user_from_token. IP = peer diretto (request.client), NON
    X-Forwarded-For: header falsificabile, annullerebbe l'allowlist."""
    from app.database import SessionLocal
    from app.models import ApiKey, User
    from app.services.api_keys import hash_api_key, key_rejection_reason
    from sqlalchemy.orm import joinedload
    db = SessionLocal()
    try:
        key = db.query(ApiKey).filter(ApiKey.key_hash == hash_api_key(plain)).first()
        user = None
        if key is not None:
            user = db.query(User).options(joinedload(User.role_obj)).filter(
                User.id == key.user_id).first()
        reason = key_rejection_reason(key, user, ip)
        if reason:
            return None, (key.id if key else None), reason
        _ = user.role_obj.permissions if user.role_obj else None
        return user, key.id, None
    finally:
        db.close()


def _log_api_key_request(api_key_id: int, tenant_id, method: str, path: str,
                         status_code: int, duration_ms: int, ip):
    """Log chiamata + last_used sulla chiave. Mai bloccante per la risposta."""
    from app.database import SessionLocal
    from app.models import ApiKey, ApiRequestLog
    from app.services.clock import now_utc
    db = SessionLocal()
    try:
        db.add(ApiRequestLog(
            tenant_id=tenant_id or 1, api_key_id=api_key_id, method=method,
            path=path[:500], status_code=status_code, duration_ms=duration_ms, ip=ip,
        ))
        key = db.get(ApiKey, api_key_id)
        if key is not None:
            key.last_used_at = now_utc()
            key.last_used_ip = ip
        db.commit()
    except Exception as e:
        db.rollback()
        print(f"[api-key] log chiamata fallito: {e}")
    finally:
        db.close()


def _resolve_tenant_from_request(request: Request) -> int:
    """v3.5.0-alpha.101 R-MT1 — Resolution chain tenant_id per request.
    Ordine: subdomain → header X-Tenant-Slug → query ?tenant=X → JWT.tid →
    fallback DEFAULT_TENANT_ID=1.

    Subdomain: `acme.claqo.it` → slug "acme". `localhost`/`127.0.0.1` →
    fallback (dev mode senza wildcard DNS). Per dev usa `acme.lvh.me`
    (lvh.me risolve a 127.0.0.1).
    """
    from app.models import Tenant
    from app.database import SessionLocal
    # 1. Header dev/test
    slug = request.headers.get("X-Tenant-Slug")
    # 2. Query param
    if not slug:
        slug = request.query_params.get("tenant")
    # 3. Subdomain
    if not slug:
        host = (request.headers.get("host") or "").split(":")[0].lower()
        parts = host.split(".")
        # acme.claqo.it → ["acme","claqo","it"], slug=parts[0]
        # acme.lvh.me → ["acme","lvh","me"], slug=parts[0]
        # localhost / 127.0.0.1 / claqo.it (apex) → no slug
        SKIP_HOSTS = {"localhost", "127.0.0.1", "0.0.0.0"}
        if (
            host not in SKIP_HOSTS
            and len(parts) >= 3
            and parts[0] not in {"www", "claqo"}
        ):
            slug = parts[0]
    if slug:
        db = SessionLocal()
        try:
            t = db.query(Tenant).filter(
                Tenant.slug == slug,
                Tenant.is_active == True,  # noqa: E712
            ).first()
            if t:
                return t.id
        finally:
            db.close()
    # 4a. Chiave API (integrazione PAWS fase A): il tenant è quello della chiave.
    from app.services.api_keys import bearer_api_key
    plain_key = bearer_api_key(request.headers.get("authorization"))
    if plain_key:
        key_tid = _api_key_tenant(plain_key)
        if key_tid is not None:
            return key_tid
    # 4b. JWT tenant (decodifica veloce, no DB)
    try:
        from app.services.auth import decode_token
        token = request.cookies.get("access_token")
        if token:
            payload = decode_token(token)
            if payload and "tid" in payload:
                return int(payload["tid"])
    except Exception:
        pass
    # 5. Default
    from app.context import DEFAULT_TENANT_ID
    return DEFAULT_TENANT_ID


@app.middleware("http")
async def auth_guard(request: Request, call_next):
    path = request.url.path
    request.state.current_user = None
    request.state.api_key_id = None

    # Integrazione PAWS fase A: `Authorization: Bearer clq_...` ha precedenza
    # sul cookie. Chiave presente ma non valida → 401 JSON, mai fallback al
    # cookie (un client esterno deve sapere che la sua chiave non funziona).
    from app.services.api_keys import bearer_api_key
    plain_key = bearer_api_key(request.headers.get("authorization"))
    if plain_key:
        return await _api_key_guard(request, call_next, path, plain_key)

    user, sess_info, sess_reason = _resolve_user_from_token(
        request.cookies.get("access_token"), request.method, path)
    request.state.session_sid = sess_info["sid"] if sess_info else None
    # v3.5.0-alpha.101 R-MT1 — Cross-tenant gate: se l'utente JWT.tid ≠
    # tenant resolved da host, sta provando ad accedere a tenant diverso
    # → invalida l'auth (user resta None). Forzato re-login sul tenant
    # corretto. Solo se entrambi i valori sono valorizzati.
    if user is not None:
        request_tid = getattr(request.state, "tenant_id", None)
        if request_tid is not None and getattr(user, "tenant_id", None) not in (None, request_tid):
            user = None
    request.state.current_user = user

    # v3.5.0-alpha.172.318 — 2FA obbligatoria per il ruolo e sessione non
    # ancora verificata: anche sotto /auth/ (pubblico) passano solo login,
    # uscita, configurazione/verifica 2FA e stato sessione. Prima del
    # controllo PUBLIC_PATHS, altrimenti /auth/api/* privilegiati resterebbero aperti.
    if user is not None and sess_info is not None and not sess_info["mfa_verified"] \
            and path.startswith("/auth/") and not path.startswith(_MFA_PENDING_ALLOWED):
        from app.services.security import role_requires_mfa
        if role_requires_mfa(user):
            return _mfa_required(request, path)

    if any(path == p.rstrip("/") or path.startswith(p) for p in PUBLIC_PATHS):
        return await call_next(request)
    # v3.5.0-alpha.97: portale cliente (UI + /api/me) bypassano l'auth admin.
    # Gli endpoint /portal/api/access* restano sotto auth normale (admin).
    if any(path == p.rstrip("/") or path.startswith(p) for p in PORTAL_PUBLIC_PATHS):
        # Esattamente /portal/ è dashboard cliente. /portal/api/access/...
        # NON deve essere bypassato (admin only).
        if not path.startswith("/portal/api/access"):
            return await call_next(request)

    if not user:
        return _unauthorized(request, path, sess_reason)

    # v3.5.0-alpha.172.318 — ruolo con 2FA obbligatoria: finché la sessione
    # non ha passato la verifica si vedono solo /auth/* (configurazione 2FA).
    if sess_info is not None and not sess_info["mfa_verified"]:
        from app.services.security import role_requires_mfa
        if role_requires_mfa(user):
            return _mfa_required(request, path)

    # ── RBAC: blacklist path/prefix per ruolo ────────────────────
    forbidden = _is_forbidden_for_role(path, user, request.method)
    if forbidden:
        return _forbidden(request, path)

    return await call_next(request)


# Path mai raggiungibili con chiave API: una chiave non può creare/ruotare
# altre chiavi (niente escalation né persistenza se viene compromessa).
_API_KEY_BLOCKED_PREFIXES = ("/admin/api/api-keys", "/admin/api/integration")


async def _api_key_guard(request: Request, call_next, path: str, plain_key: str):
    import time
    from fastapi.responses import JSONResponse
    from app.services.api_keys import is_api_path
    ip = request.client.host if request.client else None
    user, key_id, reason = _resolve_user_from_api_key(plain_key, ip)
    if user is None:
        if key_id is not None:
            _log_api_key_request(key_id, getattr(request.state, "tenant_id", None),
                                 request.method, path, 401, 0, ip)
        print(f"[api-key] rifiutata ({reason}) da {ip} su {path}")
        return JSONResponse({"detail": "Chiave API non valida"}, status_code=401)
    request_tid = getattr(request.state, "tenant_id", None)
    if request_tid is not None and getattr(user, "tenant_id", None) not in (None, request_tid):
        return JSONResponse({"detail": "Chiave API non valida per questo tenant"}, status_code=401)
    request.state.current_user = user
    request.state.api_key_id = key_id

    started = time.monotonic()
    if (not is_api_path(path)
            or any(path == p or path.startswith(p + "/") for p in _API_KEY_BLOCKED_PREFIXES)
            or _is_forbidden_for_role(path, user, request.method)):
        response = JSONResponse({"detail": "Accesso non autorizzato con chiave API"}, status_code=403)
    else:
        from app.context import reset_api_user_id, set_api_user_id
        ctx_token = set_api_user_id(user.id)
        try:
            response = await call_next(request)
        finally:
            reset_api_user_id(ctx_token)
    _log_api_key_request(key_id, request_tid, request.method, path, response.status_code,
                         int((time.monotonic() - started) * 1000), ip)
    return response


# v3.5.0-alpha.101 R-MT1 — tenant_resolver dichiarato DOPO auth_guard.
# Starlette stack LIFO: ultima registrazione = outermost = primo eseguito
# all'ingresso request. Quindi tenant_resolver setta tenant_id PRIMA che
# auth_guard provi a leggerlo da request.state.tenant_id.
@app.middleware("http")
async def tenant_resolver(request: Request, call_next):
    from app.context import set_tenant_id, reset_tenant_id
    tid = _resolve_tenant_from_request(request)
    request.state.tenant_id = tid
    token = set_tenant_id(tid)
    try:
        response = await call_next(request)
    finally:
        reset_tenant_id(token)
    return response


# Path/prefix vietati a staff/viewer (non vedono finanza, listino, quote, settings, reparti).
# I router HR e planning gestiscono internamente lo scoping fine (vedi rbac.scope_resource_id).
_FINANCE_BLOCKED_PREFIXES = ("/quotes", "/cost-report", "/finance", "/pricelist", "/clients",
                             "/suppliers")  # α.172.322 pentest
_NON_ELEVATED_BLOCKED_PREFIXES = ("/resources",)  # anagrafica risorse globale
_ADMIN_ONLY_PREFIXES = ("/departments", "/settings/api/working-hours", "/settings/api/ai")
# Solo i sottopath /contacts sono accessibili a chi ha view_clients (senza view_finance).
# Tutti gli altri /clients/api/* (create/update/delete/enrich) restano dietro la finance gate.
_CONTACTS_PATH_RE = _re_mod.compile(r"^/clients/api/\d+/contacts$")


def _is_forbidden_for_role(path: str, user, method: str = "GET") -> bool:
    from app.services.rbac import is_admin, is_elevated, can_view_finance, has_permission
    # Staff/viewer: niente finanza/quote/listino/clienti
    if not can_view_finance(user):
        for pref in _FINANCE_BLOCKED_PREFIXES:
            if path == pref or path.startswith(pref + "/"):
                # Solo /clients/api/* è accessibile con view_clients granulare
                # (es. endpoint contatti). Le pagine HTML /clients e /clients/{id}
                # restano dietro view_finance.
                if pref == "/clients" and _CONTACTS_PATH_RE.match(path) and has_permission(user, "view_clients"):
                    continue
                # α.172.378 — chi ha view_clients (es. viewer) legge elenco e
                # schede clienti; le scritture restano dietro edit_clients.
                if pref == "/clients" and method in ("GET", "HEAD") and has_permission(user, "view_clients"):
                    continue
                return True
    # Staff/viewer: niente anagrafica risorse globale
    if not is_elevated(user):
        for pref in _NON_ELEVATED_BLOCKED_PREFIXES:
            if path == pref or path.startswith(pref + "/"):
                return True
    # Solo admin tocca le impostazioni globali (orari, AI, reparti)
    if not is_admin(user):
        for pref in _ADMIN_ONLY_PREFIXES:
            if path == pref or path.startswith(pref + "/"):
                return True
    return False


def _forbidden(request: Request, path: str):
    accept = request.headers.get("accept", "")
    # /v1 = contratto tra sistemi: sempre JSON (mai redirect al login)
    is_api = path.startswith("/api/") or "/api/" in path or path == "/v1" or path.startswith("/v1/") or "application/json" in accept
    if is_api:
        from fastapi.responses import JSONResponse
        return JSONResponse({"detail": "Accesso non autorizzato per questo ruolo"}, status_code=403)
    from fastapi.responses import HTMLResponse
    # NB: body globale (main.css) ha `display:flex; min-height:100vh;` per il
    # layout sidebar+content. Sulla pagina 403 stand-alone forziamo `display:block`
    # e centriamo il contenuto con `margin:0 auto + max-width`. Senza l'override
    # il flex-row del body tiene il contenitore inerte a sinistra.
    html = """<!DOCTYPE html><html lang="it"><head><meta charset="utf-8">
<title>403 — Accesso negato</title><link rel="stylesheet" href="/static/css/main.css"></head>
<body style="display:block;">
<div style="min-height:100vh;display:flex;align-items:center;justify-content:center;flex-direction:column;gap:16px;padding:24px;text-align:center;width:100%;box-sizing:border-box;">
<div style="font-size:64px;">🔒</div>
<h1 style="margin:0;font-size:24px;">Accesso negato</h1>
<p style="color:var(--text2);max-width:480px;">Il tuo ruolo non ha i permessi per accedere a questa sezione.</p>
<a href="/dashboard" class="btn btn-primary">Torna alla Dashboard</a>
</div></body></html>"""
    return HTMLResponse(html, status_code=403)


def _unauthorized(request: Request, path: str, reason: "str | None" = None):
    accept = request.headers.get("accept", "")
    # /v1 = contratto tra sistemi: sempre JSON (mai redirect al login)
    is_api = path.startswith("/api/") or "/api/" in path or path == "/v1" or path.startswith("/v1/") or "application/json" in accept
    if is_api:
        from fastapi.responses import JSONResponse
        body = {"detail": "Non autenticato"}
        if reason in ("idle", "expired", "admin", "disabled", "password"):
            body["session_end"] = reason
        return JSONResponse(body, status_code=401)
    from urllib.parse import quote
    next_url = path
    if request.url.query:
        next_url += f"?{request.url.query}"
    extra = f"&reason={reason}" if reason in ("idle", "expired", "admin", "disabled", "password") else ""
    return RedirectResponse(url=f"/auth/login?next={quote(next_url, safe='/')}{extra}", status_code=303)


def _mfa_required(request: Request, path: str):
    """v3.5.0-alpha.172.318 — 2FA obbligatoria per il ruolo, sessione non verificata."""
    accept = request.headers.get("accept", "")
    if path.startswith("/api/") or "/api/" in path or "application/json" in accept:
        from fastapi.responses import JSONResponse
        return JSONResponse({"detail": "Verifica in due passaggi richiesta", "mfa_required": True},
                            status_code=403)
    from urllib.parse import quote
    next_url = path + (f"?{request.url.query}" if request.url.query else "")
    return RedirectResponse(url=f"/auth/mfa-required?next={quote(next_url, safe='/')}", status_code=303)

app.include_router(auth.router)
app.include_router(clients.router)
app.include_router(projects.router)
app.include_router(resources.router)
app.include_router(planning.router)
app.include_router(planning_diag.router)
app.include_router(planning_unavailabilities.router)
app.include_router(delivery_templates.router)
app.include_router(finance.router)
app.include_router(post_monitor.router)
app.include_router(post_monitor.public_router)
# v3.5.0-alpha.172.334 — connettore MCP per Claude (server /mcp, OAuth, token)
from app.routers import mcp as _mcp_router  # noqa: E402
app.include_router(_mcp_router.router)
app.include_router(_mcp_router.settings_router)
app.include_router(dam.router)
app.include_router(agent_api.router)  # v3.5.0-alpha.172.210 (F1) — API facility-side per Claqo Agent
app.include_router(storage_admin.router)  # v3.5.0-alpha.172.211 (F1) — Admin storage: volumi/agent/job/proposte
# Integrazione PAWS fase C — contratto /v1 (sotto-app: OpenAPI separato, /v1/docs)
from app.routers.v1_sync import v1_app  # noqa: E402
app.mount("/v1", v1_app)
# Integrazione PAWS fase E — blocco dei record gestiti da PAWS (listener before_flush)
from app.services.sync_lock import ManagedExternallyError as _ManagedExternally  # noqa: E402


@app.exception_handler(_ManagedExternally)
async def _managed_externally_handler(request, exc: _ManagedExternally):
    from fastapi.responses import JSONResponse
    return JSONResponse({"detail": exc.detail, "managed_by": "paws",
                         "entity": exc.entity, "id": exc.local_id}, status_code=409)
app.include_router(pricelist.router)
app.include_router(quotes.router)
app.include_router(cr.router)
app.include_router(ai.router)
app.include_router(departments.router)
app.include_router(settings_router.router)
from app.routers import processes as processes_router  # noqa: E402  α.172.382
app.include_router(processes_router.router)
app.include_router(hr.router)
app.include_router(holidays_router.router)  # v3.5.0-alpha.172.29 — Festività custom + leave balance
app.include_router(tech_sheet_options.router)  # v3.5.0-alpha.172.34 — Dropdown options scheda tecnica
app.include_router(jobs.router)
# v3.5.0-alpha.172.98 (Bundle L Stack 2) — QC event-sourced workflow router
app.include_router(qc.router)
app.include_router(delivery_items.router)
app.include_router(kdm_router.router)  # v3.5.0-alpha.172.226 — KDM/DKDM request tracking
app.include_router(kdm_public.router)  # Task 18 — Form pubblico no-auth (token capability)
app.include_router(admin.router)
app.include_router(notifications_router.router)
# v3.5.0-alpha.172.317 — pagina Notifiche, preferenze, "Segui" (porting Frame MAM, fase 5)
from app.routers import notification_prefs as notification_prefs_router
app.include_router(notification_prefs_router.router)
# v3.5.0-alpha.172.318 — Amministrazione → Sicurezza (porting Frame MAM, fase 6)
from app.routers import security_admin as security_admin_router
app.include_router(security_admin_router.router)
app.include_router(tech_sheets.router)
app.include_router(team.router)
app.include_router(admin_data.router)
from app.routers import physical_assets as physical_assets_router
app.include_router(physical_assets_router.router)
# v3.5.0-alpha.172.313 — archivio supporti (porting Frame MAM, fase 1)
from app.routers import physical_archive as physical_archive_router
app.include_router(physical_archive_router.router)
# v3.5.0-alpha.172.314 — bolle firmate (porting Frame MAM, fase 2)
from app.routers import delivery_notes as delivery_notes_router
app.include_router(delivery_notes_router.router)
# v3.5.0-alpha.172.315 — registro copie YoYotta/MHL (porting Frame MAM, fase 3)
from app.routers import physical_copies as physical_copies_router
app.include_router(physical_copies_router.router)
# v3.5.0-alpha.172.316 — scanner QR in-app + QR location (porting Frame MAM, fase 4)
from app.routers import physical_scan as physical_scan_router
app.include_router(physical_scan_router.router)
# v3.5.0-alpha.172.319 — postazione firma su tablet (porting Frame MAM, fase 8)
from app.routers import sign_station as sign_station_router
app.include_router(sign_station_router.router)
app.include_router(sign_station_router.public_router)
# v3.5.0-alpha.172.356 — logo aziendale senza login (login, portale, tablet)
from app.routers import branding_public as branding_public_router
app.include_router(branding_public_router.router)
app.include_router(help_router.router)
app.include_router(suppliers_router.router)
app.include_router(overhead.router)  # v3.5.0-alpha.87 — Pozzo costi / Spese aziendali
from app.routers import expenses as expenses_router, project_rates as project_rates_router, write_offs as write_offs_router  # α.172.408
app.include_router(write_offs_router.router)
from app.routers import cost_report_flow as cost_report_flow_router  # α.172.410
app.include_router(cost_report_flow_router.router)
from app.routers import billing_steps as billing_steps_router  # α.172.411
app.include_router(billing_steps_router.router)
from app.routers import extras_quotes as extras_quotes_router  # α.172.415
app.include_router(extras_quotes_router.router)
app.include_router(expenses_router.router)
app.include_router(project_rates_router.router)
app.include_router(anomalies.router)  # v3.5.0-alpha.89 — Workflow anomalie (sprint S4)
from app.routers import oauth as oauth_router  # v3.5.0-alpha.152 — OAuth Gmail/Outlook
app.include_router(oauth_router.router)
from app.routers import auth_google as auth_google_router  # v3.5.0-alpha.172.320 — accesso con Google
app.include_router(auth_google_router.router)
app.include_router(portal.router)  # v3.5.0-alpha.97 — Portale cliente (#10 fase A)
app.include_router(platform.router)  # v3.5.0-alpha.104 — Super-admin platform
app.include_router(billing.router)
# v3.5.0-alpha.172.3 Restructure Sprint 3 — Ingest deliverable (MHL Yoyotta + CSV LTO)
from app.routers import ingest_deliverables as ingest_deliverables_router
app.include_router(ingest_deliverables_router.router)
# Bundle L Stack 1 Task 14 — Delivery variants CRUD minimal
from app.routers.delivery_variants import router as delivery_variants_router
app.include_router(delivery_variants_router)
app.include_router(mobile_router.router)  # v3.5.0-alpha.172.158 — PWA companion staff /m
app.include_router(acquisitions.router)  # feat/acquisizioni-fase1 — Pipeline commerciale
app.include_router(contacts.router)  # feat/acquisizioni-fase1 Task 10 — Contatti cliente
app.include_router(calendar_router.router)  # feat/calendar-phaseB Task 3 — CRUD eventi + marcatori
app.include_router(documents_router.router)  # Fase D — documenti Drive collegati
app.include_router(mail_router.router)  # Client email Sotto-fase 1 — /mail
app.include_router(email_links_router.router)  # Client email F2 — email agganciate
from app.routers import media as media_router  # feat/media-library Fase A — browser unificato asset
app.include_router(media_router.router)
from app.routers import quick_search as quick_search_router
app.include_router(quick_search_router.router)  # α.172.396 — ricerca rapida Ctrl+K


@app.get("/", response_class=HTMLResponse)
async def root(): return RedirectResponse(url="/dashboard")


@app.get("/dashboard", response_class=HTMLResponse)
async def dashboard(request: Request):
    from app.services.ai_provider import get_provider
    return templates.TemplateResponse(
        "pages/dashboard.html",
        {"request": request, "ai_enabled": get_provider() is not None},
    )


@app.get("/health")
async def health():
    from app.services.ai_provider import get_provider
    p = get_provider()
    return {"status": "ok", "app": settings.app_name, "version": app.version,
            "ai": {"configured": p is not None, "provider": p.name if p else None}}
