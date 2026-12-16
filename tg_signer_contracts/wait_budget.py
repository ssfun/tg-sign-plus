"""Explicit action-wait allowance shared by the worker and event engine."""

from collections.abc import Iterable, Mapping
from typing import Any

from .actions import WAIT_MAX, WAIT_MIN, SupportAction


def action_wait_budget(
    actions: Iterable[Mapping[str, Any]], inline_retries: int
) -> int:
    seconds = sum(
        action["seconds"]
        for action in actions
        if isinstance(action, Mapping)
        and action.get("action") == SupportAction.WAIT
        and type(action.get("seconds")) is int
        and WAIT_MIN <= action["seconds"] <= WAIT_MAX
    )
    return seconds * (max(0, inline_retries) + 1)
