"""Daily reset of the shared demo workspace (issue #76)."""

import asyncio
import uuid
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.api import rate_limit
from app.api import workspace as workspace_module
from app.core.config import get_settings
from app.db.models import ActionRecord, AgentRunRecord, AuditEventRecord, DemoResetRecord, WorkspaceRecord
from app.db.tenancy import DEFAULT_WORKSPACE_ID, workspace_info
from app.integrations.paypal.exceptions import PayPalAPIError
from app.integrations.paypal.schemas import PayPalInvoice, PayPalInvoiceList
from app.main import app
from app.services import demo_reset
from app.services.demo_reset import claim_reset, demo_day, run_demo_reset

SECRET = "test-demo-secret-0123456789-abcdefghijklmnop"
BASELINE = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
OTHER = "ws-other"


@pytest.fixture(autouse=True)
def demo_on(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("DEMO_TOKEN_SECRET", SECRET)
    get_settings.cache_clear()
    rate_limit.reset()
    yield
    rate_limit.reset()
    get_settings.cache_clear()


def engine_of(db_sessionmaker: async_sessionmaker[AsyncSession]) -> AsyncEngine:
    return db_sessionmaker.kw["bind"]


# ---------- Test data ----------


def add_activity(db_sessionmaker: async_sessionmaker[AsyncSession], workspace_id: str, at: datetime, label: str) -> None:
    """One AI run with one proposal, and one Activity Log entry, created at `at`."""

    async def add() -> None:
        async with db_sessionmaker(info=workspace_info(workspace_id)) as session:
            run_id = str(uuid.uuid4())
            session.add(
                AgentRunRecord(id=run_id, user_message=label, summary="", status="completed", model="m", created_at=at)
            )
            await session.flush()
            session.add(
                ActionRecord(
                    id=str(uuid.uuid4()),
                    run_id=run_id,
                    action_type="send_reminder",
                    invoice_id="INV2-TEST-0001",
                    reason=label,
                    parameters={},
                    parameters_hash="x" * 64,
                    created_at=at,
                    expires_at=at + timedelta(days=1),
                )
            )
            session.add(AuditEventRecord(created_at=at, event_type="test", actor="user", message=label, details={}))
            await session.commit()

    asyncio.run(add())


def add_other_workspace(db_sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    async def add() -> None:
        async with db_sessionmaker.__class__(engine_of(db_sessionmaker))() as session:
            session.add(WorkspaceRecord(id=OTHER, name="Other", uses_platform_paypal=False))
            await session.commit()

    asyncio.run(add())


def labels(db_sessionmaker: async_sessionmaker[AsyncSession], workspace_id: str) -> dict[str, list[str]]:
    async def load() -> dict[str, list[str]]:
        async with db_sessionmaker(info=workspace_info(workspace_id)) as session:
            runs = (await session.execute(select(AgentRunRecord.user_message).order_by(AgentRunRecord.created_at))).scalars()
            actions = (await session.execute(select(ActionRecord.reason).order_by(ActionRecord.created_at))).scalars()
            events = (await session.execute(select(AuditEventRecord.message).order_by(AuditEventRecord.created_at))).scalars()
            return {"runs": list(runs), "actions": list(actions), "events": list(events)}

    return asyncio.run(load())


def resets(db_sessionmaker: async_sessionmaker[AsyncSession]) -> list[DemoResetRecord]:
    async def load() -> list[DemoResetRecord]:
        async with db_sessionmaker.__class__(engine_of(db_sessionmaker))() as session:
            return list((await session.execute(select(DemoResetRecord).order_by(DemoResetRecord.id))).scalars())

    return asyncio.run(load())


class FakeInvoices:
    """The two PayPal Invoicing calls the reset makes."""

    def __init__(self, statuses: list[str], fail: bool = False) -> None:
        self.statuses = statuses
        self.fail = fail
        self.created: list[dict[str, Any]] = []

    async def list_invoices(self, page: int = 1, page_size: int = 20) -> PayPalInvoiceList:
        if self.fail:
            raise PayPalAPIError(500, "PayPal is down.")
        items = [PayPalInvoice(id=f"INV2-{n:04d}", status=status) for n, status in enumerate(self.statuses)]
        return PayPalInvoiceList(items=items[(page - 1) * page_size : page * page_size])

    async def create_draft_invoice(self, invoice: dict[str, Any], request_id: str) -> str:
        self.created.append(invoice)
        return "INV2-NEW-DRAFT"


def reset_now(db_sessionmaker: async_sessionmaker[AsyncSession], invoices: Any, email: str | None = "me@example.com") -> Any:
    async def go() -> Any:
        engine = engine_of(db_sessionmaker)
        first = await claim_reset(engine, "2026-12-01", BASELINE)  # The baseline: the first reset.
        assert first is not None
        reset_id = await claim_reset(engine, "2026-12-17", datetime.now(timezone.utc))
        assert reset_id is not None
        return await run_demo_reset(engine, reset_id, invoices, email)

    return asyncio.run(go())


# ---------- Clearing the demo workspace ----------


def test_reset_clears_only_what_came_after_the_baseline_in_the_demo_workspace(
    db_sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    add_other_workspace(db_sessionmaker)
    add_activity(db_sessionmaker, DEFAULT_WORKSPACE_ID, BASELINE - timedelta(days=30), "owner history")
    add_activity(db_sessionmaker, DEFAULT_WORKSPACE_ID, BASELINE + timedelta(days=2), "visitor 1")
    add_activity(db_sessionmaker, DEFAULT_WORKSPACE_ID, BASELINE + timedelta(days=15), "visitor 2")
    add_activity(db_sessionmaker, OTHER, BASELINE + timedelta(days=2), "other business")

    result = reset_now(db_sessionmaker, FakeInvoices(["DRAFT"]))

    assert (result.runs, result.actions, result.audit_events, result.draft) == (2, 2, 2, "kept")
    owner = {"runs": ["owner history"], "actions": ["owner history"], "events": ["owner history"]}
    assert labels(db_sessionmaker, DEFAULT_WORKSPACE_ID) == owner
    other = {"runs": ["other business"], "actions": ["other business"], "events": ["other business"]}
    assert labels(db_sessionmaker, OTHER) == other  # Never touches another workspace.
    record = resets(db_sessionmaker)[-1]
    assert record.status == "done" and record.finished_at is not None
    assert record.summary == "Cleared 2 AI runs, 2 proposals, 2 Activity Log entries; draft invoice kept."


def test_the_first_reset_clears_nothing(db_sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    add_activity(db_sessionmaker, DEFAULT_WORKSPACE_ID, datetime.now(timezone.utc) - timedelta(minutes=5), "before demo")

    async def go() -> Any:
        engine = engine_of(db_sessionmaker)
        reset_id = await claim_reset(engine, "2026-12-17", datetime.now(timezone.utc))
        return await run_demo_reset(engine, reset_id, None, None)  # type: ignore[arg-type]

    result = asyncio.run(go())

    assert (result.runs, result.actions, result.audit_events, result.draft) == (0, 0, 0, "skipped")
    assert labels(db_sessionmaker, DEFAULT_WORKSPACE_ID)["runs"] == ["before demo"]


# ---------- The draft invoice ----------


def test_a_draft_is_created_when_none_is_waiting(db_sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    invoices = FakeInvoices(["SENT", "PAID", "UNPAID"])

    result = reset_now(db_sessionmaker, invoices)

    assert result.draft == "created"
    [draft] = invoices.created
    assert draft["invoicer"]["email_address"] == "me@example.com"
    assert draft["primary_recipients"][0]["billing_info"]["email_address"].endswith("@example.com")
    assert len(draft["detail"]["invoice_number"]) <= 25
    assert draft["detail"]["payment_term"]["due_date"] > draft["detail"]["invoice_date"]


def test_drafts_on_later_pages_are_found(db_sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    invoices = FakeInvoices(["SENT"] * 150 + ["DRAFT"])

    assert reset_now(db_sessionmaker, invoices).draft == "kept"
    assert invoices.created == []


def test_paypal_errors_do_not_stop_the_reset(db_sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    add_activity(db_sessionmaker, DEFAULT_WORKSPACE_ID, BASELINE + timedelta(days=2), "visitor")

    result = reset_now(db_sessionmaker, FakeInvoices([], fail=True))

    assert (result.actions, result.draft) == (1, "failed")
    assert resets(db_sessionmaker)[-1].status == "done"


def test_without_an_invoicer_email_no_draft_is_made(db_sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    invoices = FakeInvoices([])

    assert reset_now(db_sessionmaker, invoices, email=None).draft == "skipped"
    assert invoices.created == []


def test_a_crash_is_recorded_as_failed(
    db_sessionmaker: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(session: AsyncSession, baseline: datetime) -> tuple[int, int, int]:
        raise RuntimeError("database went away")

    monkeypatch.setattr(demo_reset, "clear_demo_activity", broken)

    assert reset_now(db_sessionmaker, FakeInvoices(["DRAFT"])) is None
    record = resets(db_sessionmaker)[-1]
    assert (record.status, record.summary) == ("failed", "The reset failed; see the server log.")


# ---------- Once a day ----------


def test_a_day_is_claimed_once(db_sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    async def go() -> list[int | None]:
        engine = engine_of(db_sessionmaker)
        now = datetime.now(timezone.utc)
        return [
            await claim_reset(engine, "2026-12-17", now),
            await claim_reset(engine, "2026-12-17", now),
            await claim_reset(engine, "2026-12-18", now),
        ]

    first, again, tomorrow = asyncio.run(go())

    assert first is not None and again is None and tomorrow is not None and tomorrow != first


def test_demo_day_follows_the_workspace_timezone() -> None:
    now = datetime(2026, 12, 18, 5, 0, tzinfo=timezone.utc)  # 9 PM on Dec 17 in Los Angeles.

    assert demo_day(now, "America/Los_Angeles") == "2026-12-17"
    assert demo_day(now, "Europe/Istanbul") == "2026-12-18"
    assert demo_day(now, "Not/AZone") == "2026-12-18"


def test_the_first_demo_visit_of_the_day_starts_one_reset(
    monkeypatch: pytest.MonkeyPatch, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    monkeypatch.setenv("DEMO_DAILY_RESET", "true")
    get_settings.cache_clear()
    started: list[int] = []

    async def fake_reset(engine: AsyncEngine, reset_id: int, invoices: object, email: str | None) -> None:
        started.append(reset_id)

    monkeypatch.setattr(workspace_module, "run_demo_reset", fake_reset)
    clock = {"now": datetime(2026, 12, 17, 18, 0, tzinfo=timezone.utc)}
    monkeypatch.setattr(workspace_module, "utc_now", lambda: clock["now"])
    client = TestClient(app)
    form = {
        "name": "Maya",
        "email": "maya@studio.co",
        "business_type": "agency",
        "monthly_invoices": "1-10",
        "paypal_invoicing": "yes",
    }
    headers = {"Authorization": "Bearer " + client.post("/api/demo-requests", json=form).json()["access_url"].split("#demo=")[1]}

    client.get("/api/audit", headers=headers)
    client.get("/api/billing", headers=headers)
    clock["now"] += timedelta(days=1)
    client.get("/api/audit", headers=headers)

    assert len(started) == 2
    assert [r.day for r in resets(db_sessionmaker)] == ["2026-12-17", "2026-12-18"]  # Los Angeles dates.


def test_clerk_users_never_start_a_reset(
    monkeypatch: pytest.MonkeyPatch, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    monkeypatch.setenv("DEMO_DAILY_RESET", "true")
    get_settings.cache_clear()

    TestClient(app).get("/api/audit")  # Sign-in off: the local developer, not a demo visitor.

    assert resets(db_sessionmaker) == []


def test_reset_can_be_turned_off(monkeypatch: pytest.MonkeyPatch, db_sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    client = TestClient(app)  # DEMO_DAILY_RESET is false in tests by default.
    form = {"name": "M", "email": "m@site.com", "business_type": "other", "monthly_invoices": "51+", "paypal_invoicing": "no"}
    token = client.post("/api/demo-requests", json=form).json()["access_url"].split("#demo=")[1]

    client.get("/api/audit", headers={"Authorization": f"Bearer {token}"})

    assert resets(db_sessionmaker) == []
