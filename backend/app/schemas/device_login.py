from datetime import datetime

from pydantic import BaseModel, Field


class DeviceLoginStart(BaseModel):
    # Shown on the approval page so the person sees what asks to sign in, e.g. "acct on sam-mbp".
    client_name: str = Field("acct", min_length=1, max_length=100)


class DeviceLoginStarted(BaseModel):
    device_code: str  # secret: the CLI polls with it; never shown
    user_code: str  # "BCDF-GHJK": shown in the terminal and on the approval page
    verification_uri: str  # the web page that approves it
    verification_uri_complete: str  # the same, with the code filled in
    expires_in: int  # seconds
    interval: int  # seconds between polls


class DeviceLoginPoll(BaseModel):
    device_code: str = Field(..., max_length=200)


class DeviceLoginPending(BaseModel):
    status: str = "pending"


class DeviceLoginRequest(BaseModel):
    """A pending login, as the approval page shows it."""
    user_code: str
    client_name: str  # what the program calls itself: not verified
    requester_ip: str | None  # where it asked from
    your_ip: str | None  # where this page is open
    created_at: datetime
    expires_at: datetime


class DeviceLoginDecision(BaseModel):
    approve: bool
