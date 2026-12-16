from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator

FeedbackCategory = Literal["bug", "idea", "question", "other"]


class FeedbackCreate(BaseModel):
    """Only what the operator typed plus minimal metadata: never ledger data."""

    category: FeedbackCategory = "other"
    text: str = Field(..., min_length=1, max_length=4000)
    command: Optional[str] = Field(None, max_length=500)
    error_output: Optional[str] = Field(None, max_length=4000)
    cli_version: Optional[str] = Field(None, max_length=64)
    cli_commit: Optional[str] = Field(None, max_length=64)

    @field_validator("text")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("text must not be blank")
        return v


class FeedbackDestination(BaseModel):
    configured: bool
    upstream_url: Optional[str] = None
    install_id: Optional[str] = None


class FeedbackSent(BaseModel):
    id: str
    status: str  # "stored" or "duplicate", as reported by the inbox
    upstream_url: str
    install_id: str
