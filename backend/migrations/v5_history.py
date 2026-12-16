"""Add cached history summaries and lookup indexes."""

import sqlalchemy as sa
from alembic.operations import Operations


def upgrade(op: Operations) -> None:
    table = "sign_task_runs"
    columns = sa.inspect(op.get_bind()).get_columns(table)
    if not any(c["name"] == "summary_json" for c in columns):
        op.add_column(table, sa.Column("summary_json", sa.Text()))
    for name, table_name, fields in (
        (
            "ix_sign_task_runs_account_task_time",
            table,
            ["account_name", "task_name", "created_at", "id"],
        ),
        ("ix_sign_task_runs_account_time", table, ["account_name", "created_at", "id"]),
        ("ix_sign_task_runs_created_at", table, ["created_at"]),
        ("ix_refresh_tokens_expires_at", "refresh_tokens", ["expires_at"]),
    ):
        op.create_index(name, table_name, fields, if_not_exists=True)
