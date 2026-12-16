import re
from datetime import time
from functools import cached_property
from typing import (
    Annotated,
    ClassVar,
    Dict,
    List,
    Literal,
    Optional,
    Tuple,
    Type,
    Union,
)

from pydantic import ConfigDict, AnyHttpUrl, BaseModel, Field, ValidationError, field_validator
from pyrogram.types import Chat, Message
from typing_extensions import Self, TypeAlias

from tg_signer_contracts.actions import SupportAction, WAIT_MIN, WAIT_MAX, validate_wait_seconds
from tg_signer_contracts.budgets import EVENT_NUMERIC_BUDGET_MINIMUMS as SIGN_CHAT_EVENT_BUDGET_MINIMUMS


def get_display_width(text: str) -> int:
    """计算文本在终端中的显示宽度（考虑中文字符占2个字符位）"""
    width = 0
    for char in text:
        if ord(char) > 127:  # 非ASCII字符（包括中文）
            width += 2
        else:
            width += 1
    return width


def pad_text_to_width(text: str, target_width: int, align: str = "left") -> str:
    """将文本填充到指定宽度"""
    current_width = get_display_width(text)
    padding_needed = target_width - current_width

    if padding_needed <= 0:
        return text

    if align == "left":
        return text + " " * padding_needed
    elif align == "right":
        return " " * padding_needed + text
    else:  # center
        left_padding = padding_needed // 2
        right_padding = padding_needed - left_padding
        return " " * left_padding + text + " " * right_padding


class BaseJSONConfig(BaseModel):
    version: ClassVar[Union[str, int]] = 0
    olds: ClassVar[Optional[List[Type["BaseJSONConfig"]]]] = None
    is_current: ClassVar[bool] = False

    model_config = ConfigDict(arbitrary_types_allowed=True, coerce_numbers_to_str=True)

    @classmethod
    def valid(cls, d):
        try:
            instance = cls.model_validate(d)
        except (ValidationError, TypeError):
            return None
        return instance

    def to_jsonable(self):
        return self.model_dump(mode="json")

    @classmethod
    def to_current(cls, obj: Self):
        return obj

    @classmethod
    def load(cls, d: dict) -> Optional[Tuple[Self, bool]]:
        if instance := cls.valid(d):
            return instance, False
        for old in cls.olds or []:
            if loaded := old.load(d):
                return old.to_current(loaded[0]), True
        return None


class SignConfigV1(BaseJSONConfig):
    version = 1

    chat_id: int
    sign_text: str
    sign_at: time
    random_seconds: int

    @field_validator("chat_id", mode="before")
    def normalize_chat_id(cls, value):
        return _normalize_required_chat_id(value)

    @field_validator("random_seconds", mode="before")
    def reject_bool_random_seconds(cls, value):
        if isinstance(value, bool):
            raise ValueError("random_seconds 必须为数字")
        return value

    @classmethod
    def to_current(cls, obj: "SignConfigV1"):
        return SignConfigV2(
            chats=[
                SignChatV2(
                    chat_id=obj.chat_id,
                    sign_text=obj.sign_text,
                    delete_after=None,
                )
            ],
            sign_at=str(obj.sign_at),
            random_seconds=obj.random_seconds,
        )


class SignChatV2(BaseJSONConfig):
    version: ClassVar = 2
    chat_id: int
    delete_after: Optional[int] = None
    sign_text: Union[str, Literal["🎲", "🎯", "🏀", "⚽", "🎳", "🎰"]]
    as_dice: bool = False  # 作为Dice类型的emoji进行发送
    text_of_btn_to_click: Optional[str] = None  # 需要点击的按钮的文本
    choose_option_by_image: bool = False  # 需要根据图片选择选项
    has_calculation_problem: bool = False  # 是否有计算题

    @field_validator("chat_id", mode="before")
    def normalize_chat_id(cls, value):
        return _normalize_required_chat_id(value)

    @field_validator("delete_after", mode="before")
    def reject_bool_delete_after(cls, value):
        if isinstance(value, bool):
            raise ValueError("delete_after 必须为数字")
        return value

    @property
    def need_response(self):
        return (
            bool(self.text_of_btn_to_click)
            or self.choose_option_by_image
            or self.has_calculation_problem
        )


class SignConfigV2(BaseJSONConfig):
    version: ClassVar = 2
    olds: ClassVar = [SignConfigV1]
    is_current: ClassVar = False

    chats: List[SignChatV2]
    sign_at: str  # 签到时间，time或crontab表达式
    random_seconds: int = 0
    sign_interval: int = 1  # 连续签到的间隔时间，单位秒

    @field_validator("random_seconds", "sign_interval", mode="before")
    def reject_bool_scheduler_numbers(cls, value, info):
        if isinstance(value, bool):
            raise ValueError(f"{info.field_name} 必须为数字")
        return value

    @classmethod
    def to_current(cls, obj: Union["SignConfigV2", "SignConfigV1"]):
        if isinstance(obj, SignConfigV1):
            obj = SignConfigV1.to_current(obj)
        v3_chats = []
        for chat in obj.chats:
            actions = []
            if chat.sign_text:
                if chat.as_dice:
                    actions.append(SendDiceAction(dice=chat.sign_text))
                else:
                    actions.append(SendTextAction(text=chat.sign_text))
            if chat.text_of_btn_to_click:
                actions.append(
                    ClickKeyboardByTextAction(text=chat.text_of_btn_to_click)
                )
            if chat.choose_option_by_image:
                actions.append(ChooseOptionByImageAction())
            if chat.has_calculation_problem:
                actions.append(ReplyByCalculationProblemAction())
            v3_chats.append(
                SignChatV3(
                    chat_id=chat.chat_id,
                    delete_after=chat.delete_after,
                    actions=actions,
                )
            )
        return SignConfigV3(
            sign_at=obj.sign_at,
            random_seconds=obj.random_seconds,
            sign_interval=obj.sign_interval,
            retry_count=0,
            chats=v3_chats,
        )


class SignAction(BaseModel):
    action: SupportAction

    @field_validator("action", mode="before")
    def reject_bool_action(cls, value):
        if isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()):
            raise ValueError("动作类型必须为整数")
        return value


def _normalize_optional_float(value, *, minimum: float = 0.0):
    if isinstance(value, bool):
        return None
    if value in ("", None):
        return None
    try:
        return max(float(value), minimum)
    except (TypeError, ValueError):
        return None


def _normalize_optional_int(value, *, minimum: int = 0):
    if isinstance(value, bool):
        return None
    if value in ("", None):
        return None
    try:
        return max(int(value), minimum)
    except (TypeError, ValueError):
        return None


def _normalize_optional_bool(value):
    if value in ("", None):
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "on"}:
            return True
        if normalized in {"0", "false", "no", "off"}:
            return False
    return None


def _normalize_optional_config_bool(value):
    if value in ("", None):
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "on"}:
            return True
        if normalized in {"0", "false", "no", "off"}:
            return False
    return None


def _event_budget_minimum(name: str):
    return SIGN_CHAT_EVENT_BUDGET_MINIMUMS[name]


def _normalize_int(value, *, default: int = 0, minimum: int = 0):
    if isinstance(value, bool):
        return default
    if value in ("", None):
        return default
    try:
        return max(int(value), minimum)
    except (TypeError, ValueError):
        return default


def _normalize_required_chat_id(value):
    if isinstance(value, bool) or value in ("", None):
        raise ValueError("会话 chat_id 必须为非零整数")
    if isinstance(value, float) and not value.is_integer():
        raise ValueError("会话 chat_id 必须为非零整数")
    try:
        chat_id = int(value)
    except (TypeError, ValueError):
        raise ValueError("会话 chat_id 必须为非零整数")
    if chat_id == 0:
        raise ValueError("会话 chat_id 必须为非零整数")
    return chat_id


def _normalize_string_list(value):
    values = value or []
    if isinstance(values, str):
        values = [item.strip() for item in values.split("#")]
    if not isinstance(values, list):
        return []
    normalized = []
    seen = set()
    for item in values:
        if not isinstance(item, str):
            raise ValueError("成功判定动作的关键字必须为字符串")
        text = item.strip()
        if not text or text in seen:
            continue
        seen.add(text)
        normalized.append(text)
    return normalized


def _normalize_required_text(value):
    if value is None:
        return value
    if not isinstance(value, str):
        raise ValueError("动作文本必须为字符串")
    return str(value).strip()


def _normalize_optional_text(value):
    if value is None:
        return None
    text = str(value).strip()
    return text or None


class WaitAction(SignAction):
    action: Literal[SupportAction.WAIT] = SupportAction.WAIT
    seconds: int = Field(..., ge=WAIT_MIN, le=WAIT_MAX)

    @field_validator("seconds", mode="before")
    def validate_seconds(cls, value):
        return validate_wait_seconds(value)


class SendTextAction(SignAction):
    action: Literal[SupportAction.SEND_TEXT] = SupportAction.SEND_TEXT
    text: str

    @field_validator("text", mode="before")
    def normalize_text(cls, value):
        return _normalize_required_text(value)


class SendDiceAction(SignAction):
    action: Literal[SupportAction.SEND_DICE] = SupportAction.SEND_DICE
    dice: Union[Literal["🎲", "🎯", "🏀", "⚽", "🎳", "🎰"], str]

    @field_validator("dice", mode="before")
    def normalize_dice(cls, value):
        return _normalize_required_text(value)


class ClickKeyboardByTextAction(SignAction):
    action: Literal[SupportAction.CLICK_KEYBOARD_BY_TEXT] = (
        SupportAction.CLICK_KEYBOARD_BY_TEXT
    )
    text: str

    @field_validator("text", mode="before")
    def normalize_text(cls, value):
        return _normalize_required_text(value)


class ChooseOptionByImageAction(SignAction):
    action: Literal[SupportAction.CHOOSE_OPTION_BY_IMAGE] = (
        SupportAction.CHOOSE_OPTION_BY_IMAGE
    )


class ReplyByCalculationProblemAction(SignAction):
    action: Literal[SupportAction.REPLY_BY_CALCULATION_PROBLEM] = (
        SupportAction.REPLY_BY_CALCULATION_PROBLEM
    )

class ReplyByImageRecognitionAction(SignAction):
    action: Literal[SupportAction.REPLY_BY_IMAGE_RECOGNITION] = (
        SupportAction.REPLY_BY_IMAGE_RECOGNITION
    )
    caption_pattern: Optional[str] = None
    captcha_lengths: List[int] = Field(default_factory=list)
    captcha_charset: Optional[str] = None
    captcha_case: Literal["preserve", "upper", "lower"] = "preserve"
    reply_to_message: bool = False

    @field_validator("caption_pattern", mode="before")
    def normalize_caption_pattern(cls, value):
        return _normalize_optional_text(value)

    @field_validator("captcha_lengths", mode="before")
    def normalize_captcha_lengths(cls, value):
        if value in ("", None):
            return []
        values = value if isinstance(value, list) else [value]
        lengths = []
        for item in values:
            if isinstance(item, bool):
                continue
            try:
                length = int(item)
            except (TypeError, ValueError):
                continue
            if length > 0:
                lengths.append(length)
        return sorted(set(lengths))

    @field_validator("captcha_charset", mode="before")
    def normalize_captcha_charset(cls, value):
        if value is None:
            return None
        text = "".join(dict.fromkeys(str(value).strip()))
        return text or None

    @field_validator("captcha_case", mode="before")
    def normalize_captcha_case(cls, value):
        if value in ("", None):
            return "preserve"
        return str(value).strip().lower()

    @field_validator("reply_to_message", mode="before")
    def normalize_reply_to_message(cls, value):
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            raise ValueError("识图回复动作的 reply_to_message 必须为布尔值")
        return _normalize_optional_config_bool(value) or False


class ClickButtonByCalculationProblemAction(SignAction):
    action: Literal[SupportAction.CLICK_BUTTON_BY_CALCULATION_PROBLEM] = (
        SupportAction.CLICK_BUTTON_BY_CALCULATION_PROBLEM
    )


class ClickButtonByPoetryFillAction(SignAction):
    action: Literal[SupportAction.CLICK_BUTTON_BY_POETRY_FILL] = (
        SupportAction.CLICK_BUTTON_BY_POETRY_FILL
    )


class AssertSuccessByTextAction(SignAction):
    action: Literal[SupportAction.ASSERT_SUCCESS_BY_TEXT] = (
        SupportAction.ASSERT_SUCCESS_BY_TEXT
    )
    keywords: List[str]

    @field_validator(
        "keywords",
        mode="before",
    )
    def normalize_keywords(cls, value):
        return _normalize_string_list(value)


ActionT: TypeAlias = Union[
    WaitAction,
    SendTextAction,
    SendDiceAction,
    ClickKeyboardByTextAction,
    ChooseOptionByImageAction,
    ReplyByCalculationProblemAction,
    ReplyByImageRecognitionAction,
    ClickButtonByCalculationProblemAction,
    ClickButtonByPoetryFillAction,
    AssertSuccessByTextAction,
]


class SignChatV3(BaseJSONConfig):
    version: ClassVar = 3
    chat_id: int
    name: Optional[str] = None
    delete_after: Optional[int] = None
    actions: List[ActionT]
    event_timeout: Optional[float] = None  # 事件引擎总等待秒数
    event_retries: Optional[int] = None  # 事件引擎内部重试次数
    event_retry_wait: Optional[float] = None  # 事件引擎重试入口动作前等待秒数
    event_history_limit: Optional[int] = None  # 事件引擎启动前扫描历史消息条数
    event_history_failure_threshold: Optional[int] = None  # 连续历史扫描失败后暂停补漏，0 表示不暂停
    event_history_rescue_interval: Optional[float] = None  # 事件引擎历史补漏扫描间隔秒数
    event_history_rpc_timeout: Optional[float] = None  # 事件引擎读取历史消息 RPC 超时秒数
    event_history_result_max_age: Optional[float] = None  # 启动历史结果消息最大年龄秒数，0 表示不限制
    event_action_timeout: Optional[float] = None  # 事件引擎单个响应动作超时秒数
    event_send_timeout: Optional[float] = None  # 事件引擎入口/后续发送动作超时秒数
    event_media_timeout: Optional[float] = None  # 事件引擎下载图片/媒体超时秒数
    event_ai_timeout: Optional[float] = None  # 事件引擎 AI/OCR 调用超时秒数
    event_callback_timeout: Optional[float] = None  # 事件引擎按钮 callback RPC 超时秒数
    event_callback_retries: Optional[int] = None  # 事件引擎按钮 callback RPC 重试次数
    event_ai_fallback: Optional[bool] = None  # 事件引擎未知后续交互是否启用 AI 兜底

    @field_validator("chat_id", mode="before")
    def normalize_chat_id(cls, value):
        return _normalize_required_chat_id(value)

    @field_validator("name", mode="before")
    def normalize_name(cls, value):
        return _normalize_optional_text(value)

    @field_validator(
        "delete_after",
        mode="before",
    )
    def normalize_optional_delete_after(cls, value):
        if isinstance(value, bool):
            raise ValueError("delete_after 必须为数字")
        return _normalize_optional_int(value, minimum=0)

    @field_validator(
        "event_retries",
        "event_history_limit",
        "event_history_failure_threshold",
        mode="before",
    )
    def normalize_optional_budget_int(cls, value, info):
        if isinstance(value, bool):
            raise ValueError(f"{info.field_name} 必须为数字")
        return _normalize_optional_int(value, minimum=_event_budget_minimum(info.field_name))

    @field_validator("event_callback_retries", mode="before")
    def normalize_optional_positive_int(cls, value):
        if isinstance(value, bool):
            raise ValueError("event_callback_retries 必须为数字")
        return _normalize_optional_int(
            value,
            minimum=_event_budget_minimum("event_callback_retries"),
        )

    @field_validator(
        "event_timeout",
        "event_action_timeout",
        "event_send_timeout",
        "event_media_timeout",
        "event_ai_timeout",
        "event_history_rpc_timeout",
        mode="before",
    )
    def normalize_optional_budget_positive_float(cls, value, info):
        if isinstance(value, bool):
            raise ValueError(f"{info.field_name} 必须为数字")
        return _normalize_optional_float(value, minimum=_event_budget_minimum(info.field_name))

    @field_validator("event_callback_timeout", mode="before")
    def normalize_optional_callback_timeout(cls, value):
        if isinstance(value, bool):
            raise ValueError("event_callback_timeout 必须为数字")
        return _normalize_optional_float(
            value,
            minimum=_event_budget_minimum("event_callback_timeout"),
        )

    @field_validator(
        "event_retry_wait",
        "event_history_rescue_interval",
        "event_history_result_max_age",
        mode="before",
    )
    def normalize_optional_budget_non_negative_float(cls, value, info):
        if isinstance(value, bool):
            raise ValueError(f"{info.field_name} 必须为数字")
        return _normalize_optional_float(value, minimum=_event_budget_minimum(info.field_name))

    @field_validator("event_ai_fallback", mode="before")
    def normalize_optional_bool(cls, value):
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            raise ValueError("event_ai_fallback 必须为布尔值")
        return _normalize_optional_bool(value)

    def __repr__(self) -> str:
        return (
            f"SignChatV3(chat_id={self.chat_id}, "
            f"delete_after={self.delete_after}, "
            f"actions=[{len(self.actions)} actions])"
        )

    def __str__(self) -> str:
        # 设置总宽度（不包括边框字符）
        content_width = 48

        # 构建边框
        top_border = "╔" + "═" * content_width + "╗"
        bottom_border = "╚" + "═" * content_width + "╝"
        separator = "╟" + "─" * content_width + "╢"

        # 构建标题部分
        chat_id_text = f"Chat ID: {self.chat_id}"
        title = f"║ {pad_text_to_width(chat_id_text, content_width - 2)} ║"

        # 构建name部分
        name_text = f"Name: {self.name or '-'}"
        name_info = f"║ {pad_text_to_width(name_text, content_width - 2)} ║"

        # 构建删除时间部分
        delete_text = f"Delete After: {self.delete_after or '-'}"
        delete_info = f"║ {pad_text_to_width(delete_text, content_width - 2)} ║"

        # 构建actions部分
        actions_header_text = "Actions Flow:"
        actions_header = (
            f"║ {pad_text_to_width(actions_header_text, content_width - 2)} ║"
        )
        actions_lines = []

        for i, action in enumerate(self.actions, 1):
            action_type = action.action.desc
            details = ""

            if isinstance(action, SendTextAction):
                text_preview = (
                    action.text[:15] + "..." if len(action.text) > 15 else action.text
                )
                details = f"Text: {text_preview}"
            elif isinstance(action, WaitAction):
                details = f"Wait: {action.seconds}s"
            elif isinstance(action, SendDiceAction):
                details = f"Dice: {action.dice}"
            elif isinstance(action, ClickKeyboardByTextAction):
                text_preview = (
                    action.text[:15] + "..." if len(action.text) > 15 else action.text
                )
                details = f"Click: {text_preview}"
            elif isinstance(action, AssertSuccessByTextAction):
                keyword_preview = ", ".join(action.keywords[:2])
                if len(action.keywords) > 2:
                    keyword_preview += ", ..."
                details = f"Assert: {keyword_preview}"

            if details:
                action_text = f"{i}. [{action_type}] {details}"
            else:
                action_text = f"{i}. [{action_type}]"

            action_line = f"║ {pad_text_to_width(action_text, content_width - 2)} ║"
            actions_lines.append(action_line)

        # 组合所有部分
        result = [
            top_border,
            title,
            name_info,
            delete_info,
            separator,
            actions_header,
            *actions_lines,
            bottom_border,
        ]

        return "\n".join(result)

    @property
    def requires_ai(self) -> bool:
        ai_actions = {
            SupportAction.CHOOSE_OPTION_BY_IMAGE,
            SupportAction.REPLY_BY_CALCULATION_PROBLEM,
            SupportAction.REPLY_BY_IMAGE_RECOGNITION,
            SupportAction.CLICK_BUTTON_BY_CALCULATION_PROBLEM,
            SupportAction.CLICK_BUTTON_BY_POETRY_FILL,
        }
        return any(action.action in ai_actions for action in self.actions)

    @property
    def requires_updates(self) -> bool:
        response_actions = {
            SupportAction.CLICK_KEYBOARD_BY_TEXT,
            SupportAction.CHOOSE_OPTION_BY_IMAGE,
            SupportAction.REPLY_BY_CALCULATION_PROBLEM,
            SupportAction.REPLY_BY_IMAGE_RECOGNITION,
            SupportAction.CLICK_BUTTON_BY_CALCULATION_PROBLEM,
            SupportAction.CLICK_BUTTON_BY_POETRY_FILL,
        }
        return any(action.action in response_actions for action in self.actions)


class SignConfigV3(BaseJSONConfig):
    version: ClassVar = 3
    olds: ClassVar = [SignConfigV2]
    is_current: ClassVar = True

    _version: Literal[3] = 3
    chats: List[SignChatV3]
    sign_at: str  # 签到时间，time或crontab表达式
    random_seconds: int = 0
    sign_interval: int = 1  # 连续签到的间隔时间，单位秒
    retry_count: int = 0  # 失败重试次数
    engine: Literal["event"] = "event"  # 执行引擎：消息事件驱动

    @field_validator("engine", mode="before")
    def force_event_engine(cls, _value):
        return "event"

    @field_validator("random_seconds", "retry_count", mode="before")
    def normalize_non_negative_int(cls, value, info):
        if isinstance(value, bool):
            raise ValueError(f"{info.field_name} 必须为数字")
        return _normalize_int(value, default=0, minimum=0)

    @field_validator("sign_interval", mode="before")
    def normalize_sign_interval(cls, value):
        if isinstance(value, bool):
            raise ValueError("sign_interval 必须为数字")
        return _normalize_int(value, default=1, minimum=0)

    @property
    def requires_ai(self) -> bool:
        return any(chat.requires_ai for chat in self.chats)

    @property
    def requires_updates(self) -> bool:
        return True


MatchRuleT: TypeAlias = Literal["exact", "contains", "regex", "all"]


class UDPForward(BaseModel):
    type: Literal["udp"] = "udp"
    host: str
    port: int


class HttpCallback(BaseModel):
    type: Literal["http"] = "http"
    url: AnyHttpUrl
    headers: Optional[Dict[str, str]] = None
    method: Literal["post"] = "post"


ChatIdentifier = Annotated[Union[int, str], Field(union_mode="left_to_right")]


class MatchConfig(BaseJSONConfig):
    chat_id: Optional[ChatIdentifier] = None  # 聊天id或username
    rule: MatchRuleT = "exact"  # 匹配规则
    rule_value: Optional[str] = None  # 规则值
    from_user_ids: Optional[List[ChatIdentifier]] = (
        None  # 发送者id或username，为空时，匹配所有人
    )
    always_ignore_me: bool = False  # 总是忽略自己发送的消息
    default_send_text: Optional[str] = None  # 默认发送内容
    ai_reply: bool = False  # 是否使用AI回复
    ai_prompt: Optional[str] = None
    send_text_search_regex: Optional[str] = None  # 用正则表达式从消息中提取发送内容
    delete_after: Optional[int] = None
    ignore_case: bool = True  # 忽略大小写
    forward_to_chat_id: Optional[ChatIdentifier] = (
        None  # 转发消息到该聊天，默认为消息来源
    )
    external_forwards: Optional[List[Union[UDPForward, HttpCallback]]] = (
        None  # 转发到外部
    )
    push_via_server_chan: bool = False  # 将消息通过server酱推送
    server_chan_send_key: Optional[str] = None  # server酱的sendkey

    def __str__(self):
        return (
            f"{self.__class__.__name__}(chat_id={self.chat_id}, rule={self.rule}, rule_value={self.rule_value}),"
            f" default_send_text={self.default_send_text}, send_text_search_regex={self.send_text_search_regex}"
        )

    @cached_property
    def from_user_set(self):
        return {
            (
                "me"
                if u in ["me", "self"]
                else u.lower().strip("@")
                if isinstance(u, str)
                else u
            )
            for u in self.from_user_ids
        }

    def match_user(self, message: "Message"):
        if not message.from_user:
            return True
        if self.always_ignore_me and message.from_user.is_self:
            return False
        if not self.from_user_ids:
            return True
        return (
            message.from_user.id in self.from_user_set
            or (
                message.from_user.username
                and message.from_user.username.lower() in self.from_user_set
            )
            or ("me" in self.from_user_set and message.from_user.is_self)
        )

    def match_text(self, text: str) -> bool:
        """
        根据`rule`校验`text`是否匹配
        """
        rule_value = self.rule_value
        if self.rule == "all":
            return True
        if self.rule == "exact":
            if self.ignore_case:
                return rule_value.lower() == text.lower()
            return rule_value == text
        elif self.rule == "contains":
            if self.ignore_case:
                return rule_value.lower() in text.lower()
            return rule_value in text
        elif self.rule == "regex":
            flags = re.IGNORECASE if self.ignore_case else 0
            return bool(re.search(rule_value, text, flags=flags))
        return False

    def match_chat(self, chat: "Chat"):
        if isinstance(self.chat_id, int):
            return self.chat_id == chat.id
        return self.chat_id == chat.username

    def match(self, message: "Message"):
        return self.match_chat(message.chat) and bool(
            self.match_user(message) and self.match_text(message.text)
        )

    def get_send_text(self, text: str) -> str:
        send_text = self.default_send_text
        if self.send_text_search_regex:
            m = re.search(self.send_text_search_regex, text)
            if not m:
                return send_text
            try:
                send_text = m.group(1)
            except IndexError as e:
                raise ValueError(
                    f"{self}: 消息文本: 「{text}」匹配成功但未能捕获关键词, 请检查正则表达式"
                ) from e
        return send_text

    @property
    def requires_ai(self) -> bool:
        return bool(self.ai_reply and self.ai_prompt)


class MonitorConfig(BaseJSONConfig):
    """监控配置"""

    version: ClassVar = 1
    is_current: ClassVar = True
    match_cfgs: List[MatchConfig]

    @property
    def chat_ids(self):
        return [cfg.chat_id for cfg in self.match_cfgs]

    @property
    def requires_ai(self) -> bool:
        return any(cfg.requires_ai for cfg in self.match_cfgs)
