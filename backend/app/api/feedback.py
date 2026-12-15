"""Operator feedback relay: `acct feedback send` -> this server -> maintainers' inbox.

Nothing is sent unless FEEDBACK_UPSTREAM_URL, FEEDBACK_SENDER_ID and
FEEDBACK_SENDER_KEY are set. Only the fields the operator supplied leave this
server; every attempt is written to the audit log (with the exact payload)
before anything is sent, so the deployment keeps a record of what left it.
"""

import uuid
from typing import Annotated, Optional

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AuthenticatedUser, require_permission
from app.config import settings
from app.database import get_db
from app.schemas.feedback import FeedbackCreate, FeedbackDestination, FeedbackSent
from app.services import feedback as feedback_service
from app.services.audit import AuditService

router = APIRouter()


def get_feedback_transport() -> Optional[httpx.AsyncBaseTransport]:
    """Overridden in tests with an httpx.MockTransport."""
    return None


def _client_ip(request: Request) -> Optional[str]:
    forwarded = request.headers.get("X-Forwarded-For")
    if forwarded:
        return forwarded.split(",")[0].strip()[:45]
    return request.client.host if request.client else None


@router.get("/destination", response_model=FeedbackDestination)
async def feedback_destination(
    _user: Annotated[AuthenticatedUser, Depends(require_permission("feedback:send"))],
) -> FeedbackDestination:
    """Where `acct feedback send` would deliver feedback from this deployment."""
    if not settings.feedback_configured:
        return FeedbackDestination(configured=False)
    return FeedbackDestination(
        configured=True, upstream_url=settings.FEEDBACK_UPSTREAM_URL, sender_id=settings.FEEDBACK_SENDER_ID
    )


@router.post("", response_model=FeedbackSent)
async def send_feedback(
    body: FeedbackCreate,
    request: Request,
    user: Annotated[AuthenticatedUser, Depends(require_permission("feedback:send"))],
    db: Annotated[AsyncSession, Depends(get_db)],
    transport: Annotated[Optional[httpx.AsyncBaseTransport], Depends(get_feedback_transport)],
) -> FeedbackSent:
    if not settings.feedback_configured:
        raise HTTPException(
            status_code=503,
            detail="Feedback is not configured on this server "
            "(FEEDBACK_UPSTREAM_URL, FEEDBACK_SENDER_ID, FEEDBACK_SENDER_KEY). Nothing was sent.",
        )

    feedback_id = uuid.uuid4()
    payload = feedback_service.build_payload(feedback_id, body.model_dump())
    upstream_url = settings.FEEDBACK_UPSTREAM_URL or ""
    sender_id = settings.FEEDBACK_SENDER_ID or ""

    # Record before sending: a timeout can still mean the inbox received it.
    entry = await AuditService(db).log(
        action="feedback.send",
        entity_type="feedback",
        entity_id=feedback_id,
        actor_id=user.id,
        input_data={"upstream_url": upstream_url, "sender_id": sender_id, "payload": payload},
        ip_address=_client_ip(request),
    )
    await db.commit()

    result = await feedback_service.send_upstream(payload, transport=transport)
    entry.output_json = {"upstream_status": result.status_code, "detail": result.detail[:200]}
    await db.commit()

    if result.status_code in (200, 201):
        status = (result.body or {}).get("status", "stored")
        return FeedbackSent(id=str(feedback_id), status=status, upstream_url=upstream_url, sender_id=sender_id)
    if result.status_code == 429:
        headers = {"Retry-After": result.retry_after} if result.retry_after else None
        raise HTTPException(
            status_code=429,
            detail=f"The feedback inbox is rate limiting this deployment: {result.detail}",
            headers=headers,
        )
    if result.status_code == 0:
        raise HTTPException(
            status_code=502,
            detail=f"Could not reach the feedback inbox ({result.detail}); it may or may not have arrived. "
            f"Audit id {entry.id}.",
        )
    if result.status_code == 401:
        raise HTTPException(
            status_code=502,
            detail="The feedback inbox rejected this deployment's sender id/key "
            "(FEEDBACK_SENDER_ID / FEEDBACK_SENDER_KEY) or the server clock is off by more than 5 minutes.",
        )
    raise HTTPException(
        status_code=502, detail=f"The feedback inbox answered {result.status_code}: {result.detail}"
    )
