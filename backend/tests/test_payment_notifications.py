"""Payment notifications: the workspace's PayPal webhook is registered, reused, retried and removed."""

import asyncio
import base64
import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.auth import Principal, get_principal
from app.api.workspace import get_current_workspace
from app.core.config import get_settings
from app.core.crypto import decrypt_secret
from app.db.models import AuditEventRecord, PayPalConnectionRecord, WorkspaceRecord
from app.db.tenancy import ALL_WORKSPACES
from app.db.types import utc_now
from app.integrations.paypal.auth import TOKEN_PATH, PayPalTokenProvider
from app.integrations.paypal.client import PayPalClient
from app.integrations.paypal.dependencies import get_paypal_client_factory, get_token_provider_factory
from app.integrations.paypal.webhooks import VERIFY_PATH, WEBHOOKS_PATH
from app.main import app
from app.services import paypal_connections
from app.services.paypal_connections import paypal_settings_for
from tests.paypal_state_fake import invoice_json
from tests.test_webhooks import HEADERS

ACME = "ws-acme"
BASE_URL = "https://owlvoice.test"
APPS = {"acme-client-id-1234": "acme-secret-value-5678", "other-client-id-9999": "other-secret-value-0000"}
FIRST_APP, SECOND_APP = list(APPS)
INVOICE_ID = "INV2-PAID-0001"


@dataclass
class FakePayPal:
    """PayPal with two apps. Each app has its own webhooks; every call is recorded with its app."""

    webhooks: dict[str, dict[str, dict[str, Any]]] = field(default_factory=lambda: {app_id: {} for app_id in APPS})
    calls: list[tuple[str, str, str]] = field(default_factory=list)
    create_error: dict[str, Any] | None = None
    delete_status: int = 204
    next_id: int = 1

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == TOKEN_PATH:
            client_id, _, secret = base64.b64decode(request.headers["authorization"].split()[1]).decode().partition(":")
            if APPS.get(client_id) != secret:
                return httpx.Response(401, json={"error": "invalid_client"})
            return httpx.Response(200, json={"access_token": f"token-{client_id}", "expires_in": 32400,
                                             "app_id": f"APP-{client_id[:4]}"})
        app_id = request.headers["authorization"].removeprefix("Bearer token-")
        self.calls.append((app_id, request.method, path))
        hooks = self.webhooks[app_id]
        if path == WEBHOOKS_PATH and request.method == "GET":
            return httpx.Response(200, json={"webhooks": [{"id": i, **hook} for i, hook in hooks.items()]})
        if path == WEBHOOKS_PATH and request.method == "POST":
            if self.create_error is not None:
                return httpx.Response(400, json=self.create_error)
            webhook_id = f"WH{self.next_id:04d}"
            self.next_id += 1
            hooks[webhook_id] = json.loads(request.content)
            return httpx.Response(201, json={"id": webhook_id, **hooks[webhook_id]})
        if path.startswith(f"{WEBHOOKS_PATH}/") and request.method == "DELETE":
            if self.delete_status == 204:
                hooks.pop(path.rsplit("/", 1)[-1], None)
                return httpx.Response(204)
            return httpx.Response(self.delete_status, json={"name": "INTERNAL_SERVER_ERROR"})
        if path == VERIFY_PATH:
            body = json.loads(request.content)
            ok = body["webhook_id"] in hooks
            return httpx.Response(200, json={"verification_status": "SUCCESS" if ok else "FAILURE"})
        if path == f"/v2/invoicing/invoices/{INVOICE_ID}":
            invoice = invoice_json(INVOICE_ID, "PAID", "2026-11-17", "250.00", "Small Co")
            invoice["payments"] = {"paid_amount": {"currency_code": "USD", "value": "250.00"}, "transactions": []}
            return httpx.Response(200, json=invoice)
        raise AssertionError(f"Unexpected PayPal call: {request.method} {path}")

    def webhook_calls(self, app_id: str | None = None) -> list[tuple[str, str]]:
        return [(method, path) for owner, method, path in self.calls
                if path.startswith(WEBHOOKS_PATH) and (app_id is None or owner == app_id)]


@pytest.fixture
def paypal(
    monkeypatch: pytest.MonkeyPatch, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> Iterator[FakePayPal]:
    monkeypatch.setenv("CREDENTIALS_ENCRYPTION_KEYS", Fernet.generate_key().decode())
    monkeypatch.setenv("PUBLIC_BASE_URL", BASE_URL)
    get_settings.cache_clear()

    async def create_workspace() -> None:
        async with db_sessionmaker() as session:
            session.add(WorkspaceRecord(id=ACME, name="Acme", uses_platform_paypal=False, created_at=utc_now()))
            await session.commit()

    asyncio.run(create_workspace())
    act_as(ACME)

    fake = FakePayPal()
    transport = httpx.MockTransport(fake.handle)

    def client_for(workspace_id: str, connection: PayPalConnectionRecord) -> PayPalClient:
        settings = paypal_settings_for(connection.client_id, decrypt_secret(connection.client_secret_encrypted))
        return PayPalClient(PayPalTokenProvider(settings, transport=transport), transport=transport)

    app.dependency_overrides[get_token_provider_factory] = lambda: (
        lambda settings: PayPalTokenProvider(settings, transport=transport)
    )
    app.dependency_overrides[get_paypal_client_factory] = lambda: client_for
    yield fake
    paypal_connections._clients.clear()
    get_settings.cache_clear()


def act_as(workspace_id: str, *, role: str = "admin", uses_platform_paypal: bool = False) -> None:
    workspace = WorkspaceRecord(id=workspace_id, name=workspace_id, uses_platform_paypal=uses_platform_paypal,
                                created_at=utc_now())
    app.dependency_overrides[get_current_workspace] = lambda: workspace
    app.dependency_overrides[get_principal] = lambda: Principal(user_id="user_1", org_id=f"org_{workspace_id}",
                                                                org_role=role)


def connect(client_id: str = FIRST_APP) -> httpx.Response:
    return TestClient(app).put(
        "/api/integrations/paypal/connection", json={"client_id": client_id, "client_secret": APPS[client_id]}
    )


def saved(db_sessionmaker: async_sessionmaker[AsyncSession]) -> tuple[PayPalConnectionRecord | None, list[str]]:
    async def load() -> tuple[PayPalConnectionRecord | None, list[str]]:
        async with db_sessionmaker(info={ALL_WORKSPACES: True}) as session:
            connection = (await session.execute(select(PayPalConnectionRecord))).scalar_one_or_none()
            events = (await session.execute(select(AuditEventRecord.event_type).order_by(AuditEventRecord.id)))
            return connection, list(events.scalars())

    return asyncio.run(load())


def test_connecting_registers_the_workspace_webhook(
    paypal: FakePayPal, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    response = connect()

    assert response.status_code == 200
    body = response.json()
    assert body["payment_notifications"] == "active"
    assert body["payment_notifications_error"] is None
    connection, events = saved(db_sessionmaker)
    assert connection is not None
    [(webhook_id, hook)] = paypal.webhooks[FIRST_APP].items()
    assert connection.webhook_id == webhook_id
    assert hook["url"] == f"{BASE_URL}/api/webhooks/paypal/{connection.webhook_key}"
    assert [event["name"] for event in hook["event_types"]] == ["INVOICING.INVOICE.PAID", "INVOICING.INVOICE.CANCELLED"]
    assert events == ["paypal_connected", "payment_notifications_enabled"]
    # The key is never sent to the browser.
    assert connection.webhook_key not in response.text


def test_connecting_again_reuses_the_webhook(
    paypal: FakePayPal, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    connect()
    first_id = saved(db_sessionmaker)[0].webhook_id

    assert connect().json()["payment_notifications"] == "active"

    assert len(paypal.webhooks[FIRST_APP]) == 1
    assert saved(db_sessionmaker)[0].webhook_id == first_id
    assert paypal.webhook_calls().count(("POST", WEBHOOKS_PATH)) == 1


def test_webhook_already_in_paypal_is_reused(
    paypal: FakePayPal, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    connect()
    connection = saved(db_sessionmaker)[0]
    url = paypal.webhooks[FIRST_APP][connection.webhook_id]["url"]
    # PayPal keeps a webhook for the URL under another ID (e.g. Owlvoice lost its copy).
    paypal.webhooks[FIRST_APP] = {"WH-EXISTING": {"url": url, "event_types": []}}

    response = TestClient(app).post("/api/integrations/paypal/webhook")

    assert response.json()["payment_notifications"] == "active"
    assert saved(db_sessionmaker)[0].webhook_id == "WH-EXISTING"
    assert len(paypal.webhooks[FIRST_APP]) == 1


@pytest.mark.parametrize("base_url", ["", "http://localhost:8000"])
def test_without_a_public_https_address_nothing_is_registered(
    paypal: FakePayPal, monkeypatch: pytest.MonkeyPatch, db_sessionmaker: async_sessionmaker[AsyncSession],
    base_url: str,
) -> None:
    monkeypatch.setattr(get_settings(), "public_base_url", base_url)

    response = connect()

    assert response.status_code == 200
    assert response.json()["payment_notifications"] == "unavailable"
    assert paypal.webhook_calls() == []
    assert saved(db_sessionmaker)[0].webhook_id is None


def test_a_paypal_error_keeps_the_connection_and_can_be_retried(
    paypal: FakePayPal, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    paypal.create_error = {"name": "WEBHOOK_NUMBER_LIMIT_EXCEEDED", "message": "Maximum number of webhooks reached."}

    response = connect()

    assert response.status_code == 200
    body = response.json()
    assert body["connected"] is True
    assert body["payment_notifications"] == "failed"
    assert "WEBHOOK_NUMBER_LIMIT_EXCEEDED" in body["payment_notifications_error"]
    connection, events = saved(db_sessionmaker)
    assert connection.webhook_key not in body["payment_notifications_error"]
    assert events[-1] == "payment_notifications_failed"

    paypal.create_error = None
    retried = TestClient(app).post("/api/integrations/paypal/webhook").json()

    assert retried["payment_notifications"] == "active"
    assert retried["payment_notifications_error"] is None


def test_only_admins_can_retry(paypal: FakePayPal) -> None:
    connect()
    act_as(ACME, role="member")

    assert TestClient(app).post("/api/integrations/paypal/webhook").status_code == 403


def test_retry_needs_a_connection(paypal: FakePayPal) -> None:
    response = TestClient(app).post("/api/integrations/paypal/webhook")

    assert response.status_code == 404
    assert paypal.webhook_calls() == []


def test_disconnecting_deletes_the_webhook(
    paypal: FakePayPal, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    connect()

    assert TestClient(app).delete("/api/integrations/paypal/connection").status_code == 204

    assert paypal.webhooks[FIRST_APP] == {}
    assert saved(db_sessionmaker)[0] is None


def test_disconnecting_works_even_if_paypal_cannot_delete_the_webhook(
    paypal: FakePayPal, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    connect()
    paypal.delete_status = 500

    assert TestClient(app).delete("/api/integrations/paypal/connection").status_code == 204

    assert saved(db_sessionmaker)[0] is None


def test_switching_apps_moves_the_webhook(
    paypal: FakePayPal, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    connect(FIRST_APP)
    old_key = saved(db_sessionmaker)[0].webhook_key

    assert connect(SECOND_APP).json()["payment_notifications"] == "active"

    connection = saved(db_sessionmaker)[0]
    # The old app's webhook was removed with the old app's own credentials.
    assert paypal.webhooks[FIRST_APP] == {}
    assert ("DELETE" in [method for method, _ in paypal.webhook_calls(FIRST_APP)])
    [(webhook_id, hook)] = paypal.webhooks[SECOND_APP].items()
    assert connection.webhook_id == webhook_id
    assert connection.webhook_key != old_key
    assert hook["url"].endswith(connection.webhook_key)


def test_registered_webhook_receives_payments(
    paypal: FakePayPal, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    connect()
    connection = saved(db_sessionmaker)[0]
    event = {"id": "WH-EVENT-1", "event_type": "INVOICING.INVOICE.PAID", "resource": {"id": INVOICE_ID}}

    response = TestClient(app).post(
        f"/api/webhooks/paypal/{connection.webhook_key}", content=json.dumps(event), headers=HEADERS
    )

    assert response.json()["status"] == "processed"
    assert saved(db_sessionmaker)[1][-1] == "payment_received"


@pytest.mark.parametrize(("webhook_id", "expected"), [("WH-PLATFORM", "active"), (None, "not_set_up")])
def test_platform_workspace_reports_the_server_webhook(
    paypal: FakePayPal, monkeypatch: pytest.MonkeyPatch, webhook_id: str | None, expected: str
) -> None:
    monkeypatch.setattr(get_settings(), "paypal_webhook_id", webhook_id)
    act_as("default", uses_platform_paypal=True)

    body = TestClient(app).get("/api/integrations/paypal/connection").json()

    assert body["connected"] is False
    assert body["payment_notifications"] == expected
