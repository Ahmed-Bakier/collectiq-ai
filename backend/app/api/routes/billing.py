"""Billing: the workspace's plan, trial or subscription, limits and usage, and subscribing.

Subscriptions are PayPal Subscriptions on Owlvoice's own PayPal app (app/services/subscriptions.py).
Only workspace admins subscribe, change plan or cancel; every member can see the page.
"""

from datetime import date, datetime
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import Principal
from app.api.dependencies import get_ai_allowance, get_workspace_plan
from app.api.workspace import (
    get_current_workspace,
    get_session,
    require_workspace_admin,
)
from app.core.plans import (
    PAID_PLANS,
    TRIAL_DAYS,
    BillingInterval,
    Plan,
    PlanId,
    get_plan,
)
from app.db.models import WorkspaceRecord
from app.integrations.paypal.client import PayPalClient
from app.integrations.paypal.dependencies import get_paypal_client
from app.integrations.paypal.subscriptions import PayPalSubscriptionsAPI
from app.services.billing import (
    AIAllowance,
    access_status,
    ai_allowance,
    has_access,
    trial_days_left,
)
from app.services.subscriptions import (
    SubscriptionService,
    configured_plan_ids,
    new_subscription_start,
)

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
    # False until the PayPal plan IDs are set on the server (subscribing is then unavailable).
    can_subscribe: bool
    # When a new subscription would take its first payment (end of the trial or of the paid period);
    # None = right away.
    new_subscription_starts_at: datetime | None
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


def get_subscriptions_api(client: Annotated[PayPalClient, Depends(get_paypal_client)]) -> PayPalSubscriptionsAPI:
    """Owlvoice's own PayPal app, which bills every workspace (overridden in tests)."""
    return PayPalSubscriptionsAPI(client)


def get_subscription_service(
    session: Annotated[AsyncSession, Depends(get_session)],
    api: Annotated[PayPalSubscriptionsAPI, Depends(get_subscriptions_api)],
) -> SubscriptionService:
    return SubscriptionService(session, api)


Admin = Annotated[Principal, Depends(require_workspace_admin)]
Subscriptions = Annotated[SubscriptionService, Depends(get_subscription_service)]


class SubscribeRequest(BaseModel):
    plan: PlanId
    interval: BillingInterval


class SubscribeResponse(BaseModel):
    # Send the admin here to approve the subscription (or the plan change) on PayPal.
    approval_url: str


class SyncRequest(BaseModel):
    # PayPal adds subscription_id to the return URL; empty = re-read the workspace's subscription.
    subscription_id: str | None = Field(default=None, max_length=64)


async def _response(session: AsyncSession, workspace: WorkspaceRecord) -> BillingResponse:
    plan = get_plan(workspace.plan)
    return _billing_response(workspace, plan, await ai_allowance(session, plan))


@router.get("", response_model=BillingResponse)
async def get_billing(
    workspace: Annotated[WorkspaceRecord, Depends(get_current_workspace)],
    plan: Annotated[Plan, Depends(get_workspace_plan)],
    allowance: Annotated[AIAllowance, Depends(get_ai_allowance)],
) -> BillingResponse:
    """Where the workspace stands with billing (any member; also when read-only)."""
    return _billing_response(workspace, plan, allowance)


@router.post("/subscribe", response_model=SubscribeResponse)
async def subscribe(
    body: SubscribeRequest,
    workspace: Annotated[WorkspaceRecord, Depends(get_current_workspace)],
    _: Admin,
    service: Subscriptions,
) -> SubscribeResponse:
    """Subscribe to a plan, or move a paying workspace to another plan (approved on PayPal)."""
    return SubscribeResponse(approval_url=await service.start(workspace.id, body.plan, body.interval))


@router.post("/sync", response_model=BillingResponse)
async def sync_subscription(
    workspace: Annotated[WorkspaceRecord, Depends(get_current_workspace)],
    _: Admin,
    service: Subscriptions,
    session: Annotated[AsyncSession, Depends(get_session)],
    body: SyncRequest | None = None,
) -> BillingResponse:
    """Read the subscription from PayPal and apply it (after returning from PayPal)."""
    record = await service.sync(workspace.id, body.subscription_id if body else None)
    return await _response(session, record)


@router.post("/cancel", response_model=BillingResponse)
async def cancel_subscription(
    workspace: Annotated[WorkspaceRecord, Depends(get_current_workspace)],
    _: Admin,
    service: Subscriptions,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> BillingResponse:
    """Stop renewing; the plan keeps working until the paid period ends."""
    record = await service.cancel(workspace.id)
    return await _response(session, record)


def _billing_response(workspace: WorkspaceRecord, plan: Plan, allowance: AIAllowance) -> BillingResponse:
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
        can_subscribe=len(configured_plan_ids()) == len(PAID_PLANS) * len(BillingInterval),
        new_subscription_starts_at=new_subscription_start(workspace),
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
