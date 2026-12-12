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
from app.db.session import BASELINE_REVISION, alembic_config, run_migrations


def sqlite_url(path: Path) -> str:
    return f"sqlite:///{path}"


def current_revision(path: Path) -> str | None:
    engine = create_engine(sqlite_url(path))
    try:
        with engine.connect() as connection:
            return MigrationContext.configure(connection).get_current_revision()
    finally:
        engine.dispose()


def create_pre_alembic_database(path: Path, *, keep_empty_version_table: bool = False) -> None:
    """A database as the app created it before Alembic: the baseline tables, no recorded revision."""
    from alembic import command

    command.upgrade(alembic_config(sqlite_url(path)), BASELINE_REVISION)
    engine = create_engine(sqlite_url(path))
    with engine.begin() as connection:
        if keep_empty_version_table:
            connection.execute(text("DELETE FROM alembic_version"))
        else:
            connection.execute(text("DROP TABLE alembic_version"))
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
    create_pre_alembic_database(database)
    engine = create_engine(sqlite_url(database))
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
        workspaces = connection.execute(text("SELECT workspace_id FROM autopilot_settings")).scalars().all()
    engine.dispose()
    assert workspaces == ["default"]  # Existing data kept and moved to the default workspace.
    assert schema_differences(database) == []


def test_existing_paypal_connections_get_their_own_webhook_keys(tmp_path: Path) -> None:
    from alembic import command

    database = tmp_path / "connections.db"
    config = alembic_config(sqlite_url(database))
    command.upgrade(config, "0003_paypal_connections")
    engine = create_engine(sqlite_url(database))
    with engine.begin() as connection:
        connection.execute(text("INSERT INTO workspaces (id, name, uses_platform_paypal, created_at) "
                                "VALUES ('ws-2', 'Second', 0, '2026-12-01')"))
        for row_id, workspace in ((1, "default"), (2, "ws-2")):
            connection.execute(
                text("INSERT INTO paypal_connections (id, environment, client_id, client_secret_encrypted, "
                     "connected_by, created_at, updated_at, workspace_id) "
                     "VALUES (:id, 'sandbox', 'client', 'secret', 'user', '2026-12-01', '2026-12-01', :workspace)"),
                {"id": row_id, "workspace": workspace},
            )
    engine.dispose()

    command.upgrade(config, "head")

    engine = create_engine(sqlite_url(database))
    with engine.connect() as connection:
        keys = connection.execute(text("SELECT webhook_key FROM paypal_connections")).scalars().all()
    engine.dispose()
    assert len(set(keys)) == 2
    assert all(key and len(key) == 43 for key in keys)
    assert schema_differences(database) == []

    command.downgrade(config, "0003_paypal_connections")  # The downgrade keeps the connections.
    engine = create_engine(sqlite_url(database))
    with engine.connect() as connection:
        assert connection.execute(text("SELECT COUNT(*) FROM paypal_connections")).scalar() == 2
    engine.dispose()


def test_existing_workspaces_keep_the_server_timezone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from alembic import command

    monkeypatch.setattr(get_settings(), "business_timezone", "America/Chicago")
    database = tmp_path / "timezones.db"
    config = alembic_config(sqlite_url(database))
    command.upgrade(config, "0005_webhook_registration")

    command.upgrade(config, "head")

    engine = create_engine(sqlite_url(database))
    with engine.connect() as connection:
        zones = connection.execute(text("SELECT timezone FROM workspaces")).scalars().all()
    engine.dispose()
    assert zones == ["America/Chicago"]  # The default workspace, created by migration 0002.
    assert schema_differences(database) == []


def test_billing_moves_default_to_internal_and_starts_trials(tmp_path: Path) -> None:
    from datetime import datetime, timedelta, timezone

    from alembic import command

    database = tmp_path / "billing.db"
    config = alembic_config(sqlite_url(database))
    command.upgrade(config, "0008_invoice_announced_status")
    engine = create_engine(sqlite_url(database))
    with engine.begin() as connection:
        connection.execute(text("INSERT INTO workspaces (id, name, uses_platform_paypal, created_at, timezone) "
                                "VALUES ('ws-2', 'Second', 0, '2026-12-01', 'UTC')"))
    engine.dispose()

    before = datetime.now(timezone.utc)
    command.upgrade(config, "head")

    engine = create_engine(sqlite_url(database))
    with engine.connect() as connection:
        rows = {
            row.id: row
            for row in connection.execute(text("SELECT id, plan, trial_ends_at, subscription_status FROM workspaces"))
        }
    engine.dispose()
    assert rows["default"].plan == "internal"
    assert rows["default"].trial_ends_at is None
    assert rows["ws-2"].plan == "trial"
    assert rows["ws-2"].subscription_status is None
    trial_ends_at = datetime.fromisoformat(str(rows["ws-2"].trial_ends_at)).replace(tzinfo=timezone.utc)
    assert before + timedelta(days=7) - timedelta(minutes=1) < trial_ends_at < before + timedelta(days=7, minutes=1)
    assert schema_differences(database) == []

    command.downgrade(config, "0008_invoice_announced_status")  # The downgrade keeps the workspaces.
    engine = create_engine(sqlite_url(database))
    with engine.connect() as connection:
        assert connection.execute(text("SELECT COUNT(*) FROM workspaces")).scalar() == 2
    engine.dispose()


def test_empty_version_table_is_treated_as_no_history(tmp_path: Path) -> None:
    """`alembic check` on a pre-Alembic database leaves an empty alembic_version table behind."""
    database = tmp_path / "checked.db"
    create_pre_alembic_database(database, keep_empty_version_table=True)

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
