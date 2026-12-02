"""Application errors with a stable HTTP status and error code."""


class AppError(Exception):
    status_code = 400
    code = "bad_request"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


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


class WorkspaceRequiredError(ForbiddenError):
    code = "workspace_required"


class PayPalNotConnectedError(ForbiddenError):
    code = "paypal_not_connected"


class AuthNotConfiguredError(AppError):
    status_code = 503
    code = "auth_not_configured"
