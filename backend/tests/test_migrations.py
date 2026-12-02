"""Alembic migrations: they build exactly the schema the models describe, and startup applies them."""

from pathlib import Path

import pytest
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, text

from app import main as main_module
from app.core.config import get_settings
from app.db.base import Base
from app.db.session import BASELINE_REVISION, run_migrations


def sqlite_url(path: Path) -> str:
    return f"sqlite:///{path}"


def current_revision(path: Path) -> str | None:
    engine = create_engine(sqlite_url(path))
    try:
        with engine.connect() as connection:
            return MigrationContext.configure(connection).get_current_revision()
    finally:
        engine.dispose()


def schema_differences(path: Path) -> list[object]:
    engine = create_engine(sqlite_url(path))
    try:
        with engine.connect() as connection:
            context = MigrationContext.configure(connection, opts={"compare_type": True})
            return compare_metadata(context, Base.metadata)
    finally:
        engine.dispose()


def test_migrations_match_the_models(tmp_path: Path) -> None:
    database = tmp_path / "fresh.db"

    run_migrations(sqlite_url(database))

    assert current_revision(database) is not None
    assert schema_differences(database) == []


def test_database_created_before_migrations_is_stamped_not_recreated(tmp_path: Path) -> None:
    database = tmp_path / "legacy.db"
    engine = create_engine(sqlite_url(database))
    Base.metadata.create_all(engine)  # How the app created tables before Alembic.
    with engine.begin() as connection:
        connection.execute(text("INSERT INTO autopilot_settings (id, enabled, auto_approve_enabled, "
                                "auto_approve_max_amount, updated_at) VALUES (1, 1, 0, '500.00', '2026-11-01')"))
    engine.dispose()

    run_migrations(sqlite_url(database))

    # Stamped at the baseline, then upgraded: the revision is recorded and nothing was recreated.
    assert current_revision(database) is not None
    assert current_revision(database) >= BASELINE_REVISION
    engine = create_engine(sqlite_url(database))
    with engine.connect() as connection:
        rows = connection.execute(text("SELECT COUNT(*) FROM autopilot_settings")).scalar_one()
    engine.dispose()
    assert rows == 1  # Existing data kept.


def test_empty_version_table_is_treated_as_no_history(tmp_path: Path) -> None:
    """`alembic check` on a pre-Alembic database leaves an empty alembic_version table behind."""
    database = tmp_path / "checked.db"
    engine = create_engine(sqlite_url(database))
    Base.metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)"))
    engine.dispose()

    run_migrations(sqlite_url(database))

    assert current_revision(database) is not None


def test_app_startup_applies_migrations(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    database = tmp_path / "startup.db"
    settings = get_settings()
    monkeypatch.setattr(settings, "database_url", sqlite_url(database))
    monkeypatch.setattr(settings, "database_migrate_on_startup", True)
    monkeypatch.setattr(settings, "autopilot_interval_minutes", 0)

    with TestClient(main_module.create_app()):
        pass

    assert "actions" in inspect(create_engine(sqlite_url(database))).get_table_names()
    assert current_revision(database) is not None
