"""Forward operator feedback to BufferLine's feedback inbox (shared by its services).

The backoffice is open source and runs on servers BufferLine does not control, so
there is no shared secret: the inbox accepts feedback openly and limits it per IP and
per installation. This server sends only what the operator typed and confirmed, plus
an installation id and versions.
"""

import hashlib
import hmac
import json
import re
import uuid
from dataclasses import dataclass
from typing import Any, Optional

import httpx

from app.config import settings
from app.version import __version__, commit

TIMEOUT_SECONDS = 10.0
SERVICE = "backoffice"  # this service's name in the shared BufferLine feedback inbox

# Characters that hide text from people but not from models: zero-width, bidi
# overrides/isolates, Unicode tag characters (ASCII smuggling), variation selectors,
# control characters except tab/newline. Stripped so the operator's confirmation shows
# everything that is sent (an injected agent cannot smuggle hidden text past it).
HIDDEN_CHARS = re.compile(
    "[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f-\u009f"
    "\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f\u3164\uffa0"
    "\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff\ufe00-\ufe0f"
    "\U000e0000-\U000e007f\U000e0100-\U000e01ef]"
)


def strip_hidden(text: str) -> str:
    return HIDDEN_CHARS.sub("", text.replace("\r\n", "\n").replace("\r", "\n"))


def backend_version() -> str:
    return __version__


def install_id() -> str:
    """Stable per installation; derived one-way from JWT_SECRET unless configured."""
    if settings.FEEDBACK_INSTALL_ID:
        return settings.FEEDBACK_INSTALL_ID
    digest = hmac.new(settings.JWT_SECRET.encode(), b"bufferline-feedback-install-id", hashlib.sha256).digest()
    return str(uuid.UUID(bytes=digest[:16], version=4))


def build_payload(feedback_id: uuid.UUID, data: dict[str, Any]) -> dict[str, Any]:
    payload: dict[str, Any] = {"id": str(feedback_id), "install_id": install_id(), "service": SERVICE}
    for field in ("category", "text", "command", "error_output"):
        value = data.get(field)
        if value is not None:
            payload[field] = strip_hidden(value) if isinstance(value, str) else value
    meta = {"backend_version": backend_version()}
    if commit():
        meta["backend_commit"] = commit()[:12]
    for field in ("cli_version", "cli_commit"):
        if data.get(field):
            meta[field] = strip_hidden(data[field])[:200]
    payload["meta"] = meta
    return payload


@dataclass
class UpstreamResult:
    status_code: int  # 0 when the inbox could not be reached
    detail: str
    retry_after: Optional[str] = None
    body: Optional[dict] = None


async def send_upstream(
    payload: dict[str, Any], transport: Optional[httpx.AsyncBaseTransport] = None
) -> UpstreamResult:
    body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode()
    try:
        async with httpx.AsyncClient(transport=transport, timeout=TIMEOUT_SECONDS) as client:
            resp = await client.post(
                settings.FEEDBACK_UPSTREAM_URL or "", content=body, headers={"Content-Type": "application/json"}
            )
    except httpx.HTTPError as e:
        return UpstreamResult(0, f"{type(e).__name__}")
    try:
        data = resp.json()
    except ValueError:
        data = None
    detail = data.get("detail", "") if isinstance(data, dict) else resp.text[:200]
    return UpstreamResult(resp.status_code, str(detail), resp.headers.get("Retry-After"), data if isinstance(data, dict) else None)
