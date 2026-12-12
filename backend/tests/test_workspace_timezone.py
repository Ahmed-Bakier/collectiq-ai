"""Timezone per workspace: each workspace's "today", the settings API, and the scheduled autopilot."""

import asyncio
from datetime import datetime, timezone
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.auth import Principal, get_principal
from app.api.dependencies import get_invoice_service
from app.api.workspace import get_current_workspace
from app.core import timezones
from app.db.models import AuditEventRecord, WorkspaceRecord
from app.db.models import trial_end_from_now
from app.db.tenancy import DEFAULT_WORKSPACE_ID
from app.db.types import utc_now
from app.integrations.paypal.invoices import PayPalInvoicesAPI
from app.main import app
from app.services.invoices import InvoiceService
from tests.fakes import make_paypal_client

# 06:30 UTC on Dec 7: still Dec 6 in Los Angeles, already Dec 7 in Tokyo.
INSTANT = datetime(2026, 12, 7, 6, 30, tzinfo=timezone.utc)


class FixedClock(datetime):
    @classmethod
    def now(cls, tz: Any = None) -> datetime:  # type: ignore[override]
        return INSTANT.astimezone(tz)


@pytest.fixture(autouse=True)
def fixed_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(timezones, "datetime", FixedClock)


def act_as(workspace: WorkspaceRecord, *, role: str = "admin") -> None:
    app.dependency_overrides[get_current_workspace] = lambda: workspace
    app.dependency_overrides[get_principal] = lambda: Principal(user_id="user_1", org_id=f"org_{workspace.id}",
                                                                org_role=role)


def no_invoices() -> InvoiceService:
    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"items": [], "total_items": 0, "total_pages": 1})

    return InvoiceService(PayPalInvoicesAPI(make_paypal_client(handle)))


def workspace(workspace_id: str, tz: str) -> WorkspaceRecord:
    return WorkspaceRecord(id=workspace_id, name=workspace_id, uses_platform_paypal=False, created_at=utc_now(),
                           timezone=tz, plan="trial", trial_ends_at=trial_end_from_now())


def test_each_workspace_has_its_own_today() -> None:
    app.dependency_overrides[get_invoice_service] = no_invoices
    client = TestClient(app)

    act_as(workspace("ws-la", "America/Los_Angeles"))
    los_angeles = client.get("/api/invoices/analysis").json()
    act_as(workspace("ws-tokyo", "Asia/Tokyo"))
    tokyo = client.get("/api/invoices/analysis").json()

    assert (los_angeles["as_of"], los_angeles["timezone"]) == ("2026-12-06", "America/Los_Angeles")
    assert (tokyo["as_of"], tokyo["timezone"]) == ("2026-12-07", "Asia/Tokyo")


def test_new_workspaces_start_in_the_server_timezone() -> None:
    body = TestClient(app).get("/api/workspace/settings").json()

    assert body == {"name": "Default workspace", "timezone": "America/Los_Angeles", "can_manage": True}


def test_admin_changes_the_timezone(db_sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    client = TestClient(app)

    response = client.put("/api/workspace/settings", json={"timezone": "America/New_York"})

    assert response.status_code == 200
    assert response.json()["timezone"] == "America/New_York"
    assert client.get("/api/workspace/settings").json()["timezone"] == "America/New_York"

    async def load() -> tuple[str, list[AuditEventRecord]]:
        async with db_sessionmaker() as session:
            record = await session.get(WorkspaceRecord, DEFAULT_WORKSPACE_ID)
            events = list((await session.execute(select(AuditEventRecord))).scalars())
            return record.timezone, events

    saved, events = asyncio.run(load())
    assert saved == "America/New_York"
    assert [(event.event_type, event.message) for event in events] == [
        ("workspace_settings_changed", "Timezone changed from America/Los_Angeles to America/New_York.")
    ]


@pytest.mark.parametrize("value", ["Mars/Olympus_Mons", "../../etc/passwd", "", "EST5EDT; DROP TABLE"])
def test_unknown_timezone_is_refused_without_echoing_it(value: str) -> None:
    response = TestClient(app).put("/api/workspace/settings", json={"timezone": value})

    assert response.status_code == 422
    if value:
        assert value not in response.text


def test_only_admins_change_the_timezone(db_sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    async def create() -> None:
        async with db_sessionmaker() as session:
            session.add(workspace("ws-acme", "America/Chicago"))
            await session.commit()

    asyncio.run(create())
    act_as(workspace("ws-acme", "America/Chicago"), role="member")
    client = TestClient(app)

    assert client.get("/api/workspace/settings").json()["can_manage"] is False
    assert client.put("/api/workspace/settings", json={"timezone": "Asia/Tokyo"}).status_code == 403


def test_scheduled_autopilot_uses_each_workspace_timezone(
    monkeypatch: pytest.MonkeyPatch, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    async def create() -> None:
        async with db_sessionmaker() as session:
            tokyo = workspace("ws-tokyo", "Asia/Tokyo")
            tokyo.uses_platform_paypal = True
            session.add(tokyo)
            await session.commit()

    asyncio.run(create())
    runs: dict[str, tuple[Any, str]] = {}

    class FakeAutopilot:
        def __init__(self, session: AsyncSession, invoices: Any, api: Any, llm: Any, today: Any, tz: str,
                     **limits: Any) -> None:
            self.workspace = session.info["workspace_id"]
            self.today, self.tz = today, tz

        async def run(self, trigger: str) -> Any:
            runs[self.workspace] = (self.today.isoformat(), self.tz)
            return type("Result", (), {"summary": "ok"})()

    import app.db.session as db_session
    import app.integrations.paypal.dependencies as paypal_dependencies
    import app.services.autopilot as autopilot

    monkeypatch.setattr(db_session, "get_sessionmaker", lambda: db_sessionmaker)
    monkeypatch.setattr(paypal_dependencies, "get_paypal_client", lambda: object())
    monkeypatch.setattr(autopilot, "AutopilotService", FakeAutopilot)

    asyncio.run(autopilot.run_scheduled_autopilot())

    assert runs == {
        DEFAULT_WORKSPACE_ID: ("2026-12-06", "America/Los_Angeles"),
        "ws-tokyo": ("2026-12-07", "Asia/Tokyo"),
    }
