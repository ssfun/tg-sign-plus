"""AI settings shared by CLI, panel schema generation and the worker."""

from typing import Literal, Required, TypedDict
from urllib.parse import urlsplit

APIType = Literal[
    "openai_chat", "openai_responses", "anthropic_messages", "gemini_contents"
]
DEFAULT_API_TYPE: APIType = "openai_chat"
_OPENAI_EFFORTS = ["none", "minimal", "low", "medium", "high", "xhigh", "max"]
AI_INTERFACES = {
    "openai_chat": {
        "label": "OpenAI (Chat Completions)",
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o",
        "efforts": _OPENAI_EFFORTS,
    },
    "openai_responses": {
        "label": "OpenAI (Responses)",
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-5-mini",
        "efforts": _OPENAI_EFFORTS,
    },
    "anthropic_messages": {
        "label": "Anthropic (Messages)",
        "base_url": "https://api.anthropic.com/v1",
        "model": "claude-sonnet-4-6",
        "efforts": ["none", "low", "medium", "high", "xhigh", "max"],
    },
    "gemini_contents": {
        "label": "Gemini (Contents)",
        "base_url": "https://generativelanguage.googleapis.com/v1beta",
        "model": "gemini-3.6-flash",
        "efforts": ["minimal", "low", "medium", "high", "xhigh"],
    },
}


# Limit known model IDs only. Gateways can expose different models and aliases.
AI_MODEL_EFFORTS = {
    "openai_chat": {"gpt-4o": [], "gpt-5-mini": ["minimal", "low", "medium", "high"]},
    "openai_responses": {
        "gpt-4o": [],
        "gpt-5-mini": ["minimal", "low", "medium", "high"],
    },
    "anthropic_messages": {
        "claude-sonnet-4-6": ["none", "low", "medium", "high", "max"]
    },
    "gemini_contents": {"gemini-3.6-flash": ["minimal", "low", "medium", "high"]},
}


def supported_efforts(api_type: APIType, model: str | None) -> list[str]:
    info = AI_INTERFACES[api_type]
    name = (model or info["model"]).removeprefix("models/")
    return AI_MODEL_EFFORTS[api_type].get(name, info["efforts"])


class AIConfig(TypedDict, total=False):
    api_key: Required[str]
    base_url: str | None
    model: str | None
    api_type: APIType
    reasoning_effort: str | None


def normalize_ai_config(
    api_key: str,
    base_url: str | None = None,
    model: str | None = None,
    api_type: APIType = DEFAULT_API_TYPE,
    reasoning_effort: str | None = None,
) -> AIConfig:
    if api_type not in AI_INTERFACES:
        raise ValueError("不支持的 AI 接口类型")
    if not api_key.strip():
        raise ValueError("API Key 不能为空")
    effort = (reasoning_effort or "").strip().lower() or None
    model = (model or "").strip() or None
    if effort and effort not in supported_efforts(api_type, model):
        raise ValueError("所选 AI 接口或模型不支持该思考强度")
    url = (base_url or "").strip().rstrip("/") or None
    if url:
        parts = urlsplit(url)
        if (
            parts.scheme not in ("https", "http")
            or not parts.hostname
            or parts.username is not None
            or parts.query
            or parts.fragment
        ):
            raise ValueError("请填写不含凭据、查询参数和片段的 HTTP(S) 基础 URL")
    return AIConfig(
        api_key=api_key.strip(),
        base_url=url,
        model=model,
        api_type=api_type,
        reasoning_effort=effort,
    )
