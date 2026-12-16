"""Append-only revisions keyed by the existing schema_version number."""

from . import legacy, v4_schedule, v5_history, v6_executions

MIGRATIONS = (
    (1, legacy.upgrade_to_v1),
    (2, legacy.upgrade_to_v2),
    (3, legacy.upgrade_to_v3),
    (4, v4_schedule.upgrade),
    (5, v5_history.upgrade),
    (6, v6_executions.upgrade),
)
LATEST_SCHEMA_VERSION = len(MIGRATIONS)
if tuple(version for version, _ in MIGRATIONS) != tuple(
    range(1, LATEST_SCHEMA_VERSION + 1)
):
    raise RuntimeError("数据库迁移版本必须从 1 开始连续递增")
