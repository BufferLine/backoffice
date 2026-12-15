"""Feedback relay: POST /api/feedback signs and forwards to the maintainers' inbox.

The inbox is replaced by an httpx.MockTransport that verifies the signature the
same way BufferLine/feedback-inbox does.
"""
import hashlib
import hmac
import json
import time
import uuid

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.api.feedback import get_feedback_transport
from app.config import settings
from app.main import app
from app.models.audit import AuditLog
from app.services.auth import create_access_token
from tests.conftest import TestSessionLocal

URL = "https://inbox.example.com/v1/feedback"
KEY = "s" * 40


class FakeInbox:
    def __init__(self):
        self.requests: list[httpx.Request] = []
        self.reply: httpx.Response | None = None
        self.raise_error: Exception | None = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.raise_error:
            raise self.raise_error
        ts = request.headers["X-Feedback-Timestamp"]
        expected = "v1=" + hmac.new(KEY.encode(), f"{ts}.".encode() + request.content, hashlib.sha256).hexdigest()
        if request.headers["X-Feedback-Sender"] != "co1" or request.headers["X-Feedback-Signature"] != expected:
            return httpx.Response(401, json={"detail": "Unauthorized"})
        if abs(int(ts) - time.time()) > 300:
            return httpx.Response(401, json={"detail": "Unauthorized"})
        if self.reply is not None:
            return self.reply
        return httpx.Response(201, json={"id": json.loads(request.content)["id"], "status": "stored"})


@pytest.fixture
def inbox(monkeypatch):
    monkeypatch.setattr(settings, "FEEDBACK_UPSTREAM_URL", URL)
    monkeypatch.setattr(settings, "FEEDBACK_SENDER_ID", "co1")
    monkeypatch.setattr(settings, "FEEDBACK_SENDER_KEY", KEY)
    fake = FakeInbox()
    transport = httpx.MockTransport(fake)
    app.dependency_overrides[get_feedback_transport] = lambda: transport
    yield fake
    app.dependency_overrides.pop(get_feedback_transport, None)


async def _audit(feedback_id: str) -> AuditLog:
    async with TestSessionLocal() as session:
        return (
            await session.execute(select(AuditLog).where(AuditLog.entity_id == uuid.UUID(feedback_id)))
        ).scalar_one()


@pytest.mark.asyncio
async def test_feedback_is_signed_forwarded_and_audited(client: AsyncClient, auth_headers: dict, inbox: FakeInbox):
    resp = await client.post(
        "/api/feedback",
        json={
            "category": "bug",
            "text": "acct invoice issue does not say which ledger setting is missing",
            "command": "acct invoice issue 1234",
            "error_output": "Error 409: ledger not configured",
            "cli_version": "0.1.0",
        },
        headers=auth_headers,
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["status"] == "stored"
    assert data["sender_id"] == "co1"
    assert data["upstream_url"] == URL

    assert len(inbox.requests) == 1
    sent = json.loads(inbox.requests[0].content)
    # Only what the operator supplied, plus id, service name and versions.
    assert set(sent) == {"id", "service", "category", "text", "command", "error_output", "meta"}
    assert sent["service"] == "backoffice"
    assert sent["meta"]["cli_version"] == "0.1.0"
    assert sent["id"] == data["id"]

    entry = await _audit(data["id"])
    assert entry.action == "feedback.send"
    assert entry.input_json["payload"] == sent
    assert entry.input_json["upstream_url"] == URL
    assert entry.output_json["upstream_status"] == 201


@pytest.mark.asyncio
async def test_destination_shows_where_feedback_goes(client: AsyncClient, auth_headers: dict, inbox: FakeInbox):
    resp = await client.get("/api/feedback/destination", headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json() == {"configured": True, "upstream_url": URL, "sender_id": "co1"}
    assert inbox.requests == []


@pytest.mark.asyncio
async def test_unconfigured_server_sends_nothing(client: AsyncClient, auth_headers: dict, monkeypatch):
    monkeypatch.setattr(settings, "FEEDBACK_UPSTREAM_URL", None)
    resp = await client.post("/api/feedback", json={"text": "hello"}, headers=auth_headers)
    assert resp.status_code == 503
    assert "Nothing was sent" in resp.json()["detail"]
    dest = await client.get("/api/feedback/destination", headers=auth_headers)
    assert dest.json() == {"configured": False, "upstream_url": None, "sender_id": None}


@pytest.mark.asyncio
async def test_inbox_rate_limit_is_passed_through(client: AsyncClient, auth_headers: dict, inbox: FakeInbox):
    inbox.reply = httpx.Response(429, json={"detail": "Too much feedback from this sender"}, headers={"Retry-After": "1200"})
    resp = await client.post("/api/feedback", json={"text": "again"}, headers=auth_headers)
    assert resp.status_code == 429
    assert resp.headers["Retry-After"] == "1200"
    assert "rate limiting" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_rejected_sender_key_is_a_502(client: AsyncClient, auth_headers: dict, inbox: FakeInbox, monkeypatch):
    monkeypatch.setattr(settings, "FEEDBACK_SENDER_KEY", "w" * 40)
    resp = await client.post("/api/feedback", json={"text": "hi"}, headers=auth_headers)
    assert resp.status_code == 502
    assert "FEEDBACK_SENDER_KEY" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_unreachable_inbox_is_still_audited(client: AsyncClient, auth_headers: dict, inbox: FakeInbox):
    inbox.raise_error = httpx.ConnectTimeout("timed out")
    resp = await client.post("/api/feedback", json={"text": "may or may not arrive"}, headers=auth_headers)
    assert resp.status_code == 502
    assert "may or may not have arrived" in resp.json()["detail"]
    async with TestSessionLocal() as session:
        rows = (await session.execute(
            select(AuditLog).where(AuditLog.action == "feedback.send").order_by(AuditLog.created_at.desc())
        )).scalars().all()
    latest = next(r for r in rows if r.input_json["payload"]["text"] == "may or may not arrive")
    assert latest.output_json["upstream_status"] == 0


@pytest.mark.asyncio
async def test_payload_limits(client: AsyncClient, auth_headers: dict, inbox: FakeInbox):
    for bad in (
        {"text": ""},
        {"text": "   "},
        {"text": "x" * 4001},
        {"text": "ok", "category": "rant"},
        {"text": "ok", "error_output": "e" * 4001},
    ):
        resp = await client.post("/api/feedback", json=bad, headers=auth_headers)
        assert resp.status_code == 422, bad
    assert inbox.requests == []


@pytest.mark.asyncio
async def test_feedback_send_permission_is_required(client: AsyncClient, auth_headers: dict, inbox: FakeInbox):
    resp = await client.post(
        "/api/users/invite",
        json={"email": f"noperm-{uuid.uuid4().hex[:6]}@test.com", "name": "No Perm", "password": "nopermpass123"},
        headers=auth_headers,
    )
    assert resp.status_code == 201, resp.text
    headers = {"Authorization": f"Bearer {create_access_token(uuid.UUID(resp.json()['id']), ['invoice:read'])}"}
    assert (await client.post("/api/feedback", json={"text": "hi"}, headers=headers)).status_code == 403
    assert (await client.get("/api/feedback/destination", headers=headers)).status_code == 403
    assert (await client.post("/api/feedback", json={"text": "hi"})).status_code == 401
    assert inbox.requests == []


def test_every_default_role_can_send_feedback():
    from app.services.auth import _DEFAULT_ROLES

    assert all("feedback:send" in perms for _, _, perms in _DEFAULT_ROLES)
