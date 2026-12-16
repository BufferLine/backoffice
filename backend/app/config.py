import logging
from typing import Self

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_WEAK_JWT_SECRETS = frozenset({
    "change-me-in-production",
    "dev_jwt_secret_change_in_production_32chars",
    "generate-a-random-64-char-string-here",  # .env.production.example's placeholder
})


# BufferLine's feedback inbox (BufferLine/feedback-inbox, a Cloudflare Worker). A permanent
# address: installations that never set FEEDBACK_UPSTREAM_URL send here.
DEFAULT_FEEDBACK_UPSTREAM_URL: str | None = "https://feedback.bufferline.org/v1/feedback"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Database
    DATABASE_URL: str = "postgresql+asyncpg://backoffice:backoffice@localhost:5432/backoffice"

    # S3 / MinIO
    S3_ENDPOINT: str = "http://localhost:9000"
    S3_ACCESS_KEY: str = "minioadmin"
    S3_SECRET_KEY: str = "minioadmin"
    S3_BUCKET: str = "backoffice"
    S3_REGION: str = "auto"

    # JWT
    JWT_SECRET: str = "change-me-in-production"
    JWT_ACCESS_TOKEN_EXPIRE_MINUTES: int = 60
    JWT_REFRESH_TOKEN_EXPIRE_DAYS: int = 7

    # Superadmin bootstrap (legacy, optional - system now uses onboarding flow)
    SUPERADMIN_EMAIL: str | None = None
    SUPERADMIN_PASSWORD: str | None = None

    # Environment
    ENVIRONMENT: str = "development"

    # Server
    API_HOST: str = "0.0.0.0"
    API_PORT: int = 8000
    API_BASE_URL: str = "http://localhost:8000"
    # Where people open the web app, for links the server hands out (setup, acct login). Default:
    # API_BASE_URL (one origin behind nginx or a tunnel). Local development: http://localhost:3000.
    WEB_BASE_URL: str | None = None
    CORS_ORIGINS: str = "http://localhost:3000"

    # File uploads
    FILE_MAX_SIZE_BYTES: int = 10485760  # 10 MB

    # Integration framework
    ENABLE_SYNC_SCHEDULER: bool = False
    # The provider credentials below are one set per server. They belong to the company
    # with this code; unset, to the first company created. They never move to another
    # company: if theirs is deactivated, integrations stop (a bank feed must never land in
    # another company's books).
    INTEGRATIONS_COMPANY: str | None = None
    AIRWALLEX_CLIENT_ID: str | None = None
    AIRWALLEX_API_KEY: str | None = None
    AIRWALLEX_BASE_URL: str = "https://api.airwallex.com"
    AIRWALLEX_WEBHOOK_SECRET: str | None = None
    ASPIRE_CLIENT_ID: str | None = None
    ASPIRE_API_KEY: str | None = None
    ASPIRE_BASE_URL: str = "https://api.aspireapp.com/public/v1"
    ASPIRE_SYNC_LOOKBACK_DAYS: int = 365
    # Aspire allows API calls only from the IP addresses it has on file. A server elsewhere can send
    # just the Aspire calls through an allowed machine: an HTTP proxy URL, e.g. http://100.x.y.z:8118.
    ASPIRE_PROXY_URL: str | None = None
    # Coinbase App API (read-only CDP Secret API key, ECDSA/ES256).
    COINBASE_API_KEY_NAME: str | None = None  # organizations/{org_id}/apiKeys/{key_id}
    COINBASE_API_PRIVATE_KEY: str | None = None  # EC PEM; "\n" escapes allowed on one line
    STRIPE_SECRET_KEY: str | None = None
    STRIPE_WEBHOOK_SECRET: str | None = None
    WISE_API_TOKEN: str | None = None
    ETHERSCAN_API_KEY: str | None = None
    # On-chain verification of stablecoin receipts (JSON-RPC; public endpoints by default).
    ONCHAIN_RPC_ETHEREUM: str = "https://ethereum-rpc.publicnode.com"
    ONCHAIN_RPC_BASE: str = "https://mainnet.base.org"
    ONCHAIN_MIN_CONFIRMATIONS_ETHEREUM: int = 12
    ONCHAIN_MIN_CONFIRMATIONS_BASE: int = 30

    # Operator feedback (`acct feedback send`) goes to BufferLine's feedback inbox by
    # default, only when an operator sends it and confirms it. Set FEEDBACK_UPSTREAM_URL
    # to "" to turn it off, or to another inbox. See docs/feedback.md.
    FEEDBACK_UPSTREAM_URL: str | None = DEFAULT_FEEDBACK_UPSTREAM_URL
    # Random-looking, stable id for this installation (not a secret). Derived from
    # JWT_SECRET when unset; the inbox uses it for per-installation rate limits.
    FEEDBACK_INSTALL_ID: str | None = None

    @model_validator(mode="after")
    def _normalize_settings(self) -> Self:
        self.CORS_ORIGINS = ",".join(
            origin
            for raw_origin in self.CORS_ORIGINS.split(",")
            if (origin := raw_origin.strip())
        )

        if self.ENVIRONMENT == "production":
            if self.JWT_SECRET in _WEAK_JWT_SECRETS or len(self.JWT_SECRET) < 32:
                raise ValueError(
                    "JWT_SECRET must be a random string of at least 32 characters in production"
                )
        elif self.JWT_SECRET in _WEAK_JWT_SECRETS:
            logging.getLogger(__name__).warning(
                "JWT_SECRET is using a default value — do not use in production"
            )

        if self.FEEDBACK_INSTALL_ID is not None:
            import uuid as _uuid

            try:
                self.FEEDBACK_INSTALL_ID = str(_uuid.UUID(self.FEEDBACK_INSTALL_ID))
            except ValueError:
                raise ValueError("FEEDBACK_INSTALL_ID must be a UUID") from None
        if self.FEEDBACK_UPSTREAM_URL:
            url = self.FEEDBACK_UPSTREAM_URL.strip()
            local = url.startswith(("http://localhost", "http://127.0.0.1"))
            if not (url.startswith("https://") or local):
                raise ValueError("FEEDBACK_UPSTREAM_URL must use https:// (feedback can contain financial details)")
            self.FEEDBACK_UPSTREAM_URL = url
        return self

    @property
    def feedback_configured(self) -> bool:
        return bool(self.FEEDBACK_UPSTREAM_URL)

    @property
    def web_base_url(self) -> str:
        return (self.WEB_BASE_URL or self.API_BASE_URL).rstrip("/")

    @property
    def cors_origins_list(self) -> list[str]:
        return self.CORS_ORIGINS.split(",") if self.CORS_ORIGINS else []


settings = Settings()
