"""Persist the next scheduled run."""

import sqlalchemy as sa
from alembic.operations import Operations


def upgrade(op: Operations) -> None:
    table = "sign_task_configs"
    columns = sa.inspect(op.get_bind()).get_columns(table)
    if not any(c["name"] == "next_scheduled_at" for c in columns):
        op.add_column(table, sa.Column("next_scheduled_at", sa.DateTime()))
    op.create_index(
        "ix_sign_task_configs_next_scheduled_at",
        table,
        ["next_scheduled_at"],
        if_not_exists=True,
    )
