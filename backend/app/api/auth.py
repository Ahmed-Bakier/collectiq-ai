"""Sign-in: verify the Clerk session token sent by the frontend.

Only the `Authorization: Bearer <token>` header is accepted. Clerk's `__session`
cookie is ignored on purpose: a cookie is sent automatically by the browser, so
accepting it would let another website make requests as the user (CSRF).
"""

from dataclasses import dataclass

from clerk_backend_api.security import authenticate_request_async
from clerk_backend_api.security.types import AuthenticateRequestOptions
from fastapi import Request

from app.core.config import get_settings
from app.core.exceptions import AuthNotConfiguredError, UnauthorizedError


@dataclass(frozen=True)
class Principal:
    """Who is calling, and in which Clerk organization (workspace)."""

    user_id: str
    org_id: str | None = None
    org_role: str | None = None
    org_slug: str | None = None
    # True only when sign-in is turned off for local development.
    local_only: bool = False


LOCAL_PRINCIPAL = Principal(user_id="local-developer", local_only=True)


class _BearerOnly:
    """The request as Clerk sees it: the Authorization header and nothing else."""

    def __init__(self, request: Request) -> None:
        authorization = request.headers.get("authorization")
        self.headers = {"Authorization": authorization} if authorization else {}


async def get_principal(request: Request) -> Principal:
    """FastAPI dependency: the signed-in user, or 401."""
    settings = get_settings()
    secret_key = settings.clerk_secret_key.get_secret_value().strip()
    if not secret_key:
        if settings.app_env == "production":
            raise AuthNotConfiguredError("Sign-in is not configured on the server.")
        return LOCAL_PRINCIPAL

    authorized_parties = [o.strip() for o in settings.clerk_authorized_parties.split(",") if o.strip()]
    authorized_parties = authorized_parties or [settings.frontend_origin]
    state = await authenticate_request_async(
        _BearerOnly(request),
        AuthenticateRequestOptions(
            secret_key=secret_key,
            # Optional: verify tokens with this public key instead of fetching Clerk's JWKS.
            jwt_key=settings.clerk_jwt_key.strip() or None,
            authorized_parties=authorized_parties,
            # Only browser session tokens; API keys and machine tokens are not users.
            accepts_token=["session_token"],
        ),
    )
    payload = state.payload or {}
    user_id = payload.get("sub")
    if not state.is_signed_in or not user_id:
        raise UnauthorizedError("Sign in to continue.")
    return Principal(
        user_id=user_id,
        org_id=payload.get("org_id"),
        org_role=payload.get("org_role"),
        org_slug=payload.get("org_slug"),
    )
