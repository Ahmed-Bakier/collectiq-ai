"""Owlvoice billing with PayPal Subscriptions.

A workspace subscribes on PayPal (Owlvoice's own PayPal app, never the workspace's).
PayPal stays the source of truth: a webhook, the return from PayPal or a manual sync
only says WHICH subscription changed; the subscription is always read again from PayPal
before the workspace's plan or access changes. The subscription's `custom_id` is the
workspace ID, so a subscription can only ever attach to the workspace that started it.
"""

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.exceptions import BillingNotConfiguredError, ConflictError, ForbiddenError
from app.core.plans import (
    PAST_DUE_GRACE_DAYS,
    BillingInterval,
    PlanId,
    SubscriptionStatus,
    get_plan,
)
from app.db.models import WorkspaceRecord
from app.db.types import utc_now
from app.integrations.paypal.subscriptions import (
    PLAN_ID_PATTERN,
    SUBSCRIPTION_ID_PATTERN,
    PayPalSubscription,
    PayPalSubscriptionsAPI,
)
from app.schemas.audit import AuditActor, AuditEventType
from app.services.audit import record_event

logger = logging.getLogger(__name__)

# PayPal subscription statuses that change a workspace; APPROVAL_PENDING and APPROVED
# (not paid yet) change nothing.
PAYPAL_STATUSES: dict[str, SubscriptionStatus] = {
    "ACTIVE": SubscriptionStatus.ACTIVE,
    "SUSPENDED": SubscriptionStatus.SUSPENDED,
    "CANCELLED": SubscriptionStatus.CANCELLED,
    "EXPIRED": SubscriptionStatus.EXPIRED,
}
# A workspace with one of these already pays: a new plan is a change, not a new subscription.
RENEWING = frozenset({SubscriptionStatus.ACTIVE.value, SubscriptionStatus.PAST_DUE.value})

BILLING_EVENT_PREFIX = "BILLING.SUBSCRIPTION."
SALE_COMPLETED = "PAYMENT.SALE.COMPLETED"


def is_billing_event(event_type: str) -> bool:
    return event_type.startswith(BILLING_EVENT_PREFIX) or event_type == SALE_COMPLETED


# ---------- Plan IDs ----------

def configured_plan_ids() -> dict[tuple[PlanId, BillingInterval], str]:
    """The PayPal plan for each Owlvoice plan and interval (from the environment)."""
    settings = get_settings()
    candidates = {
        (PlanId.PRO, BillingInterval.MONTHLY): settings.paypal_plan_pro_monthly,
        (PlanId.PRO, BillingInterval.YEARLY): settings.paypal_plan_pro_yearly,
        (PlanId.AGENCY, BillingInterval.MONTHLY): settings.paypal_plan_agency_monthly,
        (PlanId.AGENCY, BillingInterval.YEARLY): settings.paypal_plan_agency_yearly,
    }
    return {key: value.strip() for key, value in candidates.items() if PLAN_ID_PATTERN.fullmatch(value.strip())}


def paypal_plan_id(plan: PlanId, interval: BillingInterval) -> str:
    plan_id = configured_plan_ids().get((plan, interval))
    if plan_id is None:
        raise BillingNotConfiguredError("Subscriptions are not available yet. Please try again later.")
    return plan_id


def owlvoice_plan(paypal_plan: str | None) -> tuple[PlanId, BillingInterval] | None:
    """Which Owlvoice plan and interval a PayPal plan ID is (None: not one of ours)."""
    for key, value in configured_plan_ids().items():
        if value == paypal_plan:
            return key
    return None


def billing_return_urls() -> tuple[str, str]:
    """Where PayPal sends the buyer back: the Billing page (PayPal adds subscription_id)."""
    settings = get_settings()
    base = (settings.public_base_url or settings.frontend_origin).strip().rstrip("/")
    return f"{base}/billing?status=returned", f"{base}/billing?status=cancelled"


# A start date closer than this is not worth deferring: the first payment is taken right away.
MIN_DEFERRED_START = timedelta(hours=1)


def new_subscription_start(workspace: WorkspaceRecord, now: datetime | None = None) -> datetime | None:
    """When a NEW subscription should take its first payment, so nobody pays twice for the same days.

    During the trial: when the trial ends. After a cancellation: when the period already paid for
    ends. Otherwise (or when that is less than an hour away): None, meaning right away.
    """
    current = now or utc_now()
    if get_plan(workspace.plan).id is PlanId.TRIAL and not workspace.subscription_status:
        paid_until = workspace.trial_ends_at
    elif workspace.subscription_status == SubscriptionStatus.CANCELLED.value:
        paid_until = workspace.current_period_end
    else:
        paid_until = None
    if paid_until is None or paid_until - current < MIN_DEFERRED_START:
        return None
    return paid_until


# ---------- Applying PayPal's state to a workspace ----------

@dataclass(frozen=True)
class SubscriptionState:
    plan: str
    status: str | None
    interval: str | None
    period_end: datetime | None


def _state(workspace: WorkspaceRecord) -> SubscriptionState:
    return SubscriptionState(
        workspace.plan, workspace.subscription_status, workspace.billing_interval, workspace.current_period_end
    )


def _label(plan: str, interval: str | None) -> str:
    return f"{get_plan(plan).name} ({interval})" if interval else get_plan(plan).name


def _date(value: datetime | None) -> str:
    return f"{value:%b} {value.day}, {value.year}" if value else "the end of the paid period"


def apply_subscription(
    session: AsyncSession,
    workspace: WorkspaceRecord,
    subscription: PayPalSubscription,
    *,
    source: str,
) -> bool:
    """Bring the workspace in line with the subscription as PayPal reports it.

    Returns True when something changed (audited once, whichever path saw it first).
    The caller commits.
    """
    status = PAYPAL_STATUSES.get(subscription.status.upper())
    if status is None:
        return False  # Not approved / not paid yet.
    mapped = owlvoice_plan(subscription.plan_id)
    if mapped is None:
        logger.warning("Subscription %s uses an unknown PayPal plan; ignored.", subscription.id)
        return False
    if subscription.custom_id != workspace.id:
        logger.warning("Subscription %s belongs to another workspace; ignored.", subscription.id)
        return False
    current = workspace.paypal_subscription_id
    if current not in (None, subscription.id) and status is not SubscriptionStatus.ACTIVE:
        # An older subscription ending must not override the one the workspace uses now.
        return False

    billing_info = subscription.billing_info
    if status is SubscriptionStatus.ACTIVE and billing_info is not None and billing_info.failed_payments_count > 0:
        status = SubscriptionStatus.PAST_DUE
    plan, interval = mapped
    before = _state(workspace)

    workspace.paypal_subscription_id = subscription.id
    workspace.plan = plan.value
    workspace.billing_interval = interval.value
    workspace.subscription_status = status.value
    if billing_info is not None and billing_info.next_billing_time is not None:
        workspace.current_period_end = billing_info.next_billing_time
    after = _state(workspace)
    if after == before:
        return False

    _audit_change(session, before, after, subscription.id, source)
    return True


def _audit_change(
    session: AsyncSession, before: SubscriptionState, after: SubscriptionState, subscription_id: str, source: str
) -> None:
    label = _label(after.plan, after.interval)
    status = after.status
    if status == SubscriptionStatus.ACTIVE and before.status in RENEWING and (before.plan, before.interval) != (
        after.plan,
        after.interval,
    ):
        event, message = (
            AuditEventType.SUBSCRIPTION_CHANGED,
            f"Plan changed from {_label(before.plan, before.interval)} to {label}.",
        )
    elif status == SubscriptionStatus.ACTIVE and before.status == SubscriptionStatus.PAST_DUE:
        event, message = AuditEventType.SUBSCRIPTION_ACTIVATED, f"Payment received: {label} is active again."
    elif status == SubscriptionStatus.ACTIVE and before.status != SubscriptionStatus.ACTIVE:
        event, message = AuditEventType.SUBSCRIPTION_ACTIVATED, f"Subscription started: {label}."
    elif status == SubscriptionStatus.PAST_DUE:
        event, message = (
            AuditEventType.SUBSCRIPTION_PAYMENT_FAILED,
            f"A payment for {label} failed. PayPal will retry; Owlvoice keeps working for "
            f"{PAST_DUE_GRACE_DAYS} days after {_date(after.period_end)}.",
        )
    elif status == SubscriptionStatus.CANCELLED:
        event, message = (
            AuditEventType.SUBSCRIPTION_CANCELLED,
            f"Subscription cancelled: {label} keeps working until {_date(after.period_end)}.",
        )
    elif status in (SubscriptionStatus.SUSPENDED, SubscriptionStatus.EXPIRED):
        event, message = (
            AuditEventType.SUBSCRIPTION_ENDED,
            f"Subscription {status}: the workspace is read-only until it subscribes again.",
        )
    else:  # Same status, new renewal date: a regular renewal.
        event, message = AuditEventType.SUBSCRIPTION_CHANGED, f"{label} renews on {_date(after.period_end)}."
    record_event(
        session,
        event_type=event,
        actor=AuditActor.SYSTEM,
        message=message,
        details={
            "subscription_id": subscription_id,
            "plan": after.plan,
            "interval": after.interval or "",
            "status": status or "",
            "source": source,
        },
    )


# ---------- What admins do ----------

class SubscriptionService:
    """Billing actions for one workspace (its session is bound to that workspace)."""

    def __init__(self, session: AsyncSession, api: PayPalSubscriptionsAPI) -> None:
        self._session = session
        self._api = api

    async def _workspace(self, workspace_id: str) -> WorkspaceRecord:
        workspace = await self._session.get(WorkspaceRecord, workspace_id)
        assert workspace is not None
        return workspace

    async def start(self, workspace_id: str, plan: PlanId, interval: BillingInterval) -> str:
        """Subscribe, or move a paying workspace to another plan. Returns PayPal's approval link.

        A new subscription's first payment waits until the trial or the cancelled paid period ends.
        """
        if plan not in (PlanId.PRO, PlanId.AGENCY):
            raise ConflictError("Choose Pro or Agency.")
        workspace = await self._workspace(workspace_id)
        plan_id = paypal_plan_id(plan, interval)
        return_url, cancel_url = billing_return_urls()

        if workspace.subscription_status in RENEWING and workspace.paypal_subscription_id:
            if (workspace.plan, workspace.billing_interval) == (plan.value, interval.value):
                raise ConflictError(f"The workspace is already on {_label(plan.value, interval.value)}.")
            return await self._api.revise_subscription(workspace.paypal_subscription_id, plan_id, return_url, cancel_url)

        subscription = await self._api.create_subscription(
            plan_id, workspace.id, return_url, cancel_url, start_time=new_subscription_start(workspace)
        )
        assert subscription.approval_url is not None
        return subscription.approval_url

    async def sync(self, workspace_id: str, subscription_id: str | None = None) -> WorkspaceRecord:
        """Read the subscription from PayPal and apply it (after returning from PayPal, or on demand)."""
        workspace = await self._workspace(workspace_id)
        target = subscription_id or workspace.paypal_subscription_id
        if target is None:
            return workspace
        if not SUBSCRIPTION_ID_PATTERN.fullmatch(target):
            raise ConflictError("That is not a PayPal subscription ID.")
        subscription = await self._api.get_subscription(target)
        if subscription.custom_id != workspace.id:
            raise ForbiddenError("This subscription belongs to another workspace.")
        if apply_subscription(self._session, workspace, subscription, source="sync"):
            await self._session.commit()
        return workspace

    async def cancel(self, workspace_id: str) -> WorkspaceRecord:
        """Stop renewing. The workspace keeps its plan until the paid period ends."""
        workspace = await self._workspace(workspace_id)
        if workspace.subscription_status not in RENEWING or not workspace.paypal_subscription_id:
            raise ConflictError("There is no active subscription to cancel.")
        await self._api.cancel_subscription(workspace.paypal_subscription_id, "Cancelled by a workspace admin in Owlvoice.")
        subscription = await self._api.get_subscription(workspace.paypal_subscription_id)
        apply_subscription(self._session, workspace, subscription, source="cancel")
        await self._session.commit()
        return workspace


# ---------- PayPal webhooks ----------

def subscription_id_from_event(event_type: str, resource: Any) -> str | None:
    """The subscription an event is about: the resource itself, or a sale's billing agreement."""
    if not isinstance(resource, dict):
        return None
    candidate = resource.get("billing_agreement_id") if event_type == SALE_COMPLETED else resource.get("id")
    if isinstance(candidate, str) and SUBSCRIPTION_ID_PATTERN.fullmatch(candidate):
        return candidate
    return None


async def find_subscription_workspace(subscription: PayPalSubscription) -> str | None:
    """The workspace a subscription belongs to: the one using it, else the one that started it."""
    from app.db.session import get_sessionmaker
    from app.db.tenancy import ALL_WORKSPACES

    async with get_sessionmaker()(info={ALL_WORKSPACES: True}) as session:
        using = (
            await session.execute(
                select(WorkspaceRecord.id).where(WorkspaceRecord.paypal_subscription_id == subscription.id)
            )
        ).scalar_one_or_none()
        if using is not None:
            return using
        if subscription.custom_id and await session.get(WorkspaceRecord, subscription.custom_id) is not None:
            return subscription.custom_id
    return None


async def handle_billing_event(api: PayPalSubscriptionsAPI, event_type: str, resource: Any) -> str | None:
    """Apply a verified billing event. Returns the workspace it was applied to (None: not ours)."""
    from app.db.session import workspace_session

    subscription_id = subscription_id_from_event(event_type, resource)
    if subscription_id is None:
        return None
    subscription = await api.get_subscription(subscription_id)  # PayPal is the source of truth.
    if owlvoice_plan(subscription.plan_id) is None:
        logger.info("Billing event %s for subscription %s: not an Owlvoice plan.", event_type, subscription_id)
        return None
    workspace_id = await find_subscription_workspace(subscription)
    if workspace_id is None:
        logger.info("Billing event %s for subscription %s: no matching workspace.", event_type, subscription_id)
        return None

    async with workspace_session(workspace_id) as session:
        workspace = await session.get(WorkspaceRecord, workspace_id)
        assert workspace is not None
        apply_subscription(session, workspace, subscription, source="webhook")
        if event_type == SALE_COMPLETED and workspace.paypal_subscription_id == subscription.id:
            amount = resource.get("amount") if isinstance(resource, dict) else None
            total = amount.get("total") if isinstance(amount, dict) else None
            currency = amount.get("currency") if isinstance(amount, dict) else None
            paid = f" of {total} {currency}" if total and currency else ""
            record_event(
                session,
                event_type=AuditEventType.SUBSCRIPTION_PAYMENT_RECEIVED,
                actor=AuditActor.SYSTEM,
                message=f"Subscription payment{paid} received for {_label(workspace.plan, workspace.billing_interval)}.",
                details={"subscription_id": subscription.id, "source": "webhook"},
            )
        await session.commit()
    return workspace_id
