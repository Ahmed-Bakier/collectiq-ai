"""Shared pytest fixtures: every test gets its own empty database.

By default each test uses a temporary SQLite file. Set TEST_DATABASE_URL to a
PostgreSQL database (CI does) to run the same tests against PostgreSQL; its
tables are dropped and recreated for every test.
"""

import asyncio
import os
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

from typing import Annotated

import pytest
from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.api.dependencies import get_payment_check_runner
from app.api.workspace import (
    get_default_workspace_session,
    get_session,
    get_webhook_session,
    get_webhook_workspace_id,
    get_workspace_id,
)
from app.core.config import get_settings
from app.db import models  # noqa: F401  Register models on Base.metadata.
from app.db.base import Base
from app.db.session import (
    ensure_default_workspace,
    get_all_workspaces_session,
    get_directory_session,
    init_db,
    normalize_database_url,
)
from app.db.tenancy import ALL_WORKSPACES, DEFAULT_WORKSPACE_ID, workspace_info
from app.main import app

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "").strip()


async def _reset_server_database(engine: AsyncEngine) -> None:
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.drop_all)
        await connection.run_sync(Base.metadata.create_all)
    await ensure_default_workspace(engine)


@pytest.fixture(autouse=True)
def db_sessionmaker(tmp_path: Path) -> Iterator[async_sessionmaker[AsyncSession]]:
    if TEST_DATABASE_URL:
        engine = create_async_engine(normalize_database_url(TEST_DATABASE_URL), poolclass=NullPool)
        asyncio.run(_reset_server_database(engine))
    else:
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'test.db'}", poolclass=NullPool)
        asyncio.run(init_db(engine))
    # Sessions opened directly by tests work in the default workspace.
    sessionmaker = async_sessionmaker(engine, expire_on_commit=False, info=workspace_info(DEFAULT_WORKSPACE_ID))

    async def override_get_session(
        workspace_id: Annotated[str, Depends(get_workspace_id)],
    ) -> AsyncIterator[AsyncSession]:
        async with sessionmaker(info=workspace_info(workspace_id)) as session:
            yield session

    async def override_get_default_workspace_session() -> AsyncIterator[AsyncSession]:
        async with sessionmaker() as session:
            yield session

    # The workspaces table is not workspace-scoped: a session without a workspace.
    directory_sessionmaker = async_sessionmaker(engine, expire_on_commit=False)

    async def override_get_directory_session() -> AsyncIterator[AsyncSession]:
        async with directory_sessionmaker() as session:
            yield session

    async def override_get_all_workspaces_session() -> AsyncIterator[AsyncSession]:
        async with sessionmaker(info={ALL_WORKSPACES: True}) as session:
            yield session

    async def override_get_webhook_session(
        workspace_id: Annotated[str, Depends(get_webhook_workspace_id)],
    ) -> AsyncIterator[AsyncSession]:
        async with sessionmaker(info=workspace_info(workspace_id)) as session:
            yield session

    app.dependency_overrides[get_session] = override_get_session
    app.dependency_overrides[get_default_workspace_session] = override_get_default_workspace_session
    app.dependency_overrides[get_directory_session] = override_get_directory_session
    app.dependency_overrides[get_all_workspaces_session] = override_get_all_workspaces_session
    app.dependency_overrides[get_webhook_session] = override_get_webhook_session

    # Background payment checks after a request would use the real database: off by default.
    async def no_background_payment_check(workspace_id: str, api: object) -> None:
        return None

    app.dependency_overrides[get_payment_check_runner] = lambda: no_background_payment_check
    yield sessionmaker
    app.dependency_overrides.clear()
    asyncio.run(engine.dispose())


@pytest.fixture(autouse=True)
def sign_in_off(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Tests run with sign-in off (local development mode) unless a test turns it on."""
    monkeypatch.setenv("CLERK_SECRET_KEY", "")
    monkeypatch.setenv("APP_ENV", "development")
    # The daily demo reset calls PayPal in the background: off unless a test turns it on.
    monkeypatch.setenv("DEMO_DAILY_RESET", "false")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()
