from __future__ import annotations

import asyncio
import random
import re
import string

from pyrogram import errors
from pyrogram.types import InlineKeyboardMarkup, Message, ReplyKeyboardMarkup

from tg_signer.config import (
    ChooseOptionByImageAction,
    ClickButtonByCalculationProblemAction,
    ClickButtonByPoetryFillAction,
    ClickKeyboardByTextAction,
    ReplyByCalculationProblemAction,
    ReplyByImageRecognitionAction,
    SendDiceAction,
    SendTextAction,
    WaitAction,
)
from tg_signer_contracts.events import (
    EVENT_ENGINE_CAPTCHA_RESULT_TEXT_PREEMPTED,
)

from .event_spec import (
    EventHardTimeoutError,
    EventRunStatus,
    _count_poetry_fill_blanks,
    _dedupe,
    _extract_button_texts,
    _retryable_error_type,
)
from .message_helpers import (
    extract_keyboard_options,
    get_message_text_content,
    message_version,
)
from .text_cleaners import clean_text_for_match, clean_text_for_send


class EventResponseMixin:
    def _current_response_action(self):
        if self.current_response_index >= len(self.spec.response_actions):
            return None
        return self.spec.response_actions[self.current_response_index]

    def _advance_response_action(
        self,
        *,
        action=None,
        message: Message | None = None,
        source: str,
        reason: str,
    ) -> bool:
        if self.current_response_index >= len(self.spec.response_actions):
            return False
        before_index = self.current_response_index
        action = action if action is not None else self.spec.response_actions[before_index]
        self.current_response_index += 1
        next_action = self._current_response_action()
        self.log(
            "事件引擎响应动作已推进",
            stage="action",
            event="event_engine_response_action_advanced",
            visible=False,
            meta={
                "chat_id": self.chat.chat_id,
                "message_id": getattr(message, "id", None) if message is not None else None,
                "action": str(action),
                "next_action": str(next_action) if next_action is not None else None,
                "from_index": before_index,
                "to_index": self.current_response_index,
                "response_action_count": len(self.spec.response_actions),
                "source": source,
                "reason": reason,
                "attempt_epoch": self.attempt_epoch,
                "retry_count": self.retry_count,
                "retry_budget_remaining": self._retry_budget_remaining(),
            },
        )
        return True

    def _log_response_action_not_advanced(
        self,
        *,
        action,
        message: Message,
        source: str,
        reason: str,
    ) -> None:
        next_action = self._current_response_action()
        self.log(
            "事件引擎响应动作已处理但未推进",
            stage="action",
            event="event_engine_response_action_not_advanced",
            visible=False,
            meta={
                "chat_id": self.chat.chat_id,
                "message_id": getattr(message, "id", None),
                "action": str(action),
                "next_action": str(next_action) if next_action is not None else None,
                "current_response_index": self.current_response_index,
                "response_action_count": len(self.spec.response_actions),
                "source": source,
                "reason": reason,
                "finished": self.finished.is_set(),
                "retry_pending": bool(self._retry_task and not self._retry_task.done()),
                "attempt_epoch": self.attempt_epoch,
                "retry_count": self.retry_count,
                "retry_budget_remaining": self._retry_budget_remaining(),
            },
        )

    def _finish_if_no_result_required(self) -> None:
        if self.spec.requires_result or self.finished.is_set():
            return
        if self.current_response_index < len(self.spec.response_actions):
            return
        self.log(
            "事件引擎动作已完成，无需等待结果断言",
            level="success",
            stage="result",
            event="event_engine_completed_without_result_assertion",
            meta={"chat_id": self.chat.chat_id},
        )
        self._finish(EventRunStatus.SUCCESS, "completed without result assertion")

    def _response_action_finished_skip(self, message: Message, *, source: str) -> bool:
        if not self.finished.is_set():
            return False
        action = self._current_response_action()
        self.log(
            "事件引擎已结束，跳过晚到响应动作副作用",
            stage="action",
            event="event_engine_response_action_skipped_after_finished",
            visible=False,
            meta={
                "chat_id": message.chat.id,
                "message_id": getattr(message, "id", None),
                "source": source,
                "status": self.result.status.value if self.result else "",
                "current_response_index": self.current_response_index,
                "current_action": str(action) if action is not None else "",
            },
        )
        return True

    async def _click_button(self, message: Message, target_text: str, *, trusted_timeout: bool = True) -> bool:
        reply_markup = message.reply_markup
        target = clean_text_for_match(target_text)
        if not target:
            return False
        if isinstance(reply_markup, InlineKeyboardMarkup):
            for row in reply_markup.inline_keyboard:
                for button in row:
                    button_text = getattr(button, "text", "") or ""
                    if target not in clean_text_for_match(button_text):
                        continue
                    callback_data = getattr(button, "callback_data", None)
                    if callback_data is None:
                        self.log(
                            f"事件引擎跳过无回调数据按钮: [{button_text}]",
                            level="WARNING",
                            stage="action",
                            event="event_engine_button_without_callback_data",
                            meta={
                                "chat_id": message.chat.id,
                                "message_id": message.id,
                                "button_text": button_text,
                            },
                        )
                        continue
                    version = (
                        message_version(message),
                        target,
                        button_text,
                        callback_data,
                    )
                    if version in self.clicked_versions:
                        self._record_button_click_duplicate(
                            message,
                            button_text=button_text,
                            source="startup_history" if self._handling_startup_history else "realtime",
                        )
                        return False
                    self.clicked_versions.add(version)
                    self.log(
                        f"事件引擎点击按钮: [{button_text}]",
                        stage="action",
                        event="event_engine_button_clicked",
                        meta={"chat_id": message.chat.id, "message_id": message.id, "button_text": button_text},
                    )
                    try:
                        callback_result = await self._request_button_callback(
                            message=message,
                            callback_data=callback_data,
                            trusted_timeout=trusted_timeout,
                            button_text=button_text,
                            source="startup_history" if self._handling_startup_history else "realtime",
                        )
                    except asyncio.CancelledError:
                        self.clicked_versions.discard(version)
                        raise
                    except (TimeoutError, asyncio.TimeoutError, errors.RPCError):
                        self.clicked_versions.discard(version)
                        raise
                    self._record_callback_result(
                        callback_result,
                        message=message,
                        button_text=button_text,
                        source="startup_history" if self._handling_startup_history else "realtime",
                    )
                    if not callback_result.confirmed:
                        self._log_button_callback_unconfirmed(
                            message=message,
                            button_text=button_text,
                            source="startup_history" if self._handling_startup_history else "realtime",
                            callback_result=callback_result,
                        )
                        self.clicked_versions.discard(version)
                        self._record_button_callback_released_for_retry(
                            message=message,
                            button_text=button_text,
                            source="startup_history" if self._handling_startup_history else "realtime",
                            callback_result=callback_result,
                        )
                    return callback_result.confirmed
        elif isinstance(reply_markup, ReplyKeyboardMarkup):
            for row in reply_markup.keyboard:
                for button in row:
                    button_text = getattr(button, "text", "") or ""
                    if target not in clean_text_for_match(button_text):
                        continue
                    version = (message_version(message), target, button_text)
                    if version in self.clicked_versions:
                        self._record_button_click_duplicate(
                            message,
                            button_text=button_text,
                            source="reply_keyboard",
                        )
                        return False
                    self.clicked_versions.add(version)
                    self.log(
                        f"事件引擎发送回复键盘文本: [{button_text}]",
                        stage="action",
                        event="event_engine_reply_keyboard_sent",
                        meta={"chat_id": message.chat.id, "message_id": message.id, "button_text": button_text},
                    )
                    try:
                        await self._send_response_message(
                            message,
                            button_text,
                            source="reply_keyboard",
                        )
                    except asyncio.CancelledError:
                        self.clicked_versions.discard(version)
                        raise
                    except (TimeoutError, asyncio.TimeoutError, errors.RPCError):
                        self.clicked_versions.discard(version)
                        raise
                    return True
        return False

    async def _choose_option_by_image(self, message: Message) -> bool:
        reply_markup = message.reply_markup
        if not (message.photo and isinstance(reply_markup, InlineKeyboardMarkup)):
            return False
        buttons = []
        for row in reply_markup.inline_keyboard:
            for button in row:
                button_text = getattr(button, "text", "") or ""
                if not button_text:
                    continue
                if getattr(button, "callback_data", None) is None:
                    self.log(
                        f"事件引擎跳过无回调数据图片选项按钮: [{button_text}]",
                        level="WARNING",
                        stage="action",
                        event="event_engine_button_without_callback_data",
                        meta={
                            "chat_id": message.chat.id,
                            "message_id": message.id,
                            "button_text": button_text,
                            "source": "image_option",
                        },
                    )
                    continue
                buttons.append(button)
        if not buttons:
            return False
        image_buffer = await self._download_message_media(message, source="image_option")
        image_buffer.seek(0)
        image_bytes = image_buffer.read()
        options = [button.text for button in buttons]
        tools = await self._get_ai_tools_with_timeout(message, source="image_option")
        result_index = await self._call_ai_tool(
            message,
            "image_option",
            tools.choose_option_by_image(
                image_bytes,
                "选择正确的选项",
                list(enumerate(options, start=1)),
            ),
        )
        if self._response_action_finished_skip(message, source="image_option"):
            return True
        if (
            isinstance(result_index, bool)
            or not isinstance(result_index, int)
            or not 1 <= result_index <= len(buttons)
        ):
            self.log(
                f"事件引擎 AI 返回非法选项序号: {result_index}",
                level="WARNING",
                stage="action",
                event="event_engine_invalid_option_index",
                meta={
                    "chat_id": message.chat.id,
                    "message_id": message.id,
                    "result_index": result_index,
                    "option_count": len(buttons),
                },
            )
            return False
        button = buttons[result_index - 1]
        version = (
            message_version(message),
            "image_option",
            button.text,
            button.callback_data,
        )
        if version in self.clicked_versions:
            self._record_button_click_duplicate(
                message,
                button_text=button.text,
                source="image_option",
            )
            return False
        self.clicked_versions.add(version)
        self.log(
            f"事件引擎选择图片选项: {button.text}",
            stage="action",
            event="event_engine_image_option_selected",
            meta={"chat_id": message.chat.id, "message_id": message.id, "result": button.text},
        )
        try:
            callback_result = await self._request_button_callback(
                message=message,
                callback_data=button.callback_data,
                trusted_timeout=False,
                button_text=button.text,
                source="image_option",
            )
        except asyncio.CancelledError:
            self.clicked_versions.discard(version)
            raise
        except (TimeoutError, asyncio.TimeoutError, errors.RPCError):
            self.clicked_versions.discard(version)
            raise
        self._record_callback_result(
            callback_result,
            message=message,
            button_text=button.text,
            source="image_option",
        )
        if not callback_result.confirmed:
            self._log_button_callback_unconfirmed(
                message=message,
                button_text=button.text,
                source="image_option",
                callback_result=callback_result,
            )
            self.clicked_versions.discard(version)
            self._record_button_callback_released_for_retry(
                message=message,
                button_text=button.text,
                source="image_option",
                callback_result=callback_result,
            )
        return callback_result.confirmed

    async def _reply_image_captcha(self, message: Message) -> bool:
        if not message.photo:
            return False
        if self.spec.image_caption_patterns:
            caption = message.caption or ""
            if not any(re.search(pattern, caption) for pattern in self.spec.image_caption_patterns):
                return False
        version = message_version(message)
        if version in self.sent_captcha_versions:
            return False
        self.sent_captcha_versions.add(version)
        try:
            image_buffer = await self._download_message_media(message, source="captcha")
        except asyncio.CancelledError:
            self.sent_captcha_versions.discard(version)
            raise
        except (TimeoutError, asyncio.TimeoutError, errors.RPCError):
            self.sent_captcha_versions.discard(version)
            raise
        image_buffer.seek(0)
        image_bytes = image_buffer.read()
        tools = await self._get_ai_tools_with_timeout(message, source="captcha")
        try:
            raw_text = await self._call_ai_tool(
                message,
                "captcha",
                tools.extract_text_by_image(image_bytes),
            )
        except asyncio.CancelledError:
            self.sent_captcha_versions.discard(version)
            raise
        except (TimeoutError, asyncio.TimeoutError, errors.RPCError):
            self.sent_captcha_versions.discard(version)
            raise
        if self._classify_text(
            str(raw_text or ""),
            source="captcha_ocr",
            message_id=getattr(message, "id", None),
        ):
            self.captcha_result_text_preemptions += 1
            self.log(
                "事件引擎 OCR 结果命中签到状态，跳过验证码回复",
                level="success",
                stage="result",
                event=EVENT_ENGINE_CAPTCHA_RESULT_TEXT_PREEMPTED,
                meta={
                    "chat_id": message.chat.id,
                    "message_id": message.id,
                    "source": "captcha",
                },
            )
            return True
        text = clean_text_for_send(raw_text)
        text = text.translate(str.maketrans("", "", string.punctuation)).replace(" ", "")
        if self.spec.captcha_case == "upper":
            text = text.upper()
        elif self.spec.captcha_case == "lower":
            text = text.lower()
        if self.spec.captcha_charsets:
            allowed = set("".join(self.spec.captcha_charsets))
            text = "".join(char for char in text if char in allowed)
        if not text:
            self.log(
                "事件引擎 OCR 返回空验证码，准备重试入口动作",
                level="WARNING",
                stage="action",
                event="event_engine_empty_captcha_retry",
                meta={"chat_id": message.chat.id, "message_id": message.id},
            )
            self._schedule_retry(
                "empty captcha",
                source="captcha",
                message_id=getattr(message, "id", None),
                trigger="empty_captcha",
            )
            return True
        if self.spec.captcha_lengths and len(text) not in self.spec.captcha_lengths:
            self.log(
                f"事件引擎 OCR 验证码长度不匹配: {text}",
                level="WARNING",
                stage="action",
                event="event_engine_captcha_length_mismatch",
                meta={
                    "chat_id": message.chat.id,
                    "message_id": message.id,
                    "length": len(text),
                    "expected_lengths": self.spec.captcha_lengths,
                },
            )
            self._schedule_retry(
                "captcha length mismatch",
                source="captcha",
                message_id=getattr(message, "id", None),
                trigger="captcha_length_mismatch",
            )
            return True
        self.log(
            f"事件引擎识别验证码: {text}",
            stage="action",
            event="event_engine_captcha_recognized",
            meta={"chat_id": message.chat.id, "message_id": message.id},
        )
        try:
            await asyncio.sleep(random.uniform(1.5, 3.5))
        except asyncio.CancelledError:
            self.sent_captcha_versions.discard(version)
            raise
        if self.finished.is_set():
            self.sent_captcha_versions.discard(version)
            self.log(
                "事件引擎已结束，跳过晚到验证码回复",
                stage="action",
                event="event_engine_captcha_send_skipped_after_finished",
                meta={
                    "chat_id": message.chat.id,
                    "message_id": message.id,
                    "status": self.result.status.value if self.result else "",
                },
            )
            return True
        try:
            if self.spec.reply_captcha_to_message:
                sent = await self._send_response_message(
                    message,
                    text,
                    source="captcha",
                    reply_to_message_id=message.id,
                )
                reply_to_message = True
            else:
                sent = await self._send_response_message(message, text, source="captcha")
                reply_to_message = False
        except asyncio.CancelledError:
            self.sent_captcha_versions.discard(version)
            raise
        except (TimeoutError, asyncio.TimeoutError, errors.RPCError):
            self.sent_captcha_versions.discard(version)
            raise
        self.log(
            "事件引擎已发送验证码",
            stage="action",
            event="event_engine_captcha_sent",
            meta={
                "chat_id": message.chat.id,
                "message_id": getattr(sent, "id", None),
                "source_message_id": message.id,
                "reply_to_message": reply_to_message,
            },
        )
        return True

    async def _reply_calculation(self, message: Message) -> bool:
        text = get_message_text_content(message)
        if not text:
            return False
        tools = await self._get_ai_tools_with_timeout(message, source="calculation_reply")
        answer = (
            await self._call_ai_tool(
                message,
                "calculation_reply",
                tools.calculate_problem(text),
            )
            or ""
        ).strip()
        if self._response_action_finished_skip(message, source="calculation"):
            return True
        if not answer:
            return False
        self.log(
            f"事件引擎计算回答: {answer}",
            stage="action",
            event="event_engine_calculation_answered",
            meta={"chat_id": message.chat.id, "message_id": message.id},
        )
        await self._send_response_message(message, answer, source="calculation")
        return True

    async def _click_calculation_answer(self, message: Message) -> bool:
        text = get_message_text_content(message)
        if not text or not isinstance(message.reply_markup, InlineKeyboardMarkup):
            return False
        tools = await self._get_ai_tools_with_timeout(message, source="calculation_click")
        answer = (
            await self._call_ai_tool(
                message,
                "calculation_click",
                tools.calculate_problem(text),
            )
            or ""
        ).strip()
        if self._response_action_finished_skip(message, source="calculation_click"):
            return True
        if not answer:
            return False
        self.log(
            f"事件引擎计算并尝试点击答案: {answer}",
            stage="action",
            event="event_engine_calculation_click_answered",
            meta={"chat_id": message.chat.id, "message_id": message.id},
        )
        return await self._click_button(message, answer, trusted_timeout=False)

    async def _click_poetry_answer(self, message: Message) -> bool:
        text = get_message_text_content(message)
        options = extract_keyboard_options(message)
        if not text or not options:
            return False
        pending_blanks = _count_poetry_fill_blanks(text)
        tools = await self._get_ai_tools_with_timeout(message, source="poetry_click")
        answer = clean_text_for_send(
            await self._call_ai_tool(
                message,
                "poetry_click",
                tools.solve_poetry_fill(text, options),
            )
            or ""
        )
        if self._response_action_finished_skip(message, source="poetry_click"):
            return True
        if not answer:
            return False
        candidates = [answer]
        if len(answer) > 1:
            candidates.extend([char for char in answer if char.strip()])
        self.log(
            f"事件引擎填诗并尝试点击答案: {answer}",
            stage="action",
            event="event_engine_poetry_click_answered",
            meta={"chat_id": message.chat.id, "message_id": message.id},
        )
        for candidate in _dedupe(candidates):
            if await self._click_button(message, candidate, trusted_timeout=False):
                if pending_blanks > max(len(candidate), 1):
                    self._last_response_action_should_advance = False
                return True
        return False

    async def _send_response_message(
        self,
        message: Message,
        text: str,
        *,
        source: str,
        **kwargs,
    ):
        try:
            sent = await self._send_with_timeout(
                self.send_message,
                message.chat.id,
                text,
                timeout=self.send_timeout,
                meta={
                    "message_id": getattr(message, "id", None),
                    "source_message_id": getattr(message, "id", None),
                    "source": source,
                },
                **kwargs,
            )
            self._mark_entry_message_sent(sent)
            self.response_message_count += 1
            self.log(
                "事件引擎响应消息已发送",
                stage="action",
                event="event_engine_response_message_sent",
                visible=False,
                meta={
                    "chat_id": message.chat.id,
                    "message_id": getattr(sent, "id", None),
                    "source_message_id": getattr(message, "id", None),
                    "source": source,
                    "response_messages_sent": self.response_message_count,
                },
            )
            return sent
        except (TimeoutError, asyncio.TimeoutError, errors.RPCError, Exception) as e:
            self.log(
                f"事件引擎响应发送动作失败: {e}",
                level="WARNING",
                stage="action",
                event="event_engine_response_send_retryable_error",
                meta={
                    "chat_id": message.chat.id,
                    "message_id": getattr(message, "id", None),
                    "source_message_id": getattr(message, "id", None),
                    "source": source,
                    "timeout_scope": getattr(e, "operation", "send"),
                    "error_type": _retryable_error_type(e),
                    "timeout": self.send_timeout,
                },
            )
            raise

    async def _drain_immediate_response_actions(self, *, ignore_retry_pending: bool = False) -> None:
        while not self.finished.is_set():
            if not ignore_retry_pending and self._retry_task and not self._retry_task.done():
                return
            action = self._current_response_action()
            if not isinstance(action, (SendTextAction, SendDiceAction, WaitAction)):
                return
            if self.finished.is_set():
                return
            try:
                if isinstance(action, WaitAction):
                    if not await self._wait_action(action):
                        return
                    message = None
                elif isinstance(action, SendTextAction):
                    self.log(
                        f"事件引擎发送后续文本: {action.text}",
                        stage="action",
                        event="event_engine_send_followup_text",
                        meta={"chat_id": self.chat.chat_id, "text": action.text},
                    )
                    message = await self._send_with_timeout(
                        self.send_message,
                        self.chat.chat_id,
                        action.text,
                        self.chat.delete_after,
                        meta={
                            "source": "followup",
                            "action": str(action),
                        },
                    )
                    self._mark_entry_message_sent(message)
                elif isinstance(action, SendDiceAction):
                    self.log(
                        f"事件引擎发送后续骰子: {action.dice}",
                        stage="action",
                        event="event_engine_send_followup_dice",
                        meta={"chat_id": self.chat.chat_id, "emoji": action.dice},
                    )
                    message = await self._send_with_timeout(
                        self.send_dice,
                        self.chat.chat_id,
                        action.dice,
                        self.chat.delete_after,
                        meta={
                            "source": "followup",
                            "action": str(action),
                        },
                    )
                    self._mark_entry_message_sent(message)
            except (TimeoutError, asyncio.TimeoutError, errors.RPCError) as e:
                self.log(
                    f"事件引擎后续发送动作失败: {e}",
                    level="WARNING",
                    stage="action",
                    event="event_engine_followup_send_retryable_error",
                    meta={
                        "chat_id": self.chat.chat_id,
                        "action": str(action),
                        "timeout_scope": getattr(e, "operation", "send"),
                        "error_type": _retryable_error_type(e),
                        "timeout": self.send_timeout,
                    },
                )
                self._schedule_retry(
                    f"followup send failed: {e}",
                    source="followup",
                    message_id=None,
                    trigger="followup_send_failed",
                )
                return
            self._advance_response_action(
                action=action,
                message=message,
                source="followup",
                reason="immediate_send_completed",
            )
            self._finish_if_no_result_required()

    async def _handle_current_response_action(self, message: Message) -> bool:
        action = self._current_response_action()
        if action is None:
            return False
        if self._handling_startup_history and not self._can_handle_action_from_startup_history(action):
            if self._startup_history_skip_relevant(action, message):
                self.log(
                    "事件引擎跳过启动历史中的旧交互动作",
                    stage="action",
                    event="event_engine_startup_history_action_skipped",
                    meta={
                        "chat_id": self.chat.chat_id,
                        "message_id": getattr(message, "id", None),
                        "action": str(action),
                        "source": "startup_history",
                    },
                )
            return False
        try:
            self._last_response_action_should_advance = True
            handled = await asyncio.wait_for(
                self._execute_response_action(action, message),
                timeout=self.action_timeout,
            )
        except EventHardTimeoutError as e:
            if e.operation in {"send", "media", "ai", "ai_tools", "callback", "history"}:
                raise
            self.log(
                f"事件引擎响应动作超时: {action}",
                level="WARNING",
                stage="action",
                event="event_engine_response_action_timeout",
                meta={
                    "chat_id": self.chat.chat_id,
                    "message_id": getattr(message, "id", None),
                    "action": str(action),
                    "timeout": self.action_timeout,
                },
            )
            raise e
        except asyncio.TimeoutError as e:
            self.log(
                f"事件引擎响应动作超时: {action}",
                level="WARNING",
                stage="action",
                event="event_engine_response_action_timeout",
                meta={
                    "chat_id": self.chat.chat_id,
                    "message_id": getattr(message, "id", None),
                    "action": str(action),
                    "timeout": self.action_timeout,
                },
            )
            raise e
        if handled:
            source = "startup_history" if self._handling_startup_history else "realtime"
            retry_pending = bool(self._retry_task and not self._retry_task.done())
            should_advance = self._last_response_action_should_advance
            if not self.finished.is_set() and not retry_pending and should_advance:
                self._advance_response_action(
                    action=action,
                    message=message,
                    source=source,
                    reason="message_action_handled",
                )
                await self._drain_immediate_response_actions()
                self._finish_if_no_result_required()
            else:
                self._log_response_action_not_advanced(
                    action=action,
                    message=message,
                    source=source,
                    reason=(
                        "finished"
                        if self.finished.is_set()
                        else "retry_pending"
                        if retry_pending
                        else "poetry_fill_pending"
                    ),
                )
        return handled

    async def _execute_response_action(self, action, message: Message) -> bool:
        if isinstance(action, ClickKeyboardByTextAction):
            return await self._click_button(message, action.text, trusted_timeout=not self._handling_startup_history)
        if isinstance(action, ChooseOptionByImageAction):
            return await self._choose_option_by_image(message)
        if isinstance(action, ReplyByCalculationProblemAction):
            return await self._reply_calculation(message)
        if isinstance(action, ReplyByImageRecognitionAction):
            return await self._reply_image_captcha(message)
        if isinstance(action, ClickButtonByCalculationProblemAction):
            return await self._click_calculation_answer(message)
        if isinstance(action, ClickButtonByPoetryFillAction):
            return await self._click_poetry_answer(message)
        return False

    async def _handle_unexpected_interaction(self, message: Message) -> bool:
        if not self.ai_fallback_enabled or not self.spec.requires_result:
            return False
        if self._current_response_action() is not None:
            return False
        if self._retry_task and not self._retry_task.done():
            return False
        text = get_message_text_content(message)
        buttons = _extract_button_texts(message)
        if not text and not buttons:
            return False
        tools = await self._get_ai_tools_with_timeout(message, source="ai_fallback")
        infer = getattr(tools, "infer_sign_interaction", None)
        if infer is None:
            return False
        self.log(
            "事件引擎尝试 AI 处理未配置的后续交互",
            stage="action",
            event="event_engine_ai_fallback_started",
            meta={"chat_id": message.chat.id, "message_id": message.id, "buttons": buttons},
        )
        decision = await self._call_ai_tool(
            message,
            "ai_fallback",
            infer(text, buttons),
        )
        action = str((decision or {}).get("action") or "noop").lower()
        value = str((decision or {}).get("value") or "").strip()
        if action == "click" and value:
            self.log(
                f"事件引擎 AI 决定点击按钮: {value}",
                stage="action",
                event="event_engine_ai_fallback_click",
                meta={"chat_id": message.chat.id, "message_id": message.id, "button_text": value},
            )
            return await self._click_button(message, value, trusted_timeout=True)
        if action == "send" and value:
            self.log(
                f"事件引擎 AI 决定发送文本: {value}",
                stage="action",
                event="event_engine_ai_fallback_send",
                meta={"chat_id": message.chat.id, "message_id": message.id},
            )
            await self._send_response_message(
                message,
                value,
                source="ai_fallback",
            )
            return True
        if action == "status":
            self.log(
                "事件引擎 AI 判断该消息为状态消息，继续等待明确结果",
                stage="result",
                event="event_engine_ai_fallback_status",
                meta={"chat_id": message.chat.id, "message_id": message.id},
            )
            return True
        self.log(
            "事件引擎 AI 判断无需处理该消息",
            stage="action",
            event="event_engine_ai_fallback_noop",
            meta={"chat_id": message.chat.id, "message_id": message.id},
        )
        return False
