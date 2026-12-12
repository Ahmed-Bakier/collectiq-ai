"""Billing: the workspace's plan, trial or subscription, limits and usage, and the plans on offer."""

from datetime import date, datetime
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.api.dependencies import get_ai_allowance, get_workspace_plan
from app.api.workspace import get_current_workspace
from app.core.plans import PAID_PLANS, TRIAL_DAYS, Plan
from app.db.models import WorkspaceRecord
from app.services.billing import AIAllowance, access_status, has_access, trial_days_left

router = APIRouter(prefix="/billing", tags=["billing"])


class PlanLimits(BaseModel):
    # None means no limit.
    max_members: int | None
    max_open_invoices: int | None
    ai_actions_per_month: int | None
    activity_export: bool


class PlanOffer(BaseModel):
    id: str
    name: str
    price_monthly_usd: int
    price_yearly_usd: int
    limits: PlanLimits


class BillingUsage(BaseModel):
    ai_actions_used: int
    ai_actions_limit: int | None
    ai_actions_reset_on: date


class BillingResponse(BaseModel):
    plan: str
    plan_name: str
    # internal, trialing, active, past_due, cancelling or read_only (app/services/billing.py).
    status: str
    has_access: bool
    trial_days: int
    trial_ends_at: datetime | None
    trial_days_left: int | None
    subscription_status: str | None
    billing_interval: str | None
    current_period_end: datetime | None
    limits: PlanLimits
    usage: BillingUsage
    plans: list[PlanOffer]


def _limits(plan: Plan) -> PlanLimits:
    return PlanLimits(
        max_members=plan.max_members,
        max_open_invoices=plan.max_open_invoices,
        ai_actions_per_month=plan.ai_actions_per_month,
        activity_export=plan.activity_export,
    )


@router.get("", response_model=BillingResponse)
async def get_billing(
    workspace: Annotated[WorkspaceRecord, Depends(get_current_workspace)],
    plan: Annotated[Plan, Depends(get_workspace_plan)],
    allowance: Annotated[AIAllowance, Depends(get_ai_allowance)],
) -> BillingResponse:
    """Where the workspace stands with billing (any member; also when read-only)."""
    return BillingResponse(
        plan=plan.id.value,
        plan_name=plan.name,
        status=access_status(workspace).value,
        has_access=has_access(workspace),
        trial_days=TRIAL_DAYS,
        trial_ends_at=workspace.trial_ends_at,
        trial_days_left=trial_days_left(workspace),
        subscription_status=workspace.subscription_status,
        billing_interval=workspace.billing_interval,
        current_period_end=workspace.current_period_end,
        limits=_limits(plan),
        usage=BillingUsage(
            ai_actions_used=allowance.used,
            ai_actions_limit=allowance.limit,
            ai_actions_reset_on=allowance.resets_on,
        ),
        plans=[
            PlanOffer(
                id=offer.id.value,
                name=offer.name,
                price_monthly_usd=offer.price_monthly_usd or 0,
                price_yearly_usd=offer.price_yearly_usd or 0,
                limits=_limits(offer),
            )
            for offer in PAID_PLANS
        ],
    )
