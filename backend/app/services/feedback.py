"""Forward operator feedback to the maintainers' feedback inbox.

The request is signed with this deployment's sender key (HMAC-SHA256 over
"<unix timestamp>.<raw body>"), so the inbox can tell senders apart, rate-limit
them separately and revoke one without touching the others. The key lives only
in this server's environment, never on operator machines.
"""

import hashlib
import hmac
import json
import time
import uuid
from dataclasses import dataclass
from importlib import metadata
from typing import Any, Optional

import httpx

from app.config import settings

TIMEOUT_SECONDS = 10.0


def backend_version() -> str:
    try:
        return metadata.version("backoffice-backend")
    except metadata.PackageNotFoundError:
        return "unknown"


def sign(key: str, timestamp: int, body: bytes) -> str:
    mac = hmac.new(key.encode(), f"{timestamp}.".encode() + body, hashlib.sha256)
    return "v1=" + mac.hexdigest()


def build_payload(feedback_id: uuid.UUID, data: dict[str, Any]) -> dict[str, Any]:
    payload = {"id": str(feedback_id), "backend_version": backend_version()}
    for field in ("category", "text", "command", "error_output", "cli_version"):
        if data.get(field) is not None:
            payload[field] = data[field]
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
    ts = int(time.time())
    headers = {
        "Content-Type": "application/json",
        "X-Feedback-Sender": settings.FEEDBACK_SENDER_ID or "",
        "X-Feedback-Timestamp": str(ts),
        "X-Feedback-Signature": sign(settings.FEEDBACK_SENDER_KEY or "", ts, body),
    }
    try:
        async with httpx.AsyncClient(transport=transport, timeout=TIMEOUT_SECONDS) as client:
            resp = await client.post(settings.FEEDBACK_UPSTREAM_URL or "", content=body, headers=headers)
    except httpx.HTTPError as e:
        return UpstreamResult(0, f"{type(e).__name__}")
    try:
        data = resp.json()
    except ValueError:
        data = None
    detail = data.get("detail", "") if isinstance(data, dict) else resp.text[:200]
    return UpstreamResult(resp.status_code, str(detail), resp.headers.get("Retry-After"), data if isinstance(data, dict) else None)
