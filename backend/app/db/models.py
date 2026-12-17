"""Database models.

PayPal stays the source of truth for invoices. These tables only record what
Owlvoice proposed, what the user decided, and what was executed and verified.
"""

import secrets
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import JSON, Boolean, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.config import get_settings
from app.core.plans import TRIAL_DAYS, PlanId
from app.db.base import Base
from app.db.tenancy import WorkspaceScoped
from app.db.types import UTCDateTime, utc_now
from app.schemas.actions import ApprovalStatus, ExecutionStatus, VerificationStatus


def new_webhook_key() -> str:
    """A random, URL-safe key (256 bits) that identifies one workspace's webhook URL."""
    return secrets.token_urlsafe(32)


def default_timezone() -> str:
    """New workspaces start in the server's BUSINESS_TIMEZONE until an admin changes it."""
    return get_settings().business_timezone


def trial_end_from_now() -> datetime:
    """New workspaces get a free trial that ends TRIAL_DAYS from now."""
    return utc_now() + timedelta(days=TRIAL_DAYS)


class WorkspaceRecord(Base):
    """A customer account: one business, its team and its PayPal connection."""

    __tablename__ = "workspaces"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    # Set when the workspace is linked to a Clerk organization (sign-in).
    clerk_org_id: Mapped[str | None] = mapped_column(String(64), nullable=True, unique=True)
    # Only the original workspace may use the PayPal app configured in the environment;
    # every other workspace connects its own PayPal account.
    uses_platform_paypal: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utc_now)
    # IANA timezone (e.g. America/New_York) that defines "today": due dates, overdue days, autopilot.
    timezone: Mapped[str] = mapped_column(String(64), default=default_timezone)
    # Last run of the payment check (app/services/payment_check.py) and why it failed, if it did.
    payment_checked_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    payment_check_error: Mapped[str | None] = mapped_column(String(300), nullable=True)

    # Billing (app/core/plans.py, app/services/billing.py). New workspaces start a trial.
    plan: Mapped[str] = mapped_column(String(16), default=PlanId.TRIAL.value)
    trial_ends_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True, default=trial_end_from_now)
    # Set from PayPal Subscriptions once the workspace pays; empty during the trial.
    subscription_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    paypal_subscription_id: Mapped[str | None] = mapped_column(String(64), nullable=True, unique=True)
    billing_interval: Mapped[str | None] = mapped_column(String(8), nullable=True)
    # End of the period already paid for (access continues until then after a cancellation).
    current_period_end: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)


class AgentRunRecord(WorkspaceScoped, Base):
    __tablename__ = "agent_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_message: Mapped[str] = mapped_column(Text)
    summary: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(32))
    model: Mapped[str] = mapped_column(String(100))
    tool_calls: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utc_now, index=True)

    actions: Mapped[list["ActionRecord"]] = relationship(back_populates="run")


class ActionRecord(WorkspaceScoped, Base):
    __tablename__ = "actions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("agent_runs.id"), index=True)
    action_type: Mapped[str] = mapped_column(String(32))
    invoice_id: Mapped[str] = mapped_column(String(30), index=True)
    invoice_number: Mapped[str | None] = mapped_column(String(25), nullable=True)
    client_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    amount: Mapped[str | None] = mapped_column(String(32), nullable=True)
    currency_code: Mapped[str | None] = mapped_column(String(3), nullable=True)
    reason: Mapped[str] = mapped_column(Text)
    message_to_client: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Exact parameters that would be sent to PayPal, plus their fingerprint.
    parameters: Mapped[dict[str, Any]] = mapped_column(JSON)
    parameters_hash: Mapped[str] = mapped_column(String(64))
    approved_parameters_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)

    # Approval, execution and verification are tracked separately.
    approval_status: Mapped[str] = mapped_column(String(16), default=ApprovalStatus.PENDING.value, index=True)
    execution_status: Mapped[str] = mapped_column(String(20), default=ExecutionStatus.NOT_STARTED.value)
    verification_status: Mapped[str] = mapped_column(
        String(16), default=VerificationStatus.NOT_VERIFIED.value
    )

    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utc_now, index=True)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime)
    decided_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    executed_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    external_reference: Mapped[str | None] = mapped_column(String(100), nullable=True)
    failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)

    run: Mapped[AgentRunRecord] = relationship(back_populates="actions")


class AuditEventRecord(WorkspaceScoped, Base):
    __tablename__ = "audit_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utc_now, index=True)
    event_type: Mapped[str] = mapped_column(String(48), index=True)
    actor: Mapped[str] = mapped_column(String(16))
    run_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    action_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    invoice_id: Mapped[str | None] = mapped_column(String(30), nullable=True)
    message: Mapped[str] = mapped_column(Text)
    details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class AutopilotSettingsRecord(WorkspaceScoped, Base):
    """The autopilot policy: one row per workspace."""

    __tablename__ = "autopilot_settings"
    __table_args__ = (UniqueConstraint("workspace_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    auto_approve_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    auto_approve_max_amount: Mapped[str] = mapped_column(String(20), default="500.00")
    last_run_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utc_now)


class PayPalConnectionRecord(WorkspaceScoped, Base):
    """The workspace's own PayPal REST app: one row per workspace.

    The secret is stored encrypted (app/core/crypto.py) and never leaves the server.
    """

    __tablename__ = "paypal_connections"
    __table_args__ = (UniqueConstraint("workspace_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    environment: Mapped[str] = mapped_column(String(16), default="sandbox")
    client_id: Mapped[str] = mapped_column(String(255))
    client_secret_encrypted: Mapped[str] = mapped_column(Text)
    # From PayPal's token response; safe to display.
    app_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    connected_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utc_now)
    # The secret part of this workspace's webhook URL (/api/webhooks/paypal/{webhook_key}).
    # Unguessable; kept out of the audit trail and of every API response.
    webhook_key: Mapped[str] = mapped_column(String(64), unique=True, default=new_webhook_key)
    # PayPal's ID for the webhook registered on this app; signatures are verified against it.
    webhook_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Why the last attempt to register the webhook failed (safe to display); empty otherwise.
    webhook_error: Mapped[str | None] = mapped_column(String(300), nullable=True)


class InvoiceStateRecord(WorkspaceScoped, Base):
    """The last PayPal status Owlvoice saw for an invoice.

    Shared by PayPal webhooks and the payment check, so a payment or a cancellation
    is announced once, whichever of them finds it first.
    """

    __tablename__ = "invoice_states"
    __table_args__ = (UniqueConstraint("workspace_id", "invoice_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    invoice_id: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(32))
    seen_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utc_now)
    # The status last announced (payment received / cancelled). Empty when the status was
    # only recorded, e.g. by the payment check's first run, so a webhook still announces it.
    announced_status: Mapped[str | None] = mapped_column(String(32), nullable=True)


class UsageCounterRecord(WorkspaceScoped, Base):
    """What a workspace used in one calendar month (UTC), for the plan limits."""

    __tablename__ = "usage_counters"
    __table_args__ = (UniqueConstraint("workspace_id", "month"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    month: Mapped[str] = mapped_column(String(7))  # "2026-12"
    # Agent runs, AI message rewrites and AI-drafted autopilot messages, one each.
    ai_actions: Mapped[int] = mapped_column(Integer, default=0)


class WaitlistSignupRecord(Base):
    """Someone who asked to hear when Owlvoice opens (from the public website). Not workspace-scoped."""

    __tablename__ = "waitlist_signups"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(254), unique=True)  # Lowercased.
    source: Mapped[str] = mapped_column(String(16))  # Where on the page: hero, pricing, cta, footer.
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utc_now)


class DemoRequestRecord(Base):
    """Someone who asked for the instant demo on the public website, and how they used it.

    Not workspace-scoped. One row per email: asking again updates the answers.
    """

    __tablename__ = "demo_requests"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    email: Mapped[str] = mapped_column(String(254), unique=True)  # Lowercased.
    business_type: Mapped[str] = mapped_column(String(16))  # freelancer, agency, small_business, other.
    monthly_invoices: Mapped[str] = mapped_column(String(8))  # 1-10, 11-50, 51+.
    paypal_invoicing: Mapped[str] = mapped_column(String(16))  # yes, no, other_tool.
    source: Mapped[str] = mapped_column(String(16))  # Where on the page: hero, pricing, cta, footer.
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utc_now)
    # The latest request (the same email may ask again for a new link).
    last_requested_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utc_now)
    request_count: Mapped[int] = mapped_column(Integer, default=1)
    # Activity in the demo: first and last visit, visits, and API requests made with the link.
    first_visit_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    last_visit_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    visit_count: Mapped[int] = mapped_column(Integer, default=0)
    api_request_count: Mapped[int] = mapped_column(Integer, default=0)
    # Parts of the app the visitor used, comma-separated and sorted (app/services/demo.py).
    features_used: Mapped[str] = mapped_column(String(300), default="", server_default="")


class DemoResetRecord(Base):
    """One reset of the shared demo workspace (app/services/demo_reset.py). Not workspace-scoped.

    `day` is unique, so two visits at once never start two resets for the same day. The
    first reset's start is the baseline: what existed before it (Owlvoice's own history) stays.
    """

    __tablename__ = "demo_resets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # The demo workspace's local date (e.g. "2026-12-17"), or "manual:<time>" for a reset by hand.
    day: Mapped[str] = mapped_column(String(40), unique=True)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utc_now)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="running")  # running, done, failed.
    summary: Mapped[str] = mapped_column(String(300), default="")


class WebhookEventRecord(Base):
    """PayPal webhook events already processed (idempotency: each event is handled once).

    Not workspace-scoped: PayPal event IDs are global, and an event is identified
    before the workspace it belongs to is known.
    """

    __tablename__ = "webhook_events"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    event_type: Mapped[str] = mapped_column(String(80))
    resource_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    received_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utc_now)
    # The workspace the event was processed for (tracing only; empty for older events).
    workspace_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
