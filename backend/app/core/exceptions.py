"""Application errors with a stable HTTP status and error code."""


from typing import Any


class AppError(Exception):
    status_code = 400
    code = "bad_request"

    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        # Optional, safe-to-display data the client can use (e.g. a plan limit and its reset date).
        self.details = details


class NotFoundError(AppError):
    status_code = 404
    code = "not_found"


class ConflictError(AppError):
    status_code = 409
    code = "conflict"


class UnauthorizedError(AppError):
    status_code = 401
    code = "unauthorized"


class ForbiddenError(AppError):
    status_code = 403
    code = "forbidden"


class DemoExpiredError(UnauthorizedError):
    code = "demo_expired"


class NotInDemoError(ForbiddenError):
    code = "not_in_demo"


class WorkspaceRequiredError(ForbiddenError):
    code = "workspace_required"


class PayPalNotConnectedError(ForbiddenError):
    code = "paypal_not_connected"


class AuthNotConfiguredError(AppError):
    status_code = 503
    code = "auth_not_configured"


class EncryptionNotConfiguredError(AppError):
    status_code = 503
    code = "encryption_not_configured"


class PayPalCredentialsRejectedError(AppError):
    code = "paypal_credentials_rejected"


class PayPalReconnectRequiredError(AppError):
    status_code = 409
    code = "paypal_reconnect_required"


class WebhooksNotConfiguredError(AppError):
    status_code = 503
    code = "webhooks_not_configured"


class DemoUnavailableError(AppError):
    status_code = 503
    code = "demo_unavailable"


class TooManyRequestsError(AppError):
    status_code = 429
    code = "too_many_requests"


class PaymentRequiredError(AppError):
    status_code = 402
    code = "payment_required"


class SubscriptionRequiredError(PaymentRequiredError):
    """The trial ended or the subscription lapsed: the workspace is read-only."""

    code = "subscription_required"


class PlanLimitReachedError(PaymentRequiredError):
    code = "plan_limit_reached"


class BillingNotConfiguredError(AppError):
    status_code = 503
    code = "billing_not_configured"
