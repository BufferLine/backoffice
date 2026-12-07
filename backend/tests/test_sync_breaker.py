"""A failing sync backs off instead of stopping for good, and a manual sync always runs.

Regression: after 5 consecutive Aspire 403s the scheduled sync skipped every run, and
so did `acct integration sync`, because only a success reset the counter. The sync
stayed dead after Aspire fixed access.
"""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.integrations import _registry
from app.integrations.base import BalanceSyncProvider, IntegrationProvider, TransactionSyncProvider
from app.integrations.capabilities import Capability
from app.models.integration import IntegrationSyncState
from app.services import integration as integration_svc
from tests.conftest import TestSessionLocal


class _Flaky(IntegrationProvider, TransactionSyncProvider, BalanceSyncProvider):
    name = "flaky"
    display_name = "Flaky"

    def __init__(self):
        self.fail = True
        self.calls = 0

    async def sync_transactions(self, since=None, cursor=None):
        self.calls += 1
        if self.fail:
            raise RuntimeError("403 Forbidden")
        return [], None

    async def sync_balances(self):
        self.calls += 1
        if self.fail:
            raise RuntimeError("403 Forbidden")
        return []


@pytest.fixture
def flaky():
    provider = _Flaky()
    _registry[provider.name] = provider
    yield provider
    _registry.pop(provider.name, None)


async def _state(db, capability):
    result = await db.execute(
        select(IntegrationSyncState).where(
            IntegrationSyncState.provider == "flaky",
            IntegrationSyncState.capability == capability,
        )
    )
    return result.scalar_one()


async def _cleanup():
    async with TestSessionLocal() as db:
        for state in (await db.execute(select(IntegrationSyncState).where(IntegrationSyncState.provider == "flaky"))).scalars():
            await db.delete(state)
        await db.commit()


@pytest.mark.parametrize("capability", [Capability.SYNC_TRANSACTIONS, Capability.SYNC_BALANCE])
async def test_scheduled_sync_pauses_then_retries_after_cooldown(flaky, capability):
    try:
        async with TestSessionLocal() as db:
            for _ in range(integration_svc._MAX_CONSECUTIVE_FAILURES):
                await integration_svc.run_sync(db, "flaky", capability)
            assert flaky.calls == integration_svc._MAX_CONSECUTIVE_FAILURES

            # Within the cooldown the scheduled run does not call the provider.
            await integration_svc.run_sync(db, "flaky", capability)
            assert flaky.calls == integration_svc._MAX_CONSECUTIVE_FAILURES

            # Once the cooldown has passed it tries again, and a success clears the pause.
            state = await _state(db, capability)
            state.last_failed_at = datetime.now(timezone.utc) - integration_svc._FAILURE_COOLDOWN - timedelta(seconds=1)
            flaky.fail = False
            result = await integration_svc.run_sync(db, "flaky", capability)
            assert flaky.calls == integration_svc._MAX_CONSECUTIVE_FAILURES + 1
            assert result["errors"] == 0
            state = await _state(db, capability)
            assert state.consecutive_failures == 0
            await db.commit()
    finally:
        await _cleanup()


@pytest.mark.parametrize("capability", [Capability.SYNC_TRANSACTIONS, Capability.SYNC_BALANCE])
async def test_manual_sync_runs_while_paused(flaky, capability):
    try:
        async with TestSessionLocal() as db:
            for _ in range(integration_svc._MAX_CONSECUTIVE_FAILURES):
                await integration_svc.run_sync(db, "flaky", capability)
            flaky.fail = False

            result = await integration_svc.run_sync(db, "flaky", capability, force=True)

            assert flaky.calls == integration_svc._MAX_CONSECUTIVE_FAILURES + 1
            assert result["errors"] == 0
            assert (await _state(db, capability)).consecutive_failures == 0
            await db.commit()
    finally:
        await _cleanup()


async def test_rows_paused_before_the_upgrade_get_one_attempt(flaky):
    """Rows that hit the limit before last_failed_at existed have it NULL: retry them."""
    try:
        async with TestSessionLocal() as db:
            db.add(IntegrationSyncState(
                provider="flaky", capability=Capability.SYNC_BALANCE, account_id=None,
                consecutive_failures=5, last_failed_at=None,
            ))
            await db.flush()
            flaky.fail = False

            await integration_svc.run_sync(db, "flaky", Capability.SYNC_BALANCE)

            assert flaky.calls == 1
            assert (await _state(db, Capability.SYNC_BALANCE)).consecutive_failures == 0
            await db.commit()
    finally:
        await _cleanup()
