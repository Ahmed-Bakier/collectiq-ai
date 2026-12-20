"""Which workspace the current request works in.

A workspace is a Clerk organization. The first request from a new organization
creates its workspace. The organization named in CLERK_DEFAULT_WORKSPACE_ORG_ID
takes over the default workspace (the data and PayPal app from before sign-in).
"""

import re
import uuid
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import BackgroundTasks, Depends, Request
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import Principal, get_principal
from app.core.config import get_settings
from app.core.exceptions import (
    DemoExpiredError,
    ForbiddenError,
    NotFoundError,
    NotInDemoError,
    PayPalNotConnectedError,
    WorkspaceRequiredError,
)
from app.db.models import PayPalConnectionRecord, WorkspaceRecord
from app.db.session import get_all_workspaces_session, get_directory_session, workspace_session
from app.db.tenancy import DEFAULT_WORKSPACE_ID
from app.db.types import utc_now
from app.integrations.paypal.invoices import PayPalInvoicesAPI
from app.services.demo import DEMO_WORKSPACE_ID, is_blocked_for_demo, record_demo_activity
from app.services.demo_reset import claim_reset, demo_day, run_demo_reset
from app.integrations.paypal.client import PayPalClient
from app.integrations.paypal.dependencies import get_paypal_client, get_paypal_client_factory
from app.services.paypal_connections import PayPalClientFactory, PayPalConnectionService

NOT_IN_DEMO = "Not available in the demo. Join the waitlist to use this with your own PayPal account."


async def get_current_workspace(
    request: Request,
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_directory_session)],
    background_tasks: BackgroundTasks,
    platform_client: Annotated[PayPalClient, Depends(get_paypal_client)],
) -> WorkspaceRecord:
    """FastAPI dependency: the signed-in user's active workspace (created on first use)."""
    if principal.demo_request_id is not None:
        workspace = await _demo_workspace(request, session, principal.demo_request_id)
        await _start_daily_demo_reset(session, workspace, background_tasks, platform_client)
        return workspace
    if principal.local_only:
        workspace = await session.get(WorkspaceRecord, DEFAULT_WORKSPACE_ID)
        assert workspace is not None, "The default workspace is created by the migrations."
        return workspace
    if not principal.org_id:
        raise WorkspaceRequiredError("Select or create a workspace to continue.")

    if principal.org_id == get_settings().clerk_default_workspace_org_id.strip():
        default = await _claim_default_workspace(session, principal.org_id)
        if default is not None:
            return default

    workspace = await _find(session, principal.org_id)
    if workspace is not None:
        return workspace

    session.add(
        WorkspaceRecord(
            id=str(uuid.uuid4()),
            name=principal.org_slug or "My workspace",
            clerk_org_id=principal.org_id,
            uses_platform_paypal=False,
            created_at=utc_now(),
        )
    )
    try:
        await session.commit()
    except IntegrityError:
        # Two first requests from the same organization at once: the other one created it.
        await session.rollback()
    workspace = await _find(session, principal.org_id)
    assert workspace is not None
    return workspace


async def _demo_workspace(request: Request, session: AsyncSession, demo_request_id: int) -> WorkspaceRecord:
    """The shared demo workspace, after counting the visitor's request."""
    if is_blocked_for_demo(request.method, request.url.path):
        raise NotInDemoError(NOT_IN_DEMO)
    if not await record_demo_activity(session, demo_request_id, request.url.path, utc_now()):
        # The demo request was deleted (e.g. on the visitor's request): the link stops working.
        raise DemoExpiredError("Your demo link has expired. Request a new one on the Owlvoice website.")
    workspace = await session.get(WorkspaceRecord, DEMO_WORKSPACE_ID)
    assert workspace is not None, "The default workspace is created by the migrations."
    return workspace


async def _start_daily_demo_reset(
    session: AsyncSession,
    workspace: WorkspaceRecord,
    background_tasks: BackgroundTasks,
    platform_client: PayPalClient,
) -> None:
    """The first demo visit of the day resets the demo workspace, after the response is sent."""
    settings = get_settings()
    if not settings.demo_daily_reset:
        return
    now = utc_now()
    engine = session.bind
    reset_id = await claim_reset(engine, demo_day(now, workspace.timezone), now)
    if reset_id is None:
        return  # Already reset (or resetting) today.
    background_tasks.add_task(
        run_demo_reset, engine, reset_id, PayPalInvoicesAPI(platform_client), settings.paypal_sandbox_invoicer_email
    )


async def _claim_default_workspace(session: AsyncSession, clerk_org_id: str) -> WorkspaceRecord | None:
    """The default workspace for the configured organization, unless another organization owns it."""
    default = await session.get(WorkspaceRecord, DEFAULT_WORKSPACE_ID)
    if default is None or default.clerk_org_id not in (None, clerk_org_id):
        return None
    if default.clerk_org_id is None:
        # The organization may already have an (empty) workspace from signing in before
        # CLERK_DEFAULT_WORKSPACE_ORG_ID was set: unlink it, so the setting wins.
        earlier = await _find(session, clerk_org_id)
        if earlier is not None:
            earlier.clerk_org_id = None
            await session.flush()
        default.clerk_org_id = clerk_org_id
        await session.commit()
    return default


async def _find(session: AsyncSession, clerk_org_id: str) -> WorkspaceRecord | None:
    result = await session.execute(select(WorkspaceRecord).where(WorkspaceRecord.clerk_org_id == clerk_org_id))
    return result.scalar_one_or_none()


def get_workspace_id(workspace: Annotated[WorkspaceRecord, Depends(get_current_workspace)]) -> str:
    """FastAPI dependency: the current workspace's ID."""
    return workspace.id


async def get_session(workspace_id: Annotated[str, Depends(get_workspace_id)]) -> AsyncIterator[AsyncSession]:
    """FastAPI dependency: one session per request, bound to the signed-in user's workspace."""
    async with workspace_session(workspace_id) as session:
        yield session


async def get_default_workspace_session() -> AsyncIterator[AsyncSession]:
    """A session in the default workspace, for requests without a user (PayPal webhooks).

    The default workspace is the only one using the PayPal app in the environment,
    so PayPal events for that app belong to it.
    """
    async with workspace_session(DEFAULT_WORKSPACE_ID) as session:
        yield session


# Webhook keys are created by new_webhook_key() (43 URL-safe characters); anything else is not one.
WEBHOOK_KEY_PATTERN = re.compile(r"[A-Za-z0-9_-]{32,64}")


async def get_webhook_connection(
    webhook_key: str,
    session: Annotated[AsyncSession, Depends(get_all_workspaces_session)],
) -> PayPalConnectionRecord:
    """FastAPI dependency: the PayPal connection a workspace webhook URL belongs to.

    The same answer for a malformed and an unknown key, so the URL reveals nothing.
    """
    if WEBHOOK_KEY_PATTERN.fullmatch(webhook_key):
        result = await session.execute(
            select(PayPalConnectionRecord).where(PayPalConnectionRecord.webhook_key == webhook_key)
        )
        connection = result.scalar_one_or_none()
        if connection is not None:
            return connection
    raise NotFoundError("Unknown webhook URL.")


def get_webhook_workspace_id(
    connection: Annotated[PayPalConnectionRecord, Depends(get_webhook_connection)],
) -> str:
    """FastAPI dependency: the workspace a webhook URL belongs to."""
    return connection.workspace_id


async def get_webhook_session(
    workspace_id: Annotated[str, Depends(get_webhook_workspace_id)],
) -> AsyncIterator[AsyncSession]:
    """A session in the workspace a webhook URL belongs to (webhooks have no signed-in user)."""
    async with workspace_session(workspace_id) as session:
        yield session


ADMIN_ROLES = frozenset({"admin", "org:admin"})  # Clerk v2 tokens use "admin", v1 "org:admin".


def require_workspace_admin(principal: Annotated[Principal, Depends(get_principal)]) -> Principal:
    """FastAPI dependency: only workspace admins may change workspace-wide connections."""
    if principal.is_demo:
        raise NotInDemoError(NOT_IN_DEMO)
    if principal.local_only or principal.org_role in ADMIN_ROLES:
        return principal
    raise ForbiddenError("Only workspace admins can change this.")


async def get_workspace_paypal_client(
    workspace: Annotated[WorkspaceRecord, Depends(get_current_workspace)],
    session: Annotated[AsyncSession, Depends(get_session)],
    platform_client: Annotated[PayPalClient, Depends(get_paypal_client)],
    client_factory: Annotated[PayPalClientFactory, Depends(get_paypal_client_factory)],
) -> PayPalClient:
    """FastAPI dependency: the PayPal client for the current workspace.

    The workspace's own connected PayPal app comes first. Without one, only the default
    workspace may use the PayPal app configured on the server.
    """
    connection = await PayPalConnectionService(session).get()
    if connection is not None:
        return client_factory(workspace.id, connection)
    if workspace.uses_platform_paypal:
        return platform_client
    raise PayPalNotConnectedError("Connect your PayPal account to continue.")
