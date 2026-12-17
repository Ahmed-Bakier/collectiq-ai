"""Demo visitors in the backend: demo token sign-in, the demo workspace, limits, activity (issue #74)."""

import asyncio
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api import rate_limit
from app.api import workspace as workspace_module
from app.core.config import get_settings
from app.core.demo_tokens import issue_demo_token
from app.db.models import DemoRequestRecord
from app.main import app
from app.services.demo import feature_for_path, is_blocked_for_demo
from tests.test_auth import DEFAULT_ORG, bearer, sign_in_on, token  # noqa: F401 - fixture

SECRET = "test-demo-secret-0123456789-abcdefghijklmnop"
FORM = {
    "name": "Maya Chen",
    "email": "maya@studio.co",
    "business_type": "freelancer",
    "monthly_invoices": "1-10",
    "paypal_invoicing": "no",
}
NOT_IN_DEMO = "Not available in the demo. Join the waitlist to use this with your own PayPal account."


@pytest.fixture(autouse=True)
def demo_on(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    # Environment variables, so they survive sign_in_on rebuilding the settings.
    monkeypatch.setenv("DEMO_TOKEN_SECRET", SECRET)
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://app.example.com")
    get_settings.cache_clear()
    rate_limit.reset()
    yield
    rate_limit.reset()
    get_settings.cache_clear()


def demo_headers(client: TestClient, email: str = "maya@studio.co") -> dict[str, str]:
    response = client.post("/api/demo-requests", json={**FORM, "email": email})
    assert response.status_code == 201
    return bearer(response.json()["access_url"].partition("#demo=")[2])


def demo_request(db_sessionmaker: async_sessionmaker[AsyncSession]) -> DemoRequestRecord:
    async def load() -> DemoRequestRecord:
        async with db_sessionmaker() as session:
            return (await session.execute(select(DemoRequestRecord))).scalar_one()

    return asyncio.run(load())


# ---------- Signing in with a demo token ----------


def test_demo_visitor_enters_the_shared_demo_workspace(sign_in_on: TestClient) -> None:  # noqa: F811
    headers = demo_headers(sign_in_on)

    billing = sign_in_on.get("/api/billing", headers=headers)
    settings = sign_in_on.get("/api/workspace/settings", headers=headers)

    assert billing.status_code == 200
    assert billing.json()["plan"] == "internal"  # The Sandbox demo workspace, no limits.
    assert settings.status_code == 200
    assert settings.json()["can_manage"] is False  # A member, never an admin.


def test_demo_works_without_clerk_too() -> None:
    client = TestClient(app)

    assert client.get("/api/audit", headers=demo_headers(client)).status_code == 200


def test_demo_and_clerk_users_share_the_demo_workspace_only(sign_in_on: TestClient) -> None:  # noqa: F811
    demo = demo_headers(sign_in_on)
    owner = bearer(token(org=DEFAULT_ORG))
    other = bearer(token(org="org_b", user="user_2"))
    sign_in_on.put("/api/autopilot/settings", headers=owner, json={"auto_approve_max_amount": "150.00"})

    assert sign_in_on.get("/api/autopilot/settings", headers=demo).json()["auto_approve_max_amount"] == "150.00"
    assert sign_in_on.get("/api/autopilot/settings", headers=other).json()["auto_approve_max_amount"] != "150.00"


def test_expired_link_is_rejected(sign_in_on: TestClient, db_sessionmaker: async_sessionmaker[AsyncSession]) -> None:  # noqa: F811
    demo_headers(sign_in_on)
    record_id = demo_request(db_sessionmaker).id
    old_token, _ = issue_demo_token(
        SECRET, record_id, datetime.now(timezone.utc) - timedelta(hours=3), timedelta(hours=2)
    )

    response = sign_in_on.get("/api/billing", headers=bearer(old_token))

    assert response.status_code == 401
    assert response.json()["error"] == {
        "code": "demo_expired",
        "message": "Your demo link has expired. Request a new one on the Owlvoice website.",
        "paypal_debug_id": None,
    }


@pytest.mark.parametrize("bad", ["ovdemo.", "ovdemo.e30.sig", "ovdemo.eyJyaWQiOjF9.AAAA"])
def test_forged_demo_tokens_are_rejected(bad: str, sign_in_on: TestClient) -> None:  # noqa: F811
    response = sign_in_on.get("/api/billing", headers=bearer(bad))

    assert (response.status_code, response.json()["error"]["code"]) == (401, "demo_expired")


def test_token_signed_with_another_secret_is_rejected(sign_in_on: TestClient) -> None:  # noqa: F811
    forged, _ = issue_demo_token("another-secret-0123456789-abcdefghijklmn", 1, datetime.now(timezone.utc), timedelta(hours=2))

    assert sign_in_on.get("/api/billing", headers=bearer(forged)).status_code == 401


def test_demo_turned_off_rejects_old_links(sign_in_on: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    headers = demo_headers(sign_in_on)
    monkeypatch.setattr(get_settings(), "demo_token_secret", SecretStr(""))

    assert sign_in_on.get("/api/billing", headers=headers).status_code == 401


def test_deleted_demo_request_stops_its_link(
    sign_in_on: TestClient, db_sessionmaker: async_sessionmaker[AsyncSession]  # noqa: F811
) -> None:
    headers = demo_headers(sign_in_on)

    async def remove() -> None:
        async with db_sessionmaker() as session:
            await session.execute(delete(DemoRequestRecord))
            await session.commit()

    asyncio.run(remove())

    response = sign_in_on.get("/api/billing", headers=headers)
    assert (response.status_code, response.json()["error"]["code"]) == (401, "demo_expired")


# ---------- What demo visitors may not do ----------


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("POST", "/api/billing/subscribe", {"plan": "pro", "interval": "month"}),
        ("POST", "/api/billing/cancel", None),
        ("POST", "/api/billing/sync", None),
        ("PUT", "/api/integrations/paypal/connection", {"client_id": "x", "client_secret": "y"}),
        ("DELETE", "/api/integrations/paypal/connection", None),
        ("POST", "/api/integrations/paypal/webhook", None),
        ("PUT", "/api/workspace/settings", {"timezone": "Europe/Istanbul"}),
        ("PUT", "/api/autopilot/settings", {"auto_approve_enabled": True}),
    ],
)
def test_admin_changes_are_not_in_the_demo(
    method: str,
    path: str,
    body: dict[str, object] | None,
    sign_in_on: TestClient,  # noqa: F811
    db_sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    headers = demo_headers(sign_in_on)

    response = sign_in_on.request(method, path, headers=headers, json=body)

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "not_in_demo"
    assert response.json()["error"]["message"] == NOT_IN_DEMO
    assert demo_request(db_sessionmaker).api_request_count == 0  # Blocked requests are not counted.


def test_reading_settings_and_working_with_actions_is_allowed(sign_in_on: TestClient) -> None:  # noqa: F811
    headers = demo_headers(sign_in_on)

    assert sign_in_on.get("/api/autopilot/settings", headers=headers).status_code == 200
    assert sign_in_on.get("/api/integrations/paypal/connection", headers=headers).status_code == 200
    # Reaches the actions service (unknown action), not the demo check.
    assert sign_in_on.post("/api/actions/00000000-0000-4000-8000-000000000000/reject", headers=headers, json={}).status_code == 404


# ---------- Activity ----------


def test_activity_is_counted_per_demo_request(
    sign_in_on: TestClient,  # noqa: F811
    db_sessionmaker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = demo_headers(sign_in_on)
    start = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
    clock = {"now": start}
    monkeypatch.setattr(workspace_module, "utc_now", lambda: clock["now"])

    sign_in_on.get("/api/audit", headers=headers)
    clock["now"] = start + timedelta(minutes=10)
    sign_in_on.get("/api/billing", headers=headers)
    sign_in_on.get("/api/audit", headers=headers)

    first = demo_request(db_sessionmaker)
    assert (first.api_request_count, first.visit_count) == (3, 1)
    assert first.first_visit_at == start
    assert first.last_visit_at == start + timedelta(minutes=10)
    assert first.features_used == "activity_log,billing"

    # Back the next day: a new visit.
    clock["now"] = start + timedelta(days=1)
    sign_in_on.get("/api/autopilot/settings", headers=headers)

    later = demo_request(db_sessionmaker)
    assert (later.api_request_count, later.visit_count) == (4, 2)
    assert later.first_visit_at == start
    assert later.features_used == "activity_log,autopilot,billing"


def test_clerk_users_are_not_counted(sign_in_on: TestClient, db_sessionmaker: async_sessionmaker[AsyncSession]) -> None:  # noqa: F811
    demo_headers(sign_in_on)

    sign_in_on.get("/api/audit", headers=bearer(token(org=DEFAULT_ORG)))

    assert demo_request(db_sessionmaker).api_request_count == 0


# ---------- Helpers ----------


@pytest.mark.parametrize(
    ("path", "feature"),
    [
        ("/api/invoices", "invoices"),
        ("/api/invoices/INV2-AAAA/payment-link", "payment_links"),
        ("/api/agent/runs", "assistant"),
        ("/api/actions/abc/approve", "approvals"),
        ("/api/autopilot/run", "autopilot"),
        ("/api/insights/clients", "insights"),
        ("/api/audit", "activity_log"),
        ("/api/payments/check", "payment_check"),
        ("/api/integrations/paypal/connection", "settings"),
        ("/api/unknown", None),
    ],
)
def test_feature_for_path(path: str, feature: str | None) -> None:
    assert feature_for_path(path) == feature


@pytest.mark.parametrize(
    ("method", "path", "blocked"),
    [
        ("GET", "/api/billing", False),
        ("POST", "/api/billing/subscribe", True),
        ("PUT", "/api/workspace/settings", True),
        ("PUT", "/api/workspaces-other", False),
        ("PUT", "/api/autopilot/settings", True),
        ("POST", "/api/autopilot/run", False),
        ("POST", "/api/actions/a/approve", False),
    ],
)
def test_is_blocked_for_demo(method: str, path: str, blocked: bool) -> None:
    assert is_blocked_for_demo(method, path) is blocked
