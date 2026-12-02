"""Which workspace the current request works in.

A workspace is a Clerk organization. The first request from a new organization
creates its workspace. The organization named in CLERK_DEFAULT_WORKSPACE_ORG_ID
takes over the default workspace (the data and PayPal app from before sign-in).
"""

import uuid
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import Principal, get_principal
from app.core.config import get_settings
from app.core.exceptions import PayPalNotConnectedError, WorkspaceRequiredError
from app.db.models import WorkspaceRecord
from app.db.session import get_directory_session, workspace_session
from app.db.tenancy import DEFAULT_WORKSPACE_ID
from app.db.types import utc_now
from app.integrations.paypal.client import PayPalClient
from app.integrations.paypal.dependencies import get_paypal_client


async def get_current_workspace(
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_directory_session)],
) -> WorkspaceRecord:
    """FastAPI dependency: the signed-in user's active workspace (created on first use)."""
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


def get_workspace_paypal_client(
    workspace: Annotated[WorkspaceRecord, Depends(get_current_workspace)],
    client: Annotated[PayPalClient, Depends(get_paypal_client)],
) -> PayPalClient:
    """FastAPI dependency: the PayPal client for the current workspace.

    Until each workspace connects its own PayPal account, only the default
    workspace may use the PayPal app configured on the server.
    """
    if not workspace.uses_platform_paypal:
        raise PayPalNotConnectedError("This workspace has not connected a PayPal account yet.")
    return client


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
