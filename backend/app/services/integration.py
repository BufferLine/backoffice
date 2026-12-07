"""Integration sync orchestration service."""
import logging
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.integrations import get_provider
from app.integrations.base import BalanceSyncProvider, TransactionSyncProvider
from app.integrations.capabilities import Capability
from app.models.account import Account
from app.models.bank_transaction import BankTransaction
from app.models.integration import IntegrationEvent, IntegrationSyncState

logger = logging.getLogger(__name__)

_MAX_CONSECUTIVE_FAILURES = 5
# After _MAX_CONSECUTIVE_FAILURES, scheduled syncs back off to one attempt per cooldown
# instead of stopping for good: a success is the only thing that resets the counter, so
# a permanent stop would never recover once the provider is fixed.
_FAILURE_COOLDOWN = timedelta(hours=1)


def _paused(state: IntegrationSyncState, force: bool) -> bool:
    """True if this scheduled run should be skipped because the sync keeps failing.

    A manual sync (force=True) always runs, so an operator can retry right after
    fixing the cause (e.g. a provider re-whitelisting the server IP).
    """
    if force or state.consecutive_failures < _MAX_CONSECUTIVE_FAILURES:
        return False
    if state.last_failed_at is None:
        return False
    return datetime.now(timezone.utc) - state.last_failed_at < _FAILURE_COOLDOWN


async def _get_or_create_sync_state(
    db: AsyncSession,
    provider: str,
    capability: str,
    account_id: uuid.UUID | None = None,
) -> IntegrationSyncState:
    result = await db.execute(
        select(IntegrationSyncState).where(
            IntegrationSyncState.provider == provider,
            IntegrationSyncState.capability == capability,
            IntegrationSyncState.account_id == account_id,
        )
    )
    state = result.scalar_one_or_none()
    if state is None:
        state = IntegrationSyncState(
            provider=provider,
            capability=capability,
            account_id=account_id,
        )
        db.add(state)
        await db.flush()
    return state


async def _log_event(
    db: AsyncSession,
    provider: str,
    direction: str,
    event_type: str,
    status: str,
    result_json: dict | None = None,
    error_message: str | None = None,
) -> IntegrationEvent:
    event = IntegrationEvent(
        provider=provider,
        direction=direction,
        event_type=event_type,
        status=status,
        result_json=result_json,
        error_message=error_message,
    )
    db.add(event)
    await db.flush()
    return event


async def run_sync(
    db: AsyncSession,
    provider_name: str,
    capability: str,
    force: bool = False,
) -> dict:
    """
    Orchestrate a full sync run for the given provider and capability.

    force=True (manual syncs) runs even when repeated failures have paused the
    scheduled sync. Returns a summary dict: {inserted, skipped, errors}.
    """
    provider = get_provider(provider_name)

    if capability == Capability.SYNC_TRANSACTIONS:
        if not isinstance(provider, TransactionSyncProvider):
            raise ValueError(f"Provider {provider_name!r} does not support sync_transactions")
        return await _sync_transactions(db, provider_name, provider, force)

    if capability == Capability.SYNC_BALANCE:
        if not isinstance(provider, BalanceSyncProvider):
            raise ValueError(f"Provider {provider_name!r} does not support sync_balance")
        return await _sync_balances(db, provider_name, provider, force)

    raise ValueError(f"Unsupported capability: {capability!r}")


async def _sync_transactions(
    db: AsyncSession,
    provider_name: str,
    provider: TransactionSyncProvider,
    force: bool = False,
) -> dict:
    """Sync transactions for a provider. Maps accounts via Account.statement_source.

    Iterates over each linked account separately so that transactions are
    assigned to the correct account and sync cursors are tracked per-account.
    Falls back to a single account_id=None sync if no accounts are linked.
    """

    # Find accounts linked to this provider
    result = await db.execute(
        select(Account).where(Account.statement_source == provider_name, Account.is_active == True)  # noqa: E712
    )
    accounts = list(result.scalars().all())

    # Build list of (account_id, currency) pairs to sync; None if no accounts linked
    sync_targets: list[tuple[uuid.UUID | None, str | None]] = (
        [(a.id, a.currency) for a in accounts] if accounts else [(None, None)]
    )

    total_inserted = 0
    total_skipped = 0
    total_errors = 0

    for account_id, account_currency in sync_targets:
        state = await _get_or_create_sync_state(db, provider_name, Capability.SYNC_TRANSACTIONS, account_id)

        if _paused(state, force):
            logger.warning(
                "Skipping %s sync_transactions for account %s: %d consecutive failures",
                provider_name,
                account_id,
                state.consecutive_failures,
            )
            total_errors += state.consecutive_failures
            continue

        inserted = 0
        skipped = 0
        cursor = state.last_cursor
        since = state.last_synced_at.isoformat() if state.last_synced_at else None

        try:
            while True:
                transactions, next_cursor = await provider.sync_transactions(since=since, cursor=cursor)

                for tx in transactions:
                    # Skip transactions that don't match this account's currency
                    if account_currency and tx.currency != account_currency:
                        continue

                    stmt = (
                        pg_insert(BankTransaction)
                        .values(
                            id=uuid.uuid4(),
                            source=provider_name,
                            source_tx_id=tx.source_tx_id,
                            tx_date=tx.tx_date,
                            amount=tx.amount,
                            currency=tx.currency,
                            counterparty=tx.counterparty,
                            reference=tx.reference,
                            description=tx.description,
                            match_status="unmatched",
                            raw_data_json=tx.raw_data,
                            account_id=account_id,
                        )
                        .on_conflict_do_nothing(
                            constraint="uq_bank_transactions_source_tx"
                        )
                    )
                    result = await db.execute(stmt)
                    if result.rowcount and result.rowcount > 0:
                        inserted += 1
                    else:
                        skipped += 1

                state.last_cursor = next_cursor
                await db.flush()

                if next_cursor is None:
                    break
                cursor = next_cursor

            state.last_synced_at = datetime.now(timezone.utc)
            state.consecutive_failures = 0
            state.last_error = None
            await db.flush()

            total_inserted += inserted
            total_skipped += skipped

        except Exception as exc:
            total_errors += 1
            state.consecutive_failures += 1
            state.last_error = str(exc)
            state.last_failed_at = datetime.now(timezone.utc)
            await db.flush()

            await _log_event(
                db,
                provider_name,
                "outbound",
                "sync_transactions",
                "failed",
                error_message=f"account={account_id}: {exc}",
            )
            logger.exception("Error syncing transactions for %s account %s", provider_name, account_id)

    if total_errors == 0:
        await _log_event(
            db,
            provider_name,
            "outbound",
            "sync_transactions",
            "processed",
            result_json={"inserted": total_inserted, "skipped": total_skipped, "accounts": len(sync_targets)},
        )

    return {"inserted": total_inserted, "skipped": total_skipped, "errors": total_errors}


async def _sync_balances(
    db: AsyncSession,
    provider_name: str,
    provider: BalanceSyncProvider,
    force: bool = False,
) -> dict:
    """Sync balances and update Account.metadata_json via jsonb_set."""
    state = await _get_or_create_sync_state(db, provider_name, Capability.SYNC_BALANCE)

    if _paused(state, force):
        logger.warning(
            "Skipping %s sync_balance: %d consecutive failures",
            provider_name,
            state.consecutive_failures,
        )
        return {"inserted": 0, "skipped": 0, "errors": state.consecutive_failures}

    updated = 0
    errors = 0

    try:
        balances = await provider.sync_balances()

        for balance_info in balances:
            # Find matching account by statement_source and currency
            result = await db.execute(
                select(Account).where(
                    Account.statement_source == provider_name,
                    Account.currency == balance_info.currency,
                    Account.is_active == True,  # noqa: E712
                )
            )
            account = result.scalar_one_or_none()
            if account is None:
                continue

            # Use jsonb_set pattern to update only the live_balance key
            # without replacing the entire metadata_json object
            # Defensive base: jsonb_set requires an object. Rows can carry
            # SQL NULL, jsonb 'null', or any non-object scalar — all of those
            # would raise "cannot set path in scalar". Reset to '{}' first.
            await db.execute(
                text(
                    "UPDATE accounts SET metadata_json = "
                    "jsonb_set("
                    "CASE WHEN jsonb_typeof(metadata_json) = 'object' THEN metadata_json "
                    "ELSE CAST('{}' AS jsonb) END, "
                    "'{live_balance}', CAST(:val AS jsonb)) "
                    "WHERE id = :account_id"
                ),
                {
                    "val": f'{{"available": "{balance_info.available_balance}", "pending": "{balance_info.pending_balance}", "as_of": "{balance_info.as_of.isoformat() if balance_info.as_of else None}", "currency": "{balance_info.currency}"}}',
                    "account_id": str(account.id),
                },
            )
            updated += 1

        state.last_synced_at = datetime.now(timezone.utc)
        state.consecutive_failures = 0
        state.last_error = None
        await db.flush()

        await _log_event(
            db,
            provider_name,
            "outbound",
            "sync_balance",
            "processed",
            result_json={"updated_accounts": updated},
        )

    except Exception as exc:
        errors += 1
        state.consecutive_failures += 1
        state.last_error = str(exc)
        state.last_failed_at = datetime.now(timezone.utc)
        await db.flush()

        await _log_event(
            db,
            provider_name,
            "outbound",
            "sync_balance",
            "failed",
            error_message=str(exc),
        )
        logger.exception("Error syncing balances for %s", provider_name)

    return {"inserted": updated, "skipped": 0, "errors": errors}
