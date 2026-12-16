from __future__ import annotations

import asyncio
import hashlib
from datetime import datetime, timezone

from pyrogram.types import Message

from tg_signer.config import (
    ChooseOptionByImageAction,
    ClickButtonByCalculationProblemAction,
    ClickButtonByPoetryFillAction,
    ClickKeyboardByTextAction,
    ReplyByCalculationProblemAction,
    ReplyByImageRecognitionAction,
)
from tg_signer_contracts.events import (
    EVENT_ENGINE_MESSAGE_PROCESSING_CANCELLED,
)

from .event_spec import (
    _extract_button_texts,
    _retryable_error_type,
)
from .message_helpers import (
    get_message_text_content,
    message_version,
)
from .text_cleaners import clean_text_for_match


class EventHistoryMixin:
    def _can_handle_action_from_startup_history(self, action) -> bool:
        return isinstance(action, ReplyByImageRecognitionAction)

    def _startup_history_skip_relevant(self, action, message: Message) -> bool:
        if isinstance(action, ClickKeyboardByTextAction):
            target = clean_text_for_match(action.text)
            return bool(target and any(target in clean_text_for_match(button) for button in _extract_button_texts(message)))
        if isinstance(action, ChooseOptionByImageAction):
            return bool(message.photo and _extract_button_texts(message))
        if isinstance(action, ReplyByCalculationProblemAction):
            return bool(get_message_text_content(message))
        if isinstance(action, (ClickButtonByCalculationProblemAction, ClickButtonByPoetryFillAction)):
            return bool(get_message_text_content(message) and _extract_button_texts(message))
        return True

    def _track_history_rescue_message(self, message: Message) -> None:
        message_id = getattr(message, "id", None)
        if isinstance(message_id, int):
            self.history_rescue_tracked_message_ids.add(message_id)

    async def _walk_history_rescue_until_finished(self) -> bool:
        history_task = asyncio.create_task(self._walk_history(rescue=True))
        finished_task = asyncio.create_task(self.finished.wait())
        try:
            done, _ = await asyncio.wait(
                {history_task, finished_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if history_task in done:
                return await history_task
            history_task.cancel()
            try:
                await history_task
            except asyncio.CancelledError:
                pass
            self.log(
                "事件引擎任务已完成，取消运行期历史补漏",
                stage="message",
                event="event_engine_history_rescue_cancelled",
                visible=False,
                meta={
                    "chat_id": self.chat.chat_id,
                    "source": "rescue",
                    "status": "cancelled",
                    "cancelled_scans": self.history_scan_counts["cancelled"],
                    "scan_in_progress": self.history_scan_lock.locked(),
                    **self._hard_timeout_context_meta(),
                },
            )
            return False
        finally:
            # A parent timeout can interrupt asyncio.wait before either child wins.
            for child in (history_task, finished_task):
                if not child.done():
                    child.cancel()
            await asyncio.gather(history_task, finished_task, return_exceptions=True)

    def _record_message_processing_cancelled(
        self,
        message: Message,
        *,
        version,
        attempt_epoch: int,
    ) -> None:
        self.message_skip_counts["cancelled"] += 1
        action = self._current_response_action()
        self.log(
            "事件引擎消息处理中断，已释放处理中版本",
            level="WARNING",
            stage="message",
            event=EVENT_ENGINE_MESSAGE_PROCESSING_CANCELLED,
            meta={
                "chat_id": getattr(getattr(message, "chat", None), "id", self.chat.chat_id),
                "message_id": getattr(message, "id", None),
                "message_version_hash": self._message_version_hash(version),
                "message_attempt_epoch": attempt_epoch,
                "attempt_epoch": self.attempt_epoch,
                "current_response_index": self.current_response_index,
                "current_action": str(action) if action is not None else "",
                "retry_count": self.retry_count,
                "retry_budget_remaining": self._retry_budget_remaining(),
                "retry_pending": bool(self._retry_task and not self._retry_task.done()),
                "processing_versions": len(self.processing_versions),
                "will_release_processing_version": True,
                "message_processing_cancelled": self.message_skip_counts["cancelled"],
                "finished": self.finished.is_set(),
            },
        )

    def _record_message_skip(self, reason: str, message: Message, *, version=None) -> None:
        version = version or message_version(message)
        log_key = (reason, version)
        if log_key in self.logged_skip_versions:
            return
        self.logged_skip_versions.add(log_key)
        if reason in self.message_skip_counts:
            self.message_skip_counts[reason] += 1
        chat = getattr(message, "chat", None)
        from_user = getattr(message, "from_user", None)
        self.log(
            "事件引擎跳过已处理/处理中消息版本",
            stage="message",
            event="event_engine_message_skip_recorded",
            visible=False,
            meta={
                "chat_id": getattr(chat, "id", self.chat.chat_id),
                "message_id": getattr(message, "id", None),
                "message_version_hash": self._message_version_hash(version),
                "reason": reason,
                "outgoing": bool(getattr(message, "outgoing", False)),
                "from_self": bool(getattr(from_user, "is_self", False)),
                "attempt_epoch": self.attempt_epoch,
                "current_response_index": self.current_response_index,
                "current_action": str(self._current_response_action() or ""),
                "retry_count": self.retry_count,
                "retry_budget_remaining": self._retry_budget_remaining(),
                "retry_pending": bool(self._retry_task and not self._retry_task.done()),
                "skipped_duplicate": self.message_skip_counts["duplicate"],
                "skipped_concurrent_duplicate": self.message_skip_counts["concurrent_duplicate"],
                "skipped_finished": self.message_skip_counts["finished"],
                "skipped_non_inbound": self.message_skip_counts["non_inbound"],
                "skipped_stale_attempt": self.message_skip_counts["stale_attempt"],
            },
        )

    @staticmethod
    def _message_version_hash(version) -> str:
        return hashlib.sha256(repr(version).encode("utf-8")).hexdigest()[:16]

    def _record_message_unhandled(
        self,
        message: Message,
        *,
        version,
        current_action,
        retry_pending: bool,
    ) -> None:
        if version in self.unhandled_versions:
            return
        self.unhandled_versions.add(version)
        self.message_skip_counts["unhandled"] += 1
        self.log(
            "事件引擎收到消息但未命中当前动作或结果关键字",
            level="INFO",
            stage="message",
            event="event_engine_message_unhandled",
            meta={
                "chat_id": getattr(getattr(message, "chat", None), "id", self.chat.chat_id),
                "message_id": getattr(message, "id", None),
                "message_version_hash": self._message_version_hash(version),
                "current_response_index": self.current_response_index,
                "current_action": str(current_action) if current_action is not None else None,
                "retry_pending": bool(retry_pending),
                "has_text": bool(get_message_text_content(message)),
                "has_photo": bool(getattr(message, "photo", None)),
                "has_reply_markup": bool(getattr(message, "reply_markup", None)),
                "unhandled_messages": self.message_skip_counts["unhandled"],
            },
        )

    async def _walk_history(self, *, rescue: bool = False) -> bool:
        if self.history_limit <= 0:
            return False
        source = "rescue" if rescue else "startup"
        if self.history_scan_lock.locked():
            self.history_scan_counts["concurrent_skipped"] += 1
            self.last_history_scan.update(
                {
                    "source": source,
                    "status": "concurrent_skipped",
                    "message_count": 0,
                    "allowed_count": 0,
                    "handled_count": 0,
                    "error_type": None,
                    **self._hard_timeout_context_meta(),
                }
            )
            self.log(
                "事件引擎已有历史扫描运行中，跳过并发扫描",
                stage="message",
                event="event_engine_history_scan_concurrent_skipped",
                visible=False,
                meta={
                    "chat_id": self.chat.chat_id,
                    "source": source,
                    "status": "concurrent_skipped",
                    "scan_in_progress": True,
                    "concurrent_skipped": self.history_scan_counts["concurrent_skipped"],
                    **self._hard_timeout_context_meta(),
                },
            )
            return False
        async with self.history_scan_lock:
            cancelled_before = self.history_scan_counts["cancelled"]
            try:
                return await self._walk_history_locked(rescue=rescue, source=source)
            except asyncio.CancelledError:
                if self.history_scan_counts["cancelled"] == cancelled_before:
                    self._record_history_scan_cancelled(
                        source=source,
                        message_count=0,
                        allowed_message_ids=set(),
                        handled_message_ids=set(),
                    )
                raise

    async def _walk_history_locked(self, *, rescue: bool, source: str) -> bool:
        if rescue and self.history_rescue_suspended:
            self.log(
                "事件引擎历史补漏已暂停，跳过本次扫描",
                stage="message",
                event="event_engine_history_rescue_suspended",
                visible=False,
                meta={
                    "chat_id": self.chat.chat_id,
                    "source": source,
                    "status": "suspended",
                    "failure_threshold": self.history_failure_threshold,
                    "consecutive_failures": self.history_consecutive_failures,
                    **self._hard_timeout_context_meta(),
                },
            )
            return False
        self.history_scan_counts[source] += 1
        scan_message_count = 0
        allowed_message_ids: set[int] = set()
        handled_message_ids: set[int] = set()
        if rescue:
            self.log(
                "事件引擎扫描最近历史消息进行补漏",
                stage="message",
                event="event_engine_history_rescue_started",
                visible=False,
                meta={"chat_id": self.chat.chat_id, "limit": self.history_limit},
            )
        async def collect_history_messages():
            collected = []
            async for message in self.app.get_chat_history(self.chat.chat_id, limit=self.history_limit):
                collected.append(message)
            return collected

        try:
            messages = await self._await_with_hard_timeout(
                collect_history_messages(),
                timeout=self.history_rpc_timeout,
                operation="history",
                meta={"chat_id": self.chat.chat_id, "source": source},
            )
        except asyncio.CancelledError:
            self._record_history_scan_cancelled(
                source=source,
                message_count=scan_message_count,
                allowed_message_ids=allowed_message_ids,
                handled_message_ids=handled_message_ids,
            )
            raise
        except Exception as e:
            self.history_scan_counts["failed"] += 1
            self.history_consecutive_failures += 1
            will_open_circuit = (
                rescue
                and self.history_failure_threshold > 0
                and self.history_consecutive_failures >= self.history_failure_threshold
            )
            self.last_history_scan.update(
                {
                    "source": source,
                    "status": "failed",
                    "message_count": scan_message_count,
                    "allowed_count": len(allowed_message_ids),
                    "handled_count": len(handled_message_ids),
                    "error_type": _retryable_error_type(e),
                    **self._hard_timeout_context_meta(),
                }
            )
            self.log(
                f"事件引擎读取历史消息失败，跳过历史救援: {e}",
                level="WARNING",
                stage="message",
                event="event_engine_history_failed",
                meta={
                    "chat_id": self.chat.chat_id,
                    "error_type": _retryable_error_type(e),
                    "source": source,
                    "operation": "history",
                    "timeout_scope": "history",
                    "timeout": self.history_rpc_timeout,
                    "operation_timeout": self.history_rpc_timeout,
                    "failed_scans": self.history_scan_counts["failed"],
                    "consecutive_failures": self.history_consecutive_failures,
                    "failure_threshold": self.history_failure_threshold,
                    "rescue": rescue,
                    "will_open_circuit": will_open_circuit,
                    "rescue_suspended": self.history_rescue_suspended or will_open_circuit,
                    "rescue_will_continue": rescue and not will_open_circuit,
                    "scan_in_progress": self.history_scan_lock.locked(),
                    "blocks_main_flow": False,
                    "retry_pending": bool(self._retry_task and not self._retry_task.done()),
                    **self._hard_timeout_context_meta(),
                },
            )
            if will_open_circuit:
                self.history_rescue_suspended = True
                self.history_scan_counts["circuit_opened"] += 1
                self.log(
                    "事件引擎历史补漏连续失败，暂停本轮补漏",
                    level="WARNING",
                    stage="message",
                    event="event_engine_history_rescue_suspended",
                    meta={
                        "chat_id": self.chat.chat_id,
                        "source": source,
                        "status": "suspended",
                        "error_type": _retryable_error_type(e),
                        "timeout": self.history_rpc_timeout,
                        "consecutive_failures": self.history_consecutive_failures,
                        "failure_threshold": self.history_failure_threshold,
                        **self._hard_timeout_context_meta(),
                    },
                )
            return False
        scan_message_count = len(messages)
        self.history_consecutive_failures = 0
        self.history_rescue_suspended = False
        self.history_scan_counts["messages_seen"] += scan_message_count
        ordered_messages = list(reversed(messages))
        if not rescue:
            ids = [
                int(message.id)
                for message in messages
                if isinstance(getattr(message, "id", None), int)
            ]
            if ids:
                self.history_rescue_min_message_id = max(ids)
        result_scan_messages = messages if not rescue else ordered_messages
        for message in result_scan_messages:
            if self.finished.is_set():
                self._finish_history_scan(
                    source,
                    scan_message_count,
                    allowed_message_ids,
                    handled_message_ids,
                    status="finished",
                )
                return True
            if not self._history_message_allowed(message, rescue=rescue, source=source):
                continue
            message_id = getattr(message, "id", None)
            if isinstance(message_id, int):
                allowed_message_ids.add(message_id)
            if not self._is_inbound_chat_message(message):
                continue
            if rescue and self._is_tracked_history_rescue_message(message):
                self._log_tracked_history_recheck(message)
            if self._classify_text(
                get_message_text_content(message),
                source=source,
                message_id=getattr(message, "id", None),
            ):
                if isinstance(message_id, int):
                    handled_message_ids.add(message_id)
                self._finish_history_scan(source, scan_message_count, allowed_message_ids, handled_message_ids, status="handled")
                return True
        handled = False
        for message in ordered_messages:
            if self.finished.is_set():
                self._finish_history_scan(
                    source,
                    scan_message_count,
                    allowed_message_ids,
                    handled_message_ids,
                    status="finished" if not handled else "handled",
                )
                return True
            if not self._history_message_allowed(message, rescue=rescue, source=source):
                continue
            message_id = getattr(message, "id", None)
            if isinstance(message_id, int):
                allowed_message_ids.add(message_id)
            if rescue and self._is_tracked_history_rescue_message(message):
                self._log_tracked_history_recheck(message)
            version = message_version(message)
            if version in self.processed_versions:
                self._log_history_duplicate_skipped(message, source=source, version=version)
                continue
            unhandled_key = self._history_unhandled_key(
                source=source,
                version=version,
                retry_pending=bool(self._retry_task and not self._retry_task.done()),
            )
            if unhandled_key in self.history_unhandled_versions:
                self._log_history_unhandled_duplicate_skipped(
                    message,
                    source=source,
                    version=version,
                    unhandled_key=unhandled_key,
                )
                continue
            before_index = self.current_response_index
            before_finished = self.finished.is_set()
            before_unhandled = self.message_skip_counts["unhandled"]
            previous_startup_history = self._handling_startup_history
            self._handling_startup_history = not rescue
            try:
                await self.handle_message(message)
            finally:
                self._handling_startup_history = previous_startup_history
            if self.finished.is_set() or self.current_response_index != before_index or before_finished:
                handled = True
                if isinstance(message_id, int):
                    handled_message_ids.add(message_id)
                if not rescue:
                    self._track_history_rescue_message(message)
            elif (
                self.message_skip_counts["unhandled"] > before_unhandled
                and version in self.unhandled_versions
            ):
                self.history_unhandled_versions.add(unhandled_key)
        self._finish_history_scan(
            source,
            scan_message_count,
            allowed_message_ids,
            handled_message_ids,
            status="handled" if handled else "idle",
        )
        return handled

    def _record_history_scan_cancelled(
        self,
        *,
        source: str,
        message_count: int,
        allowed_message_ids: set[int],
        handled_message_ids: set[int],
    ) -> None:
        self.history_scan_counts["cancelled"] += 1
        allowed_count = len(allowed_message_ids)
        handled_count = len(handled_message_ids)
        self.last_history_scan.update(
            {
                "source": source,
                "status": "cancelled",
                "message_count": message_count,
                "allowed_count": allowed_count,
                "handled_count": handled_count,
                "error_type": "CancelledError",
                **self._hard_timeout_context_meta(),
            }
        )
        self.log(
            "事件引擎历史扫描被外层取消，已隔离本次扫描状态",
            level="WARNING",
            stage="message",
            event="event_engine_history_scan_cancelled",
            visible=False,
            meta={
                "chat_id": self.chat.chat_id,
                "source": source,
                "status": "cancelled",
                "message_count": message_count,
                "allowed_count": allowed_count,
                "handled_count": handled_count,
                "error_type": "CancelledError",
                "cancelled_scans": self.history_scan_counts["cancelled"],
                "scan_in_progress": self.history_scan_lock.locked(),
                "blocks_main_flow": False,
                "retry_pending": bool(self._retry_task and not self._retry_task.done()),
                **self._hard_timeout_context_meta(),
            },
        )

    def _finish_history_scan(
        self,
        source: str,
        message_count: int,
        allowed_message_ids: set[int],
        handled_message_ids: set[int],
        *,
        status: str,
    ) -> None:
        allowed_count = len(allowed_message_ids)
        handled_count = len(handled_message_ids)
        self.history_scan_counts["messages_allowed"] += allowed_count
        self.history_scan_counts["messages_handled"] += handled_count
        self.last_history_scan.update(
            {
                "source": source,
                "status": status,
                "message_count": message_count,
                "allowed_count": allowed_count,
                "handled_count": handled_count,
                "error_type": None,
                **self._hard_timeout_context_meta(),
            }
        )
        self.log(
            "事件引擎历史扫描完成",
            stage="message",
            event="event_engine_history_scan_completed",
            visible=status not in {"idle"},
            meta={
                "chat_id": self.chat.chat_id,
                "source": source,
                "status": status,
                "message_count": message_count,
                "allowed_count": allowed_count,
                "handled_count": handled_count,
                **self._hard_timeout_context_meta(),
            },
        )

    def _log_tracked_history_recheck(self, message: Message) -> None:
        self.history_scan_counts["tracked_rechecks"] += 1
        self.log(
            "事件引擎复查已处理消息的编辑版本",
            stage="message",
            event="event_engine_history_tracked_message_rechecked",
            visible=False,
            meta={
                "chat_id": self.chat.chat_id,
                "message_id": getattr(message, "id", None),
            },
        )

    def _log_history_duplicate_skipped(self, message: Message, *, source: str, version) -> None:
        duplicate_key = (source, version)
        if duplicate_key in self.history_duplicate_versions:
            return
        self.history_duplicate_versions.add(duplicate_key)
        self.history_scan_counts["duplicates"] += 1
        self.log(
            "事件引擎历史扫描跳过已处理消息版本",
            stage="message",
            event="event_engine_history_duplicate_skipped",
            visible=False,
            meta={
                "chat_id": self.chat.chat_id,
                "message_id": getattr(message, "id", None),
                "source": source,
                "duplicate_count": self.history_scan_counts["duplicates"],
                "version": str(version),
            },
        )

    def _history_unhandled_key(
        self,
        *,
        source: str,
        version,
        retry_pending: bool,
    ) -> tuple:
        action = self._current_response_action()
        return (
            source,
            version,
            self.current_response_index,
            str(action) if action is not None else None,
            bool(retry_pending),
        )

    def _log_history_unhandled_duplicate_skipped(
        self,
        message: Message,
        *,
        source: str,
        version,
        unhandled_key,
    ) -> None:
        if unhandled_key in self.history_unhandled_duplicate_versions:
            return
        self.history_unhandled_duplicate_versions.add(unhandled_key)
        self.history_scan_counts["unhandled_duplicates"] += 1
        self.log(
            "事件引擎历史扫描跳过未处理消息重复版本",
            stage="message",
            event="event_engine_history_unhandled_duplicate_skipped",
            visible=False,
            meta={
                "chat_id": self.chat.chat_id,
                "message_id": getattr(message, "id", None),
                "source": source,
                "message_version_hash": self._message_version_hash(version),
                "current_response_index": self.current_response_index,
                "unhandled_duplicate_count": self.history_scan_counts["unhandled_duplicates"],
            },
        )

    def _log_history_message_filtered(
        self,
        message: Message,
        *,
        source: str,
        reason: str,
        count_key: str,
        age_seconds: int | None = None,
    ) -> None:
        version = message_version(message)
        filter_key = (source, reason, version)
        if filter_key in self.history_filtered_versions:
            return
        self.history_filtered_versions.add(filter_key)
        self.history_scan_counts[count_key] += 1
        meta = {
            "chat_id": self.chat.chat_id,
            "message_id": getattr(message, "id", None),
            "source": source,
            "reason": reason,
            "filtered_before_entry": self.history_scan_counts["filtered_before_entry"],
            "filtered_expired": self.history_scan_counts["filtered_expired"],
        }
        if age_seconds is not None:
            meta["age_seconds"] = age_seconds
        self.log(
            "事件引擎历史扫描过滤消息",
            stage="message",
            event="event_engine_history_message_filtered",
            visible=False,
            meta=meta,
        )

    def _is_tracked_history_rescue_message(self, message: Message) -> bool:
        message_id = getattr(message, "id", None)
        return (
            isinstance(message_id, int)
            and self.history_rescue_min_message_id is not None
            and message_id <= self.history_rescue_min_message_id
            and message_id in self.history_rescue_tracked_message_ids
        )

    def _history_message_allowed(self, message: Message, *, rescue: bool, source: str) -> bool:
        if rescue and self.history_rescue_min_message_id is not None:
            message_id = getattr(message, "id", None)
            if (
                isinstance(message_id, int)
                and message_id <= self.history_rescue_min_message_id
                and message_id not in self.history_rescue_tracked_message_ids
            ):
                self._log_history_message_filtered(
                    message,
                    source=source,
                    reason="before_entry_untracked",
                    count_key="filtered_before_entry",
                )
                return False
        if not rescue and self.history_result_max_age > 0:
            timestamp = getattr(message, "edit_date", None) or getattr(message, "date", None)
            if isinstance(timestamp, datetime):
                if timestamp.tzinfo is None:
                    timestamp = timestamp.replace(tzinfo=timezone.utc)
                age = (datetime.now(timezone.utc) - timestamp.astimezone(timezone.utc)).total_seconds()
                if age > self.history_result_max_age:
                    self.history_scan_counts["expired"] += 1
                    self.log(
                        "事件引擎跳过过期历史消息",
                        stage="message",
                        event="event_engine_history_message_expired",
                        visible=False,
                        meta={
                            "chat_id": self.chat.chat_id,
                            "message_id": getattr(message, "id", None),
                            "age_seconds": int(age),
                        },
                    )
                    self._log_history_message_filtered(
                        message,
                        source=source,
                        reason="expired",
                        count_key="filtered_expired",
                        age_seconds=int(age),
                    )
                    return False
        return True

    def _is_inbound_chat_message(self, message: Message) -> bool:
        if getattr(message, "outgoing", False):
            return False
        from_user = getattr(message, "from_user", None)
        if getattr(from_user, "is_self", False):
            return False
        chat = getattr(message, "chat", None)
        return bool(chat is not None and getattr(chat, "id", None) == self.chat.chat_id)
