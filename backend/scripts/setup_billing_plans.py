"""Create Owlvoice's PayPal Subscriptions plans (Sandbox) on the server's PayPal app.

Creates one Catalog product ("Owlvoice") and four plans: Pro and Agency, monthly and
yearly, with the prices in app/core/plans.py. Then prints the plan IDs to put in
backend/.env and on Render (they are not secret).

Safety rules:
- Sandbox only: refuses to run against any non-sandbox PayPal URL.
- Dry-run by default: reads PayPal to show what exists and what would be created; writes nothing.
- Writes only with --execute AND an interactive "yes" confirmation.
- Idempotent: an existing product or plan with the same name is reused, never duplicated.

Usage (from backend/):
    python scripts/setup_billing_plans.py            # dry-run
    python scripts/setup_billing_plans.py --execute  # create what is missing (asks to confirm)
"""

import argparse
import asyncio
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import Settings, get_settings  # noqa: E402
from app.core.plans import PAID_PLANS, BillingInterval  # noqa: E402
from app.integrations.paypal.auth import PayPalTokenProvider  # noqa: E402
from app.integrations.paypal.client import PayPalClient  # noqa: E402
from app.integrations.paypal.exceptions import PayPalError  # noqa: E402
from app.integrations.paypal.subscriptions import PayPalSubscriptionsAPI  # noqa: E402

PRODUCT_NAME = "Owlvoice"
PRODUCT_DESCRIPTION = "Owlvoice: AI collections for freelancers and small agencies."
CURRENCY = "USD"
# Failed renewals PayPal retries before it suspends the subscription.
PAYMENT_FAILURE_THRESHOLD = 3


@dataclass(frozen=True)
class PlanDefinition:
    env_var: str
    name: str
    interval: BillingInterval
    price_usd: int

    def body(self, product_id: str) -> dict[str, Any]:
        unit = "MONTH" if self.interval is BillingInterval.MONTHLY else "YEAR"
        return {
            "product_id": product_id,
            "name": self.name,
            "description": f"{self.name}, billed {self.interval.value}",
            "status": "ACTIVE",
            "billing_cycles": [
                {
                    "frequency": {"interval_unit": unit, "interval_count": 1},
                    "tenure_type": "REGULAR",
                    "sequence": 1,
                    "total_cycles": 0,  # Renews until cancelled.
                    "pricing_scheme": {"fixed_price": {"value": f"{self.price_usd}.00", "currency_code": CURRENCY}},
                }
            ],
            "payment_preferences": {
                "auto_bill_outstanding": True,
                "setup_fee_failure_action": "CONTINUE",
                "payment_failure_threshold": PAYMENT_FAILURE_THRESHOLD,
            },
        }


def plan_definitions() -> list[PlanDefinition]:
    definitions: list[PlanDefinition] = []
    for plan in PAID_PLANS:
        for interval in BillingInterval:
            price = plan.price_monthly_usd if interval is BillingInterval.MONTHLY else plan.price_yearly_usd
            assert price is not None
            definitions.append(
                PlanDefinition(
                    env_var=f"PAYPAL_PLAN_{plan.id.value.upper()}_{interval.value.upper()}",
                    name=f"Owlvoice {plan.name} ({interval.value})",
                    interval=interval,
                    price_usd=price,
                )
            )
    return definitions


def _find(items: list[dict[str, Any]], name: str) -> str | None:
    for item in items:
        if item.get("name") == name and item.get("status", "ACTIVE") == "ACTIVE" and isinstance(item.get("id"), str):
            return str(item["id"])
    return None


async def run(api: PayPalSubscriptionsAPI, execute: bool, confirm: Callable[[str], str] = input) -> dict[str, str]:
    """Create what is missing (with execute) and return the env var -> plan ID for every plan found or made."""
    product_id = _find(await api.list_products(), PRODUCT_NAME)
    existing = await api.list_plans(product_id) if product_id else []
    definitions = plan_definitions()
    missing = [definition for definition in definitions if _find(existing, definition.name) is None]

    product_state = f"exists ({product_id})" if product_id else "will be created"
    print(f"Product '{PRODUCT_NAME}': {product_state}")
    for definition in definitions:
        state = "will be created" if definition in missing else "exists"
        print(f"  {definition.name}: ${definition.price_usd}/{definition.interval.value} - {state}")

    if (missing or not product_id) and not execute:
        print("\nDry-run: nothing was created. Run again with --execute to create what is missing.")
    elif missing or not product_id:
        if confirm("\nThis will CREATE the items above in PayPal Sandbox. Type 'yes' to continue: ").strip() != "yes":
            print("Cancelled: nothing was created.")
            return {}
        if not product_id:
            product_id = str((await api.create_product(PRODUCT_NAME, PRODUCT_DESCRIPTION))["id"])
            print(f"Created product {product_id}.")
        for definition in missing:
            created = await api.create_plan(definition.body(product_id))
            existing.append({"id": created.get("id"), "name": definition.name, "status": "ACTIVE"})
            print(f"Created {definition.name}: {created.get('id')}")

    plan_ids = {
        definition.env_var: plan_id
        for definition in definitions
        if (plan_id := _find(existing, definition.name)) is not None
    }
    if plan_ids:
        print("\nAdd these lines to backend/.env and to the Render environment:")
        for env_var, plan_id in plan_ids.items():
            print(f"{env_var}={plan_id}")
    return plan_ids


def main() -> int:
    parser = argparse.ArgumentParser(description="Create Owlvoice's PayPal Subscriptions plans in PayPal Sandbox.")
    parser.add_argument("--execute", action="store_true", help="Create what is missing (asks to confirm).")
    args = parser.parse_args()

    settings: Settings = get_settings()
    if "sandbox" not in settings.paypal_base_url:
        print("Refusing to run: PAYPAL_BASE_URL is not a PayPal Sandbox URL.")
        return 1
    if not settings.paypal_client_id.strip():
        print("Set PAYPAL_CLIENT_ID and PAYPAL_CLIENT_SECRET (the server's PayPal app) in backend/.env first.")
        return 1

    api = PayPalSubscriptionsAPI(PayPalClient(PayPalTokenProvider(settings)))
    try:
        asyncio.run(run(api, args.execute))
    except PayPalError as exc:
        print(f"PayPal error: {type(exc).__name__}: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
