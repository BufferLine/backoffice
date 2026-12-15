"""The relay's request signature must match what BufferLine/feedback-inbox verifies."""
import json
import uuid

import pytest

from app.config import Settings
from app.services.feedback import build_payload, sign

# Same vector as BufferLine/feedback-inbox README.md and test/inbox.test.js.
RAW = (
    '{"id":"0b6e3c1e-4f0a-4d3e-9a51-2f7d8c9e1a10","service":"backoffice","category":"idea",'
    '"text":"Add acct report cashflow","meta":{"backend_version":"0.1.0"}}'
)
SIG = "v1=a379e0f9b2009f735a5828251f3bf9d0569de4e613709266e6717aa68ddacbc6"


def test_signature_matches_shared_vector():
    assert sign("k" * 40, 1_800_000_000, RAW.encode()) == SIG


def test_payload_carries_only_operator_fields():
    fid = uuid.uuid4()
    payload = build_payload(fid, {
        "category": "bug", "text": "t", "command": None, "error_output": "e",
        "cli_version": "0.1.0", "unexpected": "ledger dump",
    })
    assert set(payload) == {"id", "service", "category", "text", "error_output", "meta"}
    assert payload["service"] == "backoffice"
    assert set(payload["meta"]) == {"backend_version", "cli_version"}
    assert payload["id"] == str(fid)
    json.dumps(payload)


def test_upstream_url_must_be_https():
    with pytest.raises(ValueError, match="https"):
        Settings(FEEDBACK_UPSTREAM_URL="http://inbox.example.com/v1/feedback")
    Settings(FEEDBACK_UPSTREAM_URL="https://inbox.example.com/v1/feedback", FEEDBACK_SENDER_KEY="x" * 32)
    Settings(FEEDBACK_UPSTREAM_URL="http://localhost:8787/v1/feedback")


def test_short_sender_key_is_refused():
    with pytest.raises(ValueError, match="FEEDBACK_SENDER_KEY"):
        Settings(FEEDBACK_UPSTREAM_URL="https://inbox.example.com/v1/feedback", FEEDBACK_SENDER_KEY="short")
