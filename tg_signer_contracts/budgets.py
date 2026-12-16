"""Event settings shared by validation, worker configuration and diagnostics."""

from dataclasses import dataclass
from typing import Any, Callable


@dataclass(frozen=True)
class RuntimeNumericBudgetField:
    source: str
    snapshot_key: str
    caster: Callable[[Any], int | float]
    minimum: int | float
    detail_label: str
    state_key: str
    summary_key: str


@dataclass(frozen=True)
class RuntimeBooleanCountField:
    source: str
    enabled_count_key: str
    disabled_count_key: str
    detail_label: str
    summary_enabled_key: str
    summary_disabled_key: str


EVENT_NUMERIC_BUDGET_FIELDS = (
    RuntimeNumericBudgetField(
        "event_timeout",
        "max_event_timeout",
        float,
        1.0,
        "event_timeout",
        "timeout",
        "event_timeout",
    ),
    RuntimeNumericBudgetField(
        "event_retries",
        "max_event_retries",
        int,
        0,
        "event_retries",
        "max_inline_retries",
        "max_inline_retries",
    ),
    RuntimeNumericBudgetField(
        "event_retry_wait",
        "max_event_retry_wait",
        float,
        0.0,
        "retry_wait",
        "retry_wait",
        "retry_wait",
    ),
    RuntimeNumericBudgetField(
        "event_history_limit",
        "max_event_history_limit",
        int,
        0,
        "history_limit",
        "history_limit",
        "history_limit",
    ),
    RuntimeNumericBudgetField(
        "event_history_failure_threshold",
        "max_event_history_failure_threshold",
        int,
        0,
        "history_failure_threshold",
        "history_failure_threshold",
        "history_failure_threshold",
    ),
    RuntimeNumericBudgetField(
        "event_history_rescue_interval",
        "max_event_history_rescue_interval",
        float,
        0.0,
        "history_rescue_interval",
        "history_rescue_interval",
        "history_rescue_interval",
    ),
    RuntimeNumericBudgetField(
        "event_history_rpc_timeout",
        "max_event_history_rpc_timeout",
        float,
        1.0,
        "history_rpc_timeout",
        "history_rpc_timeout",
        "history_rpc_timeout",
    ),
    RuntimeNumericBudgetField(
        "event_history_result_max_age",
        "max_event_history_result_max_age",
        float,
        0.0,
        "history_result_max_age",
        "history_result_max_age",
        "history_result_max_age",
    ),
    RuntimeNumericBudgetField(
        "event_action_timeout",
        "max_event_action_timeout",
        float,
        1.0,
        "action_timeout",
        "action_timeout",
        "action_timeout",
    ),
    RuntimeNumericBudgetField(
        "event_send_timeout",
        "max_event_send_timeout",
        float,
        1.0,
        "send_timeout",
        "send_timeout",
        "send_timeout",
    ),
    RuntimeNumericBudgetField(
        "event_media_timeout",
        "max_event_media_timeout",
        float,
        1.0,
        "media_timeout",
        "media_timeout",
        "media_timeout",
    ),
    RuntimeNumericBudgetField(
        "event_ai_timeout",
        "max_event_ai_timeout",
        float,
        1.0,
        "ai_timeout",
        "ai_timeout",
        "ai_timeout",
    ),
    RuntimeNumericBudgetField(
        "event_callback_timeout",
        "max_event_callback_timeout",
        float,
        0.1,
        "callback_timeout",
        "callback_timeout",
        "callback_timeout",
    ),
    RuntimeNumericBudgetField(
        "event_callback_retries",
        "max_event_callback_retries",
        int,
        1,
        "callback_retries",
        "callback_retries",
        "callback_retries",
    ),
)
EVENT_NUMERIC_BUDGET_MINIMUMS = {
    field.source: field.minimum for field in EVENT_NUMERIC_BUDGET_FIELDS
}
EVENT_NUMERIC_BUDGET_INT_FIELDS = tuple(
    field.source for field in EVENT_NUMERIC_BUDGET_FIELDS if field.caster is int
)
EVENT_BOOLEAN_COUNT_FIELDS = (
    RuntimeBooleanCountField(
        "event_ai_fallback",
        "event_ai_fallback_enabled_count",
        "event_ai_fallback_disabled_count",
        "ai_fallback",
        "ai_fallback_enabled_count",
        "ai_fallback_disabled_count",
    ),
)
EVENT_CHAT_RUNTIME_CONFIG_FIELDS = tuple(
    field.source for field in EVENT_NUMERIC_BUDGET_FIELDS
) + tuple(field.source for field in EVENT_BOOLEAN_COUNT_FIELDS)
