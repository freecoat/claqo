"""Tariffe per progetto e note spese (α.172.408)."""
from __future__ import annotations

from datetime import date, datetime
from typing import List, Optional

from sqlalchemy import JSON, Boolean, Date, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.models import Base, Project, Resource, User
from app.services.clock import now_utc


class ProjectBillingStep(Base):
    """Correzioni a mano agli scaglioni di un progetto (services/billing_steps.py).

    Senza riga valgono il calcolo automatico e le percentuali standard."""
    __tablename__ = "project_billing_steps"
    __table_args__ = (UniqueConstraint("project_id", "kind", name="uq_project_billing_step"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(8))                                  # start | color | end
    pct: Mapped[Optional[float]] = mapped_column(Float, nullable=True)            # None = standard
    reached: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)       # None = automatico
    reached_on: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    updated_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, onupdate=now_utc)


class BillingStepPassage(Base):
    """Scaglione raggiunto e passato ad amministrazione e commerciale (services/step_passages.py)."""
    __tablename__ = "billing_step_passages"
    __table_args__ = (UniqueConstraint("project_id", "kind", name="uq_billing_step_passage"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(8))                                  # start | color | end
    amount: Mapped[float] = mapped_column(Float, default=0.0)                     # fatturabile quando è passato
    passed_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    referent_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)


class ProjectResourceRate(Base):
    """Costo concordato con un collaboratore esterno per UN progetto.

    Sostituisce il costo orario automatico della risorsa su tutte le ore di
    quel progetto. Togliendolo torna il costo automatico: gli snapshot sulle
    prenotazioni non vengono toccati."""
    __tablename__ = "project_resource_rates"
    __table_args__ = (UniqueConstraint("project_id", "resource_id", name="uq_project_resource_rate"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    resource_id: Mapped[int] = mapped_column(ForeignKey("resources.id", ondelete="CASCADE"), index=True)
    basis: Mapped[str] = mapped_column(String(8), default="hour")   # hour | day | flat
    amount: Mapped[float] = mapped_column(Float)
    hours_per_day: Mapped[float] = mapped_column(Float, default=8.0)
    # a corpo: ore svolte sul progetto su cui l'importo è ripartito
    flat_hours: Mapped[float] = mapped_column(Float, default=0.0)
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    updated_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, onupdate=now_utc)
    resource: Mapped["Resource"] = relationship()

    @property
    def hourly(self) -> float:
        if self.basis == "flat":
            return (self.amount or 0.0) / self.flat_hours if self.flat_hours else 0.0
        if self.basis == "day":
            return (self.amount or 0.0) / (self.hours_per_day or 8.0)
        return self.amount or 0.0


class WriteOff(Base):
    """Maturato segnato perso in un'unica operazione (progetto, attività o voci)."""
    __tablename__ = "write_offs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    note: Mapped[str] = mapped_column(Text)
    total: Mapped[float] = mapped_column(Float, default=0.0)
    internal_cost: Mapped[float] = mapped_column(Float, default=0.0)
    items: Mapped[list] = mapped_column(JSON)   # [{key, description, job, amount, internal_cost, loss_id}]
    created_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    reverted_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    reverted_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)


class ExpenseClaim(Base):
    """Nota spese di una persona: bozza → inviata → approvata → rimborsata.
    L'amministrazione può rimandarla (returned) con un commento."""
    __tablename__ = "expense_claims"
    __table_args__ = (UniqueConstraint("tenant_id", "code", name="uq_expense_claim_code"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), default=1, index=True)
    code: Mapped[str] = mapped_column(String(40))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    title: Mapped[str] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(16), default="draft", index=True)
    submitted_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    approved_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    approved_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    returned_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    reimbursed_on: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    payment_ref: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    history: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)   # [{kind, user_id, user, at, note}]
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, onupdate=now_utc)
    user: Mapped["User"] = relationship(foreign_keys=[user_id])
    items: Mapped[List["ExpenseItem"]] = relationship(
        back_populates="claim", cascade="all, delete-orphan",
        order_by="ExpenseItem.item_date, ExpenseItem.id")

    @property
    def total(self) -> float:
        return round(sum(i.amount or 0.0 for i in self.items), 2)


class ExpenseItem(Base):
    __tablename__ = "expense_items"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    claim_id: Mapped[int] = mapped_column(ForeignKey("expense_claims.id", ondelete="CASCADE"), index=True)
    item_date: Mapped[date] = mapped_column(Date)
    category: Mapped[str] = mapped_column(String(20), default="other")
    description: Mapped[str] = mapped_column(String(255))
    amount: Mapped[float] = mapped_column(Float, default=0.0)
    km: Mapped[Optional[float]] = mapped_column(Float, nullable=True)       # solo category=km
    km_rate: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    project_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("projects.id", ondelete="SET NULL"), nullable=True, index=True)
    receipt_file: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)   # nome su disco
    receipt_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)  # nome originale
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    claim: Mapped["ExpenseClaim"] = relationship(back_populates="items")
    project: Mapped[Optional["Project"]] = relationship()
