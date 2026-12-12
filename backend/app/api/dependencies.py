"""Shared FastAPI dependencies for API routes."""

from datetime import date
from typing import Annotated

from fastapi import BackgroundTasks, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.workspace import get_current_workspace, get_session, get_workspace_paypal_client
from app.core.config import get_settings
from app.core.plans import Plan, get_plan
from app.core.timezones import today_in
from app.db.models import WorkspaceRecord
from app.integrations.paypal.client import PayPalClient
from app.integrations.paypal.invoices import PayPalInvoicesAPI
from app.services.billing import AIAllowance, ai_allowance, has_access, require_access, require_ai_remaining
from app.services.invoices import InvoiceService
from app.services.payment_check import (
    PaymentCheckRunner,
    check_workspace,
    claim_background_check,
    is_stale,
    run_background_check,
)


def get_invoice_service(
    client: Annotated[PayPalClient, Depends(get_workspace_paypal_client)],
) -> InvoiceService:
    return InvoiceService(PayPalInvoicesAPI(client))


def get_workspace_timezone(workspace: Annotated[WorkspaceRecord, Depends(get_current_workspace)]) -> str:
    """The timezone that defines "today" for the current workspace."""
    return workspace.timezone or get_settings().business_timezone


def get_today(timezone: Annotated[str, Depends(get_workspace_timezone)]) -> date:
    """Today's date in the current workspace's timezone (overridden in tests)."""
    return today_in(timezone)


def get_payment_check_runner() -> PaymentCheckRunner:
    """How a background payment check runs (overridden in tests)."""
    return check_workspace


def refresh_payments_if_stale(
    background: BackgroundTasks,
    workspace: Annotated[WorkspaceRecord, Depends(get_current_workspace)],
    service: Annotated[InvoiceService, Depends(get_invoice_service)],
    runner: Annotated[PaymentCheckRunner, Depends(get_payment_check_runner)],
) -> None:
    """Start a payment check after the response when the workspace was not checked recently.

    Free hosting sleeps when idle, so the scheduler alone may miss hours: opening the
    workspace catches up without slowing the page down.
    """
    interval = get_settings().payment_check_interval_minutes
    if not has_access(workspace):
        return
    if interval > 0 and is_stale(workspace.payment_checked_at, interval) and claim_background_check(workspace.id):
        background.add_task(run_background_check, runner, workspace.id, service.api)


# ---------- Plans and limits ----------

def get_workspace_plan(workspace: Annotated[WorkspaceRecord, Depends(get_current_workspace)]) -> Plan:
    """The current workspace's plan (its limits come from app/core/plans.py)."""
    return get_plan(workspace.plan)


def get_open_invoice_limit(plan: Annotated[Plan, Depends(get_workspace_plan)]) -> int | None:
    """How many open invoices the analysis, the agent and the autopilot work with (None: all)."""
    return plan.max_open_invoices


def require_subscription(workspace: Annotated[WorkspaceRecord, Depends(get_current_workspace)]) -> None:
    """FastAPI dependency: 402 subscription_required when the workspace is read-only."""
    require_access(workspace)


async def get_ai_allowance(
    plan: Annotated[Plan, Depends(get_workspace_plan)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> AIAllowance:
    """This month's AI actions: the plan's limit, what was used and what is left."""
    return await ai_allowance(session, plan)


def require_ai_allowance(
    _: Annotated[None, Depends(require_subscription)],
    plan: Annotated[Plan, Depends(get_workspace_plan)],
    allowance: Annotated[AIAllowance, Depends(get_ai_allowance)],
) -> AIAllowance:
    """FastAPI dependency for endpoints that call the AI: access first, then AI actions left.

    The endpoint counts what it used with UsageService once the AI has answered.
    """
    require_ai_remaining(plan, allowance)
    return allowance
