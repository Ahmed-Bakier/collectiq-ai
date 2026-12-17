"""Application configuration loaded from environment variables."""

from functools import lru_cache
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

# Placeholder prefix used in .env.example; values starting with it are treated as unset.
PLACEHOLDER_PREFIX = "your-"


class Settings(BaseSettings):
    """Typed application settings. Secrets are never exposed in plain text."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Application
    app_name: str = "Owlvoice"
    app_env: Literal["development", "test", "production"] = "development"
    frontend_origin: str = "http://localhost:5173"

    # Timezone that defines "today" for due-date calculations.
    # The Sandbox merchant account is US-based.
    business_timezone: str = "America/Los_Angeles"

    # Database (SQLite locally, PostgreSQL in production: postgresql://user:pass@host:5432/db)
    database_url: str = "sqlite:///./collectiq.db"
    # Apply Alembic migrations when the app starts (single-instance deployments).
    database_migrate_on_startup: bool = True

    # PayPal - only Sandbox is allowed during the hackathon.
    # Enabling live mode must be an explicit, reviewed change.
    paypal_environment: Literal["sandbox"] = "sandbox"
    paypal_base_url: str = "https://api-m.sandbox.paypal.com"
    paypal_client_id: str = ""
    paypal_client_secret: SecretStr = SecretStr("")

    # Email of the Sandbox business account that issues demo invoices.
    paypal_sandbox_invoicer_email: str | None = None

    # Webhook ID from the PayPal Developer Dashboard (needed to verify webhook signatures).
    # Used by the default workspace on the PayPal app above.
    paypal_webhook_id: str | None = None

    # Public https address of this app (e.g. https://app.example.com). Workspaces that connect
    # their own PayPal app get their webhook registered at {PUBLIC_BASE_URL}/api/webhooks/paypal/...
    # Empty or not https (local development) = payment notifications are not registered.
    public_base_url: str = ""

    # Owlvoice's own billing: PayPal Subscriptions plan IDs on the PayPal app above
    # (created by scripts/setup_billing_plans.py). Empty = subscribing is not available.
    paypal_plan_pro_monthly: str = ""
    paypal_plan_pro_yearly: str = ""
    paypal_plan_agency_monthly: str = ""
    paypal_plan_agency_yearly: str = ""

    # Bearer token required by the MCP server at /mcp/ (empty = MCP server disabled).
    mcp_api_token: SecretStr = SecretStr("")

    # Sign-in (Clerk). Without a secret key, sign-in is off: allowed only outside production,
    # where every request uses the default workspace.
    clerk_secret_key: SecretStr = SecretStr("")
    # Comma-separated origins allowed to use session tokens (the frontend). Empty = FRONTEND_ORIGIN.
    clerk_authorized_parties: str = ""
    # Optional PEM public key (Clerk Dashboard > API keys > JWKS public key) for verifying
    # tokens without a network call. Empty = fetch Clerk's JWKS (cached).
    clerk_jwt_key: str = ""
    # The Clerk organization that takes over the default workspace (existing data + env PayPal app).
    clerk_default_workspace_org_id: str = ""

    # Encrypts credentials that workspaces save (their PayPal app secret). Comma-separated
    # Fernet keys: the first encrypts, all of them decrypt (add a new key first to rotate).
    credentials_encryption_keys: SecretStr = SecretStr("")

    # AI provider (any OpenAI-compatible Chat Completions API).
    llm_base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai/"
    llm_model: str = "gemini-3.6-flash"
    llm_api_key: SecretStr = SecretStr("")
    llm_reasoning_effort: str | None = None

    # Background autopilot schedule in minutes (0 = disabled; use "Run now" instead).
    autopilot_interval_minutes: int = 0
    # How often every workspace's invoices are compared with PayPal to find payments and
    # cancellations that sent no webhook (0 = off). Also runs when a stale workspace is opened.
    payment_check_interval_minutes: int = 15

    # Optional second model on the same provider, used once when the primary hits a rate limit or error.
    llm_fallback_model: str | None = None

    # Max AI requests (assistant, autopilot, AI rewrite) per client IP per hour; 0 = unlimited.
    ai_rate_limit_per_hour: int = 0

    # Public website: the only other origins allowed to call the waitlist endpoint.
    # Comma-separated, e.g. "https://getowlvoice.com,https://www.getowlvoice.com".
    landing_origin: str = ""
    # Waitlist signups per visitor IP per hour; 0 = unlimited.
    waitlist_rate_limit_per_hour: int = 10

    # Instant demo from the website. Signs demo access links (at least 32 characters);
    # empty = the demo is off. Generate with: python -c "import secrets; print(secrets.token_urlsafe(48))"
    demo_token_secret: SecretStr = SecretStr("")
    # How long a demo access link works, in hours.
    demo_link_hours: int = 2
    # Demo requests per visitor IP per hour; 0 = unlimited.
    demo_rate_limit_per_hour: int = 5
    # Clear what demo visitors created, once a day (the first demo visit after midnight in the
    # demo workspace's timezone), and keep a draft invoice ready to send.
    demo_daily_reset: bool = True

    # Built frontend (Vite dist) served by the backend in production; unset in development.
    frontend_dist_dir: str | None = None

    @property
    def paypal_credentials_configured(self) -> bool:
        """Return True when real (non-placeholder) PayPal credentials are present."""
        client_id = self.paypal_client_id.strip()
        client_secret = self.paypal_client_secret.get_secret_value().strip()
        return (
            bool(client_id)
            and bool(client_secret)
            and not client_id.startswith(PLACEHOLDER_PREFIX)
            and not client_secret.startswith(PLACEHOLDER_PREFIX)
        )

    @property
    def llm_configured(self) -> bool:
        """Return True when a real (non-placeholder) LLM API key is present."""
        key = self.llm_api_key.get_secret_value().strip()
        return bool(key) and not key.startswith(PLACEHOLDER_PREFIX)


@lru_cache
def get_settings() -> Settings:
    """Return a cached settings instance."""
    return Settings()
