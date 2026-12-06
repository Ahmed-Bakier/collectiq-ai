"""FastAPI dependencies for the PayPal integration."""

from collections.abc import Callable
from functools import lru_cache
from typing import TYPE_CHECKING

from app.core.config import Settings, get_settings
from app.integrations.paypal.auth import PayPalTokenProvider
from app.integrations.paypal.client import PayPalClient

if TYPE_CHECKING:
    from app.services.paypal_connections import PayPalClientFactory


@lru_cache
def get_token_provider() -> PayPalTokenProvider:
    """Return a process-wide token provider so the access token is cached and reused."""
    return PayPalTokenProvider(get_settings())


@lru_cache
def get_paypal_client() -> PayPalClient:
    """Return a process-wide PayPal client sharing the cached token provider."""
    return PayPalClient(get_token_provider())


def get_token_provider_factory() -> Callable[[Settings], PayPalTokenProvider]:
    """FastAPI dependency: builds token providers to check new credentials (faked in tests)."""
    return PayPalTokenProvider


def get_paypal_client_factory() -> "PayPalClientFactory":
    """FastAPI dependency: builds the PayPal client for a workspace's saved connection."""
    from app.services.paypal_connections import build_workspace_paypal_client

    return build_workspace_paypal_client
