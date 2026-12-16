from __future__ import annotations

from sqlalchemy import Boolean, Column, DateTime, Index, Integer, String, Text

from backend.core.database import Base
from backend.utils.timezone import utcnow_naive


class SignTaskRun(Base):
    __tablename__ = "sign_task_runs"
    __table_args__ = (
        Index("ix_sign_task_runs_account_task_time", "account_name", "task_name", "created_at", "id"),
        Index("ix_sign_task_runs_account_time", "account_name", "created_at", "id"),
        Index("ix_sign_task_runs_created_at", "created_at"),
    )

    id = Column(Integer, primary_key=True)
    account_name = Column(String(100), nullable=False, index=True)
    task_name = Column(String(100), nullable=False, index=True)
    success = Column(Boolean, nullable=False)
    message = Column(Text, nullable=True)
    flow_logs = Column(Text, nullable=True)  # 兼容旧版字符串日志 JSON
    flow_items = Column(Text, nullable=True)  # 结构化步骤日志 JSON
    summary_json = Column(Text, nullable=True)  # 列表摘要，旧记录按需兼容
    flow_truncated = Column(Boolean, default=False, nullable=False)
    flow_line_count = Column(Integer, default=0, nullable=False)
    created_at = Column(DateTime, default=utcnow_naive, nullable=False)


class SignTaskExecution(Base):
    """One unfinalized run per account/task. Never stores session credentials."""

    __tablename__ = "sign_task_executions"

    account_name = Column(String(100), primary_key=True)
    task_name = Column(String(100), primary_key=True)
    run_id = Column(String(32), nullable=False)
    started_at = Column(DateTime, default=utcnow_naive, nullable=False)
