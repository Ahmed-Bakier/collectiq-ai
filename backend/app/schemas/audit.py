"""Audit trail API models."""

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict


class AuditActor(StrEnum):
    USER = "user"
    AGENT = "agent"
    SYSTEM = "system"


class AuditEventType(StrEnum):
    AGENT_RUN_REQUESTED = "agent_run_requested"
    AGENT_TOOL_CALL = "agent_tool_call"
    ACTION_PROPOSED = "action_proposed"
    ACTION_SUPERSEDED = "action_superseded"
    ACTION_REVISED = "action_revised"
    ACTION_EXPIRED = "action_expired"
    AGENT_RUN_COMPLETED = "agent_run_completed"
    ACTION_APPROVED = "action_approved"
    ACTION_REJECTED = "action_rejected"
    EXECUTION_STARTED = "execution_started"
    EXECUTION_BLOCKED = "execution_blocked"
    EXECUTION_SUCCEEDED = "execution_succeeded"
    EXECUTION_FAILED = "execution_failed"
    EXECUTION_OUTCOME_UNKNOWN = "execution_outcome_unknown"
    VERIFICATION_COMPLETED = "verification_completed"
    AUTOPILOT_RUN_COMPLETED = "autopilot_run_completed"
    AUTOPILOT_SETTINGS_CHANGED = "autopilot_settings_changed"
    AI_OUTPUT_BLOCKED = "ai_output_blocked"
    PAYMENT_RECEIVED = "payment_received"
    WEBHOOK_RECEIVED = "webhook_received"
    PAYPAL_CONNECTED = "paypal_connected"
    PAYPAL_DISCONNECTED = "paypal_disconnected"
    PAYMENT_NOTIFICATIONS_ENABLED = "payment_notifications_enabled"
    PAYMENT_NOTIFICATIONS_FAILED = "payment_notifications_failed"
    WORKSPACE_SETTINGS_CHANGED = "workspace_settings_changed"
    INVOICE_CANCELLED = "invoice_cancelled"
    PAYMENT_CHECK_FAILED = "payment_check_failed"
    SUBSCRIPTION_ACTIVATED = "subscription_activated"
    SUBSCRIPTION_CHANGED = "subscription_changed"
    SUBSCRIPTION_CANCELLED = "subscription_cancelled"
    SUBSCRIPTION_PAYMENT_FAILED = "subscription_payment_failed"
    SUBSCRIPTION_PAYMENT_RECEIVED = "subscription_payment_received"
    SUBSCRIPTION_ENDED = "subscription_ended"


class AuditEventResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    created_at: datetime
    event_type: str
    actor: str
    run_id: str | None = None
    action_id: str | None = None
    invoice_id: str | None = None
    message: str
    details: dict[str, Any]


class AuditListResponse(BaseModel):
    items: list[AuditEventResponse]
