"""Defaults that mean "today" or "this month" follow the business date (SGT), not the server's.

Regression: the trial balance defaulted to date.today(). On a UTC server between
00:00 and 08:00 SGT that was yesterday, so entries posted with today's SGT date were
left out (test_crypto_ledger failed in CI at 17:50 UTC).
"""
import uuid
from datetime import timedelta
from decimal import Decimal

import pytest
from httpx import AsyncClient

from app.business_date import today_local


async def _account(client, h, name, cls):
    resp = await client.post(
        "/api/accounts",
        json={"name": name, "account_type": "bank" if cls == "asset" else "other", "account_class": cls,
              "currency": "SGD", "opening_balance_date": "2026-01-01"},
        headers=h,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


@pytest.mark.asyncio
async def test_trial_balance_defaults_to_the_business_date(client: AsyncClient, auth_headers: dict, monkeypatch):
    tag = uuid.uuid4().hex[:6]
    bank = await _account(client, auth_headers, f"BD bank {tag}", "asset")
    revenue = await _account(client, auth_headers, f"BD revenue {tag}", "revenue")
    resp = await client.post(
        "/api/journal-entries",
        json={"entry_date": today_local().isoformat(), "description": "posted today (SGT)", "is_confirmed": True,
              "lines": [{"account_id": bank, "debit": "123.45", "currency": "SGD"},
                        {"account_id": revenue, "credit": "123.45", "currency": "SGD"}]},
        headers=auth_headers,
    )
    assert resp.status_code == 201, resp.text

    async def bank_debit():
        tb = await client.get("/api/journal-entries/trial-balance", headers=auth_headers)
        assert tb.status_code == 200, tb.text
        row = next((r for r in tb.json()["rows"] if r["account_id"] == bank), None)
        return Decimal(row["total_debit"]) if row else Decimal("0")

    assert await bank_debit() == Decimal("123.45")

    # The default really comes from the business date: a business "today" of
    # yesterday leaves today's entry out, exactly what a UTC date.today() did.
    import app.services.journal as journal

    monkeypatch.setattr(journal, "today_local", lambda: today_local() - timedelta(days=1))
    assert await bank_debit() == Decimal("0")


@pytest.mark.asyncio
async def test_todo_defaults_to_the_business_month(client: AsyncClient, auth_headers: dict, monkeypatch):
    import app.api.tasks as tasks_api

    monkeypatch.setattr(tasks_api, "current_period", lambda: "2030-01")
    resp = await client.get("/api/tasks/todo", headers=auth_headers)
    assert resp.status_code == 200, resp.text
    assert resp.json()["period"] == "2030-01"
