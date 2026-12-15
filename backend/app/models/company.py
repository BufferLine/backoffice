import uuid
from datetime import datetime

from sqlalchemy import Boolean, ForeignKey, Integer, Numeric, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, TIMESTAMP, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.sql import func

from app.database import Base
from app.models.mixins import CompanyScoped


class Company(Base):
    """A legal entity of the group. Every financial record belongs to exactly one."""

    __tablename__ = "companies"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    # Short handle used by the CLI and the X-Company header, e.g. "co1" or "foundation-sg".
    code: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class CompanySettings(CompanyScoped, Base):
    __tablename__ = "company_settings"
    __table_args__ = (UniqueConstraint("company_id", name="uq_company_settings_company_id"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    legal_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    uen: Mapped[str | None] = mapped_column(String(50), nullable=True)
    address: Mapped[str | None] = mapped_column(Text, nullable=True)
    billing_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    bank_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    bank_account_number: Mapped[str | None] = mapped_column(String(100), nullable=True)
    bank_swift_code: Mapped[str | None] = mapped_column(String(20), nullable=True)
    logo_file_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("files.id", ondelete="SET NULL"), nullable=True
    )
    default_currency: Mapped[str | None] = mapped_column(
        String(10), ForeignKey("currencies.code", ondelete="SET NULL"), nullable=True
    )
    default_payment_terms_days: Mapped[int] = mapped_column(Integer, nullable=False, default=30)
    gst_registered: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    gst_rate: Mapped[float | None] = mapped_column(Numeric(5, 4), nullable=True)
    jurisdiction: Mapped[str | None] = mapped_column(String(20), nullable=True, default="SG")
    metadata_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    gst_registration_number: Mapped[str | None] = mapped_column(String(50), nullable=True)
    website: Mapped[str | None] = mapped_column(String(255), nullable=True)

    stamp_file_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("files.id", ondelete="SET NULL"), nullable=True
    )
    primary_color: Mapped[str | None] = mapped_column(String(7), nullable=True, default="#1a56db")
    accent_color: Mapped[str | None] = mapped_column(String(7), nullable=True, default="#374151")
    font_family: Mapped[str | None] = mapped_column(
        String(100), nullable=True, default="Helvetica, Arial, sans-serif"
    )

    logo_file = relationship("File", foreign_keys=[logo_file_id])
    stamp_file = relationship("File", foreign_keys=[stamp_file_id])
    currency = relationship("Currency", foreign_keys=[default_currency])
