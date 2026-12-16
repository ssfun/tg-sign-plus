"""Account-scoped task configuration and cached run metadata."""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from backend.models.sign_task_config import SignTaskConfig
from backend.models.sign_task_run import SignTaskExecution, SignTaskRun
from backend.services.sign_task_run_summary import compact_run_entry

Schedule = Callable[[dict], datetime | None]


class TaskConflict(ValueError):
    """A task name is ambiguous or already taken within the account."""


def _task(db, task_name, account_name, *, lock=False):
    query = db.query(SignTaskConfig).filter_by(task_name=task_name)
    if account_name:
        query = query.filter_by(account_name=account_name)
    if lock:
        query = query.with_for_update()
    rows = query.limit(2).all()
    if len(rows) > 1:
        raise TaskConflict("多个账号存在同名任务，请指定 account_name")
    return rows[0] if rows else None


def _cache(row, summary):
    config = json.loads(row.config_json or "{}")
    if summary is None:
        if "last_run" not in config:
            return
        del config["last_run"]
    else:
        config["last_run"] = summary
    row.config_json = json.dumps(config, ensure_ascii=False)


def set_cached_run(db, task_name, account_name, summary):
    row = (
        db.query(SignTaskConfig)
        .filter_by(
            task_name=task_name,
            account_name=account_name,
        )
        .with_for_update()
        .first()
    )
    if row is not None:
        _cache(row, summary)


def clear_cached_runs(db, account_name):
    rows = db.query(SignTaskConfig).filter_by(account_name=account_name).with_for_update()
    for row in rows:
        _cache(row, None)


class DatabaseSignTaskConfigRepo:
    def __init__(self, session_factory):
        self._session_factory = session_factory

    @contextmanager
    def _write(self):
        with self._session_factory.begin() as db:
            # SQLite ignores SELECT FOR UPDATE. Reserve its writer before
            # reading config_json so a concurrent clear cannot be undone.
            if db.get_bind().dialect.name == "sqlite":
                db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            yield db

    def _schedule(self, db, row, schedule: Schedule | None) -> dict:
        task = self._row_to_dict(row)
        if schedule is None:
            return task
        plan_input = task
        if row.enabled and task["execution_mode"] == "range":
            # A cache savepoint may have failed. Consult the authoritative
            # timestamp before deciding whether this window needs a run.
            latest = (
                db.query(func.max(SignTaskRun.created_at))
                .filter_by(account_name=row.account_name, task_name=row.task_name)
                .scalar()
            )
            if latest:
                plan_input = dict(task, last_run={"time": latest.isoformat()})
        planned = schedule(plan_input)
        row.next_scheduled_at = (
            planned.astimezone(timezone.utc).replace(tzinfo=None) if planned else None
        )
        task["next_scheduled_at"] = row.next_scheduled_at.isoformat() if planned else None
        return task

    def exists(self, task_name: str, account_name: str) -> bool:
        with self._session_factory() as db:
            return (
                db.query(SignTaskConfig.id)
                .filter_by(task_name=task_name, account_name=account_name)
                .first()
                is not None
            )

    def get_revision(self, task_name: str, account_name: str) -> str | None:
        with self._session_factory() as db:
            stamp = (
                db.query(SignTaskConfig.updated_at)
                .filter_by(task_name=task_name, account_name=account_name)
                .scalar()
            )
            return stamp.isoformat() if stamp else None

    def count_by_account(self) -> dict[str, int]:
        with self._session_factory() as db:
            return dict(
                db.query(SignTaskConfig.account_name, func.count())
                .group_by(SignTaskConfig.account_name)
                .all()
            )

    def task_names(self) -> list[str]:
        with self._session_factory() as db:
            return sorted(name for (name,) in db.query(SignTaskConfig.task_name).distinct())

    def list_configs(
        self, account_name: str | None = None, *, invalid: set[tuple[str, str]] | None = None
    ) -> list[dict]:
        """Only callers that collect invalid keys may read a partial list."""
        with self._session_factory() as db:
            query = db.query(SignTaskConfig)
            if account_name:
                query = query.filter_by(account_name=account_name)
            rows = query.order_by(SignTaskConfig.account_name, SignTaskConfig.task_name)
            tasks = []
            for row in rows:
                try:
                    tasks.append(self._row_to_dict(row))
                except (ValueError, RecursionError):
                    if invalid is None:
                        raise
                    invalid.add((row.account_name, row.task_name))
            return tasks

    def get_config(self, task_name: str, account_name: str | None = None) -> dict | None:
        with self._session_factory() as db:
            row = _task(db, task_name, account_name)
            return self._row_to_dict(row) if row else None

    def save_config(
        self,
        task_name: str,
        account_name: str,
        config: dict,
        *,
        create_only: bool = False,
        update_only: bool = False,
        schedule: Schedule | None = None,
    ) -> dict:
        if not account_name:
            raise ValueError("保存任务必须指定账号名称")
        payload = dict(config)
        payload.pop("account_name", None)
        sign_at = str(payload.pop("sign_at", "") or "")
        enabled = bool(payload.pop("enabled", True))
        if isinstance(payload.get("last_run"), dict):
            payload["last_run"] = compact_run_entry(payload["last_run"])
        try:
            with self._write() as db:
                row = None if create_only else _task(db, task_name, account_name, lock=True)
                if row is None:
                    if update_only:
                        raise TaskConflict("任务已被删除，请刷新")
                    row = SignTaskConfig(account_name=account_name, task_name=task_name)
                    db.add(row)
                else:
                    previous = json.loads(row.config_json or "{}")
                    if "last_run" not in payload and previous.get("last_run"):
                        payload["last_run"] = previous["last_run"]
                    if (
                        not enabled
                        or payload.get("execution_mode") != "range"
                        or any(
                            previous.get(key) != payload.get(key)
                            for key in ("execution_mode", "range_start", "range_end")
                        )
                    ):
                        row.next_scheduled_at = None
                row.config_json = json.dumps(payload, ensure_ascii=False, allow_nan=False)
                row.sign_at = sign_at
                row.enabled = enabled
                # Enforce uniqueness before changing any in-memory job.
                db.flush()
                return self._schedule(db, row, schedule)
        except IntegrityError:
            if create_only and self.exists(task_name, account_name):
                raise TaskConflict("此账号已存在同名任务") from None
            raise

    def delete_config(
        self, task_name: str, account_name: str | None = None, *, schedule: Schedule | None = None
    ) -> bool:
        with self._write() as db:
            row = _task(db, task_name, account_name, lock=True)
            if row is None:
                return False
            db.delete(row)
            if schedule:
                schedule({"name": task_name, "account_name": row.account_name, "enabled": False})
            return True

    def update_last_run(self, task_name: str, account_name: str, last_run: dict) -> None:
        with self._write() as db:
            set_cached_run(db, task_name, account_name, compact_run_entry(last_run))

    def clear_last_run(self, task_name: str, account_name: str) -> None:
        with self._write() as db:
            set_cached_run(db, task_name, account_name, None)

    def update_next_scheduled_at(
        self, task_name: str, account_name: str, next_scheduled_at: datetime | None
    ) -> None:
        if next_scheduled_at is not None and next_scheduled_at.tzinfo:
            next_scheduled_at = next_scheduled_at.astimezone(timezone.utc).replace(tzinfo=None)
        with self._session_factory.begin() as db:
            query = db.query(SignTaskConfig).filter_by(
                account_name=account_name, task_name=task_name
            )
            if next_scheduled_at is None:
                query = query.filter(SignTaskConfig.next_scheduled_at.isnot(None))
            query.update({"next_scheduled_at": next_scheduled_at}, synchronize_session=False)

    def claim_run(
        self, task_name: str, account_name: str, *, scheduled: bool = False,
        expected_at: datetime | None = None,
    ) -> str | None:
        """Reserve a run and consume its one-shot timer in the same transaction."""
        with self._write() as db:
            row = _task(db, task_name, account_name, lock=True)
            if row is None:
                if scheduled:
                    return None
                raise ValueError(f"任务 {task_name} 不存在")
            if scheduled and not row.enabled:
                return None
            if db.get(SignTaskExecution, (account_name, task_name)) is not None:
                return None
            if expected_at is not None:
                if row.next_scheduled_at != expected_at.astimezone(timezone.utc).replace(tzinfo=None):
                    return None
                row.next_scheduled_at = None
            run_id = uuid.uuid4().hex
            db.add(SignTaskExecution(account_name=account_name, task_name=task_name, run_id=run_id))
            return run_id

    def set_enabled(
        self, task_name: str, account_name: str, enabled: bool, *, schedule: Schedule | None = None
    ) -> dict:
        with self._write() as db:
            row = _task(db, task_name, account_name, lock=True)
            if row is None:
                raise ValueError(f"任务 {task_name} 不存在")
            row.enabled = enabled
            if not enabled:
                row.next_scheduled_at = None
            return self._schedule(db, row, schedule)

    @staticmethod
    def _row_to_dict(row) -> Dict[str, Any]:
        config = json.loads(row.config_json)
        if not isinstance(config, dict):
            raise ValueError("任务配置必须是 JSON 对象")
        chats = config.get("chats", [])
        if not isinstance(chats, list) or not all(isinstance(chat, dict) for chat in chats):
            raise ValueError("任务会话配置必须是对象列表")
        if any(config.get(key) is not None and not isinstance(config[key], str)
               for key in ("execution_mode", "range_start", "range_end")):
            raise ValueError("任务调度字段类型错误")
        return {
            "name": row.task_name,
            "account_name": row.account_name,
            "sign_at": row.sign_at or "",
            "random_seconds": config.get("random_seconds", 0),
            "sign_interval": config.get("sign_interval", 1),
            "retry_count": config.get("retry_count", 0),
            "engine": "event",
            "chats": chats,
            "enabled": row.enabled,
            "last_run": compact_run_entry(config["last_run"])
            if isinstance(config.get("last_run"), dict)
            else None,
            "execution_mode": config.get("execution_mode", "fixed"),
            "range_start": config.get("range_start", ""),
            "range_end": config.get("range_end", ""),
            "next_scheduled_at": row.next_scheduled_at.isoformat()
            if row.next_scheduled_at
            else None,
        }


_repo: Optional[DatabaseSignTaskConfigRepo] = None


def get_sign_task_config_repo() -> DatabaseSignTaskConfigRepo:
    """获取 SignTask 配置存储实例（单例）"""
    global _repo
    if _repo is not None:
        return _repo

    from backend.core.database import get_session_local

    _repo = DatabaseSignTaskConfigRepo(get_session_local())
    return _repo
