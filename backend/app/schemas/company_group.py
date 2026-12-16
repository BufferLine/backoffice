import uuid
from datetime import datetime

from pydantic import BaseModel, EmailStr, field_validator

from app.services.company import validate_code


class CompanyResponse(BaseModel):
    id: uuid.UUID
    code: str
    name: str
    is_active: bool
    created_at: datetime
    # Your roles there; empty for a company you only see as a group administrator.
    roles: list[str] = []

    model_config = {"from_attributes": True}


class CompanyCreate(BaseModel):
    code: str
    name: str
    legal_name: str | None = None
    uen: str | None = None
    jurisdiction: str = "SG"
    default_currency: str | None = None

    @field_validator("code")
    @classmethod
    def check_code(cls, v: str) -> str:
        return validate_code(v)


class CompanyUpdate(BaseModel):
    name: str | None = None
    is_active: bool | None = None
    # New short code. Memberships, tokens and data refer to the company by id and keep
    # working; things that name the old code (--company, ACCT_COMPANY, profile defaults,
    # INTEGRATIONS_COMPANY) must be updated.
    code: str | None = None

    @field_validator("code")
    @classmethod
    def check_new_code(cls, v: str | None) -> str | None:
        return None if v is None else validate_code(v)


class MemberAdd(BaseModel):
    email: EmailStr
    # Role name, e.g. "accountant". Optional only to reset the password of a member.
    role: str | None = None
    # Only to create a user who does not exist yet (e.g. staff of a newly added company).
    name: str | None = None
    password: str | None = None
    # An account that already exists (its password was set by whoever created it):
    # existing=True adds it as it is (it is the same person); reset_password=True sets
    # `password` on it first, so a password someone else knew stops working.
    existing: bool = False
    reset_password: bool = False

    @field_validator("password")
    @classmethod
    def check_password(cls, v: str | None) -> str | None:
        from app.schemas.user import _validate_password

        return None if v is None else _validate_password(v)
