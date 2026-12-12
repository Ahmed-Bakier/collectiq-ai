"""Each workspace connects its own PayPal app: checked with PayPal, stored encrypted, isolated."""

import asyncio
import base64
from collections.abc import Iterator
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
from app.core.crypto import decrypt_secret, encrypt_secret
from app.core.exceptions import PayPalReconnectRequiredError
from app.db.models import AuditEventRecord, PayPalConnectionRecord, WorkspaceRecord
from app.db.models import trial_end_from_now
from app.db.tenancy import ALL_WORKSPACES, workspace_info
from app.db.types import utc_now
from app.integrations.paypal.auth import TOKEN_PATH, PayPalTokenProvider
from app.integrations.paypal.client import PayPalClient
from app.integrations.paypal.dependencies import (
    get_paypal_client,
    get_paypal_client_factory,
    get_token_provider_factory,
)
from app.main import app
from app.services import paypal_connections
from app.services.paypal_connections import build_workspace_paypal_client, paypal_settings_for
from tests.fakes import sample_paypal_invoice

ACME = "ws-acme"
GOOD_ID, GOOD_SECRET = "acme-client-id-1234", "acme-secret-value-5678"
NO_INVOICING_ID = "plain-client-id-0000"
INVOICING_SCOPE = "https://uri.paypal.com/services/invoicing openid"


def fake_paypal(token_requests: list[str]) -> httpx.MockTransport:
    """A fake PayPal that knows one app with Invoicing and one without."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == TOKEN_PATH:
            client_id, _, secret = base64.b64decode(request.headers["authorization"].split()[1]).decode().partition(":")
            token_requests.append(client_id)
            if (client_id, secret) == (GOOD_ID, GOOD_SECRET):
                return httpx.Response(200, json={"access_token": "acme-token", "expires_in": 32400,
                                                 "app_id": "APP-ACME", "scope": INVOICING_SCOPE})
            if client_id == NO_INVOICING_ID:
                return httpx.Response(200, json={"access_token": "t", "expires_in": 32400, "scope": "openid"})
            return httpx.Response(401, json={"error": "invalid_client"})
        assert request.headers["authorization"] == "Bearer acme-token", "Called PayPal with another app's token"
        invoice = sample_paypal_invoice(id="INV2-ACME-0001-0001-0001")
        return httpx.Response(200, json={"items": [invoice], "total_items": 1, "total_pages": 1})

    return httpx.MockTransport(handler)


@pytest.fixture
def token_requests() -> list[str]:
    return []


@pytest.fixture(autouse=True)
def setup(
    monkeypatch: pytest.MonkeyPatch, db_sessionmaker: async_sessionmaker[AsyncSession], token_requests: list[str]
) -> Iterator[None]:
    monkeypatch.setenv("CREDENTIALS_ENCRYPTION_KEYS", Fernet.generate_key().decode())
    get_settings.cache_clear()

    async def create_workspace() -> None:
        async with db_sessionmaker() as session:
            session.add(WorkspaceRecord(id=ACME, name="Acme", uses_platform_paypal=False, created_at=utc_now()))
            await session.commit()

    asyncio.run(create_workspace())
    act_as(ACME)

    transport = fake_paypal(token_requests)

    def client_for(workspace_id: str, connection: PayPalConnectionRecord) -> PayPalClient:
        settings = paypal_settings_for(connection.client_id, decrypt_secret(connection.client_secret_encrypted))
        return PayPalClient(PayPalTokenProvider(settings, transport=transport), transport=transport)

    def platform_must_not_be_used(request: httpx.Request) -> httpx.Response:
        raise AssertionError("A workspace with its own PayPal app used the platform app")

    platform = httpx.MockTransport(platform_must_not_be_used)
    app.dependency_overrides[get_token_provider_factory] = lambda: (
        lambda settings: PayPalTokenProvider(settings, transport=transport)
    )
    app.dependency_overrides[get_paypal_client_factory] = lambda: client_for
    app.dependency_overrides[get_paypal_client] = lambda: PayPalClient(
        PayPalTokenProvider(paypal_settings_for("platform-id", "platform-secret"), transport=platform),
        transport=platform,
    )
    yield
    paypal_connections._clients.clear()


def act_as(workspace_id: str, *, role: str = "admin", uses_platform_paypal: bool = False) -> None:
    workspace = WorkspaceRecord(id=workspace_id, name=workspace_id, uses_platform_paypal=uses_platform_paypal,
                                created_at=utc_now(), plan="trial", trial_ends_at=trial_end_from_now())
    app.dependency_overrides[get_current_workspace] = lambda: workspace
    app.dependency_overrides[get_principal] = lambda: Principal(user_id="user_1", org_id=f"org_{workspace_id}",
                                                                org_role=role)


def connect(client: TestClient, client_id: str = GOOD_ID, secret: str = GOOD_SECRET) -> httpx.Response:
    return client.put("/api/integrations/paypal/connection", json={"client_id": client_id, "client_secret": secret})


def saved(db_sessionmaker: async_sessionmaker[AsyncSession]) -> tuple[list[PayPalConnectionRecord], list[Any]]:
    async def load() -> tuple[list[PayPalConnectionRecord], list[Any]]:
        async with db_sessionmaker(info={ALL_WORKSPACES: True}) as session:
            connections = list((await session.execute(select(PayPalConnectionRecord))).scalars())
            events = list((await session.execute(select(AuditEventRecord))).scalars())
            return connections, events

    return asyncio.run(load())


def test_connect_checks_with_paypal_and_stores_the_secret_encrypted(
    db_sessionmaker: async_sessionmaker[AsyncSession], token_requests: list[str]
) -> None:
    client = TestClient(app)
    response = connect(client)

    assert response.status_code == 200
    body = response.json()
    assert body["connected"] is True
    assert body["client_id_hint"] == "…1234"
    assert body["app_id"] == "APP-ACME"
    assert GOOD_SECRET not in response.text
    assert token_requests == [GOOD_ID]

    connections, events = saved(db_sessionmaker)
    assert len(connections) == 1 and connections[0].workspace_id == ACME
    assert GOOD_SECRET not in connections[0].client_secret_encrypted
    assert decrypt_secret(connections[0].client_secret_encrypted) == GOOD_SECRET
    assert [e.event_type for e in events] == ["paypal_connected"]
    assert GOOD_SECRET not in str(events[0].details) + events[0].message

    get = client.get("/api/integrations/paypal/connection").json()
    assert get["connected"] is True and GOOD_SECRET not in str(get)


def test_connected_workspace_uses_its_own_paypal_app() -> None:
    client = TestClient(app)
    assert client.get("/api/invoices").json()["error"]["code"] == "paypal_not_connected"

    connect(client)
    invoices = client.get("/api/invoices")
    assert invoices.status_code == 200
    assert invoices.json()["items"][0]["id"] == "INV2-ACME-0001-0001-0001"

    status = client.get("/api/integrations/paypal/status").json()
    assert status["connected"] is True
    assert status["source"] == "workspace"
    assert status["app_id"] == "APP-ACME"


@pytest.mark.parametrize(
    ("client_id", "secret", "code"),
    [
        pytest.param(GOOD_ID, "wrong-secret-0000", "paypal_credentials_rejected", id="rejected-by-paypal"),
        pytest.param(NO_INVOICING_ID, "any-secret-00000", "paypal_credentials_rejected", id="no-invoicing"),
    ],
)
def test_bad_credentials_are_not_saved(
    db_sessionmaker: async_sessionmaker[AsyncSession], client_id: str, secret: str, code: str
) -> None:
    response = connect(TestClient(app), client_id, secret)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == code
    assert secret not in response.text
    assert saved(db_sessionmaker)[0] == []


@pytest.mark.parametrize(
    ("client_id", "secret"),
    [("short", GOOD_SECRET), (GOOD_ID, "short"), ("two words-id-1234", GOOD_SECRET), (GOOD_ID, "with space 12345")],
)
def test_malformed_credentials_are_refused_before_calling_paypal(
    token_requests: list[str], client_id: str, secret: str
) -> None:
    response = connect(TestClient(app), client_id, secret)
    assert response.status_code == 422
    assert token_requests == []
    assert secret not in response.text or secret == "short"
    assert '"input"' not in response.text


def test_without_an_encryption_key_nothing_is_sent_to_paypal(
    monkeypatch: pytest.MonkeyPatch, token_requests: list[str]
) -> None:
    monkeypatch.setenv("CREDENTIALS_ENCRYPTION_KEYS", "")
    get_settings.cache_clear()
    response = connect(TestClient(app))
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "encryption_not_configured"
    assert token_requests == []


def test_only_admins_can_connect_or_disconnect(db_sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    client = TestClient(app)
    connect(client)
    act_as(ACME, role="org:member")

    assert connect(client).status_code == 403
    assert client.delete("/api/integrations/paypal/connection").status_code == 403
    assert client.get("/api/integrations/paypal/connection").json()["can_manage"] is False
    # Members still use the connection.
    assert client.get("/api/invoices").status_code == 200
    assert len(saved(db_sessionmaker)[0]) == 1


def test_disconnect_removes_the_connection(db_sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    client = TestClient(app)
    connect(client)

    assert client.delete("/api/integrations/paypal/connection").status_code == 204
    assert client.get("/api/invoices").json()["error"]["code"] == "paypal_not_connected"
    connections, events = saved(db_sessionmaker)
    assert connections == []
    assert [e.event_type for e in events] == ["paypal_connected", "paypal_disconnected"]


def test_reconnecting_replaces_the_saved_app(db_sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    client = TestClient(app)
    connect(client)
    connect(client)
    assert len(saved(db_sessionmaker)[0]) == 1


def test_other_workspaces_do_not_see_the_connection(db_sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    client = TestClient(app)
    connect(client)

    async def create_other() -> None:
        async with db_sessionmaker() as session:
            session.add(WorkspaceRecord(id="ws-other", name="Other", uses_platform_paypal=False, created_at=utc_now()))
            await session.commit()

    asyncio.run(create_other())
    act_as("ws-other")
    assert client.get("/api/integrations/paypal/connection").json()["connected"] is False
    assert client.get("/api/invoices").json()["error"]["code"] == "paypal_not_connected"
    # Disconnecting here does not touch Acme's connection.
    client.delete("/api/integrations/paypal/connection")
    assert len(saved(db_sessionmaker)[0]) == 1


def test_platform_workspace_prefers_its_own_connection() -> None:
    act_as(ACME, uses_platform_paypal=True)
    client = TestClient(app)
    assert client.get("/api/integrations/paypal/connection").json()["platform_available"] is True
    connect(client)
    # The platform client would fail the test if it were used.
    assert client.get("/api/invoices").status_code == 200


# ---------- Encryption and the real client builder ----------


def connection_record(secret_encrypted: str) -> PayPalConnectionRecord:
    return PayPalConnectionRecord(workspace_id=ACME, environment="sandbox", client_id=GOOD_ID,
                                  client_secret_encrypted=secret_encrypted, connected_by="user_1",
                                  created_at=utc_now(), updated_at=utc_now())


def test_rotated_keys_still_read_old_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    old_key, new_key = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    monkeypatch.setenv("CREDENTIALS_ENCRYPTION_KEYS", old_key)
    get_settings.cache_clear()
    stored = encrypt_secret(GOOD_SECRET)

    monkeypatch.setenv("CREDENTIALS_ENCRYPTION_KEYS", f"{new_key},{old_key}")
    get_settings.cache_clear()
    client = build_workspace_paypal_client(ACME, connection_record(stored))
    assert client.settings.paypal_client_secret.get_secret_value() == GOOD_SECRET
    assert client.settings.paypal_client_id == GOOD_ID
    assert client.settings.paypal_webhook_id is None


def test_unreadable_secret_asks_to_reconnect(monkeypatch: pytest.MonkeyPatch) -> None:
    stored = encrypt_secret(GOOD_SECRET)
    monkeypatch.setenv("CREDENTIALS_ENCRYPTION_KEYS", Fernet.generate_key().decode())
    get_settings.cache_clear()
    with pytest.raises(PayPalReconnectRequiredError):
        build_workspace_paypal_client(ACME, connection_record(stored))


def test_client_is_reused_until_the_connection_changes() -> None:
    first = build_workspace_paypal_client(ACME, connection_record(encrypt_secret(GOOD_SECRET)))
    record = connection_record(first_secret := encrypt_secret(GOOD_SECRET))
    second = build_workspace_paypal_client(ACME, record)
    assert second is not first  # New ciphertext = a new saved connection.
    assert build_workspace_paypal_client(ACME, connection_record(first_secret)) is second


# ---------- Scheduled autopilot ----------


def test_scheduler_runs_each_workspace_with_its_own_paypal_app(
    monkeypatch: pytest.MonkeyPatch, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    async def save_connection() -> None:
        async with db_sessionmaker(info=workspace_info(ACME)) as session:
            session.add(connection_record(encrypt_secret(GOOD_SECRET)))
            await session.commit()

    asyncio.run(save_connection())

    acme_client = object()
    platform_client = object()
    runs: list[tuple[str, object]] = []

    class FakeAutopilot:
        def __init__(self, session: AsyncSession, invoices: Any, api: Any, *args: Any, **limits: Any) -> None:
            self.workspace = session.info["workspace_id"]
            self.client = api._client

        async def run(self, trigger: str) -> Any:
            runs.append((self.workspace, self.client))
            return type("Result", (), {"summary": "ok"})()

    import app.db.session as db_session
    import app.integrations.paypal.dependencies as paypal_dependencies
    import app.services.autopilot as autopilot

    monkeypatch.setattr(db_session, "get_sessionmaker", lambda: db_sessionmaker)
    monkeypatch.setattr(paypal_connections, "build_workspace_paypal_client", lambda workspace_id, c: acme_client)
    monkeypatch.setattr(paypal_dependencies, "get_paypal_client", lambda: platform_client)
    monkeypatch.setattr(autopilot, "AutopilotService", FakeAutopilot)

    asyncio.run(autopilot.run_scheduled_autopilot())

    assert sorted(runs, key=lambda run: run[0]) == [("default", platform_client), (ACME, acme_client)]
