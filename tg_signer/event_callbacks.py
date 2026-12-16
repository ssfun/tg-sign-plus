from __future__ import annotations

import asyncio

from pyrogram import errors
from pyrogram.types import Message

from tg_signer_contracts.events import (
    EVENT_ENGINE_BUTTON_CALLBACK_RELEASED_FOR_RETRY,
    EVENT_ENGINE_HARD_TIMEOUT_LATE_CANCELLED,
    EVENT_ENGINE_HARD_TIMEOUT_LATE_COMPLETED,
    EVENT_ENGINE_HARD_TIMEOUT_LATE_EXCEPTION,
)

from .callback_actions import CallbackAnswerResult
from .event_spec import (
    EventHardTimeoutError,
    _optional_bool,
    _optional_float,
    _optional_int,
    _retryable_error_type,
)


class EventCallbackMixin:
    async def _handle_callback_text(
        self,
        text: str,
        *,
        chat_id=None,
        message_id=None,
        attempt_epoch: int | None = None,
    ) -> None:
        if not text:
            return
        if attempt_epoch is not None and attempt_epoch != self.attempt_epoch:
            self.stale_callback_texts += 1
            self.log(
                "事件引擎跳过旧尝试按钮弹窗文本",
                stage="result",
                event="event_engine_stale_callback_text_skipped",
                visible=False,
                meta={
                    "chat_id": chat_id or self.chat.chat_id,
                    "message_id": message_id,
                    "callback_attempt_epoch": attempt_epoch,
                    "current_attempt_epoch": self.attempt_epoch,
                    "stale_callback_texts": self.stale_callback_texts,
                },
            )
            return
        if self.finished.is_set():
            self.log(
                "事件引擎已结束，跳过晚到按钮弹窗文本",
                stage="result",
                event="event_engine_callback_text_skipped_after_finished",
                visible=False,
                meta={
                    "chat_id": chat_id or self.chat.chat_id,
                    "message_id": message_id,
                    "attempt_epoch": self.attempt_epoch,
                    "status": self.result.status.value if self.result else "",
                },
            )
            return
        self.log(
            f"事件引擎处理按钮弹窗: {text}",
            stage="result",
            event="event_engine_callback_text_received",
            meta={
                "chat_id": chat_id or self.chat.chat_id,
                "message_id": message_id,
                "attempt_epoch": self.attempt_epoch,
            },
        )
        self._classify_text(
            text,
            source="callback_text",
            message_id=message_id,
        )

    def _callback_budget_kwargs(self) -> dict:
        kwargs = {}
        if self.callback_timeout_configured:
            kwargs["callback_timeout"] = self.callback_timeout
        if self.callback_retries_configured:
            kwargs["callback_retries"] = self.callback_retries
        return kwargs

    def _callback_operation_timeout(self) -> float:
        retry_wait_budget = max(self.callback_retries - 1, 0)
        callback_budget = (self.callback_timeout * self.callback_retries) + retry_wait_budget + 0.05
        return min(self.action_timeout, max(callback_budget, self.callback_timeout))

    def _retry_context_meta(self, *, retry_pending: bool) -> dict:
        action = self._current_response_action()
        return {
            "attempt_epoch": self.attempt_epoch,
            "current_response_index": self.current_response_index,
            "current_action": str(action) if action is not None else "",
            "retry_count": self.retry_count,
            "retry_budget_remaining": self._retry_budget_remaining(),
            "retry_pending": retry_pending,
        }

    def _callback_context_meta(self) -> dict:
        return self._retry_context_meta(
            retry_pending=bool(self._retry_task and not self._retry_task.done())
        )

    def _hard_timeout_context_meta(self) -> dict:
        action = self._current_response_action()
        return {
            "attempt_epoch": self.attempt_epoch,
            "current_response_index": self.current_response_index,
            "current_action": str(action) if action is not None else "",
            "retry_count": self.retry_count,
            "retry_budget_remaining": self._retry_budget_remaining(),
            "retry_pending": bool(self._retry_task and not self._retry_task.done()),
        }

    def _log_button_callback_exception(
        self,
        *,
        message: Message,
        button_text: str,
        source: str,
        trusted_timeout: bool,
        operation_timeout: float,
        exc: BaseException,
    ) -> None:
        context = self._callback_context_meta()
        self.log(
            f"事件引擎按钮回调异常: [{button_text}] {exc}",
            level="WARNING",
            stage="action",
            event="event_engine_button_callback_exception",
            meta={
                "chat_id": message.chat.id,
                "message_id": message.id,
                "button_text": button_text,
                "source": source,
                "trusted_timeout": trusted_timeout,
                "callback_timeout": self.callback_timeout,
                "callback_retries": self.callback_retries,
                "operation_timeout": operation_timeout,
                "error_type": type(exc).__name__,
                "attempt_epoch": context["attempt_epoch"],
                "current_response_index": context["current_response_index"],
                "current_action": context["current_action"],
                "retry_count": context["retry_count"],
                "retry_budget_remaining": context["retry_budget_remaining"],
                "retry_pending": context["retry_pending"],
            },
        )

    def _log_button_callback_unconfirmed(
        self,
        *,
        message: Message,
        button_text: str,
        source: str,
        callback_result: CallbackAnswerResult,
    ) -> None:
        context = self._callback_context_meta()
        self.log(
            f"事件引擎按钮回调未确认，允许后续重试: [{button_text}]",
            level="WARNING",
            stage="action",
            event="event_engine_button_callback_unconfirmed",
            meta={
                "chat_id": message.chat.id,
                "message_id": message.id,
                "button_text": button_text,
                "source": source,
                "attempt_epoch": context["attempt_epoch"],
                "current_response_index": context["current_response_index"],
                "current_action": context["current_action"],
                "retry_count": context["retry_count"],
                "retry_budget_remaining": context["retry_budget_remaining"],
                "retry_pending": context["retry_pending"],
                "callback_status": callback_result.status,
                "callback_reason": callback_result.reason,
                "callback_attempt": callback_result.attempt,
                "callback_max_retries": callback_result.max_retries,
                "callback_timeout": callback_result.timeout,
                "callback_error_type": callback_result.error_type,
                "callback_had_timeout": callback_result.had_timeout,
            },
        )

    def _record_button_callback_released_for_retry(
        self,
        *,
        message: Message,
        button_text: str,
        source: str,
        callback_result: CallbackAnswerResult,
    ) -> None:
        context = self._callback_context_meta()
        self.log(
            "事件引擎已释放未确认按钮点击版本，允许后续重试",
            level="WARNING",
            stage="action",
            event=EVENT_ENGINE_BUTTON_CALLBACK_RELEASED_FOR_RETRY,
            meta={
                "chat_id": message.chat.id,
                "message_id": message.id,
                "button_text": button_text,
                "source": source,
                "attempt_epoch": context["attempt_epoch"],
                "current_response_index": context["current_response_index"],
                "current_action": context["current_action"],
                "retry_count": context["retry_count"],
                "retry_budget_remaining": context["retry_budget_remaining"],
                "retry_pending": context["retry_pending"],
                "callback_status": callback_result.status,
                "callback_attempt": callback_result.attempt,
                "callback_max_retries": callback_result.max_retries,
                "callback_timeout": callback_result.timeout,
                "callback_had_timeout": callback_result.had_timeout,
                "clicked_versions": len(self.clicked_versions),
                "released_for_retry": True,
            },
        )

    def _consume_late_task_result(self, done_task: asyncio.Task, *, operation: str, meta: dict) -> None:
        try:
            exc = done_task.exception()
        except asyncio.CancelledError:
            self.log(
                "事件引擎硬超时后台任务已取消",
                stage="action",
                event=EVENT_ENGINE_HARD_TIMEOUT_LATE_CANCELLED,
                visible=False,
                meta=meta | {"operation": operation},
            )
        except Exception:
            self.log(
                "事件引擎硬超时后台任务异常结束",
                level="WARNING",
                stage="action",
                event=EVENT_ENGINE_HARD_TIMEOUT_LATE_EXCEPTION,
                meta=meta | {"operation": operation, "error_type": "Exception"},
            )
        else:
            if exc is not None:
                self.log(
                    f"事件引擎硬超时后台任务晚到异常: {exc}",
                    level="WARNING",
                    stage="action",
                    event=EVENT_ENGINE_HARD_TIMEOUT_LATE_EXCEPTION,
                    meta=meta | {"operation": operation, "error_type": type(exc).__name__},
                )
            else:
                self.log(
                    "事件引擎硬超时后台任务晚到完成",
                    stage="action",
                    event=EVENT_ENGINE_HARD_TIMEOUT_LATE_COMPLETED,
                    visible=False,
                    meta=meta | {"operation": operation},
                )

    async def _request_button_callback(
        self,
        *,
        message: Message,
        callback_data,
        trusted_timeout: bool,
        button_text: str,
        source: str,
    ) -> CallbackAnswerResult:
        operation_timeout = self._callback_operation_timeout()
        attempt_epoch = self.attempt_epoch
        callback_task = asyncio.create_task(
            self.request_callback_answer(
                self.app,
                message.chat.id,
                message.id,
                callback_data,
                trust_consumed_after_timeout=trusted_timeout,
                callback_text_handler=lambda text, **kwargs: self._handle_callback_text(
                    text,
                    attempt_epoch=attempt_epoch,
                    **kwargs,
                ),
                **self._callback_budget_kwargs(),
            )
        )
        try:
            done, _ = await asyncio.wait(
                {callback_task},
                timeout=operation_timeout,
                return_when=asyncio.FIRST_COMPLETED,
            )
        except asyncio.CancelledError:
            if not callback_task.done():
                callback_task.cancel()
                callback_task.add_done_callback(
                    lambda done_task: self._consume_late_task_result(
                        done_task,
                        operation="callback",
                        meta={
                            "chat_id": message.chat.id,
                            "message_id": message.id,
                            "source": source,
                            "timeout": operation_timeout,
                            "timeout_scope": "callback",
                            "cancelled_by_parent": True,
                            **self._hard_timeout_context_meta(),
                        },
                    )
                )
            raise
        try:
            if callback_task in done:
                return self._normalize_callback_result(await callback_task)
            callback_task.cancel()
            callback_task.add_done_callback(
                lambda done_task: self._consume_late_task_result(
                    done_task,
                    operation="callback",
                    meta={
                        "chat_id": message.chat.id,
                        "message_id": message.id,
                        "source": source,
                        "timeout": operation_timeout,
                        "timeout_scope": "callback",
                        **self._hard_timeout_context_meta(),
                    },
                )
            )
            raise EventHardTimeoutError("callback", operation_timeout)
        except (TimeoutError, asyncio.TimeoutError) as e:
            if callback_task.done() and not callback_task.cancelled():
                callback_exc = callback_task.exception()
                if callback_exc is not None:
                    self._log_button_callback_exception(
                        message=message,
                        button_text=button_text,
                        source=source,
                        trusted_timeout=trusted_timeout,
                        operation_timeout=operation_timeout,
                        exc=callback_exc,
                    )
                    raise callback_exc
            context = self._callback_context_meta()
            self.log(
                f"事件引擎按钮回调外层超时: [{button_text}]",
                level="WARNING",
                stage="action",
                event="event_engine_button_callback_outer_timeout",
                meta={
                    "chat_id": message.chat.id,
                    "message_id": message.id,
                    "button_text": button_text,
                    "source": source,
                    "trusted_timeout": trusted_timeout,
                    "callback_timeout": self.callback_timeout,
                    "callback_retries": self.callback_retries,
                    "timeout_scope": "callback",
                    "operation_timeout": operation_timeout,
                    "error_type": _retryable_error_type(e),
                    "attempt_epoch": context["attempt_epoch"],
                    "current_response_index": context["current_response_index"],
                    "current_action": context["current_action"],
                    "retry_count": context["retry_count"],
                    "retry_budget_remaining": context["retry_budget_remaining"],
                    "retry_pending": context["retry_pending"],
                },
            )
            return CallbackAnswerResult(
                confirmed=trusted_timeout,
                status="trusted_timeout" if trusted_timeout else "timeout_failed",
                reason=str(e),
                attempt=0,
                max_retries=self.callback_retries,
                timeout=self.callback_timeout,
                error_type=_retryable_error_type(e),
                had_timeout=True,
                trusted_consumed=trusted_timeout,
            )
        except errors.RPCError as e:
            self._log_button_callback_exception(
                message=message,
                button_text=button_text,
                source=source,
                trusted_timeout=trusted_timeout,
                operation_timeout=operation_timeout,
                exc=e,
            )
            raise

    async def _send_with_timeout(
        self,
        sender,
        *args,
        timeout: float | None = None,
        meta: dict | None = None,
        **kwargs,
    ):
        send_meta = {"chat_id": args[0] if args else self.chat.chat_id}
        if meta:
            send_meta.update(meta)
        return await self._await_with_hard_timeout(
            sender(*args, **kwargs),
            timeout=timeout or self.send_timeout,
            operation="send",
            meta=send_meta,
        )

    async def _await_with_hard_timeout(self, awaitable, *, timeout: float, operation: str, meta: dict | None = None):
        timeout_meta = (
            {"timeout_scope": operation}
            | (meta or {})
            | self._hard_timeout_context_meta()
        )
        task = asyncio.create_task(awaitable)
        try:
            done, _ = await asyncio.wait({task}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
        except asyncio.CancelledError:
            if not task.done():
                task.cancel()
                task.add_done_callback(
                    lambda done_task: self._consume_late_task_result(
                        done_task,
                        operation=operation,
                        meta=timeout_meta
                        | {
                            "timeout": timeout,
                            "timeout_scope": operation,
                            "cancelled_by_parent": True,
                        },
                    )
                )
            raise
        if task in done:
            return await task
        task.cancel()
        task.add_done_callback(
            lambda done_task: self._consume_late_task_result(
                done_task,
                operation=operation,
                meta=timeout_meta | {"timeout": timeout, "timeout_scope": operation},
            )
        )
        raise EventHardTimeoutError(operation, timeout)

    async def _download_message_media(self, message: Message, *, source: str):
        try:
            return await self._await_with_hard_timeout(
                self.app.download_media(message.photo.file_id, in_memory=True),
                timeout=self.media_timeout,
                operation="media",
                meta={
                    "chat_id": message.chat.id,
                    "message_id": getattr(message, "id", None),
                    "source": source,
                },
            )
        except (TimeoutError, asyncio.TimeoutError, errors.RPCError) as e:
            self.log(
                f"事件引擎媒体下载失败: {e}",
                level="WARNING",
                stage="action",
                event="event_engine_media_download_retryable_error",
                meta={
                    "chat_id": message.chat.id,
                    "message_id": getattr(message, "id", None),
                    "source": source,
                    "timeout_scope": getattr(e, "operation", "media"),
                    "error_type": _retryable_error_type(e),
                    "timeout": self.media_timeout,
                },
            )
            raise

    async def _call_ai_tool(self, message: Message, source: str, awaitable):
        try:
            return await self._await_with_hard_timeout(
                awaitable,
                timeout=self.ai_timeout,
                operation="ai",
                meta={
                    "chat_id": message.chat.id,
                    "message_id": getattr(message, "id", None),
                    "source": source,
                },
            )
        except (TimeoutError, asyncio.TimeoutError, errors.RPCError) as e:
            self.log(
                f"事件引擎 AI 调用失败: {e}",
                level="WARNING",
                stage="action",
                event="event_engine_ai_retryable_error",
                meta={
                    "chat_id": message.chat.id,
                    "message_id": getattr(message, "id", None),
                    "source": source,
                    "timeout_scope": getattr(e, "operation", "ai"),
                    "error_type": _retryable_error_type(e),
                    "timeout": self.ai_timeout,
                },
            )
            raise

    async def _get_ai_tools_with_timeout(self, message: Message, *, source: str):
        try:
            return await self._await_with_hard_timeout(
                asyncio.to_thread(self.get_ai_tools),
                timeout=self.ai_timeout,
                operation="ai_tools",
                meta={
                    "chat_id": message.chat.id,
                    "message_id": getattr(message, "id", None),
                    "source": source,
                },
            )
        except (TimeoutError, asyncio.TimeoutError, errors.RPCError) as e:
            self.log(
                f"事件引擎 AI 工具加载失败: {e}",
                level="WARNING",
                stage="action",
                event="event_engine_ai_retryable_error",
                meta={
                    "chat_id": message.chat.id,
                    "message_id": getattr(message, "id", None),
                    "source": source,
                    "operation": "ai_tools",
                    "timeout_scope": getattr(e, "operation", "ai_tools"),
                    "error_type": _retryable_error_type(e),
                    "timeout": self.ai_timeout,
                },
            )
            raise

    def _normalize_callback_result(self, result) -> CallbackAnswerResult:
        if isinstance(result, CallbackAnswerResult):
            return result
        if isinstance(result, dict):
            status = str(result.get("status") or "").strip()
            confirmed_value = _optional_bool(result.get("confirmed"))
            confirmed = (
                confirmed_value
                if confirmed_value is not None
                else status in {"confirmed", "trusted_timeout", "data_invalid_after_timeout"}
            )
            return CallbackAnswerResult(
                confirmed=confirmed,
                status=status or ("confirmed" if confirmed else "unconfirmed"),
                reason=str(result.get("reason") or ""),
                attempt=_optional_int(result.get("attempt"), minimum=0) or 0,
                max_retries=_optional_int(result.get("max_retries"), minimum=0) or 0,
                timeout=_optional_float(result.get("timeout"), minimum=0.0) or 0.0,
                error_type=str(result.get("error_type") or ""),
                had_timeout=_optional_bool(result.get("had_timeout")) or False,
                callback_text=str(result.get("callback_text") or ""),
                trusted_consumed=_optional_bool(result.get("trusted_consumed")) or False,
            )
        return CallbackAnswerResult(
            confirmed=bool(result),
            status="confirmed" if result else "unconfirmed",
        )

    def _record_callback_result(
        self,
        result: CallbackAnswerResult,
        *,
        message: Message,
        button_text: str,
        source: str,
    ) -> None:
        context = self._callback_context_meta()
        if result.status in self.callback_result_counts:
            self.callback_result_counts[result.status] += 1
        elif result.confirmed:
            self.callback_result_counts["confirmed"] += 1
        else:
            self.callback_result_counts["unconfirmed"] += 1
        self.log(
            "事件引擎按钮回调结果",
            stage="action",
            event="event_engine_button_callback_result",
            visible=False,
            meta={
                "chat_id": message.chat.id,
                "message_id": message.id,
                "button_text": button_text,
                "source": source,
                "attempt_epoch": context["attempt_epoch"],
                "current_response_index": context["current_response_index"],
                "current_action": context["current_action"],
                "retry_count": context["retry_count"],
                "retry_budget_remaining": context["retry_budget_remaining"],
                "retry_pending": context["retry_pending"],
                "confirmed": result.confirmed,
                "callback_status": result.status,
                "callback_reason": result.reason,
                "callback_attempt": result.attempt,
                "callback_max_retries": result.max_retries,
                "callback_timeout": result.timeout,
                "callback_error_type": result.error_type,
                "callback_had_timeout": result.had_timeout,
                "trusted_consumed": result.trusted_consumed,
                "has_callback_text": bool(result.callback_text),
            },
        )

    def _record_button_click_duplicate(self, message: Message, *, button_text: str, source: str) -> None:
        self.message_skip_counts["clicked_duplicate"] += 1
        self.log(
            "事件引擎跳过已点击按钮版本",
            stage="action",
            event="event_engine_button_click_duplicate_skipped",
            visible=False,
            meta={
                "chat_id": self.chat.chat_id,
                "message_id": getattr(message, "id", None),
                "button_text": button_text,
                "source": source,
                "clicked_duplicate": self.message_skip_counts["clicked_duplicate"],
            },
        )
