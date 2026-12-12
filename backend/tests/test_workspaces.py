"""Workspace isolation: a workspace never sees or changes another workspace's data."""

import asyncio
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.workspace import get_current_workspace
from app.db.models import ActionRecord, AuditEventRecord, WorkspaceRecord
from app.db.models import trial_end_from_now
from app.db.tenancy import WorkspaceScopeError, workspace_info
from app.db.types import utc_now
from app.main import app
from app.services.reminders import last_reminders
from tests.test_persistence import proposing_llm, use_fakes

OTHER = "ws-other"


@pytest.fixture
def other_workspace(db_sessionmaker: async_sessionmaker[AsyncSession]) -> Iterator[str]:
    async def create() -> None:
        async with db_sessionmaker() as session:
            session.add(WorkspaceRecord(id=OTHER, name="Other business", uses_platform_paypal=False,
                                        created_at=utc_now()))
            await session.commit()

    asyncio.run(create())
    yield OTHER


def use_workspace(workspace_id: str, *, uses_platform_paypal: bool = True) -> None:
    """Act as a user of another workspace (PayPal connected, so only isolation is tested)."""
    workspace = WorkspaceRecord(id=workspace_id, name="Other business", uses_platform_paypal=uses_platform_paypal,
                                created_at=utc_now(), plan="trial", trial_ends_at=trial_end_from_now())
    app.dependency_overrides[get_current_workspace] = lambda: workspace


def create_proposal_in_default_workspace() -> tuple[TestClient, dict]:
    use_fakes(proposing_llm())
    client = TestClient(app)
    client.post("/api/agent/runs", json={"message": "Check my invoices"})
    return client, client.get("/api/actions").json()["items"][0]


def test_other_workspace_sees_no_actions_or_audit_events(other_workspace: str) -> None:
    client, action = create_proposal_in_default_workspace()
    assert len(client.get("/api/actions").json()["items"]) == 1

    use_workspace(other_workspace)

    assert client.get("/api/actions").json()["items"] == []
    assert client.get("/api/audit").json()["items"] == []
    assert client.get(f"/api/actions/{action['id']}").status_code == 404
    counts = client.get("/api/safety").json()["counts"]
    assert counts["agent_runs"] == 0
    assert counts["proposals"] == 0


def test_other_workspace_cannot_approve_or_reject(other_workspace: str) -> None:
    client, action = create_proposal_in_default_workspace()

    use_workspace(other_workspace)
    approve = client.post(f"/api/actions/{action['id']}/approve",
                          json={"parameters_hash": action["parameters_hash"]})
    reject = client.post(f"/api/actions/{action['id']}/reject", json={})

    assert approve.status_code == 404
    assert reject.status_code == 404
    app.dependency_overrides.pop(get_current_workspace)
    still_pending = client.get(f"/api/actions/{action['id']}").json()
    assert still_pending["approval_status"] == "pending"


def test_autopilot_settings_are_per_workspace(other_workspace: str) -> None:
    client = TestClient(app)
    client.put("/api/autopilot/settings", json={"auto_approve_max_amount": "120.00"})

    use_workspace(other_workspace)
    other = client.get("/api/autopilot/settings").json()
    client.put("/api/autopilot/settings", json={"enabled": False})

    app.dependency_overrides.pop(get_current_workspace)
    default = client.get("/api/autopilot/settings").json()
    assert other["auto_approve_max_amount"] != "120.00"
    assert default["auto_approve_max_amount"] == "120.00"
    assert default["enabled"] is True


def test_reminder_history_is_per_workspace(
    db_sessionmaker: async_sessionmaker[AsyncSession], other_workspace: str
) -> None:
    async def scenario() -> tuple[dict, dict]:
        async with db_sessionmaker() as session:  # default workspace
            from app.db.models import AgentRunRecord

            session.add(AgentRunRecord(id="run-1", user_message="x", summary="x", status="ok", model="m",
                                       tool_calls=[], created_at=utc_now()))
            session.add(ActionRecord(
                id="act-1", run_id="run-1", action_type="send_reminder", invoice_id="INV2-AAAA-BBBB",
                reason="overdue", parameters={}, parameters_hash="0" * 64, approval_status="approved",
                execution_status="succeeded", verification_status="verified",
                created_at=utc_now(), expires_at=utc_now(), executed_at=utc_now(),
            ))
            await session.commit()
            mine = await last_reminders(session)
        async with db_sessionmaker(info=workspace_info(other_workspace)) as session:
            theirs = await last_reminders(session)
        return mine, theirs

    mine, theirs = asyncio.run(scenario())
    assert "INV2-AAAA-BBBB" in mine
    assert theirs == {}


def test_new_rows_are_stamped_with_the_session_workspace(
    db_sessionmaker: async_sessionmaker[AsyncSession], other_workspace: str
) -> None:
    async def scenario() -> list[str]:
        async with db_sessionmaker(info=workspace_info(other_workspace)) as session:
            session.add(AuditEventRecord(created_at=utc_now(), event_type="test", actor="system",
                                         message="hello", details={}))
            await session.commit()
            return list((await session.execute(select(AuditEventRecord.workspace_id))).scalars())

    assert asyncio.run(scenario()) == [other_workspace]


def test_session_without_workspace_fails_closed(db_sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    async def read_without_workspace() -> None:
        async with db_sessionmaker(info={"workspace_id": None}) as session:
            await session.execute(select(ActionRecord))

    async def write_without_workspace() -> None:
        async with db_sessionmaker(info={"workspace_id": None}) as session:
            session.add(AuditEventRecord(created_at=utc_now(), event_type="test", actor="system",
                                         message="hello", details={}))
            await session.commit()

    with pytest.raises(WorkspaceScopeError):
        asyncio.run(read_without_workspace())
    with pytest.raises(WorkspaceScopeError):
        asyncio.run(write_without_workspace())


def test_workspace_without_paypal_cannot_use_the_platform_paypal_app(other_workspace: str) -> None:
    use_fakes(proposing_llm())
    client = TestClient(app)
    use_workspace(other_workspace, uses_platform_paypal=False)

    for response in (
        client.get("/api/invoices"),
        client.post("/api/agent/runs", json={"message": "Check my invoices"}),
        client.post("/api/autopilot/run"),
    ):
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "paypal_not_connected"
    status = client.get("/api/integrations/paypal/status").json()
    assert status["connected"] is False
    assert status["credentials_configured"] is False
    assert status["workspace_connected"] is False
