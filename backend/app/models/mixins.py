import uuid

from sqlalchemy import ForeignKey, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

# The company a database session acts for, as Postgres sees it. Set per transaction by
# app.tenancy; an unset value reads as NULL, which matches no row.
CURRENT_COMPANY_SQL = "NULLIF(current_setting('app.company_id', true), '')::uuid"


class CompanyScoped:
    """Marks a table as belonging to one company (legal entity).

    Every row carries ``company_id``. Row level security (app.tenancy) limits each
    session to the rows of the company it acts for, and new rows get that company
    whether or not the code sets it.
    """

    company_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("companies.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
        server_default=text(CURRENT_COMPANY_SQL),
    )
