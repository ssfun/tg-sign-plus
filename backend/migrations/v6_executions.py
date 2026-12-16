"""One unfinished execution per task. Freeze the schema independent of future ORM changes."""

import sqlalchemy as sa
from alembic.operations import Operations


def upgrade(op: Operations) -> None:
    op.create_table(
        "sign_task_executions",
        sa.Column("account_name", sa.String(100), primary_key=True),
        sa.Column("task_name", sa.String(100), primary_key=True),
        sa.Column("run_id", sa.String(32), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=False),
        if_not_exists=True,
    )
