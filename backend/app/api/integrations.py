import uuid
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AuthenticatedUser, require_permission
from app.database import get_db
from app.integrations import get_provider, list_providers
from app.integrations.base import FXRateProvider, PaymentLinkProvider, ReceivingAccountProvider
from app.integrations.capabilities import Capability
from app.integrations.exceptions import ProviderAPIError
from app.models.integration import IntegrationEvent
from app.schemas.integration import (
    FXRateRequest,
    FXRateResponse,
    IntegrationEventListResponse,
    IntegrationEventResponse,
    PaymentLinkRequest,
    PaymentLinkResponse,
    ProviderCapabilityInfo,
    ProviderListResponse,
    ReceivingAccountListResponse,
    ReceivingAccountResponse,
    SyncRequest,
    SyncResponse,
    TestConnectionResponse,
)
from app.services import integration as integration_svc
from app.services import webhook as webhook_svc
from app.services.company import integration_company
from app.tenancy import set_company_context

router = APIRouter()


# --- Webhook endpoint (no auth, verified via provider signature) ---

@router.post("/webhooks/{provider}", status_code=status.HTTP_200_OK)
async def receive_webhook(
    provider: str,
    request: Request,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict:
    body = await request.body()
    headers = dict(request.headers)

    # Import providers to ensure registry is populated
    import app.integrations.providers  # noqa: F401

    try:
        get_provider(provider)
    except KeyError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Unknown provider: {provider}")

    # Webhooks are signed with the server's credentials, so they belong to their company.
    company = await integration_company(db)
    if company is None:
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"error": "The company owning the integration credentials is inactive or unknown "
                              "(INTEGRATIONS_COMPANY, else the first company created)"},
        )
    await set_company_context(db, company.id)

    result, http_status = await webhook_svc.process_webhook(db, provider, body, headers)

    if http_status == status.HTTP_401_UNAUTHORIZED:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=result.get("error"))
    if http_status != status.HTTP_200_OK:
        return JSONResponse(status_code=http_status, content=result)

    return result


# --- Integration management endpoints ---


async def _owns_credentials(db: AsyncSession, current_user: AuthenticatedUser) -> bool:
    company = await integration_company(db)
    return company is not None and company.id == current_user.company_id


async def _require_credentials(db: AsyncSession, current_user: AuthenticatedUser) -> None:
    """The server's provider credentials may only act for the company they belong to."""
    if not await _owns_credentials(db, current_user):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This server's integration credentials do not belong to this company "
                   "(see INTEGRATIONS_COMPANY); per-company credentials are not supported yet",
        )

def _is_configured(provider_name: str) -> bool:
    """Whether the static credentials a provider needs are present in settings."""
    from app.config import settings

    if provider_name == "airwallex":
        return bool(settings.AIRWALLEX_CLIENT_ID and settings.AIRWALLEX_API_KEY)
    if provider_name == "aspire":
        return bool(settings.ASPIRE_CLIENT_ID and settings.ASPIRE_API_KEY)
    if provider_name == "coinbase":
        return bool(settings.COINBASE_API_KEY_NAME and settings.COINBASE_API_PRIVATE_KEY)
    return False


@router.get("/integrations", response_model=ProviderListResponse)
async def list_integrations(
    current_user: Annotated[AuthenticatedUser, Depends(require_permission("integration:read"))],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> ProviderListResponse:
    import app.integrations.providers  # noqa: F401

    owns = await _owns_credentials(db, current_user)
    providers = []
    for p in list_providers():
        configured = owns and _is_configured(p.name)

        providers.append(
            ProviderCapabilityInfo(
                name=p.name,
                display_name=p.display_name,
                capabilities=list(p.capabilities),
                configured=configured,
            )
        )

    return ProviderListResponse(providers=providers, total=len(providers))


@router.get("/integrations/{provider}", response_model=ProviderCapabilityInfo)
async def get_integration(
    provider: str,
    current_user: Annotated[AuthenticatedUser, Depends(require_permission("integration:read"))],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> ProviderCapabilityInfo:
    import app.integrations.providers  # noqa: F401

    try:
        p = get_provider(provider)
    except KeyError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Unknown provider: {provider}")

    configured = await _owns_credentials(db, current_user) and _is_configured(p.name)

    return ProviderCapabilityInfo(
        name=p.name,
        display_name=p.display_name,
        capabilities=list(p.capabilities),
        configured=configured,
    )


@router.post("/integrations/{provider}/test", response_model=TestConnectionResponse)
async def test_integration(
    provider: str,
    current_user: Annotated[AuthenticatedUser, Depends(require_permission("integration:write"))],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> TestConnectionResponse:
    import app.integrations.providers  # noqa: F401
    await _require_credentials(db, current_user)

    try:
        p = get_provider(provider)
    except KeyError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Unknown provider: {provider}")

    detail = await p.test_connection()
    return TestConnectionResponse(
        provider=provider,
        status=detail.get("status", "unknown"),
        detail=detail,
    )


@router.post("/integrations/{provider}/sync", response_model=SyncResponse)
async def trigger_sync(
    provider: str,
    data: SyncRequest,
    current_user: Annotated[AuthenticatedUser, Depends(require_permission("integration:write"))],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> SyncResponse:
    import app.integrations.providers  # noqa: F401

    try:
        get_provider(provider)
    except KeyError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Unknown provider: {provider}")
    await _require_credentials(db, current_user)

    try:
        # A manual sync always runs, even while repeated failures pause the scheduled one.
        result = await integration_svc.run_sync(db, provider, data.capability, force=True)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

    return SyncResponse(
        provider=provider,
        capability=data.capability,
        inserted=result.get("inserted", 0),
        skipped=result.get("skipped", 0),
        errors=result.get("errors", 0),
    )


@router.post("/integrations/{provider}/fx-rate", response_model=FXRateResponse)
async def get_fx_rate(
    provider: str,
    data: FXRateRequest,
    current_user: Annotated[AuthenticatedUser, Depends(require_permission("integration:read"))],
) -> FXRateResponse:
    import app.integrations.providers  # noqa: F401

    try:
        p = get_provider(provider)
    except KeyError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Unknown provider: {provider}")

    if not isinstance(p, FXRateProvider):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"{provider} does not support FX rates")

    result = await p.fetch_fx_rate(
        sell_currency=data.sell_currency,
        buy_currency=data.buy_currency,
        sell_amount=data.sell_amount,
        buy_amount=data.buy_amount,
    )
    return FXRateResponse(
        sell_currency=result.sell_currency,
        buy_currency=result.buy_currency,
        rate=str(result.rate),
        inverse_rate=str(result.inverse_rate) if result.inverse_rate else None,
        valid_until=result.valid_until,
    )


@router.post("/integrations/{provider}/payment-link", response_model=PaymentLinkResponse)
async def create_payment_link(
    provider: str,
    data: PaymentLinkRequest,
    current_user: Annotated[AuthenticatedUser, Depends(require_permission("integration:write"))],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> PaymentLinkResponse:
    import app.integrations.providers  # noqa: F401
    await _require_credentials(db, current_user)

    try:
        p = get_provider(provider)
    except KeyError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Unknown provider: {provider}")

    if not isinstance(p, PaymentLinkProvider):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=f"{provider} does not support payment links"
        )

    result = await p.create_payment_link(
        amount=data.amount,
        currency=data.currency,
        reference=data.reference,
        metadata=data.metadata,
    )
    return PaymentLinkResponse(
        url=result.url,
        provider_id=result.provider_id,
        expires_at=result.expires_at,
    )


@router.get("/integrations/{provider}/receiving-accounts", response_model=ReceivingAccountListResponse)
async def list_receiving_accounts(
    provider: str,
    current_user: Annotated[AuthenticatedUser, Depends(require_permission("integration:read"))],
    db: Annotated[AsyncSession, Depends(get_db)],
    currency: Annotated[str | None, Query(pattern=r"^[A-Za-z]{3}$")] = None,
) -> ReceivingAccountListResponse:
    """Bank details clients can pay into, read live from the provider (nothing is stored)."""
    import app.integrations.providers  # noqa: F401
    await _require_credentials(db, current_user)

    try:
        p = get_provider(provider)
    except KeyError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Unknown provider: {provider}")

    if not isinstance(p, ReceivingAccountProvider):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=f"{provider} does not support receiving accounts"
        )
    if not _is_configured(provider):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=f"{provider} credentials are not configured on this server"
        )

    try:
        accounts = await p.list_receiving_accounts(currency.upper() if currency else None)
    except ProviderAPIError as e:
        detail = str(e)
        if e.status_code in (401, 403):
            detail += " (check the API key, and that it may read the provider's receiving accounts)"
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=detail)
    except httpx.RequestError as e:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY, detail=f"Could not reach {provider}: {type(e).__name__}"
        )

    items = [ReceivingAccountResponse.model_validate(a) for a in accounts]
    return ReceivingAccountListResponse(items=items, total=len(items))


@router.get("/integrations/{provider}/events", response_model=IntegrationEventListResponse)
async def list_integration_events(
    provider: str,
    current_user: Annotated[AuthenticatedUser, Depends(require_permission("integration:read"))],
    db: Annotated[AsyncSession, Depends(get_db)],
    page: Annotated[int, Query(ge=1)] = 1,
    per_page: Annotated[int, Query(ge=1, le=100)] = 20,
) -> IntegrationEventListResponse:
    import app.integrations.providers  # noqa: F401

    try:
        get_provider(provider)
    except KeyError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Unknown provider: {provider}")

    query = select(IntegrationEvent).where(IntegrationEvent.provider == provider)

    count_result = await db.execute(select(func.count()).select_from(query.subquery()))
    total = count_result.scalar_one()

    query = (
        query.order_by(IntegrationEvent.created_at.desc())
        .offset((page - 1) * per_page)
        .limit(per_page)
    )
    result = await db.execute(query)
    items = list(result.scalars().all())

    return IntegrationEventListResponse(
        items=[IntegrationEventResponse.model_validate(e) for e in items],
        total=total,
    )
