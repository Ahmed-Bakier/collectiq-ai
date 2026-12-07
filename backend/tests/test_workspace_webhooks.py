"""Per-workspace PayPal webhooks: one URL per workspace, verified with that workspace's own app, isolated."""

import asyncio
import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.db.models import (
    ActionRecord,
    AgentRunRecord,
    AuditEventRecord,
    PayPalConnectionRecord,
    WebhookEventRecord,
    WorkspaceRecord,
)
from app.db.tenancy import ALL_WORKSPACES, workspace_info
from app.db.types import utc_now
from app.integrations.paypal.auth import PayPalTokenProvider
from app.integrations.paypal.client import PayPalClient
from app.integrations.paypal.dependencies import get_paypal_client, get_paypal_client_factory
from app.main import app
from app.services.paypal_connections import PayPalConnectionService
from tests.fakes import make_paypal_client, make_paypal_transport, make_settings
from tests.paypal_state_fake import FakeInvoiceBook, invoice_json
from tests.test_webhooks import HEADERS, VERIFY_PATH

ACME, BETA = "ws-acme", "ws-beta"
# The same invoice ID in both workspaces proves that only the addressed workspace changes.
INVOICE_ID = "INV2-PAID-0001"


@dataclass
class FakeApp:
    """One workspace's PayPal app: its invoices, and every call made with it."""

    workspace_id: str
    verification: str = "SUCCESS"
    calls: list[tuple[str, str]] = field(default_factory=list)
    verify_bodies: list[dict[str, Any]] = field(default_factory=list)

    def __post_init__(self) -> None:
        invoice = invoice_json(INVOICE_ID, "PAID", "2026-11-17", "250.00", "Small Co")
        invoice["due_amount"] = {"currency_code": "USD", "value": "0.00"}
        invoice["payments"] = {"paid_amount": {"currency_code": "USD", "value": "250.00"}, "transactions": []}
        self.book = FakeInvoiceBook([invoice])

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.calls.append((request.method, request.url.path))
        if request.url.path == VERIFY_PATH:
            self.verify_bodies.append(json.loads(request.content))
            return httpx.Response(200, json={"verification_status": self.verification})
        return self.book.handle(request)


@pytest.fixture
def apps(db_sessionmaker: async_sessionmaker[AsyncSession]) -> Iterator[dict[str, FakeApp]]:
    fakes = {ACME: FakeApp(ACME), BETA: FakeApp(BETA)}

    async def create() -> None:
        for workspace_id, webhook_id in ((ACME, "WH-ACME"), (BETA, "WH-BETA")):
            async with db_sessionmaker() as session:
                session.add(WorkspaceRecord(id=workspace_id, name=workspace_id, uses_platform_paypal=False,
                                            created_at=utc_now()))
                await session.commit()
            async with db_sessionmaker(info=workspace_info(workspace_id)) as session:
                session.add(PayPalConnectionRecord(
                    environment="sandbox", client_id=f"{workspace_id}-client-id", client_secret_encrypted="unused",
                    connected_by="user_1", created_at=utc_now(), updated_at=utc_now(), webhook_id=webhook_id,
                ))
                run = AgentRunRecord(id=f"run-{workspace_id}", user_message="", summary="", status="completed",
                                     model="test", tool_calls=[], created_at=utc_now())
                session.add(run)
                session.add(ActionRecord(
                    id=f"action-{workspace_id}", run_id=run.id, action_type="send_reminder", invoice_id=INVOICE_ID,
                    reason="Overdue", parameters={}, parameters_hash="0" * 64,
                    created_at=utc_now(), expires_at=utc_now() + timedelta(days=7),
                ))
                await session.commit()

    asyncio.run(create())

    def client_for(workspace_id: str, connection: PayPalConnectionRecord) -> PayPalClient:
        assert connection.workspace_id == workspace_id
        return make_paypal_client(fakes[workspace_id].handle)

    def platform_must_not_be_used(request: httpx.Request) -> httpx.Response:
        raise AssertionError("A workspace webhook used the server's PayPal app")

    app.dependency_overrides[get_paypal_client_factory] = lambda: client_for
    app.dependency_overrides[get_paypal_client] = lambda: make_paypal_client(platform_must_not_be_used)
    yield fakes


def connections(db_sessionmaker: async_sessionmaker[AsyncSession]) -> dict[str, PayPalConnectionRecord]:
    async def load() -> dict[str, PayPalConnectionRecord]:
        async with db_sessionmaker(info={ALL_WORKSPACES: True}) as session:
            rows = (await session.execute(select(PayPalConnectionRecord))).scalars()
            return {row.workspace_id: row for row in rows}

    return asyncio.run(load())


def workspace_state(db_sessionmaker: async_sessionmaker[AsyncSession], workspace_id: str) -> tuple[str, list[str]]:
    """The workspace's pending-action status and its audit event types."""

    async def load() -> tuple[str, list[str]]:
        async with db_sessionmaker(info=workspace_info(workspace_id)) as session:
            action = (await session.execute(select(ActionRecord))).scalar_one()
            events = (await session.execute(select(AuditEventRecord.event_type))).scalars()
            return action.approval_status, list(events)

    return asyncio.run(load())


def set_webhook_id(db_sessionmaker: async_sessionmaker[AsyncSession], workspace_id: str, value: str | None) -> None:
    async def save() -> None:
        async with db_sessionmaker(info=workspace_info(workspace_id)) as session:
            connection = (await session.execute(select(PayPalConnectionRecord))).scalar_one()
            connection.webhook_id = value
            await session.commit()

    asyncio.run(save())


def paid_event(event_id: str = "WH-EVENT-1") -> dict[str, Any]:
    return {"id": event_id, "event_type": "INVOICING.INVOICE.PAID", "resource": {"id": INVOICE_ID, "status": "PAID"}}


def post(key: str, event: dict[str, Any]) -> httpx.Response:
    return TestClient(app).post(f"/api/webhooks/paypal/{key}", content=json.dumps(event), headers=HEADERS)


def test_event_is_processed_in_its_own_workspace_only(
    apps: dict[str, FakeApp], db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    acme_key = connections(db_sessionmaker)[ACME].webhook_key

    response = post(acme_key, paid_event())

    assert response.json() == {"status": "processed", "event_type": "INVOICING.INVOICE.PAID", "invoice_id": INVOICE_ID}
    status, events = workspace_state(db_sessionmaker, ACME)
    assert status == "superseded"
    assert "payment_received" in events
    # The other workspace has the same invoice ID and is untouched, and its PayPal app was never called.
    assert workspace_state(db_sessionmaker, BETA) == ("pending", [])
    assert apps[BETA].calls == []


def test_signature_is_checked_with_the_workspace_app_and_webhook_id(
    apps: dict[str, FakeApp], db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    post(connections(db_sessionmaker)[ACME].webhook_key, paid_event())

    assert apps[ACME].verify_bodies[0]["webhook_id"] == "WH-ACME"
    assert apps[ACME].verify_bodies[0]["webhook_event"]["id"] == "WH-EVENT-1"
    # The invoice is read again from PayPal with the same app, after the signature check.
    assert apps[ACME].calls == [("POST", VERIFY_PATH), ("GET", f"/v2/invoicing/invoices/{INVOICE_ID}")]


def test_processed_event_records_its_workspace(
    apps: dict[str, FakeApp], db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    post(connections(db_sessionmaker)[ACME].webhook_key, paid_event())

    async def load() -> list[WebhookEventRecord]:
        async with db_sessionmaker() as session:
            return list((await session.execute(select(WebhookEventRecord))).scalars())

    assert [(event.id, event.workspace_id) for event in asyncio.run(load())] == [("WH-EVENT-1", ACME)]


@pytest.mark.parametrize("key", ["short", "A" * 43, "not-a-key-but-long-enough-to-match-the-pattern-x"])
def test_unknown_key_is_not_found_and_calls_no_paypal_app(apps: dict[str, FakeApp], key: str) -> None:
    response = post(key, paid_event())

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"
    assert apps[ACME].calls == [] and apps[BETA].calls == []


def test_workspace_without_a_registered_webhook_is_not_configured(
    apps: dict[str, FakeApp], db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    set_webhook_id(db_sessionmaker, ACME, None)

    response = post(connections(db_sessionmaker)[ACME].webhook_key, paid_event())

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "webhooks_not_configured"
    assert apps[ACME].calls == []


def test_unsigned_event_is_rejected_and_changes_nothing(
    apps: dict[str, FakeApp], db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    apps[ACME].verification = "FAILURE"

    response = post(connections(db_sessionmaker)[ACME].webhook_key, paid_event())

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "webhook_rejected"
    assert workspace_state(db_sessionmaker, ACME) == ("pending", [])


def test_duplicate_event_is_processed_once(
    apps: dict[str, FakeApp], db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    key = connections(db_sessionmaker)[ACME].webhook_key

    assert post(key, paid_event()).json()["status"] == "processed"
    assert post(key, paid_event()).json()["status"] == "duplicate"
    assert len(apps[ACME].verify_bodies) == 1
    assert workspace_state(db_sessionmaker, ACME)[1].count("payment_received") == 1


def test_each_connection_gets_its_own_unguessable_key(
    apps: dict[str, FakeApp], db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    keys = [connection.webhook_key for connection in connections(db_sessionmaker).values()]

    assert len(set(keys)) == 2
    assert all(len(key) == 43 for key in keys)


# ---------- Reconnecting ----------


def reconnect(db_sessionmaker: async_sessionmaker[AsyncSession], client_id: str) -> None:
    def any_credentials(settings: Any) -> PayPalTokenProvider:
        return PayPalTokenProvider(make_settings(), transport=make_paypal_transport(lambda request: httpx.Response(500)))

    async def run() -> None:
        async with db_sessionmaker(info=workspace_info(ACME)) as session:
            await PayPalConnectionService(session).connect(
                client_id=client_id, client_secret="new-secret", connected_by="user_1",
                token_provider_factory=any_credentials,
            )

    asyncio.run(run())


@pytest.fixture
def encryption_key(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("CREDENTIALS_ENCRYPTION_KEYS", Fernet.generate_key().decode())
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_new_secret_for_the_same_app_keeps_the_webhook_url(
    apps: dict[str, FakeApp], db_sessionmaker: async_sessionmaker[AsyncSession], encryption_key: None
) -> None:
    before = connections(db_sessionmaker)[ACME]

    reconnect(db_sessionmaker, before.client_id)

    after = connections(db_sessionmaker)[ACME]
    assert (after.webhook_key, after.webhook_id) == (before.webhook_key, "WH-ACME")


def test_another_app_gets_a_new_webhook_url(
    apps: dict[str, FakeApp], db_sessionmaker: async_sessionmaker[AsyncSession], encryption_key: None
) -> None:
    before = connections(db_sessionmaker)[ACME]

    reconnect(db_sessionmaker, "another-client-id")

    after = connections(db_sessionmaker)[ACME]
    assert after.webhook_key != before.webhook_key
    assert after.webhook_id is None
    # The old URL no longer reaches the workspace.
    assert post(before.webhook_key, paid_event()).status_code == 404
