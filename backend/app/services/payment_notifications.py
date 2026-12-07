"""Payment notifications for a workspace's own PayPal app.

When a workspace connects its PayPal app, Owlvoice registers a webhook on that app
pointing at the workspace's own URL (/api/webhooks/paypal/{webhook_key}), so PayPal
reports paid and cancelled invoices right away. The URL contains the secret key, so it
is never logged, audited or returned to the browser.
"""

import logging
import uuid
from typing import Literal

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.db.models import PayPalConnectionRecord
from app.integrations.paypal.client import PayPalClient
from app.integrations.paypal.exceptions import (
    PayPalAPIError,
    PayPalAuthError,
    PayPalConfigurationError,
    PayPalConnectionError,
    PayPalError,
)
from app.integrations.paypal.webhooks import create_webhook, delete_webhook, find_webhook_id
from app.schemas.audit import AuditActor, AuditEventType
from app.services.audit import record_event

logger = logging.getLogger(__name__)

# active: PayPal reports payments. failed: the last registration failed (retry possible).
# unavailable: this server has no public https address. not_set_up: not registered yet.
PaymentNotificationStatus = Literal["active", "failed", "unavailable", "not_set_up"]

MAX_ERROR_LENGTH = 300


def public_webhook_url(webhook_key: str) -> str | None:
    """The workspace's webhook URL, or None when this server cannot be reached by PayPal."""
    base = get_settings().public_base_url.strip().rstrip("/")
    if not base.startswith("https://"):
        return None
    return f"{base}/api/webhooks/paypal/{webhook_key}"


def notification_status(connection: PayPalConnectionRecord) -> PaymentNotificationStatus:
    if connection.webhook_id:
        return "active"
    if public_webhook_url(connection.webhook_key) is None:
        return "unavailable"
    if connection.webhook_error:
        return "failed"
    return "not_set_up"


def _reason(exc: PayPalError) -> str:
    """A short, safe explanation of why PayPal did not register the webhook."""
    if isinstance(exc, (PayPalAuthError, PayPalConfigurationError)):
        reason = "PayPal rejected this app's credentials."
    elif isinstance(exc, PayPalConnectionError):
        reason = "Could not reach PayPal."
    elif isinstance(exc, PayPalAPIError):
        reason = f"PayPal answered: {exc}" if str(exc) else f"PayPal returned HTTP {exc.status_code}."
    else:
        reason = "PayPal returned an unexpected error."
    return reason[:MAX_ERROR_LENGTH]


class PaymentNotificationService:
    """Registers and removes the PayPal webhook of the current workspace's connection."""

    def __init__(self, session: AsyncSession, client: PayPalClient) -> None:
        self._session = session
        self._client = client

    async def register(self, connection: PayPalConnectionRecord) -> PaymentNotificationStatus:
        """Make sure PayPal sends this app's invoice events to the workspace's URL.

        Reuses a webhook PayPal already has for the URL, so registering twice creates
        nothing new. A failure is saved and audited, never raised: the connection stays.
        """
        url = public_webhook_url(connection.webhook_key)
        if url is None:
            return "unavailable"

        try:
            webhook_id = await find_webhook_id(self._client, url)
            if webhook_id is None:
                webhook_id = await create_webhook(self._client, url, f"owlvoice-webhook-{uuid.uuid4()}")
        except PayPalError as exc:
            # PayPal's message could quote the URL; the key must never be stored or shown.
            reason = _reason(exc).replace(connection.webhook_key, "…")
            connection.webhook_id = None
            connection.webhook_error = reason
            record_event(
                self._session,
                event_type=AuditEventType.PAYMENT_NOTIFICATIONS_FAILED,
                actor=AuditActor.SYSTEM,
                message=f"Payment notifications could not be set up in PayPal. {reason}",
                details={"reason": reason},
            )
            logger.warning("Webhook registration failed for workspace %s: %s", connection.workspace_id, reason)
        else:
            connection.webhook_id = webhook_id
            connection.webhook_error = None
            record_event(
                self._session,
                event_type=AuditEventType.PAYMENT_NOTIFICATIONS_ENABLED,
                actor=AuditActor.SYSTEM,
                message="Payment notifications are on: PayPal reports paid and cancelled invoices right away.",
                details={"webhook_id": webhook_id},
            )
        await self._session.commit()
        return notification_status(connection)

    async def remove(self, webhook_id: str) -> None:
        """Best effort: delete the webhook in PayPal. A failure is logged, never raised."""
        try:
            await delete_webhook(self._client, webhook_id)
        except PayPalAPIError as exc:
            if exc.status_code != 404:  # Already gone is fine.
                logger.warning("Could not delete PayPal webhook %s: HTTP %s", webhook_id, exc.status_code)
        except PayPalError as exc:
            logger.warning("Could not delete PayPal webhook %s: %s", webhook_id, type(exc).__name__)
