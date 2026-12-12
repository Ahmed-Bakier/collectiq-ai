"""Owlvoice plans: prices and limits, in one place.

Every limit the app enforces comes from here. A new workspace starts a 7-day trial
(no card) with Pro limits; after that it needs a paid plan. The `internal` plan is for
the default workspace (Owlvoice's own): no limits and no billing.
"""

from dataclasses import dataclass
from enum import StrEnum


class PlanId(StrEnum):
    TRIAL = "trial"
    PRO = "pro"
    AGENCY = "agency"
    INTERNAL = "internal"


class BillingInterval(StrEnum):
    MONTHLY = "monthly"
    YEARLY = "yearly"


class SubscriptionStatus(StrEnum):
    """The state of a paid subscription, as PayPal reports it (set by billing, not by users)."""

    ACTIVE = "active"
    PAST_DUE = "past_due"  # a renewal payment failed; access continues for a grace period
    CANCELLED = "cancelled"  # no renewal; access continues until the paid period ends
    SUSPENDED = "suspended"
    EXPIRED = "expired"


TRIAL_DAYS = 7
# How long a workspace keeps access after a failed renewal payment.
PAST_DUE_GRACE_DAYS = 7


@dataclass(frozen=True)
class Plan:
    id: PlanId
    name: str
    # Whole US dollars; None for plans that are not sold.
    price_monthly_usd: int | None
    price_yearly_usd: int | None
    # None means no limit.
    max_members: int | None
    max_open_invoices: int | None
    ai_actions_per_month: int | None
    activity_export: bool


PRO = Plan(
    id=PlanId.PRO,
    name="Pro",
    price_monthly_usd=29,
    price_yearly_usd=279,
    max_members=2,
    max_open_invoices=150,
    ai_actions_per_month=400,
    activity_export=False,
)

AGENCY = Plan(
    id=PlanId.AGENCY,
    name="Agency",
    price_monthly_usd=79,
    price_yearly_usd=759,
    max_members=5,
    max_open_invoices=1000,
    ai_actions_per_month=2500,
    activity_export=True,
)

# The trial has exactly Pro's limits, so nothing changes when a trial becomes Pro.
TRIAL = Plan(
    id=PlanId.TRIAL,
    name="Trial",
    price_monthly_usd=None,
    price_yearly_usd=None,
    max_members=PRO.max_members,
    max_open_invoices=PRO.max_open_invoices,
    ai_actions_per_month=PRO.ai_actions_per_month,
    activity_export=PRO.activity_export,
)

INTERNAL = Plan(
    id=PlanId.INTERNAL,
    name="Internal",
    price_monthly_usd=None,
    price_yearly_usd=None,
    max_members=None,
    max_open_invoices=None,
    ai_actions_per_month=None,
    activity_export=True,
)

PLANS: dict[PlanId, Plan] = {plan.id: plan for plan in (TRIAL, PRO, AGENCY, INTERNAL)}
# The plans a workspace can subscribe to, cheapest first.
PAID_PLANS: tuple[Plan, ...] = (PRO, AGENCY)


def get_plan(plan_id: str | None) -> Plan:
    """The plan for a stored plan ID; anything unknown is treated as the trial (fail closed)."""
    try:
        return PLANS[PlanId(plan_id)]
    except ValueError:
        return TRIAL
