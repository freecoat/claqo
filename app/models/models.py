"""
Claqo v3 — modelli ORM
Gerarchia: Cliente → Progetto → Quotazioni → Job
Fase 1-bis: aggiunti Tenant, Department, DeliveryTemplate, PriceItem.keywords
"""
from __future__ import annotations
from app.services.clock import now_utc
import enum
import json
from datetime import datetime, date, time
from decimal import Decimal
from typing import Optional, List, Any
from sqlalchemy import (
    String, Integer, Float, Boolean, Text, Date, DateTime, Time, JSON,
    ForeignKey, Enum as SAEnum, UniqueConstraint, Index,
    Table, Column, Numeric
)
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates
from app.database import Base
import uuid as _uuid_mod


# ── Sync identity (integrazione PAWS, fase B — docs/INTEGRAZIONE_PAWS.md) ──
# ID globale stabile tra sistemi + timestamp di ultima modifica per le entità
# del perimetro di sincronizzazione. Nullable: le righe inserite via SQL grezzo
# vengono riempite dal backfill idempotente al boot (sync_identity_migration).

def _new_uuid() -> str:
    return str(_uuid_mod.uuid4())


class SyncIdentityMixin:
    uuid: Mapped[Optional[str]] = mapped_column(
        String(36), unique=True, index=True, nullable=True, default=_new_uuid)


class UpdatedAtMixin:
    updated_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime, nullable=True, default=now_utc, onupdate=now_utc)


# ── ENUMS ────────────────────────────────────────────────────

class UserRole(str, enum.Enum):
    admin = "admin"
    manager = "manager"
    producer = "producer"   # producer/PM: full progetto, no impostazioni globali
    staff = "staff"         # tecnico/risorsa: vede solo info tecniche + propria pianificazione/timbrature
    viewer = "viewer"       # sola lettura

class ResourceType(str, enum.Enum):
    person_internal = "person_internal"  # dipendente della casa di post
    person_freelance = "person_freelance"  # freelance esterno
    studio = "studio"                    # sala/suite fisica
    equipment = "equipment"              # attrezzatura (monitor, deck, ecc.)
    software = "software"                # licenza software/postazione
    vehicle = "vehicle"
    # deprecato ma manteniamo retrocompatibilità:
    person = "person"

class BookingStatus(str, enum.Enum):
    tentative = "tentative"; confirmed = "confirmed"
    cancelled = "cancelled"; completed = "completed"

class BookingPriority(str, enum.Enum):
    """Priorità booking (v3.4.32). Visualizzata via colore bordo card.
    `low` = informativa, `normal` = default, `high` = urgente."""
    low = "low"
    normal = "normal"
    high = "high"

class BookingExecutionStatus(str, enum.Enum):
    """[DEPRECATED v3.5.0-alpha.66.5] Stato di esecuzione del booking.
    Manteniamo per back-compat (slice-lock, billing, recompute leggono questo
    e BookingStatus). La fonte canonica è ora `Booking.state` (BookingState).
    Sincronizzato automaticamente quando state cambia."""
    planned = "planned"
    in_progress = "in_progress"
    done = "done"
    not_done = "not_done"


class BookingState(str, enum.Enum):
    """Ciclo di vita unificato del booking (v3.5.0-alpha.66.5).

    5 stati esclusivi nel selettore UI + cancelled per soft-delete (azione
    separata via "Elimina"). Sostituisce concettualmente `BookingStatus` e
    `BookingExecutionStatus` che restano nel DB come campi DERIVATI per
    back-compat con slice-lock/billing/recompute.

    Sequenza tipica (transizioni libere): tentative → confirmed → in_progress
    → done | not_done. Cancelled è soft-delete, non appare nel selettore."""
    tentative = "tentative"
    confirmed = "confirmed"
    in_progress = "in_progress"
    done = "done"
    not_done = "not_done"
    cancelled = "cancelled"


# v3.5.0-alpha.66.5 — Mapper canonico state → (status, execution_status).
# Quando si cambia BookingState, status+execution_status devono essere
# sincronizzati a questo. Importato dal sync helper.
BOOKING_STATE_TO_LEGACY: dict = {
    "tentative":   ("tentative",  "planned"),
    "confirmed":   ("confirmed",  "planned"),
    "in_progress": ("confirmed",  "in_progress"),
    "done":        ("confirmed",  "done"),
    "not_done":    ("confirmed",  "not_done"),
    "cancelled":   ("cancelled",  "planned"),
}


def compute_state_from_legacy(status_value: str, execution_value: str) -> "BookingState":
    """Migrazione 1-shot: deriva BookingState dai 2 campi legacy.
    1. cancelled → cancelled (soft-delete)
    2. tentative + qualsiasi execution → tentative (status precede)
    3. confirmed + execution → in_progress/done/not_done o confirmed (planned)"""
    if status_value == "cancelled":
        return BookingState.cancelled
    if status_value == "tentative":
        return BookingState.tentative
    if execution_value == "in_progress":
        return BookingState.in_progress
    if execution_value == "done":
        return BookingState.done
    if execution_value == "not_done":
        return BookingState.not_done
    return BookingState.confirmed

class BookingOvertimeStatus(str, enum.Enum):
    """Workflow approvazione straordinari (v3.4.32).
    Booking che cade (anche solo parzialmente) oltre la fascia regolare della
    WorkingHoursPolicy della risorsa entra in `pending` e attende approvazione
    da chi ha permesso `approve_overtime`. Su rifiuto: split intra-day + nuovo
    booking giorno successivo per le ore eccedenti."""
    none = "none"
    pending = "pending"
    approved = "approved"
    rejected = "rejected"

class BookingKind(str, enum.Enum):
    # Pianificazione di una lavorazione su un job (default — comportamento storico).
    # job_id richiesto, job_cost_line_id opzionale (preferito quando si pianifica
    # una lavorazione specifica della quote).
    project = "project"
    # Booking interni: senza job, generano costo (ore risorsa) ma non profitto.
    # Vanno in cost report interno come spese, NON nel cost report cliente.
    internal_maintenance = "internal_maintenance"  # manutenzione attrezzature/sale
    internal_research = "internal_research"        # R&D, demo, prove
    internal_training = "internal_training"        # formazione personale

class PunchKind(str, enum.Enum):
    # Tipologie di timbratura/presenza per la sezione HR.
    # `shift` con job_id valorizzato = ore lavorate su progetto.
    # `shift` senza job_id = presenza generica al lavoro.
    shift = "shift"
    idle = "idle"          # presente, non allocato a progetto
    leave = "leave"        # ferie/permesso retribuito
    sick = "sick"          # malattia
    break_ = "break"       # pausa (non retribuita)
    overtime = "overtime"  # straordinario

class PriceLevel(str, enum.Enum):
    list_price = "list"; average = "average"; low = "low"; custom = "custom"

class QuoteStatus(str, enum.Enum):
    draft = "draft"; sent = "sent"; approved = "approved"
    rejected = "rejected"; expired = "expired"
    # v3.4.39 — quote sostituita da una versione successiva approvata
    # (distinta da rejected: non rifiutata dal cliente, è stata superata)
    superseded = "superseded"


class PhantomStatus(str, enum.Enum):
    """v3.5.0-alpha.171 (Sprint 2) — Stato workflow Phantom Quote
    (rinominata UI "Quotazione a Consuntivo").

    Applicabile solo se Quote.is_phantom=True. Valori:
    - standby: phantom attiva, in attesa di decisione commerciale/account
      manager. Le nuove lavorazioni da booking si auto-legano qui.
    - promoted: phantom è stata promossa a quote effettiva
      (is_phantom passa a False). Storico per audit.
    - merged_into: phantom è stata accorpata in un'altra quote: viene
      creata una NUOVA VERSIONE della quote target con le voci phantom
      mergiate. La phantom resta nel DB come storico ma è "esaurita"
      (merged_into_quote_id FK al target).
    """
    standby = "standby"
    promoted = "promoted"
    merged_into = "merged_into"

class ProjectStatus(str, enum.Enum):
    prospect = "prospect"; quoting = "quoting"; active = "active"
    completed = "completed"; archived = "archived"

class AcquisitionStage(str, enum.Enum):
    lead = "lead"; qualified = "qualified"; quoting = "quoting"
    negotiation = "negotiation"; won = "won"; lost = "lost"

class ActivityType(str, enum.Enum):
    email = "email"; call = "call"; meeting = "meeting"
    note = "note"; task = "task"

class ActivityDirection(str, enum.Enum):
    inbound = "inbound"; outbound = "outbound"

class CalendarEventStatus(str, enum.Enum):
    confirmed = "confirmed"
    tentative = "tentative"
    cancelled = "cancelled"

class JobStatus(str, enum.Enum):
    draft = "draft"; quoting = "quoting"; approved = "approved"
    active = "active"; on_hold = "on_hold"; completed = "completed"
    invoiced = "invoiced"; cancelled = "cancelled"

class AssetType(str, enum.Enum):
    video = "video"; audio = "audio"; image = "image"
    document = "document"; other = "other"


# v3.5.0-alpha.66.9 — Asset fisici (LTO/HDD/CRU/Blu-Ray/DVD/Case)
class PhysicalAssetKind(str, enum.Enum):
    lto = "lto"           # tape LTO LTFS (capacity_gb tipica 6000/9000/12000/18000)
    hdd = "hdd"           # hard disk USB/Thunderbolt/EXT
    cru = "cru"           # CRU drive (DCP fisico, EXT3/EXT4)
    bluray = "bluray"     # Blu-Ray disc (BD25/BD50/BD100)
    dvd = "dvd"           # DVD disc
    case = "case"         # case/packaging fisico (per shipping)
    other = "other"       # tutto il resto fisico
    # v3.5.0-alpha.172.313 — tipi del MAM (archivio supporti Frame)
    raid = "raid"         # RAID / array multi-disco
    ssd = "ssd"           # SSD esterno
    card = "card"         # scheda di camera (CFexpress, SxS, SD…)
    equipment = "equipment"  # dotazione (lettori, docking, cavi in prestito)


# α.172.207 (audit F — lifecycle media) — stato di salute del supporto fisico.
# La colonna PhysicalAsset.condition resta String per back-compat (valori
# storici "verified"/"suspect" compatibili); questo enum è il vocabolario
# canonico validato in scrittura + dropdown UI.
class PhysicalAssetCondition(str, enum.Enum):
    unknown = "unknown"       # non verificato
    verified = "verified"     # verifica integrità OK
    suspect = "suspect"       # sospetto (da ricontrollare)
    degraded = "degraded"     # degrado rilevato (clone consigliato)
    failed = "failed"         # supporto fallito/illeggibile


# v3.5.0-alpha.172.89 (Bundle I) — Stati nested.
# Main collassa il vecchio enum 9-piatto in 5 stati lineari + qc_substatus.
# Mapping legacy (migrate_phase_i_deliverable_status.py):
#   in_production / file_attached → in_progress
#   qc_running   → qc + qc_substatus=in_progress
#   qc_passed    → qc + qc_substatus=pass
#   qc_failed    → qc + qc_substatus=rejected
#   accepted     → closed
#   rejected (cliente) → delivered (gestito come riapertura, NO closed)
# Transizione delivered → closed = manuale (atto formale, irreversibile).
class DeliverableStatus(str, enum.Enum):
    planned = "planned"             # specifica nota, produzione non iniziata
    in_progress = "in_progress"     # produzione in corso (booking attivo o file in lavorazione)
    qc = "qc"                       # in quality control (vedi qc_substatus per dettaglio)
    delivered = "delivered"         # consegnato al cliente / portale
    closed = "closed"               # chiuso formalmente, immutabile


# v3.5.0-alpha.172.89 (Bundle I) — Substatus QC nullable, valido solo se main==qc.
# Workflow ciclico: in_progress → passed (manuale o AI QC ok) | rejected (cascade reset).
# NB: usato `passed` come attr (no clash con keyword Python `pass`).
class QCSubstatus(str, enum.Enum):
    in_progress = "in_progress"     # AI QC in corso o run manuale in corso
    passed = "passed"               # QC ok, pronto consegna
    rejected = "rejected"           # QC fallito → cascade reset deliverable a planned


# v3.5.0-alpha.172.89 (Bundle I) — Stato Asset digitale per cascade QC.
# Prima era implicito (flag is_internal_archive/is_delivered_external).
# Ora enum esplicito per supportare cascade "QC rejected → asset rejected + spawn placeholder".
class AssetStatus(str, enum.Enum):
    planned = "planned"             # placeholder vuoto (no file caricato)
    uploaded = "uploaded"           # file presente, non ancora QC
    rejected = "rejected"           # rifiutato (QC o cliente) → da rifare
    accepted = "accepted"           # validato (post-delivery o post-QC pass)


# ── F1 asset registry metadata-only (spec 2026-06-10) ──────────────────────
class AssetContentState(str, enum.Enum):
    """Dove vive fisicamente il contenuto. Il record Asset NON muore mai."""
    online = "online"
    archived_only = "archived_only"
    deleted = "deleted"


class AssetProposedState(str, enum.Enum):
    """Workflow proposta: agent/path propone, operatore dispone."""
    pending_review = "pending_review"
    confirmed = "confirmed"
    discarded = "discarded"


class AgentJobType(str, enum.Enum):
    scan = "scan"
    probe = "probe"
    checksum = "checksum"
    browse = "browse"
    preview = "preview"
    copy = "copy"
    lto_archive = "lto_archive"
    lto_restore = "lto_restore"
    transfer = "transfer"
    delete_verify = "delete_verify"


class AgentJobStatus(str, enum.Enum):
    queued = "queued"
    claimed = "claimed"
    running = "running"
    done = "done"
    failed = "failed"
    cancelled = "cancelled"


# v3.5.0-alpha.172.98 (Bundle L Stack 2) — QCEvent event types.
# 9 originali + 4 estensioni: qc_reopened, note_added, correction_requested,
# signoff_added. Payload_json dict libero per ogni event (struttura suggerita
# nei commenti del service `qc_events.py` ma non validata runtime).
class QCEventType(str, enum.Enum):
    qc_started = "qc_started"
    snapshot_taken = "snapshot_taken"
    video_error_logged = "video_error_logged"
    audio_error_logged = "audio_error_logged"
    text_error_logged = "text_error_logged"
    recommendation_added = "recommendation_added"
    note_added = "note_added"
    correction_requested = "correction_requested"
    signoff_added = "signoff_added"
    qc_passed = "qc_passed"
    qc_failed = "qc_failed"
    qc_conditional = "qc_conditional"
    qc_reopened = "qc_reopened"


# v3.5.0-alpha.66.9 — Natura del deliverable: digital o physical (mutually exclusive)
class DeliverableNature(str, enum.Enum):
    digital = "digital"   # file/output digitale (ProRes, DCP master, IMF, ecc.)
    physical = "physical" # supporto fisico consegnato (LTO, HDD, CRU, Blu-Ray)


# v3.5.0-alpha.172 — Restructure: classificazione semantica dell'unità di
# misura listino per workflow CR/billing.
# - time_based         (hr, day)       → JobCostLine, maturato da booking done
# - deliverable_qty    (pc, lot, shot, version) → JobDeliverable manuale + asset
# - deliverable_volume (TB, GB)        → JobDeliverable, auto-fill via Yoyotta MHL
# - manual_allow       (allow, lump, fix) → JobDeliverable, solo conferma manuale
class DeliverableUnitNature(str, enum.Enum):
    time_based = "time_based"
    deliverable_qty = "deliverable_qty"
    deliverable_volume = "deliverable_volume"
    manual_allow = "manual_allow"


# v3.5.0-alpha.172 — Restructure: stato fatturazione JobDeliverable.
# Parallelo a JCLBillingStatus. Flow: not_billed → in_batch → billed → paid.
# Ramo alternativo: in_batch → lost.
class DeliverableBillingStatus(str, enum.Enum):
    not_billed = "not_billed"
    in_batch = "in_batch"
    billed = "billed"
    paid = "paid"
    lost = "lost"


# v3.5.0-alpha.66.9 — Tipo di costo della risorsa, per calcolo hardcost interno
# nel cost report. Separato dalle tariffe di vendita esistenti (hourly_rate /
# daily_rate) che restano per la quote al cliente.
class ResourceCostType(str, enum.Enum):
    employee = "employee"     # dipendente — costo derivato da monthly_gross_salary × multiplier
    freelance = "freelance"   # freelance — costo = freelance_hourly_cost (tariffa pagata, ≠ hourly_rate venduto)
    studio = "studio"         # sala interna — costo = studio_hourly_cost (allocazione struttura)
    external = "external"     # risorsa esterna a uso (sala/equipment a noleggio)

class InvoiceStatus(str, enum.Enum):
    draft = "draft"
    approved = "approved"  # α.172.31 — NC: stato iniziale (emessa lato sistema ma non ancora inviata al cliente)
    sent = "sent"
    paid = "paid"
    overdue = "overdue"
    cancelled = "cancelled"


# v3.5.0-alpha.136 — Tipologia funzionale Invoice.
# regular = fattura normale (da batch billing, copre lavorazioni JCL).
# advance = acconto/anticipo (cassa ricevuta prima del lavoro maturato;
#   il sistema apre un AdvancePayment ledger che si scompute nelle fatture
#   successive emesse sullo stesso progetto).
# balance = fattura di saldo finale (es. closing invoice).
# Distinta da `doc_type` (TD01/TD04/TD06 = tipologia fiscale SDI).
class InvoiceKind(str, enum.Enum):
    regular = "regular"
    advance = "advance"
    balance = "balance"


# v3.5.0-alpha.136 — Stato del ledger acconto.
# open = balance > 0, ancora scomputabile.
# consumed = balance = 0 (tutto consumato in batch successivi o closing).
# cancelled = annullato (solo se nessun consumo) — l'invoice resta ma slegata.
class AdvancePaymentStatus(str, enum.Enum):
    # v3.5.0-alpha.139 — Workflow esteso (revisione architetturale acconti).
    # pending = auto-creato da QuoteAdvanceSchedule al converti quote→job
    # draft = preso in carico amministrazione (visibile in /finance "Bozze")
    # confirmed = allocation a JCL confermata, pronto per emit fattura
    # invoiced = fattura kind=advance emessa (Invoice creata)
    # paid = incassato (auto-update da InvoicePayment)
    # consumed = scomputato in fatture batch successive (balance=0)
    # cancelled = annullato (solo se nessun consumo)
    pending = "pending"
    draft = "draft"
    confirmed = "confirmed"
    invoiced = "invoiced"
    paid = "paid"
    open = "open"          # legacy α.136 — deprecato, alias di "invoiced"
    consumed = "consumed"
    cancelled = "cancelled"


# v3.5.0-alpha.139 — Anchor temporale per scadenza acconto.
# quote_approved = X giorni dall'approvazione quote
# project_start = X giorni da Project.start_date (o Job.start_date)
# specific_date = data assoluta (due_offset_days ignorato, usa schedule.due_date)
# milestone = legato a ProjectMilestone (future, schedule.milestone_id)
class AdvanceDueAnchor(str, enum.Enum):
    quote_approved = "quote_approved"
    project_start = "project_start"
    specific_date = "specific_date"
    milestone = "milestone"


# ── Cost report → Billing flow (v3.5.0-alpha.46) ──────────────
class JCLBillingStatus(str, enum.Enum):
    """Stato fatturazione di una JobCostLine.

    Flow: not_billed → in_batch → billed → paid
    Ramo alternativo: in_batch → lost (manager scarta dal batch o riduce a zero).
    """
    not_billed = "not_billed"   # default: maturato non ancora trasmesso a fatturazione
    in_batch = "in_batch"       # incluso in un BillingBatch in approvazione/approvato
    billed = "billed"           # fattura emessa
    paid = "paid"               # fattura pagata
    lost = "lost"               # parziale/totale scartato in fase di approvazione manager


class BillingBatchStatus(str, enum.Enum):
    """Stato di un BillingBatch (proposta di fatturazione mensile/extra)."""
    draft = "draft"             # creato dal cost report, in attesa approvazione manager
    approved = "approved"       # manager ha approvato gli importi, pronto per emissione
    invoiced = "invoiced"       # fattura emessa, batch chiuso (collegato a Invoice)
    cancelled = "cancelled"     # batch annullato senza emissione (no impatto JCL)
    returned = "returned"       # α.172.384 (3d) rimandato al producer con commento
    closed = "closed"           # α.172.408 validato con tutto perso: niente fattura
    billed_outside = "billed_outside"  # α.172.408 già fatturato fuori da Claqo


class LossReason(str, enum.Enum):
    """Motivo della voce 'perso' (delta tra proposed e approved nel batch)."""
    manager_discount = "manager_discount"   # manager ha ridotto importo per gentlezza/negoziazione
    written_off = "written_off"             # cancellato a fine progetto (non più recuperabile)
    client_complaint = "client_complaint"   # rimborsato per disservizio/contestazione cliente
    rounding = "rounding"                   # arrotondamento per allineare con accordo cliente
    extra_lost = "extra_lost"               # α.172.408 extra che non si chiede al cliente
    other = "other"


class NotificationKind(str, enum.Enum):
    """Tipologia di notifica (v3.4.27).

    Estendibile: nuovo kind = aggiungi qui + emit con `notifications.notify(...)`.
    Il client UI può mappare kind → icona/colore custom.
    """
    # Workflow ferie/malattia/permessi
    unavailability_pending = "unavailability_pending"      # → manager (approvazione)
    unavailability_approved = "unavailability_approved"    # → richiedente
    unavailability_rejected = "unavailability_rejected"    # → richiedente
    # Cantieri futuri (riservati, già supportati lato modello):
    booking_conflict = "booking_conflict"
    quote_status_changed = "quote_status_changed"
    job_deadline_approaching = "job_deadline_approaching"
    # Workflow booking esecutivo (v3.4.32)
    booking_status_changed = "booking_status_changed"        # → producer/manager su done/not_done
    booking_overtime_pending = "booking_overtime_pending"    # → approvatori overtime
    booking_overtime_resolved = "booking_overtime_resolved"  # → operatore (esito approvazione)
    # Anomalie financial (v3.4.39) — Job orfani, discrepanze quote/consuntivo
    job_floating_alert = "job_floating_alert"                # → admin/accounting (job senza quote)
    quote_discrepancy_alert = "quote_discrepancy_alert"      # → admin/accounting (sforamenti / extra)
    # Reverse-flow (v3.4.52) — booking ha forzato approvazione implicita o creato phantom
    quote_reverse_approval = "quote_reverse_approval"        # → edit_quotes (account managers)
    # v3.4.56 — quote approvata ma il job risultante non ha ancora risorse assegnate
    quote_approved_no_resources = "quote_approved_no_resources"  # → assign_resources (producer/manager)
    # v3.5.0-alpha.10 — editor (operator) richiede creazione booking al producer/manager
    booking_request = "booking_request"  # → can_create_booking (admin/manager/producer)
    # v3.5.0-alpha.61 — extra emerso su progetto già fatturato in periodo X
    extra_after_billed = "extra_after_billed"  # → accounting + producer/manager
    # v3.5.0-alpha.111.26 — fine mese: verifica CR completati da trasmettere
    cr_eom_review = "cr_eom_review"  # → producer (ultimo giorno mese)
    # v3.5.0-alpha.172.9 (Sprint 5) — restructure migration alert
    legacy_jcl_non_time = "legacy_jcl_non_time"  # → admin (JCL residuali da migrare a Deliverable)
    # v3.5.0-alpha.172.89 (Bundle I) — cascade QC reject su deliverable
    deliverable_qc_rejected = "deliverable_qc_rejected"  # → view_finance (asset rejected + placeholder spawn)
    # Fase B Media Library — asset superseduto (errore/QC negativo → riproduzione)
    deliverable_reopened_supersede = "deliverable_reopened_supersede"  # → view_finance (asset superseduto in Media Library)
    # v3.5.0-alpha.172.317 — archivio supporti (porting Frame MAM, fase 5).
    # Destinatari e preferenze: app/services/archive_notify.py
    archive_note_to_sign = "archive_note_to_sign"   # bolla nuova da firmare
    archive_in = "archive_in"                       # materiali entrati (una per bolla)
    archive_out = "archive_out"                     # materiali usciti (una per bolla)
    archive_note_signed = "archive_note_signed"     # bolla firmata e sigillata
    archive_to_return = "archive_to_return"         # supporto segnato da riconsegnare
    archive_move = "archive_move"                   # supporto seguito cambia location
    archive_copy_error = "archive_copy_error"       # copia con errore di verifica
    # v3.5.0-alpha.172.330 — catalogo modelli AI (app/services/ai_models_catalog.py)
    ai_model_new = "ai_model_new"           # → utente: nuovo modello della famiglia che usa
    ai_model_retired = "ai_model_retired"   # → utente: il suo modello non è più offerto
    custom = "custom"


class NotificationSeverity(str, enum.Enum):
    info = "info"                     # blu, informativa
    action_required = "action_required"   # giallo, richiede attenzione
    alert = "alert"                   # rosso, critica


# ── UTENTI ───────────────────────────────────────────────────

class Role(SyncIdentityMixin, UpdatedAtMixin, Base):
    """Ruolo configurabile con lista di permessi (v3.4.23).

    I preset built-in (admin, manager, producer, accounting, operator, viewer)
    sono creati al boot via seed `_ensure_built_in_roles()` e flagged is_system=True.
    L'admin può creare ruoli custom oltre a quelli preset.
    """
    __tablename__ = "roles"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    code: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    # Lista permessi (vedi rbac.PERMISSIONS per i key validi)
    permissions: Mapped[list] = mapped_column(JSON, default=list)
    # α.172.381 (3p) — chiavi di permesso già note all'ultima sincronizzazione
    # del ruolo di sistema: un permesso nuovo del preset si aggiunge una volta
    # sola, poi le modifiche fatte dall'admin restano.
    permissions_seen: Mapped[Optional[list]] = mapped_column(JSON, nullable=True, default=None)
    # is_system=True: preset built-in, non eliminabili. Permessi però sono editabili
    # tranne 'admin' che resta sempre con tutti i permessi.
    is_system: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    # v3.5.0-alpha.172.318 — TPN: verifica in due passaggi obbligatoria per il ruolo
    mfa_required: Mapped[bool] = mapped_column(Boolean, default=False)

    # v3.5.0-alpha.172.40 (Sprint 5.F BLOCCO 6) — JSON shape validation.
    @validates("permissions")
    def _v_permissions(self, key, value):
        if value is None:
            return []
        if not isinstance(value, list):
            raise ValueError(f"Role.permissions: list of str required, got {type(value).__name__}")
        for i, p in enumerate(value):
            if not isinstance(p, str):
                raise ValueError(f"Role.permissions[{i}]: str required, got {type(p).__name__}")
        return value


class User(SyncIdentityMixin, UpdatedAtMixin, Base):
    __tablename__ = "users"
    # v3.5.0-alpha.101 — Multi-tenant HARD R-MT1: email UNIQUE per tenant,
    # non più globale. Stesso email può esistere su tenant diversi (es.
    # admin@acme.it su tenant1 e admin@acme.it su tenant2 sono DUE user
    # distinti). UniqueConstraint composito.
    __table_args__ = (UniqueConstraint("tenant_id", "email", name="uq_user_tenant_email"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    email: Mapped[str] = mapped_column(String(255), index=True)
    full_name: Mapped[str] = mapped_column(String(255))
    hashed_password: Mapped[str] = mapped_column(String(255))
    # Legacy enum role (kept per backward compat). Il sistema permessi v3.4.23
    # legge da Role (FK role_id). Quando role_id è popolato, ha priorità.
    role: Mapped[UserRole] = mapped_column(SAEnum(UserRole), default=UserRole.staff)
    role_id: Mapped[Optional[int]] = mapped_column(ForeignKey("roles.id"), nullable=True, index=True)
    role_obj: Mapped[Optional["Role"]] = relationship(foreign_keys=[role_id])
    # Permessi extra (additivi sopra il ruolo) — v3.4.25.
    # Lista di chiavi PERMISSIONS aggiunte al singolo utente sopra quelle del ruolo.
    extra_permissions: Mapped[Optional[list]] = mapped_column(JSON, nullable=True, default=None)
    # α.172.381 (3p) — permessi TOLTI al singolo utente anche se il ruolo li dà.
    # Diritti effettivi = ruolo + extra_permissions − revoked_permissions.
    revoked_permissions: Mapped[Optional[list]] = mapped_column(JSON, nullable=True, default=None)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    last_login: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    # Provider AI attivo per questo utente (claude|openai|gemini|perplexity|ollama|None=disabilitato)
    active_ai_provider: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    # v3.5.0-alpha.172.234 — Override esplicito del motore di parsing capitolati.
    # None = automatico (modello più forte configurato, via rank_parse_models).
    # Valorizzato = forza quel provider per il parser (parse/reparse/auto-extract).
    parse_ai_provider: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    # v3.5.0-alpha.172.251 — Firma email (HTML) per-utente, auto-inserita nel
    # compose /mail. None = nessuna firma.
    email_signature: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # v3.5.0-alpha.172.252 — Preferenze client email (JSON): mark_read_on_open,
    # autosave, auto_refresh_sec, compose_new_window, default_font. None = default.
    mail_prefs: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    # v3.5.0-alpha.70.4 — MFA TOTP (pyotp). Secret Fernet-encrypted con
    # AI_KEY_ENCRYPTION_KEY (riuso chiave per non aggiungere env var nuova).
    # mfa_enabled è True solo dopo verify-setup riuscito.
    mfa_secret_encrypted: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    mfa_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    mfa_enabled_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    # v3.5.0-alpha.172.318 — ultimo intervallo TOTP usato: un codice non vale due volte
    mfa_last_step: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # v3.5.0-alpha.172.320 — accesso con Google (Workspace aziendale).
    # google_sub = identificativo stabile dell'account Google (claim `sub`):
    # l'email può cambiare, il sub no. Collegato al primo accesso con Google
    # (per email) o dal profilo ("Collega account Google").
    google_sub: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    google_email: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    google_linked_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    # v3.5.0-alpha.104 — Super-admin platform: vede TUTTI i tenant.
    # Solo user di tenant=1 (Default) con questo flag → accesso /platform/*.
    # Bypass tenant filter su endpoint cross-tenant management.
    is_platform_admin: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    resources: Mapped[List["Resource"]] = relationship(back_populates="user", cascade="all, delete-orphan")
    timesheets: Mapped[List["Timesheet"]] = relationship(back_populates="user")
    assets: Mapped[List["Asset"]] = relationship(back_populates="uploaded_by_user")
    ai_settings: Mapped[List["UserAISettings"]] = relationship(
        back_populates="user", cascade="all, delete-orphan")


# ── PORTALE CLIENTE (v3.5.0-alpha.97 #10 fase A) ────────────────
#
# Auth separata dal sistema admin. Il cliente accede via magic link
# (token JWT-like, 7gg validità default). Vede solo progetti del SUO
# cliente_id. Layout pulito (no sidebar admin). Permessi limitati a:
#   - Lettura progetto (scheda + milestone + deliverables)
#   - Lettura DAM filtrato per progetto
#   - Lettura fatture emesse al cliente
# Niente edit, niente delete, niente sviluppo di funzionalità admin.
class ClientPortalAccess(Base):
    __tablename__ = "client_portal_access"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id"), index=True)
    # Identità cliente — chi accederà al portale
    email: Mapped[str] = mapped_column(String(255), index=True)
    full_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    # Token magic link (random 64 char hex). Singolo cookie portal_token.
    token: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    # Scope progetti (opt: lista di project_id che può vedere; vuoto/null =
    # TUTTI i progetti del client_id).
    project_scope: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, index=True)
    last_seen_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    # Audit
    created_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)


# ── TENANT (multi-tenant soft) ───────────────────────────────
#
# Fase 1-bis: prepariamo l'architettura multi-tenant senza ancora
# costruire onboarding/billing. Tutte le entità "di business" hanno
# tenant_id con default=1. In futuro basterà popolare e filtrare.

class Tenant(Base):
    __tablename__ = "tenants"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(255))
    # α.172.383 (3d) — general manager: superiore di ultima istanza (sostituisce
    # l'account manager assente se manca il responsabile di reparto)
    general_manager_user_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", use_alter=True, name="fk_tenant_gm"), nullable=True)
    slug: Mapped[str] = mapped_column(String(100), unique=True, index=True)
    # Info aziendali
    legal_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    vat_number: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    address: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    email: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    phone: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    website: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    logo_path: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    # Preferenze locali
    default_currency: Mapped[str] = mapped_column(String(3), default="EUR")
    default_vat_rate: Mapped[float] = mapped_column(Float, default=22.0)
    default_language: Mapped[str] = mapped_column(String(5), default="it")
    # v3.5.0-alpha.52 — Dati fiscali estesi per emissione fatture
    tax_code: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)         # CF se ≠ P.IVA
    iban: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)             # IBAN bancario
    sdi_code: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)         # codice destinatario SDI proprio
    rea_number: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)       # es. "1234567" (solo numero REA)
    fiscal_capital: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)   # Capitale sociale legacy free-text es. "10.000,00 i.v."
    fiscal_regime: Mapped[str] = mapped_column(String(8), default="RF01")              # RF01=ordinario, RF19=forfettario
    payment_terms_default: Mapped[int] = mapped_column(Integer, default=30)            # giorni
    payment_method_default: Mapped[str] = mapped_column(String(80), default="Bonifico bancario")
    # v3.5.0-alpha.172.98 (Bundle L Stack 2) — Tech specs refresh policy.
    # Numero di giorni dopo i quali un Asset.tech_specs_json viene considerato
    # stale e ri-estratto al prossimo qc_started. Configurabile per tenant.
    tech_specs_refresh_days: Mapped[int] = mapped_column(
        Integer, default=30, server_default="30"
    )
    # v3.5.0-alpha.172.374 — mesi di storico dei file eliminati (0 = mai cancellare)
    deleted_history_months: Mapped[int] = mapped_column(
        Integer, default=6, server_default="6"
    )
    # v3.5.0-alpha.172.182 — Naming convention aziendali di default (per disciplina).
    # Shape: {"video": <conv>, "audio": <conv>} dove <conv> è lo schema strutturato
    # (vedi naming_resolver.normalize_naming_convention). NULL = usa i default
    # industry costanti (DEFAULT_TENANT_NAMING_CONVENTIONS) finché l'utente non salva.
    naming_conventions: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    # v3.5.0-alpha.172.237 — fonti web (domini) per l'incrocio dati AI (include_domains Tavily)
    web_sources: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)
    invoice_footer: Mapped[Optional[str]] = mapped_column(Text, nullable=True)         # testo libero in calce
    # v3.5.0-alpha.172.60 — Sede strutturata FatturaPA (CedentePrestatore/Sede).
    # `address` resta come legacy free-text (compat PDF); per SDI XML servono
    # campi separati: Indirizzo, CAP, Comune, Provincia (sigla), Nazione.
    street_address: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)  # Via + civico
    zip_code: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)         # CAP 5 cifre IT
    city: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)            # Comune
    province: Mapped[Optional[str]] = mapped_column(String(4), nullable=True)          # Sigla "MI", "RM"
    country: Mapped[str] = mapped_column(String(2), default="IT")                      # ISO 3166-1 alpha-2
    # v3.5.0-alpha.172.60 — IscrizioneREA (obbligatoria per società di capitali IT).
    # Es. REA Milano "MI-1234567" → rea_office="MI", rea_number="1234567"
    rea_office: Mapped[Optional[str]] = mapped_column(String(4), nullable=True)        # Sigla provincia REA
    rea_capital_eur: Mapped[Optional[float]] = mapped_column(Float, nullable=True)     # Capitale sociale numerico EUR (per XML)
    socio_unico: Mapped[Optional[str]] = mapped_column(String(2), nullable=True)       # "SU"=socio unico, "SM"=multi-socio, NULL=ditta individuale
    stato_liquidazione: Mapped[str] = mapped_column(String(2), default="LN")           # "LN"=non in liquidazione, "LS"=in liquidazione
    # v3.5.0-alpha.66.13 — Branding aziendale per PDF (quote/cost report/invoice)
    tagline: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)        # claim/sottotitolo opzionale
    brand_color: Mapped[Optional[str]] = mapped_column(String(7), nullable=True)      # hex es. #6272f5 — usato come accent nei PDF
    show_powered_by: Mapped[bool] = mapped_column(Boolean, default=True)              # toggle "Generato da Claqo" in footer PDF
    document_header: Mapped[Optional[str]] = mapped_column(Text, nullable=True)       # intestazione libera (HTML-light) sopra ogni doc
    # v3.5.0-alpha.172.365 — carattere dei PDF (chiave di pdf_style.FONTS; NULL = Helvetica)
    pdf_font: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    # v3.5.0-alpha.72.1 — Numerazione automatica asset fisici.
    # JSON: {"LTO": {"prefix":"LTO-", "counter":1, "pad":3},
    #        "HDD": {"prefix":"HDD-", "counter":1, "pad":3}, ...}
    # Counter incrementato ad ogni create. pad = zero-padding (003 vs 3).
    # Esempio risultato: "LTO-001", "LTO-002", "HDD-042".
    asset_numbering_config: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    # v3.5.0-alpha.172.318 — politica di sicurezza TPN (porting Frame MAM, fase 6):
    # {idle_minutes, session_hours, inactive_days, baseline_at}. Vedi services/security.py
    security_policy: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    # v3.5.0-alpha.87 — Soglia auto-CAPEX per OverheadCost.
    # PhysicalAsset acquisito con unit_cost > soglia crea OverheadCost
    # is_capex=True (ammortamento attivo). Sotto soglia → categoria normale
    # (spese deduc. anno). Default €500. Configurabile in /settings tenant.
    capex_threshold_eur: Mapped[float] = mapped_column(Float, default=500.0)
    # v3.5.0-alpha.96 — Filesystem scan generic: whitelist path autorizzati
    # per il scan ESTERNO (oltre uploads/). Lista di assoluti, validati al
    # boot. Es. ["/Volumes/StorageA", "/mnt/nas/deliverables"]. Vuoto =
    # nessun path autorizzato → endpoint /admin/fs-scan rifiuta tutto.
    fs_scan_allowed_paths: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)
    # v3.5.0-alpha.172.29 — Calendario festività
    # Flag globale: include holidays.IT (festività nazionali italiane)?
    # False = solo `Holiday` custom. True (default) = nazionali + custom.
    use_national_holidays: Mapped[bool] = mapped_column(Boolean, default=True)
    holidays_country_code: Mapped[str] = mapped_column(String(8), default="IT")
    # v3.5.0-alpha.172.195 — Content Lockdown (TPN / MPA Content Security).
    # Megaswitch egress cloud + 3 sub-switch. master=LOCKDOWN forza tutti i
    # sub off (1-click). master=OPEN → sub valgono singolarmente. Default
    # OPEN + sub True = retrocompat totale (tenant esistenti invariati).
    # Enforcement centralizzato in app/services/egress_guard.py.
    lockdown_master: Mapped[str] = mapped_column(
        String(10), default="OPEN", server_default="OPEN"
    )  # "OPEN" | "LOCKDOWN"
    cloud_ai_enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="1"
    )
    web_search_enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="1"
    )
    enrichment_enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="1"
    )
    lockdown_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    lockdown_by: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)  # user.id
    lockdown_reason: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    # v3.5.0-alpha.172.212 (F6 Task 3) — TPN gate transfer whitelist.
    # Lista di stringhe (sottostringa case-insensitive). Se master=LOCKDOWN e
    # questa lista non è None/vuota, il transfer è consentito solo se
    # destination contiene almeno una voce. Vuota/None = blocco totale.
    transfer_destination_whitelist: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)
    # Integrazione PAWS (docs/INTEGRAZIONE_PAWS.md): interruttore unico. Spenta =
    # /v1 risponde 503, niente registro modifiche, record PAWS modificabili in Claqo.
    paws_integration_enabled: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="0", nullable=False)
    paws_integration_enabled_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    paws_integration_disabled_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    # Stato
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    onboarding_completed: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)

    departments: Mapped[List["Department"]] = relationship(back_populates="tenant", cascade="all, delete-orphan")
    delivery_templates: Mapped[List["DeliveryTemplate"]] = relationship(back_populates="tenant", cascade="all, delete-orphan")

    # v3.5.0-alpha.172.40 (Sprint 5.F BLOCCO 6) — JSON shape validation.
    @validates("asset_numbering_config")
    def _v_asset_numbering_config(self, key, value):
        if value is None:
            return None
        if not isinstance(value, dict):
            raise ValueError(
                f"Tenant.asset_numbering_config: dict required, got {type(value).__name__}"
            )
        return value


# ── DEPARTMENT ───────────────────────────────────────────────
#
# Entità centrale trasversale: ogni Risorsa (persona/studio/attrezzatura)
# e ogni Voce listino appartiene a un reparto.
# Il reparto è l'unità di responsabilità finanziaria.

class Department(SyncIdentityMixin, UpdatedAtMixin, Base):
    __tablename__ = "departments"
    __table_args__ = (UniqueConstraint("tenant_id", "code", name="uq_dept_tenant_code"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    code: Mapped[str] = mapped_column(String(50))  # es. "DI-VIDEO", "VFX", "AUDIO"
    name: Mapped[str] = mapped_column(String(100))  # es. "DI / Video", "VFX / Finishing"
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    color: Mapped[str] = mapped_column(String(7), default="#6272f5")
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    # Budget di reparto (opzionale, utile per reportistica futura)
    annual_budget: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # Head of department (collegamento a un utente)
    head_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    # v3.5.0-alpha.106 — Indirizzo reparto: usato come destinatario spedizione
    # quando il reparto ha sede diversa dal tenant principale (es. sala VFX
    # in altra città). Default: vuoto = usa tenant.address.
    shipping_address: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    shipping_contact: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)

    tenant: Mapped["Tenant"] = relationship(back_populates="departments")
    resources: Mapped[List["Resource"]] = relationship(back_populates="department")
    price_items: Mapped[List["PriceItem"]] = relationship(back_populates="department")


# ── DELIVERY TEMPLATE ────────────────────────────────────────
#
# Template strutturato per capitolati di consegna (A24, Netflix, Sky, RAI...).
# Non è una lista piatta di voci ma una struttura a blocchi che copre
# tutti i requisiti tipici di un capitolato post-produzione.

class DeliveryTemplate(Base):
    __tablename__ = "delivery_templates"
    __table_args__ = (UniqueConstraint("tenant_id", "code", name="uq_delivery_tenant_code"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    code: Mapped[str] = mapped_column(String(50))  # es. "A24-THEATRICAL", "NETFLIX-IMF"
    name: Mapped[str] = mapped_column(String(255))  # es. "A24 — Theatrical Dolby Vision Feature"
    broadcaster: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)  # "A24", "Netflix", "Sky"
    version: Mapped[str] = mapped_column(String(20), default="1.0")
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # I 8 blocchi strutturati del capitolato, ciascuno JSON flessibile.
    # Esempio video_specs:
    # {"codec": "ProRes 4444 XQ", "resolution": "3840x2160", "colorspace": "P3 D65", ...}
    video_specs: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    audio_specs: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    text_specs: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)  # subs, CC, FN
    head_format: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)  # bars, slate, timecode
    textless_format: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    naming_convention: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    archive_specs: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    metadata_requirements: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)

    # Default emittente timeline/TC (v3.5.0-alpha.172.127). Gli item ereditano
    # questi se i propri campi sono vuoti. `head_format` resta come legacy/fonte.
    default_tc_start: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    default_program_start: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    default_timeline_segments: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)

    # Quali voci del listino sono tipicamente richieste da questo template
    # Esempio: [{"price_item_id": 7, "notes": "INTEROP DCP", "qty_hint": 1}, ...]
    suggested_items: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)

    # Riferimento al documento sorgente (PDF capitolato)
    source_document_path: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    source_document_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)

    # AI enrichment: il template è stato estratto da AI o compilato a mano?
    ai_generated: Mapped[bool] = mapped_column(Boolean, default=False)
    ai_confidence: Mapped[Optional[float]] = mapped_column(Float, nullable=True)

    # v3.5.0-alpha.172.235 — estrazione item AI in background.
    # status: None/'idle' | 'running' | 'done' | 'failed'. msg = ultimo esito/errore.
    items_extraction_status: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    items_extraction_msg: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    items_extraction_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, onupdate=now_utc)

    tenant: Mapped["Tenant"] = relationship(back_populates="delivery_templates")
    audio_config_presets: Mapped[List["AudioConfigPreset"]] = relationship(
        back_populates="delivery_template", cascade="all, delete-orphan"
    )


# ── DELIVERY TAXONOMY (v3.5.0-alpha.172.113 — Tier 1) ─────────
# Tassonomia tecnica per delivery specs strutturate. Modelli dedicati
# (NON 1 tabella generica) per riuso cross-feature: DAM asset identification,
# QC matching, listino price item linking, parser AI vocabolario per mapping.
#
# Pattern comune:
# - tenant_id NULLABLE → record sistema (preset_global) condivisi cross-tenant
# - is_preset_global=True → seed Davinci-derived + Wikipedia/SMPTE-derived,
#   non eliminabili da user (read-only oltre rename/disattiva).
# - is_active per soft-delete tenant-level.
# - name UNIQUE per (tenant_id, name) — preset globali hanno tenant_id=NULL.
# - description, sort_order, created_at, updated_at.
#
# Fonti seed: Wikipedia (container_formats, codecs, DCP, IMF, MXF, EBU R128,
# Atmos), DaVinci Resolve 20 Reference, SMPTE ST 428/429 (DCP), SMPTE ST 2067
# (IMF), AMWA MXF AS-11 (UK DPP).


def _mixin_taxonomy_columns():
    """Helper documentale: TUTTI i modelli taxonomy hanno questi 7 campi.
    Non usato come MixinClass per evitare problemi con Mapped — replicato
    inline in ogni class per chiarezza schema diretta su SQLAlchemy 2.0."""
    pass


class Package(Base):
    """Pacchetto delivery (DCP/IMF). NULLABLE su DeliveryItem (single-file
    formats come ProRes QuickTime non hanno package wrapping)."""
    __tablename__ = "delivery_packages"
    __table_args__ = (UniqueConstraint("tenant_id", "name", name="uq_delivery_package_tenant_name"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[Optional[int]] = mapped_column(ForeignKey("tenants.id"), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(80))            # "DCP Interop", "IMF App 2E"
    typical_use: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)  # "cinema theatrical", "OTT studio masters"
    structure_desc: Mapped[Optional[str]] = mapped_column(Text, nullable=True)      # "CPL+PKL+AssetMap+MXF tracks"
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    is_preset_global: Mapped[bool] = mapped_column(Boolean, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, onupdate=now_utc)


class Container(Base):
    """Container/wrapper di basso livello. Sempre presente su DeliveryItem.
    Es. QuickTime, MXF OP1a, MP4, WAV, image sequence DPX."""
    __tablename__ = "delivery_containers"
    __table_args__ = (UniqueConstraint("tenant_id", "name", name="uq_delivery_container_tenant_name"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[Optional[int]] = mapped_column(ForeignKey("tenants.id"), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(80))            # "QuickTime", "MXF OP1a"
    extension: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)  # ".mov" ".mxf" ""
    op_pattern: Mapped[Optional[str]] = mapped_column(String(40), nullable=True) # NULL non-MXF, "OP1a"/"OP-Atom"/"AS-11"
    is_image_sequence: Mapped[bool] = mapped_column(Boolean, default=False)
    media_kind: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)  # "video" "audio" "image_seq" "mixed"
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    is_preset_global: Mapped[bool] = mapped_column(Boolean, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, onupdate=now_utc)


class VideoCodec(Base):
    """Codec video. Famiglie: ProRes, DNxHR/HD, J2K, H.264, HEVC, XAVC, ecc."""
    __tablename__ = "delivery_video_codecs"
    __table_args__ = (UniqueConstraint("tenant_id", "name", name="uq_delivery_vcodec_tenant_name"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[Optional[int]] = mapped_column(ForeignKey("tenants.id"), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(80))            # "Apple ProRes 4444 XQ"
    family: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)  # "ProRes" "DNxHR" "JPEG2000"
    profile_flavor: Mapped[Optional[str]] = mapped_column(String(60), nullable=True)  # "4444 XQ" "HQX" "Main 10"
    typical_use: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)  # "master" "intermediate" "broadcast" "streaming"
    typical_bitrate: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    is_intermediate: Mapped[bool] = mapped_column(Boolean, default=False)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    is_preset_global: Mapped[bool] = mapped_column(Boolean, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, onupdate=now_utc)


class AudioCodec(Base):
    """Codec audio. PCM/Dolby/AAC/MP3/ALAC/FLAC."""
    __tablename__ = "delivery_audio_codecs"
    __table_args__ = (UniqueConstraint("tenant_id", "name", name="uq_delivery_acodec_tenant_name"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[Optional[int]] = mapped_column(ForeignKey("tenants.id"), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(80))            # "PCM 24-bit Linear", "Dolby Atmos Master (IAB)"
    family: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)  # "PCM" "Dolby" "AAC"
    is_lossless: Mapped[bool] = mapped_column(Boolean, default=False)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    is_preset_global: Mapped[bool] = mapped_column(Boolean, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, onupdate=now_utc)


class AudioChannelConfig(Base):
    """Configurazione canali audio. Mono/Stereo/5.1/7.1/Atmos."""
    __tablename__ = "delivery_audio_channel_configs"
    __table_args__ = (UniqueConstraint("tenant_id", "name", name="uq_delivery_audiocfg_tenant_name"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[Optional[int]] = mapped_column(ForeignKey("tenants.id"), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(80))            # "5.1 SMPTE", "Atmos 7.1.4"
    channel_count: Mapped[int] = mapped_column(Integer, default=2)
    spec_string: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)  # "L R C LFE Ls Rs"
    is_immersive: Mapped[bool] = mapped_column(Boolean, default=False)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    is_preset_global: Mapped[bool] = mapped_column(Boolean, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, onupdate=now_utc)


class AudioMixType(Base):
    """Tipo contenuto audio (M&E/Mix/Stems)."""
    __tablename__ = "delivery_audio_mix_types"
    __table_args__ = (UniqueConstraint("tenant_id", "name", name="uq_delivery_mixtype_tenant_name"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[Optional[int]] = mapped_column(ForeignKey("tenants.id"), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(80))            # "M&E", "Dialogue Stem", "Full Mix"
    short_label: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)  # "M&E" "DM&E" "FM"
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    is_preset_global: Mapped[bool] = mapped_column(Boolean, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, onupdate=now_utc)


class MixStandard(Base):
    """Standard di mix (Theatrical/HE/Broadcast/Streaming) con loudness target."""
    __tablename__ = "delivery_mix_standards"
    __table_args__ = (UniqueConstraint("tenant_id", "name", name="uq_delivery_mixstd_tenant_name"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[Optional[int]] = mapped_column(ForeignKey("tenants.id"), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(80))            # "Broadcast EBU R128", "Theatrical Farfield"
    family: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)  # "theatrical" "broadcast" "streaming" "home"
    loudness_target_lufs: Mapped[Optional[float]] = mapped_column(Float, nullable=True)  # -23, -24, -16, -14
    true_peak_max_dbtp: Mapped[Optional[float]] = mapped_column(Float, nullable=True)    # -1, -2
    spl_reference_dbc: Mapped[Optional[float]] = mapped_column(Float, nullable=True)     # 85 per theatrical
    standard_ref: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)       # "EBU R128", "ATSC A/85", "AES TD1004"
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    is_preset_global: Mapped[bool] = mapped_column(Boolean, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, onupdate=now_utc)


class Resolution(Base):
    """Risoluzione video. HD/2K/UHD/4K/8K + DCI variants (Flat/Scope/Full)."""
    __tablename__ = "delivery_resolutions"
    __table_args__ = (UniqueConstraint("tenant_id", "name", name="uq_delivery_resolution_tenant_name"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[Optional[int]] = mapped_column(ForeignKey("tenants.id"), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(80))            # "2K DCI Flat", "UHD 3840"
    width: Mapped[int] = mapped_column(Integer)
    height: Mapped[int] = mapped_column(Integer)
    framing_aspect: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)  # "1.85" "2.39" "16:9"
    family: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)  # "SD" "HD" "2K DCI" "UHD" "4K DCI" "8K"
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    is_preset_global: Mapped[bool] = mapped_column(Boolean, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, onupdate=now_utc)


class FrameRate(Base):
    """Frame rate (23.976/24/25/29.97/30/48/50/60/120/...). Drop-frame TC flag."""
    __tablename__ = "delivery_frame_rates"
    __table_args__ = (UniqueConstraint("tenant_id", "name", name="uq_delivery_framerate_tenant_name"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[Optional[int]] = mapped_column(ForeignKey("tenants.id"), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(40))            # "23.976 (24/1.001 NTSC film)"
    fps: Mapped[float] = mapped_column(Float)                # 23.976, 24.0, 25.0, 29.97
    is_drop_frame: Mapped[bool] = mapped_column(Boolean, default=False)
    is_ntsc_family: Mapped[bool] = mapped_column(Boolean, default=False)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    is_preset_global: Mapped[bool] = mapped_column(Boolean, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, onupdate=now_utc)


# ── DeliveryItem + AudioTrackSpec (M2M) ─────────────────────
#
# DeliveryItem = singolo "file consegnato" specificato dentro un capitolato.
# Es. un capitolato A24 può richiedere: 1 DCP 2K IT + 1 DCP 4K UHD WW +
# 1 ProRes 4444 XQ Master HD + 1 ProRes 422 HQ Trailer + 1 IMF App 2E.
# Quei 5 sono 5 DeliveryItem distinti dello stesso DeliveryTemplate.
#
# AudioTrackSpec = N tracce audio richieste per UN DeliveryItem.
# Es. un DCP 2K IT può richiedere simultaneamente: Mix 5.1 Theatrical +
# Mix Stereo HE + M&E 5.1 + Dialogue 1.0. Quattro AudioTrackSpec sullo
# stesso item.

class DeliveryItem(Base):
    __tablename__ = "delivery_items"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    delivery_template_id: Mapped[int] = mapped_column(
        ForeignKey("delivery_templates.id"), index=True
    )
    name: Mapped[str] = mapped_column(String(255))           # "DCP INTEROP 2K IT"
    sort_order: Mapped[int] = mapped_column(Integer, default=0)

    # Package + Container layer
    package_id: Mapped[Optional[int]] = mapped_column(ForeignKey("delivery_packages.id"), nullable=True)
    package_variant_notes: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    container_id: Mapped[Optional[int]] = mapped_column(ForeignKey("delivery_containers.id"), nullable=True)

    # Video layer
    video_codec_id: Mapped[Optional[int]] = mapped_column(ForeignKey("delivery_video_codecs.id"), nullable=True)
    video_bit_depth: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)  # 8/10/12/16
    chroma_subsampling: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)  # "4:4:4" "4:2:2" "4:2:0"
    resolution_id: Mapped[Optional[int]] = mapped_column(ForeignKey("delivery_resolutions.id"), nullable=True)
    aspect_ratio: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)  # "1.85" "2.39" "16:9"
    frame_rate_id: Mapped[Optional[int]] = mapped_column(ForeignKey("delivery_frame_rates.id"), nullable=True)
    scan_type: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)  # "progressive" "interlaced" "psf"
    color_space: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)  # "Rec.709" "DCI XYZ" "Rec.2020 PQ"
    # v3.5.0-alpha.172.163 — color primaries / gamut esplicito (CICP color_primaries).
    # Separato da color_space: i primaries sono il gamut (BT.709/BT.2020/DCI-P3),
    # color_space resta il descrittore colloquiale (gamut+transfer). Il transfer
    # (PQ/HLG/SDR) è derivabile da hdr_format.
    color_primaries: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)  # "BT.709" "BT.2020" "DCI-P3"
    hdr_format: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)   # "SDR" "HDR10" "DV" "HLG"

    # Subtitle layer
    subtitle_format: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)  # "TTML IMSC 1.1" "PNG+XML" "Burn-in"
    subtitle_languages: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)    # ["it","en","fr"]

    # Timeline / TC layer (v3.5.0-alpha.172.127) — override; default sul template.
    tc_start: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)        # "00:59:59:00"
    program_start: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)   # "01:00:00:00"
    # Lista ordinata segmenti testa/coda. Shape:
    # [{order,kind,label,tc_in,tc_out,duration,reel,source,notes}]
    # kind ∈ bars_tone|slate|countdown|counter|black|program|textless|logo|main_titles|tail|other
    timeline_segments: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)
    # Audio config code (es. RAI 8T07) + FK al preset del template.
    audio_config_preset_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("audio_config_presets.id"), nullable=True
    )
    audio_config_code: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)

    # Delivery meta
    suggested_unit: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)  # "pc" "TB" "min"
    suggested_qty: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    suggested_price_item_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("price_items.id"), nullable=True
    )

    # α.172.205 (catena capitolato→fisico) — hint consegna su supporto fisico.
    # requires_physical: il capitolato richiede consegna su media fisico (LTO/HDD/…)
    # → il JobDeliverable creato da questo item nasce nature=physical e suggerisce
    # il kind. physical_media_kind: valore allineato a PhysicalAssetKind
    # (lto/hdd/cru/bluray/dvd/case/other). Popolati dal parser da archive_specs,
    # editabili nell'editor item. NULL/False = nessun hint (default digital).
    requires_physical: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    physical_media_kind: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)

    # Freeform per cose non in taxonomy (teste/code/timeline/metadata custom)
    extra_specs: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # AI parsing source
    ai_extracted: Mapped[bool] = mapped_column(Boolean, default=False)
    ai_confidence: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    pending_review: Mapped[bool] = mapped_column(Boolean, default=False)  # true se parser ha aggiunto FK incerte

    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, onupdate=now_utc)

    # v3.5.0-alpha.172.182 — Override naming convention per la singola voce.
    # NULL = eredita dal capitolato, poi dal default tenant (vedi naming_resolver).
    naming_convention: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)

    audio_tracks: Mapped[List["AudioTrackSpec"]] = relationship(
        back_populates="delivery_item", cascade="all, delete-orphan"
    )
    audio_config_preset: Mapped[Optional["AudioConfigPreset"]] = relationship(
        foreign_keys=[audio_config_preset_id]
    )


class AudioTrackSpec(Base):
    """Traccia audio singola richiesta per un DeliveryItem (template/capitolato)
    OPPURE per un JobDeliverable (override per-consegna, α.172.202). Esattamente
    UNO tra delivery_item_id e job_deliverable_id è valorizzato (invariante
    applicativa, validata nel service). Un parent può richiedere N tracce
    simultaneamente (Mix + M&E + Stems + Dialogue)."""
    __tablename__ = "delivery_audio_track_specs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # α.172.202 — reso nullable: una traccia può appartenere a un DeliveryItem
    # (capitolato) o a un JobDeliverable (override planning), non entrambi.
    delivery_item_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("delivery_items.id"), index=True, nullable=True
    )
    job_deliverable_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("job_deliverables.id"), index=True, nullable=True
    )
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    track_label: Mapped[str] = mapped_column(String(120))    # "Mix Theatrical 5.1", "M&E 5.1"

    channel_config_id: Mapped[Optional[int]] = mapped_column(ForeignKey("delivery_audio_channel_configs.id"), nullable=True)
    mix_type_id: Mapped[Optional[int]] = mapped_column(ForeignKey("delivery_audio_mix_types.id"), nullable=True)
    mix_standard_id: Mapped[Optional[int]] = mapped_column(ForeignKey("delivery_mix_standards.id"), nullable=True)
    audio_codec_id: Mapped[Optional[int]] = mapped_column(ForeignKey("delivery_audio_codecs.id"), nullable=True)

    sample_rate_hz: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)  # 48000 / 96000 / 192000
    bit_depth: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)       # 16/24/32

    is_optional: Mapped[bool] = mapped_column(Boolean, default=False)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, onupdate=now_utc)

    delivery_item: Mapped[Optional["DeliveryItem"]] = relationship(
        back_populates="audio_tracks", foreign_keys=[delivery_item_id]
    )
    job_deliverable: Mapped[Optional["JobDeliverable"]] = relationship(
        back_populates="audio_tracks", foreign_keys=[job_deliverable_id]
    )


class AudioConfigPreset(Base):
    """Codice di configurazione audio d'emittente (es. RAI 8T07, 16T09).
    Legato a UN DeliveryTemplate (D4: no riuso cross-template). `track_layout`
    si materializza in AudioTrackSpec concrete sull'item (D2)."""
    __tablename__ = "audio_config_presets"
    __table_args__ = (
        UniqueConstraint("delivery_template_id", "code", name="uq_audio_preset_template_code"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    delivery_template_id: Mapped[int] = mapped_column(
        ForeignKey("delivery_templates.id"), index=True
    )
    code: Mapped[str] = mapped_column(String(40))            # "8T07"
    name: Mapped[str] = mapped_column(String(120))           # "8 tracce: 5.1 + Stereo"
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # [{track_label, channel_config, mix_type, mix_standard, codec, sample_rate, bit_depth}]
    track_layout: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, onupdate=now_utc)

    delivery_template: Mapped["DeliveryTemplate"] = relationship(
        back_populates="audio_config_presets"
    )


# ── LISTINO ──────────────────────────────────────────────────

class PriceCategory(SyncIdentityMixin, UpdatedAtMixin, Base):
    __tablename__ = "price_categories"
    __table_args__ = (UniqueConstraint("tenant_id", "name", name="uq_pricecat_tenant_name"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    name: Mapped[str] = mapped_column(String(100))
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    # v3.5.0-alpha.172.160 — Soft-delete categoria (force-delete soft): l'endpoint
    # delete disattiva la categoria + le sue voci (is_active=False) invece di
    # bloccare quando ci sono voci collegate. Recuperabili riattivando.
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1", index=True)
    items: Mapped[List["PriceItem"]] = relationship(back_populates="category", cascade="all, delete-orphan")


class PriceItem(SyncIdentityMixin, Base):
    __tablename__ = "price_items"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    category_id: Mapped[int] = mapped_column(ForeignKey("price_categories.id"))
    department_id: Mapped[Optional[int]] = mapped_column(ForeignKey("departments.id"), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(255))
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    unit_pre: Mapped[str] = mapped_column(String(20), default="per")
    unit: Mapped[str] = mapped_column(String(20))
    # v3.5.0-alpha.172 Restructure — classificazione semantica unit listino.
    # Derivata da PricelistUnit.nature al matching unit↔unit_code; cacheata
    # qui per evitare JOIN nelle query CR/billing. Default deliverable_qty
    # per back-compat (voci pre-restructure considerate non-time).
    unit_nature: Mapped[DeliverableUnitNature] = mapped_column(
        SAEnum(DeliverableUnitNature), default=DeliverableUnitNature.deliverable_qty,
        server_default="deliverable_qty", index=True,
    )
    price_list: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    price_average: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    price_low: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    hardcosts: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # Fase 1-bis: keywords per matching AI
    # Lista di parole chiave (es. ["dcp", "cinema", "mastering"]) per il
    # matching testo libero → voce listino e per l'import capitolati.
    keywords: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    # v3.5.0-alpha.163 — Voce trasversale: non appartiene a un reparto specifico
    # (es. Production Management, Coordinamento, Overhead progetto). Permette
    # booking assignment cross-department senza filtri rigidi.
    # Se True: dept_id può essere NULL OR un dept "principale" cui imputare CR,
    # MA booking modal NON filtra le risorse per reparto della JCL.
    # additional_department_ids: JSON list per allocazione costi/profitti su N dept
    # in CR (futuro α.164: ripartizione manuale).
    cross_dept: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    additional_department_ids: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)
    # v3.5.0-alpha.172.302 — Deliverable SOLO se marcato (richiesta Matteo):
    # True = consegna (JobDeliverable), False = lavorazione (JobCostLine, a
    # corpo se l'unità non è temporale). NULL = voce pre-flag → regola legacy
    # dall'unità (vedi cost_line_sync.price_item_is_deliverable).
    is_deliverable: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, onupdate=now_utc)
    category: Mapped["PriceCategory"] = relationship(back_populates="items")
    department: Mapped[Optional["Department"]] = relationship(back_populates="price_items")


# v3.5.0-alpha.66.6 — Snapshot del listino (backup/restore).
# Un PricelistSnapshot cristallizza l'intero listino di un tenant (departments
# + categories + items) in un payload JSON versionato. Permette:
#   - backup manuale prima di modifiche aggressive
#   - ripristino con modalità replace o merge
#   - export/import file .json per portabilità tra installazioni
#   - preset built-in (kind=preset) committati in repo
#   - auto-snapshot pre-replace per sicurezza (kind=auto)
class PricelistSnapshotKind(str, enum.Enum):
    manual = "manual"   # creato esplicitamente dall'utente
    auto = "auto"       # auto-snapshot pre-restore o pre-reset
    preset = "preset"   # preset built-in caricato da app/data/pricelist_presets/

class PricelistSnapshot(Base):
    __tablename__ = "pricelist_snapshots"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    name: Mapped[str] = mapped_column(String(255))
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    kind: Mapped[PricelistSnapshotKind] = mapped_column(
        SAEnum(PricelistSnapshotKind), default=PricelistSnapshotKind.manual, index=True
    )
    # Counters denormalizzati per ListView veloce (no parse del payload).
    item_count: Mapped[int] = mapped_column(Integer, default=0)
    category_count: Mapped[int] = mapped_column(Integer, default=0)
    department_count: Mapped[int] = mapped_column(Integer, default=0)
    schema_version: Mapped[str] = mapped_column(String(16), default="1.0")
    source_app_version: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    payload_json: Mapped[dict] = mapped_column(JSON)
    created_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, index=True)
    # Soft-delete (cestino degli snapshot). Recuperabile.
    deleted_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, index=True)


# ── CLIENTE (con arricchimento AI) ───────────────────────────

class Client(SyncIdentityMixin, Base):
    __tablename__ = "clients"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    name: Mapped[str] = mapped_column(String(255), index=True)
    legal_form: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)  # SRL, SPA, ecc.
    
    # Contatti referente
    contact_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    contact_role: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    contact_email: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    contact_phone: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    # v3.5.0-alpha.113 — Email amministrazione/ufficio fatturazione.
    # Usato come destinatario in intestazione fattura (separato dal
    # contact_email del referente commerciale).
    admin_email: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    
    # Dati fiscali
    vat_number: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    tax_code: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    sdi_code: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    pec: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    
    # Sede
    address: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    city: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    country: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    # v3.5.0-alpha.52 — Dati fattura estesi
    zip_code: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    province: Mapped[Optional[str]] = mapped_column(String(4), nullable=True)  # sigla "MI"

    # Informazioni aziendali (arricchite da AI)
    website: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    industry: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    company_size: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    founded_year: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    
    # Filmografia / portfolio (JSON come testo)
    recent_productions: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    
    # Flag arricchimento AI
    ai_enriched: Mapped[bool] = mapped_column(Boolean, default=False)
    ai_enriched_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    ai_sources: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # URL sorgenti
    
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, onupdate=now_utc)
    
    projects: Mapped[List["Project"]] = relationship(back_populates="client", cascade="all, delete-orphan")
    jobs: Mapped[List["Job"]] = relationship(back_populates="client")
    quotes: Mapped[List["Quote"]] = relationship(back_populates="client")
    invoices: Mapped[List["Invoice"]] = relationship(back_populates="client")
    works: Mapped[List["ClientWork"]] = relationship(back_populates="client", cascade="all, delete-orphan")
    acquisitions: Mapped[List["Acquisition"]] = relationship(foreign_keys="Acquisition.client_id", viewonly=True)


# ── FILMOGRAFIA / PORTFOLIO CLIENTE (v3.5.0-alpha.25) ────────
# Tabella separata da `Client.recent_productions` (testo libero AI-generated):
# qui ogni opera è un record strutturato cercabile/filtrabile, popolabile via
# AI con fonti esterne (filmitalia.org, cinema.cultura.gov.it, IMDB, MyMovies)
# o manualmente. Il rapporto N:1 verso Client lascia spazio a future feature
# come cross-link verso Project quando un cliente porta dentro Claqo una
# delle proprie opere come progetto attivo.

class ClientWork(Base):
    __tablename__ = "client_works"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(255), index=True)
    year: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, index=True)
    # Tipo opera: film, serie, documentario, spot, cortometraggio, altro
    kind: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    # Ruolo del cliente nell'opera: produzione, post-produzione, distribuzione,
    # co-produzione, ecc. Free-form per non vincolare la tassonomia.
    our_role: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    director: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    country: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    # Lista JSON di {name, url} delle fonti consultate (filmitalia, cinema.cultura, ...)
    sources_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # v3.5.0-alpha.28 — campi estesi per pagina filmografia dedicata
    synopsis: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    release_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    # JSON {"mibac": bool, "regional": str, "eu": bool, "notes": str}
    funding_public: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # JSON {"director": str, "dop": str, "executive_producer": str,
    #       "editor": str, "sound_design": str, "music": str,
    #       "screenplay": str, "lead_cast": [str, ...]}
    # `director` qui ridondante con il campo top-level: lo manteniamo per
    # avere un blocco compatto da editare insieme.
    cast_crew: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # JSON [{"label": str, "url": str}] — link esterni (trailer, sito,
    # streaming, IMDB extra, rassegna stampa, ecc.). Distinto da `sources`
    # (che è il tracking delle fonti AI consultate).
    external_links: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # JSON [{"name": str, "year": int, "category": str, "won": bool}]
    awards: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Marker provenienza: True se il record è stato proposto dall'AI e
    # confermato dall'utente; False se inserito manualmente.
    ai_imported: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, onupdate=now_utc)
    client: Mapped["Client"] = relationship(back_populates="works")


# ── PROGETTO (NUOVA ENTITÀ) ──────────────────────────────────

# Project con TPN compliance fields (v3.5.0-alpha.70.3)
class Project(SyncIdentityMixin, Base):
    """
    Un progetto è un'opera audiovisiva (film, serie, spot, doc) del cliente.
    Un cliente ha N progetti. Un progetto ha N quotazioni e N job.
    """
    __tablename__ = "projects"
    # v3.5.0-alpha.172.142 — UNIQUE scoped al tenant (era globale `unique=True`
    # sul code → collisione cross-tenant in multi-tenant beta). DB esistenti:
    # eseguire scripts/migrate_tenant_unique.py prima della beta multi-tenant.
    __table_args__ = (
        UniqueConstraint("tenant_id", "code", name="uq_project_tenant_code"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    code: Mapped[str] = mapped_column(String(50), index=True)
    title: Mapped[str] = mapped_column(String(255))
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id"), index=True)  # Sprint 5.D

    # Tipologia progetto
    project_type: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    # feature_film, short_film, series, documentary, spot, music_video, corporate

    # v3.5.0-alpha.172.147 — Numero episodi per progetti di tipo serie.
    # Non-null > 0 = il progetto è una serie. None = non è una serie.
    episodes_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)

    # Dettagli tecnici del progetto
    length_minutes: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    fps: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    shooting_format: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    delivery_format: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    
    # Crew / ruoli chiave
    director: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    producer: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    # α.172.382 (3p) — account manager del progetto (utente Claqo): può essere
    # l'unico a eseguire un passaggio, se così deciso in Impostazioni → Processi.
    account_manager_user_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id"), nullable=True, index=True)
    dop: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    
    # Date chiave
    shoot_start: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    shoot_end: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    post_start: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    delivery_deadline: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    
    status: Mapped[ProjectStatus] = mapped_column(SAEnum(ProjectStatus), default=ProjectStatus.prospect)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, onupdate=now_utc)

    # v3.5.0-alpha.8 — Soft-delete (cestino).
    deleted_at:         Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, index=True)
    deleted_by_user_id: Mapped[Optional[int]]      = mapped_column(ForeignKey("users.id"), nullable=True)

    # v3.5.0-alpha.70.3 — TPN security policy per-progetto.
    # ip_allowlist: JSON con array stringhe CIDR (es. ["1.2.3.0/24","10.0.0.5"]).
    #   Se popolato e DAM access richiesto: l'IP richiedente deve matchare,
    #   altrimenti 403 + log deny. Vuoto/NULL = no restrizione IP.
    # mfa_required: placeholder per α.70.3+ (MFA TOTP), non ancora applicato.
    # min_role_for_access: ruolo minimo richiesto (es. "manager" su progetti
    #   sensibili). Future use.
    ip_allowlist: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)
    mfa_required: Mapped[bool] = mapped_column(Boolean, default=False)
    min_role_for_access: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)

    # v3.5.0-alpha.90 — Periodicità fatturazione (sprint accrual billing).
    # I batch trasmessi/approvati dal cost report restano "in cassetto" e
    # vengono aggregati in una fattura unica al fine periodo. Valori:
    # - monthly         (default): 1 fattura/mese aggregando tutti i batch
    # - quarterly       : 1 fattura/trimestre
    # - milestone       : su milestone consegna (manuale)
    # - on_completion   : 1 fattura unica alla chiusura progetto
    # - custom          : termini pattuiti in fase di quotazione (manuale)
    # Definito in fase di quotazione, modificabile da manager fino alla
    # prima fattura emessa.
    billing_frequency: Mapped[str] = mapped_column(String(20), default="monthly")
    # v3.5.0-alpha.111 — Giorni scadenza fattura dal cliente. Default ereditato
    # da Tenant.payment_terms_default se NULL. Propagato da Quote.billing_terms_days
    # in fase di promotion Quote→Project.
    billing_terms_days: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # v3.5.0-alpha.105 — Storage per-project (TPN compartimentazione stagna).
    # Default = ereditato da Tenant (storage_backend + uploads/t{tid}/).
    # Quando settato: il progetto ha la propria area isolata. Asset.file_path
    # punterà sotto storage_root. fs_scan_paths è una whitelist per-progetto
    # che sovrascrive Tenant.fs_scan_allowed_paths (es. cliente A può
    # scansionare solo /Volumes/ClienteA, cliente B solo /Volumes/ClienteB).
    storage_backend: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    # local | s3 | s3_minio | s3_r2 | s3_wasabi (S3-compatibile via boto3)
    storage_root: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    # Local: path assoluto (es. /Volumes/Claqo/p42/)
    # S3: prefix (es. s3://mybucket/p42/)
    s3_bucket: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    # Solo se storage_backend = s3*. ENV var contiene endpoint+access_key+
    # secret per il bucket. Multi-bucket cross-tenant via singolo set credenziali.
    fs_scan_paths: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)
    # Lista path filesystem locali autorizzati per scan (override tenant-level).
    # v3.5.0-alpha.94 — Markup % sui costi spedizione riaddebitati al cliente.
    # Quando IngestBatch ha shipping_payer=charged_to_client e questo project
    # è il billable, la JCL auto-generata applica:
    #   unit_price = shipping_cost * (1 + shipping_markup_pct/100)
    # Default 15% (decisione Matteo 13 mag). Configurabile in /quotes editor
    # progetto-side per quote-specifico (es. cliente con accordi diversi).
    # 0 = pass-through esatto del costo vettore (no margine).
    shipping_markup_pct: Mapped[float] = mapped_column(Float, nullable=False, default=15.0, server_default="15.0")

    # v3.5.0-alpha.112 — Chiusura finanziaria progetto.
    # Stato indipendente da `status` operativo (Job.status / ProjectStatus).
    # `active` (default) → progetto operativamente vivo; `closed` → emessa
    # fattura di chiusura, lato finanza non si fattura più nulla.
    # Riapertura solo via storno NC TD04 sulla closing invoice.
    finance_status: Mapped[str] = mapped_column(String(20), nullable=False, default="active", server_default="active")
    finance_closed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    finance_closing_invoice_id: Mapped[Optional[int]] = mapped_column(ForeignKey("invoices.id"), nullable=True)

    client: Mapped["Client"] = relationship(back_populates="projects")
    quotes: Mapped[List["Quote"]] = relationship(back_populates="project", cascade="all, delete-orphan")
    jobs: Mapped[List["Job"]] = relationship(back_populates="project")
    milestones: Mapped[List["ProjectMilestone"]] = relationship(
        back_populates="project", cascade="all, delete-orphan",
        order_by="ProjectMilestone.target_date",
    )


# ── PROJECT MILESTONE (v3.5.0-alpha.21) ──────────────────────
#
# Marker di deadline relativo al progetto. NON è un booking (non occupa risorsa,
# non genera ore/costo). È un punto di riferimento temporale: "consegna trailer
# il 15 maggio", "screening cliente il 22 maggio", "DCP master il 30 maggio".
# Visualizzato come linea verticale nella timeline di pianificazione + lista
# nella scheda progetto. Notifica deadline_approaching quando si avvicina.

class ProjectMilestone(Base):
    __tablename__ = "project_milestones"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), index=True)
    title: Mapped[str] = mapped_column(String(255))
    target_date: Mapped[date] = mapped_column(Date, index=True)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Colore opzionale (default = colore tema progetto). Hex senza #.
    color: Mapped[Optional[str]] = mapped_column(String(7), nullable=True)
    # Stato: pending | done | missed (calcolato in UI da target_date vs today
    # quando is_completed=False)
    is_completed: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    created_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)

    project: Mapped["Project"] = relationship(back_populates="milestones")


# ── RISORSE ──────────────────────────────────────────────────

class Resource(SyncIdentityMixin, UpdatedAtMixin, Base):
    __tablename__ = "resources"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    department_id: Mapped[Optional[int]] = mapped_column(ForeignKey("departments.id"), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(255))
    type: Mapped[ResourceType] = mapped_column(SAEnum(ResourceType))
    # Ruolo specifico all'interno del reparto (Colorist, Flame Artist, Mixer, ecc.)
    role: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    daily_rate: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    hourly_rate: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # ── Cost-rate interno (v3.5.0-alpha.66.9) ────────────────────
    # Le tariffe sopra (daily_rate / hourly_rate) sono di VENDITA al cliente.
    # I campi sotto sono di COSTO interno per cost report → hardcost.
    cost_type: Mapped[Optional[ResourceCostType]] = mapped_column(
        SAEnum(ResourceCostType), nullable=True, index=True
    )
    # Per cost_type=employee: calcolo deterministico
    #   internal_cost_hourly = monthly_gross_salary × annual_bonus_months ×
    #                          cost_multiplier_oneri / annual_working_hours
    monthly_gross_salary: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    annual_bonus_months: Mapped[Optional[float]] = mapped_column(Float, nullable=True, default=13.0)
    cost_multiplier_oneri: Mapped[Optional[float]] = mapped_column(Float, nullable=True, default=1.30)
    annual_working_hours: Mapped[Optional[float]] = mapped_column(Float, nullable=True, default=1720.0)
    # Per cost_type=freelance: tariffa oraria PAGATA al freelance
    # (NON la hourly_rate sopra, che è di vendita al cliente).
    freelance_hourly_cost: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # Per cost_type=studio: allocazione oraria della struttura (sala interna).
    # Tariffa fissa decisa dal manager (futuro: derivata via AI da visura).
    studio_hourly_cost: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # Contatti (utili per freelance ma validi anche per sale/attrezzature)
    email: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    phone: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    internal_phone: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    # v3.5.0-alpha.113 — link a fornitore esterno (la P.IVA che emette
    # fatture passive per questa risorsa). Permette il matching automatico
    # delle fatture ricevute con i booking della risorsa nei job.
    supplier_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("suppliers.id"), nullable=True, index=True
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    color: Mapped[str] = mapped_column(String(7), default="#6272f5")
    user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    # Override policy orario lavorativo (NULL = usa il default tenant)
    working_hours_policy_id: Mapped[Optional[int]] = mapped_column(ForeignKey("working_hours_policies.id"), nullable=True)
    # Tag location per festività regionali/locali (α.172.29) — es. "Milano",
    # "Catania". Matchato da Holiday.scope_location.
    location_tag: Mapped[Optional[str]] = mapped_column(String(100), nullable=True, index=True)
    # Override per-resource accrual ferie/ROL (NULL = usa default da WHP)
    annual_leave_days_override: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    monthly_rol_hours_override: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    monthly_permit_hours_override: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    user: Mapped[Optional["User"]] = relationship(back_populates="resources")
    department: Mapped[Optional["Department"]] = relationship(back_populates="resources")
    booking_assignments: Mapped[List["BookingAssignment"]] = relationship(back_populates="resource", cascade="all, delete-orphan")
    unavailabilities: Mapped[List["ResourceUnavailability"]] = relationship(back_populates="resource")
    working_hours_policy: Mapped[Optional["WorkingHoursPolicy"]] = relationship(foreign_keys=[working_hours_policy_id])
    job_assignments: Mapped[List["JobResourceAssignment"]] = relationship(back_populates="resource")
    time_punches: Mapped[List["TimePunch"]] = relationship(back_populates="resource")
    # v3.5.0-alpha.113 — relationship verso fornitore esterno
    supplier: Mapped[Optional["Supplier"]] = relationship(foreign_keys=[supplier_id])

    @property
    def internal_cost_hourly(self) -> Optional[float]:
        """Costo orario aziendale interno per cost report (hardcost ore).
        Derivato dal cost_type. Restituisce None se non configurato.
        """
        ct = self.cost_type
        if ct == ResourceCostType.employee:
            mensile = self.monthly_gross_salary or 0.0
            bonus = self.annual_bonus_months or 13.0
            mult = self.cost_multiplier_oneri or 1.30
            hours = self.annual_working_hours or 1720.0
            if mensile > 0 and hours > 0:
                return round(mensile * bonus * mult / hours, 2)
            return None
        if ct == ResourceCostType.freelance:
            return self.freelance_hourly_cost
        if ct == ResourceCostType.studio:
            return self.studio_hourly_cost
        if ct == ResourceCostType.external:
            # Per external usiamo, in mancanza di altro, hourly_rate (tariffa pagata
            # = tariffa "noleggio" per la sessione, tipicamente coincide con vendita).
            return self.hourly_rate
        return None


# v3.4.50 — Preset di selezione multipla di risorse (es. "Crew base color HDR",
# "Mix audio standard"). Usato dal modal multi-risorsa per caricare in un click
# un set di risorse ricorrenti. Tenant-scoped, condiviso tra utenti dello stesso
# tenant. Visibile a tutti, modificabile solo dal creatore o admin/manager.
class ResourcePreset(Base):
    __tablename__ = "resource_presets"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Lista di Resource.id (JSON). L'ordine viene preservato all'apply.
    resource_ids: Mapped[list] = mapped_column(JSON, default=list)
    created_by: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)


class PlanningResourceView(Base):
    """α.172.300 — Vista risorse salvata per la pianificazione ("solo
    Conforming", "Reparto Color", ...). Applicarla imposta il filtro Risorsa
    della sidebar, quindi vale per tutte le viste di /planning.

    Diverso da ResourcePreset (gruppo di risorse da ASSEGNARE insieme in un
    booking, condiviso da tutto il tenant): qui c'è un proprietario e la vista
    è personale finché non viene condivisa col team (`is_shared`). La può
    modificare/eliminare solo il proprietario o un admin.
    """
    __tablename__ = "planning_resource_views"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    owner_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    name: Mapped[str] = mapped_column(String(80))
    # Lista di Resource.id (JSON).
    resource_ids: Mapped[list] = mapped_column(JSON, default=list)
    is_shared: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, onupdate=now_utc)

    owner = relationship("User", foreign_keys=[owner_user_id])


class UnavailabilityKind(str, enum.Enum):
    vacation = "vacation"        # ferie
    sick = "sick"                # malattia
    holiday = "holiday"          # festività (auto-generata da policy)
    permit_rol = "permit_rol"    # permesso ROL (α.172.29)
    recovery = "recovery"        # ore a recupero (α.172.29)
    other = "other"


class UnavailabilityStatus(str, enum.Enum):
    pending = "pending"        # creata da staff, in attesa di approvazione
    approved = "approved"      # approvata da admin/manager/producer → blocca planning
    rejected = "rejected"      # rifiutata, non blocca


class ResourceUnavailability(SyncIdentityMixin, UpdatedAtMixin, Base):
    __tablename__ = "resource_unavailabilities"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    resource_id: Mapped[int] = mapped_column(ForeignKey("resources.id"))
    start_date: Mapped[date] = mapped_column(Date)
    end_date: Mapped[date] = mapped_column(Date)
    # Intra-day partial (α.172.29): se entrambi NULL → giorno intero.
    # Altrimenti assenza parziale tra start_time e end_time (granularità 15min).
    # `hours_duration` ridondante per query veloce (= computed da start/end).
    start_time: Mapped[Optional[time]] = mapped_column(Time, nullable=True)
    end_time: Mapped[Optional[time]] = mapped_column(Time, nullable=True)
    hours_duration: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    kind: Mapped[UnavailabilityKind] = mapped_column(SAEnum(UnavailabilityKind), default=UnavailabilityKind.vacation)
    reason: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    # Workflow approvazione (v3.4.22 cantiere D)
    status: Mapped[UnavailabilityStatus] = mapped_column(
        SAEnum(UnavailabilityStatus), default=UnavailabilityStatus.approved, index=True,
    )
    requested_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    approved_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    approved_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    rejection_reason: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    resource: Mapped["Resource"] = relationship(back_populates="unavailabilities")

    @property
    def is_partial(self) -> bool:
        """True se assenza intra-giorno (start_time + end_time popolati)."""
        return self.start_time is not None and self.end_time is not None


# ── Festività personalizzate (α.172.29) ─────────────────────────────
# Tabella tenant-scoped per festività custom (locali, ponti aziendali,
# scope per-resource o per-location). Si combina con holidays.IT
# nazionale via flag `Tenant.use_national_holidays`. Logica di
# combinazione in `app.services.holidays_service.get_effective_holidays`.

class HolidayKind(str, enum.Enum):
    local = "local"                      # festività locale (es. patrono cittadino)
    company = "company"                  # ponte aziendale / chiusura aziendale
    national_override = "national_override"  # ridefinisce nome festività nazionale
    exclude = "exclude"                  # esclude festività nazionale dal calendario


class Holiday(Base):
    """Festività personalizzata tenant-scoped (α.172.29, refactor scope α.172.33).

    Scope risolution (α.172.33):
    - scope_policy_id IS NOT NULL → si applica solo a Resource con quella WorkingHoursPolicy
    - scope_policy_id IS NULL → festività tenant-wide (tutte le risorse)

    Legacy fields scope_resource_id/scope_location restano nel modello per
    back-compat ma NON sono più usati nella risoluzione (drop in α.172.34+).
    """
    __tablename__ = "holidays"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    date: Mapped[date] = mapped_column(Date, index=True)
    name: Mapped[str] = mapped_column(String(200))
    kind: Mapped[HolidayKind] = mapped_column(
        SAEnum(HolidayKind), default=HolidayKind.local, index=True,
    )
    # α.172.33 — scope pulito basato su policy CCNL
    scope_policy_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("working_hours_policies.id"), nullable=True, index=True,
    )
    # Legacy (deprecati, NON usati per risoluzione, restano per back-compat)
    scope_resource_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("resources.id"), nullable=True, index=True,
    )
    scope_location: Mapped[Optional[str]] = mapped_column(String(100), nullable=True, index=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    created_by_user_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id"), nullable=True,
    )


# ── ORARIO LAVORATIVO (E3 v3.4.17) ────────────────────────────
# Definisce quando una risorsa è disponibile a essere prenotata.
# Una policy "globale" (is_default=True) per il tenant + override
# per-risorsa via Resource.working_hours_policy_id.

class WorkingHoursPolicy(SyncIdentityMixin, UpdatedAtMixin, Base):
    __tablename__ = "working_hours_policies"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    name: Mapped[str] = mapped_column(String(80))
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    # Mattina (sempre presente)
    morning_start: Mapped[time] = mapped_column(Time)  # es. 09:00
    morning_end: Mapped[time] = mapped_column(Time)    # es. 13:00
    # Pomeriggio (opzionale: NULL = orario continuato senza pausa)
    afternoon_start: Mapped[Optional[time]] = mapped_column(Time, nullable=True)
    afternoon_end: Mapped[Optional[time]] = mapped_column(Time, nullable=True)
    # Giorni lavorativi come bitmask: bit 0 = lun, bit 1 = mar, ..., bit 6 = dom
    # Default 0b0011111 = 31 = lun-ven
    working_days: Mapped[int] = mapped_column(Integer, default=31)
    # Festività auto-importate: paese ISO (es. "IT") o NULL per disabilitare
    holidays_country: Mapped[Optional[str]] = mapped_column(String(8), nullable=True, default="IT")
    # ── Soglie e moltiplicatori straordinari (v3.4.21) ──
    # Oltre questa soglia giornaliera (sommando tutti i punch shift del giorno)
    # le ore eccedenti contano come overtime.
    daily_hours_threshold: Mapped[float] = mapped_column(Float, default=8.0)
    # Limite settimanale: ore extra oltre questa soglia (anche se sotto soglia
    # giornaliera) contano come overtime settimanale.
    weekly_hours_threshold: Mapped[float] = mapped_column(Float, default=40.0)
    # Moltiplicatori applicati alle ore eccedenti per il calcolo del costo.
    overtime_multiplier: Mapped[float] = mapped_column(Float, default=1.25)
    night_multiplier: Mapped[float] = mapped_column(Float, default=1.50)
    sunday_multiplier: Mapped[float] = mapped_column(Float, default=1.50)
    holiday_multiplier: Mapped[float] = mapped_column(Float, default=2.00)
    # v3.5.0-alpha.111.19 — Moltiplicatore ore di permesso ROL (Riduzione
    # Orario di Lavoro). Applicato SOLO al report HR per consulente lavoro,
    # NON al cost report / billing. Default 1.0 = neutro (nessun coefficiente).
    # Standard italiano comune: 1.33 (copre TFR + 13ª/14ª proporzionali +
    # ferie accrual). Facoltativo per contratto.
    permit_multiplier: Mapped[float] = mapped_column(Float, default=1.0)
    # Fascia notturna: ore tra night_start e night_end del giorno dopo
    # ricevono il night_multiplier (anche se non eccedono soglia diurna).
    night_start: Mapped[Optional[time]] = mapped_column(Time, nullable=True, default=time(22, 0))
    night_end: Mapped[Optional[time]] = mapped_column(Time, nullable=True, default=time(6, 0))
    # v3.4.32.2 — Scaglioni overtime per CCNL.
    # JSON list: [{"from_hour": 0, "multiplier": 1.0}, {"from_hour": 2, "multiplier": 1.30}, ...]
    # Interpretazione: ordinato per from_hour. Le ore overtime di una giornata
    # sono distribuite secondo gli scaglioni: ore 0..2 → 1.0 (base), ore 2..4 → 1.30, ...
    # Se NULL, l'engine usa il singolo `overtime_multiplier`. Configurazione
    # tipica per CCNL Cinema Doppiaggio: prime 2 ore al 30%, poi 60%.
    overtime_brackets: Mapped[Optional[list]] = mapped_column(JSON, nullable=True, default=None)
    # Etichetta opzionale del CCNL/preset (es. "Italia base", "CCNL Cinema · Doppiaggio")
    ccnl_label: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    # v3.5.0-alpha.172.29 — Accrual annuale ferie / mensile ROL / mensile permessi.
    # Usati da `compute_leave_balance` per maturate dinamiche. Override per-resource
    # via Resource.annual_leave_days_override / monthly_rol_hours_override /
    # monthly_permit_hours_override. Default IT base: 26gg ferie/anno, 8h ROL/mese,
    # 8h permessi retribuiti/mese. CCNL-dipendente; Matteo definirà i numeri reali.
    annual_leave_days_default: Mapped[float] = mapped_column(Float, default=26.0)
    monthly_rol_hours_accrual: Mapped[float] = mapped_column(Float, default=8.0)
    monthly_permit_hours_accrual: Mapped[float] = mapped_column(Float, default=8.0)
    # Soglia ore lavoro/giorno per conversione gg → h (es. ferie godute = 1gg = 8h).
    # Reuso `daily_hours_threshold` per coerenza (già presente sopra).
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)

    # v3.5.0-alpha.172.40 (Sprint 5.F BLOCCO 6) — JSON shape validation.
    @validates("overtime_brackets")
    def _v_overtime_brackets(self, key, value):
        if value is None:
            return None
        if not isinstance(value, list):
            raise ValueError(
                f"WorkingHoursPolicy.overtime_brackets: list required, got {type(value).__name__}"
            )
        for i, b in enumerate(value):
            if not isinstance(b, dict):
                raise ValueError(
                    f"overtime_brackets[{i}]: dict required with from_hour+multiplier"
                )
            if "from_hour" not in b or "multiplier" not in b:
                raise ValueError(
                    f"overtime_brackets[{i}]: must contain `from_hour` and `multiplier` keys"
                )
            try:
                float(b["from_hour"])
                float(b["multiplier"])
            except (TypeError, ValueError):
                raise ValueError(
                    f"overtime_brackets[{i}]: from_hour and multiplier must be numeric"
                )
        return value


# ── QUOTAZIONE (collegata a Progetto, non più direttamente a Cliente) ──

class Quote(SyncIdentityMixin, UpdatedAtMixin, Base):
    __tablename__ = "quotes"
    # v3.5.0-alpha.172.142 — UNIQUE su `number` ora scoped al tenant (era
    # globale). DB esistenti: scripts/migrate_tenant_unique.py prima della beta.
    __table_args__ = (
        UniqueConstraint("tenant_id", "number", name="uq_quote_tenant_number"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    # v3.5.0-alpha.66.15.0 — tenant_id aggiunto in sprint R1 (audit HIGH #1).
    # default=1 per back-compat single-tenant; backfill auto in _auto_migrate.
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    number: Mapped[str] = mapped_column(String(50), index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)

    # Collegamento: Progetto è primario, Cliente viene dal progetto
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), index=True)  # Sprint 5.D
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id"), index=True)   # denormalized per query veloci  # Sprint 5.D
    
    title: Mapped[str] = mapped_column(String(255))
    status: Mapped[QuoteStatus] = mapped_column(SAEnum(QuoteStatus), default=QuoteStatus.draft)
    # α.172.415 — quotazione a consuntivo fatta solo di extra già nel cost report
    is_extras: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    issue_date: Mapped[date] = mapped_column(Date)
    valid_until: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    
    production_material: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    length_minutes: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    fps: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    delivery_format: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    shooting_days: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    shooting_format: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    
    package_discount: Mapped[float] = mapped_column(Float, default=0.0)
    # Sconti per categoria (raggruppamento dinamico in fase di rendering quotazione).
    # Mappa {nome_categoria: pct_sconto}, dove pct è positivo (es. 0.15 = 15% sconto).
    # Esempio: {"PICTURE": 0.10, "SOUND": 0.05, "Altro": 0.0}
    category_discounts: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    # v3.4.34 — Ordine custom delle categorie (drag&drop in editor).
    # Lista di nomi categoria nell'ordine voluto. Le categorie non listate
    # appaiono dopo nell'ordine naturale (prima riga di una nuova categoria).
    # Esempio: ["PICTURE", "SOUND", "Altro"]
    category_order: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)
    vat_rate: Mapped[float] = mapped_column(Float, default=22.0)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    payment_terms: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # v3.5.0-alpha.111 — Scadenze fatturazione dichiarate in quotazione.
    # billing_frequency: monthly/quarterly/milestone/on_completion/custom (mirror Project).
    # billing_terms_days: giorni scadenza fattura (es. 30/60/90). All'accettazione
    # della quote, questi campi si propagano sul Project di destinazione.
    billing_frequency: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    billing_terms_days: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # v3.5.0-alpha.106 — Clausola ricarico spedizioni esplicita in quote.
    # Default 15% editabile, riflette Project.shipping_markup_pct ma
    # configurabile per quote (es. cliente con accordi diversi).
    # Quando >0 la clausola viene aggiunta automaticamente al PDF/UI come
    # nota nei "Termini di pagamento" o nel blocco condizioni economiche.
    shipping_markup_pct: Mapped[float] = mapped_column(Float, nullable=False, default=15.0, server_default="15.0")
    # v3.5.0-alpha.137 — Multi-currency quote.
    # currency: ISO 4217 (EUR/USD/GBP/...). Default = Tenant.default_currency.
    # fx_rate_to_base: tasso al momento della creazione quote (currency→base).
    #   Es. quote USD con base EUR: fx_rate_to_base = 0.92 (1 USD = 0.92 EUR).
    #   Tutti i subtotal_*/total_* sono memorizzati nella `currency` della quote
    #   (NON convertiti). Conversione a base avviene on-the-fly in report aggregati.
    # fx_rate_fixed_at: timestamp del tasso (snapshot immutabile post-emissione).
    # Quando currency == tenant base, fx_rate_to_base = 1.0.
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="EUR", server_default="EUR")
    fx_rate_to_base: Mapped[float] = mapped_column(Float, nullable=False, default=1.0, server_default="1.0")
    fx_rate_fixed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    # subtotal_gross = somma qty*unit_price*(1+allowance) di tutte le voci, prima di
    # qualsiasi sconto. Mostrato in PDF/UI per visibilità del valore pieno al cliente.
    subtotal_gross: Mapped[float] = mapped_column(Float, default=0.0)
    # subtotal = post-sconti riga + sconti categoria, pre-sconto pacchetto.
    subtotal: Mapped[float] = mapped_column(Float, default=0.0)
    # total_after_discount = post-sconto pacchetto, base imponibile per IVA.
    total_after_discount: Mapped[float] = mapped_column(Float, default=0.0)
    total_with_vat: Mapped[float] = mapped_column(Float, default=0.0)
    # v3.5.0-alpha.172 Restructure — split JCL vs Deliverable per sconti
    # applicati DENTRO ogni sezione (proporzionali). PDF mostra 2 blocchi:
    # "Lavorazioni" + "Consegne" con propri subtotale + sconti.
    # Calcolati da `_recalc_quote` insieme a subtotal_gross.
    subtotal_gross_jcl: Mapped[float] = mapped_column(
        Float, nullable=False, default=0.0, server_default="0"
    )
    subtotal_gross_deliverable: Mapped[float] = mapped_column(
        Float, nullable=False, default=0.0, server_default="0"
    )
    
    # v3.5.0-alpha.77 — Sales pipeline forecast.
    # win_probability_pct: 0..100, override manuale del default-da-status.
    # Default-da-status (vedi `DEFAULT_WIN_PROBABILITY` in quote_forecast.py):
    #   draft=10, sent=30, approved=90, expired=5, rejected=0, superseded=0.
    # expected_close_date: data attesa di firma/incasso (default = issue_date + 30gg
    # se NULL). Usata da forecast mensile cashflow.
    win_probability_pct: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    expected_close_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True, index=True)

    # Tracking AI: se generata da capitolato
    generated_from_deliverables: Mapped[bool] = mapped_column(Boolean, default=False)
    source_document_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    
    # v3.4.39 — Versioning. Una catena di versioni condivide lo stesso "lineage":
    # V1 (root) → V2 (parent_quote_id=V1) → V3 (parent_quote_id=V2). `version` è
    # monotono nella catena. Quando una nuova versione viene approvata e prende il
    # posto della precedente, V_old.status=superseded + V_old.superseded_by_id=V_new.
    parent_quote_id: Mapped[Optional[int]] = mapped_column(ForeignKey("quotes.id"), nullable=True, index=True)
    superseded_by_id: Mapped[Optional[int]] = mapped_column(ForeignKey("quotes.id"), nullable=True, index=True)
    # v3.4.52 — Phantom quote: generata in reverse-flow (booking su progetto senza
    # quote). Stessa struttura di una quote normale (status, lines, total) ma mai
    # inviata al cliente. Visualizzata come anomalia in /finance, può essere
    # promossa a quote di riferimento (toggle is_phantom=False).
    is_phantom: Mapped[bool] = mapped_column(Boolean, default=False)

    # v3.5.0-alpha.171 (Sprint 2 phantom redesign) — Workflow phantom stateful.
    # phantom_status SOLO applicabile se is_phantom=True. NULL per quote normali.
    # Vedi PhantomStatus enum per semantica.
    phantom_status: Mapped[Optional[PhantomStatus]] = mapped_column(
        SAEnum(PhantomStatus), nullable=True, index=True
    )
    # FK alla quote target di un accorpamento (quando phantom_status=merged_into).
    # NULL per phantom standby/promoted o quote non phantom.
    merged_into_quote_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("quotes.id"), nullable=True, index=True
    )

    # v3.5.0-alpha.7 — Soft-delete (cestino).
    # Una Quote con `deleted_at` non NULL è "in cestino": invisibile alla UI
    # principale (filter automatico via SQLAlchemy event listener), ripristinabile
    # da chi ha `restore_trash`, purgata definitivamente dopo retention.
    # Le QuoteLine non hanno il proprio flag: ereditano lo stato dal parent via
    # relationship Quote.lines (il parent eliminato non è caricabile, le righe
    # diventano de facto invisibili).
    deleted_at:         Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, index=True)
    deleted_by_user_id: Mapped[Optional[int]]      = mapped_column(ForeignKey("users.id"), nullable=True)

    project: Mapped["Project"] = relationship(back_populates="quotes")
    client: Mapped["Client"] = relationship(back_populates="quotes")
    lines: Mapped[List["QuoteLine"]] = relationship(back_populates="quote", cascade="all, delete-orphan")
    job: Mapped[Optional["Job"]] = relationship(back_populates="quote", uselist=False)
    parent_quote: Mapped[Optional["Quote"]] = relationship(
        foreign_keys=[parent_quote_id], remote_side=[id], post_update=True)
    superseded_by: Mapped[Optional["Quote"]] = relationship(
        foreign_keys=[superseded_by_id], remote_side=[id], post_update=True)
    merged_into_quote: Mapped[Optional["Quote"]] = relationship(
        foreign_keys=[merged_into_quote_id], remote_side=[id], post_update=True)


class QuoteLine(SyncIdentityMixin, UpdatedAtMixin, Base):
    __tablename__ = "quote_lines"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    quote_id: Mapped[int] = mapped_column(ForeignKey("quotes.id"), index=True)  # Sprint 5.D
    price_item_id: Mapped[Optional[int]] = mapped_column(ForeignKey("price_items.id"), nullable=True, index=True)  # Sprint 5.D
    section: Mapped[str] = mapped_column(String(10), default="A")
    position: Mapped[str] = mapped_column(String(20), default="A.1")
    description: Mapped[str] = mapped_column(String(255))
    detail: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    quantity: Mapped[float] = mapped_column(Float, default=1.0)
    unit: Mapped[str] = mapped_column(String(20), default="day")
    price_level: Mapped[PriceLevel] = mapped_column(SAEnum(PriceLevel), default=PriceLevel.list_price)
    unit_price: Mapped[float] = mapped_column(Float, default=0.0)
    # allowance = mark-up % (positivo aumenta, negativo riduce). Storico, mantenuto.
    allowance: Mapped[float] = mapped_column(Float, default=0.0)
    # line_discount_pct = sconto sulla singola voce, positivo = riduzione.
    # Es. 0.15 = 15% di sconto. Applicato dopo allowance.
    line_discount_pct: Mapped[float] = mapped_column(Float, default=0.0)
    total: Mapped[float] = mapped_column(Float, default=0.0)
    hardcosts: Mapped[float] = mapped_column(Float, default=0.0)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    # Override categoria per il raggruppamento in editor/PDF/export.
    # Se NULL, usa price_item.category. Permette di spostare voci tra categorie
    # senza cambiare la voce listino, e di organizzare voci libere (senza price_item).
    category_override: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    # α.172.415 — extra del cost report coperto dalla riga (solo se Quote.is_extras)
    # e quanto valeva quando è entrato nella quotazione. Vedi services/extras_quote.py.
    extra_jcl_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("job_cost_lines.id", use_alter=True, name="fk_quote_line_extra_jcl"), nullable=True, index=True)
    extra_deliverable_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("job_deliverables.id", use_alter=True, name="fk_quote_line_extra_deliverable"),
        nullable=True, index=True)
    extra_amount: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # Per tracking AI matching (quale voce del capitolato ha generato questa riga)
    source_hint: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # v3.5.0-alpha.172.161 — Link strutturato all'item di capitolato scelto nel
    # picker quote (punto di partenza delle tech specs). Una riga-bucket aggrega
    # N DeliveryItem per voce-listino; questo FK fissa QUALE item rappresenta la
    # riga. Si propaga a JobDeliverable.delivery_item_id al convert quote→job,
    # abilitando i selettori specs strutturati in planning. Nullable: righe libere
    # o bucket multi-item senza scelta restano senza link (selezionabile in modal).
    delivery_item_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("delivery_items.id"), nullable=True, index=True
    )
    # α.172.202 — Link al capitolato (DeliveryTemplate) della riga-bucket,
    # settato SEMPRE dal picker anche per bucket multi-item senza scelta item
    # esplicita. Così il link al capitolato (e l'etichetta) sopravvive al convert
    # quote→job anche quando delivery_item_id resta NULL. Si propaga a
    # JobDeliverable.delivery_template_id. Risolve la perdita di link storica.
    delivery_template_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("delivery_templates.id"), nullable=True, index=True
    )
    # v3.4.39 — Eredità riga-per-riga nelle nuove versioni di quote.
    # Quando una Quote V2 è creata da V1 (new-version), ogni riga di V2 ha
    # parent_line_id = id della riga sorgente in V1. Permette il re-bind preciso
    # dei JobCostLine durante migrate-job, anche se descrizione/quantity cambiano.
    parent_line_id: Mapped[Optional[int]] = mapped_column(ForeignKey("quote_lines.id"), nullable=True, index=True)
    # v3.5.0-alpha.27 — Riga "opzionale": il totale è calcolato ma non sommato
    # nel subtotal/cat_bucket della quote. Mostrato come blocco separato.
    is_optional: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0",
    )
    # v3.5.0-alpha.172.302 — La riga è una consegna? Ereditato dal listino,
    # modificabile (righe libere: default lavorazione). NULL = riga pre-flag →
    # regola legacy (vedi cost_line_sync.line_is_deliverable).
    is_deliverable: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    # v3.5.0-alpha.27 — Etichetta libera per raggruppamento intra-categoria
    # (es. "SKY Originals", "NBCU TechOps", "Beta Film"). Righe consecutive
    # con lo stesso label vengono raggruppate visivamente con header e
    # subtotale di sezione, dentro la categoria.
    section_label: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    # v3.5.0-alpha.64 — Tracciabilità "rimanda al commerciale". Quando una
    # JCL in over/extra viene rimandata via /finance/api/billing/refer-to-sales
    # (α.62) o via /batches/.../refer-to-sales (α.64), la riga [EXTRA] generata
    # punta alla JCL d'origine. Permette badge bidirezionali UI quote↔cost-report
    # e (in futuro) ereditare la catena quando la quote viene promossa a job.
    referred_from_jcl_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("job_cost_lines.id"), nullable=True, index=True
    )
    quote: Mapped["Quote"] = relationship(back_populates="lines")
    price_item: Mapped[Optional["PriceItem"]] = relationship()
    parent_line: Mapped[Optional["QuoteLine"]] = relationship(
        foreign_keys=[parent_line_id], remote_side=[id], post_update=True)
    referred_from_jcl: Mapped[Optional["JobCostLine"]] = relationship(
        foreign_keys=[referred_from_jcl_id])


# v3.5.0-alpha.139 — Termini di acconto definiti nella quote.
# Sostituisce il pattern α.136-138 dove l'acconto nasceva manuale nel cost-report.
# Workflow: definito qui in quote → al converti quote→job genera AdvancePayment
# (status=pending) → amministrazione conferma/emette fattura in /finance.
#
# Esempi:
# - "Acconto 30% all'avvio" → pct=0.30, due_anchor=project_start, due_offset_days=15
# - "SAL 30% a 60gg" → pct=0.30, due_anchor=project_start, due_offset_days=60
# - "Saldo 40% alla consegna" → pct=0.40, due_anchor=milestone, milestone_label="delivery"
#
# Una schedule può essere ALLOCATA opzionalmente a 1+ QuoteLine specifiche
# (via QuoteAdvanceAllocation): "questo acconto copre solo le righe X,Y,Z".
# Se nessuna allocation → acconto copre l'intero progetto pro-quota maturato.
class QuoteAdvanceSchedule(Base):
    __tablename__ = "quote_advance_schedules"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    quote_id: Mapped[int] = mapped_column(ForeignKey("quotes.id", ondelete="CASCADE"), index=True)
    label: Mapped[str] = mapped_column(String(120))
    # pct OR amount_fixed (mutually exclusive — UI valida; non hard constraint DB
    # per flessibilità: amount_fixed può override pct in casi specifici).
    pct: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    amount_fixed: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    due_anchor: Mapped[AdvanceDueAnchor] = mapped_column(
        SAEnum(AdvanceDueAnchor), default=AdvanceDueAnchor.quote_approved
    )
    due_offset_days: Mapped[int] = mapped_column(Integer, default=0)
    # Per due_anchor=specific_date: data assoluta (override calcolo dinamico).
    due_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    # Per due_anchor=milestone (futuro): link a ProjectMilestone.label
    milestone_label: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    quote: Mapped["Quote"] = relationship(foreign_keys=[quote_id])
    allocations: Mapped[List["QuoteAdvanceAllocation"]] = relationship(
        back_populates="schedule", cascade="all, delete-orphan"
    )


# v3.5.0-alpha.139 — Allocazione M:N schedule ↔ quote line.
# Opzionale: se schedule NON ha allocazioni → acconto copre tutto progetto.
# Se schedule ha N allocazioni → acconto copre SOLO quelle righe (per pct sulla riga).
class QuoteAdvanceAllocation(Base):
    __tablename__ = "quote_advance_allocations"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    schedule_id: Mapped[int] = mapped_column(
        ForeignKey("quote_advance_schedules.id", ondelete="CASCADE"), index=True
    )
    quote_line_id: Mapped[int] = mapped_column(
        ForeignKey("quote_lines.id", ondelete="CASCADE"), index=True
    )
    # Quota % della line coperta da questo acconto (0..1). Default 1.0 = copre tutta la riga.
    pct: Mapped[float] = mapped_column(Float, default=1.0)
    schedule: Mapped["QuoteAdvanceSchedule"] = relationship(back_populates="allocations")
    quote_line: Mapped["QuoteLine"] = relationship(foreign_keys=[quote_line_id])
    __table_args__ = (
        UniqueConstraint("schedule_id", "quote_line_id", name="uq_quote_advance_alloc"),
    )


# ── JOB (collegato a Progetto) ───────────────────────────────

class Job(SyncIdentityMixin, UpdatedAtMixin, Base):
    __tablename__ = "jobs"
    # v3.5.0-alpha.172.142 — UNIQUE su `code` ora scoped al tenant (era
    # globale). DB esistenti: scripts/migrate_tenant_unique.py prima della beta.
    __table_args__ = (
        UniqueConstraint("tenant_id", "code", name="uq_job_tenant_code"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    # v3.5.0-alpha.66.15.0 — tenant_id aggiunto in sprint R1 (audit HIGH #1).
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    code: Mapped[str] = mapped_column(String(50), index=True)
    title: Mapped[str] = mapped_column(String(255))
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), index=True)  # Sprint 5.D
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id"), index=True)  # Sprint 5.D
    quote_id: Mapped[Optional[int]] = mapped_column(ForeignKey("quotes.id"), nullable=True, unique=True)
    
    status: Mapped[JobStatus] = mapped_column(SAEnum(JobStatus), default=JobStatus.draft)
    start_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    end_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    budget_quoted: Mapped[float] = mapped_column(Float, default=0.0)
    # v3.5.0-alpha.65 — Pass-through OT al cliente (opt-in per progetto).
    # Quando True, l'engine `compute_assignment_breakdown.weighted_factor`
    # alimenta JCL.quantity_actual (e quindi total_accrued) → l'overtime/notte/
    # domenica/festivo gonfia anche il MATURATO cliente. Default False:
    # comportamento storico (giornate fisiche, OT solo cost-side via
    # `_bookings_hours_cost`). Si abilita su progetti dove il cliente ha
    # accettato addendum di pass-through (rush, urgenze, festivi).
    weighted_revenue: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)

    project: Mapped["Project"] = relationship(back_populates="jobs")
    client: Mapped["Client"] = relationship(back_populates="jobs")
    quote: Mapped[Optional["Quote"]] = relationship(back_populates="job")
    bookings: Mapped[List["Booking"]] = relationship(back_populates="job")
    timesheets: Mapped[List["Timesheet"]] = relationship(back_populates="job")
    invoices: Mapped[List["Invoice"]] = relationship(back_populates="job")
    assets: Mapped[List["Asset"]] = relationship(back_populates="job")
    resource_assignments: Mapped[List["JobResourceAssignment"]] = relationship(
        back_populates="job", cascade="all, delete-orphan")
    cost_lines: Mapped[List["JobCostLine"]] = relationship(back_populates="job", cascade="all, delete-orphan")
    expenses: Mapped[List["Expense"]] = relationship(back_populates="job")


class JobResourceAssignment(Base):
    __tablename__ = "job_resource_assignments"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id"), index=True)
    resource_id: Mapped[int] = mapped_column(ForeignKey("resources.id"), index=True)
    planned_days: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    planned_hours: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    agreed_daily_rate: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    agreed_hourly_rate: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    role_in_project: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    job: Mapped["Job"] = relationship(back_populates="resource_assignments")
    resource: Mapped["Resource"] = relationship(back_populates="job_assignments")


class JobCostLine(SyncIdentityMixin, UpdatedAtMixin, Base):
    __tablename__ = "job_cost_lines"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # v3.5.0-alpha.66.15.0 — tenant_id aggiunto in sprint R1 (audit HIGH #1).
    # Denormalized da job.tenant_id per scope efficiente nel cost-report.
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id"), index=True)  # Sprint 5.D
    quote_line_id: Mapped[Optional[int]] = mapped_column(ForeignKey("quote_lines.id"), nullable=True, index=True)  # Sprint 5.D
    price_item_id: Mapped[Optional[int]] = mapped_column(ForeignKey("price_items.id"), nullable=True, index=True)  # Sprint 5.D
    description: Mapped[str] = mapped_column(String(255))
    quantity_quoted: Mapped[float] = mapped_column(Float, default=0.0)
    quantity_actual: Mapped[float] = mapped_column(Float, default=0.0)
    unit: Mapped[str] = mapped_column(String(20), default="day")
    unit_price: Mapped[float] = mapped_column(Float, default=0.0)
    total_quoted: Mapped[float] = mapped_column(Float, default=0.0)
    total_accrued: Mapped[float] = mapped_column(Float, default=0.0)
    total_expected: Mapped[float] = mapped_column(Float, default=0.0)
    is_billable: Mapped[bool] = mapped_column(Boolean, default=True)
    # v3.5.0-alpha.66.21 — α.67 cost-side risorsa.
    # Somma ore_done × Resource.internal_cost_hourly per ciascun assignment
    # del booking associato. Permette margine reale = total_accrued − total_cost_accrued.
    # Popolato da `recompute_cost_line_actual` insieme a `total_accrued`.
    # 0.0 se nessun assignment ha cost_type configurato (es. tutte freelance senza tariffa).
    # v3.5.0-alpha.115 — Cost STIMATO (rate × ore done teorico).
    total_cost_accrued: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")
    # v3.5.0-alpha.115 — Cost REALE: Σ SupplierInvoice.amount_total delle
    # fatture passive linkate via SupplierInvoice.resource_id a risorse che
    # hanno booking su questa JCL. Permette confronto stimato vs reale:
    # discrepanza = forecast anomaly (sezione finance).
    # 0.0 se nessuna fattura passiva linkata.
    total_cost_external: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")
    # v3.5.0-alpha.115 — Dirty flag per reconcile lazy (perf).
    # Booking-mutate paths settano True; reconcile-all WHERE stale=True ricomputa.
    accrued_stale: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    # v3.5.0-alpha.171.11 — Lavorazione interamente delegata a fornitore esterno.
    # Quando True:
    #   - NO booking interno previsto (no ore, no cost-internal)
    #   - Maturato BINARY: total_accrued = total_quoted SE ≥1 SupplierInvoice attiva
    #     linkata via job_cost_line_id; altrimenti 0
    #   - total_cost_external = Σ SupplierInvoice.amount_total linkate (path lvl1)
    #   - total_cost_accrued = 0 (no ore interne)
    # Default False = comportamento storico (booking-driven).
    external_outsourced: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="0", index=True
    )
    # Lavorazione "extra": aggiunta dopo l'approvazione della quote (es. cliente
    # chiede un upres in più). quote_line_id è NULL per gli extra puri.
    # Una riga ereditata dalla quote può comunque generare extra senza is_extra=True
    # se quantity_actual > quantity_quoted (sforamento monte ore).
    is_extra: Mapped[bool] = mapped_column(Boolean, default=False)
    # v3.5.0-alpha.172.302 — Lavorazione "a corpo" (forfait, conversioni,
    # settimane di girato...): unità non temporale ma NON deliverable. Nessun
    # monte ore: maturato = ore svolte / ore prenotate × quotato (max 100%),
    # costo = ore reali × costo persona/sala/macchina (vedi cost_line_sync).
    is_lump_sum: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    # v3.5.0-alpha.172.404 — Riporto iniziale: quantità già maturata nel vecchio
    # cost report fino a `opening_date` compreso. Le prenotazioni successive si
    # sommano; quelle precedenti restano a calendario e nei costi interni ma non
    # aggiungono quantità. NULL = nessun riporto (solo prenotazioni).
    opening_quantity: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    opening_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    # v3.5.0-alpha.172.405 — Prezzo della quantità oltre il quotato (listino,
    # senza lo sconto di chiusura). NULL = stesso prezzo del quotato.
    overrun_unit_price: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    work_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # v3.5.0-alpha.46 — flow Cost Report ↔ Fatturazione.
    # Stato fatturazione della singola riga: progredisce da `not_billed`
    # (maturato in cost report ma non ancora trasmesso) → `in_batch`
    # (incluso in BillingBatch in approvazione) → `billed` (fattura
    # emessa) → `paid`. Ramo alternativo `lost` se il manager scarta
    # in approvazione. `billed_amount` è l'importo effettivo fatturato
    # (può differire da `total_accrued` se il manager ha modificato
    # l'importo nel batch, il delta finisce in LossEntry).
    billing_status: Mapped[JCLBillingStatus] = mapped_column(
        SAEnum(JCLBillingStatus), default=JCLBillingStatus.not_billed, index=True
    )
    billing_batch_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("billing_batches.id"), nullable=True, index=True
    )
    billed_amount: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    job: Mapped["Job"] = relationship(back_populates="cost_lines")
    # v3.4.33 — relazione opzionale a PriceItem (mancava, causava AttributeError
    # quando il cost_report tentava joinedload(JobCostLine.price_item)).
    price_item: Mapped[Optional["PriceItem"]] = relationship(foreign_keys=[price_item_id])


# ── PLANNING ─────────────────────────────────────────────────

class Booking(SyncIdentityMixin, UpdatedAtMixin, Base):
    """Booking = contenitore di N risorse impegnate sullo stesso job/lavorazione,
    ognuna con il suo intervallo. Le assegnazioni vivono in BookingAssignment.
    `start_datetime`/`end_datetime` sono l'envelope (min/max degli assignments)."""
    __tablename__ = "bookings"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    # job_id nullable: NULL per booking interni (manutenzione, R&D, training)
    job_id: Mapped[Optional[int]] = mapped_column(ForeignKey("jobs.id"), nullable=True, index=True)
    job_cost_line_id: Mapped[Optional[int]] = mapped_column(ForeignKey("job_cost_lines.id"), nullable=True, index=True)
    # v3.5.0-alpha.66.9 — Booking attribuibili a un JobDeliverable specifico.
    # Quando settato, le ore del booking accumulano hardcost interno per il
    # deliverable (ore × Resource.internal_cost_hourly). NULL = booking generico
    # di lavorazione, non legato a un deliverable specifico.
    job_deliverable_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("job_deliverables.id"), nullable=True, index=True
    )
    # Envelope min/max degli assignments. Auto-calcolato dal router al save.
    start_datetime: Mapped[datetime] = mapped_column(DateTime)
    end_datetime: Mapped[datetime] = mapped_column(DateTime)
    status: Mapped[BookingStatus] = mapped_column(SAEnum(BookingStatus), default=BookingStatus.tentative)
    kind: Mapped[BookingKind] = mapped_column(SAEnum(BookingKind), default=BookingKind.project)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # ── Stato unificato (v3.5.0-alpha.66.5) ─────────────────────
    # Campo CANONICO del ciclo di vita del booking. UI mostra solo questo.
    # `status` e `execution_status` sotto restano per back-compat con
    # slice-lock, billing, recompute. Sincronizzati automaticamente via
    # `apply_state_to_booking()` quando state cambia.
    state: Mapped[BookingState] = mapped_column(
        SAEnum(BookingState), default=BookingState.tentative, index=True
    )
    # ── Booking esecutivo (v3.4.32) — DEPRECATED, derivato da state ────
    priority: Mapped[BookingPriority] = mapped_column(
        SAEnum(BookingPriority), default=BookingPriority.normal, index=True
    )
    execution_status: Mapped[BookingExecutionStatus] = mapped_column(
        SAEnum(BookingExecutionStatus), default=BookingExecutionStatus.planned, index=True
    )
    not_done_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Pool not_done: default False = NON entra nei costi del cost report.
    # Manager/producer può flippare a True per far conteggiare comunque le ore.
    count_in_costs: Mapped[bool] = mapped_column(Boolean, default=False)
    overtime_status: Mapped[BookingOvertimeStatus] = mapped_column(
        SAEnum(BookingOvertimeStatus), default=BookingOvertimeStatus.none, index=True
    )
    # Snapshot dell'envelope originale prima di adaptive extend, per supportare
    # revert/split su rifiuto overtime (D1).
    original_end_datetime: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    # v3.5.0-alpha.172.179 — Policy conteggio ore FATTURABILI al cliente quando
    # il booking ha >=2 risorse umane. Default 'max' = comportamento storico
    # (override umana, max tra le persone). NON tocca il costo interno, che
    # somma sempre tutti gli assignment. Vedi cost_line_sync.compute_billable_hours.
    #   max      -> max(ore per risorsa umana)  [default storico]
    #   sum      -> somma delle ore di tutte le umane (lavoro parallelo)
    #   specific -> ore della sola risorsa scelta (billable_hours_resource_id)
    #   manual   -> ore digitate dal producer (billable_hours_manual)
    billable_hours_mode: Mapped[str] = mapped_column(String(16), default="max")
    billable_hours_resource_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("resources.id"), nullable=True
    )
    billable_hours_manual: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    job: Mapped[Optional["Job"]] = relationship(back_populates="bookings")
    cost_line: Mapped[Optional["JobCostLine"]] = relationship()
    assignments: Mapped[List["BookingAssignment"]] = relationship(
        back_populates="booking", cascade="all, delete-orphan", order_by="BookingAssignment.start_datetime"
    )


class BookingAssignment(SyncIdentityMixin, UpdatedAtMixin, Base):
    """N risorse per booking, ognuna con il suo intervallo (può differire dal padre)."""
    __tablename__ = "booking_assignments"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    booking_id: Mapped[int] = mapped_column(ForeignKey("bookings.id", ondelete="CASCADE"), index=True)
    resource_id: Mapped[int] = mapped_column(ForeignKey("resources.id"), index=True)
    start_datetime: Mapped[datetime] = mapped_column(DateTime)
    end_datetime: Mapped[datetime] = mapped_column(DateTime)
    # v3.5.0-alpha.167 — Snapshot tariffa oraria interna al momento create/update
    # dell'assignment. cost_line_sync legge prima questo, fallback Resource.internal_cost_hourly
    # se NULL. Garantisce stabilità storica: cambio rate Resource non rotrocede su
    # assignment già esistenti (= match fatture passive + cashflow storici preservati).
    cost_rate_snap: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # v3.5.0-alpha.172.147 — Risposta staff all'assegnazione (mobile PWA accetta/rifiuta).
    # NULL = nessuna risposta ancora; "accepted" / "rejected" dopo azione staff.
    response_status: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    booking: Mapped["Booking"] = relationship(back_populates="assignments")
    resource: Mapped["Resource"] = relationship(back_populates="booking_assignments")


class BookingChange(Base):
    """Audit log delle modifiche ai booking (E5 v3.4.19).
    `kind` = create/update/delete/restore. `payload` = JSON snapshot di cosa è cambiato."""
    __tablename__ = "booking_changes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    booking_id: Mapped[int] = mapped_column(ForeignKey("bookings.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    kind: Mapped[str] = mapped_column(String(16))  # create/update/delete/restore/assignment_*
    summary: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    payload: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, index=True)


# ── TIMBRATURE / PRESENZE (HR) ─────────────────────────────────
# Dominio separato dal Booking: il booking esprime un'intenzione di pianificazione
# (chi sarà su quale job e quando), il TimePunch registra una presenza effettiva
# (chi è stato a lavoro e per quanto). Tutte le risorse umane (interne + freelance)
# rendicontano qui. Lavorare su un job = TimePunch con kind=shift e job_id valorizzato.

class TimePunch(SyncIdentityMixin, UpdatedAtMixin, Base):
    __tablename__ = "time_punches"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    resource_id: Mapped[int] = mapped_column(ForeignKey("resources.id"), index=True)
    # Job opzionale: solo per kind=shift quando si lavora su un progetto specifico.
    job_id: Mapped[Optional[int]] = mapped_column(ForeignKey("jobs.id"), nullable=True, index=True)
    # Riferimento alla lavorazione specifica: permette di consuntivare ore reali
    # contro il monte ore di una specifica JobCostLine (extra calcolato per riga).
    job_cost_line_id: Mapped[Optional[int]] = mapped_column(ForeignKey("job_cost_lines.id"), nullable=True, index=True)
    start_datetime: Mapped[datetime] = mapped_column(DateTime)
    # end_datetime nullable = "in corso" (timbratura ingresso senza ancora uscita).
    end_datetime: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    kind: Mapped[PunchKind] = mapped_column(SAEnum(PunchKind), default=PunchKind.shift)
    # Pausa pranzo (minuti) sottratta al totale ore lavorate del shift.
    # Default 60 min, opzioni 0..240 a step 15 nel modal. Solo per kind=shift.
    break_minutes: Mapped[int] = mapped_column(Integer, default=0)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Chi ha registrato la timbratura (manager/HR per freelance senza login).
    created_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    resource: Mapped["Resource"] = relationship(back_populates="time_punches")
    job: Mapped[Optional["Job"]] = relationship()
    cost_line: Mapped[Optional["JobCostLine"]] = relationship()


# ── TIMESHEET & SPESE ────────────────────────────────────────

class Timesheet(SyncIdentityMixin, UpdatedAtMixin, Base):
    __tablename__ = "timesheets"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id"))
    cost_line_id: Mapped[Optional[int]] = mapped_column(ForeignKey("job_cost_lines.id"), nullable=True)
    work_date: Mapped[date] = mapped_column(Date)
    hours: Mapped[float] = mapped_column(Float)
    hourly_rate: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    is_billable: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    user: Mapped["User"] = relationship(back_populates="timesheets")
    job: Mapped["Job"] = relationship(back_populates="timesheets")


class Expense(Base):
    __tablename__ = "expenses"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id"))
    description: Mapped[str] = mapped_column(String(255))
    amount: Mapped[float] = mapped_column(Float)
    expense_date: Mapped[date] = mapped_column(Date)
    category: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    is_billable: Mapped[bool] = mapped_column(Boolean, default=True)
    receipt_path: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    job: Mapped["Job"] = relationship(back_populates="expenses")


# ── FORNITORI / FATTURE PASSIVE (v3.5.0-alpha.68) ────────────
# Modulo nuovo per tracciare commesse esterne / freelance fatturati
# direttamente al tenant (non risorse interne). Punto 6 della roadmap
# billing α.65+. SupplierInvoice è "passiva" (in entrata, costo per
# il tenant) → contribuisce al cost report come hardcost esterno e al
# cashflow come outflow.

class SupplierInvoiceStatus(str, enum.Enum):
    """Stato pagamento fattura passiva (visto dal tenant pagatore)."""
    unpaid = "unpaid"       # ricevuta, non ancora pagata
    partial = "partial"     # pagata parzialmente (amount_paid > 0 ma < total)
    paid = "paid"           # saldata
    cancelled = "cancelled" # annullata (storno o errore)


class Supplier(SyncIdentityMixin, UpdatedAtMixin, Base):
    """Anagrafica fornitore/commessa esterna. Soft-delete via deleted_at."""
    __tablename__ = "suppliers"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    name: Mapped[str] = mapped_column(String(255), index=True)
    vat_number: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    tax_code: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    contact_email: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    contact_phone: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    address: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    iban: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    default_payment_terms_days: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    deleted_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, index=True)
    invoices: Mapped[List["SupplierInvoice"]] = relationship(
        back_populates="supplier", cascade="all, delete-orphan"
    )


class SupplierInvoice(SyncIdentityMixin, UpdatedAtMixin, Base):
    """Fattura passiva ricevuta da un fornitore. Può essere associata a
    project (più granulare) o direttamente a job o job_cost_line.

    `amount_total = amount_net + amount_vat`. `amount_paid` denormalizzato
    per query veloci (= Σ payments.amount). `payment_status` derivato
    canonico: unpaid|partial|paid|cancelled.

    v3.5.0-alpha.68.2 — pagamenti storicizzati in SupplierInvoicePayment
    (analogia con InvoicePayment). `payment_date` resta come "ultima
    data di saldo" per back-compat/UX, ma la fonte verità è la tabella
    payments per il cashflow."""
    __tablename__ = "supplier_invoices"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    supplier_id: Mapped[int] = mapped_column(ForeignKey("suppliers.id"), index=True)
    number: Mapped[str] = mapped_column(String(80), index=True)
    issue_date: Mapped[date] = mapped_column(Date, index=True)
    due_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True, index=True)
    payment_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    project_id: Mapped[Optional[int]] = mapped_column(ForeignKey("projects.id"), nullable=True, index=True)
    job_id: Mapped[Optional[int]] = mapped_column(ForeignKey("jobs.id"), nullable=True, index=True)
    job_cost_line_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("job_cost_lines.id"), nullable=True, index=True
    )
    # v3.5.0-alpha.113 — link a risorsa esterna (freelance/studio/equipment).
    # Permette di marcare la fattura passiva come "costo di QUESTA risorsa",
    # così il match con i booking del job genera la quadratura preventivo/
    # consuntivo costo-side. Opzionale.
    resource_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("resources.id"), nullable=True, index=True
    )
    amount_net: Mapped[float] = mapped_column(Float, default=0.0)
    vat_rate: Mapped[float] = mapped_column(Float, default=22.0)
    amount_vat: Mapped[float] = mapped_column(Float, default=0.0)
    amount_total: Mapped[float] = mapped_column(Float, default=0.0)
    currency: Mapped[str] = mapped_column(String(3), default="EUR")
    payment_status: Mapped[SupplierInvoiceStatus] = mapped_column(
        SAEnum(SupplierInvoiceStatus), default=SupplierInvoiceStatus.unpaid, index=True
    )
    amount_paid: Mapped[float] = mapped_column(Float, default=0.0)
    attachment_path: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    deleted_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, index=True)
    supplier: Mapped["Supplier"] = relationship(back_populates="invoices")
    # v3.5.0-alpha.113 — relationship per joinedload in lista
    project: Mapped[Optional["Project"]] = relationship(foreign_keys=[project_id])
    job: Mapped[Optional["Job"]] = relationship(foreign_keys=[job_id])
    resource: Mapped[Optional["Resource"]] = relationship(foreign_keys=[resource_id])
    payments: Mapped[List["SupplierInvoicePayment"]] = relationship(
        back_populates="invoice", cascade="all, delete-orphan"
    )


class SupplierInvoicePayment(Base):
    """Pagamento (anche parziale) verso un fornitore (v3.5.0-alpha.68.2).
    Analogia esatta con InvoicePayment. amount_paid sull'invoice è
    denormalizzato; fonte verità sono i payments."""
    __tablename__ = "supplier_invoice_payments"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    supplier_invoice_id: Mapped[int] = mapped_column(
        ForeignKey("supplier_invoices.id"), index=True
    )
    amount: Mapped[float] = mapped_column(Float)
    payment_date: Mapped[date] = mapped_column(Date, index=True)
    method: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    reference: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    recorded_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    invoice: Mapped["SupplierInvoice"] = relationship(back_populates="payments")


# ── FATTURE ──────────────────────────────────────────────────

class Invoice(SyncIdentityMixin, UpdatedAtMixin, Base):
    __tablename__ = "invoices"
    # v3.5.0-alpha.172.37 (Sprint 3.E BLOCCO 4) — multi-tenant: UNIQUE su
    # (tenant_id, number) invece di solo number. Pre-α.172.37 due tenant
    # con stesso numero fattura "2026-00001" collidevano a livello DB.
    # `tenant_id` denormalizzato da Client.tenant_id, popolato da
    # _auto_migrate_columns + sempre settato a creazione.
    # NB: il vecchio UNIQUE su `number` sopravvive su DB pre-α.172.37 fino a
    # rebuild table (Sprint 5 roadmap). Idempotenza: composite UNIQUE
    # convive col legacy.
    __table_args__ = (
        UniqueConstraint("tenant_id", "number", name="uq_invoice_tenant_number"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(
        ForeignKey("tenants.id"), default=1, index=True
    )
    number: Mapped[str] = mapped_column(String(50))
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id"), index=True)  # Sprint 5.D
    job_id: Mapped[Optional[int]] = mapped_column(ForeignKey("jobs.id"), nullable=True, index=True)  # Sprint 5.D
    quote_id: Mapped[Optional[int]] = mapped_column(ForeignKey("quotes.id"), nullable=True, index=True)  # Sprint 5.D
    status: Mapped[InvoiceStatus] = mapped_column(SAEnum(InvoiceStatus), default=InvoiceStatus.draft)
    issue_date: Mapped[date] = mapped_column(Date)
    due_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    subtotal: Mapped[float] = mapped_column(Float, default=0.0)
    vat_rate: Mapped[float] = mapped_column(Float, default=22.0)
    total: Mapped[float] = mapped_column(Float, default=0.0)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    # v3.5.0-alpha.52 — Tipo documento + condizioni pagamento + IBAN snapshot
    doc_type: Mapped[str] = mapped_column(String(8), default="TD01")          # TD01=fattura ord, TD04=NC, TD06=parcella
    payment_method: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    payment_terms_days: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    iban_snapshot: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    # Snapshot fiscali cliente (cessionario) al momento dell'emissione — immutabili
    client_legal_name_snap: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    client_vat_snap: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    client_tax_code_snap: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    client_pec_snap: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    client_sdi_snap: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    # v3.5.0-alpha.113 — Email amministrazione cliente snapshot
    client_admin_email_snap: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    client_address_snap: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    client_zip_snap: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    client_city_snap: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    client_province_snap: Mapped[Optional[str]] = mapped_column(String(4), nullable=True)
    client_country_snap: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    # Snapshot fiscali tenant (cedente) al momento dell'emissione
    tenant_legal_name_snap: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    tenant_vat_snap: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    tenant_tax_code_snap: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    tenant_address_snap: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    tenant_email_snap: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    tenant_phone_snap: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    tenant_iban_snap: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    tenant_sdi_snap: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    tenant_rea_snap: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    tenant_fiscal_capital_snap: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    tenant_fiscal_regime_snap: Mapped[Optional[str]] = mapped_column(String(8), nullable=True)
    # v3.5.0-alpha.66.20 — pagamenti denormalizzati
    amount_paid: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")
    # v3.5.0-alpha.172 (currency Task 9) — Valuta di esposizione + tasso congelato.
    # Gli importi (subtotal/total/lines) restano SEMPRE in valuta BASE (EUR).
    # `currency` è la valuta di DISPLAY/PDF (eredita dalla quote se derivata).
    # All'emissione si congela il tasso BCE della data di emissione su
    # `fx_rate_to_base` (= quanti base per 1 unità `currency`) + timestamp in
    # `fx_rate_fixed_at`. Conversione legale art. 13 c.4 DPR 633/72.
    # Quando currency == base: fx_rate_to_base = 1.0 (nessuna chiamata di rete).
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="EUR", server_default="EUR")
    fx_rate_to_base: Mapped[float] = mapped_column(Float, nullable=False, default=1.0, server_default="1.0")
    fx_rate_fixed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    # v3.5.0-alpha.112 — Fattura di chiusura progetto.
    # Quando True, è l'ultima fattura del Project: il PDF include sezione
    # riepilogo di tutte le fatture precedenti del progetto. L'emissione
    # marca Project.finance_status='closed'. Storno via NC TD04 → riapre.
    is_closing: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0", nullable=False)
    closing_project_id: Mapped[Optional[int]] = mapped_column(ForeignKey("projects.id"), nullable=True)
    # v3.5.0-alpha.136 — Tipologia funzionale invoice (regular/advance/balance).
    # Ortogonale a doc_type SDI. advance crea AdvancePayment ledger.
    kind: Mapped[InvoiceKind] = mapped_column(
        SAEnum(InvoiceKind), default=InvoiceKind.regular, server_default="regular", index=True
    )
    # v3.5.0-alpha.136 — Project link diretto (acconti su progetto multi-job).
    # Distinto da job_id (che può essere NULL per acconti project-level).
    # Usato anche per fatture aggregate cross-job nello stesso progetto.
    project_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("projects.id"), nullable=True, index=True
    )
    client: Mapped["Client"] = relationship(back_populates="invoices")
    job: Mapped[Optional["Job"]] = relationship(back_populates="invoices")
    lines: Mapped[List["InvoiceLine"]] = relationship(back_populates="invoice", cascade="all, delete-orphan")
    payments: Mapped[List["InvoicePayment"]] = relationship(back_populates="invoice", cascade="all, delete-orphan")


class InvoiceLine(SyncIdentityMixin, UpdatedAtMixin, Base):
    __tablename__ = "invoice_lines"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("invoices.id"), index=True)  # Sprint 5.D
    description: Mapped[str] = mapped_column(String(255))
    quantity: Mapped[float] = mapped_column(Float, default=1.0)
    unit_price: Mapped[float] = mapped_column(Float)
    total: Mapped[float] = mapped_column(Float)
    # v3.5.0-alpha.52 — IVA per riga + sconto % per riga
    vat_rate: Mapped[float] = mapped_column(Float, default=22.0)
    discount_pct: Mapped[float] = mapped_column(Float, default=0.0)
    invoice: Mapped["Invoice"] = relationship(back_populates="lines")


# ── Pagamenti fattura (v3.5.0-alpha.66.20) ────────────────────
# Sblocca cashflow revenue-side: una fattura può ricevere uno o più
# pagamenti parziali (es. acconto + saldo). amount_paid sull'Invoice è
# denormalizzato per query veloci, fonte verità sono i pagamenti.
class InvoicePayment(Base):
    __tablename__ = "invoice_payments"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("invoices.id"), index=True)
    amount: Mapped[float] = mapped_column(Float)
    payment_date: Mapped[date] = mapped_column(Date, index=True)
    # Metodo libero (bonifico/cassa/carta/assegno/altro) — string, no enum:
    # i metodi cambiano per paese/banca, vogliamo flessibilità senza migrazione.
    method: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Riferimento bancario / TRN (per riconciliazione futura con estratto conto)
    reference: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    recorded_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    invoice: Mapped["Invoice"] = relationship(back_populates="payments")


# v3.5.0-alpha.136 — Ledger acconti progetto.
# Pattern B della decision tree α.135 findings (Shadow Stagione 3).
#
# Semantica: acconto = cassa anticipata + obbligazione di lavoro futura.
# NON è revenue maturato. Il revenue maturato resta sui JCL via batch billing.
# Acconto è ledger separato che si scompute progressivamente nelle fatture
# batch successive (SAL) e nella closing invoice.
#
# Workflow:
#   1. Utente "Crea acconto" su progetto → Invoice(kind=advance, project_id=X)
#      + AdvancePayment(amount=full, balance_remaining=full, status=open).
#   2. Cliente paga acconto → InvoicePayment normale → cassa entrata.
#   3. Mesi successivi, manager emette batch SAL/saldo → in fase emit_invoice
#      sceglie quali AdvancePayment open scomputare e quanto.
#      → AdvancePaymentConsumption registra il delta + riduce balance_remaining.
#      → Nuova Invoice ha InvoiceLine "Scomputo acconto" con importo negativo.
#   4. Quando balance_remaining=0 → status=consumed.
#   5. Closing invoice: auto-scompute residuo aperto del progetto.
#
# Invariante: Σ AdvancePaymentConsumption.amount_consumed ≤ AdvancePayment.amount.
# Invariante: balance_remaining = amount − Σ consumptions.amount_consumed.
class AdvancePayment(Base):
    __tablename__ = "advance_payments"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), index=True)
    # v3.5.0-alpha.144 — invoice_id NULLABLE: AP nasce in stato pending al
    # converti quote→job (senza invoice). Invoice creata in α.141+ workflow
    # quando admin emette fattura acconto. Per AP pre-α.144 (α.136) resta univocità.
    invoice_id: Mapped[Optional[int]] = mapped_column(ForeignKey("invoices.id"), nullable=True, index=True)
    # α.172.411 — intestatario, quando non c'è una fattura di Claqo da cui leggerlo.
    client_id: Mapped[Optional[int]] = mapped_column(ForeignKey("clients.id"), nullable=True)
    # Quanto è stato incassato, IVA esclusa, se la fattura è fuori da Claqo. NULL = non indicato.
    outside_paid: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # α.172.413 — data della fattura fatta fuori da Claqo. NULL = si stima dal momento raggiunto.
    outside_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    # Importo imponibile dell'acconto (= Invoice.subtotal della invoice advance).
    # Snapshot al momento creazione: cambi successivi a Invoice NON propagano qui.
    amount: Mapped[float] = mapped_column(Float, default=0.0)
    # Residuo scomputabile. Decresce a ogni AdvancePaymentConsumption.
    # Quando = 0 → status=consumed. Cache: ricalcolabile da consumptions.
    balance_remaining: Mapped[float] = mapped_column(Float, default=0.0)
    status: Mapped[AdvancePaymentStatus] = mapped_column(
        SAEnum(AdvancePaymentStatus), default=AdvancePaymentStatus.open, index=True
    )
    # v3.5.0-alpha.144 — FK al QuoteAdvanceSchedule da cui è stato materializzato
    # (NULL per AP creati manualmente α.136). Permette tracking origine + dedup.
    quote_advance_schedule_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("quote_advance_schedules.id"), nullable=True, index=True
    )
    # v3.5.0-alpha.144 — Data scadenza prevista (computata da anchor+offset al
    # materialize quote→job). NULL = no scadenza (es. milestone non risolta).
    scheduled_due_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    label: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    project: Mapped["Project"] = relationship(foreign_keys=[project_id])
    invoice: Mapped[Optional["Invoice"]] = relationship(foreign_keys=[invoice_id])
    consumptions: Mapped[List["AdvancePaymentConsumption"]] = relationship(
        back_populates="advance_payment", cascade="all, delete-orphan"
    )
    # v3.5.0-alpha.144 — Allocazioni AP→JCL (M:N) per "fill mode" cost report.
    allocations: Mapped[List["AdvancePaymentAllocation"]] = relationship(
        back_populates="advance_payment", cascade="all, delete-orphan"
    )


# v3.5.0-alpha.144 — Allocazione M:N AP↔JobCostLine.
# Generata al materialize_schedules (converti quote→job) copiando da
# QuoteAdvanceAllocation: per ogni allocation alla QuoteLine sorgente, risolve
# la JobCostLine corrispondente (mapping JCL.quote_line_id == QuoteLine.id).
# Permette al cost report "fill mode" di mostrare "Coperto da acconto: €X"
# per ogni JCL (Σ AP_allocation.amount per JCL).
# v3.5.0-alpha.166 — Semantica chiarita:
# - `amount` è AUTORITATIVO (cifra coperta dall'AP su questa JCL, EUR).
# - `pct` è DERIVATO = amount / AP.amount (display, 0..1). Listener auto-sync
#   in app/services/advance_alloc_listener.py mantiene pct allineato a amount.
# - Vincoli applicativi: 0 ≤ amount ≤ JCL.total_quoted (no over-coverage),
#   Σ amount per AP ≤ AP.amount (no over-alloc dell'acconto).
# - Pre-α.166 (bug): amount era calcolato come AP.amount × pct con pct
#   default 1.0 per ogni allocation → N×AP.amount allocato, semantica
#   incoerente con la definizione del campo.
# - `sort_order` introdotto α.166 per preset "fill_sequential" (riempi voci
#   nell'ordine UI fino a coprire AP.amount, ultima parziale).
class AdvancePaymentAllocation(Base):
    __tablename__ = "advance_payment_allocations"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    advance_payment_id: Mapped[int] = mapped_column(
        ForeignKey("advance_payments.id", ondelete="CASCADE"), index=True
    )
    job_cost_line_id: Mapped[int] = mapped_column(
        ForeignKey("job_cost_lines.id", ondelete="CASCADE"), index=True
    )
    # Importo coperto dall'AP su questa JCL (EUR, autoritativo).
    amount: Mapped[float] = mapped_column(Float, default=0.0)
    # Quota derivata = amount / AP.amount (display only, nullable per back-compat).
    # Listener sincronizza dopo insert/update di amount.
    pct: Mapped[Optional[float]] = mapped_column(Float, default=0.0, nullable=True)
    # Ordine per preset "fill_sequential" (NULL = ordina per id ASC).
    sort_order: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    advance_payment: Mapped["AdvancePayment"] = relationship(back_populates="allocations")
    job_cost_line: Mapped["JobCostLine"] = relationship(foreign_keys=[job_cost_line_id])
    __table_args__ = (
        UniqueConstraint("advance_payment_id", "job_cost_line_id", name="uq_ap_alloc"),
    )


# v3.5.0-alpha.137 — Cache tassi di cambio (FX rate).
# Provider primario: Frankfurter (api.frankfurter.app), BCE-based, free, no key.
# Cache locale per ridurre chiamate (TTL default 1h, refresh on-demand via API).
# Coppia FROM→TO univoca: 1 row per coppia, update in place al refresh.
# v3.5.0-alpha.152 — OAuth token storage per user×provider.
# Provider supportati: google (Gmail+Drive), microsoft (Outlook+OneDrive).
# Stessi scope possono essere richiesti separatamente per ogni servizio
# all'authorize URL del provider.
#
# access_token: storage in chiaro (ha TTL breve ~1h, mitigato).
# refresh_token: cifrato via Fernet AI_KEY_ENCRYPTION_KEY (riuso α.137).
# Idempotenza: 1 token per (user_id, provider) — UniqueConstraint.
# v3.5.0-alpha.155 — Portali consegne broadcaster (Netflix/Amazon/A24/Sky/...).
# Configurazione + tracking upload automatici.
#
# api_type:
# - api: portale supporta upload via API REST (token-based)
# - web: solo UI web (richiede RPA/Playwright in futuro)
# - manual: upload manuale, Claqo traccia solo lo stato (no automation)
#
# auth_config: JSON cifrato (Fernet AI_KEY_ENCRYPTION_KEY) con token/credenziali.
# Schema flessibile per accomodare auth diverse (token bearer, basic, oauth, ftp).
class DeliveryPortalApiType(str, enum.Enum):
    api = "api"
    web = "web"
    manual = "manual"


class DeliveryUploadStatus(str, enum.Enum):
    pending = "pending"
    uploading = "uploading"
    done = "done"
    failed = "failed"
    cancelled = "cancelled"


class DeliveryPortal(Base):
    __tablename__ = "delivery_portals"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    code: Mapped[str] = mapped_column(String(40), index=True)
    name: Mapped[str] = mapped_column(String(255))
    broadcaster: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    api_type: Mapped[DeliveryPortalApiType] = mapped_column(
        SAEnum(DeliveryPortalApiType), default=DeliveryPortalApiType.manual
    )
    base_url: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    # JSON con credenziali — Fernet cifrato a livello applicativo (encrypt prima di save)
    auth_config_enc: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Provider plugin key (es. 'generic_http', 'netflix_aspera', 'amazon_s3').
    # Risolto da app/services/delivery_portals.py PROVIDERS dict.
    plugin_key: Mapped[str] = mapped_column(String(60), default="generic_http")
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    __table_args__ = (
        UniqueConstraint("tenant_id", "code", name="uq_delivery_portal_code"),
    )


class DeliveryUpload(Base):
    __tablename__ = "delivery_uploads"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    portal_id: Mapped[int] = mapped_column(ForeignKey("delivery_portals.id"), index=True)
    project_id: Mapped[Optional[int]] = mapped_column(ForeignKey("projects.id"), nullable=True, index=True)
    job_deliverable_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("job_deliverables.id"), nullable=True, index=True
    )
    asset_id: Mapped[Optional[int]] = mapped_column(ForeignKey("assets.id"), nullable=True)
    physical_asset_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("physical_assets.id"), nullable=True
    )
    file_path: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    upload_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    status: Mapped[DeliveryUploadStatus] = mapped_column(
        SAEnum(DeliveryUploadStatus), default=DeliveryUploadStatus.pending, index=True
    )
    progress_pct: Mapped[float] = mapped_column(Float, default=0.0)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    submitted_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    portal: Mapped["DeliveryPortal"] = relationship(foreign_keys=[portal_id])


class UserOAuthToken(Base):
    __tablename__ = "user_oauth_tokens"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    provider: Mapped[str] = mapped_column(String(40), index=True)  # 'google', 'microsoft'
    access_token: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    refresh_token_enc: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    scopes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    account_email: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    # Fase A (2026-07-04) — preferenze sync calendario (usate in Fase C)
    auto_sync_calendar: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    claqo_calendar_id: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    __table_args__ = (
        UniqueConstraint("user_id", "provider", name="uq_user_oauth_provider"),
    )


class FXRate(Base):
    __tablename__ = "fx_rates"
    # v3.5.0-alpha.172.40 (Sprint 5.C BLOCCO 6) — tenant_id per evitare
    # leak FX di tenant tra organizzazioni (audit BLOCCO 6).
    # UNIQUE composito su (tenant_id, from, to) invece di globale.
    __table_args__ = (
        UniqueConstraint("tenant_id", "from_currency", "to_currency", name="uq_fx_tenant_pair"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    from_currency: Mapped[str] = mapped_column(String(3), index=True)
    to_currency: Mapped[str] = mapped_column(String(3), index=True)
    rate: Mapped[float] = mapped_column(Float)
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, index=True)
    provider: Mapped[str] = mapped_column(String(40), default="frankfurter")


class AdvancePaymentConsumption(Base):
    """Scomputo di un acconto in una fattura batch successiva.
    Generato in emit_invoice (batch) quando manager seleziona acconto da scomputare,
    oppure in emit_closing_invoice (auto-scompute residuo)."""
    __tablename__ = "advance_payment_consumptions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    advance_payment_id: Mapped[int] = mapped_column(
        ForeignKey("advance_payments.id", ondelete="CASCADE"), index=True
    )
    # Fattura che ha consumato l'acconto (creata dal batch o closing).
    # Una invoice può consumare N acconti diversi (es. SAL scompute 2 acconti).
    invoice_id: Mapped[int] = mapped_column(ForeignKey("invoices.id"), index=True)
    # Batch che ha generato la invoice (opzionale: closing invoice non ha batch).
    billing_batch_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("billing_batches.id"), nullable=True, index=True
    )
    # Importo scomputato (positivo). InvoiceLine corrispondente ha total negativo.
    amount_consumed: Mapped[float] = mapped_column(Float, default=0.0)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    advance_payment: Mapped["AdvancePayment"] = relationship(back_populates="consumptions")
    invoice: Mapped["Invoice"] = relationship(foreign_keys=[invoice_id])


# ── Cost report → Billing flow (v3.5.0-alpha.46) ──────────────
# Workflow: il Cost Report aggrega le JobCostLine maturate (ore done × tariffa)
# di un periodo (mese tipico, oppure extra). Producer/admin "trasmette" a
# fatturazione → si crea un BillingBatch in stato draft con snapshot delle
# righe (BillingBatchLine). Il manager rivede in /finance, eventualmente
# modifica gli importi → ogni riduzione genera una LossEntry tracciata.
# Approva → status approved. Emessa fattura (Invoice) → status invoiced,
# JCL.billing_status passa a `billed`. Pagata → JCL → `paid`. A progetto
# chiuso, producer comunica fine lavorazioni → si emette fattura finale
# con extra a consuntivo + perso totale aggregato per rendicontazione.

class BillingBatch(Base):
    """Proposta di fatturazione (mensile o extra). Aggrega righe maturate
    di un progetto in un periodo, prima di emettere la Invoice.

    Lo `code` segue pattern `BB-{anno}-{NNN}` univoco per tenant.
    `total_*` sono cache numeriche aggiornate al transmit/approve."""
    __tablename__ = "billing_batches"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    code: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), index=True)
    status: Mapped[BillingBatchStatus] = mapped_column(
        SAEnum(BillingBatchStatus), default=BillingBatchStatus.draft, index=True
    )
    period_start: Mapped[date] = mapped_column(Date)
    period_end: Mapped[date] = mapped_column(Date)
    # Snapshot importo proposto al momento della trasmissione (somma JCL maturate).
    # `total_approved` viene aggiornato dal manager in fase di approvazione.
    # `total_lost` = total_proposed - total_approved (delta tracked in LossEntry).
    total_proposed: Mapped[float] = mapped_column(Float, default=0.0)
    total_approved: Mapped[float] = mapped_column(Float, default=0.0)
    total_lost: Mapped[float] = mapped_column(Float, default=0.0)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Audit
    transmitted_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    transmitted_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    approved_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    approved_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    invoice_id: Mapped[Optional[int]] = mapped_column(ForeignKey("invoices.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    # α.172.384 (3d) — rimandato al producer dall'account manager
    returned_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    returned_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    returned_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    # α.172.415 — lotto nato dall'approvazione di una quotazione a consuntivo di soli extra
    extras_quote_id: Mapped[Optional[int]] = mapped_column(ForeignKey("quotes.id"), nullable=True, index=True)
    project: Mapped["Project"] = relationship()
    invoice: Mapped[Optional["Invoice"]] = relationship(foreign_keys=[invoice_id])
    lines: Mapped[List["BillingBatchLine"]] = relationship(
        back_populates="batch", cascade="all, delete-orphan"
    )


class BillingBatchEvent(Base):
    """α.172.384 (3d) — storico del cost report di periodo: invio, rettifiche
    (con importi e motivo), validazione, rimando, emissione."""
    __tablename__ = "billing_batch_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    batch_id: Mapped[int] = mapped_column(ForeignKey("billing_batches.id"), index=True)
    kind: Mapped[str] = mapped_column(String(30))
    user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    detail: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)


class ProcessStepConfig(Base):
    """α.172.382 (3p) — configurazione di un passaggio di processo scelta
    dallo studio (Impostazioni → Processi). I passaggi sono definiti nel
    codice (app/services/processes.py); senza riga valgono i valori proposti."""
    __tablename__ = "process_step_configs"
    __table_args__ = (UniqueConstraint("tenant_id", "process", "step", name="uq_process_step"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    process: Mapped[str] = mapped_column(String(40))
    step: Mapped[str] = mapped_column(String(40))
    mandatory: Mapped[bool] = mapped_column(Boolean, default=True)
    executor_mode: Mapped[str] = mapped_column(String(20), default="permission")
    executor_user_ids: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)
    notify_executors: Mapped[bool] = mapped_column(Boolean, default=True)
    notify_user_ids: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)
    notify_email: Mapped[bool] = mapped_column(Boolean, default=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, onupdate=now_utc)
    updated_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)


class BillingBatchLine(Base):
    """Snapshot di una JobCostLine al momento della trasmissione al batch.

    I campi snapshot evitano inconsistenze: se la JCL viene modificata dopo
    il transmit (es. nuove ore lavorate), il batch resta con i valori al
    momento dell'invio. `total_proposed` = importo originale, `total_approved`
    può essere diverso se il manager ha ridotto l'importo (delta → LossEntry)."""
    __tablename__ = "billing_batch_lines"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    batch_id: Mapped[int] = mapped_column(ForeignKey("billing_batches.id", ondelete="CASCADE"), index=True)
    # α.172.380 (3c): una riga del lotto è una riga job OPPURE una consegna
    # (JobDeliverable). Esattamente uno dei due è valorizzato.
    job_cost_line_id: Mapped[Optional[int]] = mapped_column(ForeignKey("job_cost_lines.id"), nullable=True, index=True)
    job_deliverable_id: Mapped[Optional[int]] = mapped_column(ForeignKey("job_deliverables.id"), nullable=True, index=True)
    # Snapshot per audit / immutabilità documento
    description: Mapped[str] = mapped_column(String(255))
    quantity: Mapped[float] = mapped_column(Float, default=0.0)
    unit: Mapped[str] = mapped_column(String(20), default="day")
    unit_price: Mapped[float] = mapped_column(Float, default=0.0)
    total_proposed: Mapped[float] = mapped_column(Float, default=0.0)
    total_approved: Mapped[float] = mapped_column(Float, default=0.0)
    is_extra: Mapped[bool] = mapped_column(Boolean, default=False)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    batch: Mapped["BillingBatch"] = relationship(back_populates="lines")
    job_cost_line: Mapped[Optional["JobCostLine"]] = relationship(foreign_keys=[job_cost_line_id])
    job_deliverable: Mapped[Optional["JobDeliverable"]] = relationship(foreign_keys=[job_deliverable_id])


class LossEntry(Base):
    """Voce 'perso' nel report finanziario. Generata quando manager riduce
    l'importo di una BillingBatchLine in approvazione, o quando una JCL viene
    write-off a chiusura progetto.

    `amount` sempre positivo = importo NON fatturato/recuperato. Aggregato
    per progetto nella rendicontazione finanziaria finale."""
    __tablename__ = "loss_entries"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), index=True)
    job_cost_line_id: Mapped[Optional[int]] = mapped_column(ForeignKey("job_cost_lines.id"), nullable=True, index=True)
    billing_batch_line_id: Mapped[Optional[int]] = mapped_column(ForeignKey("billing_batch_lines.id"), nullable=True)
    amount: Mapped[float] = mapped_column(Float, default=0.0)
    reason: Mapped[LossReason] = mapped_column(SAEnum(LossReason), default=LossReason.manager_discount)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    project: Mapped["Project"] = relationship()
    job_cost_line: Mapped[Optional["JobCostLine"]] = relationship(foreign_keys=[job_cost_line_id])


# v3.5.0-alpha.58 — JCLBilledSlice: porzione di una JCL fatturata in uno
# specifico periodo. Supera il binario JCLBillingStatus che imprigiona la
# JCL come "billed" anche se il lavoro continua su periodi successivi.
#
# Una JCL può avere N slice nel tempo (es. progetto trimestrale fatturato
# mensilmente: tre slice distinti, ognuno copre il maturato del proprio
# mese). Lo slice è un oggetto immutabile (snapshot al momento della
# emissione fattura) — modifiche successive a JCL non lo toccano.
#
# Used by α.59 (hard-block backedit booking dentro periodo già slice-ato),
# α.60 (cost report 3 colonne: slice-ato/post-periodo/futuro), α.61
# (notifica EXTRA_AFTER_BILLED quando emerge extra su periodo già chiuso).
class JCLBilledSlice(Base):
    """Snapshot della porzione di JobCostLine fatturata per uno specifico
    periodo. Generato in `emit_invoice` (uno per BillingBatchLine con
    total_approved>0) e mai modificato post-creazione.

    `period_start`/`period_end` ricalcano il periodo del BillingBatch da
    cui lo slice deriva. `billed_quantity`/`billed_amount` snapshottano
    la quantità e l'importo realmente fatturati (corrispondono a
    BillingBatchLine.quantity e BillingBatchLine.total_approved).

    Invariante α.59: i Booking done con start_datetime.date() compreso
    in [period_start, period_end] di una slice della loro JCL non sono
    più editabili (HARD-BLOCK 409 — uscita formale via endpoint dedicato
    di rettifica)."""
    __tablename__ = "jcl_billed_slices"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    job_cost_line_id: Mapped[int] = mapped_column(
        ForeignKey("job_cost_lines.id"), index=True
    )
    billing_batch_line_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("billing_batch_lines.id"), nullable=True, index=True
    )
    invoice_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("invoices.id"), nullable=True, index=True
    )
    period_start: Mapped[date] = mapped_column(Date, index=True)
    period_end: Mapped[date] = mapped_column(Date, index=True)
    billed_quantity: Mapped[float] = mapped_column(Float, default=0.0)
    billed_amount: Mapped[float] = mapped_column(Float, default=0.0)
    unit_price_snap: Mapped[float] = mapped_column(Float, default=0.0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    # v3.5.0-alpha.111 — Storno fattura: slice resa nulla da una nota di
    # credito (TD04). Quando popolato, lo slice non blocca più i booking
    # nel periodo: il maturato torna disponibile per nuova fatturazione.
    voided_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, index=True)
    voided_by_invoice_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("invoices.id"), nullable=True
    )
    job_cost_line: Mapped["JobCostLine"] = relationship(foreign_keys=[job_cost_line_id])
    billing_batch_line: Mapped[Optional["BillingBatchLine"]] = relationship(
        foreign_keys=[billing_batch_line_id]
    )
    invoice: Mapped[Optional["Invoice"]] = relationship(foreign_keys=[invoice_id])


# ── DAM ──────────────────────────────────────────────────────

class Tag(Base):
    __tablename__ = "tags"
    # v3.5.0-alpha.172.40 (Sprint 5.C BLOCCO 6) — tenant_id per scope tag
    # (audit: era leak — un tenant vedeva tag creati da altri).
    # UNIQUE composito su (tenant_id, name).
    __table_args__ = (
        UniqueConstraint("tenant_id", "name", name="uq_tag_tenant_name"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    name: Mapped[str] = mapped_column(String(100))


class AssetTag(Base):
    __tablename__ = "asset_tags"
    asset_id: Mapped[int] = mapped_column(ForeignKey("assets.id"), primary_key=True)
    tag_id: Mapped[int] = mapped_column(ForeignKey("tags.id"), primary_key=True)


# ── PROJECT ACCESS / TPN COMPLIANCE (v3.5.0-alpha.70) ─────────
# Compartimentalizzazione DAM e access control per progetto. Implementa
# il principio TPN "need-to-know": un utente vede solo gli asset dei
# progetti a cui è esplicitamente assegnato (o derivato da
# JobResourceAssignment via Resource.user_id).
#
# 3 livelli di accesso:
#   1. Admin → bypass (vede tutto, audit log)
#   2. ProjectAccessGrant esplicito (producer/manager/external) → True
#   3. JobResourceAssignment via Resource.user_id → True (auto-grant
#      staff/operator basato su pianificazione)
# Default = no access.

class ProjectAccessGrant(Base):
    """Concessione esplicita di accesso a un progetto per un user.
    Soft-revoke via `revoked_at`. Granted da admin/manager via UI."""
    __tablename__ = "project_access_grants"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    # Ruolo nel progetto (informativo per UI). Non condiziona access RBAC
    # (per quello servono i permessi globali). Esempi: "producer",
    # "external_consultant", "client_observer", "auditor".
    role_in_project: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    granted_by_user_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id"), nullable=True
    )
    granted_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, index=True)
    revoked_by_user_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id"), nullable=True
    )
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)


class AssetAccessAction(str, enum.Enum):
    """Azioni tracciate nel log accessi asset (audit TPN)."""
    view = "view"
    download = "download"
    upload = "upload"
    delete = "delete"
    update = "update"
    share = "share"
    deny = "deny"   # tentativo accesso negato (audit trail security)


class AssetAccessLog(Base):
    """Audit trail accessi/azioni su Asset. Append-only. v3.5.0-alpha.70.1.
    Conservato indefinitamente per compliance TPN (no retention).
    Indici per query per asset, per user, per ts."""
    __tablename__ = "asset_access_logs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    asset_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("assets.id"), nullable=True, index=True
    )
    user_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id"), nullable=True, index=True
    )
    action: Mapped[AssetAccessAction] = mapped_column(
        SAEnum(AssetAccessAction), index=True
    )
    project_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("projects.id"), nullable=True, index=True
    )
    ip_address: Mapped[Optional[str]] = mapped_column(String(45), nullable=True)
    user_agent: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    extra: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    ts: Mapped[datetime] = mapped_column(DateTime, default=now_utc, index=True)


class Asset(Base):
    """Asset DIGITALE in DAM. File: ProRes, DCP master, IMF, immagini, audio,
    sub. Per asset FISICI (LTO, HDD, CRU, Blu-Ray, ecc.) vedi PhysicalAsset.

    v3.5.0-alpha.70 — TPN: project_id=NULL ⇒ "internal queue" visibile solo
    a admin + uploader, finché non viene assegnato a un progetto.
    """
    __tablename__ = "assets"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # v3.5.0-alpha.66.15.0 — tenant_id aggiunto in sprint R1 (audit HIGH #1).
    # Denormalized da project.tenant_id (asset → project.tenant_id implicito)
    # per scope diretto dal DAM senza JOIN.
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    filename: Mapped[str] = mapped_column(String(255))
    original_name: Mapped[str] = mapped_column(String(255))
    file_path: Mapped[str] = mapped_column(String(512))
    thumbnail_path: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    asset_type: Mapped[AssetType] = mapped_column(SAEnum(AssetType))
    mime_type: Mapped[str] = mapped_column(String(100))
    file_size: Mapped[int] = mapped_column(Integer)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    job_id: Mapped[Optional[int]] = mapped_column(ForeignKey("jobs.id"), nullable=True)
    project_id: Mapped[Optional[int]] = mapped_column(ForeignKey("projects.id"), nullable=True)
    uploaded_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    version: Mapped[int] = mapped_column(Integer, default=1)
    parent_asset_id: Mapped[Optional[int]] = mapped_column(ForeignKey("assets.id"), nullable=True)
    is_public: Mapped[bool] = mapped_column(Boolean, default=False)
    # v3.5.0-alpha.172.89 (Bundle I) — Stato QC dell'asset.
    # Default planned; uploaded al primo file_path valorizzato; rejected via
    # cascade qc_cascade (Bundle I); accepted manuale post-delivery.
    status: Mapped[AssetStatus] = mapped_column(
        SAEnum(AssetStatus), default=AssetStatus.planned, server_default="planned", index=True
    )
    # v3.5.0-alpha.66.9 — Bridge DAM ↔ JobDeliverable + flag archive/delivery.
    # Lega l'asset al deliverable di produzione di cui rappresenta "il file".
    # Promosso dall'utente con click "Questo è il file finale per [deliverable]".
    job_deliverable_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("job_deliverables.id"), nullable=True, index=True
    )
    # Flag ortogonali (un asset può essere SIA archiviato internamente SIA
    # consegnato a qualcuno — es. master DPX su LTO interno + drive USB al cliente).
    is_internal_archive: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    is_delivered_external: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    delivered_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    delivered_to: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    delivery_method: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    delivery_tracking: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    # ── v3.5.0-alpha.172.94 Bundle L Stack 1 — Tech specs cached ──
    # Estratto da tech_specs_extractor service (ffprobe default, MediaInfo/AI
    # vision futuri). Refresh manuale "↻ Riestrai" + auto al QC start se
    # extracted_at > 30gg.
    tech_specs_json: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    tech_specs_extractor: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    tech_specs_extracted_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    tech_specs_schema_version: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    # ── F1 (spec 2026-06-10) — registro metadata-only ──
    storage_volume_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("storage_volumes.id"), nullable=True, index=True)
    rel_path: Mapped[Optional[str]] = mapped_column(String(1024), nullable=True)
    content_state: Mapped[AssetContentState] = mapped_column(
        SAEnum(AssetContentState), default=AssetContentState.online,
        server_default="online", index=True)
    proposed_state: Mapped[AssetProposedState] = mapped_column(
        SAEnum(AssetProposedState), default=AssetProposedState.confirmed,
        server_default="confirmed", index=True)
    checksum_xxhash: Mapped[Optional[str]] = mapped_column(String(32), nullable=True, index=True)
    mhl_ref: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    registered_via: Mapped[Optional[str]] = mapped_column(String(30), nullable=True)
    # ── F2 (spec 2026-06-10) — suggerimento match pre-conferma ──
    # NB: distinto da JobDeliverable.digital_asset_id (link CONFERMATO).
    # Qui = proposta dell'auto-match, l'operatore conferma/corregge.
    matched_deliverable_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("job_deliverables.id"), nullable=True, index=True)
    # ── F3 (spec 2026-06-11) — preview QC proxy ──
    # Proxy 1080p generato dall'agent in facility. Stati: none|queued|generating|ready|failed.
    # preview_meta: {start_tc, fps, duration_sec, burned_tc: bool}
    preview_status: Mapped[str] = mapped_column(String(20), default="none",
                                                server_default="none")
    preview_path: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    preview_storage: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)  # local|s3
    preview_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    preview_meta: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    preview_generated_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    job: Mapped[Optional["Job"]] = relationship(back_populates="assets")
    uploaded_by_user: Mapped["User"] = relationship(back_populates="assets")
    tags: Mapped[List["Tag"]] = relationship(secondary="asset_tags")
    versions: Mapped[List["Asset"]] = relationship(
        foreign_keys=[parent_asset_id], back_populates="parent")
    parent: Mapped[Optional["Asset"]] = relationship(
        foreign_keys=[parent_asset_id], back_populates="versions", remote_side=[id])


# ── ASSET MOVEMENTS / LOGISTICS (v3.5.0-alpha.72) ─────────────
# Movimenti ingest/outgest di PhysicalAsset: bolle di ingresso/uscita,
# tracking corriere, dettaglio collo, conferma consegna, etichetta QR.
# Append-only per audit completo.

class AssetMovementType(str, enum.Enum):
    """Tipologia movimento asset fisico."""
    ingest = "ingest"           # ingresso (cliente → noi, fornitore → noi)
    outgest = "outgest"         # uscita (noi → cliente, noi → terzo)
    transfer = "transfer"       # spostamento interno (stanza → cassaforte)
    return_to_client = "return_to_client"   # restituzione (era prestito)
    return_from_client = "return_from_client"  # cliente restituisce nostro
    destroyed = "destroyed"     # F6 distruzione documentata (TPN)


class AssetOwnerType(str, enum.Enum):
    """Proprietà del PhysicalAsset. TPN-relevant: asset cliente
    richiedono tracking dedicato."""
    internal = "internal"           # nostro (default)
    client = "client"               # proprietà cliente, custodia temporanea
    supplier = "supplier"           # noleggio da fornitore (es. CRU)
    third_party = "third_party"     # altro (es. consulente esterno)


class AssetMembership(Base):
    """v3.5.0-alpha.74 — Link N:M digital Asset → PhysicalAsset con storico.

    Use case: HDD cliente con DCP + mix audio + sub. Sapere quando è stato
    aggiunto/rimosso ogni file, da chi, con quale path.
    `removed_at` IS NULL = ancora presente sul supporto.
    """
    __tablename__ = "asset_memberships"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    physical_asset_id: Mapped[int] = mapped_column(
        ForeignKey("physical_assets.id"), index=True
    )
    asset_id: Mapped[Optional[int]] = mapped_column(ForeignKey("assets.id"), nullable=True, index=True)
    # Path/posizione sul supporto fisico (es. "/DCP/feature_2k/", "/MIX/")
    path_on_media: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    # Checksum salvato (per verifica integrità futura)
    checksum: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    file_size: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    added_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, index=True)
    added_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    removed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, index=True)
    removed_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)


class ArchiveTicket(Base):
    """F4 (spec 2026-06-11) — Ticket assistito archivio/restore LTO.
    YoYotta resta manuale: il ticket traccia richiesta → lavorazione → esito."""
    __tablename__ = "archive_tickets"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    kind: Mapped[str] = mapped_column(String(10), index=True)       # archive|restore
    status: Mapped[str] = mapped_column(String(15), default="requested",
                                        server_default="requested", index=True)
    asset_id: Mapped[Optional[int]] = mapped_column(ForeignKey("assets.id"), nullable=True, index=True)
    job_deliverable_id: Mapped[Optional[int]] = mapped_column(ForeignKey("job_deliverables.id"), nullable=True, index=True)
    physical_asset_id: Mapped[Optional[int]] = mapped_column(ForeignKey("physical_assets.id"), nullable=True, index=True)
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    requested_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    assigned_to_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    closed_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, onupdate=now_utc)
    closed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    # v3.5.0-alpha.172.373 — dopo l'archiviazione su LTO Claqo propone di
    # togliere la copia online: pending (da decidere) | removed | kept
    online_copy: Mapped[Optional[str]] = mapped_column(String(10), nullable=True, index=True)
    online_decided_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    online_decided_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)


class TransferOrder(Base):
    """F5 (spec 2026-06-12) — Ordine di transfer digitale dalla facility.
    FSM: requested → in_progress → done | failed | cancelled (terminali immutabili).
    Tool manual: operatore esegue e chiude con esito + link.
    Tool aspera: agente esegue ascp e riporta l'esito via AgentJob.
    """
    __tablename__ = "transfer_orders"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    # Tool: "manual" | "aspera" — driver futuri shuttle/s3/backlot si aggiungono qui
    tool: Mapped[str] = mapped_column(String(20), index=True)
    # Destinazione: es. "user@host:/path" (aspera) o descrizione share (manual)
    destination: Mapped[str] = mapped_column(String(500))
    recipient_email: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    # Lista ID Asset inclusi nell'ordine (≥ 1)
    asset_ids: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)
    # FSM status
    status: Mapped[str] = mapped_column(String(15), default="requested",
                                        server_default="requested", index=True)
    # Link condivisione generato al completamento
    link_url: Mapped[Optional[str]] = mapped_column(String(800), nullable=True)
    link_expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    # Verifica esito: {method: checksum|size|manual|tool_rc, ok: bool, details: str}
    verification: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    # FK agentjob (solo tool agent-driven, es. aspera)
    agent_job_id: Mapped[Optional[int]] = mapped_column(ForeignKey("agent_jobs.id"), nullable=True, index=True)
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    requested_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    closed_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, onupdate=now_utc)
    closed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)


class DestructionRequest(Base):
    """F6 (spec 2026-06-12) — Richiesta di distruzione documentata (TPN).
    Doppia conferma: richiedente + approvatore diverso con permesso approve_destruction.
    FSM: requested → approved → done | rejected | cancelled (terminali immutabili).
    Il record Asset NON muore mai: content_state=deleted, storia permanente.
    """
    __tablename__ = "destruction_requests"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    # Asset digitale da distruggere (richiesto)
    asset_id: Mapped[int] = mapped_column(ForeignKey("assets.id"), index=True)
    # Motivazione obbligatoria (TPN audit)
    reason: Mapped[str] = mapped_column(Text)
    # FSM status: requested → approved → done | rejected | cancelled
    status: Mapped[str] = mapped_column(String(15), default="requested",
                                        server_default="requested", index=True)
    # Utenti coinvolti nel flusso
    requested_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    approved_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    closed_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    # Metodo esecuzione: "manual" | "agent_verify"
    executed_method: Mapped[Optional[str]] = mapped_column(String(15), nullable=True)
    # FK agentjob (solo esecuzione agent-driven)
    agent_job_id: Mapped[Optional[int]] = mapped_column(ForeignKey("agent_jobs.id"), nullable=True, index=True)
    # Timestamp
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, onupdate=now_utc)
    closed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)


class IngestBatch(Base):
    """v3.5.0-alpha.73 — Raggruppa N AssetMovement nello stesso DDT (bolla).
    Use case: cliente consegna 1 disco con 5 file digitali → 1 IngestBatch
    + 1 AssetMovement physical (il disco) + 5 AssetMovement digital (i file)
    + 1 manifest CSV/JSON con checksum.

    v3.5.0-alpha.93 — Estesa a "Shipment" (spedizione vera e propria):
    raggruppa più colli con costo unico, vettore unico, e tracking del
    payer (internal / client_direct / charged_to_client). Se charged_to_client
    genera JobCostLine automatica nella categoria "Spedizioni" del Job
    referenziato in billable_to_project_id, riaddebitando il costo al
    cliente nel ciclo di fatturazione standard.
    """
    __tablename__ = "ingest_batches"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    code: Mapped[str] = mapped_column(String(40), unique=True, index=True)  # BATCH-YYYY-NNN
    direction: Mapped[str] = mapped_column(String(20), default="ingest")  # ingest/outgest
    title: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    project_id: Mapped[Optional[int]] = mapped_column(ForeignKey("projects.id"), nullable=True, index=True)
    client_id: Mapped[Optional[int]] = mapped_column(ForeignKey("clients.id"), nullable=True, index=True)
    supplier_id: Mapped[Optional[int]] = mapped_column(ForeignKey("suppliers.id"), nullable=True, index=True)
    delivery_note_number: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    batch_date: Mapped[datetime] = mapped_column(DateTime, default=now_utc, index=True)
    manifest_path: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # v3.5.0-alpha.93 — Spedizione (vettore + costo + payer)
    # carrier/tracking a livello batch (sostituisce dato sparso su singolo
    # movimento; i movement mantengono i loro per back-compat ma il batch
    # è la sorgente canonica per spedizioni raggruppate).
    carrier: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    tracking_number: Mapped[Optional[str]] = mapped_column(String(120), nullable=True, index=True)
    shipping_cost: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # shipping_payer: chi sostiene il costo della spedizione.
    # - internal:           costo a carico nostro, no riaddebito (entra solo
    #                       come costo interno nel cost report).
    # - client_direct:      cliente paga DIRETTO al vettore (nostro costo = 0,
    #                       audit only).
    # - charged_to_client:  noi anticipiamo, riaddebitiamo via JCL Spedizioni
    #                       sul Job di billable_to_project_id.
    shipping_payer: Mapped[Optional[str]] = mapped_column(String(30), nullable=True)
    # pickup_mode: chi gestisce ritiro/consegna.
    # - we_ship:                noi diamo i colli al nostro corriere (carrier nostro).
    # - client_carrier_pickup:  cliente manda corriere a ritirare (carrier del cliente).
    # - client_in_person:       cliente ritira di persona (no corriere).
    pickup_mode: Mapped[Optional[str]] = mapped_column(String(30), nullable=True)
    # Per "charged_to_client" e "internal" che vuole tracking progetto.
    billable_to_project_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("projects.id"), nullable=True, index=True
    )
    # JCL generata automaticamente al save (se charged_to_client).
    # Permette di evitare duplicati e tracciare il riaddebito back-ref.
    auto_billed_jcl_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("job_cost_lines.id"), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    created_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)


class AssetMovement(Base):
    """Movimento logistico di un Asset (digital o physical). Append-only audit.

    v3.5.0-alpha.73: asset_id (digital) E physical_asset_id (physical) MUTEX:
    almeno uno valorizzato, ma non entrambi. Constraint logico (SQLite no CHECK).
    """
    __tablename__ = "asset_movements"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    # v3.5.0-alpha.73 — Mutex: physical_asset_id OR asset_id (digital)
    physical_asset_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("physical_assets.id"), nullable=True, index=True
    )
    asset_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("assets.id"), nullable=True, index=True
    )
    ingest_batch_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("ingest_batches.id"), nullable=True, index=True
    )
    movement_type: Mapped[AssetMovementType] = mapped_column(
        SAEnum(AssetMovementType), index=True
    )
    # Bolla di consegna / DDT (Delivery Note)
    delivery_note_number: Mapped[Optional[str]] = mapped_column(String(80), nullable=True, index=True)
    movement_date: Mapped[datetime] = mapped_column(DateTime, default=now_utc, index=True)
    expected_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    expected_return_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    # Mittente / Destinatario (text libero, può linkare a Client/Supplier
    # tramite from_client_id / to_client_id o lasciare descrittivo)
    from_party: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    from_address: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    from_contact: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    to_party: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    to_address: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    to_contact: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    # FK opt a Client / Supplier per traccia esplicita
    client_id: Mapped[Optional[int]] = mapped_column(ForeignKey("clients.id"), nullable=True, index=True)
    supplier_id: Mapped[Optional[int]] = mapped_column(ForeignKey("suppliers.id"), nullable=True, index=True)
    # Dettaglio collo
    package_count: Mapped[int] = mapped_column(Integer, default=1)
    total_weight_kg: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    dimensions_lwh_cm: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)  # "30x20x10"
    contents_description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Spedizione
    carrier: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    tracking_number: Mapped[Optional[str]] = mapped_column(String(120), nullable=True, index=True)
    shipping_cost: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # Conferma consegna/ritiro
    confirmed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    confirmed_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    confirmed_by_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)  # nome firma manuale
    # Allegati (PDF bolla firmata, foto del collo, ecc.)
    attachment_path: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    signature_path: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    created_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)


# v3.5.0-alpha.66.9 — Asset FISICO (LTO/HDD/CRU/Blu-Ray/DVD/Case).
# Modello separato da Asset (file digitale): la gestione di un supporto
# fisico (location, courier, batch, calibrazione, capacità) è strutturalmente
# diversa dal video/codec/container di un file digitale.
class PhysicalAsset(Base):
    __tablename__ = "physical_assets"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    project_id: Mapped[Optional[int]] = mapped_column(ForeignKey("projects.id"), nullable=True, index=True)
    job_id: Mapped[Optional[int]] = mapped_column(ForeignKey("jobs.id"), nullable=True, index=True)
    job_deliverable_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("job_deliverables.id"), nullable=True, index=True
    )
    kind: Mapped[PhysicalAssetKind] = mapped_column(SAEnum(PhysicalAssetKind), index=True)
    label: Mapped[str] = mapped_column(String(255))                  # es. "LTO #042 - Mare Nostrum"
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    serial_number: Mapped[Optional[str]] = mapped_column(String(120), nullable=True, index=True)
    manufacturer: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    barcode: Mapped[Optional[str]] = mapped_column(String(120), nullable=True, index=True)
    capacity_gb: Mapped[Optional[float]] = mapped_column(Float, nullable=True)  # capacità nominale
    used_gb: Mapped[Optional[float]] = mapped_column(Float, nullable=True)      # spazio occupato
    # Stato fisico/condizione (per nastri: nuovo / verificato / sospetto / dismesso).
    condition: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    # Location dove si trova fisicamente (es. "Cassaforte sala server", "Spedito al cliente").
    location: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    custodian_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    # Flag ortogonali (vedi commento Asset).
    is_internal_archive: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    is_delivered_external: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    # Campi consegna (popolati quando is_delivered_external=True)
    delivered_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    delivered_to: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    courier: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    tracking_number: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    # Costo del supporto (€) — usato come hardcost in cost report quando il
    # supporto è venduto al cliente (non quando è archivio interno).
    unit_cost: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # Hash di integrità (MD5/xxHash) calcolato al write/verify
    checksum_md5: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    checksum_xxhash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    # Per tape LTO: data ultima verifica integrità + scadenza calibrazione
    last_verified_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    next_verification_due: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, onupdate=now_utc)
    deleted_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, index=True)
    # v3.5.0-alpha.72 — Ownership tracking (TPN: asset cliente vanno
    # tracciati a parte da quelli interni).
    owner_type: Mapped[AssetOwnerType] = mapped_column(
        SAEnum(AssetOwnerType), default=AssetOwnerType.internal, index=True
    )
    owner_client_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("clients.id"), nullable=True, index=True
    )
    owner_supplier_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("suppliers.id"), nullable=True, index=True
    )
    owner_label: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    # QR token univoco per scan / etichetta. Generato al create.
    qr_code_token: Mapped[Optional[str]] = mapped_column(String(64), unique=True, nullable=True, index=True)
    # Stato logistico corrente (derivato ma denormalizzato per query rapide)
    # Es. "in_storage", "transit_out", "delivered_external", "transit_in"
    logistics_status: Mapped[Optional[str]] = mapped_column(String(40), nullable=True, index=True)
    # ── v3.5.0-alpha.172.313 — Archivio supporti (porting Frame MAM, fase 1) ──
    # Location interna strutturata (la colonna `location` resta come testo
    # libero legacy / "fuori sede"). NULL = da assegnare.
    location_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("physical_locations.id"), nullable=True, index=True
    )
    # Stato d'archivio (MAM "stato"): in_archive | to_return | in_use | out.
    # Ortogonale a logistics_status (che segue la spedizione).
    archive_status: Mapped[str] = mapped_column(String(20), default="in_archive", index=True)
    volume: Mapped[Optional[str]] = mapped_column(String(160), nullable=True, index=True)  # nome volume del disco
    library: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)   # libreria
    shelf: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)     # scaffale
    box: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)       # scatola
    master: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)   # master / copia di
    color: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)     # colore del supporto
    deposited_by: Mapped[Optional[str]] = mapped_column(String(160), nullable=True)
    deposited_at: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    withdrawn_by: Mapped[Optional[str]] = mapped_column(String(160), nullable=True)
    withdrawn_at: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    # Responsabile interno come testo (valori importati senza utente Claqo).
    custodian_name: Mapped[Optional[str]] = mapped_column(String(160), nullable=True)

    location_ref = relationship("PhysicalLocation", foreign_keys=[location_id])


# v3.5.0-alpha.172.313 — Location interne (porting Frame MAM, fase 1):
# luoghi fisici in sede (accoglienza, sale, archivi, CED). Soft delete via
# is_active: i supporti restano collegati anche a una location disattivata.
class PhysicalLocation(Base):
    __tablename__ = "physical_locations"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    code: Mapped[Optional[str]] = mapped_column(String(20), nullable=True, index=True)  # es. LOC01
    name: Mapped[str] = mapped_column(String(120))
    # reception | workroom | archive | technical | other
    kind: Mapped[str] = mapped_column(String(20), default="workroom")
    color: Mapped[str] = mapped_column(String(9), default="#2563eb")
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)


# Storico spostamenti fra location (append-only). via: manual | scanner |
# board | bulk | ingest | outgest.
class PhysicalAssetLocationMove(Base):
    __tablename__ = "physical_asset_location_moves"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    physical_asset_id: Mapped[int] = mapped_column(ForeignKey("physical_assets.id"), index=True)
    from_location_id: Mapped[Optional[int]] = mapped_column(ForeignKey("physical_locations.id"), nullable=True)
    to_location_id: Mapped[Optional[int]] = mapped_column(ForeignKey("physical_locations.id"), nullable=True)
    via: Mapped[str] = mapped_column(String(20), default="manual")
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    moved_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, index=True)
    user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    user_name: Mapped[Optional[str]] = mapped_column(String(160), nullable=True)


# Storico riassegnazioni del supporto fra progetti, con motivo (append-only).
class PhysicalAssetProjectChange(Base):
    __tablename__ = "physical_asset_project_changes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    physical_asset_id: Mapped[int] = mapped_column(ForeignKey("physical_assets.id"), index=True)
    from_project_id: Mapped[Optional[int]] = mapped_column(ForeignKey("projects.id"), nullable=True)
    to_project_id: Mapped[Optional[int]] = mapped_column(ForeignKey("projects.id"), nullable=True)
    reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    changed_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, index=True)
    user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    user_name: Mapped[Optional[str]] = mapped_column(String(160), nullable=True)


# Foto del supporto (o di un movimento). File in uploads/t{tenant}/physical_photos/.
class PhysicalAssetPhoto(Base):
    __tablename__ = "physical_asset_photos"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    physical_asset_id: Mapped[int] = mapped_column(ForeignKey("physical_assets.id"), index=True)
    movement_id: Mapped[Optional[int]] = mapped_column(ForeignKey("asset_movements.id"), nullable=True, index=True)
    file_path: Mapped[str] = mapped_column(String(512))
    original_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    mime_type: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    file_size: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    taken_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, index=True)
    author_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    author_name: Mapped[Optional[str]] = mapped_column(String(160), nullable=True)


# ── v3.5.0-alpha.172.314 — Bolle di entrata/uscita firmate (porting Frame MAM, fase 2) ──
# Documento multi-supporto con numero dal server (NumberingConfig "ddt"),
# firma Frame + firma cliente disegnate, sigillo SHA-256 quando entrambe sono
# presenti. Dopo la prima firma il contenuto non cambia più; una bolla firmata
# non si annulla né si cancella. Le righe con un supporto generano un
# AssetMovement (ingest/outgest) con lo stesso numero.
class DeliveryNote(Base):
    __tablename__ = "delivery_notes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    number: Mapped[str] = mapped_column(String(80), index=True)
    direction: Mapped[str] = mapped_column(String(3))  # in | out
    note_date: Mapped[datetime] = mapped_column(DateTime, default=now_utc, index=True)
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id"), index=True)
    project_id: Mapped[Optional[int]] = mapped_column(ForeignKey("projects.id"), nullable=True, index=True)
    referent: Mapped[Optional[str]] = mapped_column(String(160), nullable=True)   # chi consegna / ritira
    po: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)         # preventivo o PO
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Snapshot al momento della bolla (non cambiano se cambia l'anagrafica)
    recipient: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)  # controparte: name, address, zip_city, country, attn
    sender: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)     # dati azienda del tenant
    operator_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    operator_name: Mapped[Optional[str]] = mapped_column(String(160), nullable=True)
    is_signed: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    signed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    hash_sha256: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    is_cancelled: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    cancelled_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    cancel_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    cancelled_by_name: Mapped[Optional[str]] = mapped_column(String(160), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)

    lines = relationship("DeliveryNoteLine", order_by="DeliveryNoteLine.pos",
                         cascade="all, delete-orphan", back_populates="note")
    signatures = relationship("DeliveryNoteSignature", order_by="DeliveryNoteSignature.party",
                              cascade="all, delete-orphan", back_populates="note")

    __table_args__ = (UniqueConstraint("tenant_id", "number", name="uq_delivery_note_tenant_number"),)


class DeliveryNoteLine(Base):
    __tablename__ = "delivery_note_lines"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    note_id: Mapped[int] = mapped_column(ForeignKey("delivery_notes.id"), index=True)
    pos: Mapped[int] = mapped_column(Integer)
    physical_asset_id: Mapped[Optional[int]] = mapped_column(ForeignKey("physical_assets.id"), nullable=True, index=True)
    movement_id: Mapped[Optional[int]] = mapped_column(ForeignKey("asset_movements.id"), nullable=True, index=True)
    item_label: Mapped[str] = mapped_column(String(255))      # supporto / materiale
    contents: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    note = relationship("DeliveryNote", back_populates="lines")


class DeliveryNoteSignature(Base):
    __tablename__ = "delivery_note_signatures"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    note_id: Mapped[int] = mapped_column(ForeignKey("delivery_notes.id"), index=True)
    party: Mapped[str] = mapped_column(String(10))            # company | client
    signer_name: Mapped[str] = mapped_column(String(160))
    image_png: Mapped[str] = mapped_column(Text)              # data:image/png;base64,…
    signed_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    operator_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    device: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    ip: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)

    note = relationship("DeliveryNote", back_populates="signatures")

    __table_args__ = (UniqueConstraint("note_id", "party", name="uq_delivery_note_signature_party"),)


# ── v3.5.0-alpha.172.319 — Postazione firma (porting Frame MAM, fase 8) ──
# Tablet condiviso (reception) su cui il cliente firma la bolla. Il tablet non
# ha un account Claqo: si abbina una volta con un codice a scadenza e riceve un
# token di dispositivo (in DB solo l'hash). Con quel token vede soltanto la
# richiesta di firma che il personale gli manda (15 min, una alla volta) e può
# aggiungere solo la firma del cliente. Avviso via Web Push (VAPID).
class SignStation(Base):
    __tablename__ = "sign_stations"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    name: Mapped[str] = mapped_column(String(120))
    token_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, unique=True, index=True)
    pair_code_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    pair_code_expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    push_subscription: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    push_error: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    device: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    paired_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    last_seen_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    created_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)


class SignRequest(Base):
    __tablename__ = "sign_requests"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    note_id: Mapped[int] = mapped_column(ForeignKey("delivery_notes.id"), index=True)
    station_id: Mapped[int] = mapped_column(ForeignKey("sign_stations.id"), index=True)
    party: Mapped[str] = mapped_column(String(10), default="client")
    status: Mapped[str] = mapped_column(String(12), default="pending", index=True)  # pending | signed | cancelled
    push_sent: Mapped[bool] = mapped_column(Boolean, default=False)
    created_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_by_name: Mapped[Optional[str]] = mapped_column(String(160), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    closed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)


class AppSecret(Base):
    """Segreti di istanza generati dall'app (es. chiavi VAPID), cifrati Fernet."""
    __tablename__ = "app_secrets"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value_enc: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)


# ── v3.5.0-alpha.172.325 — Post Monitor v2: lavagna (F1) ─────────────
# Dal Google Sheet di Matteo (spec 2026-11-28-post-monitor-v2-design.md).
# Catalogo fasi e mappa pianificazione→fase sono per tenant e modificabili;
# la lavagna mostra per progetto × settimana le fasi ricavate dalle
# prenotazioni, sostituite da quelle scritte a mano dove presenti.

class PostPhase(Base):
    """Fase della lavagna (AGREEMENT, SHOOTING, …, DELIVERIES, ALTRO)."""
    __tablename__ = "post_phases"
    __table_args__ = (UniqueConstraint("tenant_id", "name", name="uq_post_phase_tenant_name"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    name: Mapped[str] = mapped_column(String(40))              # "SOFT CONFORM"
    code: Mapped[str] = mapped_column(String(10))              # codice rapido "SCF"
    color: Mapped[str] = mapped_column(String(9), default="#d9d9d9")
    color_group: Mapped[int] = mapped_column(Integer, default=0)
    department: Mapped[Optional[str]] = mapped_column(String(8), nullable=True)   # Prod | V | A | V+A
    billing: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)     # "30%", "Fattura audio"
    weight_pct: Mapped[float] = mapped_column(Float, default=0)                    # peso avanzamento (F4)
    description: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class PostPhaseMap(Base):
    """Etichetta di lavorazione della pianificazione → fase della lavagna.
    `include=False`: etichetta nota ma non mostrata (DAILIES, CALL, …)."""
    __tablename__ = "post_phase_maps"
    __table_args__ = (UniqueConstraint("tenant_id", "label", name="uq_post_phase_map_tenant_label"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    label: Mapped[str] = mapped_column(String(120))            # minuscolo, senza spazi ai bordi
    phase_name: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    include: Mapped[bool] = mapped_column(Boolean, default=True)


class PostBoardCell(Base):
    """Cella scritta a mano: progetto × settimana (lunedì). Vince sulle fasi
    ricavate dalla pianificazione. `text` vuoto = cella svuotata a mano
    (nasconde le fasi automatiche)."""
    __tablename__ = "post_board_cells"
    __table_args__ = (UniqueConstraint("tenant_id", "project_id", "week_start", name="uq_post_cell"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), index=True)
    week_start: Mapped[date] = mapped_column(Date, index=True)
    text: Mapped[str] = mapped_column(String(300), default="")
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    source: Mapped[str] = mapped_column(String(20), default="manual")   # manual | import
    updated_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, onupdate=now_utc)


# ── v3.5.0-alpha.172.327 — Post Monitor v2, F2: scheda lavorazione ──
# Campi dell'intestazione del Google Sheet che il progetto non ha già.
# Regista, DOP e formato (project_type) restano sul progetto. Stati a tre
# valori: "yes" | "no" | "unknown" (il "?" del foglio).

class PostProjectSheet(Base):
    __tablename__ = "post_project_sheets"
    __table_args__ = (UniqueConstraint("tenant_id", "project_id", name="uq_post_sheet"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), index=True)
    work_type: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)      # POST V+A, POST V, …
    po_status: Mapped[str] = mapped_column(String(8), default="unknown")
    po_number: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    agreement_status: Mapped[str] = mapped_column(String(8), default="unknown")
    agreement_signed_at: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    paws_status: Mapped[str] = mapped_column(String(8), default="unknown")
    post_plan_status: Mapped[str] = mapped_column(String(8), default="unknown")
    post_plan_url: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    economic_notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    updated_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, onupdate=now_utc)


class PostProjectPerson(Base):
    """Persona di riferimento per ruolo (colorist, mixer, post SPV, producer
    V/A): una risorsa Claqo oppure un nome libero (esterni)."""
    __tablename__ = "post_project_people"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), index=True)
    role: Mapped[str] = mapped_column(String(20))
    resource_id: Mapped[Optional[int]] = mapped_column(ForeignKey("resources.id"), nullable=True)
    name: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)


class PostBillingMark(Base):
    """Fatturazione di una fase-trigger (AGREEMENT, CONFORM, MIX, DELIVERIES…)
    confermata a mano: data ed eventuale fattura Claqo collegata."""
    __tablename__ = "post_billing_marks"
    __table_args__ = (UniqueConstraint("tenant_id", "project_id", "phase_name", name="uq_post_billing"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), index=True)
    phase_name: Mapped[str] = mapped_column(String(40))
    invoiced_on: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    invoice_id: Mapped[Optional[int]] = mapped_column(ForeignKey("invoices.id"), nullable=True)
    note: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    updated_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, onupdate=now_utc)


class PostShareLink(Base):
    """Link in sola lettura della lavagna per chi non ha un account (F6, α.172.328).

    Nel DB resta solo l'impronta SHA-256 del token: il link si vede una volta,
    alla creazione. `project_ids` vuoto = tutti i progetti con attività.
    Finestra mobile: da `weeks_back` settimane fa a `weeks_ahead` settimane avanti.
    Mai importi, preventivi, fatturazione, PO o note."""
    __tablename__ = "post_share_links"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    label: Mapped[str] = mapped_column(String(120))
    project_ids: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)
    weeks_back: Mapped[int] = mapped_column(Integer, default=2)
    weeks_ahead: Mapped[int] = mapped_column(Integer, default=26)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    created_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    last_access_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    access_count: Mapped[int] = mapped_column(Integer, default=0)


class PostShareAccess(Base):
    """Registro accessi ai link in sola lettura."""
    __tablename__ = "post_share_accesses"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    link_id: Mapped[int] = mapped_column(ForeignKey("post_share_links.id", ondelete="CASCADE"), index=True)
    at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, index=True)
    ip: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    user_agent: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)


# ── v3.5.0-alpha.172.315 — Registro copie (porting Frame MAM, fase 3) ──
# Una riga = una copia/backup (YoYotta, MHL o manuale). Sorgente e
# destinazione restano come testo del report; i supporti vengono collegati
# per nome (label / volume / barcode) quando l'abbinamento è univoco.
# report_sha256 = impronta del file importato: lo stesso report non entra due
# volte, così si può reimportare l'intera cartella dei report.
class PhysicalCopy(Base):
    __tablename__ = "physical_copies"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    copied_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, index=True)
    job_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    project_id: Mapped[Optional[int]] = mapped_column(ForeignKey("projects.id"), nullable=True, index=True)
    project_label: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)     # testo dal report
    production_label: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)  # testo dal report
    source: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    destination: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    source_asset_id: Mapped[Optional[int]] = mapped_column(ForeignKey("physical_assets.id"), nullable=True, index=True)
    dest_asset_id: Mapped[Optional[int]] = mapped_column(ForeignKey("physical_assets.id"), nullable=True, index=True)
    file_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    size_gb: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    checksum_types: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)  # es. "MD5 + xxHash"
    verification: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)    # ok | error | altro testo
    operator: Mapped[Optional[str]] = mapped_column(String(160), nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    origin: Mapped[str] = mapped_column(String(20), default="manual")  # manual | yoyotta_csv | yoyotta_web | mhl
    report_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    report_sha256: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    created_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    deleted_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, index=True)


# ── F1 (spec 2026-06-10) — Storage facility + agent + coda comandi ─────────
class StorageVolume(Base):
    """Volume montato della facility (SAN/NAS). Per-TENANT: la SAN è
    infrastruttura, i progetti si agganciano via convenzione path
    (watch_dirs tipo /OUT/{project_code}/) + override per-progetto futuro."""
    __tablename__ = "storage_volumes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    name: Mapped[str] = mapped_column(String(120))
    mount_path: Mapped[str] = mapped_column(String(512))
    watch_dirs: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)
    read_only: Mapped[bool] = mapped_column(Boolean, default=True)
    total_gb: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    free_gb: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    # F3 (spec 2026-06-11) — abilita generazione preview automatica su ingest
    auto_preview: Mapped[bool] = mapped_column(Boolean, default=False,
                                               server_default="0")
    # v3.5.0-alpha.172.363 — cartelle osservate: ogni N minuti il server accoda
    # una scansione all'agente (0/None = solo "Scansiona ora").
    watch_interval_min: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    last_scan_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)


class AssetProject(Base):
    """v3.5.0-alpha.172.363 — un asset digitale può riguardare più progetti
    (es. un master riusato). Asset.project_id resta il progetto principale."""
    __tablename__ = "asset_projects"
    __table_args__ = (UniqueConstraint("asset_id", "project_id", name="uq_asset_project"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    asset_id: Mapped[int] = mapped_column(ForeignKey("assets.id"), index=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)


class AgentNode(Base):
    """Agent facility registrato. Token mostrato UNA volta al create,
    su DB solo sha256. Connessione SOLO outbound (agent → Claqo)."""
    __tablename__ = "agent_nodes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    name: Mapped[str] = mapped_column(String(120))
    auth_token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    last_heartbeat_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    version: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    capabilities: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)


class AgentJob(Base):
    """Coda comandi Claqo → agent. Agent polla, esegue, riporta.
    agent_id NULL = qualsiasi agent del tenant può prenderlo."""
    __tablename__ = "agent_jobs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    agent_id: Mapped[Optional[int]] = mapped_column(ForeignKey("agent_nodes.id"), nullable=True, index=True)
    type: Mapped[AgentJobType] = mapped_column(SAEnum(AgentJobType), index=True)
    payload: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    status: Mapped[AgentJobStatus] = mapped_column(
        SAEnum(AgentJobStatus), default=AgentJobStatus.queued,
        server_default="queued", index=True)
    progress: Mapped[int] = mapped_column(Integer, default=0)
    result: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    requested_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    asset_id: Mapped[Optional[int]] = mapped_column(ForeignKey("assets.id"), nullable=True, index=True)
    physical_asset_id: Mapped[Optional[int]] = mapped_column(ForeignKey("physical_assets.id"), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, index=True)
    claimed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)


# v3.5.0-alpha.66.9 — JobDeliverable: nodo di produzione tra JobCostLine
# (riga prezzo cliente) e Asset/PhysicalAsset (file/supporto consegnato).
# - spec_json cristallizza le specifiche tecniche dal DeliveryTemplate
#   al momento della pianificazione.
# - status traccia il workflow main: planned → in_progress → qc → delivered → closed.
#   In stato `qc`, qc_substatus differenzia in_progress/passed/rejected (Bundle I α.172.89).
# - Booking.job_deliverable_id collega le ore di produzione a questo deliverable
#   per calcolare l'hardcost interno (ore × Resource.internal_cost_hourly).
# - Asset.job_deliverable_id (digital) o PhysicalAsset.job_deliverable_id
#   (fisico) — mutually exclusive a livello di "file consegnato".
class JobDeliverable(SyncIdentityMixin, Base):
    __tablename__ = "job_deliverables"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id"), index=True)
    job_cost_line_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("job_cost_lines.id"), nullable=True, index=True
    )
    price_item_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("price_items.id"), nullable=True, index=True
    )
    # Identità
    name: Mapped[str] = mapped_column(String(255))           # es. "DCP INTEROP 2K — Featurette IT"
    file_naming: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    # Natura: digital o physical (mutually exclusive)
    nature: Mapped[DeliverableNature] = mapped_column(
        SAEnum(DeliverableNature), default=DeliverableNature.digital, index=True
    )
    # Specifiche tecniche
    delivery_template_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("delivery_templates.id"), nullable=True
    )
    # v3.5.0-alpha.172.115 (Tier 2.5) — FK al DeliveryItem strutturato che
    # specifica le tech specs di questo file consegnato. Convive con
    # spec_json (legacy 8-block JSON) per back-compat; in futuro UI nuovo
    # deliverable popola SOLO delivery_item_id e legge specs via join.
    delivery_item_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("delivery_items.id"), nullable=True, index=True,
    )
    # α.172.202 — Override audio per-consegna, selezionabile in planning.
    # Indipendente dal preset del DeliveryItem (capitolato): il producer può
    # scegliere qui un preset diverso senza toccare il capitolato condiviso.
    # Le tracce concrete vivono in AudioTrackSpec con job_deliverable_id set.
    audio_config_preset_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("audio_config_presets.id"), nullable=True
    )
    audio_config_code: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    # α.172.202 — Etichetta sezione (es. "SKY", "NBCU") ereditata diretta dalla
    # QuoteLine sorgente al convert. Denormalizzata per badge + filtro in planning
    # deliverables senza join sulla quote (che può essere modificata/cestinata).
    section_label: Mapped[Optional[str]] = mapped_column(String(120), nullable=True, index=True)
    spec_json: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    # Produzione
    primary_resource_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("resources.id"), nullable=True, index=True
    )
    estimated_hours: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # Output / asset bridge (FK separate per chiarezza; popolato uno solo)
    digital_asset_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("assets.id"), nullable=True
    )
    physical_asset_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("physical_assets.id"), nullable=True
    )
    asset_locked_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    # QC AI
    qc_report_json: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    qc_run_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    qc_run_by_user_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id"), nullable=True
    )
    # Stato e date
    status: Mapped[DeliverableStatus] = mapped_column(
        SAEnum(DeliverableStatus), default=DeliverableStatus.planned, index=True
    )
    # v3.5.0-alpha.172.89 (Bundle I) — Substatus QC nullable.
    # Valido solo quando status == DeliverableStatus.qc. Su qualsiasi altro main
    # status il valore va resettato a None (vincolo applicativo, validato in
    # update_deliverable router).
    qc_substatus: Mapped[Optional[QCSubstatus]] = mapped_column(
        SAEnum(QCSubstatus), nullable=True, index=True
    )
    target_delivery_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    delivered_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    accepted_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, onupdate=now_utc)
    deleted_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, index=True)

    # ── v3.5.0-alpha.172 Restructure: maturato + billing per deliverable ──
    # quote_line_id: FK alla QuoteLine sorgente al convert quote→job.
    # Permette mapping deliverable ↔ QuoteAdvanceAllocation (acconti).
    quote_line_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("quote_lines.id"), nullable=True, index=True
    )
    # Unità del prezzo (mirror di QuoteLine.unit / PriceItem.unit).
    # Es. "pc", "TB", "allow", "shot", "lot", "lump", "version", "fix", "GB".
    # NON time-based (hr/day restano nelle JCL).
    unit: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    unit_price: Mapped[float] = mapped_column(
        Float, nullable=False, default=0.0, server_default="0"
    )
    # Classificazione semantica (derivata da PriceItem.unit_nature al create).
    unit_nature: Mapped[DeliverableUnitNature] = mapped_column(
        SAEnum(DeliverableUnitNature), default=DeliverableUnitNature.deliverable_qty,
        server_default="deliverable_qty", index=True,
    )
    # quantity_planned: qty quotata (in unità sopra). Per scelta architetturale
    # restructure 2026-05-20, è SEMPRE 1.0 perché creiamo 1 row per ogni qty
    # unitaria della QuoteLine. Lasciato float per flessibilità futura.
    quantity_planned: Mapped[float] = mapped_column(
        Float, nullable=False, default=1.0, server_default="1"
    )
    # quantity_delivered: incrementato manualmente dal producer alla conferma
    # consegna (deliverable_qty/manual_allow) o via auto-fill (MHL/scan per
    # deliverable_volume). Max = quantity_planned (vincolo applicativo).
    quantity_delivered: Mapped[float] = mapped_column(
        Float, nullable=False, default=0.0, server_default="0"
    )
    total_quoted: Mapped[float] = mapped_column(
        Float, nullable=False, default=0.0, server_default="0"
    )
    total_accrued: Mapped[float] = mapped_column(
        Float, nullable=False, default=0.0, server_default="0"
    )
    total_cost_accrued: Mapped[float] = mapped_column(
        Float, nullable=False, default=0.0, server_default="0"
    )
    accrued_stale: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    # Conferma manuale producer (timestamp + user). Popolato al primo
    # quantity_delivered > 0.
    confirmed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    confirmed_by_user_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id"), nullable=True
    )
    # Billing parallel a JCL.
    billing_status: Mapped[DeliverableBillingStatus] = mapped_column(
        SAEnum(DeliverableBillingStatus), default=DeliverableBillingStatus.not_billed,
        server_default="not_billed", index=True,
    )
    billing_batch_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("billing_batches.id"), nullable=True, index=True
    )
    billed_amount: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # Soft-delete user attribution (per audit hard-delete admin).
    deleted_by_user_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id"), nullable=True
    )

    # ── v3.5.0-alpha.172.94 Bundle L Stack 1 — Link a DeliveryVariant ──
    # variant_id FK opzionale: quando set, spec_json del deliverable rappresenta
    # SOLO i campi override (parziale). Resolver applica merge:
    #   merged = {**variant.spec_json, **deliverable.spec_json}
    # Snapshot fields copiati da DeliveryVariant al spawn per query veloce
    # (evita JOIN su cost-report / planning filter).
    variant_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("delivery_variants.id"), nullable=True, index=True
    )
    variant_language: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    variant_territory: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    variant_format: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)

    # v3.5.0-alpha.172.13 — relationship esplicita per filtri CR (department/category)
    price_item: Mapped[Optional["PriceItem"]] = relationship(foreign_keys=[price_item_id])
    # α.172.202 — audio override per-consegna
    audio_tracks: Mapped[List["AudioTrackSpec"]] = relationship(
        back_populates="job_deliverable",
        foreign_keys="AudioTrackSpec.job_deliverable_id",
        cascade="all, delete-orphan",
    )
    audio_config_preset: Mapped[Optional["AudioConfigPreset"]] = relationship(
        foreign_keys=[audio_config_preset_id]
    )


# ─────────────────────────────────────────────────────────────────────
# v3.5.0-alpha.172 — Restructure (RESTRUCTURE_2026_05_20.md)
# Pivot M:N booking↔deliverable + deliverable↔asset, slice billing
# parallela, allocation acconto separata, anchor VFXShot, tassonomia
# unit configurabile.
# ─────────────────────────────────────────────────────────────────────

class BookingDeliverable(Base):
    """v3.5.0-alpha.172 — Pivot M:N booking ↔ job_deliverables.
    Sostituisce il vecchio singolo `Booking.job_deliverable_id`.
    Permette ad un booking di servire più deliverables (es. 1 sessione
    color 8h finisce 3 versioni DCP). Cost-side: il costo del booking
    è ripartito EQUAMENTE sui deliverable linkati (vedi
    `deliverable_cost_sync.py`).
    """
    __tablename__ = "booking_deliverables"
    __table_args__ = (
        UniqueConstraint("booking_id", "job_deliverable_id", name="uq_booking_deliverable"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    booking_id: Mapped[int] = mapped_column(
        ForeignKey("bookings.id", ondelete="CASCADE"), index=True
    )
    job_deliverable_id: Mapped[int] = mapped_column(
        ForeignKey("job_deliverables.id", ondelete="CASCADE"), index=True
    )
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)


class DeliverableAsset(Base):
    """v3.5.0-alpha.172 — Pivot M:N deliverable ↔ asset (digital OR physical).
    Estende il singolo `JobDeliverable.digital_asset_id` / `physical_asset_id`
    (mantenuti come primary FK back-compat). Permette link multipli per
    verifica: es. 1 DCP delivery linkato a 2 LTO (master + clone) + 1 MD5.

    Vincolo XOR: per ogni riga, esattamente uno fra `asset_id` (digital) e
    `physical_asset_id` deve essere valorizzato.
    Source: traccia come è nato il link (manuale, MHL Yoyotta, CSV LTO,
    filesystem scan, AI proposal).
    """
    __tablename__ = "deliverable_assets"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # α.172.206 (unificazione link, audit B) — tenant_id denormalizzato dal
    # JobDeliverable parent: il pivot non l'aveva → query (es. dam.py) erano
    # tenant-safe solo per associazione. Settato dal servizio link_asset.
    tenant_id: Mapped[int] = mapped_column(
        ForeignKey("tenants.id"), default=1, index=True, server_default="1"
    )
    job_deliverable_id: Mapped[int] = mapped_column(
        ForeignKey("job_deliverables.id", ondelete="CASCADE"), index=True
    )
    asset_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("assets.id", ondelete="SET NULL"), nullable=True, index=True
    )
    physical_asset_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("physical_assets.id", ondelete="SET NULL"), nullable=True, index=True
    )
    source: Mapped[str] = mapped_column(String(20), default="manual")
    # manual | mhl_yoyotta | csv_lto | fs_scan | ai_proposal
    confirmed_by_user_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id"), nullable=True
    )
    confirmed_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Fase B Media Library — supersede: un asset riprodotto (errore/QC negativo)
    # sostituisce il precedente. Il vecchio link resta come storico.
    superseded_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, index=True)
    superseded_by_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("deliverable_assets.id"), nullable=True
    )
    supersede_reason: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)


class DeliverableSpec(Base):
    """v3.5.0-alpha.172 — Specifiche tecniche estese del deliverable,
    richiamabili in booking (es. modal "Quale spec applichi?").
    Si affianca a `JobDeliverable.spec_json` (libero) per offrire campi
    strutturati con preset reusabili da `delivery_templates`.
    1:1 col deliverable (1 spec primary per deliverable). Multipli=fork
    versioni futuro.
    """
    __tablename__ = "deliverable_specs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job_deliverable_id: Mapped[int] = mapped_column(
        ForeignKey("job_deliverables.id", ondelete="CASCADE"), index=True
    )
    codec: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    resolution: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    framerate: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    color_space: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    audio_config: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    naming_convention: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    target_size_tb: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    target_broadcaster: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    template_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("delivery_templates.id"), nullable=True
    )
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)


class DeliverableBilledSlice(Base):
    """v3.5.0-alpha.172 — Snapshot immutabile della qty_delivered fatturata
    per un deliverable in un batch. Lock anti-modifica analoga a
    `JCLBilledSlice`. Discriminata per entità diversa (deliverable vs JCL).
    """
    __tablename__ = "deliverable_billed_slices"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    job_deliverable_id: Mapped[int] = mapped_column(
        ForeignKey("job_deliverables.id"), index=True
    )
    billing_batch_id: Mapped[int] = mapped_column(
        ForeignKey("billing_batches.id"), index=True
    )
    quantity_billed: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    billed_amount: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    period_start: Mapped[date] = mapped_column(Date)
    period_end: Mapped[date] = mapped_column(Date)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)


class AdvancePaymentDeliverableAllocation(Base):
    """v3.5.0-alpha.172 — Allocazione acconto AP → JobDeliverable.
    Parallela a `AdvancePaymentAllocation` (che è per JCL). Tabella separata
    per evitare polimorfismo SQLAlchemy fragile. CR/finance leggono le 2
    tabelle separatamente.

    Semantica `amount` autoritativa (coperto in EUR sulla riga deliverable);
    `pct` derivato auto da listener (mantiene allineato a AP.amount).
    Vincoli applicativi: 0 ≤ amount ≤ deliverable.total_quoted (no over-cov),
    Σ amount per AP ≤ AP.amount (no over-alloc).
    """
    __tablename__ = "advance_payment_deliverable_allocations"
    __table_args__ = (
        UniqueConstraint("advance_payment_id", "job_deliverable_id", name="uq_ap_alloc_deliv"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    advance_payment_id: Mapped[int] = mapped_column(
        ForeignKey("advance_payments.id", ondelete="CASCADE"), index=True
    )
    job_deliverable_id: Mapped[int] = mapped_column(
        ForeignKey("job_deliverables.id", ondelete="CASCADE"), index=True
    )
    amount: Mapped[float] = mapped_column(Float, default=0.0)
    pct: Mapped[Optional[float]] = mapped_column(Float, default=0.0, nullable=True)
    sort_order: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)


class VFXShot(Base):
    """v3.5.0-alpha.172 — Anchor point per VFX shot tracking.
    Schema minimo, logica completa rinviata a sprint dedicato.
    Asset_id link è opzionale (futuro: asset = render finale dello shot).
    """
    __tablename__ = "vfx_shots"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job_deliverable_id: Mapped[int] = mapped_column(
        ForeignKey("job_deliverables.id", ondelete="CASCADE"), index=True
    )
    code: Mapped[str] = mapped_column(String(50))
    status: Mapped[str] = mapped_column(String(20), default="pending")
    # pending | in_progress | rendered | approved | rejected
    asset_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("assets.id", ondelete="SET NULL"), nullable=True
    )
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=now_utc, onupdate=now_utc
    )


class PricelistUnit(Base):
    """v3.5.0-alpha.172 — Tassonomia unit listino configurabile.
    Una row per ogni unit valida (hr, day, pc, TB, ecc.). La colonna
    `nature` determina il workflow CR/billing (JCL vs Deliverable).
    Tenant-scoped (default tenant=1 con preset condiviso al seed).
    """
    __tablename__ = "pricelist_units"
    __table_args__ = (
        UniqueConstraint("tenant_id", "code", name="uq_pricelist_unit"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    code: Mapped[str] = mapped_column(String(20))         # hr | day | pc | TB | ...
    label: Mapped[str] = mapped_column(String(60))        # "Ora" | "Pezzo" | "Terabyte"
    nature: Mapped[DeliverableUnitNature] = mapped_column(
        SAEnum(DeliverableUnitNature), index=True
    )
    sort_order: Mapped[int] = mapped_column(Integer, default=100)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)


# ── AI ASSISTANT (storico conversazioni) ─────────────────────

class AIConversation(Base):
    __tablename__ = "ai_conversations"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    # Contesto opzionale
    project_id: Mapped[Optional[int]] = mapped_column(ForeignKey("projects.id"), nullable=True)
    quote_id: Mapped[Optional[int]] = mapped_column(ForeignKey("quotes.id"), nullable=True)
    job_id: Mapped[Optional[int]] = mapped_column(ForeignKey("jobs.id"), nullable=True)
    title: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    # v3.5.0 — stato del loop tool_use serializzato (lista messages canonica
    # formato Anthropic: blocks misti text/tool_use/tool_result). Persistito
    # SOLO quando il loop si è interrotto in attesa che l'utente applichi una
    # mutation; ripreso al successivo /apply per continuare il ragionamento.
    tool_state: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    messages: Mapped[List["AIMessage"]] = relationship(back_populates="conversation", cascade="all, delete-orphan")


class AIMessage(Base):
    __tablename__ = "ai_messages"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    conversation_id: Mapped[int] = mapped_column(ForeignKey("ai_conversations.id"))
    role: Mapped[str] = mapped_column(String(20))   # user | assistant | system
    content: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    conversation: Mapped["AIConversation"] = relationship(back_populates="messages")


# ── AI SETTINGS PER-UTENTE ───────────────────────────────────
#
# Ogni utente può configurare le proprie credenziali per più provider
# (Claude, OpenAI, Gemini, Perplexity, Ollama). La api_key è cifrata
# (Fernet, chiave AI_KEY_ENCRYPTION_KEY in .env). Il provider attivo
# è scelto via User.active_ai_provider.

class UserAISettings(Base):
    __tablename__ = "user_ai_settings"
    __table_args__ = (UniqueConstraint("user_id", "provider", name="uq_user_provider"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    provider: Mapped[str] = mapped_column(String(32))   # claude|openai|gemini|perplexity|ollama
    api_key_encrypted: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    model: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    base_url: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)  # Ollama
    verified_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc,
                                                 onupdate=now_utc)
    user: Mapped["User"] = relationship(back_populates="ai_settings")


class AIModelCatalog(Base):
    """α.172.330 — Modelli offerti dai fornitori AI, letti dalle loro API
    (`app/services/ai_models_catalog.py`). Dato pubblico del fornitore, non
    dell'azienda: nessun tenant. `scope` distingue i server Ollama (base_url);
    vuoto per i fornitori cloud. `quirks` = parametri che il modello ha
    rifiutato in produzione (es. {"no_sampling": true})."""
    __tablename__ = "ai_model_catalog"
    __table_args__ = (UniqueConstraint("provider", "scope", "model_id", name="uq_ai_model_catalog"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    provider: Mapped[str] = mapped_column(String(32), index=True)
    scope: Mapped[str] = mapped_column(String(255), default="")
    model_id: Mapped[str] = mapped_column(String(128))
    display_name: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    released_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    max_input_tokens: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    max_output_tokens: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    capabilities: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    quirks: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    retired_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)


# ── Connettore MCP per Claude (α.172.334) ─────────────────────
# Vedi app/services/mcp_auth.py e app/routers/mcp.py. Claqo è un server MCP:
# l'app Claude (web/desktop/mobile, account personali e Team) lo usa con OAuth
# (login Claqo); l'estensione locale per Claude Desktop con un token personale.
# Tutti i token sono salvati solo come SHA-256.

class McpOAuthClient(Base):
    """Client OAuth registrato dinamicamente (RFC 7591), es. claude.ai."""
    __tablename__ = "mcp_oauth_clients"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    client_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    client_secret_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    client_name: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    redirect_uris: Mapped[list] = mapped_column(JSON, default=list)
    auth_method: Mapped[str] = mapped_column(String(32), default="none")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    last_used_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)


class McpAuthCode(Base):
    """Codice di autorizzazione OAuth (monouso, 10 minuti, PKCE S256)."""
    __tablename__ = "mcp_auth_codes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    client_id: Mapped[str] = mapped_column(String(64), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1)
    redirect_uri: Mapped[str] = mapped_column(String(500))
    code_challenge: Mapped[str] = mapped_column(String(128))
    resource: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    scope: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    used_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)


class McpToken(Base):
    """Token del connettore. kind: "pat" (personale, estensione locale),
    "access" (OAuth, 1 ora), "refresh" (OAuth, 30 giorni, ruotato: il riuso
    di un refresh già usato revoca tutta la famiglia `family_id`)."""
    __tablename__ = "mcp_tokens"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    kind: Mapped[str] = mapped_column(String(16), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    token_prefix: Mapped[str] = mapped_column(String(16))
    label: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    client_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    family_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    resource: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    last_used_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    last_used_ip: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    used_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)


# ── AI ACTION (pattern AI propone, utente dispone) ───────────
#
# Ogni azione che l'AI suggerisce (creare cliente, voce listino, riga quote, ecc.)
# viene salvata qui in stato "proposed". L'utente conferma → "applied" o
# rifiuta → "rejected". Niente esecuzione senza conferma esplicita.

class AIAction(Base):
    __tablename__ = "ai_actions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    conversation_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("ai_conversations.id"), nullable=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    action_type: Mapped[str] = mapped_column(String(64))
    # propose_price_item | propose_client | propose_quote_line |
    # propose_project_metadata | web_search
    payload: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # JSON serializzato
    status: Mapped[str] = mapped_column(String(20), default="proposed")
    # proposed | applied | rejected | failed
    result: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    applied_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    # v3.5.0 — id del tool_use Anthropic/OpenAI/Gemini che ha generato questa
    # azione, necessario per costruire il tool_result al momento dell'Apply
    # e riprendere correttamente il loop tool_use. NULL per le azioni create
    # via il vecchio path markdown ```action``` (Ollama/Perplexity legacy).
    tool_use_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)


# ── AI USAGE LOG (v3.5.0-alpha.66.16.4 — sprint R10) ─────────
#
# Una riga per ogni call API a un provider AI (Claude/OpenAI/Gemini/...).
# Sostituisce il logger.info ad-hoc α.66.14.7 con audit persistente per:
# - Costo per user/tenant/periodo (billing AI interno + reportistica)
# - Hit ratio prompt cache reale
# - Rate limiting per-user (futuro: cap token/giorno)
# - Debug latenza/errori
#
# Una conversazione N-turn produce N righe (un turno = una request HTTP
# al provider). NULL su user_id se chiamata system (es. enrich_client).

class AIUsageLog(Base):
    __tablename__ = "ai_usage_logs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)
    conversation_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("ai_conversations.id"), nullable=True, index=True
    )
    # Provider e modello effettivi al momento della call (non per-utente:
    # un user può cambiare provider e voglio sapere chi ha pagato cosa).
    provider: Mapped[str] = mapped_column(String(32))  # claude | openai | ollama | gemini | perplexity
    model: Mapped[str] = mapped_column(String(64))
    # Token reali da `resp.usage` (Anthropic/OpenAI/Gemini hanno tutti questo).
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    # Specifici Anthropic prompt caching (α.66.14.7). 0 se provider non supporta.
    cache_read_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cache_create_tokens: Mapped[int] = mapped_column(Integer, default=0)
    # Costo USD calcolato lato app via tabella prezzi
    # (`app.services.ai_provider.compute_cost_usd`). Float, non Decimal:
    # microcent precision OK per analytics; Decimal solo per fatturazione.
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    # Tipo call: "chat_with_tools" | "complete" | "chat" | "extract_json_with_web_search"
    call_kind: Mapped[str] = mapped_column(String(32), default="chat_with_tools")
    # Errore o stop_reason (es. "end_turn", "tool_use", "max_tokens", "error:...")
    stop_reason: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    duration_ms: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, index=True)


# ── NOTIFICATIONS (v3.4.27) ──────────────────────────────────
#
# Sistema generico di notifiche utente. Ogni evento "interessante" del
# sistema (richiesta ferie pending, conflitto booking, deadline progetto, ecc.)
# emette una Notification per ciascun destinatario. Il client UI le mostra
# con un badge counter sulla campanella in topbar e un drawer laterale.
#
# Pattern: una row per destinatario (multi-recipient = N rows). Più semplice
# per unread_count e mark_read. Il payload JSON contiene riferimenti
# strutturati all'entità (es. {"unavailability_id": 42}).

class Notification(Base):
    __tablename__ = "notifications"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    actor_user_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id"), nullable=True)
    kind: Mapped[str] = mapped_column(String(64), index=True)
    severity: Mapped[str] = mapped_column(String(20), default="info")
    title: Mapped[str] = mapped_column(String(255))
    body: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    link: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    payload: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    is_read: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    is_archived: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, index=True)
    read_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    # v3.5.0-alpha.172.317 — email riassuntiva (porting Frame MAM, fase 5):
    # l'utente vuole questa notifica anche via email; emailed_at = già inclusa.
    email_pending: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    emailed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    user: Mapped["User"] = relationship(foreign_keys=[user_id])
    actor: Mapped[Optional["User"]] = relationship(foreign_keys=[actor_user_id])


# ── v3.5.0-alpha.172.317 — "Segui" e preferenze notifiche (porting Frame MAM, fase 5) ──
# Preferenze per tipo di notifica dell'archivio: {kind: {app, email, device}}.
# Un tipo assente = valori predefiniti (vedi app/services/archive_notify.py).
class NotificationPreference(Base):
    __tablename__ = "notification_preferences"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), unique=True, index=True)
    types: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    only_followed: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, onupdate=now_utc)


# ── v3.5.0-alpha.172.318 — Sessioni e registro accessi (porting Frame MAM, fase 6) ──
# Sessione lato server: il JWT porta `sid`; una sessione revocata, scaduta
# (durata massima) o inattiva (nessuna attività dell'utente) non vale più.
class UserSession(Base):
    __tablename__ = "user_sessions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sid: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    method: Mapped[str] = mapped_column(String(20), default="password")  # password | password+2fa
    mfa_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    ip: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    user_agent: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)        # qualsiasi richiesta
    last_activity_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)    # azioni dell'utente
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, index=True)
    revoked_reason: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)  # logout | idle | expired | admin | disabled | password


# Registro accessi e sicurezza (append-only, conservato 13 mesi).
class SecurityEvent(Base):
    __tablename__ = "security_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)
    email: Mapped[Optional[str]] = mapped_column(String(255), nullable=True, index=True)
    kind: Mapped[str] = mapped_column(String(40), index=True)
    ip: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    user_agent: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    method: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    detail: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    actor_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, index=True)


# Cosa segue un utente: produzione (client), progetto, supporto (asset).
class EntityFollow(Base):
    __tablename__ = "entity_follows"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    target_type: Mapped[str] = mapped_column(String(20))  # client | project | asset
    target_id: Mapped[int] = mapped_column(Integer, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)

    __table_args__ = (UniqueConstraint("user_id", "target_type", "target_id", name="uq_entity_follow"),)


# ── SCHEDA TECNICA PROGETTO (v3.4.31) ────────────────────────
#
# Scheda tecnica/workflow sheet di un progetto: catena di lavorazione
# (camere, audio, look, storage, dailies, crew, process). Schema flessibile
# JSON per gestire varianti tra case di post diverse senza rigidare lo schema.
# 1:1 con Project. Pubblicabile come link readonly con token UUID + scadenza.
# Distinguere da DeliveryTemplate: questa è la *catena di produzione*, l'altro
# è la *spec di consegna* (Netflix/A24/ecc.).

class ProjectTechSheet(Base):
    __tablename__ = "project_tech_sheets"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id"), unique=True, index=True)
    delivery_template_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("delivery_templates.id"), nullable=True)

    # Stato e versionamento
    version: Mapped[str] = mapped_column(String(50), default="0.1")
    status: Mapped[str] = mapped_column(String(20), default="draft")  # draft|preview|approved
    approved_by_user_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id"), nullable=True)
    approved_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    # Pubblicazione readonly via link
    public_token: Mapped[Optional[str]] = mapped_column(String(64), unique=True, nullable=True, index=True)
    is_public_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    published_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    # Pubblicazione EDITABLE via link (α.172.28)
    edit_token: Mapped[Optional[str]] = mapped_column(String(64), unique=True, nullable=True, index=True)
    is_public_edit_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    edit_expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    edit_published_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    # Dati strutturati (vedi tech_sheet_schema docstring per layout)
    # general / cameras / audio / looks / storage / dailies / folder_struct / contacts / process / notes
    data: Mapped[dict] = mapped_column(JSON, default=dict)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, onupdate=now_utc)

    project: Mapped["Project"] = relationship()
    delivery_template: Mapped[Optional["DeliveryTemplate"]] = relationship()
    edit_logs: Mapped[list["TechSheetEditLog"]] = relationship(
        back_populates="tech_sheet", cascade="all, delete-orphan",
        order_by="desc(TechSheetEditLog.edited_at)",
    )


class TechSheetFieldOption(Base):
    """Opzione dropdown configurabile per campi scheda tecnica (α.172.34).

    Pannello admin in /settings → "Scheda tecnica" permette di gestire le
    liste di valori ammessi per ciascun field_path (es. `cameras.codec`,
    `dailies.editorial_format`). Quando esistono options per un field_path,
    l'editor scheda tecnica rende un `<select>` strict (no free text).
    Quando nessuna option → input text free come default.

    Seed iniziale: scope Netflix delivery (codec, proxies, dailies).
    """
    __tablename__ = "tech_sheet_field_options"
    __table_args__ = (
        UniqueConstraint("tenant_id", "field_path", "value", name="uq_tsfo_tenant_path_value"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    field_path: Mapped[str] = mapped_column(String(120), index=True)  # es. "cameras.codec"
    value: Mapped[str] = mapped_column(String(200))  # valore salvato
    label: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)  # display (default = value)
    sort_order: Mapped[int] = mapped_column(Integer, default=0, index=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    created_by_user_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id"), nullable=True,
    )


class TechSheetEditLog(Base):
    """Audit log modifiche scheda tecnica via link pubblico editabile (α.172.28)."""
    __tablename__ = "tech_sheet_edit_logs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tech_sheet_id: Mapped[int] = mapped_column(
        ForeignKey("project_tech_sheets.id"), index=True)
    editor_name: Mapped[str] = mapped_column(String(200))
    editor_email: Mapped[str] = mapped_column(String(200), index=True)
    ip_address: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    section_keys: Mapped[str] = mapped_column(String(500))  # CSV: "cameras,notes"
    summary: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    edited_at: Mapped[datetime] = mapped_column(
        DateTime, default=now_utc, index=True)

    tech_sheet: Mapped["ProjectTechSheet"] = relationship(back_populates="edit_logs")


# ── SPESE AZIENDALI / POZZO COSTI GENERICI (v3.5.0-alpha.87) ──────────
#
# OverheadCost = costi NON fatturabili al cliente che vivono nel quadro
# finanziario del tenant. Riguardano: manutenzione, licenze software, affitti,
# utenze, stipendi non-billable, formazione, marketing, legal/admin, tasse,
# investimenti CAPEX, acquisto beni durevoli. NON include write-off
# (che restano in LossEntry — single source of truth per perdite su
# fatturazione, evita doppia tracciatura).
#
# Sorgenti possibili (popolazione):
#   - manuale (UI form)
#   - auto da SupplierInvoice senza project/job
#   - auto da Booking kind=internal_maintenance/research/training
#   - auto da PhysicalAsset.unit_cost > tenant.capex_threshold_eur
# In reportistica P&L: aggregato per categoria + periodo + reparto.
# Cashflow: outflow non-job (separato da supplier outflow per job).
#
# is_capex=True attiva tracking ammortamento (useful_life_months + linear).
# is_recurring=True attiva schedule mensile/trimestrale/annuale via next_due_date.

class OverheadCostCategory(str, enum.Enum):
    maintenance      = "maintenance"        # manutenzione attrezzature/sale
    software_license = "software_license"   # canoni software
    rent_utilities   = "rent_utilities"     # affitto + bollette
    staff_overhead   = "staff_overhead"     # stipendi non-billable
    capex            = "capex"              # piani investimenti / beni durevoli capitalizzati
    training         = "training"           # corsi/certificazioni staff
    marketing        = "marketing"          # pubblicità/web/eventi
    legal_admin      = "legal_admin"        # commercialista, avvocato, consulenza
    bank_fees        = "bank_fees"          # commissioni bancarie
    tax              = "tax"                # IRES/IRAP/altre tasse (non IVA)
    other            = "other"


class RecurrenceInterval(str, enum.Enum):
    monthly   = "monthly"
    quarterly = "quarterly"
    yearly    = "yearly"


class OverheadCost(Base):
    __tablename__ = "overhead_costs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    code: Mapped[str] = mapped_column(String(40), unique=True, index=True)  # OH-YYYY-NNNN
    category: Mapped[OverheadCostCategory] = mapped_column(
        SAEnum(OverheadCostCategory), index=True
    )
    title: Mapped[str] = mapped_column(String(255))
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Importi
    amount_net: Mapped[float] = mapped_column(Float, default=0.0)
    vat_rate: Mapped[float] = mapped_column(Float, default=22.0)
    amount_vat: Mapped[float] = mapped_column(Float, default=0.0)
    amount_total: Mapped[float] = mapped_column(Float, default=0.0)
    cost_date: Mapped[date] = mapped_column(Date, index=True)
    # Ricorrenti (template + scheduling)
    is_recurring: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    recurrence_interval: Mapped[Optional[RecurrenceInterval]] = mapped_column(
        SAEnum(RecurrenceInterval), nullable=True
    )
    next_due_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True, index=True)
    # parent_recurring_id: punta al template "master" per istanze auto-generate
    parent_recurring_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("overhead_costs.id"), nullable=True
    )
    # CAPEX (ammortamento)
    is_capex: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    useful_life_months: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    amortization_method: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)  # 'linear' | 'accelerated'
    asset_acquisition_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    # Link contestuali (tutti opzionali, popolati al feed automatico)
    department_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("departments.id"), nullable=True, index=True
    )
    supplier_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("suppliers.id"), nullable=True, index=True
    )
    supplier_invoice_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("supplier_invoices.id"), nullable=True, index=True
    )
    booking_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("bookings.id"), nullable=True, index=True
    )
    physical_asset_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("physical_assets.id"), nullable=True, index=True
    )
    source_project_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("projects.id"), nullable=True, index=True
    )
    # Audit
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    created_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, onupdate=now_utc)
    deleted_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, index=True)
    deleted_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    # Relationships
    department: Mapped[Optional["Department"]] = relationship(foreign_keys=[department_id])
    supplier: Mapped[Optional["Supplier"]] = relationship(foreign_keys=[supplier_id])
    supplier_invoice: Mapped[Optional["SupplierInvoice"]] = relationship(foreign_keys=[supplier_invoice_id])


# ── ANOMALY WORKFLOW (v3.5.0-alpha.89, sprint S4) ──────────────────
#
# Stateful workflow per anomalie fatturazione. Pre-α.89 le anomalie erano
# calcolate stateless (vedi /finance/api/anomalies/*) — riemergevano a ogni
# refresh e non c'era track di quali fossero già gestite. Ora ogni anomalia
# rilevata diventa una AnomalyEntry (open/handled/dismissed) con audit
# trail dell'azione applicata (rimanda commerciale / rivaluta producer /
# write-off perso / costo aziendale).
#
# Detector: scanner idempotente che genera AnomalyEntry da:
# - JCLBilledSlice + done post-billed → extra_after_billed
# - JobCostLine quantity_actual > quantity_quoted → sforamento_monte_ore
# - JobCostLine is_extra=True senza quote_line_id → extra (over-budget)
# - Invoice due_date < today + status != paid → mancato_recupero
# - Quote vs Job consuntivo > threshold → quote_discrepancy
#
# `dedup_key` (anomaly_type + source_kind + source_id) garantisce
# idempotenza: re-detect non duplica righe esistenti, riapre solo se
# precedentemente dismissed.

class AnomalyType(str, enum.Enum):
    """6 tipi di anomalie fatturazione tracciate (tassonomia ticket Matteo
    12 mag 2026 + cost_drift α.117)."""
    extra_after_billed = "extra_after_billed"        # done emerso dopo slice fatturata
    sforamento_monte_ore = "sforamento_monte_ore"    # quantity_actual > quoted
    quote_discrepancy = "quote_discrepancy"          # quote ufficiale ≠ consuntivo Job
    mancato_recupero = "mancato_recupero"            # fattura scaduta, status != paid
    over_budget = "over_budget"                      # extra puro (is_extra=True, no quote_line)
    # v3.5.0-alpha.117 — cost stimato vs reale da fatture passive (Q11 finance)
    cost_estimate_vs_real_drift = "cost_estimate_vs_real_drift"  # |external-accrued|/accrued > threshold


class AnomalyStatus(str, enum.Enum):
    open = "open"            # rilevata, da gestire
    handled = "handled"      # azione applicata
    dismissed = "dismissed"  # ignorata (falso positivo o gestita altrove)


class AnomalyAction(str, enum.Enum):
    """Azione applicata per chiudere l'anomalia (tracking audit)."""
    rimanda_commerciale = "rimanda_commerciale"   # ritorna al commerciale per ridiscutere col cliente
    rivaluta_producer = "rivaluta_producer"        # producer rivaluta budget/scope
    write_off_loss = "write_off_loss"              # → LossEntry (perso, non recuperato)
    overhead_cost = "overhead_cost"                # → OverheadCost (spesa aziendale ricorrente/strutturale)
    auto_resolved = "auto_resolved"                # v3.5.0-alpha.119 — chiusa dal detector (causa rimossa, drift rientrato, ecc.)


class AnomalySourceKind(str, enum.Enum):
    """Tipo dell'entità sorgente. Polymorphic: source_id punta al record di
    questo tipo. Lookup viene fatto lato detector/action handler."""
    jcl = "jcl"                          # JobCostLine
    job = "job"                          # Job (per quote_discrepancy)
    invoice = "invoice"                  # Invoice (per mancato_recupero)
    supplier_invoice = "supplier_invoice"  # SupplierInvoice (per fatture passive scadute)
    billed_slice = "billed_slice"        # JCLBilledSlice (per extra_after_billed)


class AnomalyEntry(Base):
    """Singola anomalia rilevata sul workflow fatturazione. Stateful:
    open → handled (con action+target) | dismissed.

    Idempotenza detect: `dedup_key` univoca per (tenant, type, source).
    Re-scan non duplica; riapre solo se l'anomalia era dismissed e il
    dato sottostante è cambiato (es. nuovo over-budget dopo aggiornamento)."""
    __tablename__ = "anomaly_entries"
    # v3.5.0-alpha.91 audit fix P0: la UNIQUE su (tenant_id, dedup_key)
    # era documentata in commento ma non costruita lato DB → due detect
    # paralleli passavano il check db.query().first() e creavano duplicati.
    # Ora la garanzia di idempotenza è enforced dal DB.
    __table_args__ = (
        UniqueConstraint("tenant_id", "dedup_key", name="uq_anomaly_tenant_dedup"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)

    anomaly_type: Mapped[AnomalyType] = mapped_column(SAEnum(AnomalyType), index=True)
    source_kind: Mapped[AnomalySourceKind] = mapped_column(SAEnum(AnomalySourceKind), index=True)
    source_id: Mapped[int] = mapped_column(Integer, index=True)
    # Idempotency key: "{type}:{source_kind}:{source_id}". UNIQUE per tenant
    # (enforced via __table_args__ UniqueConstraint).
    dedup_key: Mapped[str] = mapped_column(String(120), index=True)

    # Contesto denormalizzato per query veloci (no join). Aggiornato a ogni detect.
    project_id: Mapped[Optional[int]] = mapped_column(ForeignKey("projects.id"), nullable=True, index=True)
    job_id: Mapped[Optional[int]] = mapped_column(ForeignKey("jobs.id"), nullable=True, index=True)
    client_id: Mapped[Optional[int]] = mapped_column(ForeignKey("clients.id"), nullable=True, index=True)

    amount: Mapped[float] = mapped_column(Float, default=0.0)  # valore monetario in gioco
    description: Mapped[str] = mapped_column(String(500))
    detected_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, index=True)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)

    # Stato + azione
    status: Mapped[AnomalyStatus] = mapped_column(SAEnum(AnomalyStatus), default=AnomalyStatus.open, index=True)
    handled_action: Mapped[Optional[AnomalyAction]] = mapped_column(SAEnum(AnomalyAction), nullable=True)
    handled_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    handled_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    # Target dell'azione: LossEntry.id per write_off_loss, OverheadCost.id per overhead_cost,
    # null per rimanda_commerciale / rivaluta_producer (sono solo cambio stato workflow).
    handled_target_kind: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    handled_target_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)

    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    project: Mapped[Optional["Project"]] = relationship(foreign_keys=[project_id])
    job: Mapped[Optional["Job"]] = relationship(foreign_keys=[job_id])
    client: Mapped[Optional["Client"]] = relationship(foreign_keys=[client_id])


# ── v3.5.0-alpha.112 — Regole di nomenclatura documenti ─────────────────
# Pannello in /settings consente di definire format dinamici per codici/numeri
# emessi (Quote, BillingBatch, Invoice, Job, ClosingInvoice, ecc.). Le regole
# sono persistite per-tenant e per-doc_type. Il numbering service le legge a
# runtime; se mancanti applica il default storico (back-compat retroattiva).
# Storico NON viene rinumerato.
#
# Variabili supportate nel format_pattern:
#   {YYYY}  anno corrente (4 cifre)
#   {YY}    anno corrente (2 cifre)
#   {MM}    mese (zero-padded)
#   {DD}    giorno (zero-padded)
#   {NNN}   progressivo zero-padded (default 3 cifre)
#   {NN}    progressivo (2 cifre)
#   {NNNN}  progressivo (4 cifre)
#   {PROJECT_CODE}  codice progetto del documento (se applicabile)
#   {CLIENT_CODE}   codice cliente (se applicabile)
class NumberingConfig(Base):
    __tablename__ = "numbering_configs"
    __table_args__ = (
        UniqueConstraint("tenant_id", "doc_type", name="uq_numbering_tenant_doctype"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    # Identificatore canonico del tipo doc — uno tra:
    #   quote, billing_batch, invoice, invoice_closing, invoice_credit_note,
    #   job, cost_report_export, supplier_invoice.
    doc_type: Mapped[str] = mapped_column(String(40), index=True)
    format_pattern: Mapped[str] = mapped_column(String(200))
    reset_yearly: Mapped[bool] = mapped_column(Boolean, default=True)
    # Stato sequenza
    current_year: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    current_seq: Mapped[int] = mapped_column(Integer, default=0)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, onupdate=now_utc)


# v3.5.0-alpha.172.98 (Bundle L Stack 2) — QC event-sourced model.
#
# Tabella append-only: ogni mutazione del workflow QC su un deliverable produce
# un record. La projection materializzata QCReport (sotto) e' aggiornata via
# event listener `after_insert` (vedi app/services/qc_event_listener.py).
# UPDATE/DELETE rifiutati da listener `before_update`/`before_delete`
# (immutability), salvo session option `__qc_admin_override__` per super-admin.
#
# Coerenza con Bundle I: listener aggiorna anche JobDeliverable.qc_substatus +
# qc_run_at + qc_run_by_user_id per back-compat con cascade qc esistente.
#
# qc_number: progressivo intra-deliverable (1, 2, 3 …). Incrementato a ogni
# qc_started. qc_reopened spawna un nuovo qc_started con qc_number successivo.
#
# sequence: ordinamento intra-QC (1 = qc_started, 2 = snapshot_taken, 3 = primo
# errore loggato, ecc.).
#
# payload_json: dict libero. Struttura suggerita per event_type documentata nel
# service `qc_events.py` ma non validata runtime (no jsonschema check per
# performance + flessibilita' UI rich).
class QCEvent(Base):
    __tablename__ = "qc_events"
    __table_args__ = (
        Index("ix_qc_events_deliverable_qc", "deliverable_id", "qc_number", "sequence"),
        Index("ix_qc_events_tenant_occurred", "tenant_id", "occurred_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), index=True)
    deliverable_id: Mapped[int] = mapped_column(
        ForeignKey("job_deliverables.id"), index=True
    )
    asset_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("assets.id"), nullable=True, index=True
    )
    qc_number: Mapped[int] = mapped_column(Integer, index=True)
    sequence: Mapped[int] = mapped_column(Integer)
    event_type: Mapped[QCEventType] = mapped_column(
        SAEnum(QCEventType), index=True
    )
    payload_json: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    operator_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id"), nullable=True
    )
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime, default=now_utc, index=True
    )
    # Provenienza: "manual" | "excel_ingest" | "ai_diff" | "legacy_backfill" | "qc_cascade"
    source: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    source_excel_path: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)


# v3.5.0-alpha.172.98 (Bundle L Stack 2) — Projection materializzata QCEvent.
# Unica row per deliverable_id. Aggiornata da listener `after_insert` su QCEvent.
# Refresh esplicito tramite `qc_events.rebuild_qc_report(deliverable_id)`.
#
# summary_json: cache UI tabellare es. {"errors_by_grade": {1:2, 2:0, 3:1, 4:0},
# "last_5_events": [...], "open_corrections": [...]}.
class QCReport(Base):
    __tablename__ = "qc_reports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), index=True)
    deliverable_id: Mapped[int] = mapped_column(
        ForeignKey("job_deliverables.id"), unique=True, index=True
    )
    last_qc_number: Mapped[int] = mapped_column(Integer, default=0)
    # "in_progress" | "passed" | "failed" | "conditional" | "reopened"
    overall_status: Mapped[str] = mapped_column(String(20), default="in_progress")
    video_errors_count: Mapped[int] = mapped_column(Integer, default=0)
    audio_errors_count: Mapped[int] = mapped_column(Integer, default=0)
    text_errors_count: Mapped[int] = mapped_column(Integer, default=0)
    recommendations_count: Mapped[int] = mapped_column(Integer, default=0)
    notes_count: Mapped[int] = mapped_column(Integer, default=0)
    open_corrections_count: Mapped[int] = mapped_column(Integer, default=0)
    signoffs_count: Mapped[int] = mapped_column(Integer, default=0)
    max_grade: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    last_operator_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id"), nullable=True
    )
    last_event_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    last_event_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("qc_events.id"), nullable=True
    )
    summary_json: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=now_utc, onupdate=now_utc
    )


# ── KDM/DKDM request tracking (v3.5.0-alpha.172.226) ──────────────────
# Tracking-only: nessuna crypto. Vedi docs/superpowers/specs/2026-06-19-kdm-dkdm-request-design.md

KDM_REQUEST_TYPES = ("kdm", "dkdm")
KDM_STATUSES = ("received", "matched", "keys_pending", "generated",
                "delivered", "confirmed", "rejected", "expired")
CPL_SOURCES = ("parsed_xml", "agent_scan", "manual", "fuzzy")
SERVER_MANUFACTURERS = ("dolby", "christie", "gdc", "barco", "sony", "qube", "other")
FACILITY_KINDS = ("cinema", "distributor")
KDM_DELIVERY_METHODS = ("email", "portal", "aspera", "usb")


class DcpCpl(Base):
    """Metadati CPL di un DCP esistente, legati al delivery item DCP."""
    __tablename__ = "dcp_cpls"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    job_deliverable_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("job_deliverables.id"), nullable=True, index=True)
    cpl_uuid: Mapped[str] = mapped_column(String(128), index=True)
    content_title_text: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    edit_rate: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    duration_frames: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    encrypted: Mapped[bool] = mapped_column(Boolean, default=False)
    key_ids: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)
    source: Mapped[str] = mapped_column(String(20), default="manual")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)


class CinemaFacility(Base):
    """Anagrafica cinema / esibitore / distributore (target delle chiavi)."""
    __tablename__ = "cinema_facilities"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    name: Mapped[str] = mapped_column(String(255))
    city: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    country: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    contact_email: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    kind: Mapped[str] = mapped_column(String(20), default="cinema")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)

    servers: Mapped[List["CinemaServer"]] = relationship(
        back_populates="facility", cascade="all, delete-orphan")


class CinemaServer(Base):
    """Server di proiezione (1 certificato = 1 server)."""
    __tablename__ = "cinema_servers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    facility_id: Mapped[int] = mapped_column(ForeignKey("cinema_facilities.id"), index=True)
    manufacturer: Mapped[str] = mapped_column(String(20), default="other")
    model: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    serial: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    cert_pem: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    cert_thumbprint: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    cert_expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)

    facility: Mapped["CinemaFacility"] = relationship(back_populates="servers")


class KdmRequestLink(Base):
    """Link pubblico (token) per il form richiesta KDM compilato dal cliente.
    Riusabile (N submission). project_id nullable = link standalone.
    prefill_json = campi pre-compilati dall'operatore prima di inviare il link."""
    __tablename__ = "kdm_request_links"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    token: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    label: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    project_id: Mapped[Optional[int]] = mapped_column(ForeignKey("projects.id"), nullable=True)
    prefill_json: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    # Durata preset (giorni) → scadenza calcolata alla creazione; link non valido oltre.
    duration_days: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    created_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)


class KdmRequest(Base):
    """Richiesta chiave (KDM o DKDM) = delivery item con workflow di stato."""
    __tablename__ = "kdm_requests"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    request_type: Mapped[str] = mapped_column(String(8), default="kdm")
    client_id: Mapped[Optional[int]] = mapped_column(ForeignKey("clients.id"), nullable=True, index=True)
    project_id: Mapped[Optional[int]] = mapped_column(ForeignKey("projects.id"), nullable=True, index=True)
    dcp_cpl_id: Mapped[Optional[int]] = mapped_column(ForeignKey("dcp_cpls.id"), nullable=True, index=True)
    job_deliverable_id: Mapped[Optional[int]] = mapped_column(ForeignKey("job_deliverables.id"), nullable=True, index=True)
    target_facility_id: Mapped[Optional[int]] = mapped_column(ForeignKey("cinema_facilities.id"), nullable=True)
    target_server_id: Mapped[Optional[int]] = mapped_column(ForeignKey("cinema_servers.id"), nullable=True)
    requested_title: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    requested_cpl_uuid: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    valid_from: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    valid_to: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    delivery_method: Mapped[str] = mapped_column(String(16), default="email")
    status: Mapped[str] = mapped_column(String(16), default="received", index=True)
    matched_confidence: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    match_source: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    requested_by: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    requested_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    generated_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    delivered_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    confirmed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    kdm_file_asset_id: Mapped[Optional[int]] = mapped_column(ForeignKey("assets.id"), nullable=True)
    # Contatti (compilati dal cliente nel form pubblico)
    cinema_contact_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    cinema_contact_email: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    lab_contact_email: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    production_contact_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    production_contact_email: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    client_cert_pem: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Deliverable materializzato a generazione (output), distinto dal DCP di origine
    job_deliverable_produced_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("job_deliverables.id"), nullable=True)
    # Origine: link pubblico o creazione interna
    source_link_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("kdm_request_links.id"), nullable=True)
    deleted_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    deleted_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)


class KdmRequestEvent(Base):
    """Evento audit (event-sourced leggero) su una richiesta."""
    __tablename__ = "kdm_request_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kdm_request_id: Mapped[int] = mapped_column(ForeignKey("kdm_requests.id"), index=True)
    event_type: Mapped[str] = mapped_column(String(40))
    payload_json: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)


class KdmRequestCertificate(Base):
    """Credenziale di una richiesta KDM: certificato server PEM OPPURE serial number.

    Step 2 redesign: i certificati possono essere multipli e sono di norma
    obbligatori (≥1 cert o serial richiesto per emettere). `kind` discrimina
    le due forme; per 'cert' valorizza cert_pem (+ thumbprint/scadenza parsati),
    per 'serial' valorizza serial.
    """
    __tablename__ = "kdm_request_certificates"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    kdm_request_id: Mapped[int] = mapped_column(ForeignKey("kdm_requests.id"), index=True)
    kind: Mapped[str] = mapped_column(String(8), default="cert")  # 'cert' | 'serial'
    label: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    cert_pem: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    cert_thumbprint: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    cert_expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    serial: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)


# ── ACQUISIZIONI / CRM ────────────────────────────────────────────────────────

acquisition_departments = Table(
    "acquisition_departments", Base.metadata,
    Column("acquisition_id", ForeignKey("acquisitions.id", ondelete="CASCADE"), primary_key=True),
    Column("department_id", ForeignKey("departments.id", ondelete="CASCADE"), primary_key=True),
)


class Acquisition(Base):
    __tablename__ = "acquisitions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    title: Mapped[str] = mapped_column(String(255))
    client_id: Mapped[Optional[int]] = mapped_column(ForeignKey("clients.id"), nullable=True, index=True)
    prospect_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    project_id: Mapped[Optional[int]] = mapped_column(ForeignKey("projects.id"), nullable=True, index=True)
    stage: Mapped[AcquisitionStage] = mapped_column(SAEnum(AcquisitionStage), default=AcquisitionStage.lead, index=True)
    estimated_value: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=0)
    win_probability_pct: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    expected_close_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    owner_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)
    next_action: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    next_action_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True, index=True)
    source: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    lost_reason: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, onupdate=now_utc)

    client: Mapped[Optional["Client"]] = relationship(foreign_keys=[client_id])
    project: Mapped[Optional["Project"]] = relationship(foreign_keys=[project_id])
    owner: Mapped[Optional["User"]] = relationship(foreign_keys=[owner_user_id])
    departments: Mapped[List["Department"]] = relationship(secondary=acquisition_departments)
    activities: Mapped[List["Activity"]] = relationship(
        back_populates="acquisition", cascade="all, delete-orphan",
        primaryjoin="Acquisition.id == Activity.acquisition_id")


class Contact(Base):
    __tablename__ = "contacts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    # F3 Rubrica: client_id nullable (azienda del contatto, 0..1). Contatti orfani
    # (estratti da email, non ancora assegnati) hanno client_id=None + company_text.
    client_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("clients.id", ondelete="CASCADE"), nullable=True, index=True)
    company_text: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    source: Mapped[str] = mapped_column(String(20), default="manual")  # manual|email|ai
    name: Mapped[str] = mapped_column(String(255))
    role: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    email: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    phone: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    is_primary: Mapped[bool] = mapped_column(Boolean, default=False)
    ai_extracted: Mapped[bool] = mapped_column(Boolean, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, onupdate=now_utc)


class ContactAcquisition(Base):
    """M:N contatto↔trattativa (Client email F3). Righe fisiche, delete su unlink."""
    __tablename__ = "contact_acquisitions"
    __table_args__ = (
        UniqueConstraint("contact_id", "acquisition_id", name="uq_contact_acquisition"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    contact_id: Mapped[int] = mapped_column(ForeignKey("contacts.id", ondelete="CASCADE"), index=True)
    acquisition_id: Mapped[int] = mapped_column(ForeignKey("acquisitions.id", ondelete="CASCADE"), index=True)
    role: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)


class ContactProject(Base):
    """M:N contatto↔progetto (Client email F3). Righe fisiche, delete su unlink."""
    __tablename__ = "contact_projects"
    __table_args__ = (
        UniqueConstraint("contact_id", "project_id", name="uq_contact_project"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    contact_id: Mapped[int] = mapped_column(ForeignKey("contacts.id", ondelete="CASCADE"), index=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    role: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)


class Activity(Base):
    __tablename__ = "activities"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    acquisition_id: Mapped[Optional[int]] = mapped_column(ForeignKey("acquisitions.id"), nullable=True, index=True)
    client_id: Mapped[Optional[int]] = mapped_column(ForeignKey("clients.id"), nullable=True, index=True)
    project_id: Mapped[Optional[int]] = mapped_column(ForeignKey("projects.id"), nullable=True, index=True)
    contact_id: Mapped[Optional[int]] = mapped_column(ForeignKey("contacts.id"), nullable=True, index=True)
    type: Mapped[ActivityType] = mapped_column(SAEnum(ActivityType), default=ActivityType.note)
    direction: Mapped[Optional[ActivityDirection]] = mapped_column(SAEnum(ActivityDirection), nullable=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, index=True)
    subject: Mapped[str] = mapped_column(String(255))
    body: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    next_action_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True, index=True)
    ai_extracted: Mapped[bool] = mapped_column(Boolean, default=False)
    ai_source: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_by: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    acquisition: Mapped[Optional["Acquisition"]] = relationship(
        back_populates="activities", foreign_keys=[acquisition_id])


class CalendarEvent(Base):
    __tablename__ = "calendar_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(Integer, default=1, index=True)
    title: Mapped[str] = mapped_column(String(255))
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    start_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    end_at: Mapped[datetime] = mapped_column(DateTime)
    all_day: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    location: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    meeting_url: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    status: Mapped[CalendarEventStatus] = mapped_column(
        SAEnum(CalendarEventStatus), default=CalendarEventStatus.confirmed)
    owner_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)
    # Link espliciti nullable (pattern codebase: integrità FK + tenant filter)
    acquisition_id: Mapped[Optional[int]] = mapped_column(ForeignKey("acquisitions.id"), nullable=True, index=True)
    project_id: Mapped[Optional[int]] = mapped_column(ForeignKey("projects.id"), nullable=True, index=True)
    activity_id: Mapped[Optional[int]] = mapped_column(ForeignKey("activities.id"), nullable=True, index=True)
    client_id: Mapped[Optional[int]] = mapped_column(ForeignKey("clients.id"), nullable=True, index=True)
    attendees: Mapped[list] = mapped_column(JSON, default=list)
    # Sync (usati in Fase C) — introdotti ora per non ri-migrare
    source: Mapped[str] = mapped_column(String(20), default="claqo", nullable=False)  # claqo|google
    external_calendar_id: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    external_event_id: Mapped[Optional[str]] = mapped_column(String(255), nullable=True, index=True)
    sync_state: Mapped[str] = mapped_column(String(20), default="local", nullable=False)  # local|synced|pending_push|error
    last_synced_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    sync_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_by: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, onupdate=now_utc)


class DocumentLink(Base):
    """Riferimento a un file Google Drive collegato a un'entità (Fase D).
    Nessuno storage locale: si salva solo metadata + link. Tenant-scoped, soft-delete."""
    __tablename__ = "document_links"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(Integer, default=1, index=True)
    provider: Mapped[str] = mapped_column(String(20), default="google", nullable=False)
    external_file_id: Mapped[str] = mapped_column(String(255), index=True)
    name: Mapped[str] = mapped_column(String(500))
    mime_type: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    web_url: Mapped[str] = mapped_column(String(1000))
    icon_url: Mapped[Optional[str]] = mapped_column(String(1000), nullable=True)
    owner_email: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    # Link espliciti nullable (almeno uno valorizzato — validato nel router)
    project_id: Mapped[Optional[int]] = mapped_column(ForeignKey("projects.id"), nullable=True, index=True)
    acquisition_id: Mapped[Optional[int]] = mapped_column(ForeignKey("acquisitions.id"), nullable=True, index=True)
    activity_id: Mapped[Optional[int]] = mapped_column(ForeignKey("activities.id"), nullable=True, index=True)
    client_id: Mapped[Optional[int]] = mapped_column(ForeignKey("clients.id"), nullable=True, index=True)
    added_by: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class EmailLink(Base):
    """Riferimento a un thread Gmail agganciato a una trattativa (Client email F2).
    Nessuno storage del corpo: solo metadata + thread_id. Tenant-scoped, soft-delete."""
    __tablename__ = "email_links"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(Integer, default=1, index=True)
    provider: Mapped[str] = mapped_column(String(20), default="google", nullable=False)
    thread_id: Mapped[str] = mapped_column(String(255), index=True)
    message_id: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    from_addr: Mapped[Optional[str]] = mapped_column(String(320), nullable=True)
    subject: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    snippet: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    email_date: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    acquisition_id: Mapped[int] = mapped_column(ForeignKey("acquisitions.id"), index=True)
    added_by: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class MailThreadCache(Base):
    """Cache locale metadata thread Gmail per /mail (v3.5.0-alpha.172.266, A2).

    Elimina l'N+1 ad ogni refresh lista: riempita al primo load, riconciliata via
    batch (solo i thread nuovi) ai refresh successivi. NON è storage del contenuto
    email (niente body/allegati) — resta coerente col design 'proxy stateless' di
    gmail.py: qui si cachea solo metadata di visualizzazione, riscrivibile in
    qualunque momento da Gmail. Scope tenant+utente, soft-delete."""
    __tablename__ = "mail_thread_cache"
    __table_args__ = (
        UniqueConstraint("tenant_id", "user_id", "thread_id", name="uq_mail_cache_thread"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(Integer, default=1, index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    thread_id: Mapped[str] = mapped_column(String(64), index=True)
    subject: Mapped[str] = mapped_column(String(998), default="")
    from_addr: Mapped[str] = mapped_column(String(998), default="")
    date_str: Mapped[str] = mapped_column(String(64), default="")
    snippet: Mapped[str] = mapped_column(String(500), default="")
    label_ids: Mapped[Optional[list]] = mapped_column(JSON, nullable=True, default=None)
    unread: Mapped[bool] = mapped_column(Boolean, default=False)
    starred: Mapped[bool] = mapped_column(Boolean, default=False)
    message_count: Mapped[int] = mapped_column(Integer, default=0)
    history_id: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, onupdate=now_utc)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class MailTriage(Base):
    """Analisi AI di un thread Gmail per la vista Semplice di /mail
    (EMAIL SIMPLE, v3.5.0-alpha.172.353).

    Una riga per thread e utente: riassunto, stato, priorità, scadenza,
    richieste aperte, progetto. Niente corpo delle email: solo ciò che serve
    alla vista. `history_id` è la firma Gmail del thread: se cambia, il thread
    va rianalizzato (aggiornamento incrementale).

    Progetto: l'AI propone (`project_suggested_id`), l'utente conferma
    (`project_id` + `project_confirmed`). Una conferma non viene mai
    sovrascritta dall'AI."""
    __tablename__ = "mail_triage"
    __table_args__ = (
        UniqueConstraint("tenant_id", "user_id", "thread_id", name="uq_mail_triage_thread"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(Integer, default=1, index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    thread_id: Mapped[str] = mapped_column(String(64), index=True)
    history_id: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    # metadata (dal thread, non dall'AI)
    subject: Mapped[str] = mapped_column(String(998), default="")
    participants: Mapped[str] = mapped_column(String(500), default="")
    last_from: Mapped[str] = mapped_column(String(320), default="")
    last_message_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, index=True)
    message_count: Mapped[int] = mapped_column(Integer, default=0)
    unread: Mapped[bool] = mapped_column(Boolean, default=False)
    awaiting_reply: Mapped[bool] = mapped_column(Boolean, default=False)
    # progetto
    project_id: Mapped[Optional[int]] = mapped_column(ForeignKey("projects.id"), nullable=True, index=True)
    project_suggested_id: Mapped[Optional[int]] = mapped_column(ForeignKey("projects.id"), nullable=True)
    project_confirmed: Mapped[bool] = mapped_column(Boolean, default=False)
    group_name: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    # analisi AI
    title: Mapped[str] = mapped_column(String(300), default="")
    summary: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(20), default="info")      # sollecito|da_rispondere|info
    priority: Mapped[str] = mapped_column(String(10), default="normale")  # urgente|alta|normale|bassa
    due_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    requests: Mapped[Optional[list]] = mapped_column(JSON, nullable=True, default=None)
    # α.172.368 (F3/F5): fuso del mittente (minuti da UTC, dall'header Date del
    # suo ultimo messaggio) per "rispondi entro"; etichette Gmail del thread.
    sender_tz_min: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    label_ids: Mapped[Optional[list]] = mapped_column(JSON, nullable=True, default=None)
    # stato utente
    handled: Mapped[bool] = mapped_column(Boolean, default=False)
    handled_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    analyzed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    ai_model: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    error: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, onupdate=now_utc)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class MailTodo(Base):
    """α.172.370 — EMAIL SIMPLE F4: to-do personale nata dalla posta.

    Fonti: `manual` (scritta a mano o da una richiesta di un argomento),
    `sent` (impegno preso in una mail inviata, estratto dall'AI),
    `received` (richiesta di una mail ricevuta, solo se l'opzione è attiva).
    Personale: visibile solo a `user_id`. Soft delete con is_active."""
    __tablename__ = "mail_todos"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(Integer, default=1, index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    text: Mapped[str] = mapped_column(String(300))
    due_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True, index=True)
    done: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    done_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    source: Mapped[str] = mapped_column(String(16), default="manual", nullable=False)
    thread_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    message_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    project_id: Mapped[Optional[int]] = mapped_column(ForeignKey("projects.id"), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, onupdate=now_utc)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class ExtraProposalStatus(str, enum.Enum):
    """Fase 4b — coda extra billing. Terminale su applied/rejected: per
    correggere una proposta chiusa se ne rifiuta una e se ne ricrea una
    nuova (nessun supersede, vedi spec design 2026-07-19)."""
    proposed = "proposed"
    applied = "applied"
    rejected = "rejected"


class ExtraBillingProposal(Base):
    """Fase 4b (spec 2026-07-19) — coda "segnala extra da fatturare"
    dall'operatore Media Library. L'operatore MAI mette un prezzo: nota +
    eventuale voce di listino suggerita. Finance prezza e applica (crea
    JobCostLine is_extra=True) o rifiuta con motivo. Stati terminali,
    nessun supersede."""
    __tablename__ = "extra_billing_proposals"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id"), index=True)
    job_deliverable_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("job_deliverables.id"), nullable=True, index=True
    )
    proposed_by_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    suggested_price_item_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("price_items.id"), nullable=True
    )
    status: Mapped[ExtraProposalStatus] = mapped_column(
        SAEnum(ExtraProposalStatus), default=ExtraProposalStatus.proposed, index=True
    )
    applied_cost_line_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("job_cost_lines.id"), nullable=True
    )
    reviewed_by_user_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id"), nullable=True
    )
    reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    reviewed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)


# ── Integrazione sistemi esterni (PAWS) — fasi A+B ───────────
# Vedi docs/INTEGRAZIONE_PAWS.md.

class ApiKey(Base):
    """Chiave API per sistemi esterni (fase A). Il plain è mostrato UNA volta
    alla creazione/rotazione; su DB solo sha256. La chiave agisce come
    l'utente `user_id`: permessi = ruolo di quell'utente (RBAC esistente).
    Consigliato un utente dedicato (es. "PAWS integrazione") con ruolo ad hoc."""
    __tablename__ = "api_keys"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    name: Mapped[str] = mapped_column(String(120))
    key_prefix: Mapped[str] = mapped_column(String(16))
    key_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    # Lista IP/CIDR ammessi (es. ["192.168.1.0/24"]). NULL/vuota = qualsiasi.
    allowed_ips: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    last_used_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    last_used_ip: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    created_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    user = relationship("User", foreign_keys=[user_id])


class ApiRequestLog(Base):
    """Log append-only delle chiamate autenticate con ApiKey (fase A)."""
    __tablename__ = "api_request_logs"
    __table_args__ = (Index("ix_api_request_logs_key_created", "api_key_id", "created_at"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    api_key_id: Mapped[int] = mapped_column(ForeignKey("api_keys.id"))
    method: Mapped[str] = mapped_column(String(10))
    path: Mapped[str] = mapped_column(String(500))
    status_code: Mapped[int] = mapped_column(Integer)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    ip: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, index=True)


class ExternalLink(Base):
    """Mappa record locale ↔ record nel sistema esterno (fase B).
    `entity_type` = nome tabella Claqo (es. "projects"). `master` dice chi
    comanda sul record: "external" (decisione CIO 21/11/2026: PAWS) o "local"."""
    __tablename__ = "external_links"
    __table_args__ = (
        UniqueConstraint("tenant_id", "system", "entity_type", "local_id",
                         name="uq_extlink_local"),
        UniqueConstraint("tenant_id", "system", "entity_type", "external_id",
                         name="uq_extlink_external"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    system: Mapped[str] = mapped_column(String(40))
    entity_type: Mapped[str] = mapped_column(String(60))
    local_id: Mapped[int] = mapped_column(Integer)
    uuid: Mapped[Optional[str]] = mapped_column(String(36), nullable=True, index=True)
    external_id: Mapped[str] = mapped_column(String(100))
    external_version: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    master: Mapped[str] = mapped_column(String(20), default="external")
    last_synced_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, onupdate=now_utc)


class IntegrationEvent(Base):
    """Registro modifiche per i sistemi esterni (fase F, outbox). Scritto nella
    stessa transazione della modifica (listener after_flush in
    app/services/sync_events.py): nessun evento perso. `id` = cursore
    crescente letto da `GET /v1/events?after=`. Solo notifica: lo stato
    corrente si legge con `GET /v1/<entity_type>/<entity_uuid>`."""
    __tablename__ = "integration_events"
    __table_args__ = (Index("ix_integration_events_tenant_id_id", "tenant_id", "id"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(Integer, default=1)
    entity_type: Mapped[str] = mapped_column(String(60), index=True)
    entity_uuid: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    local_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    op: Mapped[str] = mapped_column(String(10))  # create | update | delete
    # "claqo" = modifica nata in Claqo; "paws" = applicata da PAWS via /v1
    # (il consumer PAWS la può ignorare: è un'eco della sua scrittura).
    origin: Mapped[str] = mapped_column(String(20), default="claqo")
    changed_fields: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
