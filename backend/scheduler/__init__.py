from __future__ import annotations

import asyncio
import json
import logging
import random
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger

scheduler: AsyncIOScheduler | None = None
_sync_failures: set[tuple[str, str]] = set()


def create_cron_trigger(cron_str: str) -> CronTrigger:
    """自动解析格式并创建 CronTrigger，支持 5位和6位 cron 表达式以及 HH:MM 或 HH:MM:SS"""
    if ":" in cron_str:
        parts = cron_str.split(":")
        try:
            if len(parts) == 2:
                hour, minute = parts
                cron_str = f"0 {int(minute)} {int(hour)} * * *"
            elif len(parts) == 3:
                hour, minute, second = parts
                cron_str = f"{int(second)} {int(minute)} {int(hour)} * * *"
        except ValueError:
            pass

    parts = cron_str.split()
    if len(parts) == 6:
        return CronTrigger(
            timezone=_get_scheduler_timezone(),
            second=parts[0],
            minute=parts[1],
            hour=parts[2],
            day=parts[3],
            month=parts[4],
            day_of_week=parts[5],
        )
    return CronTrigger.from_crontab(cron_str, timezone=_get_scheduler_timezone())


def _get_scheduler_logger() -> logging.Logger:
    return logging.getLogger("backend.scheduler")


def _get_scheduler_timezone() -> ZoneInfo:
    from backend.core.config import get_settings

    settings = get_settings()
    try:
        return ZoneInfo(settings.timezone)
    except Exception:
        return ZoneInfo("UTC")


def _parse_range_datetime(value: str, now: datetime) -> datetime | None:
    for fmt in ("%H:%M", "%H:%M:%S"):
        try:
            parsed = datetime.strptime(value, fmt)
            return now.replace(
                hour=parsed.hour,
                minute=parsed.minute,
                second=parsed.second,
                microsecond=0,
            )
        except ValueError:
            continue
    return None


def _parse_range_window(
    range_start_str: str, range_end_str: str, now: datetime
) -> tuple[datetime, datetime] | None:
    start_dt = _parse_range_datetime(range_start_str, now)
    end_dt = _parse_range_datetime(range_end_str, now)
    if start_dt is None or end_dt is None:
        return None
    if end_dt < start_dt:
        if now <= end_dt:
            start_dt -= timedelta(days=1)
        else:
            end_dt += timedelta(days=1)
    return start_dt, end_dt


def _parse_last_run_time(last_run: dict | None) -> datetime | None:
    if not isinstance(last_run, dict):
        return None
    raw = last_run.get("time")
    if not raw or not isinstance(raw, str):
        return None
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _ran_in_window(task: dict, now: datetime) -> bool:
    last = _parse_last_run_time(task.get("last_run"))
    if last is None:
        return False
    window = _parse_range_window(task.get("range_start") or "", task.get("range_end") or "", now)
    if window and window[0].date() != window[1].date():
        return window[0] <= last <= window[1]
    return last.astimezone(now.tzinfo).date() == now.date()


def _cron_job_id(account_name: str, task_name: str) -> str:
    return "sign-" + json.dumps(
        [account_name, task_name], ensure_ascii=True, separators=(",", ":")
    )


def _range_execution_job_id(account_name: str, task_name: str) -> str:
    return "sign-exec-" + json.dumps(
        [account_name, task_name], ensure_ascii=True, separators=(",", ":")
    )


def _parse_scheduled_time(value: str | None) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _update_next_scheduled_at(
    task_name: str, account_name: str, next_scheduled_at: datetime | None
) -> None:
    from backend.repositories.sign_task_config_repo import get_sign_task_config_repo

    config_repo = get_sign_task_config_repo()
    config_repo.update_next_scheduled_at(task_name, account_name, next_scheduled_at)


def _remove_range_execution_job(account_name: str, task_name: str) -> None:
    if scheduler is None:
        return
    job_id = _range_execution_job_id(account_name, task_name)
    if scheduler.get_job(job_id):
        scheduler.remove_job(job_id)


def _schedule_range_execution(
    account_name: str,
    task_name: str,
    actual_run_time: datetime,
    *, restore: bool = False,
) -> None:
    logger = _get_scheduler_logger()
    if scheduler is None:
        return

    job_id = _range_execution_job_id(account_name, task_name)
    scheduler.add_job(
        _execute_sign_task,
        trigger=DateTrigger(run_date=actual_run_time),
        kwargs={"expected_at": actual_run_time.astimezone(timezone.utc)},
        id=job_id,
        args=[account_name, task_name],
        replace_existing=True,
    )
    if not restore:
        try:
            _update_next_scheduled_at(task_name, account_name, actual_run_time.astimezone(timezone.utc))
        except Exception:
            _remove_range_execution_job(account_name, task_name)
            raise
    logger.info(
        "Scheduler: 已登记一次性执行任务 id=%s run_at=%s",
        job_id,
        actual_run_time.isoformat(),
    )


async def _execute_sign_task(account_name: str, task_name: str, *, expected_at: datetime | None = None) -> None:
    """实际执行签到任务"""
    from backend.services.sign_tasks import get_sign_task_service

    logger = _get_scheduler_logger()
    try:
        service = get_sign_task_service()
        run_id = await service.reserve_run(
            account_name, task_name, scheduled=True, expected_at=expected_at
        )
        if run_id is None:
            return
        logger.info("Scheduler: 开始执行签到任务 %s (账号: %s)", task_name, account_name)
        result = await service.run_task_with_logs(account_name, task_name, run_id=run_id)
        if result.get("success"):
            logger.info(f"Scheduler: 任务 {task_name} 执行成功")
        else:
            logger.error(f"Scheduler: 任务 {task_name} 执行失败: {result.get('error')}")
    except Exception as e:
        logger.error(f"Scheduler: 执行签到任务 {task_name} 失败: {e}", exc_info=True)


async def _job_run_sign_task(
    account_name: str, task_name: str, skip_range_delay: bool = False
) -> None:
    """运行签到任务的 Job 包装器 - 重构为预计算调度时间"""
    from backend.services.sign_tasks import get_sign_task_service

    logger = _get_scheduler_logger()
    try:
        sign_task_service = get_sign_task_service()
        task_config = sign_task_service.get_task(task_name, account_name)

        if not task_config:
            logger.warning(
                f"Scheduler: 任务 {task_name} (账号: {account_name}) 配置不存在"
            )
            return

        if not task_config.get("enabled", True):
            return

        if not skip_range_delay and task_config.get("execution_mode") == "range":
            range_start_str = task_config.get("range_start")
            range_end_str = task_config.get("range_end")
            existing_scheduled_at = _parse_scheduled_time(
                task_config.get("next_scheduled_at")
            )
            now_utc = datetime.now(timezone.utc)

            if existing_scheduled_at and existing_scheduled_at > now_utc:
                if scheduler and scheduler.get_job(
                    _range_execution_job_id(account_name, task_name)
                ):
                    logger.info(
                        "Scheduler: 任务 %s 已存在预计执行时间 %s，跳过重新随机",
                        task_name,
                        existing_scheduled_at.isoformat(),
                    )
                    return

            if range_start_str and range_end_str:
                try:
                    tz = _get_scheduler_timezone()
                    now = datetime.now(tz)
                    window = _parse_range_window(range_start_str, range_end_str, now)

                    if window is not None:
                        start_dt, end_dt = window
                        if end_dt > start_dt and not start_dt <= now <= end_dt:
                            return
                        if end_dt > start_dt:
                            start_dt = max(start_dt, now)
                        total_seconds = (end_dt - start_dt).total_seconds()

                        if total_seconds > 0:
                            random_offset = random.uniform(0, total_seconds)
                            actual_run_time = start_dt + timedelta(
                                seconds=random_offset
                            )
                            _schedule_range_execution(
                                account_name, task_name, actual_run_time
                            )
                            logger.info(
                                f"Scheduler: 任务 {task_name} 已调度到 {actual_run_time.strftime('%H:%M:%S')} "
                                f"(窗口: {range_start_str} - {range_end_str}, 延迟: {int(random_offset)}秒)"
                            )
                            return
                except Exception as e:
                    logger.error(
                        f"Scheduler: 预计算调度时间失败: {e}，将立即执行", exc_info=True
                    )

        await _execute_sign_task(account_name, task_name)

    except Exception as e:
        logger.error(f"Scheduler: 运行签到任务 {task_name} 失败: {e}", exc_info=True)


def _range_plan(task: dict, *, catch_up: bool) -> datetime | None:
    """Keep a valid plan, or sample the part of the active window still ahead."""
    now = datetime.now(_get_scheduler_timezone())
    pending = _parse_scheduled_time(task.get("next_scheduled_at"))
    if pending and pending > now.astimezone(timezone.utc):
        local = pending.astimezone(now.tzinfo)
        window = _parse_range_window(task["range_start"], task["range_end"], local)
        if window and window[0] <= local <= window[1] and not _ran_in_window(task, local):
            return pending
    if not catch_up:
        return None
    window = _parse_range_window(task["range_start"], task["range_end"], now)
    if not window or not window[0] <= now < window[1] or _ran_in_window(task, now):
        return None
    remaining = (window[1] - now).total_seconds()
    return now + timedelta(seconds=random.uniform(0, remaining))


def _log_scheduler_sync_summary(sign_tasks: list[dict]) -> None:
    if scheduler is None:
        return

    from backend.core.config import get_settings

    logger = _get_scheduler_logger()
    settings = get_settings()
    all_jobs = scheduler.get_jobs()
    logger.info(
        "Scheduler: 同步完成 timezone=%s sign_tasks=%s total_jobs=%s",
        settings.timezone,
        len(sign_tasks),
        len(all_jobs),
    )

    for st in sign_tasks:
        job_id = _cron_job_id(st["account_name"], st["name"])
        job = scheduler.get_job(job_id)
        next_run = (
            job.next_run_time.isoformat() if job and job.next_run_time else "None"
        )
        if (
            st.get("execution_mode") == "range"
            and st.get("range_start")
            and st.get("range_end")
        ):
            schedule_desc = f"{st['range_start']} - {st['range_end']}"
        else:
            schedule_desc = st.get("sign_at", "")
        logger.info(
            "Scheduler: 已加载签到任务 id=%s mode=%s schedule=%s next_run=%s enabled=%s",
            job_id,
            st.get("execution_mode", "fixed"),
            schedule_desc,
            next_run,
            st.get("enabled", True),
        )


def get_scheduler_status(account_name: str | None = None) -> dict[str, object]:
    from backend.core.config import get_settings
    from backend.services.sign_tasks import get_sign_task_service

    settings = get_settings()
    jobs = scheduler.get_jobs() if scheduler else []
    sign_jobs = [
        job
        for job in jobs
        if job.id.startswith("sign-") and not job.id.startswith("sign-exec-")
    ]

    sign_task_service = get_sign_task_service()
    invalid = set()
    sign_tasks = sign_task_service.list_task_configs(account_name, invalid=invalid)
    if account_name:
        sign_jobs = [job for job in sign_jobs if job.args and job.args[0] == account_name]

    sign_task_statuses: list[dict[str, object]] = []
    for st in sign_tasks:
        job_id = _cron_job_id(st["account_name"], st["name"])
        job = scheduler.get_job(job_id) if scheduler else None
        execution_job = (
            scheduler.get_job(_range_execution_job_id(st["account_name"], st["name"]))
            if scheduler and st.get("execution_mode") == "range"
            else None
        )
        cron_next_run = (
            job.next_run_time.isoformat() if job and job.next_run_time else None
        )
        execution_next_run = (
            execution_job.next_run_time.isoformat()
            if execution_job and execution_job.next_run_time
            else None
        )

        sign_task_statuses.append(
            {
                "job_id": job_id,
                "account_name": st.get("account_name", ""),
                "task_name": st.get("name", ""),
                "enabled": bool(st.get("enabled", True)),
                "execution_mode": st.get("execution_mode") or "fixed",
                "schedule": (
                    f"{st.get('range_start')} - {st.get('range_end')}"
                    if st.get("execution_mode") == "range"
                    and st.get("range_start")
                    and st.get("range_end")
                    else st.get("sign_at", "")
                ),
                "next_run": cron_next_run,
                "next_scheduled_at": execution_next_run,
                "effective_next_run": execution_next_run or cron_next_run,
                "execution_job_exists": execution_job is not None,
                "job_exists": job is not None,
            }
        )

    return {
        "timezone": settings.timezone,
        "running": scheduler is not None,
        "sync_failures": sum(1 for account, _ in _sync_failures | invalid if not account_name or account == account_name),
        "pending_history": sign_task_service.pending_history_count(account_name),
        "total_jobs": len(jobs),
        "sign_job_count": len(sign_jobs),
        "sign_tasks": sign_task_statuses,
    }


async def _job_maintenance() -> None:
    """Keep writes and expiration scans out of history GET requests."""
    await asyncio.to_thread(_run_maintenance)


def _run_maintenance() -> None:
    from backend.core.config import get_settings
    from backend.core.database import get_session_local
    from backend.models.audit_log import AuditLog
    from backend.models.refresh_token import RefreshToken
    from backend.services.sign_tasks import get_sign_task_service

    get_sign_task_service().prune_expired_history_logs()
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with get_session_local()() as db:
        db.query(RefreshToken).filter(RefreshToken.expires_at <= now).delete(synchronize_session=False)
        audit_days = get_settings().audit_log_retention_days
        if audit_days > 0:
            db.query(AuditLog).filter(AuditLog.created_at < now - timedelta(days=audit_days)).delete(synchronize_session=False)
        db.commit()


class ScheduleError(RuntimeError):
    """A task write could not be applied to the live scheduler."""


def apply_task_job(task: dict, *, catch_up: bool = True) -> datetime | None:
    """Reconcile the in-memory jobs. The caller persists the returned time."""
    account, name = task["account_name"], task["name"]
    if not task.get("enabled", True):
        remove_sign_task_job(account, name)
        return None
    is_range = task.get("execution_mode") == "range"
    schedule = task["range_start"] if is_range else task["sign_at"]
    add_or_update_sign_task_job(account, name, schedule)
    planned = _range_plan(task, catch_up=catch_up) if is_range else None
    if planned:
        _schedule_range_execution(account, name, planned, restore=True)
    else:
        _remove_range_execution_job(account, name)
    return planned


@contextmanager
def task_job_change(account: str, name: str):
    """Keep the previous APScheduler jobs until the synchronous DB write commits.

    No await occurs between installing jobs and commit, so AsyncIOScheduler
    cannot dispatch a newly installed timer before its database row exists.
    """
    live = scheduler
    if live is None:
        yield None
        return

    def reconcile(task):
        try:
            return apply_task_job(task)
        except Exception as exc:
            raise ScheduleError("调度更新失败，任务变更已撤销") from exc

    ids = (_cron_job_id(account, name), _range_execution_job_id(account, name))
    before = {key: live.get_job(key) for key in ids}
    try:
        yield reconcile
    except BaseException:
        for key, old in before.items():
            try:
                current = live.get_job(key)
                if current is old:
                    continue
                if old is None:
                    live.remove_job(key)
                else:
                    live.add_job(
                        old.func, trigger=old.trigger, id=key, args=old.args, kwargs=old.kwargs,
                        next_run_time=old.next_run_time, replace_existing=True,
                    )
            except Exception:
                _get_scheduler_logger().exception("Scheduler: 恢复任务失败 id=%s", key)
        raise


async def sync_jobs(schedule_range_catchup: bool = False, *, retry_failed: bool = False) -> None:
    """Rebuild the live schedule at startup. Panel writes reconcile one task."""
    if scheduler is None:
        return
    from backend.services.sign_tasks import get_sign_task_service

    failed = set()
    tasks = get_sign_task_service().startup_tasks(invalid=failed)
    for account, name in failed:
        _get_scheduler_logger().error("Scheduler: 无法读取任务配置 %s/%s", account, name)
        remove_sign_task_job(account, name)
    desired = set()
    for task in tasks:
        account, name = task["account_name"], task["name"]
        if retry_failed and (account, name) not in _sync_failures:
            continue
        try:
            with task_job_change(account, name):
                planned = apply_task_job(task, catch_up=schedule_range_catchup)
                if planned != _parse_scheduled_time(task.get("next_scheduled_at")):
                    _update_next_scheduled_at(name, account, planned)
            if task.get("enabled", True):
                desired.add(_cron_job_id(account, name))
                if planned:
                    desired.add(_range_execution_job_id(account, name))
        except Exception:
            failed.add((account, name))
            # Cleanup below must not discard the jobs we just restored.
            desired.update((_cron_job_id(account, name), _range_execution_job_id(account, name)))
            _get_scheduler_logger().exception("Scheduler: 同步签到任务 %s/%s 失败", account, name)
    if not retry_failed:
        for job in scheduler.get_jobs():
            if job.id.startswith("sign-") and job.id not in desired:
                scheduler.remove_job(job.id)
    _sync_failures.clear()
    _sync_failures.update(failed)
    _log_scheduler_sync_summary(tasks)
    if failed:
        raise ScheduleError(f"{len(failed)} 个任务调度同步失败")


async def init_scheduler(sync_on_startup: bool = True) -> AsyncIOScheduler:
    global scheduler
    if scheduler is None:
        from backend.core.config import get_settings

        settings = get_settings()
        logger = _get_scheduler_logger()
        scheduler = AsyncIOScheduler(
            timezone=settings.timezone,
            job_defaults={
                "misfire_grace_time": 3600,
                "coalesce": True,
                "max_instances": 10,
            },
        )
        scheduler.start()
        logger.info("Scheduler: 已启动 timezone=%s", settings.timezone)

        scheduler.add_job(
            _job_maintenance,
            trigger=CronTrigger.from_crontab("0 3 * * *", timezone=settings.timezone),
            id="system-maintenance",
            replace_existing=True,
        )

        if sync_on_startup:
            await sync_jobs(schedule_range_catchup=True)
    return scheduler


def shutdown_scheduler() -> None:
    global scheduler
    _sync_failures.clear()
    if scheduler:
        scheduler.shutdown(wait=False)
        scheduler = None


def add_or_update_sign_task_job(
    account_name: str, task_name: str, cron_expression: str, enabled: bool = True
) -> None:
    """动态添加或更新签到任务 Job"""
    if scheduler is None:
        return
    if not enabled:
        remove_sign_task_job(account_name, task_name)
        return
    scheduler.add_job(
        _job_run_sign_task,
        trigger=create_cron_trigger(cron_expression),
        id=_cron_job_id(account_name, task_name),
        args=[account_name, task_name],
        replace_existing=True,
    )


def remove_sign_task_job(account_name: str, task_name: str) -> None:
    if scheduler is None:
        return
    for job_id in (_cron_job_id(account_name, task_name), _range_execution_job_id(account_name, task_name)):
        if scheduler.get_job(job_id):
            scheduler.remove_job(job_id)
