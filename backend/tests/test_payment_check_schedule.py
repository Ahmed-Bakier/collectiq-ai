"""When the payment check runs: on open when stale, on demand (once a minute), on a schedule."""

import asyncio
from datetime import timedelta
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.dependencies import get_invoice_service, get_payment_check_runner
from app.api.workspace import get_current_workspace
from app.core.config import get_settings
from app.db.models import AuditEventRecord, WorkspaceRecord
from app.db.tenancy import DEFAULT_WORKSPACE_ID, workspace_info
from app.db.types import utc_now
from app.integrations.paypal.invoices import PayPalInvoicesAPI
from app.main import app
from app.services import payment_check
from app.services.invoices import InvoiceService
from app.services.payment_check import PaymentCheckResult, is_stale
from tests.fakes import make_paypal_client
from tests.paypal_state_fake import FakeInvoiceBook, invoice_json

INVOICE = "INV2-OPEN-0001"


@pytest.fixture
def book() -> FakeInvoiceBook:
    fake = FakeInvoiceBook([invoice_json(INVOICE, "SENT", "2026-11-20", "250.00", "Small Co")])
    app.dependency_overrides[get_invoice_service] = lambda: InvoiceService(PayPalInvoicesAPI(fake.client()))
    return fake


def broken_paypal() -> InvoiceService:
    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"name": "INTERNAL_SERVICE_ERROR", "message": "Try later."})

    return InvoiceService(PayPalInvoicesAPI(make_paypal_client(handle)))


def workspace_record(db: async_sessionmaker[AsyncSession]) -> WorkspaceRecord:
    async def load() -> WorkspaceRecord:
        async with db() as session:
            record = await session.get(WorkspaceRecord, DEFAULT_WORKSPACE_ID)
            assert record is not None
            return record

    return asyncio.run(load())


def set_checked_at(db: async_sessionmaker[AsyncSession], minutes_ago: int | None) -> None:
    async def save() -> None:
        async with db() as session:
            record = await session.get(WorkspaceRecord, DEFAULT_WORKSPACE_ID)
            assert record is not None
            record.payment_checked_at = None if minutes_ago is None else utc_now() - timedelta(minutes=minutes_ago)
            await session.commit()

    asyncio.run(save())


def audit_types(db: async_sessionmaker[AsyncSession]) -> list[str]:
    async def load() -> list[str]:
        async with db(info=workspace_info(DEFAULT_WORKSPACE_ID)) as session:
            return list((await session.execute(select(AuditEventRecord.event_type))).scalars())

    return asyncio.run(load())


# ---------- On open ----------


@pytest.fixture
def background_runs() -> list[str]:
    runs: list[str] = []

    async def record(workspace_id: str, api: Any) -> None:
        runs.append(workspace_id)

    app.dependency_overrides[get_payment_check_runner] = lambda: record
    return runs


@pytest.mark.parametrize(("minutes_ago", "expected"), [(None, 1), (30, 1), (5, 0)])
def test_opening_a_stale_workspace_starts_one_background_check(
    book: FakeInvoiceBook, background_runs: list[str], db_sessionmaker: async_sessionmaker[AsyncSession],
    minutes_ago: int | None, expected: int,
) -> None:
    set_checked_at(db_sessionmaker, minutes_ago)

    response = TestClient(app).get("/api/invoices/analysis")

    assert response.status_code == 200
    assert background_runs == [DEFAULT_WORKSPACE_ID] * expected


def test_no_background_check_when_the_interval_is_zero(
    book: FakeInvoiceBook, background_runs: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "payment_check_interval_minutes", 0)

    TestClient(app).get("/api/invoices/analysis")

    assert background_runs == []


def test_a_running_check_is_not_started_twice(book: FakeInvoiceBook, background_runs: list[str]) -> None:
    assert payment_check.claim_background_check(DEFAULT_WORKSPACE_ID)
    try:
        TestClient(app).get("/api/invoices/analysis")
    finally:
        payment_check._running.discard(DEFAULT_WORKSPACE_ID)

    assert background_runs == []


def test_is_stale() -> None:
    now = utc_now()
    assert is_stale(None, 15, now)
    assert is_stale(now - timedelta(minutes=15), 15, now)
    assert not is_stale(now - timedelta(minutes=14), 15, now)


# ---------- On demand ----------


def test_check_now_runs_and_reports(book: FakeInvoiceBook, db_sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    client = TestClient(app)

    body = client.post("/api/payments/check").json()

    assert body["checked"] == 1 and body["payments"] == 0
    assert body["error"] is None and body["checked_at"] is not None
    assert body["interval_minutes"] == 15
    assert client.get("/api/payments/check").json()["checked_at"] == body["checked_at"]


def test_check_now_runs_once_a_minute(book: FakeInvoiceBook) -> None:
    client = TestClient(app)
    client.post("/api/payments/check")

    response = client.post("/api/payments/check")

    assert response.status_code == 429
    assert response.json()["error"]["code"] == "too_many_requests"


def test_members_can_check_now(book: FakeInvoiceBook, db_sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    from app.api.auth import Principal, get_principal

    member = workspace_record(db_sessionmaker)
    app.dependency_overrides[get_current_workspace] = lambda: member
    app.dependency_overrides[get_principal] = lambda: Principal(user_id="user_2", org_id="org_x", org_role="member")

    assert TestClient(app).post("/api/payments/check").status_code == 200


def test_a_paypal_failure_is_stored_and_audited_once(db_sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    app.dependency_overrides[get_invoice_service] = broken_paypal
    client = TestClient(app)

    first = client.post("/api/payments/check").json()
    set_checked_at(db_sessionmaker, 5)  # Past the one-minute limit.
    client.post("/api/payments/check")

    assert first["checked"] is None
    assert "Try later." in first["error"]
    assert workspace_record(db_sessionmaker).payment_check_error == first["error"]
    assert audit_types(db_sessionmaker) == ["payment_check_failed"]


def test_a_successful_run_clears_the_error(book: FakeInvoiceBook, db_sessionmaker: async_sessionmaker[AsyncSession]
                                           ) -> None:
    app.dependency_overrides[get_invoice_service] = broken_paypal
    TestClient(app).post("/api/payments/check")
    set_checked_at(db_sessionmaker, 5)
    app.dependency_overrides[get_invoice_service] = lambda: InvoiceService(PayPalInvoicesAPI(book.client()))

    body = TestClient(app).post("/api/payments/check").json()

    assert body["error"] is None
    assert workspace_record(db_sessionmaker).payment_check_error is None


# ---------- On a schedule ----------


def test_scheduled_run_checks_every_workspace_with_access_and_survives_a_failure(
    monkeypatch: pytest.MonkeyPatch, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    clients = {"ws-broken": object(), DEFAULT_WORKSPACE_ID: object(), "ws-expired": object(), "ws-other": object()}
    runs: list[str] = []

    async def fake_clients() -> dict[str, Any]:
        return clients

    async def with_access() -> set[str]:
        return {"ws-broken", DEFAULT_WORKSPACE_ID, "ws-other"}  # ws-expired is read-only.

    async def fake_check(workspace_id: str, api: Any) -> PaymentCheckResult:
        runs.append(workspace_id)
        if workspace_id == "ws-broken":
            raise RuntimeError("boom")
        return PaymentCheckResult(0, 0, 0, 0)

    import app.services.billing as billing
    import app.services.paypal_connections as paypal_connections

    monkeypatch.setattr(paypal_connections, "workspace_paypal_clients", fake_clients)
    monkeypatch.setattr(billing, "workspace_ids_with_access", with_access)
    monkeypatch.setattr(payment_check, "check_workspace", fake_check)
    monkeypatch.setattr(payment_check, "PayPalInvoicesAPI", lambda client: client)

    asyncio.run(payment_check.run_scheduled_payment_check())

    assert runs == ["ws-broken", DEFAULT_WORKSPACE_ID, "ws-other"]
    assert payment_check._running == set()
