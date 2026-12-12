"""Plans, the 7-day trial, read-only access and the plan limits (issue #54)."""

import asyncio
from collections.abc import Iterator
from datetime import date, datetime, timedelta, timezone
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.dependencies import get_llm, get_optional_llm
from app.api.auth import Principal, get_principal
from app.api.dependencies import get_open_invoice_limit, get_today, get_workspace_plan
from app.api.workspace import get_current_workspace
from app.core.plans import AGENCY, PRO, TRIAL, TRIAL_DAYS, PlanId, get_plan
from app.db.models import ActionRecord, UsageCounterRecord, WorkspaceRecord
from app.db.tenancy import DEFAULT_WORKSPACE_ID, workspace_info
from app.db.types import utc_now
from app.integrations.paypal.dependencies import get_paypal_client
from app.main import app
from app.schemas.invoices import InvoiceSummary
from app.services import billing
from app.services.billing import (
    AccessStatus,
    UsageService,
    access_status,
    trial_days_left,
    usage_resets_on,
)
from app.services.invoice_analysis import analyze_invoices
from tests.agent_fakes import ScriptedLLM, final_answer, tool_call
from tests.paypal_state_fake import FakeInvoiceBook, invoice_json

NOW = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)
TODAY = date(2026, 11, 20)
WS = "ws-billing"


def workspace_record(**fields: Any) -> WorkspaceRecord:
    values: dict[str, Any] = {
        "id": WS,
        "name": "Billing Co",
        "uses_platform_paypal": True,
        "created_at": utc_now(),
        "timezone": "America/New_York",
        "plan": "trial",
        "trial_ends_at": utc_now() + timedelta(days=TRIAL_DAYS),
    }
    values.update(fields)
    return WorkspaceRecord(**values)


@pytest.fixture
def billing_workspace(db_sessionmaker: async_sessionmaker[AsyncSession]) -> Iterator[None]:
    """A second workspace in the database (usage counters need its row)."""

    async def create() -> None:
        async with db_sessionmaker() as session:
            session.add(workspace_record())
            await session.commit()

    asyncio.run(create())
    yield


def act_as(workspace: WorkspaceRecord, role: str = "admin") -> None:
    app.dependency_overrides[get_current_workspace] = lambda: workspace
    app.dependency_overrides[get_principal] = lambda: Principal(user_id="user_1", org_id=f"org_{workspace.id}",
                                                                org_role=role)


def book() -> FakeInvoiceBook:
    return FakeInvoiceBook(
        [
            invoice_json("INV2-SMAL-0001", "SENT", "2026-11-17", "250.00", "Small Co"),
            invoice_json("INV2-LARG-0001", "SENT", "2026-11-05", "900.00", "Large Co"),
            invoice_json("INV2-DRFT-0001", "DRAFT", "2026-11-30", "300.00", "Draft Co"),
            invoice_json("INV2-LATR-0001", "SENT", "2026-11-30", "400.00", "Later Co"),
        ]
    )


def client_with(invoices: FakeInvoiceBook, llm: Any = None) -> TestClient:
    app.dependency_overrides[get_paypal_client] = invoices.client
    app.dependency_overrides[get_today] = lambda: TODAY
    if llm is not None:
        app.dependency_overrides[get_llm] = lambda: llm
        app.dependency_overrides[get_optional_llm] = lambda: llm
    else:
        app.dependency_overrides[get_optional_llm] = lambda: None
    return TestClient(app)


def set_usage(db_sessionmaker: async_sessionmaker[AsyncSession], workspace_id: str, used: int) -> None:
    async def write() -> None:
        async with db_sessionmaker(info=workspace_info(workspace_id)) as session:
            session.add(UsageCounterRecord(month=billing.usage_month(), ai_actions=used))
            await session.commit()

    asyncio.run(write())


def usage(db_sessionmaker: async_sessionmaker[AsyncSession], workspace_id: str) -> int:
    async def read() -> int:
        async with db_sessionmaker(info=workspace_info(workspace_id)) as session:
            return await UsageService(session).ai_actions_used()

    return asyncio.run(read())


# ---------- Plans ----------


def test_plans_match_the_pricing_decision() -> None:
    assert (PRO.price_monthly_usd, PRO.price_yearly_usd) == (29, 279)
    assert (AGENCY.price_monthly_usd, AGENCY.price_yearly_usd) == (79, 759)
    assert (PRO.max_members, PRO.max_open_invoices, PRO.ai_actions_per_month) == (2, 150, 400)
    assert (AGENCY.max_members, AGENCY.max_open_invoices, AGENCY.ai_actions_per_month) == (5, 1000, 2500)
    assert AGENCY.activity_export and not PRO.activity_export
    # The trial is Pro without the price.
    assert (TRIAL.max_members, TRIAL.max_open_invoices, TRIAL.ai_actions_per_month) == (2, 150, 400)
    assert TRIAL_DAYS == 7


def test_unknown_plan_is_treated_as_the_trial() -> None:
    assert get_plan("platinum") is TRIAL
    assert get_plan(None) is TRIAL
    assert get_plan("agency") is AGENCY


# ---------- Access ----------


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({"plan": "internal", "trial_ends_at": None}, AccessStatus.INTERNAL),
        ({"trial_ends_at": NOW + timedelta(hours=1)}, AccessStatus.TRIALING),
        ({"trial_ends_at": NOW - timedelta(seconds=1)}, AccessStatus.READ_ONLY),
        ({"trial_ends_at": None}, AccessStatus.READ_ONLY),
        ({"plan": "pro", "subscription_status": "active"}, AccessStatus.ACTIVE),
        ({"plan": "agency", "subscription_status": "active", "trial_ends_at": NOW - timedelta(days=30)},
         AccessStatus.ACTIVE),
        ({"plan": "pro", "subscription_status": "past_due", "current_period_end": NOW - timedelta(days=6)},
         AccessStatus.PAST_DUE),
        ({"plan": "pro", "subscription_status": "past_due", "current_period_end": NOW - timedelta(days=8)},
         AccessStatus.READ_ONLY),
        ({"plan": "pro", "subscription_status": "cancelled", "current_period_end": NOW + timedelta(days=3)},
         AccessStatus.CANCELLING),
        ({"plan": "pro", "subscription_status": "cancelled", "current_period_end": NOW - timedelta(days=1),
          "trial_ends_at": NOW + timedelta(days=3)}, AccessStatus.READ_ONLY),
        ({"plan": "pro", "subscription_status": "suspended"}, AccessStatus.READ_ONLY),
        ({"plan": "agency", "subscription_status": "expired"}, AccessStatus.READ_ONLY),
    ],
)
def test_access_status(fields: dict[str, Any], expected: AccessStatus) -> None:
    assert access_status(workspace_record(**fields), NOW) is expected


def test_trial_days_left_rounds_up() -> None:
    assert trial_days_left(workspace_record(trial_ends_at=NOW + timedelta(days=6, hours=1)), NOW) == 7
    assert trial_days_left(workspace_record(trial_ends_at=NOW + timedelta(minutes=5)), NOW) == 1
    assert trial_days_left(workspace_record(trial_ends_at=NOW - timedelta(minutes=5)), NOW) is None
    assert trial_days_left(workspace_record(plan="internal"), NOW) is None


def test_new_workspaces_start_a_seven_day_trial(db_sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    async def create() -> WorkspaceRecord:
        async with db_sessionmaker() as session:
            session.add(WorkspaceRecord(id="ws-new", name="New", uses_platform_paypal=False, created_at=utc_now()))
            await session.commit()
            record = await session.get(WorkspaceRecord, "ws-new")
            assert record is not None
            return record

    before = utc_now()
    record = asyncio.run(create())

    assert record.plan == "trial"
    assert record.trial_ends_at is not None
    assert before + timedelta(days=7) - timedelta(minutes=1) < record.trial_ends_at < utc_now() + timedelta(days=7)
    assert access_status(record) is AccessStatus.TRIALING


def test_default_workspace_is_internal_and_unlimited() -> None:
    body = TestClient(app).get("/api/billing").json()

    assert body["plan"] == "internal"
    assert body["status"] == "internal"
    assert body["has_access"] is True
    assert body["limits"] == {
        "max_members": None, "max_open_invoices": None, "ai_actions_per_month": None, "activity_export": True
    }
    assert [plan["id"] for plan in body["plans"]] == ["pro", "agency"]
    assert body["plans"][0]["price_monthly_usd"] == 29
    assert body["plans"][1]["price_yearly_usd"] == 759


def test_billing_shows_the_trial_and_usage(
    billing_workspace: None, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    set_usage(db_sessionmaker, WS, 12)
    act_as(workspace_record(trial_ends_at=utc_now() + timedelta(days=2, hours=3)), role="member")

    body = TestClient(app).get("/api/billing").json()

    assert body["plan"] == "trial"
    assert body["status"] == "trialing"
    assert body["trial_days_left"] == 3
    assert body["limits"]["max_open_invoices"] == 150
    assert body["usage"]["ai_actions_used"] == 12
    assert body["usage"]["ai_actions_limit"] == 400
    assert body["usage"]["ai_actions_reset_on"] == usage_resets_on().isoformat()


# ---------- Read-only ----------


def test_read_only_workspace_keeps_its_data_but_stops_working(billing_workspace: None) -> None:
    client = client_with(book(), ScriptedLLM([final_answer("never used")]))
    act_as(workspace_record(trial_ends_at=utc_now() - timedelta(minutes=1)))
    action_id = "00000000-0000-0000-0000-000000000000"

    blocked = [
        client.post("/api/agent/runs", json={"message": "Check my invoices"}),
        client.post("/api/autopilot/run"),
        client.post(f"/api/actions/{action_id}/approve", json={"parameters_hash": "x" * 64}),
        client.post(f"/api/actions/{action_id}/revise", json={"message_to_client": "Hello there"}),
        client.post(f"/api/actions/{action_id}/redraft", json={"tone": "friendly", "language": "en"}),
        client.post(f"/api/actions/{action_id}/execute"),
        client.post("/api/payments/check"),
    ]
    for response in blocked:
        assert response.status_code == 402, response.request.url
        error = response.json()["error"]
        assert error["code"] == "subscription_required"
        assert "trial has ended" in error["message"]
        assert error["details"] == {"status": "read_only"}

    for path in ("/api/billing", "/api/actions", "/api/invoices/analysis", "/api/audit", "/api/autopilot/settings"):
        assert client.get(path).status_code == 200, path
    assert client.get("/api/billing").json()["has_access"] is False


def test_lapsed_subscription_gets_its_own_message(billing_workspace: None) -> None:
    client = client_with(book())
    act_as(workspace_record(plan="pro", subscription_status="suspended"))

    error = client.post("/api/autopilot/run").json()["error"]

    assert error["code"] == "subscription_required"
    assert "subscription is not active" in error["message"]


# ---------- AI actions ----------


def test_agent_run_counts_one_ai_action(db_sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    client = client_with(book(), ScriptedLLM([tool_call("get_invoice_analysis", {}), final_answer("Done")]))

    assert client.post("/api/agent/runs", json={"message": "Check my invoices"}).status_code == 200

    assert usage(db_sessionmaker, DEFAULT_WORKSPACE_ID) == 1  # Counted even on the unlimited internal plan.


def test_ai_limit_returns_402_with_the_reset_date(
    billing_workspace: None, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    set_usage(db_sessionmaker, WS, 400)
    client = client_with(book(), ScriptedLLM([final_answer("never used")]))
    act_as(workspace_record())

    response = client.post("/api/agent/runs", json={"message": "Check my invoices"})

    assert response.status_code == 402
    error = response.json()["error"]
    assert error["code"] == "plan_limit_reached"
    assert error["details"] == {
        "limit": "ai_actions_per_month",
        "plan": "trial",
        "allowed": 400,
        "used": 400,
        "resets_on": usage_resets_on().isoformat(),
    }
    redraft = client.post(
        "/api/actions/00000000-0000-0000-0000-000000000000/redraft", json={"tone": "firm", "language": "en"}
    )
    assert redraft.json()["error"]["code"] == "plan_limit_reached"
    assert usage(db_sessionmaker, WS) == 400


def test_autopilot_switches_to_templates_when_ai_actions_run_out(
    billing_workspace: None, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    set_usage(db_sessionmaker, WS, 399)  # One AI action left.
    client = client_with(book(), ScriptedLLM([final_answer(f"AI drafted message {index}") for index in range(3)]))
    act_as(workspace_record())

    run = client.post("/api/autopilot/run").json()

    messages = [proposal["action"]["message_to_client"] for proposal in run["proposals"]]
    assert len(messages) == 3
    assert sum(message.startswith("AI drafted message") for message in messages) == 1
    assert run["llm_fallback_used"] is True
    assert usage(db_sessionmaker, WS) == 400


def test_usage_is_per_workspace_and_per_month(
    billing_workspace: None, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    january = datetime(2027, 1, 3, tzinfo=timezone.utc)

    async def count() -> tuple[int, int, int]:
        async with db_sessionmaker(info=workspace_info(WS)) as session:
            usage_service = UsageService(session)
            await usage_service.add_ai_actions(2, NOW)
            await usage_service.add_ai_actions(3, NOW)
            await usage_service.add_ai_actions(1, january)
            await session.commit()
        async with db_sessionmaker(info=workspace_info(DEFAULT_WORKSPACE_ID)) as session:
            await UsageService(session).add_ai_actions(7, NOW)
            await session.commit()
        async with db_sessionmaker(info=workspace_info(WS)) as session:
            usage_service = UsageService(session)
            return (
                await usage_service.ai_actions_used(NOW),
                await usage_service.ai_actions_used(january),
                await usage_service.ai_actions_used(datetime(2027, 2, 1, tzinfo=timezone.utc)),
            )

    assert asyncio.run(count()) == (5, 1, 0)
    assert usage_resets_on(NOW) == date(2027, 1, 1)
    assert usage_resets_on(january) == date(2027, 2, 1)


# ---------- Open invoices ----------


def summary(invoice_id: str, status: str, due: str | None) -> InvoiceSummary:
    return InvoiceSummary(
        id=invoice_id,
        status=status,
        due_date=date.fromisoformat(due) if due else None,
        total_amount="100.00",
        currency_code="USD",
    )


def test_open_invoice_limit_keeps_the_invoices_due_first() -> None:
    invoices = [
        summary("OPEN-LATE", "SENT", "2026-12-30"),
        summary("OPEN-EARLY", "SENT", "2026-11-01"),
        summary("OPEN-NO-DUE", "SENT", None),
        summary("OPEN-MID", "UNPAID", "2026-11-25"),
        summary("DRAFT", "DRAFT", "2026-12-01"),
        summary("PAID", "PAID", "2026-10-01"),
    ]

    analysis = analyze_invoices(invoices, today=TODAY, timezone="UTC", open_invoice_limit=2)

    assert {item.invoice.id for item in analysis.invoices} == {"OPEN-EARLY", "OPEN-MID", "DRAFT", "PAID"}
    assert analysis.open_invoice_limit == 2
    assert analysis.unwatched_open_invoices == 2
    assert analysis.summary.open_count == 2
    unlimited = analyze_invoices(invoices, today=TODAY, timezone="UTC")
    assert len(unlimited.invoices) == 6
    assert unlimited.unwatched_open_invoices == 0


def test_analysis_route_applies_the_plan_limit() -> None:
    client = client_with(book())
    app.dependency_overrides[get_open_invoice_limit] = lambda: 1

    body = client.get("/api/invoices/analysis").json()

    assert body["open_invoice_limit"] == 1
    assert body["unwatched_open_invoices"] == 2
    assert [item["invoice"]["id"] for item in body["invoices"] if item["collection_state"] == "overdue"] == [
        "INV2-LARG-0001"
    ]


def test_open_invoice_limit_comes_from_the_plan() -> None:
    assert get_open_invoice_limit(get_workspace_plan(workspace_record())) == 150
    assert get_open_invoice_limit(get_workspace_plan(workspace_record(plan="agency"))) == 1000
    assert get_open_invoice_limit(get_workspace_plan(workspace_record(plan="internal"))) is None


def test_agent_only_works_with_watched_invoices(db_sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    llm = ScriptedLLM(
        [
            tool_call("get_invoice_analysis", {}),
            tool_call("propose_action", {"invoice_id": "INV2-SMAL-0001", "action_type": "send_reminder",
                                         "reason": "Overdue", "message_to_client": "Hi, a reminder."},
                      call_id="call_2"),
            final_answer("Done"),
        ]
    )
    client = client_with(book(), llm)
    app.dependency_overrides[get_open_invoice_limit] = lambda: 1  # Only the oldest overdue invoice is watched.

    body = client.post("/api/agent/runs", json={"message": "Remind Small Co"}).json()

    assert body["proposed_actions"] == []

    async def actions() -> list[ActionRecord]:
        async with db_sessionmaker() as session:
            return list((await session.execute(select(ActionRecord))).scalars())

    assert asyncio.run(actions()) == []


# ---------- Background jobs ----------


def test_scheduled_autopilot_skips_read_only_workspaces(
    monkeypatch: pytest.MonkeyPatch, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    async def create() -> None:
        async with db_sessionmaker() as session:
            session.add(workspace_record(id="ws-trial", uses_platform_paypal=True))
            session.add(workspace_record(id="ws-ended", trial_ends_at=utc_now() - timedelta(days=1)))
            await session.commit()

    asyncio.run(create())
    runs: dict[str, Any] = {}

    class FakeAutopilot:
        def __init__(self, session: AsyncSession, *args: Any, **limits: Any) -> None:
            self.workspace = session.info["workspace_id"]
            self.limits = limits

        async def run(self, trigger: str) -> Any:
            runs[self.workspace] = self.limits
            return type("Result", (), {"summary": "ok"})()

    async def clients() -> dict[str, Any]:
        return {DEFAULT_WORKSPACE_ID: object(), "ws-trial": object(), "ws-ended": object()}

    import app.db.session as db_session
    from app.services import autopilot, paypal_connections

    monkeypatch.setattr(db_session, "get_sessionmaker", lambda: db_sessionmaker)
    monkeypatch.setattr(paypal_connections, "workspace_paypal_clients", clients)
    monkeypatch.setattr(autopilot, "AutopilotService", FakeAutopilot)
    monkeypatch.setattr(autopilot, "PayPalInvoicesAPI", lambda client: client)

    asyncio.run(autopilot.run_scheduled_autopilot())

    assert runs == {
        DEFAULT_WORKSPACE_ID: {"open_invoice_limit": None, "ai_actions_left": None},
        "ws-trial": {"open_invoice_limit": 150, "ai_actions_left": 400},
    }


def test_workspace_ids_with_access(
    monkeypatch: pytest.MonkeyPatch, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    async def create() -> None:
        async with db_sessionmaker() as session:
            session.add(workspace_record(id="ws-trial"))
            session.add(workspace_record(id="ws-ended", trial_ends_at=utc_now() - timedelta(days=1)))
            session.add(workspace_record(id="ws-paid", plan=PlanId.PRO.value, subscription_status="active"))
            await session.commit()

    asyncio.run(create())
    import app.db.session as db_session

    monkeypatch.setattr(db_session, "get_sessionmaker", lambda: db_sessionmaker)

    assert asyncio.run(billing.workspace_ids_with_access()) == {DEFAULT_WORKSPACE_ID, "ws-trial", "ws-paid"}


def test_errors_without_details_keep_their_shape() -> None:
    error = TestClient(app).get("/api/actions/00000000-0000-0000-0000-000000000000").json()["error"]

    assert set(error) == {"code", "message", "paypal_debug_id"}
