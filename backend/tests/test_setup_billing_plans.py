"""scripts/setup_billing_plans.py: dry-run by default, idempotent, prices from app/core/plans.py."""

import asyncio
import importlib.util
import json
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx

from app.integrations.paypal.subscriptions import PayPalSubscriptionsAPI
from tests.fakes import make_paypal_client

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "setup_billing_plans.py"


def load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("setup_billing_plans", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeCatalog:
    def __init__(self) -> None:
        self.products: list[dict[str, Any]] = []
        self.plans: list[dict[str, Any]] = []
        self.writes: list[tuple[str, dict[str, Any]]] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET" and path == "/v1/catalogs/products":
            return httpx.Response(200, json={"products": self.products})
        if request.method == "GET" and path == "/v1/billing/plans":
            product_id = request.url.params.get("product_id")
            return httpx.Response(200, json={"plans": [p for p in self.plans if p["product_id"] == product_id]})
        body = json.loads(request.content)
        self.writes.append((path, body))
        if path == "/v1/catalogs/products":
            product = {"id": f"PROD-{len(self.products) + 1:04d}", "name": body["name"]}
            self.products.append(product)
            return httpx.Response(201, json=product)
        plan = {"id": f"P-PLAN{len(self.plans) + 1:08d}", "name": body["name"], "status": "ACTIVE",
                "product_id": body["product_id"]}
        self.plans.append(plan)
        return httpx.Response(201, json=plan)


def run(catalog: FakeCatalog, execute: bool, answer: str = "yes") -> dict[str, str]:
    script = load_script()
    api = PayPalSubscriptionsAPI(make_paypal_client(catalog.handle))
    return asyncio.run(script.run(api, execute, confirm=lambda prompt: answer))


def test_dry_run_writes_nothing() -> None:
    catalog = FakeCatalog()

    assert run(catalog, execute=False) == {}
    assert catalog.writes == []


def test_execute_creates_the_product_and_four_plans_with_our_prices() -> None:
    catalog = FakeCatalog()

    plan_ids = run(catalog, execute=True)

    assert set(plan_ids) == {
        "PAYPAL_PLAN_PRO_MONTHLY", "PAYPAL_PLAN_PRO_YEARLY", "PAYPAL_PLAN_AGENCY_MONTHLY", "PAYPAL_PLAN_AGENCY_YEARLY"
    }
    bodies = {body["name"]: body for path, body in catalog.writes if path == "/v1/billing/plans"}
    prices = {
        name: (body["billing_cycles"][0]["pricing_scheme"]["fixed_price"]["value"],
               body["billing_cycles"][0]["frequency"]["interval_unit"])
        for name, body in bodies.items()
    }
    assert prices == {
        "Owlvoice Pro (monthly)": ("29.00", "MONTH"),
        "Owlvoice Pro (yearly)": ("279.00", "YEAR"),
        "Owlvoice Agency (monthly)": ("79.00", "MONTH"),
        "Owlvoice Agency (yearly)": ("759.00", "YEAR"),
    }
    assert all(body["billing_cycles"][0]["total_cycles"] == 0 for body in bodies.values())
    assert all(body["product_id"] == "PROD-0001" for body in bodies.values())


def test_second_run_reuses_everything() -> None:
    catalog = FakeCatalog()
    first = run(catalog, execute=True)
    writes = len(catalog.writes)

    assert run(catalog, execute=True) == first
    assert len(catalog.writes) == writes


def test_anything_but_yes_cancels() -> None:
    catalog = FakeCatalog()

    assert run(catalog, execute=True, answer="y") == {}
    assert catalog.writes == []
