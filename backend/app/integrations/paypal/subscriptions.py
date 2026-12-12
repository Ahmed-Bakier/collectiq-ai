"""PayPal Subscriptions (v1 billing) and Catalog Products: what Owlvoice's own billing uses.

Only the PayPal app configured on the server bills workspaces; a workspace's connected
PayPal app is never used for billing.
"""

import re
import uuid
from datetime import datetime, timezone
from typing import Any

from pydantic import Field

from app.integrations.paypal.client import PayPalClient
from app.integrations.paypal.exceptions import PayPalAPIError
from app.integrations.paypal.schemas import PayPalModel

SUBSCRIPTIONS_PATH = "/v1/billing/subscriptions"
PLANS_PATH = "/v1/billing/plans"
PRODUCTS_PATH = "/v1/catalogs/products"
# PayPal subscription IDs look like I-BW452GLLEP1G; plan IDs like P-5ML4271244454362WXNWU5NQ.
SUBSCRIPTION_ID_PATTERN = re.compile(r"I-[A-Z0-9]{6,40}")
PLAN_ID_PATTERN = re.compile(r"P-[A-Z0-9]{6,40}")


class PayPalSubscriptionAmount(PayPalModel):
    currency_code: str | None = None
    value: str | None = None


class PayPalLastPayment(PayPalModel):
    amount: PayPalSubscriptionAmount | None = None
    time: datetime | None = None


class PayPalSubscriptionBillingInfo(PayPalModel):
    next_billing_time: datetime | None = None
    failed_payments_count: int = 0
    last_payment: PayPalLastPayment | None = None


class PayPalLink(PayPalModel):
    href: str
    rel: str


class PayPalSubscription(PayPalModel):
    id: str
    status: str  # APPROVAL_PENDING, APPROVED, ACTIVE, SUSPENDED, CANCELLED, EXPIRED
    plan_id: str | None = None
    custom_id: str | None = None
    billing_info: PayPalSubscriptionBillingInfo | None = None
    links: list[PayPalLink] = Field(default_factory=list)

    @property
    def approval_url(self) -> str | None:
        return approval_link(self.links)


def approval_link(links: list[PayPalLink]) -> str | None:
    """The page where the buyer approves a subscription (or a plan change) on PayPal."""
    return next((link.href for link in links if link.rel == "approve"), None)


def _checked_subscription_id(subscription_id: str) -> str:
    if not SUBSCRIPTION_ID_PATTERN.fullmatch(subscription_id):
        raise ValueError("Not a PayPal subscription ID.")
    return subscription_id


def _context(return_url: str, cancel_url: str) -> dict[str, Any]:
    return {
        "brand_name": "Owlvoice",
        "shipping_preference": "NO_SHIPPING",
        "user_action": "SUBSCRIBE_NOW",
        "return_url": return_url,
        "cancel_url": cancel_url,
    }


class PayPalSubscriptionsAPI:
    def __init__(self, client: PayPalClient) -> None:
        self._client = client

    async def create_subscription(
        self,
        plan_id: str,
        custom_id: str,
        return_url: str,
        cancel_url: str,
        start_time: datetime | None = None,
    ) -> PayPalSubscription:
        """Start a subscription; the buyer approves it on PayPal at `approval_url`.

        With `start_time` (in the future), PayPal takes the first payment on that date instead of now.
        """
        body: dict[str, Any] = {
            "plan_id": plan_id,
            "custom_id": custom_id,
            "application_context": _context(return_url, cancel_url),
        }
        if start_time is not None:
            body["start_time"] = start_time.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        payload = await self._client.post(SUBSCRIPTIONS_PATH, body, request_id=str(uuid.uuid4()))
        subscription = PayPalSubscription.model_validate(payload)
        if subscription.approval_url is None:
            raise PayPalAPIError(502, "PayPal did not return an approval link.")
        return subscription

    async def get_subscription(self, subscription_id: str) -> PayPalSubscription:
        payload = await self._client.get(f"{SUBSCRIPTIONS_PATH}/{_checked_subscription_id(subscription_id)}")
        return PayPalSubscription.model_validate(payload)

    async def revise_subscription(self, subscription_id: str, plan_id: str, return_url: str, cancel_url: str) -> str:
        """Move the subscription to another plan; returns the link where the buyer approves it."""
        payload = await self._client.post(
            f"{SUBSCRIPTIONS_PATH}/{_checked_subscription_id(subscription_id)}/revise",
            {"plan_id": plan_id, "application_context": _context(return_url, cancel_url)},
            request_id=str(uuid.uuid4()),
        )
        links = [PayPalLink.model_validate(link) for link in payload.get("links") or [] if isinstance(link, dict)]
        url = approval_link(links)
        if url is None:
            raise PayPalAPIError(502, "PayPal did not return an approval link.")
        return url

    async def cancel_subscription(self, subscription_id: str, reason: str) -> None:
        await self._client.post(
            f"{SUBSCRIPTIONS_PATH}/{_checked_subscription_id(subscription_id)}/cancel",
            {"reason": reason[:128]},
            request_id=str(uuid.uuid4()),
        )

    # ---------- Catalog (used by scripts/setup_billing_plans.py) ----------

    async def list_products(self) -> list[dict[str, Any]]:
        payload = await self._client.get(PRODUCTS_PATH, params={"page_size": 20})
        products = payload.get("products")
        return [product for product in products if isinstance(product, dict)] if isinstance(products, list) else []

    async def create_product(self, name: str, description: str) -> dict[str, Any]:
        return await self._client.post(
            PRODUCTS_PATH,
            {"name": name, "description": description, "type": "SERVICE", "category": "SOFTWARE"},
            request_id=str(uuid.uuid4()),
        )

    async def list_plans(self, product_id: str) -> list[dict[str, Any]]:
        payload = await self._client.get(PLANS_PATH, params={"product_id": product_id, "page_size": 20})
        plans = payload.get("plans")
        return [plan for plan in plans if isinstance(plan, dict)] if isinstance(plans, list) else []

    async def create_plan(self, body: dict[str, Any]) -> dict[str, Any]:
        return await self._client.post(PLANS_PATH, body, request_id=str(uuid.uuid4()))
