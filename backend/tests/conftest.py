"""Shared pytest fixtures: every test gets its own empty database.

By default each test uses a temporary SQLite file. Set TEST_DATABASE_URL to a
PostgreSQL database (CI does) to run the same tests against PostgreSQL; its
tables are dropped and recreated for every test.
"""

import asyncio
import os
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.db import models  # noqa: F401  Register models on Base.metadata.
from app.db.base import Base
from app.db.session import get_session, init_db, normalize_database_url
from app.main import app

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "").strip()


async def _reset_server_database(engine: AsyncEngine) -> None:
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.drop_all)
        await connection.run_sync(Base.metadata.create_all)


@pytest.fixture(autouse=True)
def db_sessionmaker(tmp_path: Path) -> Iterator[async_sessionmaker[AsyncSession]]:
    if TEST_DATABASE_URL:
        engine = create_async_engine(normalize_database_url(TEST_DATABASE_URL), poolclass=NullPool)
        asyncio.run(_reset_server_database(engine))
    else:
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'test.db'}", poolclass=NullPool)
        asyncio.run(init_db(engine))
    sessionmaker = async_sessionmaker(engine, expire_on_commit=False)

    async def override_get_session() -> AsyncIterator[AsyncSession]:
        async with sessionmaker() as session:
            yield session

    app.dependency_overrides[get_session] = override_get_session
    yield sessionmaker
    app.dependency_overrides.clear()
    asyncio.run(engine.dispose())
