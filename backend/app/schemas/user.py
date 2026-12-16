import uuid
from datetime import datetime

from pydantic import Field, BaseModel, EmailStr, field_validator


class PermissionResponse(BaseModel):
    id: uuid.UUID
    domain: str
    action: str
    description: str | None

    model_config = {"from_attributes": True}


class RoleResponse(BaseModel):
    id: uuid.UUID
    name: str
    description: str | None
    is_system: bool

    model_config = {"from_attributes": True}


class UserResponse(BaseModel):
    id: uuid.UUID
    email: str
    name: str
    is_active: bool
    roles: list[RoleResponse]
    two_factor_enabled: bool = False  # signs in with a code from an authenticator app too
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class CompanyBrief(BaseModel):
    id: uuid.UUID
    code: str
    name: str

    model_config = {"from_attributes": True}


class MembershipBrief(CompanyBrief):
    roles: list[str]


class MeResponse(UserResponse):
    permissions: list[str]  # "domain:action" strings, in `company`
    is_group_admin: bool = False
    company: CompanyBrief | None = None  # the company this request acts for
    companies: list[MembershipBrief] = []  # every company you belong to


def _validate_password(v: str) -> str:
    v = v.strip()
    if len(v) < 8:
        raise ValueError("Password must be at least 8 characters (excluding whitespace)")
    return v


class UserCreate(BaseModel):
    email: EmailStr
    name: str
    # The new user's initial password (invite creates new users only; an existing email
    # answers 409).
    password: str | None = None
    # Role in the current company; giving one needs admin:manage_roles. Required unless
    # a group admin creates the account (then it belongs to no company yet).
    role_id: uuid.UUID | None = None

    @field_validator("password")
    @classmethod
    def check_password(cls, v: str | None) -> str | None:
        return None if v is None else _validate_password(v)


class UserUpdate(BaseModel):
    name: str | None = None
    is_active: bool | None = None


class LoginRequest(BaseModel):
    email: EmailStr
    password: str
    # The authenticator app's code (or a recovery code), for an account with two-factor
    # authentication. Without it, such an account gets 401 with X-Two-Factor: required.
    otp: str | None = Field(None, max_length=32)


class LoginResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"


class RefreshRequest(BaseModel):
    refresh_token: str


class ApiTokenCreate(BaseModel):
    name: str
    expires_at: datetime | None = None
    # Company filter: codes (or ids) of your companies this token may act for. Omitted:
    # your only company (with several, name them).
    companies: list[str] | None = None


class ApiTokenResponse(BaseModel):
    id: uuid.UUID
    name: str
    companies: list[str]  # the token's company filter (codes)
    last_used_at: datetime | None
    expires_at: datetime | None
    created_at: datetime

    model_config = {"from_attributes": True}


class ApiTokenCreated(BaseModel):
    id: uuid.UUID
    name: str
    companies: list[str]  # the token's company filter (codes)
    token: str
    created_at: datetime


class RoleAssign(BaseModel):
    role_id: uuid.UUID


class PasswordChange(BaseModel):
    current_password: str
    new_password: str

    @field_validator("new_password")
    @classmethod
    def check_new_password(cls, v: str) -> str:
        return _validate_password(v)
