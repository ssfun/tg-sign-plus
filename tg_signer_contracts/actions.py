"""Action identifiers, limits and validation for panel requests."""

from enum import Enum
from typing import Any, Dict, Sequence


class SupportAction(int, Enum):
    SEND_TEXT = 1  # 发送普通文本
    SEND_DICE = 2  # 发送Dice类型的emoji
    CLICK_KEYBOARD_BY_TEXT = 3  # 根据文本点击键盘
    CHOOSE_OPTION_BY_IMAGE = 4  # 根据图片选择选项
    REPLY_BY_CALCULATION_PROBLEM = 5  # 回复计算题
    REPLY_BY_IMAGE_RECOGNITION = 6  # AI image recognition then send text
    CLICK_BUTTON_BY_CALCULATION_PROBLEM = 7  # AI calculation then click button
    CLICK_BUTTON_BY_POETRY_FILL = 8  # AI poetry fill then click button
    ASSERT_SUCCESS_BY_TEXT = 9  # Match the last message text to assert success
    WAIT = 10  # 等待指定秒数

    @property
    def desc(self):
        return {
            SupportAction.WAIT: "等待",
            SupportAction.SEND_TEXT: "发送普通文本",
            SupportAction.SEND_DICE: "发送Dice类型的emoji",
            SupportAction.CLICK_KEYBOARD_BY_TEXT: "根据文本点击键盘",
            SupportAction.CHOOSE_OPTION_BY_IMAGE: "根据图片选择选项",
            SupportAction.REPLY_BY_CALCULATION_PROBLEM: "回复计算题",
            SupportAction.REPLY_BY_IMAGE_RECOGNITION: "AI image recognition then send text",
            SupportAction.CLICK_BUTTON_BY_CALCULATION_PROBLEM: "AI calculation then click button",
            SupportAction.CLICK_BUTTON_BY_POETRY_FILL: "AI fill poetry then click button",
            SupportAction.ASSERT_SUCCESS_BY_TEXT: "根据消息文本判断任务结果",
        }[self]


WAIT_MIN = 1
WAIT_MAX = 300


def validate_wait_seconds(value: object) -> int:
    if type(value) is not int or not WAIT_MIN <= value <= WAIT_MAX:
        raise ValueError(f"等待秒数必须为 {WAIT_MIN}–{WAIT_MAX} 的整数")
    return value


SUPPORT_ACTION_IDS = tuple(action.value for action in SupportAction)
SUPPORT_ACTION_REQUIRED_FIELDS = {
    1: ("text",),
    2: ("dice",),
    3: ("text",),
    9: ("keywords",),
}
SUPPORT_ACTION_OPTIONAL_KEYWORD_FIELDS = ()
SUPPORT_ACTION_DEPRECATED_ASSERT_KEYWORD_FIELDS = (
    "checked_keywords",
    "retry_keywords",
    "fail_keywords",
    "account_fail_keywords",
    "ignore_keywords",
)
SUPPORT_ACTION_CAPTCHA_CASE_VALUES = ("preserve", "upper", "lower")
SUPPORT_ACTION_REPLY_IMAGE_FIELDS = (
    "caption_pattern",
    "captcha_lengths",
    "captcha_charset",
    "captcha_case",
    "reply_to_message",
)
SUPPORT_ACTION_REPLY_IMAGE_ID = SupportAction.REPLY_BY_IMAGE_RECOGNITION.value
SUPPORT_ACTION_ASSERT_SUCCESS_ID = SupportAction.ASSERT_SUCCESS_BY_TEXT.value


def normalize_action_text_list(values: Any, *, field_name: str) -> list[str]:
    if isinstance(values, str):
        values = [item.strip() for item in values.split("#")]
    if not isinstance(values, list):
        raise ValueError(f"成功判定动作的 {field_name} 必须为数组")
    normalized: list[str] = []
    seen = set()
    for item in values:
        if not isinstance(item, str):
            raise ValueError(f"成功判定动作的 {field_name} 必须为字符串数组")
        text = item.strip()
        if not text or text in seen:
            continue
        seen.add(text)
        normalized.append(text)
    return normalized


def _normalize_required_action_text(action: Dict[str, Any], field_name: str) -> None:
    value = action.get(field_name)
    if not isinstance(value, str):
        action_id = action.get("action")
        raise ValueError(f"动作 {action_id} 的 {field_name} 必须为字符串")
    action[field_name] = value.strip()


def _normalize_captcha_lengths(value: Any) -> list[int] | None:
    if value in (None, ""):
        return None
    if not isinstance(value, list):
        raise ValueError("识图回复动作的 captcha_lengths 必须为数组")
    lengths: list[int] = []
    for item in value:
        if isinstance(item, bool):
            raise ValueError("识图回复动作的 captcha_lengths 必须为正整数")
        try:
            length = int(item)
        except (TypeError, ValueError):
            raise ValueError("识图回复动作的 captcha_lengths 必须为正整数")
        if length <= 0:
            raise ValueError("识图回复动作的 captcha_lengths 必须为正整数")
        lengths.append(length)
    return sorted(set(lengths))


def _normalize_reply_image_action_config(action: Dict[str, Any]) -> None:
    caption_pattern = action.get("caption_pattern")
    if caption_pattern is not None:
        if not isinstance(caption_pattern, str):
            raise ValueError("识图回复动作的 caption_pattern 必须为字符串")
        normalized_caption = caption_pattern.strip()
        if normalized_caption:
            action["caption_pattern"] = normalized_caption
        else:
            action.pop("caption_pattern", None)

    normalized_lengths = _normalize_captcha_lengths(action.get("captcha_lengths"))
    if not normalized_lengths:
        action.pop("captcha_lengths", None)
    else:
        action["captcha_lengths"] = normalized_lengths

    captcha_charset = action.get("captcha_charset")
    if captcha_charset is not None:
        if not isinstance(captcha_charset, str):
            raise ValueError("识图回复动作的 captcha_charset 必须为字符串")
        normalized_charset = "".join(dict.fromkeys(captcha_charset.strip()))
        if normalized_charset:
            action["captcha_charset"] = normalized_charset
        else:
            action.pop("captcha_charset", None)

    captcha_case = action.get("captcha_case")
    if captcha_case in (None, ""):
        action.pop("captcha_case", None)
    else:
        normalized_case = str(captcha_case).strip().lower()
        if normalized_case not in SUPPORT_ACTION_CAPTCHA_CASE_VALUES:
            raise ValueError(
                "识图回复动作的 captcha_case 必须为 preserve、upper 或 lower"
            )
        action["captcha_case"] = normalized_case

    if "reply_to_message" in action and not isinstance(
        action["reply_to_message"], bool
    ):
        raise ValueError("识图回复动作的 reply_to_message 必须为布尔值")


def normalize_sign_action(action: Dict[str, Any]) -> Dict[str, Any]:
    normalized = dict(action)
    raw_id = normalized.get("action")
    if isinstance(raw_id, bool) or (
        isinstance(raw_id, float) and not raw_id.is_integer()
    ):
        raise ValueError("动作类型必须为整数")
    try:
        action_id = int(normalized.get("action", 0) or 0)
    except (TypeError, ValueError):
        raise ValueError("动作类型必须为数字")
    if action_id not in SUPPORT_ACTION_IDS:
        raise ValueError(f"不支持的动作类型: {action_id}")
    normalized["action"] = action_id

    for field_name in SUPPORT_ACTION_REQUIRED_FIELDS.get(action_id, ()):
        value = normalized.get(field_name)
        if isinstance(value, str):
            if not value.strip():
                raise ValueError(f"动作 {action_id} 的 {field_name} 不能为空")
        elif value in (None, []):
            raise ValueError(f"动作 {action_id} 缺少必填字段 {field_name}")
        if field_name != "keywords":
            _normalize_required_action_text(normalized, field_name)

    if action_id == SupportAction.WAIT:
        validate_wait_seconds(normalized.get("seconds"))

    if action_id == SUPPORT_ACTION_REPLY_IMAGE_ID:
        _normalize_reply_image_action_config(normalized)

    if action_id == SUPPORT_ACTION_ASSERT_SUCCESS_ID:
        for field_name in SUPPORT_ACTION_DEPRECATED_ASSERT_KEYWORD_FIELDS:
            normalized.pop(field_name, None)
        keywords = normalized.get("keywords")
        if not isinstance(keywords, list):
            raise ValueError("成功判定动作的 keywords 必须为数组")
        normalized_keywords = normalize_action_text_list(
            keywords,
            field_name="keywords",
        )
        if not normalized_keywords:
            raise ValueError("成功判定动作至少需要一个关键字")
        normalized["keywords"] = normalized_keywords
        for field_name in SUPPORT_ACTION_OPTIONAL_KEYWORD_FIELDS:
            values = normalized.get(field_name)
            if values is None:
                continue
            normalized_values = normalize_action_text_list(
                values,
                field_name=field_name,
            )
            if normalized_values:
                normalized[field_name] = normalized_values
            else:
                normalized.pop(field_name, None)

    return normalized


def normalize_sign_actions(actions: Sequence[Dict[str, Any]]) -> list[Dict[str, Any]]:
    if not actions:
        raise ValueError("动作列表不能为空")
    normalized_actions: list[Dict[str, Any]] = []
    for action in actions:
        if not isinstance(action, dict):
            raise ValueError("动作必须为对象")
        normalized_actions.append(normalize_sign_action(action))
    return normalized_actions
