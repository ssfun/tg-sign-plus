from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from backend.scheduler import task_job_change
from backend.services.sign_task_event_presets import (
    normalize_event_task_config,
    validate_writable_event_task_config,
)


class SignTaskManagementService:
    def __init__(self, config_repo, *, get_now, append_scheduler_log):
        self._config_repo = config_repo
        self._get_now = get_now
        self._append_scheduler_log = append_scheduler_log

    def list_tasks(
        self, get_last_run_infos, account_name: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        tasks = [
            normalize_event_task_config(t) for t in self._config_repo.list_configs(account_name, invalid=set())
        ]
        if tasks:
            summaries = get_last_run_infos(account_name)
            for task in tasks:
                latest = summaries.get((task["account_name"], task["name"]))
                if latest:
                    task["last_run"] = latest
        return tasks

    def get_task(
        self,
        task_name: str,
        account_name: Optional[str] = None,
        get_last_run_info=None,
    ) -> Optional[Dict[str, Any]]:
        task = self._config_repo.get_config(task_name, account_name)
        if not task:
            return None
        task = normalize_event_task_config(task)
        if get_last_run_info:
            try:
                latest = get_last_run_info(task_name, task["account_name"])
                if latest:
                    task["last_run"] = latest
            except Exception:
                logging.getLogger("backend.sign_tasks").warning(
                    "Unable to load latest run for %s/%s",
                    task["account_name"],
                    task_name,
                    exc_info=True,
                )
        return task

    def _save_task(self, task_name, config, *, create):
        config = validate_writable_event_task_config(config)
        account = config["account_name"]
        with task_job_change(account, task_name) as schedule:
            task = self._config_repo.save_config(
                task_name,
                account,
                config,
                create_only=create,
                update_only=not create,
                schedule=schedule,
            )
        if not create:
            schedule = task["range_start"] if task["execution_mode"] == "range" else task["sign_at"]
            self._append_scheduler_log(
                "scheduler_update.log",
                f"{self._get_now()}: Updated task {task_name} with cron {schedule}",
            )
        return task

    def create_task(
        self,
        *,
        task_name: str,
        sign_at: str,
        chats: List[Dict[str, Any]],
        random_seconds: int = 0,
        sign_interval: Optional[int] = None,
        retry_count: int = 0,
        account_name: str = "",
        execution_mode: str = "fixed",
        range_start: str = "",
        range_end: str = "",
    ) -> Dict[str, Any]:
        import random

        from backend.services.config import get_config_service

        if not account_name:
            raise ValueError("必须指定账号名称")

        if sign_interval is None:
            config_service = get_config_service()
            global_settings = config_service.get_global_settings()
            sign_interval = global_settings.get("sign_interval")

        if sign_interval is None:
            sign_interval = random.randint(1, 120)

        config = {
            "_version": 3,
            "account_name": account_name,
            "sign_at": sign_at,
            "random_seconds": random_seconds,
            "sign_interval": sign_interval,
            "retry_count": retry_count,
            "engine": "event",
            "chats": chats,
            "execution_mode": execution_mode,
            "range_start": range_start,
            "range_end": range_end,
            "enabled": True,
        }
        return self._save_task(task_name, config, create=True)

    def update_task(
        self,
        *,
        task_name: str,
        sign_at: Optional[str] = None,
        chats: Optional[List[Dict[str, Any]]] = None,
        random_seconds: Optional[int] = None,
        sign_interval: Optional[int] = None,
        retry_count: Optional[int] = None,
        account_name: Optional[str] = None,
        execution_mode: Optional[str] = None,
        range_start: Optional[str] = None,
        range_end: Optional[str] = None,
    ) -> Dict[str, Any]:
        existing = self.get_task(task_name, account_name)
        if not existing:
            raise LookupError(f"任务 {task_name} 不存在")

        config = {
            key: existing[key]
            for key in (
                "account_name",
                "sign_at",
                "random_seconds",
                "sign_interval",
                "retry_count",
                "chats",
                "execution_mode",
                "range_start",
                "range_end",
                "enabled",
            )
        }
        config["_version"] = 3
        changes = dict(
            sign_at=sign_at,
            chats=chats,
            random_seconds=random_seconds,
            sign_interval=sign_interval,
            retry_count=retry_count,
            execution_mode=execution_mode,
            range_start=range_start,
            range_end=range_end,
        )
        config.update({key: value for key, value in changes.items() if value is not None})
        return self._save_task(task_name, config, create=False)

    def set_task_enabled(self, task_name: str, account_name: str, enabled: bool) -> Dict[str, Any]:
        if not account_name:
            raise ValueError("切换自动调度必须指定账号名称")
        with task_job_change(account_name, task_name) as schedule:
            task = self._config_repo.set_enabled(
                task_name, account_name, enabled, schedule=schedule
            )
        return normalize_event_task_config(task)

    def delete_task(self, task_name: str, account_name: Optional[str] = None) -> bool:
        if not account_name:
            raise ValueError("删除任务必须指定账号名称")
        with task_job_change(account_name, task_name) as schedule:
            return self._config_repo.delete_config(task_name, account_name, schedule=schedule)
