from __future__ import annotations

import asyncio
import os
import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Iterable

from pyrogram.types import Message

from tg_signer.config import (
    AssertSuccessByTextAction,
    ChooseOptionByImageAction,
    ClickButtonByCalculationProblemAction,
    ClickButtonByPoetryFillAction,
    ClickKeyboardByTextAction,
    ReplyByCalculationProblemAction,
    ReplyByImageRecognitionAction,
    SendDiceAction,
    SendTextAction,
    SignChatV3,
    WaitAction,
)

from .message_helpers import (
    extract_keyboard_options,
)


class EventRunStatus(str, Enum):
    SUCCESS = "success"
    CHECKED = "checked"
    FAILED = "failed"


@dataclass
class EventRunResult:
    status: EventRunStatus
    message: str = ""


class EventHardTimeoutError(asyncio.TimeoutError):
    def __init__(self, operation: str, timeout: float):
        super().__init__(f"{operation} timed out after {timeout}s")
        self.operation = operation
        self.timeout = timeout


def _retryable_error_type(exc: BaseException) -> str:
    if isinstance(exc, EventHardTimeoutError):
        return "TimeoutError"
    return type(exc).__name__


@dataclass
class EventRunSpec:
    send_actions: list[SendTextAction | SendDiceAction | WaitAction] = field(default_factory=list)
    response_actions: list[
        SendTextAction
        | SendDiceAction
        | WaitAction
        | ClickKeyboardByTextAction
        | ChooseOptionByImageAction
        | ReplyByCalculationProblemAction
        | ReplyByImageRecognitionAction
        | ClickButtonByCalculationProblemAction
        | ClickButtonByPoetryFillAction
    ] = field(default_factory=list)
    click_texts: list[str] = field(default_factory=list)
    choose_option_by_image: bool = False
    reply_by_calculation: bool = False
    reply_by_image: bool = False
    image_caption_patterns: list[str] = field(default_factory=list)
    captcha_lengths: list[int] = field(default_factory=list)
    captcha_charsets: list[str] = field(default_factory=list)
    captcha_case: str = "preserve"
    reply_captcha_to_message: bool = False
    click_by_calculation: bool = False
    click_by_poetry: bool = False
    success_keywords: list[str] = field(default_factory=list)
    requires_result: bool = False


def _read_float_env(name: str, default: float, minimum: float = 1.0) -> float:
    try:
        return max(float(os.environ.get(name, default)), minimum)
    except (TypeError, ValueError):
        return default


def _optional_float(value, *, minimum: float = 0.0) -> float | None:
    try:
        if value is None:
            return None
        if isinstance(value, bool):
            return None
        return max(float(value), minimum)
    except (TypeError, ValueError):
        return None


def _optional_int(value, *, minimum: int = 0) -> int | None:
    try:
        if value is None:
            return None
        if isinstance(value, bool):
            return None
        return max(int(value), minimum)
    except (TypeError, ValueError):
        return None


def _optional_bool(value) -> bool | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "on"}:
            return True
        if normalized in {"0", "false", "no", "off"}:
            return False
    return None


def _dedupe(items: Iterable[str]) -> list[str]:
    seen = set()
    values = []
    for item in items:
        value = str(item or "").strip()
        if not value or value in seen:
            continue
        seen.add(value)
        values.append(value)
    return values


def _extract_button_texts(message: Message) -> list[str]:
    options = extract_keyboard_options(message)
    if options:
        return options
    reply_markup = getattr(message, "reply_markup", None)
    rows = getattr(reply_markup, "inline_keyboard", None) or getattr(reply_markup, "keyboard", None) or []
    texts = []
    for row in rows:
        for button in row:
            text = getattr(button, "text", "") or ""
            if text:
                texts.append(text)
    return texts


def _count_poetry_fill_blanks(text: str) -> int:
    return len(re.findall(r"[░□＿_]", text or ""))


def build_event_spec(chat: SignChatV3) -> EventRunSpec:
    spec = EventRunSpec()
    collecting_initial_sends = True
    for action in chat.actions:
        if isinstance(action, (SendTextAction, SendDiceAction, WaitAction)):
            if collecting_initial_sends:
                spec.send_actions.append(action)
            else:
                spec.response_actions.append(action)
            continue
        collecting_initial_sends = False
        if isinstance(action, ClickKeyboardByTextAction):
            spec.response_actions.append(action)
            spec.click_texts.append(action.text)
        elif isinstance(action, ChooseOptionByImageAction):
            spec.response_actions.append(action)
            spec.choose_option_by_image = True
        elif isinstance(action, ReplyByCalculationProblemAction):
            spec.response_actions.append(action)
            spec.reply_by_calculation = True
        elif isinstance(action, ReplyByImageRecognitionAction):
            spec.response_actions.append(action)
            spec.reply_by_image = True
            if action.caption_pattern:
                spec.image_caption_patterns.append(action.caption_pattern)
            spec.captcha_lengths.extend(action.captcha_lengths or [])
            if action.captcha_charset:
                spec.captcha_charsets.append(action.captcha_charset)
            if action.captcha_case != "preserve":
                spec.captcha_case = action.captcha_case
            if action.reply_to_message:
                spec.reply_captcha_to_message = True
        elif isinstance(action, ClickButtonByCalculationProblemAction):
            spec.response_actions.append(action)
            spec.click_by_calculation = True
        elif isinstance(action, ClickButtonByPoetryFillAction):
            spec.response_actions.append(action)
            spec.click_by_poetry = True
        elif isinstance(action, AssertSuccessByTextAction):
            spec.requires_result = True
            spec.success_keywords.extend(action.keywords)
    spec.click_texts = _dedupe(spec.click_texts)
    spec.success_keywords = _dedupe(spec.success_keywords)
    spec.image_caption_patterns = _dedupe(spec.image_caption_patterns)
    spec.captcha_lengths = sorted(set(spec.captcha_lengths))
    spec.captcha_charsets = _dedupe(spec.captcha_charsets)
    return spec
