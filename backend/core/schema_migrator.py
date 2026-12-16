"""Run Alembic operations under one lock and one application-owned version stamp."""

from datetime import UTC, datetime

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from backend.core.database import Base
from backend.migrations import LATEST_SCHEMA_VERSION, MIGRATIONS
from backend.models.sign_task_run import SignTaskExecution


def _utc_now_str() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _lock_and_read_version(conn: Connection) -> int:
    if conn.dialect.name == "sqlite":
        # sqlite3's legacy transaction mode does not begin a transaction on DDL.
        conn.exec_driver_sql("BEGIN IMMEDIATE")
    elif conn.dialect.name == "postgresql":
        # Lock before CREATE TABLE as the version row may not exist on first boot.
        conn.execute(
            text("SELECT pg_advisory_xact_lock(hashtext('tg_signer.schema_version'))")
        )
    conn.execute(
        text("""
        CREATE TABLE IF NOT EXISTS schema_version (
            id INTEGER PRIMARY KEY,
            version INTEGER NOT NULL,
            updated_at VARCHAR(64) NOT NULL
        )
    """)
    )
    version = conn.execute(
        text("SELECT version FROM schema_version WHERE id = 1")
    ).scalar()
    if version is None:
        conn.execute(
            text(
                "INSERT INTO schema_version (id, version, updated_at) VALUES (1, 0, :now)"
            ),
            {"now": _utc_now_str()},
        )
        return 0
    return int(version)


def get_current_schema_version(engine: Engine) -> int:
    with engine.begin() as conn:
        return _lock_and_read_version(conn)


def upgrade_schema(engine: Engine) -> int:
    with engine.begin() as conn:
        current = _lock_and_read_version(conn)
        if current > LATEST_SCHEMA_VERSION:
            raise RuntimeError(
                f"数据库 schema 版本 {current} 高于当前代码支持的版本 {LATEST_SCHEMA_VERSION}"
            )

        # Bootstrap missing legacy tables. Leave new tables to their own revisions.
        tables = list(Base.metadata.sorted_tables)
        if current < 6:
            tables.remove(SignTaskExecution.__table__)
        Base.metadata.create_all(bind=conn, tables=tables)
        op = Operations(MigrationContext.configure(conn))
        for target, upgrade in MIGRATIONS:
            if target <= current:
                continue
            upgrade(op)
            conn.execute(
                text(
                    "UPDATE schema_version SET version=:version, updated_at=:now WHERE id=1"
                ),
                {"version": target, "now": _utc_now_str()},
            )
            current = target
        return current
