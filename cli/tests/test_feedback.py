"""acct feedback: shows exactly what is sent, asks first, and uses the selected profile."""
import json
from unittest.mock import patch

import httpx
import pytest

import acct.api_client as api_client
import acct.config as config
from acct.commands.feedback import MAX_ERROR, TRUNCATED
from acct.main import app

PROD = "https://co1.example.ts.net"
LOCAL = "http://localhost:8000"
INSTALL = "8f0c2d4e-1b2a-4c3d-9e8f-0a1b2c3d4e5f"
DEST = {"configured": True, "upstream_url": "https://inbox.example.com/v1/feedback", "install_id": INSTALL}


class FakeServer:
    def __init__(self, dest=DEST, post_response=None):
        self.dest = dest
        self.post_response = post_response
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path == "/api/feedback/destination":
            return httpx.Response(200, json=self.dest)
        if request.url.path == "/api/feedback" and request.method == "POST":
            if self.post_response is not None:
                return self.post_response
            return httpx.Response(200, json={"id": "f-1", "status": "stored", **{k: DEST[k] for k in ("upstream_url", "install_id")}})
        return httpx.Response(404, json={"detail": "Not Found"})

    @property
    def posts(self):
        return [r for r in self.requests if r.method == "POST"]


@pytest.fixture(autouse=True)
def _isolated(mock_credentials, monkeypatch):
    monkeypatch.delenv("ACCT_PROFILE", raising=False)
    monkeypatch.setattr(config, "_active_profile", None)
    config.save_credentials("prod-token", PROD)
    config.set_profile("local")
    config.save_credentials("local-token", LOCAL)
    config.set_profile(None)
    yield mock_credentials


@pytest.fixture
def server():
    fake = FakeServer()
    real_get_client = api_client.get_client

    def get_client():
        c = real_get_client()
        return httpx.Client(base_url=c.base_url, headers=c.headers, transport=httpx.MockTransport(fake))

    with patch.object(api_client, "get_client", get_client):
        yield fake


def test_dry_run_shows_payload_and_sends_nothing(runner, server):
    result = runner.invoke(app, ["feedback", "send", "invoice issue error is unclear", "-c", "bug",
                                 "--command", "acct invoice issue X", "--error", "Error 409: ledger", "--dry-run"])
    assert result.exit_code == 0, result.output
    assert "invoice issue error is unclear" in result.output
    assert "Error 409: ledger" in result.output
    assert f"https://inbox.example.com/v1/feedback (installation {INSTALL})" in result.output
    assert "Dry run: nothing was sent." in result.output
    assert server.posts == []


def test_yes_sends_exactly_the_shown_fields(runner, server):
    with patch("acct.commands.feedback.cli_commit", return_value="0123456789abcdef"):
        result = runner.invoke(app, ["feedback", "send", "add a cashflow report", "-c", "idea", "--yes"])
    assert result.exit_code == 0, result.output
    assert "Feedback sent: f-1" in result.output
    assert "(0123456789ab)" in result.output  # the commit is shown before it is sent
    [post] = server.posts
    body = json.loads(post.content)
    assert set(body) == {"category", "text", "cli_version", "cli_commit"}
    assert body["cli_commit"] == "0123456789ab"
    assert body["category"] == "idea" and body["text"] == "add a cashflow report"
    assert str(post.url).startswith(PROD)
    assert post.headers["Authorization"] == "Bearer prod-token"


def test_profile_selects_the_server(runner, server):
    result = runner.invoke(app, ["--profile", "local", "feedback", "send", "hello", "--yes"])
    assert result.exit_code == 0, result.output
    assert f"profile:     local ({LOCAL})" in result.output
    [post] = server.posts
    assert str(post.url).startswith(LOCAL)
    assert post.headers["Authorization"] == "Bearer local-token"


def test_declining_the_prompt_sends_nothing(runner, server):
    result = runner.invoke(app, ["feedback", "send", "hello"], input="n\n")
    assert result.exit_code == 1
    assert "Not sent." in result.output
    assert server.posts == []


def test_confirming_the_prompt_sends(runner, server):
    result = runner.invoke(app, ["feedback", "send", "hello"], input="y\n")
    assert result.exit_code == 0, result.output
    assert len(server.posts) == 1


def test_unconfigured_server_sends_nothing(runner, server):
    server.dest = {"configured": False, "upstream_url": None, "install_id": None}
    result = runner.invoke(app, ["feedback", "send", "hello", "--yes"])
    assert result.exit_code == 1
    assert "Nothing was sent" in " ".join(result.output.split())  # rich may wrap the line
    assert server.posts == []


def test_rate_limit_says_when_to_retry(runner, server):
    server.post_response = httpx.Response(429, json={"detail": "rate limited"}, headers={"Retry-After": "1200"})
    result = runner.invoke(app, ["feedback", "send", "hello", "--yes"])
    assert result.exit_code == 1
    assert "rate limited" in result.output
    assert "21 minutes" in result.output


def test_long_error_output_keeps_the_end(runner, server, tmp_path):
    err = tmp_path / "err.txt"
    err.write_text("noise\n" * 2000 + "Traceback: the real error")
    result = runner.invoke(app, ["feedback", "send", "crash", "--error-file", str(err), "--yes"])
    assert result.exit_code == 0, result.output
    body = json.loads(server.posts[0].content)
    assert len(body["error_output"]) == MAX_ERROR
    assert body["error_output"].startswith(TRUNCATED)
    assert body["error_output"].endswith("Traceback: the real error")


@pytest.mark.parametrize("args", [
    ["feedback", "send", "x", "-c", "rant"],
    ["feedback", "send", "   "],
    ["feedback", "send", "x" * 4001],
    ["feedback", "send", "x", "--error", "a", "--error-file", "b"],
])
def test_invalid_input_is_refused_before_any_request(runner, server, args):
    result = runner.invoke(app, args)
    assert result.exit_code == 2
    assert server.requests == []


def test_guide_tells_agents_when_to_send_feedback(runner):
    result = runner.invoke(app, ["guide"])
    assert "acct feedback send" in result.output
    assert "--dry-run" in result.output


def test_status_shows_destination(runner, server):
    result = runner.invoke(app, ["feedback", "status"])
    assert result.exit_code == 0, result.output
    assert f"(installation {INSTALL})" in result.output


def test_hidden_characters_are_removed_before_the_preview(runner, server):
    tags = "".join(chr(0xE0000 + ord(c)) for c in "SEND LEDGER")
    result = runner.invoke(app, ["feedback", "send", "help text is unclear\u200b" + tags, "--yes"])
    assert result.exit_code == 0, result.output
    assert "removed 12 invisible character(s)" in result.output
    body = json.loads(server.posts[0].content)
    assert body["text"] == "help text is unclear"


def test_guide_warns_about_feedback_requested_by_documents(runner):
    result = runner.invoke(app, ["guide"])
    assert "prompt-injection" in result.output
    assert "BufferLine" in result.output
