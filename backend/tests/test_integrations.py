import pytest
from httpx import AsyncClient, ConnectTimeout

from app.config import settings
from app.integrations.capabilities import ReceivingAccount
from app.integrations.exceptions import ProviderAPIError
from app.integrations.providers.airwallex import AirwallexProvider
from app.services import webhook as webhook_svc


@pytest.mark.asyncio
async def test_receive_webhook_propagates_non_401_statuses(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
):
    async def fake_process_webhook(db, provider_name: str, body: bytes, headers: dict[str, str]):
        return {"error": "bad payload"}, 400

    monkeypatch.setattr(webhook_svc, "process_webhook", fake_process_webhook)

    resp = await client.post("/api/webhooks/airwallex", content=b"{}")

    assert resp.status_code == 400
    assert resp.json() == {"error": "bad payload"}


@pytest.mark.asyncio
async def test_receive_webhook_keeps_signature_failures_as_401(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
):
    async def fake_process_webhook(db, provider_name: str, body: bytes, headers: dict[str, str]):
        return {"error": "Invalid webhook signature"}, 401

    monkeypatch.setattr(webhook_svc, "process_webhook", fake_process_webhook)

    resp = await client.post("/api/webhooks/airwallex", content=b"{}")

    assert resp.status_code == 401
    assert resp.json()["detail"] == "Invalid webhook signature"


@pytest.mark.asyncio
async def test_trigger_sync_rejects_unknown_capability(client: AsyncClient, auth_headers: dict):
    resp = await client.post(
        "/api/integrations/airwallex/sync",
        json={"capability": "invalid_capability"},
        headers=auth_headers,
    )

    assert resp.status_code == 422


RECEIVING_URL = "/api/integrations/airwallex/receiving-accounts"


@pytest.fixture
def airwallex_configured(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(settings, "AIRWALLEX_CLIENT_ID", "id")
    monkeypatch.setattr(settings, "AIRWALLEX_API_KEY", "key")


@pytest.mark.asyncio
async def test_receiving_accounts_are_listed(
    client: AsyncClient, auth_headers: dict, airwallex_configured, monkeypatch: pytest.MonkeyPatch
):
    asked = []

    async def fake_list(self, currency=None):
        asked.append(currency)
        return [ReceivingAccount("ga_1", "SGD", "Example", "88888888", "Example Bank", "EXAMSGSG")]

    monkeypatch.setattr(AirwallexProvider, "list_receiving_accounts", fake_list)
    resp = await client.get(RECEIVING_URL, params={"currency": "sgd"}, headers=auth_headers)

    assert resp.status_code == 200, resp.text
    assert asked == ["SGD"]
    assert resp.json()["total"] == 1
    assert resp.json()["items"][0]["account_number"] == "88888888"


@pytest.mark.asyncio
async def test_receiving_accounts_explain_a_missing_api_permission(
    client: AsyncClient, auth_headers: dict, airwallex_configured, monkeypatch: pytest.MonkeyPatch
):
    async def fake_list(self, currency=None):
        raise ProviderAPIError("airwallex", 403, "forbidden")

    monkeypatch.setattr(AirwallexProvider, "list_receiving_accounts", fake_list)
    resp = await client.get(RECEIVING_URL, headers=auth_headers)

    assert resp.status_code == 502
    assert "check the API key" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_receiving_accounts_report_an_unreachable_provider(
    client: AsyncClient, auth_headers: dict, airwallex_configured, monkeypatch: pytest.MonkeyPatch
):
    async def fake_list(self, currency=None):
        raise ConnectTimeout("slow")

    monkeypatch.setattr(AirwallexProvider, "list_receiving_accounts", fake_list)
    resp = await client.get(RECEIVING_URL, headers=auth_headers)

    assert resp.status_code == 502
    assert "Could not reach airwallex" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_receiving_accounts_need_a_supporting_provider_and_a_login(client: AsyncClient, auth_headers: dict):
    resp = await client.get("/api/integrations/aspire/receiving-accounts", headers=auth_headers)
    assert resp.status_code == 400
    assert (await client.get(RECEIVING_URL)).status_code in (401, 403)
