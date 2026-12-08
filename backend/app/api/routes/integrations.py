"""PayPal connection: status, connecting the workspace's own PayPal app, payment notifications."""

from datetime import datetime, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Response, status
from pydantic import BaseModel, Field, SecretStr, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import Principal, get_principal
from app.api.workspace import ADMIN_ROLES, get_current_workspace, get_session, require_workspace_admin
from app.core.config import get_settings
from app.core.exceptions import NotFoundError, PayPalReconnectRequiredError
from app.db.models import PayPalConnectionRecord, WorkspaceRecord
from app.integrations.paypal.auth import PayPalTokenProvider
from app.integrations.paypal.client import PayPalClient
from app.integrations.paypal.dependencies import (
    get_paypal_client_factory,
    get_token_provider,
    get_token_provider_factory,
)
from app.integrations.paypal.exceptions import (
    PayPalAPIError,
    PayPalAuthError,
    PayPalConfigurationError,
    PayPalConnectionError,
)
from app.services.payment_notifications import (
    PaymentNotificationService,
    PaymentNotificationStatus,
    notification_status,
)
from app.services.paypal_connections import (
    PayPalClientFactory,
    PayPalConnectionService,
    TokenProviderFactory,
    client_id_hint,
)

router = APIRouter(prefix="/integrations", tags=["integrations"])

PayPalSource = Literal["workspace", "platform"]


class PayPalStatusResponse(BaseModel):
    """Safe-to-display PayPal connection state. Never contains tokens or secrets."""

    environment: str
    credentials_configured: bool
    connected: bool
    app_id: str | None = None
    checked_at: datetime
    error: str | None = None
    # False when the workspace has no PayPal app it may use (it must connect its own).
    workspace_connected: bool = True
    # Whose PayPal app the workspace uses: its own, or the one configured on the server.
    source: PayPalSource | None = None


@router.get("/paypal/status", response_model=PayPalStatusResponse)
async def paypal_status(
    workspace: Annotated[WorkspaceRecord, Depends(get_current_workspace)],
    session: Annotated[AsyncSession, Depends(get_session)],
    platform_provider: Annotated[PayPalTokenProvider, Depends(get_token_provider)],
    client_factory: Annotated[PayPalClientFactory, Depends(get_paypal_client_factory)],
) -> PayPalStatusResponse:
    """Check PayPal connectivity by obtaining an access token."""
    checked_at = datetime.now(timezone.utc)
    environment = platform_provider.settings.paypal_environment

    connection = await PayPalConnectionService(session).get()
    source: PayPalSource
    if connection is not None:
        source = "workspace"
        try:
            provider = client_factory(workspace.id, connection).token_provider
        except PayPalReconnectRequiredError as exc:
            return PayPalStatusResponse(
                environment=connection.environment,
                credentials_configured=True,
                connected=False,
                checked_at=checked_at,
                error=exc.message,
                source=source,
            )
    elif workspace.uses_platform_paypal:
        source = "platform"
        provider = platform_provider
    else:
        return PayPalStatusResponse(
            environment=environment,
            credentials_configured=False,
            connected=False,
            checked_at=checked_at,
            error="This workspace has not connected a PayPal account yet.",
            workspace_connected=False,
        )

    error: str
    try:
        token = await provider.get_token()
    except PayPalConfigurationError:
        error = "PayPal credentials are not configured on the server."
    except PayPalAuthError:
        error = (
            "PayPal rejected the saved credentials. Connect PayPal again."
            if source == "workspace"
            else "PayPal rejected the configured credentials."
        )
    except PayPalConnectionError:
        error = "Could not reach PayPal. Check the network connection."
    except PayPalAPIError as exc:
        error = f"PayPal returned an unexpected error (HTTP {exc.status_code})."
    else:
        return PayPalStatusResponse(
            environment=provider.settings.paypal_environment,
            credentials_configured=True,
            connected=True,
            app_id=token.app_id,
            checked_at=checked_at,
            source=source,
        )

    return PayPalStatusResponse(
        environment=provider.settings.paypal_environment,
        credentials_configured=provider.settings.paypal_credentials_configured,
        connected=False,
        checked_at=checked_at,
        error=error,
        source=source,
    )


# ---------- The workspace's own PayPal app ----------


class PayPalConnectionResponse(BaseModel):
    """The workspace's saved PayPal app. Never contains the secret."""

    connected: bool
    environment: str = "sandbox"
    client_id_hint: str | None = None
    app_id: str | None = None
    connected_at: datetime | None = None
    updated_at: datetime | None = None
    # True when the workspace can fall back to the PayPal app configured on the server.
    platform_available: bool
    # True when the current user may connect or disconnect PayPal (workspace admins).
    can_manage: bool
    # Whether PayPal reports paid and cancelled invoices to this workspace right away
    # (None: the workspace has no PayPal app it may use).
    payment_notifications: PaymentNotificationStatus | None = None
    # Why setting up payment notifications failed (safe to display).
    payment_notifications_error: str | None = None


class ConnectPayPalRequest(BaseModel):
    """Credentials of a PayPal REST app (Sandbox), from developer.paypal.com > Apps & Credentials."""

    client_id: str = Field(min_length=10, max_length=255)
    client_secret: SecretStr

    @field_validator("client_id")
    @classmethod
    def _client_id_is_one_token(cls, value: str) -> str:
        value = value.strip()
        if not value or any(char.isspace() for char in value):
            raise ValueError("Paste only the Client ID, without spaces.")
        return value

    @field_validator("client_secret")
    @classmethod
    def _secret_is_one_token(cls, value: SecretStr) -> SecretStr:
        secret = value.get_secret_value().strip()
        if not 10 <= len(secret) <= 255 or any(char.isspace() for char in secret):
            raise ValueError("Paste only the Secret, without spaces.")
        return SecretStr(secret)


def _connection_response(
    connection: PayPalConnectionRecord | None, workspace: WorkspaceRecord, principal: Principal
) -> PayPalConnectionResponse:
    can_manage = principal.local_only or principal.org_role in ADMIN_ROLES
    if connection is None:
        platform_notifications: PaymentNotificationStatus | None = None
        if workspace.uses_platform_paypal:
            # The server's PayPal app: its webhook is set up by hand (PAYPAL_WEBHOOK_ID).
            platform_notifications = "active" if (get_settings().paypal_webhook_id or "").strip() else "not_set_up"
        return PayPalConnectionResponse(
            connected=False,
            platform_available=workspace.uses_platform_paypal,
            can_manage=can_manage,
            payment_notifications=platform_notifications,
        )
    return PayPalConnectionResponse(
        connected=True,
        environment=connection.environment,
        client_id_hint=client_id_hint(connection.client_id),
        app_id=connection.app_id,
        connected_at=connection.created_at,
        updated_at=connection.updated_at,
        platform_available=workspace.uses_platform_paypal,
        can_manage=can_manage,
        payment_notifications=notification_status(connection),
        payment_notifications_error=connection.webhook_error,
    )


@router.get("/paypal/connection", response_model=PayPalConnectionResponse)
async def get_paypal_connection(
    workspace: Annotated[WorkspaceRecord, Depends(get_current_workspace)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> PayPalConnectionResponse:
    connection = await PayPalConnectionService(session).get()
    return _connection_response(connection, workspace, principal)


@router.put("/paypal/connection", response_model=PayPalConnectionResponse)
async def connect_paypal(
    body: ConnectPayPalRequest,
    workspace: Annotated[WorkspaceRecord, Depends(get_current_workspace)],
    principal: Annotated[Principal, Depends(require_workspace_admin)],
    session: Annotated[AsyncSession, Depends(get_session)],
    token_provider_factory: Annotated[TokenProviderFactory, Depends(get_token_provider_factory)],
    client_factory: Annotated[PayPalClientFactory, Depends(get_paypal_client_factory)],
) -> PayPalConnectionResponse:
    """Check the credentials with PayPal (Sandbox), save them encrypted, then set up payment notifications."""
    service = PayPalConnectionService(session)

    # Switching to another PayPal app: remember the old app's webhook to remove it afterwards.
    old_webhook: tuple[PayPalClient, str] | None = None
    previous = await service.get()
    if previous is not None and previous.webhook_id and previous.client_id != body.client_id:
        try:
            old_webhook = (client_factory(workspace.id, previous), previous.webhook_id)
        except PayPalReconnectRequiredError:
            old_webhook = None  # The old secret is unreadable; its webhook cannot be removed.

    connection = await service.connect(
        client_id=body.client_id,
        client_secret=body.client_secret.get_secret_value(),
        connected_by=principal.user_id,
        token_provider_factory=token_provider_factory,
    )
    if old_webhook is not None:
        old_client, old_webhook_id = old_webhook
        await PaymentNotificationService(session, old_client).remove(old_webhook_id)

    await PaymentNotificationService(session, client_factory(workspace.id, connection)).register(connection)
    return _connection_response(connection, workspace, principal)


@router.post("/paypal/webhook", response_model=PayPalConnectionResponse)
async def set_up_payment_notifications(
    workspace: Annotated[WorkspaceRecord, Depends(get_current_workspace)],
    principal: Annotated[Principal, Depends(require_workspace_admin)],
    session: Annotated[AsyncSession, Depends(get_session)],
    client_factory: Annotated[PayPalClientFactory, Depends(get_paypal_client_factory)],
) -> PayPalConnectionResponse:
    """Register the workspace's PayPal webhook again (after a failure). Creates nothing if it exists."""
    connection = await PayPalConnectionService(session).get()
    if connection is None:
        raise NotFoundError("Connect your PayPal app first.")
    await PaymentNotificationService(session, client_factory(workspace.id, connection)).register(connection)
    return _connection_response(connection, workspace, principal)


@router.delete("/paypal/connection", status_code=status.HTTP_204_NO_CONTENT)
async def disconnect_paypal(
    workspace: Annotated[WorkspaceRecord, Depends(get_current_workspace)],
    principal: Annotated[Principal, Depends(require_workspace_admin)],
    session: Annotated[AsyncSession, Depends(get_session)],
    client_factory: Annotated[PayPalClientFactory, Depends(get_paypal_client_factory)],
) -> Response:
    """Remove the workspace's PayPal app; its webhook is deleted in PayPal first (best effort)."""
    service = PayPalConnectionService(session)
    connection = await service.get()
    if connection is not None and connection.webhook_id:
        try:
            client = client_factory(workspace.id, connection)
        except PayPalReconnectRequiredError:
            client = None  # The secret is unreadable: disconnect anyway.
        if client is not None:
            await PaymentNotificationService(session, client).remove(connection.webhook_id)
    await service.disconnect(workspace_id=workspace.id, disconnected_by=principal.user_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
