"""Shared upgrade scenarios for disposable SQLite and PostgreSQL databases."""

from sqlalchemy import event, inspect


def verify_migration_recovery(engine):
    from backend.core.schema_migrator import upgrade_schema
    from backend.models.sign_task_run import SignTaskRun

    with engine.begin() as db:
        db.execute(
            SignTaskRun.__table__.insert(),
            dict(
                account_name="fixture",
                task_name="legacy",
                success=True,
                message="preserved",
            ),
        )
        db.exec_driver_sql("ALTER TABLE sign_task_runs DROP COLUMN summary_json")
        db.exec_driver_sql("DROP INDEX ix_sign_task_runs_account_task_time")
        db.exec_driver_sql("UPDATE schema_version SET version=4 WHERE id=1")

    def interrupt(conn, cursor, statement, *args):
        if (
            statement.startswith("CREATE INDEX")
            and "ix_sign_task_runs_account_task_time" in statement
        ):
            raise RuntimeError("interrupted migration")

    event.listen(engine, "before_cursor_execute", interrupt)
    try:
        upgrade_schema(engine)
    except RuntimeError as error:
        assert str(error) == "interrupted migration"
    else:
        raise AssertionError("expected migration failure")
    finally:
        event.remove(engine, "before_cursor_execute", interrupt)

    assert "summary_json" not in {
        c["name"] for c in inspect(engine).get_columns("sign_task_runs")
    }
    with engine.connect() as db:
        assert (
            db.exec_driver_sql("SELECT version FROM schema_version").scalar_one() == 4
        )
    assert upgrade_schema(engine) == 6
    assert upgrade_schema(engine) == 6
    assert "ix_sign_task_runs_account_task_time" in {
        i["name"] for i in inspect(engine).get_indexes("sign_task_runs")
    }
    assert "alembic_version" not in inspect(engine).get_table_names()
    with engine.begin() as db:
        assert (
            db.exec_driver_sql(
                "SELECT message FROM sign_task_runs WHERE account_name='fixture'"
            ).scalar_one()
            == "preserved"
        )
        db.exec_driver_sql("DELETE FROM sign_task_runs WHERE account_name='fixture'")
        db.exec_driver_sql("UPDATE schema_version SET version=7 WHERE id=1")
    try:
        upgrade_schema(engine)
    except RuntimeError as error:
        assert "版本 7" in str(error)
    else:
        raise AssertionError("accepted a future schema")
    with engine.begin() as db:
        assert (
            db.exec_driver_sql("SELECT version FROM schema_version").scalar_one() == 7
        )
        db.exec_driver_sql("UPDATE schema_version SET version=6 WHERE id=1")
    return {"rollback": True, "retry": True, "preserved": True, "future_rejected": True}
