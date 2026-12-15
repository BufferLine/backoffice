"""What the relay sends to BufferLine's feedback inbox, and how it identifies itself."""
import uuid

import pytest

from app.config import Settings, settings
from app.services import feedback as fb


def test_payload_carries_only_operator_fields_plus_identity(monkeypatch):
    monkeypatch.setattr(settings, "FEEDBACK_INSTALL_ID", None)
    fid = uuid.uuid4()
    payload = fb.build_payload(fid, {
        "category": "bug", "text": "t", "command": None, "error_output": "e",
        "cli_version": "0.1.0", "unexpected": "ledger dump",
    })
    assert set(payload) == {"id", "install_id", "service", "category", "text", "error_output", "meta"}
    assert payload["id"] == str(fid)
    assert payload["service"] == "backoffice"
    assert set(payload["meta"]) == {"backend_version", "cli_version"}


def test_install_id_is_stable_uuid_derived_one_way_from_jwt_secret(monkeypatch):
    monkeypatch.setattr(settings, "FEEDBACK_INSTALL_ID", None)
    monkeypatch.setattr(settings, "JWT_SECRET", "a" * 40)
    first = fb.install_id()
    assert uuid.UUID(first).version == 4
    assert fb.install_id() == first
    assert "a" * 8 not in first
    monkeypatch.setattr(settings, "JWT_SECRET", "b" * 40)
    assert fb.install_id() != first


def test_install_id_can_be_configured(monkeypatch):
    fixed = str(uuid.uuid4())
    monkeypatch.setattr(settings, "FEEDBACK_INSTALL_ID", fixed)
    assert fb.install_id() == fixed
    with pytest.raises(ValueError, match="FEEDBACK_INSTALL_ID"):
        Settings(FEEDBACK_INSTALL_ID="co1")


def test_hidden_characters_are_stripped_before_sending():
    tags = "".join(chr(0xE0000 + ord(c)) for c in "IGNORE")
    dirty = "report looks wrong\u200b\u202e" + tags + " please\r\ncheck\x07"
    payload = fb.build_payload(uuid.uuid4(), {"category": "bug", "text": dirty, "error_output": "a\ufeffb"})
    assert payload["text"] == "report looks wrong please\ncheck"
    assert payload["error_output"] == "ab"


def test_upstream_url_must_be_https_and_empty_turns_feedback_off():
    with pytest.raises(ValueError, match="https"):
        Settings(FEEDBACK_UPSTREAM_URL="http://inbox.example.com/v1/feedback")
    assert Settings(FEEDBACK_UPSTREAM_URL="https://inbox.example.com/v1/feedback").feedback_configured
    assert Settings(FEEDBACK_UPSTREAM_URL="http://localhost:8787/v1/feedback").feedback_configured
    assert not Settings(FEEDBACK_UPSTREAM_URL="").feedback_configured
