"""Billing rules: who has access, what their plan allows, and what they used this month.

Access is decided here only, from the workspace's plan, trial and subscription:

- the internal plan always has access, with no limits;
- a paid plan has access while its subscription is active, during a short grace period
  after a failed renewal, and until the paid period ends after a cancellation;
- otherwise a workspace has access during its trial;
- everything else is read-only: data stays visible, but AI, the autopilot, executing
  actions and the payment check stop until the workspace subscribes.
"""

import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from enum import StrEnum

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import PlanLimitReachedError, SubscriptionRequiredError
from app.core.plans import (
    PAST_DUE_GRACE_DAYS,
    Plan,
    PlanId,
    SubscriptionStatus,
    get_plan,
)
from app.db.models import UsageCounterRecord, WorkspaceRecord
from app.db.types import utc_now


class AccessStatus(StrEnum):
    INTERNAL = "internal"
    TRIALING = "trialing"
    ACTIVE = "active"
    PAST_DUE = "past_due"  # renewal failed, still inside the grace period
    CANCELLING = "cancelling"  # cancelled, the paid period is still running
    READ_ONLY = "read_only"


WITH_ACCESS = frozenset(
    {AccessStatus.INTERNAL, AccessStatus.TRIALING, AccessStatus.ACTIVE, AccessStatus.PAST_DUE, AccessStatus.CANCELLING}
)


def access_status(workspace: WorkspaceRecord, now: datetime | None = None) -> AccessStatus:
    """Where the workspace stands with billing right now."""
    current = now or utc_now()
    plan = get_plan(workspace.plan)
    if plan.id is PlanId.INTERNAL:
        return AccessStatus.INTERNAL

    if plan.id in (PlanId.PRO, PlanId.AGENCY) and workspace.subscription_status:
        status = workspace.subscription_status
        period_end = workspace.current_period_end
        if status == SubscriptionStatus.ACTIVE:
            return AccessStatus.ACTIVE
        if status == SubscriptionStatus.PAST_DUE:
            if period_end is None or current < period_end + timedelta(days=PAST_DUE_GRACE_DAYS):
                return AccessStatus.PAST_DUE
            return AccessStatus.READ_ONLY
        if status == SubscriptionStatus.CANCELLED and period_end is not None and current < period_end:
            return AccessStatus.CANCELLING
        return AccessStatus.READ_ONLY

    if workspace.trial_ends_at is not None and current < workspace.trial_ends_at:
        return AccessStatus.TRIALING
    return AccessStatus.READ_ONLY


def has_access(workspace: WorkspaceRecord, now: datetime | None = None) -> bool:
    return access_status(workspace, now) in WITH_ACCESS


async def workspace_ids_with_access(now: datetime | None = None) -> set[str]:
    """Every workspace that has access now (background jobs skip the others)."""
    from app.db.session import get_sessionmaker
    from app.db.tenancy import ALL_WORKSPACES

    async with get_sessionmaker()(info={ALL_WORKSPACES: True}) as session:
        workspaces = (await session.execute(select(WorkspaceRecord))).scalars().all()
    return {workspace.id for workspace in workspaces if has_access(workspace, now)}


def trial_days_left(workspace: WorkspaceRecord, now: datetime | None = None) -> int | None:
    """Whole days left in the trial, rounded up (1 on its last day); None outside a trial."""
    if access_status(workspace, now) is not AccessStatus.TRIALING or workspace.trial_ends_at is None:
        return None
    remaining = workspace.trial_ends_at - (now or utc_now())
    return max(1, math.ceil(remaining.total_seconds() / 86400))


def require_access(workspace: WorkspaceRecord, now: datetime | None = None) -> None:
    """Raise 402 subscription_required when the workspace is read-only."""
    if has_access(workspace, now):
        return
    if workspace.trial_ends_at is not None and not workspace.subscription_status:
        message = "Your free trial has ended. Choose a plan to keep Owlvoice working."
    else:
        message = "Your subscription is not active. Choose a plan to keep Owlvoice working."
    raise SubscriptionRequiredError(message, details={"status": access_status(workspace, now).value})


# ---------- Monthly usage ----------

def usage_month(now: datetime | None = None) -> str:
    """The usage period: the calendar month in UTC, e.g. "2026-12"."""
    return (now or utc_now()).strftime("%Y-%m")


def usage_resets_on(now: datetime | None = None) -> date:
    """The first day of next month (UTC), when monthly usage starts again from zero."""
    current = (now or utc_now()).date()
    return date(current.year + 1, 1, 1) if current.month == 12 else date(current.year, current.month + 1, 1)


class UsageService:
    """Monthly usage for the session's workspace (one session = one workspace)."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def ai_actions_used(self, now: datetime | None = None) -> int:
        result = await self._session.execute(
            select(UsageCounterRecord.ai_actions).where(UsageCounterRecord.month == usage_month(now))
        )
        return result.scalar_one_or_none() or 0

    async def add_ai_actions(self, count: int = 1, now: datetime | None = None) -> None:
        """Count AI actions (flushed, not committed: the caller commits with its own changes)."""
        if count <= 0:
            return
        month = usage_month(now)
        if await self._increment(month, count):
            return
        try:
            async with self._session.begin_nested():
                self._session.add(UsageCounterRecord(month=month, ai_actions=count))
        except IntegrityError:
            # Another request created this month's counter first: add to it.
            await self._increment(month, count)

    async def _increment(self, month: str, count: int) -> bool:
        result = await self._session.execute(
            update(UsageCounterRecord)
            .where(UsageCounterRecord.month == month)
            .values(ai_actions=UsageCounterRecord.ai_actions + count)
            .execution_options(synchronize_session=False)
        )
        return bool(result.rowcount)  # type: ignore[attr-defined]


@dataclass(frozen=True)
class AIAllowance:
    """AI actions left this month; `remaining` is None when the plan has no limit."""

    limit: int | None
    used: int
    remaining: int | None
    resets_on: date


async def ai_allowance(session: AsyncSession, plan: Plan, now: datetime | None = None) -> AIAllowance:
    used = await UsageService(session).ai_actions_used(now)
    limit = plan.ai_actions_per_month
    remaining = None if limit is None else max(0, limit - used)
    return AIAllowance(limit=limit, used=used, remaining=remaining, resets_on=usage_resets_on(now))


def require_ai_remaining(plan: Plan, allowance: AIAllowance) -> None:
    """Raise 402 plan_limit_reached when this month's AI actions are used up."""
    if allowance.remaining is None or allowance.remaining > 0:
        return
    reset = allowance.resets_on
    raise PlanLimitReachedError(
        f"You've used all {allowance.limit} AI actions included in {plan.name} this month. "
        f"They reset on {reset:%b} {reset.day}, {reset.year}. Upgrade for more.",
        details={
            "limit": "ai_actions_per_month",
            "plan": plan.id.value,
            "allowed": allowance.limit,
            "used": allowance.used,
            "resets_on": reset.isoformat(),
        },
    )
