"""Workspace (tenant) isolation.

Every table that holds a workspace's data uses `WorkspaceScoped`. Each database
session carries the current workspace in `session.info`, and two ORM hooks make
isolation automatic:

- every SELECT, UPDATE and DELETE on a workspace-scoped table is filtered to the
  session's workspace;
- every new row is stamped with the session's workspace.

Fail closed: a session without a workspace cannot read or write workspace data.
Only code that must see every workspace (the background scheduler listing
workspaces, migrations) opts in with `ALL_WORKSPACES`.
"""

from typing import Any

from sqlalchemy import ForeignKey, String, event
from sqlalchemy.orm import Mapped, ORMExecuteState, Session, mapped_column, with_loader_criteria

WORKSPACE = "workspace_id"
ALL_WORKSPACES = "all_workspaces"
# The workspace that holds the data created before workspaces existed.
DEFAULT_WORKSPACE_ID = "default"


class WorkspaceScopeError(RuntimeError):
    """Workspace data was accessed without a workspace (a bug, never a user error)."""


class WorkspaceScoped:
    """Mixin for tables whose rows belong to exactly one workspace."""

    workspace_id: Mapped[str] = mapped_column(String(36), ForeignKey("workspaces.id"), index=True)


def workspace_info(workspace_id: str) -> dict[str, Any]:
    """`info` for a session bound to one workspace."""
    return {WORKSPACE: workspace_id}


def _is_scoped(state: ORMExecuteState) -> bool:
    return any(issubclass(mapper.class_, WorkspaceScoped) for mapper in state.all_mappers)


@event.listens_for(Session, "do_orm_execute")
def _filter_to_workspace(state: ORMExecuteState) -> None:
    if not (state.is_select or state.is_update or state.is_delete):
        return
    if state.is_column_load or state.is_relationship_load or not _is_scoped(state):
        return
    if state.session.info.get(ALL_WORKSPACES):
        return
    workspace_id = state.session.info.get(WORKSPACE)
    if workspace_id is None:
        raise WorkspaceScopeError("Workspace data was queried without a workspace.")
    state.statement = state.statement.options(
        with_loader_criteria(
            WorkspaceScoped,
            lambda cls: cls.workspace_id == workspace_id,
            include_aliases=True,
        )
    )


@event.listens_for(Session, "before_flush")
def _stamp_new_rows(session: Session, flush_context: Any, instances: Any) -> None:
    workspace_id = session.info.get(WORKSPACE)
    for obj in session.new:
        if not isinstance(obj, WorkspaceScoped):
            continue
        if obj.workspace_id is None:
            if workspace_id is None:
                raise WorkspaceScopeError(f"New {type(obj).__name__} has no workspace.")
            obj.workspace_id = workspace_id
        elif workspace_id is not None and obj.workspace_id != workspace_id:
            raise WorkspaceScopeError(f"New {type(obj).__name__} belongs to another workspace.")
