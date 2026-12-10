"""Each workspace's own PayPal connection: verify, store encrypted, and build its client.

The secret is checked with PayPal before it is saved, stored encrypted, and never
returned to the browser, logged, or written to the audit trail.
"""

from collections import OrderedDict
import logging
from collections.abc import Callable

from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.crypto import DecryptionError, decrypt_secret, encrypt_secret
from app.core.exceptions import ConflictError, PayPalCredentialsRejectedError, PayPalReconnectRequiredError
from app.db.models import PayPalConnectionRecord, WorkspaceRecord, new_webhook_key
from app.db.tenancy import ALL_WORKSPACES
from app.db.types import utc_now
from app.integrations.paypal.auth import PayPalTokenProvider
from app.integrations.paypal.client import PayPalClient
from app.integrations.paypal.exceptions import PayPalAuthError
from app.schemas.audit import AuditActor, AuditEventType
from app.services.audit import record_event

logger = logging.getLogger(__name__)

# Builds a token provider for a set of credentials (tests inject a fake PayPal).
TokenProviderFactory = Callable[[Settings], PayPalTokenProvider]
# Builds the PayPal client for a workspace's saved connection.
PayPalClientFactory = Callable[[str, PayPalConnectionRecord], PayPalClient]


def paypal_settings_for(client_id: str, client_secret: str) -> Settings:
    """The server settings with this workspace's PayPal app instead of the platform's."""
    return get_settings().model_copy(
        update={
            "paypal_client_id": client_id,
            "paypal_client_secret": SecretStr(client_secret),
            # Webhooks and demo invoices belong to the platform app, not to this one.
            "paypal_webhook_id": None,
            "paypal_sandbox_invoicer_email": None,
        }
    )


def client_id_hint(client_id: str) -> str:
    """Enough of the Client ID to recognize it (the Client ID is not secret, but keep it short)."""
    return f"…{client_id[-4:]}"


# ---------- Clients (one per workspace, cached so its access token is reused) ----------

_CACHE_SIZE = 256
_clients: OrderedDict[str, tuple[tuple[str, str], PayPalClient]] = OrderedDict()


def build_workspace_paypal_client(workspace_id: str, connection: PayPalConnectionRecord) -> PayPalClient:
    """The PayPal client for a workspace's saved connection."""
    version = (connection.client_id, connection.client_secret_encrypted)
    cached = _clients.get(workspace_id)
    if cached is not None and cached[0] == version:
        _clients.move_to_end(workspace_id)
        return cached[1]

    try:
        secret = decrypt_secret(connection.client_secret_encrypted)
    except DecryptionError as exc:
        raise PayPalReconnectRequiredError(
            "The saved PayPal credentials can no longer be read. Connect PayPal again."
        ) from exc

    client = PayPalClient(PayPalTokenProvider(paypal_settings_for(connection.client_id, secret)))
    _clients[workspace_id] = (version, client)
    while len(_clients) > _CACHE_SIZE:
        _clients.popitem(last=False)
    return client


def forget_workspace_paypal_client(workspace_id: str) -> None:
    _clients.pop(workspace_id, None)


# ---------- Saved connection ----------


class PayPalConnectionService:
    """Reads and changes the current workspace's PayPal connection (session is workspace-bound)."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self) -> PayPalConnectionRecord | None:
        result = await self._session.execute(select(PayPalConnectionRecord).limit(1))
        return result.scalar_one_or_none()

    async def connect(
        self,
        *,
        client_id: str,
        client_secret: str,
        connected_by: str,
        token_provider_factory: TokenProviderFactory,
    ) -> PayPalConnectionRecord:
        """Check the credentials with PayPal, then save them (replacing any earlier ones)."""
        encrypted = encrypt_secret(client_secret)  # Fails before calling PayPal if not configured.

        provider = token_provider_factory(paypal_settings_for(client_id, client_secret))
        try:
            token = await provider.get_token()
        except PayPalAuthError as exc:
            raise PayPalCredentialsRejectedError(
                "PayPal rejected this Client ID and Secret. Copy both again from your Sandbox app."
            ) from exc
        if token.scope and not token.has_invoicing_scope():
            raise PayPalCredentialsRejectedError(
                "This PayPal app cannot use Invoicing. Turn on Invoicing in the app's features, then try again."
            )

        now = utc_now()
        record = await self.get()
        if record is None:
            record = PayPalConnectionRecord(created_at=now)
            self._session.add(record)
        elif record.client_id != client_id:
            # Another PayPal app: the old app's webhook URL and webhook ID no longer apply.
            record.webhook_key = new_webhook_key()
            record.webhook_id = None
        record.environment = "sandbox"
        record.client_id = client_id
        record.client_secret_encrypted = encrypted
        record.app_id = token.app_id
        record.connected_by = connected_by
        record.updated_at = now

        hint = client_id_hint(client_id)
        record_event(
            self._session,
            event_type=AuditEventType.PAYPAL_CONNECTED,
            actor=AuditActor.USER,
            message=f"Connected the PayPal Sandbox app with Client ID ending {hint}.",
            details={"client_id_hint": hint, "app_id": token.app_id, "user": connected_by},
        )
        try:
            await self._session.commit()
        except IntegrityError as exc:
            await self._session.rollback()
            raise ConflictError("PayPal was connected at the same time from somewhere else. Try again.") from exc
        await self._session.refresh(record)
        return record

    async def disconnect(self, *, workspace_id: str, disconnected_by: str) -> bool:
        record = await self.get()
        if record is None:
            return False
        hint = client_id_hint(record.client_id)
        await self._session.delete(record)
        record_event(
            self._session,
            event_type=AuditEventType.PAYPAL_DISCONNECTED,
            actor=AuditActor.USER,
            message=f"Disconnected the PayPal Sandbox app with Client ID ending {hint}.",
            details={"client_id_hint": hint, "user": disconnected_by},
        )
        await self._session.commit()
        forget_workspace_paypal_client(workspace_id)
        return True


async def workspace_paypal_clients() -> dict[str, PayPalClient]:
    """Every workspace that can reach PayPal now, with the client it uses (background jobs).

    A workspace uses its own connected PayPal app; without one, only workspaces allowed
    to use the server's PayPal app are included. Listing every workspace is the one place
    that reads across workspaces.
    """
    from app.db.session import get_sessionmaker
    from app.integrations.paypal.dependencies import get_paypal_client

    async with get_sessionmaker()(info={ALL_WORKSPACES: True}) as session:
        connections = list((await session.execute(select(PayPalConnectionRecord))).scalars())
        platform_ids = list(
            (await session.execute(
                select(WorkspaceRecord.id).where(WorkspaceRecord.uses_platform_paypal.is_(True))
            )).scalars()
        )

    clients: dict[str, PayPalClient] = {}
    for connection in connections:
        try:
            clients[connection.workspace_id] = build_workspace_paypal_client(connection.workspace_id, connection)
        except PayPalReconnectRequiredError:
            logger.warning("Workspace %s skipped: PayPal must be connected again.", connection.workspace_id)
    for workspace_id in platform_ids:
        clients.setdefault(workspace_id, get_paypal_client())
    return clients
