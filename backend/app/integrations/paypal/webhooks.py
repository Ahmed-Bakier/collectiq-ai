"""PayPal webhooks: signature verification (PayPal's postback method) and webhook registration."""

import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import quote

from app.integrations.paypal.client import PayPalClient
from app.integrations.paypal.exceptions import PayPalAPIError

VERIFY_PATH = "/v1/notifications/verify-webhook-signature"
WEBHOOKS_PATH = "/v1/notifications/webhooks"
# The invoice events Owlvoice acts on (see app/services/webhooks.py).
INVOICE_EVENT_TYPES = ("INVOICING.INVOICE.PAID", "INVOICING.INVOICE.CANCELLED")
WEBHOOK_ID_PATTERN = re.compile(r"[A-Za-z0-9-]{1,64}")


async def find_webhook_id(client: PayPalClient, url: str) -> str | None:
    """The ID of the app's webhook for this URL, if PayPal already has one."""
    payload = await client.get(WEBHOOKS_PATH)
    webhooks = payload.get("webhooks")
    for webhook in webhooks if isinstance(webhooks, list) else []:
        if isinstance(webhook, dict) and webhook.get("url") == url:
            webhook_id = webhook.get("id")
            if isinstance(webhook_id, str) and WEBHOOK_ID_PATTERN.fullmatch(webhook_id):
                return webhook_id
    return None


async def create_webhook(client: PayPalClient, url: str, request_id: str) -> str:
    """Register a webhook for the invoice events on the app and return its ID."""
    payload = await client.post(
        WEBHOOKS_PATH,
        {"url": url, "event_types": [{"name": name} for name in INVOICE_EVENT_TYPES]},
        request_id,
    )
    webhook_id = payload.get("id")
    if not isinstance(webhook_id, str) or not WEBHOOK_ID_PATTERN.fullmatch(webhook_id):
        raise PayPalAPIError(502, "PayPal did not return a webhook ID.")
    return webhook_id


async def delete_webhook(client: PayPalClient, webhook_id: str) -> None:
    """Remove a webhook from the app (PayPal stops sending its events)."""
    await client.delete(f"{WEBHOOKS_PATH}/{quote(webhook_id, safe='')}")

# Request field -> PayPal webhook header.
SIGNATURE_HEADERS: dict[str, str] = {
    "auth_algo": "paypal-auth-algo",
    "cert_url": "paypal-cert-url",
    "transmission_id": "paypal-transmission-id",
    "transmission_sig": "paypal-transmission-sig",
    "transmission_time": "paypal-transmission-time",
}


async def verify_webhook_signature(
    client: PayPalClient,
    headers: Mapping[str, str],
    event: dict[str, Any],
    webhook_id: str,
) -> bool:
    """Ask PayPal whether this event was really signed by PayPal for our webhook."""
    body: dict[str, Any] = {field: headers.get(header) for field, header in SIGNATURE_HEADERS.items()}
    if not all(body.values()):
        return False
    body["webhook_id"] = webhook_id
    body["webhook_event"] = event
    payload = await client.post(VERIFY_PATH, body, f"verify-{body['transmission_id']}"[:100])
    return isinstance(payload, dict) and payload.get("verification_status") == "SUCCESS"
