"""Browser logins for the CLI: `acct login` shows a link and a code, the user approves it on the web.

Like `gh auth login` (the OAuth device authorization grant, RFC 8628). The CLI keeps the secret
device code and polls with it; the person types or confirms the short user code in the browser,
where they are signed in. Shared by all companies (a login is not company data).
"""
import uuid
from datetime import datetime

from sqlalchemy import ForeignKey, Integer, String
from sqlalchemy.dialects.postgresql import TIMESTAMP, UUID
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from app.database import Base


class DeviceLogin(Base):
    __tablename__ = "device_logins"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    device_code_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    user_code: Mapped[str] = mapped_column(String(8), nullable=False, unique=True)
    client_name: Mapped[str] = mapped_column(String(100), nullable=False)
    # pending -> approved -> used, or pending -> denied
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending")
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=True
    )
    # Where the program asked from, shown on the approval page next to the approver's own address.
    requester_ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # The approver's token_version at approval: a password change before the program collects
    # the login (sign out everywhere) voids it.
    token_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_polled_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True), nullable=True)
    # Approve within this; the program collects the login within seconds of the approval.
    expires_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
