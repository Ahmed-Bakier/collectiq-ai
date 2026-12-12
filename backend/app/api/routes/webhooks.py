"""PayPal webhook receivers.

- `POST /api/webhooks/paypal/{webhook_key}`: one URL per workspace that connected its own
  PayPal app. The key finds the workspace; the signature is verified with that workspace's
  PayPal app and webhook ID.
- `POST /api/webhooks/paypal`: the default workspace, on the PayPal app configured on the
  server (`PAYPAL_WEBHOOK_ID`). It also receives Owlvoice's own billing events
  (PayPal Subscriptions), applied to the workspace each subscription belongs to.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.workspace import get_default_workspace_session, get_webhook_connection, get_webhook_session
from app.core.config import get_settings
from app.core.exceptions import WebhooksNotConfiguredError
from app.db.models import PayPalConnectionRecord
from app.integrations.paypal.client import PayPalClient
from app.integrations.paypal.dependencies import get_paypal_client, get_paypal_client_factory
from app.integrations.paypal.subscriptions import PayPalSubscriptionsAPI
from app.services.paypal_connections import PayPalClientFactory
from app.services.webhooks import PayPalWebhookService, WebhookRejectedError

router = APIRouter(prefix="/webhooks", tags=["webhooks"])


def _error(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": message, "paypal_debug_id": None}},
    )


async def _handle(
    session: AsyncSession,
    client: PayPalClient,
    webhook_id: str,
    request: Request,
    subscriptions: PayPalSubscriptionsAPI | None = None,
) -> JSONResponse:
    """Verify and process one event. Only PayPal-signed events are processed, each once."""
    service = PayPalWebhookService(session, client, webhook_id, subscriptions)
    try:
        result = await service.handle(request.headers, await request.body())
    except WebhookRejectedError as exc:
        return _error(400, "webhook_rejected", str(exc))
    return JSONResponse({"status": result.status, "event_type": result.event_type, "invoice_id": result.invoice_id})


@router.post("/paypal")
async def paypal_webhook(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_default_workspace_session)],
    client: Annotated[PayPalClient, Depends(get_paypal_client)],
) -> JSONResponse:
    """Receive a PayPal webhook event for the default workspace (the server's PayPal app)."""
    webhook_id = (get_settings().paypal_webhook_id or "").strip()
    if not webhook_id:
        raise WebhooksNotConfiguredError("Set PAYPAL_WEBHOOK_ID to receive PayPal webhooks.")
    return await _handle(session, client, webhook_id, request, PayPalSubscriptionsAPI(client))


@router.post("/paypal/{webhook_key}")
async def workspace_paypal_webhook(
    request: Request,
    connection: Annotated[PayPalConnectionRecord, Depends(get_webhook_connection)],
    session: Annotated[AsyncSession, Depends(get_webhook_session)],
    client_factory: Annotated[PayPalClientFactory, Depends(get_paypal_client_factory)],
) -> JSONResponse:
    """Receive a PayPal webhook event for the workspace this URL belongs to."""
    if not connection.webhook_id:
        raise WebhooksNotConfiguredError("Payment notifications are not set up for this workspace yet.")
    # The workspace's own PayPal app verifies the signature, never the server's app.
    client = client_factory(connection.workspace_id, connection)
    return await _handle(session, client, connection.webhook_id, request)
