"""Unit tests for Airwallex provider FX rate and payment link methods."""

from unittest.mock import AsyncMock, patch

import pytest

from app.integrations.base import FXRateProvider, PaymentLinkProvider
from app.integrations.capabilities import Capability
from app.integrations.providers.airwallex import AirwallexProvider


class TestAirwallexCapabilities:
    def test_has_fx_rate_capability(self):
        p = AirwallexProvider()
        assert Capability.FETCH_FX_RATE in p.capabilities

    def test_has_payment_link_capability(self):
        p = AirwallexProvider()
        assert Capability.CREATE_PAYMENT_LINK in p.capabilities

    def test_is_fx_rate_provider(self):
        p = AirwallexProvider()
        assert isinstance(p, FXRateProvider)

    def test_is_payment_link_provider(self):
        p = AirwallexProvider()
        assert isinstance(p, PaymentLinkProvider)

    def test_all_capabilities(self):
        p = AirwallexProvider()
        cap_values = {c.value for c in p.capabilities}
        assert "sync_transactions" in cap_values
        assert "sync_balance" in cap_values
        assert "receive_webhook" in cap_values
        assert "create_payment_link" in cap_values
        assert "initiate_transfer" in cap_values
        assert "fetch_fx_rate" in cap_values


class TestAirwallexFXRate:
    @pytest.mark.asyncio
    async def test_fetch_fx_rate(self):
        p = AirwallexProvider()
        mock_response = {
            "client_rate": "0.7432",
            "inverse_rate": "1.3455",
            "valid_to": "2026-03-21T12:00:00Z",
        }
        with patch.object(p, "_request", new_callable=AsyncMock, return_value=mock_response):
            result = await p.fetch_fx_rate(sell_currency="USD", buy_currency="SGD")

        assert result.sell_currency == "USD"
        assert result.buy_currency == "SGD"
        assert str(result.rate) == "0.7432"
        assert str(result.inverse_rate) == "1.3455"
        assert result.valid_until is not None

    @pytest.mark.asyncio
    async def test_fetch_fx_rate_no_inverse(self):
        p = AirwallexProvider()
        mock_response = {"rate": "1.35", "client_rate": "1.35"}
        with patch.object(p, "_request", new_callable=AsyncMock, return_value=mock_response):
            result = await p.fetch_fx_rate(sell_currency="SGD", buy_currency="USD")

        assert str(result.rate) == "1.35"
        assert result.inverse_rate is None
        assert result.valid_until is None

    @pytest.mark.asyncio
    async def test_fetch_fx_rate_passes_amounts(self):
        p = AirwallexProvider()
        mock_request = AsyncMock(return_value={"client_rate": "1.0"})
        with patch.object(p, "_request", mock_request):
            await p.fetch_fx_rate(
                sell_currency="USD",
                buy_currency="SGD",
                sell_amount="1000",
            )

        mock_request.assert_called_once_with(
            "GET",
            "/api/v1/fx/rates/current",
            params={"sell_currency": "USD", "buy_currency": "SGD", "sell_amount": "1000"},
        )


class TestAirwallexPaymentLink:
    @pytest.mark.asyncio
    async def test_create_payment_link(self):
        p = AirwallexProvider()
        mock_response = {
            "id": "pl_abc123",
            "url": "https://checkout.airwallex.com/pay/pl_abc123",
            "expires_at": "2026-04-01T00:00:00Z",
        }
        with patch.object(p, "_request", new_callable=AsyncMock, return_value=mock_response):
            result = await p.create_payment_link(
                amount="100.00",
                currency="USD",
                reference="INV-2026-0001",
            )

        assert result.url == "https://checkout.airwallex.com/pay/pl_abc123"
        assert result.provider_id == "pl_abc123"
        assert result.expires_at is not None

    @pytest.mark.asyncio
    async def test_create_payment_link_request_body(self):
        p = AirwallexProvider()
        mock_request = AsyncMock(return_value={"id": "pl_x", "url": "https://example.com"})
        with patch.object(p, "_request", mock_request):
            await p.create_payment_link(
                amount="50.00",
                currency="SGD",
                reference="INV-TEST",
                metadata={"invoice_id": "123"},
            )

        mock_request.assert_called_once_with(
            "POST",
            "/api/v1/pa/payment_links/create",
            json={
                "amount": "50.00",
                "currency": "SGD",
                "title": "INV-TEST",
                "reusable": False,
                "metadata": {"invoice_id": "123"},
            },
        )

    @pytest.mark.asyncio
    async def test_create_payment_link_no_expiry(self):
        p = AirwallexProvider()
        mock_response = {"id": "pl_y", "url": "https://example.com/pay"}
        with patch.object(p, "_request", new_callable=AsyncMock, return_value=mock_response):
            result = await p.create_payment_link(
                amount="10.00", currency="USD", reference="REF"
            )

        assert result.expires_at is None


def _global_account(**overrides) -> dict:
    return {
        "id": "ga_1",
        "account_name": "Example Pte. Ltd.",
        "account_number": "88888888",
        "country_code": "SG",
        "institution": {"name": "Example Bank", "address": "1 Road", "city": "Singapore"},
        "nick_name": "Main",
        "status": "ACTIVE",
        "swift_code": "EXAMSGSG",
        "supported_features": [
            {"currency": "SGD", "type": "DEPOSIT", "transfer_method": "LOCAL",
             "routing_codes": [{"type": "bank_code", "value": "1234"}]},
            {"currency": "SGD", "type": "DEPOSIT", "transfer_method": "SWIFT",
             "routing_codes": [{"type": "swift", "value": "OTHERSGX"}]},
            {"currency": "USD", "type": "DEPOSIT", "routing_codes": []},
            {"currency": "EUR", "type": "DIRECT_DEBIT", "routing_codes": []},
        ],
        **overrides,
    }


class TestAirwallexReceivingAccounts:
    async def _list(self, *pages: dict, currency: str | None = None):
        p = AirwallexProvider()
        request = AsyncMock(side_effect=list(pages))
        with patch.object(p, "_request", request):
            return await p.list_receiving_accounts(currency), request

    def test_has_capability(self):
        assert Capability.LIST_RECEIVING_ACCOUNTS in AirwallexProvider().capabilities

    @pytest.mark.asyncio
    async def test_one_entry_per_deposit_currency(self):
        accounts, _ = await self._list({"items": [_global_account()]})
        assert [a.currency for a in accounts] == ["SGD", "USD"]

    @pytest.mark.asyncio
    async def test_currency_filter_and_mapping(self):
        accounts, request = await self._list({"items": [_global_account()]}, currency="SGD")
        assert len(accounts) == 1
        a = accounts[0]
        assert (a.bank_name, a.account_number, a.swift_code) == ("Example Bank", "88888888", "OTHERSGX")
        assert a.routing_codes == {"bank_code": ["1234"]}
        assert a.transfer_methods == ["LOCAL", "SWIFT"]
        request.assert_called_once_with(
            "GET", "/api/v1/global_accounts",
            params={"status": "ACTIVE", "page_size": 100, "supported_features.currency": "SGD"},
        )

    @pytest.mark.asyncio
    async def test_account_swift_and_iban_are_fallbacks(self):
        accounts, _ = await self._list({"items": [_global_account(account_number=None, iban="GB00TEST")]}, currency="USD")
        assert (accounts[0].account_number, accounts[0].swift_code) == ("GB00TEST", "EXAMSGSG")

    @pytest.mark.asyncio
    async def test_euro_payers_get_the_iban(self):
        features = [{"currency": c, "type": "DEPOSIT", "routing_codes": []} for c in ("EUR", "GBP")]
        accounts, _ = await self._list({"items": [_global_account(iban="GB00TEST", supported_features=features)]})
        assert {a.currency: a.account_number for a in accounts} == {"EUR": "GB00TEST", "GBP": "88888888"}

    @pytest.mark.asyncio
    async def test_keeps_every_routing_code_of_a_type(self):
        features = [{"currency": "USD", "type": "DEPOSIT", "transfer_method": "LOCAL",
                     "routing_codes": [{"type": "ach", "value": v}]} for v in ("1", "2", "1")]
        accounts, _ = await self._list({"items": [_global_account(supported_features=features)]})
        assert accounts[0].routing_codes == {"ach": ["1", "2"]}

    @pytest.mark.asyncio
    async def test_skips_accounts_that_cannot_be_paid(self):
        items = [_global_account(status="CLOSED"), _global_account(account_number=None)]
        accounts, _ = await self._list({"items": items})
        assert accounts == []

    @pytest.mark.asyncio
    async def test_follows_the_page_cursor(self):
        accounts, request = await self._list(
            {"items": [_global_account()], "page_after": "c1"},
            {"items": [_global_account(id="ga_2")], "page_after": ""},
            currency="SGD",
        )
        assert [a.provider_account_id for a in accounts] == ["ga_1", "ga_2"]
        assert request.call_args_list[1].kwargs["params"]["page"] == "c1"
