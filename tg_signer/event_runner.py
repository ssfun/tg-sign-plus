from __future__ import annotations

import asyncio
import os
from typing import Awaitable, Callable, Iterable

from pyrogram import errors
from pyrogram.types import Message

from tg_signer.config import (
    SignChatV3,
)
from tg_signer_contracts.errors import BusinessRetryableError
from tg_signer_contracts.wait_budget import action_wait_budget

from .event_callbacks import EventCallbackMixin
from .event_history import EventHistoryMixin
from .event_responses import EventResponseMixin
from .event_retry import EventRetryMixin
from .event_spec import EventHardTimeoutError as EventHardTimeoutError
from .event_spec import (
    EventRunResult,
    EventRunStatus,
    _optional_bool,
    _optional_float,
    _optional_int,
    _read_float_env,
    _retryable_error_type,
    build_event_spec,
)
from .event_spec import EventRunSpec as EventRunSpec
from .message_helpers import (
    get_message_text_content,
    message_version,
    readable_message,
)
from .text_cleaners import clean_text_for_match


class SignEventRunner(EventHistoryMixin, EventResponseMixin, EventCallbackMixin, EventRetryMixin):
    """Own one run and its shared attempt state, message lock and completion signal."""

    def __init__(
        self,
        *,
        chat: SignChatV3,
        app,
        log: Callable[..., None],
        send_message: Callable[..., Awaitable],
        send_dice: Callable[..., Awaitable],
        request_callback_answer: Callable[..., Awaitable[bool]],
        get_ai_tools: Callable,
        timeout: float | None = None,
    ):
        self.chat = chat
        self.app = app
        self.log = log
        self.send_message = send_message
        self.send_dice = send_dice
        self.request_callback_answer = request_callback_answer
        self.get_ai_tools = get_ai_tools
        chat_timeout = _optional_float(getattr(chat, "event_timeout", None), minimum=1.0)
        self.timeout = timeout or chat_timeout or _read_float_env("TG_EVENT_ENGINE_TIMEOUT", 120.0)
        self.spec = build_event_spec(chat)
        self.finished = asyncio.Event()
        self.result: EventRunResult | None = None
        self.processed_versions = set()
        self.processing_versions = set()
        self.stale_attempt_versions = set()
        self.logged_skip_versions = set()
        self.unhandled_versions = set()
        self.message_skip_counts = {
            "finished": 0,
            "non_inbound": 0,
            "duplicate": 0,
            "concurrent_duplicate": 0,
            "unhandled": 0,
            "clicked_duplicate": 0,
            "cancelled": 0,
            "stale_attempt": 0,
        }
        self.sent_captcha_versions = set()
        self.captcha_result_text_preemptions = 0
        self.response_message_count = 0
        self.clicked_versions = set()
        self.history_duplicate_versions = set()
        self.history_filtered_versions = set()
        self.history_unhandled_versions = set()
        self.history_unhandled_duplicate_versions = set()
        self.callback_result_counts = {
            "confirmed": 0,
            "trusted_timeout": 0,
            "data_invalid_after_timeout": 0,
            "unconfirmed": 0,
        }
        self.message_lock = asyncio.Lock()
        self._completed_wait_seconds = 0
        self.current_response_index = 0
        self.retry_count = 0
        self.retry_suppressed_count = 0
        chat_retries = _optional_int(getattr(chat, "event_retries", None), minimum=0)
        chat_history_limit = _optional_int(getattr(chat, "event_history_limit", None), minimum=0)
        chat_history_failure_threshold = _optional_int(
            getattr(chat, "event_history_failure_threshold", None),
            minimum=0,
        )
        chat_history_rescue_interval = _optional_float(
            getattr(chat, "event_history_rescue_interval", None),
            minimum=0.0,
        )
        chat_history_rpc_timeout = _optional_float(
            getattr(chat, "event_history_rpc_timeout", None),
            minimum=1.0,
        )
        chat_history_result_max_age = _optional_float(
            getattr(chat, "event_history_result_max_age", None),
            minimum=0.0,
        )
        chat_retry_wait = _optional_float(getattr(chat, "event_retry_wait", None), minimum=0.0)
        chat_action_timeout = _optional_float(getattr(chat, "event_action_timeout", None), minimum=1.0)
        chat_send_timeout = _optional_float(getattr(chat, "event_send_timeout", None), minimum=1.0)
        chat_media_timeout = _optional_float(getattr(chat, "event_media_timeout", None), minimum=1.0)
        chat_ai_timeout = _optional_float(getattr(chat, "event_ai_timeout", None), minimum=1.0)
        chat_callback_timeout = _optional_float(getattr(chat, "event_callback_timeout", None), minimum=0.1)
        chat_callback_retries = _optional_int(getattr(chat, "event_callback_retries", None), minimum=1)
        self.max_inline_retries = (
            chat_retries
            if chat_retries is not None
            else int(_read_float_env("TG_EVENT_ENGINE_INLINE_RETRIES", 3, minimum=0))
        )
        self.history_limit = (
            chat_history_limit
            if chat_history_limit is not None
            else int(_read_float_env("TG_EVENT_ENGINE_HISTORY_LIMIT", 3, minimum=0))
        )
        self.retry_wait = (
            chat_retry_wait
            if chat_retry_wait is not None
            else _read_float_env("TG_EVENT_ENGINE_RETRY_WAIT", 2.0, minimum=0.0)
        )
        self.action_timeout = (
            chat_action_timeout
            if chat_action_timeout is not None
            else _read_float_env("TG_EVENT_ENGINE_ACTION_TIMEOUT", 45.0)
        )
        self.send_timeout = (
            chat_send_timeout
            if chat_send_timeout is not None
            else _read_float_env("TG_EVENT_ENGINE_SEND_TIMEOUT", self.action_timeout)
        )
        self.media_timeout = (
            chat_media_timeout
            if chat_media_timeout is not None
            else min(
                self.action_timeout,
                _read_float_env("TG_EVENT_ENGINE_MEDIA_TIMEOUT", 15.0, minimum=1.0),
            )
        )
        self.ai_timeout = (
            chat_ai_timeout
            if chat_ai_timeout is not None
            else min(
                self.action_timeout,
                _read_float_env("TG_EVENT_ENGINE_AI_TIMEOUT", 30.0, minimum=1.0),
            )
        )
        self.callback_timeout = (
            chat_callback_timeout
            if chat_callback_timeout is not None
            else _read_float_env("TG_CALLBACK_TIMEOUT", 10.0, minimum=0.1)
        )
        self.callback_timeout_configured = chat_callback_timeout is not None
        self.callback_retries = (
            chat_callback_retries
            if chat_callback_retries is not None
            else int(_read_float_env("TG_CALLBACK_RETRIES", 3, minimum=1))
        )
        self.callback_retries_configured = chat_callback_retries is not None
        self.history_rescue_interval = _read_float_env(
            "TG_EVENT_ENGINE_HISTORY_RESCUE_INTERVAL",
            5.0,
            minimum=1.0,
        ) if chat_history_rescue_interval is None else chat_history_rescue_interval
        self.history_rpc_timeout = _read_float_env(
            "TG_EVENT_ENGINE_HISTORY_RPC_TIMEOUT",
            8.0,
            minimum=1.0,
        ) if chat_history_rpc_timeout is None else chat_history_rpc_timeout
        self.history_failure_threshold = (
            chat_history_failure_threshold
            if chat_history_failure_threshold is not None
            else int(_read_float_env("TG_EVENT_ENGINE_HISTORY_FAILURE_THRESHOLD", 2, minimum=0))
        )
        self.history_result_max_age = _read_float_env(
            "TG_EVENT_ENGINE_HISTORY_RESULT_MAX_AGE",
            600.0,
            minimum=0.0,
        ) if chat_history_result_max_age is None else chat_history_result_max_age
        chat_ai_fallback = _optional_bool(getattr(chat, "event_ai_fallback", None))
        if chat_ai_fallback is None:
            self.ai_fallback_enabled = os.environ.get("TG_EVENT_ENGINE_AI_FALLBACK", "0").strip().lower() in {
                "1",
                "true",
                "yes",
                "on",
            }
        else:
            self.ai_fallback_enabled = chat_ai_fallback
        self._last_history_rescue_at = 0.0
        self.history_rescue_min_message_id: int | None = None
        self.history_rescue_tracked_message_ids: set[int] = set()
        self.history_scan_lock = asyncio.Lock()
        self.history_scan_counts = {
            "startup": 0,
            "rescue": 0,
            "failed": 0,
            "messages_seen": 0,
            "messages_allowed": 0,
            "messages_handled": 0,
            "duplicates": 0,
            "tracked_rechecks": 0,
            "expired": 0,
            "filtered_before_entry": 0,
            "filtered_expired": 0,
            "hard_failures_skipped": 0,
            "unhandled_duplicates": 0,
            "circuit_opened": 0,
            "concurrent_skipped": 0,
            "cancelled": 0,
        }
        self.history_consecutive_failures = 0
        self.history_rescue_suspended = False
        self.last_history_scan = {
            "source": None,
            "status": None,
            "message_count": 0,
            "allowed_count": 0,
            "handled_count": 0,
            "error_type": None,
            "attempt_epoch": 0,
            "current_response_index": 0,
            "current_action": "",
            "retry_count": 0,
            "retry_budget_remaining": 0,
            "retry_pending": False,
        }
        self._retry_task: asyncio.Task | None = None
        self._handling_startup_history = False
        self._final_state_logged = False
        self.attempt_epoch = 0
        self.stale_callback_texts = 0
        self._last_response_action_should_advance = True

    def _finish(self, status: EventRunStatus, message: str = "") -> None:
        if self.finished.is_set():
            return
        self.result = EventRunResult(status=status, message=message)
        self.finished.set()

    def _text_matches(self, text: str, keywords: Iterable[str]) -> str | None:
        normalized_text = clean_text_for_match(text)
        if not normalized_text:
            return None
        for keyword in keywords:
            normalized_keyword = clean_text_for_match(keyword)
            if normalized_keyword and normalized_keyword in normalized_text:
                return keyword
        return None

    def _classify_text(
        self,
        text: str,
        *,
        source: str = "",
        message_id: int | None = None,
    ) -> bool:
        if not text or not self.spec.requires_result:
            return False
        match_meta = {
            "chat_id": self.chat.chat_id,
            "source": source,
            "message_id": message_id,
            **self._hard_timeout_context_meta(),
        }
        if keyword := self._text_matches(text, self.spec.success_keywords):
            self.log(
                f"事件引擎命中结果关键字: {keyword}",
                level="success",
                stage="result",
                event="event_engine_success_matched",
                meta=match_meta | {"keyword": keyword},
            )
            self._finish(EventRunStatus.SUCCESS, f"matched success keyword: {keyword}")
            return True
        return False

    async def handle_message(self, message: Message) -> None:
        if self.finished.is_set():
            self._record_message_skip("finished", message)
            return
        if not self._is_inbound_chat_message(message):
            self._record_message_skip("non_inbound", message)
            return
        # Terminal results must not queue behind sends/waits. Classification is
        # synchronous; only action execution/advancement needs the message lock.
        if self.spec.requires_result and self.message_lock.locked():
            version = message_version(message)
            if (
                version not in self.stale_attempt_versions
                and version not in self.processed_versions
                and version not in self.processing_versions
                and self._classify_text(
                    get_message_text_content(message),
                    source="realtime",
                    message_id=getattr(message, "id", None),
                )
            ):
                self._mark_message_processed_for_attempt(version, self.attempt_epoch)
                return
        async with self.message_lock:
            await self._handle_message_locked(message)

    async def _handle_message_locked(self, message: Message) -> None:
        if self.finished.is_set():
            self._record_message_skip("finished", message)
            return
        version = message_version(message)
        if version in self.stale_attempt_versions:
            self._record_message_skip("stale_attempt", message, version=version)
            return
        if version in self.processed_versions:
            self._record_message_skip("duplicate", message, version=version)
            return
        if version in self.processing_versions:
            self._record_message_skip("concurrent_duplicate", message, version=version)
            return
        attempt_epoch = self.attempt_epoch
        self.processing_versions.add(version)
        try:
            try:
                message_readable = readable_message(message)
            except Exception:
                message_readable = f"Message(id={getattr(message, 'id', None)})"
            self.log(
                f"事件引擎收到消息: {message_readable}",
                stage="message",
                event="event_engine_message_received",
                meta={"chat_id": message.chat.id, "message_id": message.id},
            )
            text = get_message_text_content(message)
            current_action = self._current_response_action()
            if self._classify_text(
                text,
                source="realtime",
                message_id=getattr(message, "id", None),
            ):
                self._mark_message_processed_for_attempt(version, attempt_epoch)
                return
            retry_pending = self._retry_task and not self._retry_task.done()
            if not retry_pending and await self._handle_current_response_action(message):
                if self._mark_message_processed_for_attempt(version, attempt_epoch):
                    self._track_history_rescue_message(message)
                return
            if await self._handle_unexpected_interaction(message):
                self._mark_message_processed_for_attempt(version, attempt_epoch)
                return
            self._record_message_unhandled(
                message,
                version=version,
                current_action=current_action,
                retry_pending=retry_pending,
            )
        except (TimeoutError, asyncio.TimeoutError, errors.RPCError) as e:
            context = self._hard_timeout_context_meta()
            self.log(
                f"事件引擎处理消息超时/Telegram 错误: {e}",
                level="WARNING",
                stage="action",
                event="event_engine_message_retryable_error",
                meta={
                    "chat_id": self.chat.chat_id,
                    "message_id": getattr(message, "id", None),
                    "error_type": _retryable_error_type(e),
                    "operation": getattr(e, "operation", "message"),
                    "timeout_scope": getattr(e, "operation", "message"),
                    "operation_timeout": getattr(e, "timeout", self.action_timeout),
                    "attempt_epoch": context["attempt_epoch"],
                    "current_response_index": context["current_response_index"],
                    "current_action": context["current_action"],
                    "retry_count": context["retry_count"],
                    "retry_budget_remaining": context["retry_budget_remaining"],
                    "retry_pending": context["retry_pending"],
                },
            )
            self._schedule_retry(
                f"retryable error: {e}",
                source="message",
                message_id=getattr(message, "id", None),
                trigger="message_retryable_error",
            )
        except asyncio.CancelledError:
            self._record_message_processing_cancelled(
                message,
                version=version,
                attempt_epoch=attempt_epoch,
            )
            raise
        except Exception as e:
            self.log(
                f"事件引擎处理消息失败: {e}",
                level="ERROR",
                stage="action",
                event="event_engine_message_error",
                meta={"chat_id": self.chat.chat_id, "message_id": getattr(message, "id", None), "error_type": _retryable_error_type(e)},
            )
            self._finish(EventRunStatus.FAILED, str(e))
        finally:
            self.processing_versions.discard(version)

    async def run(self) -> EventRunResult:
        self.log(
            "事件引擎开始执行",
            stage="action",
            event="event_engine_started",
            meta={"chat_id": self.chat.chat_id, "timeout": self.timeout},
        )
        try:
            history_handled = await self._walk_history()
            if self.finished.is_set():
                return self._complete_run("history")
            if not history_handled:
                async with self.message_lock:
                    await self._send_initial_actions()
                    await self._drain_immediate_response_actions()
                    self._finish_if_no_result_required()
                if self.finished.is_set():
                    return self._complete_run("initial_actions")
            try:
                # Reserve explicit wait time for the first attempt and inline retries.
                # RPC/action timeouts stay unchanged; waiting is not a failed RPC.
                wait_budget = action_wait_budget(
                    (action.model_dump() for action in self.chat.actions), self.max_inline_retries,
                )
                # Startup/entry waits happened before this timer. Subtract them
                # so the complete run fits the worker's shared wait allowance.
                effective_timeout = self.timeout + max(0, wait_budget - self._completed_wait_seconds)
                result = await asyncio.wait_for(self._wait_finished(), timeout=effective_timeout)
                self._log_final_state(result, source="wait_finished")
                return result
            except asyncio.TimeoutError:
                self._log_timeout_state()
                error = BusinessRetryableError(
                    f"Event engine timed out after {effective_timeout}s. chat_id={self.chat.chat_id}"
                )
                self._log_final_state(
                    EventRunResult(EventRunStatus.FAILED, str(error)),
                    source="timeout",
                )
                raise error
        except Exception as e:
            if not self._final_state_logged:
                self._log_final_state(
                    EventRunResult(EventRunStatus.FAILED, str(e) or _retryable_error_type(e)),
                    source="exception",
                )
            raise
        finally:
            if self._retry_task and not self._retry_task.done():
                self._retry_task.cancel()
                await asyncio.gather(self._retry_task, return_exceptions=True)

    def _complete_run(self, source: str) -> EventRunResult:
        result = self.result or EventRunResult(EventRunStatus.FAILED, "missing result")
        self._log_final_state(result, source=source)
        return result

    async def _wait_finished(self) -> EventRunResult:
        while not self.finished.is_set():
            if self.history_limit <= 0:
                await self.finished.wait()
                break
            now = asyncio.get_running_loop().time()
            interval = max(0.2, self.history_rescue_interval)
            if not self.history_rescue_suspended and now - self._last_history_rescue_at >= interval:
                self._last_history_rescue_at = now
                await self._walk_history_rescue_until_finished()
            delay = interval if self.history_rescue_suspended else max(0.2, interval - (asyncio.get_running_loop().time() - self._last_history_rescue_at))
            try:
                await asyncio.wait_for(self.finished.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass
        return self.result or EventRunResult(EventRunStatus.FAILED, "missing result")

    def _state_snapshot_meta(self) -> dict:
        action = self._current_response_action()
        return {
            "chat_id": self.chat.chat_id,
            "timeout": self.timeout,
            "current_response_index": self.current_response_index,
            "response_action_count": len(self.spec.response_actions),
            "current_action": str(action) if action is not None else None,
            "action_timeout": self.action_timeout,
            "send_timeout": self.send_timeout,
            "media_timeout": self.media_timeout,
            "ai_timeout": self.ai_timeout,
            "callback_timeout": self.callback_timeout,
            "callback_retries": self.callback_retries,
            "ai_fallback_enabled": self.ai_fallback_enabled,
            "retry_count": self.retry_count,
            "max_inline_retries": self.max_inline_retries,
            "retry_wait": self.retry_wait,
            "retry_budget_remaining": self._retry_budget_remaining(),
            "retry_suppressed_count": self.retry_suppressed_count,
            "retry_pending": bool(self._retry_task and not self._retry_task.done()),
            "attempt_epoch": self.attempt_epoch,
            "history_limit": self.history_limit,
            "history_rescue_interval": self.history_rescue_interval,
            "history_rpc_timeout": self.history_rpc_timeout,
            "history_result_max_age": self.history_result_max_age,
            "history_failure_threshold": self.history_failure_threshold,
            "history_consecutive_failures": self.history_consecutive_failures,
            "history_rescue_suspended": self.history_rescue_suspended,
            "history_rescue_min_message_id": self.history_rescue_min_message_id,
            "history_rescue_tracked_message_ids": len(self.history_rescue_tracked_message_ids),
            "history_startup_scans": self.history_scan_counts["startup"],
            "history_rescue_scans": self.history_scan_counts["rescue"],
            "history_failed_scans": self.history_scan_counts["failed"],
            "history_circuit_opened": self.history_scan_counts["circuit_opened"],
            "history_concurrent_skipped": self.history_scan_counts["concurrent_skipped"],
            "history_cancelled_scans": self.history_scan_counts["cancelled"],
            "history_scan_in_progress": self.history_scan_lock.locked(),
            "history_messages_seen": self.history_scan_counts["messages_seen"],
            "history_messages_allowed": self.history_scan_counts["messages_allowed"],
            "history_messages_handled": self.history_scan_counts["messages_handled"],
            "history_duplicate_messages": self.history_scan_counts["duplicates"],
            "history_tracked_rechecks": self.history_scan_counts["tracked_rechecks"],
            "history_expired_messages": self.history_scan_counts["expired"],
            "history_filtered_before_entry": self.history_scan_counts["filtered_before_entry"],
            "history_filtered_expired": self.history_scan_counts["filtered_expired"],
            "history_hard_failures_skipped": self.history_scan_counts["hard_failures_skipped"],
            "history_unhandled_duplicates": self.history_scan_counts["unhandled_duplicates"],
            "last_history_scan_source": self.last_history_scan["source"],
            "last_history_scan_status": self.last_history_scan["status"],
            "last_history_scan_message_count": self.last_history_scan["message_count"],
            "last_history_scan_allowed_count": self.last_history_scan["allowed_count"],
            "last_history_scan_handled_count": self.last_history_scan["handled_count"],
            "last_history_scan_error_type": self.last_history_scan["error_type"],
            "last_history_scan_attempt_epoch": self.last_history_scan["attempt_epoch"],
            "last_history_scan_current_response_index": self.last_history_scan[
                "current_response_index"
            ],
            "last_history_scan_current_action": self.last_history_scan["current_action"],
            "last_history_scan_retry_count": self.last_history_scan["retry_count"],
            "last_history_scan_retry_budget_remaining": self.last_history_scan[
                "retry_budget_remaining"
            ],
            "last_history_scan_retry_pending": self.last_history_scan["retry_pending"],
            "processed_versions": len(self.processed_versions),
            "processing_versions": len(self.processing_versions),
            "sent_captcha_versions": len(self.sent_captcha_versions),
            "captcha_result_text_preemptions": self.captcha_result_text_preemptions,
            "response_messages_sent": self.response_message_count,
            "clicked_versions": len(self.clicked_versions),
            "skipped_finished": self.message_skip_counts["finished"],
            "skipped_non_inbound": self.message_skip_counts["non_inbound"],
            "skipped_duplicate": self.message_skip_counts["duplicate"],
            "skipped_concurrent_duplicate": self.message_skip_counts["concurrent_duplicate"],
            "skipped_clicked_duplicate": self.message_skip_counts["clicked_duplicate"],
            "message_processing_cancelled": self.message_skip_counts["cancelled"],
            "unhandled_messages": self.message_skip_counts["unhandled"],
            "callback_confirmed": self.callback_result_counts["confirmed"],
            "callback_trusted_timeout": self.callback_result_counts["trusted_timeout"],
            "callback_data_invalid_after_timeout": self.callback_result_counts["data_invalid_after_timeout"],
            "callback_unconfirmed": self.callback_result_counts["unconfirmed"],
            "stale_callback_texts": self.stale_callback_texts,
        }

    def _log_timeout_state(self) -> None:
        self.log(
            "事件引擎等待超时状态快照",
            level="WARNING",
            stage="result",
            event="event_engine_timeout_state",
            visible=False,
            meta=self._state_snapshot_meta(),
        )

    def _log_final_state(self, result: EventRunResult, *, source: str) -> None:
        if self._final_state_logged:
            return
        self._final_state_logged = True
        meta = self._state_snapshot_meta()
        meta.update(
            {
                "status": result.status,
                "message": result.message,
                "source": source,
            }
        )
        self.log(
            "事件引擎最终状态快照",
            level="success" if result.status in {EventRunStatus.SUCCESS, EventRunStatus.CHECKED} else "ERROR",
            stage="result",
            event="event_engine_final_state",
            visible=False,
            meta=meta,
        )
