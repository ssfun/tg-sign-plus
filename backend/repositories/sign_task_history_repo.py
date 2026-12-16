"""Account-scoped run history, summaries and diagnostic projections."""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from sqlalchemy import case, func, select
from sqlalchemy.orm import defer

from backend.core.config import get_settings
from backend.models.sign_task_run import SignTaskExecution, SignTaskRun as Run
from backend.repositories.sign_task_config_repo import clear_cached_runs, set_cached_run
from backend.services.sign_task_run_summary import compact_run_entry


class DatabaseSignTaskHistoryRepo:
    """基于数据库 sign_task_runs 表的历史存储"""

    def __init__(self, session_factory):
        self._session_factory = session_factory

    def load_entries(
        self,
        task_name: str,
        account_name: str = "",
        *,
        limit: int | None = None,
        cutoff: datetime | None = None,
    ) -> List[Dict[str, Any]]:
        with self._session_factory() as db:
            q = db.query(Run).filter_by(task_name=task_name)
            if account_name:
                q = q.filter_by(account_name=account_name)
            if cutoff is not None:
                q = q.filter(Run.created_at >= self._utc_cutoff(cutoff))
            q = q.order_by(Run.created_at.desc(), Run.id.desc())
            if limit is not None:
                q = q.limit(limit)
            rows = q.all()
            return [self._row_to_dict(r) for r in rows]

    def unfinished_runs(self):
        with self._session_factory() as db:
            return db.query(SignTaskExecution).all()

    def save_entry(
        self,
        task_name: str,
        account_name: str,
        entry: Dict[str, Any],
        max_entries: int = 100,
        *,
        run_id: str | None = None,
        created_at: datetime | None = None,
    ) -> None:
        with self._session_factory.begin() as db:
            if run_id is not None:
                # A late result must never clear a newer run's reservation.
                execution = db.query(SignTaskExecution).filter_by(
                    account_name=account_name, task_name=task_name, run_id=run_id
                )
                if not execution.delete(synchronize_session=False):
                    return
            flow_logs = entry.get("flow_logs", [])
            flow_items = entry.get("flow_items", [])
            if isinstance(flow_items, list):
                stored_flow_items = [item for item in flow_items if isinstance(item, dict)]
            else:
                stored_flow_items = []
            summary = compact_run_entry(entry)
            row = Run(
                account_name=account_name,
                task_name=task_name,
                success=entry.get("success", False),
                message=entry.get("message", ""),
                flow_logs=json.dumps(flow_logs, ensure_ascii=False) if flow_logs else None,
                flow_items=json.dumps(stored_flow_items, ensure_ascii=False)
                if stored_flow_items
                else None,
                summary_json=json.dumps(summary, ensure_ascii=False),
                flow_truncated=entry.get("flow_truncated", False),
                flow_line_count=entry.get("flow_line_count", 0),
            )
            if created_at is not None:
                row.created_at = created_at
            db.add(row)
            db.flush()
            # The history is authoritative. A failed cache UPDATE must not
            # abort the outer transaction (including pruning) on PostgreSQL.
            try:
                with db.begin_nested():
                    set_cached_run(db, task_name, account_name, summary)
            except Exception as exc:
                # SQLAlchemy exceptions may include the entire config as bound parameters.
                logging.getLogger(__name__).warning(
                    "Failed to cache latest run for %s/%s (%s)",
                    account_name,
                    task_name,
                    type(exc).__name__,
                )

            # Prune IDs in SQL without materializing obsolete diagnostic bodies.
            old_ids = (
                db.query(Run.id)
                .filter_by(account_name=account_name, task_name=task_name)
                .order_by(Run.created_at.desc(), Run.id.desc())
                .offset(max_entries)
                .subquery()
            )
            db.query(Run).filter(Run.id.in_(select(old_ids.c.id))).delete(synchronize_session=False)

    def get_latest(self, task_name: str, account_name: str = "") -> Optional[Dict[str, Any]]:
        entries = self.load_entries(task_name, account_name, limit=1)
        return entries[0] if entries else None

    def iter_export_rows(
        self,
        account_name: str,
        cutoff: datetime | None,
    ) -> Iterator[tuple[str, str, bool, str | None]]:

        with self._session_factory() as db:
            query = db.query(Run.created_at, Run.task_name, Run.success, Run.message).filter(
                Run.account_name == account_name
            )
            if cutoff is not None:
                query = query.filter(Run.created_at >= self._utc_cutoff(cutoff))
            query = query.order_by(Run.created_at.desc(), Run.id.desc())
            tz = self._local_timezone()
            for created_at, task, success, message in query.yield_per(500):
                local = created_at.replace(tzinfo=timezone.utc).astimezone(tz)
                yield local.isoformat(" ", timespec="seconds")[:19], task, success, message

    def get_account_history(
        self,
        account_name: str,
        *,
        limit: int | None = None,
        cutoff: datetime | None = None,
        summaries_only: bool = False,
    ) -> List[Dict[str, Any]]:
        with self._session_factory() as db:
            query = (
                db.query(Run)
                .filter_by(account_name=account_name)
                .order_by(Run.created_at.desc(), Run.id.desc())
            )
            if cutoff is not None:
                query = query.filter(Run.created_at >= self._utc_cutoff(cutoff))
            if limit is not None:
                query = query.limit(limit)
            if not summaries_only:
                return [dict(self._row_to_dict(row), task_name=row.task_name) for row in query]

            # Bot replies need the text log, but valid summaries need no event body.
            rows = query.options(defer(Run.flow_items, raiseload=True)).all()
            cache = {row.id: self._cached_summary(row) for row in rows}
            missing = [key for key, summary in cache.items() if summary is None]
            bodies = {}
            for _, batch in self._event_bodies(db, missing):
                bodies.update(batch)
            result = []
            for row in rows:
                entry = cache[row.id]
                if entry is None:
                    entry = self._row_to_dict(row, items_json=bodies.get(row.id) or "[]")
                else:
                    entry["flow_logs"] = self._decode(row.flow_logs, list) or []
                result.append(dict(entry, task_name=row.task_name, account_name=row.account_name))
            return result

    def clear_account_history(self, account_name: str) -> Dict[str, int]:
        with self._session_factory.begin() as db:
            count = db.query(Run).filter_by(account_name=account_name).delete()
            clear_cached_runs(db, account_name)
            return {"removed_entries": count}

    def prune_older_than(self, cutoff: datetime) -> Dict[str, int]:
        cutoff = self._utc_cutoff(cutoff)

        with self._session_factory.begin() as db:
            count = db.query(Run).filter(Run.created_at < cutoff).delete()
            return {"removed_entries": count}

    @staticmethod
    def _utc_cutoff(cutoff: datetime) -> datetime:
        return cutoff.astimezone(timezone.utc).replace(tzinfo=None) if cutoff.tzinfo else cutoff

    @staticmethod
    def _summary_columns():

        # Legacy rows have no summary column. Fetch their bodies in this same
        # query, never one lazy-load query per task. New rows read only metadata.
        return (
            Run.id,
            Run.account_name,
            Run.task_name,
            Run.created_at,
            Run.success,
            Run.message,
            Run.summary_json,
            Run.flow_truncated,
            Run.flow_line_count,
            case((Run.summary_json.is_(None), Run.flow_items), else_=None).label("flow_items"),
            case((Run.summary_json.is_(None), Run.flow_logs), else_=None).label("flow_logs"),
        )

    @staticmethod
    def _decode(value, expected):
        try:
            parsed = json.loads(value) if value else None
        except (TypeError, ValueError):
            return None
        return parsed if isinstance(parsed, expected) else None

    @classmethod
    def _cached_summary(cls, row):
        summary = cls._decode(row.summary_json, dict)
        if (
            not summary
            or not isinstance(summary.get("run_summary"), dict)
            or not summary["run_summary"]
        ):
            return None
        counts = summary.get("flow_event_counts")
        if not isinstance(counts, dict) or any(
            type(n) is not int or n < 0 for n in counts.values()
        ):
            return None
        summary.update(
            time=cls._format_time(row.created_at), success=row.success, message=row.message or ""
        )
        return compact_run_entry(summary)

    @staticmethod
    def _event_bodies(db, ids):
        for start in range(0, len(ids), 500):
            batch = ids[start : start + 500]
            rows = db.query(Run.id, Run.flow_items).filter(Run.id.in_(batch))
            yield batch, dict(rows.all())

    @classmethod
    def _summaries(cls, db, rows):
        result = {}
        damaged = {}
        for row in rows:
            summary = cls._cached_summary(row)
            if summary is None:
                if row.summary_json is not None:
                    damaged[row.id] = row
                    continue
                summary = compact_run_entry(cls._row_to_dict(row))
            result[(row.account_name, row.task_name)] = summary
        for batch, bodies in cls._event_bodies(db, list(damaged)):
            for key in batch:
                row = damaged[key]
                entry = cls._row_to_dict(row, items_json=bodies.get(key) or "[]")
                result[(row.account_name, row.task_name)] = compact_run_entry(entry)
        return result

    def get_latest_summary(
        self, task_name: str, account_name: str = ""
    ) -> Optional[Dict[str, Any]]:

        with self._session_factory() as db:
            q = db.query(*self._summary_columns()).filter(Run.task_name == task_name)
            if account_name:
                q = q.filter(Run.account_name == account_name)
            row = q.order_by(Run.created_at.desc(), Run.id.desc()).first()
            return self._summaries(db, [row])[(row.account_name, row.task_name)] if row else None

    def latest_times(self) -> dict[tuple[str, str], str]:
        """Startup catch-up needs timestamps even if a config cache write failed."""
        with self._session_factory() as db:
            rows = db.query(Run.account_name, Run.task_name, func.max(Run.created_at)).group_by(
                Run.account_name, Run.task_name
            )
            return {(account, name): stamp.isoformat() for account, name, stamp in rows}

    @staticmethod
    def _ranked_ids(db, account_name):

        ranked = db.query(
            Run.id,
            func.row_number()
            .over(
                partition_by=(Run.account_name, Run.task_name),
                order_by=(Run.created_at.desc(), Run.id.desc()),
            )
            .label("position"),
        )
        if account_name:
            ranked = ranked.filter(Run.account_name == account_name)
        return ranked.subquery()

    def get_latest_summaries(
        self, account_name: str | None = None
    ) -> Dict[tuple[str, str], Dict[str, Any]]:

        with self._session_factory() as db:
            ranked = self._ranked_ids(db, account_name)
            rows = (
                db.query(*self._summary_columns())
                .join(ranked, Run.id == ranked.c.id)
                .filter(ranked.c.position == 1)
            )
            return self._summaries(db, rows)

    def diagnostic_entries(self, account_name: str | None, limit: int):
        """Rank narrow IDs first. Fetch only the requested runs for existing tasks."""
        from backend.models.sign_task_config import SignTaskConfig as Config

        with self._session_factory() as db:
            ranked = self._ranked_ids(db, account_name)
            rows = (
                db.query(
                    Run.account_name,
                    Run.task_name,
                    Run.created_at,
                    Run.success,
                    Run.message,
                    Run.flow_items,
                    Run.summary_json,
                )
                .join(ranked, Run.id == ranked.c.id)
                .join(
                    Config,
                    (Config.account_name == Run.account_name) & (Config.task_name == Run.task_name),
                )
                .filter(ranked.c.position <= limit)
                .order_by(ranked.c.position)
            )
            for row in rows.yield_per(50):
                yield (row.account_name, row.task_name), self._row_to_dict(row)

    def get_history_marker(
        self, task_name: str, account_name: str, cutoff: datetime | None = None
    ) -> str:

        with self._session_factory() as db:
            q = db.query(func.max(Run.id), func.count(Run.id)).filter_by(
                task_name=task_name, account_name=account_name
            )
            if cutoff is not None:
                q = q.filter(Run.created_at >= self._utc_cutoff(cutoff))
            latest, count = q.one()
            return f"{latest or 0}:{count}"

    @classmethod
    def _row_to_dict(cls, row, *, items_json=None) -> Dict[str, Any]:
        flow_logs = cls._decode(getattr(row, "flow_logs", None), list) or []
        flow_items = (
            cls._decode(items_json if items_json is not None else row.flow_items, list) or []
        )
        run_summary, public_flow_items = cls._split_run_summary(flow_items)
        summary = cls._decode(row.summary_json, dict) or {}
        if isinstance(summary.get("run_summary"), dict) and summary["run_summary"]:
            run_summary = summary["run_summary"]

        return {
            "id": getattr(row, "id", None),
            "time": cls._format_time(row.created_at),
            "success": row.success,
            "message": row.message or "",
            "account_name": row.account_name,
            "flow_logs": flow_logs,
            "flow_items": public_flow_items,
            "run_summary": run_summary,
            "flow_truncated": getattr(row, "flow_truncated", False),
            "flow_line_count": getattr(row, "flow_line_count", 0),
        }

    @staticmethod
    def _local_timezone():
        try:
            return ZoneInfo(get_settings().timezone)
        except (ValueError, KeyError):
            return timezone.utc

    @classmethod
    def _format_time(cls, created_at) -> str:
        if created_at:
            tz = cls._local_timezone()
            if created_at.tzinfo is None:
                created_at = created_at.replace(tzinfo=timezone.utc)
            return created_at.astimezone(tz).isoformat()
        return ""

    @staticmethod
    def _split_run_summary(
        flow_items: List[Dict[str, Any]],
    ) -> tuple[Dict[str, Any], List[Dict[str, Any]]]:
        public_items: List[Dict[str, Any]] = []
        run_summary: Dict[str, Any] = {}
        for item in flow_items:
            if not isinstance(item, dict):
                continue
            if item.get("event") == "run_summary":
                meta = item.get("meta")
                if isinstance(meta, dict):
                    run_summary = meta
                continue
            public_items.append(item)
        return run_summary, public_items


_repo: Optional[DatabaseSignTaskHistoryRepo] = None


def get_sign_task_history_repo() -> DatabaseSignTaskHistoryRepo:
    """获取 SignTask 历史存储实例（单例）"""
    global _repo
    if _repo is not None:
        return _repo

    from backend.core.database import get_session_local

    _repo = DatabaseSignTaskHistoryRepo(get_session_local())
    return _repo
