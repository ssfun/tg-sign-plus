from __future__ import annotations

import asyncio

from pyrogram import errors

from tg_signer.config import (
    SendDiceAction,
    SendTextAction,
    WaitAction,
)
from tg_signer_contracts.errors import BusinessRetryableError

from .event_spec import (
    EventRunStatus,
    _retryable_error_type,
)


class EventRetryMixin:
    def _retry_budget_remaining(self) -> int:
        return max(self.max_inline_retries - self.retry_count, 0)

    def _schedule_retry(
        self,
        reason: str,
        *,
        source: str = "",
        message_id: int | None = None,
        trigger: str = "",
    ) -> None:
        retry_trigger_meta = {
            "retry_source": source,
            "retry_message_id": message_id,
            "retry_trigger": trigger,
        }
        if self.finished.is_set():
            self.log(
                f"事件引擎已结束，忽略晚到重试信号: {reason}",
                level="WARNING",
                stage="action",
                event="event_engine_retry_skipped_after_finished",
                meta={
                    "chat_id": self.chat.chat_id,
                    "reason": reason,
                    "finished": True,
                    "status": self.result.status.value if self.result else "",
                    "retry_count": self.retry_count,
                    "max_inline_retries": self.max_inline_retries,
                    "retry_budget_remaining": self._retry_budget_remaining(),
                    **retry_trigger_meta,
                    **self._retry_context_meta(retry_pending=False),
                },
            )
            return
        if self._retry_task and not self._retry_task.done():
            self.retry_suppressed_count += 1
            self.log(
                f"事件引擎已有重试任务运行中，忽略重复重试信号: {reason}",
                level="WARNING",
                stage="action",
                event="event_engine_retry_suppressed",
                meta={
                    "chat_id": self.chat.chat_id,
                    "reason": reason,
                    "retry_count": self.retry_count,
                    "max_inline_retries": self.max_inline_retries,
                    "retry_budget_remaining": self._retry_budget_remaining(),
                    "suppressed_count": self.retry_suppressed_count,
                    **retry_trigger_meta,
                    **self._retry_context_meta(retry_pending=True),
                },
            )
            return
        self.retry_count += 1
        if self.retry_count > self.max_inline_retries:
            self.log(
                f"事件引擎内部重试次数耗尽: {reason}",
                level="ERROR",
                stage="result",
                event="event_engine_retry_limit_exceeded",
                meta={
                    "chat_id": self.chat.chat_id,
                    "retry_count": self.retry_count,
                    "max_inline_retries": self.max_inline_retries,
                    "retry_budget_remaining": self._retry_budget_remaining(),
                    "reason": reason,
                    **retry_trigger_meta,
                    **self._retry_context_meta(retry_pending=False),
                },
            )
            self._finish(EventRunStatus.FAILED, f"retry limit exceeded: {reason}")
            return
        self.current_response_index = 0
        self._reset_attempt_state()
        self.log(
            f"事件引擎准备重试入口动作: {reason}",
            level="WARNING",
            stage="action",
            event="event_engine_retry_scheduled",
            meta={
                "chat_id": self.chat.chat_id,
                "reason": reason,
                    "retry_count": self.retry_count,
                    "max_inline_retries": self.max_inline_retries,
                    "retry_budget_remaining": self._retry_budget_remaining(),
                    **retry_trigger_meta,
                    **self._retry_context_meta(retry_pending=True),
                },
            )
        self._retry_task = asyncio.create_task(
            self._retry_initial_actions(reason, trigger_meta=retry_trigger_meta)
        )

    def _reset_attempt_state(self) -> None:
        previous_attempt_epoch = self.attempt_epoch
        cleared_processed_versions = len(self.processed_versions)
        cleared_sent_captcha_versions = len(self.sent_captcha_versions)
        cleared_clicked_versions = len(self.clicked_versions)
        cleared_history_duplicates = len(self.history_duplicate_versions)
        cleared_history_filtered = len(self.history_filtered_versions)
        cleared_history_unhandled = len(self.history_unhandled_versions)
        cleared_history_unhandled_duplicates = len(self.history_unhandled_duplicate_versions)
        cleared_history_tracked_message_ids = len(self.history_rescue_tracked_message_ids)
        self.attempt_epoch += 1
        self.processed_versions.clear()
        self.sent_captcha_versions.clear()
        self.clicked_versions.clear()
        self.history_duplicate_versions.clear()
        self.history_filtered_versions.clear()
        self.history_unhandled_versions.clear()
        self.history_unhandled_duplicate_versions.clear()
        self.history_rescue_tracked_message_ids.clear()
        self.log(
            "事件引擎重置尝试状态",
            stage="message",
            event="event_engine_attempt_state_reset",
            visible=False,
            meta={
                "chat_id": self.chat.chat_id,
                "previous_attempt_epoch": previous_attempt_epoch,
                "attempt_epoch": self.attempt_epoch,
                "retry_count": self.retry_count,
                "max_inline_retries": self.max_inline_retries,
                "retry_budget_remaining": self._retry_budget_remaining(),
                "cleared_processed_versions": cleared_processed_versions,
                "cleared_sent_captcha_versions": cleared_sent_captcha_versions,
                "cleared_clicked_versions": cleared_clicked_versions,
                "cleared_history_duplicates": cleared_history_duplicates,
                "cleared_history_filtered": cleared_history_filtered,
                "cleared_history_unhandled": cleared_history_unhandled,
                "cleared_history_unhandled_duplicates": cleared_history_unhandled_duplicates,
                "cleared_history_tracked_message_ids": cleared_history_tracked_message_ids,
            },
        )

    def _mark_message_processed_for_attempt(self, version, attempt_epoch: int) -> bool:
        if self.attempt_epoch != attempt_epoch:
            self.stale_attempt_versions.add(version)
            self.log(
                "事件引擎跳过旧尝试消息处理标记",
                stage="message",
                event="event_engine_stale_attempt_processed_mark_skipped",
                visible=False,
                meta={
                    "chat_id": self.chat.chat_id,
                    "message_version_hash": self._message_version_hash(version),
                    "message_attempt_epoch": attempt_epoch,
                    "current_attempt_epoch": self.attempt_epoch,
                    "stale_attempt_versions": len(self.stale_attempt_versions),
                },
            )
            return False
        self.processed_versions.add(version)
        return True

    async def _wait_action(self, action: WaitAction) -> bool:
        self.log(
            f"等待 {action.seconds} 秒",
            stage="action",
            event="event_engine_wait_started",
            meta={"chat_id": self.chat.chat_id, "seconds": action.seconds},
        )
        try:
            await asyncio.wait_for(self.finished.wait(), timeout=action.seconds)
            return False
        except asyncio.TimeoutError:
            self._completed_wait_seconds += action.seconds
            self.log(
                f"等待完成（{action.seconds} 秒）",
                stage="action",
                event="event_engine_wait_completed",
                meta={"chat_id": self.chat.chat_id, "seconds": action.seconds},
            )
            return not self.finished.is_set()

    async def _send_initial_actions(self, *, retry: bool = False) -> None:
        for index, action in enumerate(self.spec.send_actions, start=1):
            if retry and index == 1:
                await asyncio.sleep(self.retry_wait)
            if self.finished.is_set():
                return
            try:
                if isinstance(action, WaitAction):
                    if not await self._wait_action(action):
                        return
                elif isinstance(action, SendTextAction):
                    self.log(
                        f"事件引擎发送入口文本: {action.text}",
                        stage="action",
                        event="event_engine_send_text",
                        meta={"chat_id": self.chat.chat_id, "text": action.text, "retry": retry},
                    )
                    message = await self._send_with_timeout(
                        self.send_message,
                        self.chat.chat_id,
                        action.text,
                        self.chat.delete_after,
                        meta={
                            "source": "initial",
                            "action": str(action),
                            "retry": retry,
                        },
                    )
                    self._mark_entry_message_sent(message)
                elif isinstance(action, SendDiceAction):
                    self.log(
                        f"事件引擎发送入口骰子: {action.dice}",
                        stage="action",
                        event="event_engine_send_dice",
                        meta={"chat_id": self.chat.chat_id, "emoji": action.dice, "retry": retry},
                    )
                    message = await self._send_with_timeout(
                        self.send_dice,
                        self.chat.chat_id,
                        action.dice,
                        self.chat.delete_after,
                        meta={
                            "source": "initial",
                            "action": str(action),
                            "retry": retry,
                        },
                    )
                    self._mark_entry_message_sent(message)
            except (TimeoutError, asyncio.TimeoutError, errors.RPCError) as e:
                self.log(
                    f"事件引擎入口动作发送失败: {e}",
                    level="WARNING",
                    stage="action",
                    event="event_engine_initial_send_retryable_error",
                    meta={
                        "chat_id": self.chat.chat_id,
                        "action": str(action),
                        "source": "initial",
                        "operation": "send",
                        "timeout_scope": getattr(e, "operation", "send"),
                        "retry": retry,
                        "error_type": _retryable_error_type(e),
                        "timeout": self.send_timeout,
                    },
                )
                raise BusinessRetryableError(
                    f"Event engine initial action failed. chat_id={self.chat.chat_id}, action={action}"
                ) from e

    def _mark_entry_message_sent(self, message) -> None:
        message_id = getattr(message, "id", None)
        if isinstance(message_id, int):
            if self.history_rescue_min_message_id is None:
                self.history_rescue_min_message_id = message_id
            else:
                self.history_rescue_min_message_id = max(self.history_rescue_min_message_id, message_id)

    async def _retry_initial_actions(self, reason: str, *, trigger_meta: dict | None = None) -> None:
        trigger_meta = trigger_meta or {}
        self.log(
            "事件引擎重试入口动作开始",
            stage="action",
            event="event_engine_retry_started",
            meta={
                "chat_id": self.chat.chat_id,
                "reason": reason,
                "retry_count": self.retry_count,
                "max_inline_retries": self.max_inline_retries,
                "retry_budget_remaining": self._retry_budget_remaining(),
                **trigger_meta,
                **self._retry_context_meta(retry_pending=True),
            },
        )
        try:
            async with self.message_lock:
                await self._send_initial_actions(retry=True)
                await self._drain_immediate_response_actions(ignore_retry_pending=True)
                self._finish_if_no_result_required()
            self.log(
                "事件引擎重试入口动作完成",
                level="success" if self.finished.is_set() else "INFO",
                stage="action",
                event="event_engine_retry_completed",
                meta={
                    "chat_id": self.chat.chat_id,
                    "reason": reason,
                    "retry_count": self.retry_count,
                    "max_inline_retries": self.max_inline_retries,
                    "retry_budget_remaining": self._retry_budget_remaining(),
                    "finished": self.finished.is_set(),
                    **trigger_meta,
                    **self._retry_context_meta(retry_pending=False),
                },
            )
        except BusinessRetryableError as e:
            self.log(
                f"事件引擎重试入口动作失败: {e}",
                level="ERROR",
                stage="action",
                event="event_engine_retry_initial_send_failed",
                meta={
                    "chat_id": self.chat.chat_id,
                    "reason": reason,
                    "retry_count": self.retry_count,
                    "max_inline_retries": self.max_inline_retries,
                    "retry_budget_remaining": self._retry_budget_remaining(),
                    **trigger_meta,
                    **self._retry_context_meta(retry_pending=False),
                },
            )
            self._finish(EventRunStatus.FAILED, str(e))
        except asyncio.CancelledError:
            self.log(
                "事件引擎重试入口动作被取消",
                level="WARNING",
                stage="action",
                event="event_engine_retry_cancelled",
                meta={
                    "chat_id": self.chat.chat_id,
                    "reason": reason,
                    "retry_count": self.retry_count,
                    "max_inline_retries": self.max_inline_retries,
                    "retry_budget_remaining": self._retry_budget_remaining(),
                    "finished": self.finished.is_set(),
                    **trigger_meta,
                    **self._retry_context_meta(retry_pending=False),
                },
            )
            raise
        except Exception as e:
            self.log(
                f"事件引擎重试入口动作异常: {e}",
                level="ERROR",
                stage="action",
                event="event_engine_retry_initial_send_error",
                meta={
                    "chat_id": self.chat.chat_id,
                    "reason": reason,
                    "retry_count": self.retry_count,
                    "max_inline_retries": self.max_inline_retries,
                    "retry_budget_remaining": self._retry_budget_remaining(),
                    "error_type": _retryable_error_type(e),
                    **trigger_meta,
                    **self._retry_context_meta(retry_pending=False),
                },
            )
            self._finish(EventRunStatus.FAILED, str(e))
