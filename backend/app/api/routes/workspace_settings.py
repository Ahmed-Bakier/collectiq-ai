"""The current workspace's settings: its name and the timezone that defines "today"."""

from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import Principal, get_principal
from app.api.workspace import ADMIN_ROLES, get_current_workspace, get_session, require_workspace_admin
from app.core.config import get_settings
from app.core.exceptions import NotFoundError
from app.core.timezones import is_valid_timezone
from app.db.models import WorkspaceRecord
from app.schemas.audit import AuditActor, AuditEventType
from app.services.audit import record_event

router = APIRouter(prefix="/workspace", tags=["workspace"])


class WorkspaceSettingsResponse(BaseModel):
    name: str
    # IANA timezone, e.g. America/New_York.
    timezone: str
    # True when the current user may change the settings (workspace admins).
    can_manage: bool


class WorkspaceSettingsUpdate(BaseModel):
    timezone: str = Field(min_length=1, max_length=64)

    @field_validator("timezone")
    @classmethod
    def _known_timezone(cls, value: str) -> str:
        value = value.strip()
        if not is_valid_timezone(value):
            raise ValueError("Choose a timezone from the list, for example America/New_York.")
        return value


def _response(workspace: WorkspaceRecord, principal: Principal) -> WorkspaceSettingsResponse:
    return WorkspaceSettingsResponse(
        name=workspace.name,
        timezone=workspace.timezone or get_settings().business_timezone,
        can_manage=principal.local_only or principal.org_role in ADMIN_ROLES,
    )


@router.get("/settings", response_model=WorkspaceSettingsResponse)
async def get_workspace_settings(
    workspace: Annotated[WorkspaceRecord, Depends(get_current_workspace)],
    principal: Annotated[Principal, Depends(get_principal)],
) -> WorkspaceSettingsResponse:
    return _response(workspace, principal)


@router.put("/settings", response_model=WorkspaceSettingsResponse)
async def update_workspace_settings(
    body: WorkspaceSettingsUpdate,
    workspace: Annotated[WorkspaceRecord, Depends(get_current_workspace)],
    principal: Annotated[Principal, Depends(require_workspace_admin)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> WorkspaceSettingsResponse:
    """Change the workspace's timezone (admins). Due dates and "days overdue" follow it."""
    # The workspaces table is not workspace-scoped, so the workspace's own session can change it.
    record = await session.get(WorkspaceRecord, workspace.id)
    if record is None:
        raise NotFoundError("Workspace not found.")
    previous = record.timezone
    if previous != body.timezone:
        record.timezone = body.timezone
        record_event(
            session,
            event_type=AuditEventType.WORKSPACE_SETTINGS_CHANGED,
            actor=AuditActor.USER,
            message=f"Timezone changed from {previous} to {body.timezone}.",
            details={"timezone": body.timezone, "previous_timezone": previous, "user": principal.user_id},
        )
        await session.commit()
    return _response(record, principal)
