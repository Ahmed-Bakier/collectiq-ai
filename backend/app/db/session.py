"""Async database engine, session management and schema migrations."""

import asyncio
import logging
from collections.abc import AsyncIterator
from functools import lru_cache
from pathlib import Path
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import get_settings
from app.db.base import Base
from app.db.tenancy import ALL_WORKSPACES, DEFAULT_WORKSPACE_ID, workspace_info
from app.db.types import utc_now

logger = logging.getLogger(__name__)

BACKEND_DIR = Path(__file__).resolve().parents[2]
ALEMBIC_INI = BACKEND_DIR / "alembic.ini"
MIGRATIONS_DIR = BACKEND_DIR / "migrations"
# The first migration: the schema the app had before Alembic was introduced.
BASELINE_REVISION = "0001_baseline"


def normalize_database_url(url: str) -> str:
    """Map plain URLs to async drivers (sqlite -> aiosqlite, postgres -> asyncpg)."""
    if url.startswith("sqlite:///"):
        return url.replace("sqlite:///", "sqlite+aiosqlite:///", 1)
    if url.startswith("postgresql://"):
        return url.replace("postgresql://", "postgresql+asyncpg://", 1)
    if url.startswith("postgres://"):
        return url.replace("postgres://", "postgresql+asyncpg://", 1)
    return url


def create_engine_for(url: str) -> AsyncEngine:
    """Create an async engine; server databases check connections before use (managed DBs drop idle ones)."""
    normalized = normalize_database_url(url)
    if normalized.startswith("sqlite"):
        return create_async_engine(normalized)
    return create_async_engine(normalized, pool_pre_ping=True, pool_size=5, max_overflow=5)


@lru_cache
def get_engine() -> AsyncEngine:
    return create_engine_for(get_settings().database_url)


@lru_cache
def get_sessionmaker() -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(get_engine(), expire_on_commit=False)


def workspace_session(workspace_id: str) -> AsyncSession:
    """A session whose queries and new rows are limited to one workspace."""
    return get_sessionmaker()(info=workspace_info(workspace_id))


async def get_directory_session() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency: a session for the workspaces table only (it is not workspace-scoped).

    It has no workspace, so any read or write of workspace data through it fails.
    """
    async with get_sessionmaker()() as session:
        yield session


async def get_all_workspaces_session() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency: a session that reads across workspaces.

    Only for finding which workspace a request without a user belongs to (a PayPal
    webhook URL). The work itself then runs in that workspace's own session.
    """
    async with get_sessionmaker()(info={ALL_WORKSPACES: True}) as session:
        yield session


async def ensure_default_workspace(engine: AsyncEngine) -> None:
    """Create the default workspace (it owns the data from before workspaces existed)."""
    from app.db.models import WorkspaceRecord

    async with async_sessionmaker(engine)() as session:
        if await session.get(WorkspaceRecord, DEFAULT_WORKSPACE_ID) is None:
            session.add(
                WorkspaceRecord(
                    id=DEFAULT_WORKSPACE_ID,
                    name="Default workspace",
                    uses_platform_paypal=True,
                    created_at=utc_now(),
                    plan="internal",
                    trial_ends_at=None,
                )
            )
            await session.commit()


async def init_db(engine: AsyncEngine | None = None) -> None:
    """Prepare the database.

    With an explicit engine (tests), create the tables directly from the models.
    Without one (app startup), apply Alembic migrations up to the latest revision.
    """
    from app.db import models  # noqa: F401  Register models on Base.metadata.

    if engine is not None:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        await ensure_default_workspace(engine)
        return

    if not get_settings().database_migrate_on_startup:
        logger.info("Database migrations on startup are disabled.")
        return
    # Alembic's env.py runs its own event loop, so migrations run in a worker thread.
    await asyncio.to_thread(run_migrations, get_settings().database_url)


def alembic_config(database_url: str):  # noqa: ANN201 - alembic is imported lazily
    """Alembic configuration pointing at this backend's migrations and the given database."""
    from alembic.config import Config

    config = Config(str(ALEMBIC_INI))
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    config.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    # Keep the app's logging configuration when migrating on startup.
    config.attributes["skip_logging_config"] = True
    return config


def run_migrations(database_url: str) -> None:
    """Upgrade the database to the latest revision.

    A database created before Alembic (tables exist, no version table) is first
    marked as being at the baseline revision, so its tables are not created twice.
    """
    from alembic import command

    config = alembic_config(database_url)
    if _needs_baseline_stamp(database_url):
        logger.info("Existing database without migration history: stamping %s.", BASELINE_REVISION)
        command.stamp(config, BASELINE_REVISION)
    command.upgrade(config, "head")


def _needs_baseline_stamp(database_url: str) -> bool:
    # Runs in a worker thread with no event loop of its own.
    return asyncio.run(_existing_tables_without_history(database_url))


async def _existing_tables_without_history(database_url: str) -> bool:
    """True when the app's tables exist but no revision is recorded.

    The version table may be missing, or present but empty (`alembic check` creates it empty).
    """
    from alembic.runtime.migration import MigrationContext
    from sqlalchemy import inspect
    from sqlalchemy.engine import Connection

    def check(sync_connection: Connection) -> bool:
        if "actions" not in inspect(sync_connection).get_table_names():
            return False
        return MigrationContext.configure(sync_connection).get_current_revision() is None

    engine = create_engine_for(database_url)
    try:
        async with engine.connect() as connection:
            return await connection.run_sync(check)
    finally:
        await engine.dispose()
