import uuid
from datetime import date, datetime

from sqlalchemy import Boolean, Column, Date, ForeignKey, Integer, Numeric, String, Table, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB, TIMESTAMP, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.sql import func

from app.database import Base
from app.models.mixins import CURRENT_COMPANY_SQL, CompanyScoped


invoice_payment_methods = Table(
    "invoice_payment_methods",
    Base.metadata,
    Column("invoice_id", UUID(as_uuid=True), ForeignKey("invoices.id", ondelete="CASCADE"), primary_key=True),
    Column("payment_method_id", UUID(as_uuid=True), ForeignKey("payment_methods.id", ondelete="CASCADE"), primary_key=True),
    Column("sort_order", Integer, default=0),
    # Set from the session's company (see app.models.mixins); row level security checks it.
    Column(
        "company_id", UUID(as_uuid=True), ForeignKey("companies.id", ondelete="RESTRICT"),
        nullable=False, index=True, server_default=text(CURRENT_COMPANY_SQL),
    ),
)


class RecurringInvoiceRule(CompanyScoped, Base):
    __tablename__ = "recurring_invoice_rules"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    client_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("clients.id", ondelete="RESTRICT"), nullable=False
    )
    frequency: Mapped[str] = mapped_column(String(20), nullable=False)
    day_of_month: Mapped[int] = mapped_column(Integer, nullable=False)
    currency: Mapped[str] = mapped_column(
        String(10), ForeignKey("currencies.code", ondelete="RESTRICT"), nullable=False
    )
    line_items_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    payment_method: Mapped[str | None] = mapped_column(String(50), nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    next_issue_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    last_issued_invoice_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("invoices.id", ondelete="SET NULL", use_alter=True, name="fk_recurring_rules_last_invoice_id"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False, server_default=func.now())

    client = relationship("Client", foreign_keys=[client_id])
    currency_rel = relationship("Currency", foreign_keys=[currency])
    last_issued_invoice = relationship("Invoice", foreign_keys=[last_issued_invoice_id])


class Invoice(CompanyScoped, Base):
    __tablename__ = "invoices"
    __table_args__ = (
        UniqueConstraint("company_id", "invoice_number", name="uq_invoices_invoice_number"),
        UniqueConstraint("company_id", "idempotency_key", name="uq_invoices_idempotency_key"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    invoice_number: Mapped[str | None] = mapped_column(String(50), nullable=True)
    client_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("clients.id", ondelete="RESTRICT"), nullable=False
    )
    issue_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    currency: Mapped[str] = mapped_column(
        String(10), ForeignKey("currencies.code", ondelete="RESTRICT"), nullable=False
    )
    subtotal_amount: Mapped[float] = mapped_column(Numeric(19, 6), nullable=False, default=0)
    tax_rate: Mapped[float | None] = mapped_column(Numeric(5, 4), nullable=True)
    tax_amount: Mapped[float] = mapped_column(Numeric(19, 6), nullable=False, default=0)
    total_amount: Mapped[float] = mapped_column(Numeric(19, 6), nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="draft")
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    payment_method: Mapped[str | None] = mapped_column(String(50), nullable=True)
    wallet_address: Mapped[str | None] = mapped_column(String(255), nullable=True)
    issued_pdf_file_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("files.id", ondelete="SET NULL"), nullable=True
    )
    recurring_rule_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("recurring_invoice_rules.id", ondelete="SET NULL", use_alter=True, name="fk_invoices_recurring_rule_id"), nullable=True
    )
    tax_inclusive: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    payment_method_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("payment_methods.id", ondelete="SET NULL"), nullable=True
    )
    idempotency_key: Mapped[str | None] = mapped_column(String(100), nullable=True)
    # Accounts-receivable journal entry posted at issue (None when no ledger mapping).
    journal_entry_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("journal_entries.id", ondelete="SET NULL"), nullable=True
    )
    created_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP, nullable=False, server_default=func.now(), onupdate=func.now()
    )

    client = relationship("Client", back_populates="invoices", foreign_keys=[client_id])
    currency_rel = relationship("Currency", foreign_keys=[currency])
    issued_pdf_file = relationship("File", foreign_keys=[issued_pdf_file_id])
    recurring_rule = relationship(
        "RecurringInvoiceRule", foreign_keys=[recurring_rule_id], back_populates=None
    )
    creator = relationship("User", foreign_keys=[created_by])
    line_items: Mapped[list["InvoiceLineItem"]] = relationship(
        "InvoiceLineItem", back_populates="invoice", cascade="all, delete-orphan"
    )
    payment_methods = relationship(
        "PaymentMethod", secondary=invoice_payment_methods, order_by=invoice_payment_methods.c.sort_order
    )

    @property
    def payment_method_ids(self) -> list[uuid.UUID]:
        return [pm.id for pm in (self.payment_methods or [])]


class InvoiceLineItem(CompanyScoped, Base):
    __tablename__ = "invoice_line_items"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    invoice_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("invoices.id", ondelete="CASCADE"), nullable=False
    )
    description: Mapped[str] = mapped_column(String(500), nullable=False)
    quantity: Mapped[float] = mapped_column(Numeric(19, 6), nullable=False, default=1)
    unit_price: Mapped[float] = mapped_column(Numeric(19, 6), nullable=False, default=0)
    amount: Mapped[float] = mapped_column(Numeric(19, 6), nullable=False, default=0)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tax_code: Mapped[str] = mapped_column(String(10), nullable=False, default="SR")
    tax_rate: Mapped[float | None] = mapped_column(Numeric(5, 4), nullable=True)
    tax_amount: Mapped[float] = mapped_column(Numeric(19, 6), nullable=False, default=0)

    invoice: Mapped["Invoice"] = relationship("Invoice", back_populates="line_items")
