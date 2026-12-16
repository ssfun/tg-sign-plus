import asyncio
import base64
import json
import os
import pathlib
import re
from typing import TYPE_CHECKING, Optional
from urllib.parse import quote, urlsplit

from tg_signer_contracts.ai import (
    AI_INTERFACES,
    DEFAULT_API_TYPE,
    AIConfig,
    APIType,
    normalize_ai_config,
    supported_efforts,
)

if TYPE_CHECKING:
    from httpx import AsyncClient
    from openai import AsyncOpenAI  # 在性能弱的机器上导入openai包实在有些慢

from tg_signer.utils import UserInput, print_to_user

DEFAULT_MODEL = AI_INTERFACES[DEFAULT_API_TYPE]["model"]
# Keep the original public type and configuration file for older integrations.
OpenAIConfig = AIConfig


class AIResponseError(RuntimeError):
    """Safe to surface in task logs and the panel. Never include provider text."""


def _require_finished(item, field: str, *accepted: str) -> None:
    # Older gateways omit finish metadata. An explicitly null state, however,
    # is not confirmation that a streamed or interrupted result is complete.
    if isinstance(item, dict):
        if field not in item:
            return
        value = item[field]
    else:
        fields = getattr(item, "model_fields_set", None)
        if fields is not None and field not in fields:
            return
        value = getattr(item, field, accepted[0])
    if value not in accepted:
        raise AIResponseError("AI 响应未正常完成")


def _response_text(result) -> str:
    _require_finished(result, "status", "completed")
    if getattr(result, "error", None) or getattr(result, "incomplete_details", None):
        raise AIResponseError("AI 响应未正常完成")
    messages = [item for item in result.output if item.type == "message"]
    final = [
        item for item in messages if getattr(item, "phase", None) == "final_answer"
    ]
    if not final:
        final = [item for item in messages if getattr(item, "phase", None) is None]
    texts = []
    for message in final:
        _require_finished(message, "status", "completed")
        for part in message.content:
            if part.type == "refusal":
                raise AIResponseError("AI 拒绝回答")
            if part.type == "output_text":
                texts.append(part.text)
    return "".join(texts)


def _action_payload(text: str):
    # Accept Markdown fences, but never reconstruct a missing value or closing
    # delimiter for an action that can send a message or press a button.
    text = text.strip()
    fenced = re.fullmatch(r"```(?:json)?(.*)```", text, re.IGNORECASE | re.DOTALL)
    if fenced:
        text = fenced.group(1)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None


def _coerce_option_index(option) -> int | None:
    if option is None or isinstance(option, bool):
        return None
    try:
        return int(str(option).strip())
    except (TypeError, ValueError):
        return None


def _option_index_from_ai_response(
    value, options: list[tuple[int, str]] | None = None
) -> int | None:
    if isinstance(value, dict):
        for key in ("option", "index", "answer", "value", "text"):
            option_index = _coerce_option_index(value.get(key))
            if option_index is not None:
                return option_index
        option_text = next(
            (
                str(value.get(key) or "").strip()
                for key in ("answer", "value", "text", "option")
                if str(value.get(key) or "").strip()
            ),
            "",
        )
    else:
        option_index = _coerce_option_index(value)
        if option_index is not None:
            return option_index
        option_text = str(value or "").strip()
    if option_text and options:
        for index, text in options:
            if option_text == text:
                return index
    return None


def _read_float_env(name: str, default: float, minimum: float = 1.0) -> float:
    try:
        return max(float(os.environ.get(name, default)), minimum)
    except (TypeError, ValueError):
        return default


def encode_image(image: bytes):
    return base64.b64encode(image).decode("utf-8")


def _image_mime(image: bytes) -> str:
    if image.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if image.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if image.startswith(b"RIFF") and image[8:12] == b"WEBP":
        return "image/webp"
    return "image/jpeg"


class OpenAIConfigManager:
    def __init__(self, workdir: str | pathlib.Path):
        self.workdir = pathlib.Path(workdir)

    def get_config_file(self) -> pathlib.Path:
        return self.workdir / ".openai_config.json"

    def has_env_config(self):
        return bool(os.environ.get("OPENAI_API_KEY"))

    def has_config(self) -> bool:
        return self.has_env_config() or bool(self.load_file_config())

    def load_file_config(self) -> dict | None:
        config_file = self.get_config_file()
        if config_file.exists():
            with open(config_file, "r", encoding="utf-8") as fp:
                c = json.load(fp)
            # 简单验证必需字段
            if "api_key" in c:
                return c
        return None

    def save_config(
        self,
        api_key: str,
        base_url: str | None = None,
        model: str | None = None,
        api_type: APIType = DEFAULT_API_TYPE,
        reasoning_effort: str | None = None,
    ):
        config = normalize_ai_config(
            api_key, base_url, model, api_type, reasoning_effort
        )
        with self.get_config_file().open("w", encoding="utf-8") as fp:
            json.dump(config, fp, ensure_ascii=False, indent=2)

    def load_config(self) -> AIConfig | None:
        if self.has_env_config():
            api_type = os.environ.get("TG_AI_API_TYPE")
            if not api_type:
                # Only recognize our previous names, never SDK values like azure.
                legacy = os.environ.get("OPENAI_API_TYPE")
                api_type = legacy if legacy in AI_INTERFACES else DEFAULT_API_TYPE
            return normalize_ai_config(
                api_key=os.environ["OPENAI_API_KEY"],
                base_url=os.environ.get("OPENAI_BASE_URL"),
                model=os.environ.get("OPENAI_MODEL"),
                api_type=api_type,
                reasoning_effort=os.environ.get("OPENAI_REASONING_EFFORT"),
            )
        config = self.load_file_config()
        # Preserve the SDK's historical CLI fallback without affecting Web
        # credentials or routing a native Anthropic/Gemini key to OpenAI.
        if (
            config
            and not config.get("base_url")
            and config.get("api_type", DEFAULT_API_TYPE)
            in ("openai_chat", "openai_responses")
        ):
            config["base_url"] = os.environ.get("OPENAI_BASE_URL")
        return config

    def ask_for_config(self):
        input_ = UserInput()
        for name, info in AI_INTERFACES.items():
            print_to_user(f"{name} - {info['label']}")
        while True:
            api_type = (
                input_(f"接口类型（默认 {DEFAULT_API_TYPE}）: ").strip()
                or DEFAULT_API_TYPE
            )
            if api_type in AI_INTERFACES:
                break
            print_to_user("请选择上面列出的接口类型。")
        info = AI_INTERFACES[api_type]
        api_key = input_("API Key: ").strip()
        while not api_key:
            api_key = input_("API Key 不能为空，请重新输入: ").strip()
        base_url = input_(f"基础 URL（默认 {info['base_url']}）: ").strip()
        model = input_(f"模型（默认 {info['model']}）: ").strip()
        efforts = supported_efforts(api_type, model)
        effort = ""
        while efforts:
            prompt = f"思考强度（{', '.join(efforts)}，留空使用模型默认值）: "
            effort = input_(prompt).strip().lower()
            if not effort or effort in efforts:
                break
            print_to_user("请选择该模型支持的思考强度。")
        self.save_config(api_key, base_url, model, api_type, effort)
        print_to_user("AI 配置已保存。")
        return self.load_config()


def get_openai_client(
    api_key: str | None = None,
    base_url: str | None = None,
    **kwargs,
) -> Optional["AsyncOpenAI"]:
    from openai import AsyncOpenAI, OpenAIError

    try:
        return AsyncOpenAI(api_key=api_key, base_url=base_url, **kwargs)
    except OpenAIError:
        return None


class AITools:
    def __init__(self, cfg: AIConfig):
        cfg = normalize_ai_config(**cfg)
        self.api_type = cfg["api_type"]
        info = AI_INTERFACES[self.api_type]
        self.default_model = cfg["model"] or info["model"]
        self.effort = cfg["reasoning_effort"]
        self.request_timeout = _read_float_env(
            "TG_AI_REQUEST_TIMEOUT", 45.0, minimum=1.0
        )
        base_url = cfg["base_url"] or info["base_url"]
        if self.api_type in ("openai_chat", "openai_responses"):
            self.client = get_openai_client(api_key=cfg["api_key"], base_url=base_url)
        else:
            from httpx import AsyncClient

            if self.api_type == "anthropic_messages":
                headers = {
                    "x-api-key": cfg["api_key"],
                    "anthropic-version": "2023-06-01",
                }
            else:
                headers = {"x-goog-api-key": cfg["api_key"]}
            if not urlsplit(base_url).path:
                base_url += urlsplit(info["base_url"]).path
            self.client = AsyncClient(
                base_url=base_url, headers=headers, timeout=self.request_timeout
            )

    async def close(self):
        if self.client is None:
            return
        if self.api_type in ("openai_chat", "openai_responses"):
            await self.client.close()
        else:
            await self.client.aclose()

    async def _completion(
        self,
        client,
        model,
        system,
        text,
        *,
        image=None,
        json_mode=False,
        temperature=None,
    ) -> str:
        client = client or self.client
        model = model or self.default_model
        if self.api_type == "anthropic_messages":
            request = self._messages(client, model, system, text, image)
        elif self.api_type == "gemini_contents":
            request = self._contents(client, model, system, text, image, json_mode)
        else:
            request = self._openai(
                client, model, system, text, image, json_mode, temperature
            )
        try:
            answer = await asyncio.wait_for(request, timeout=self.request_timeout)
        except AIResponseError:
            raise
        except TimeoutError:
            raise TimeoutError("AI 请求超时") from None
        except Exception as exc:  # noqa: BLE001 - redact all provider exceptions
            # SDK exceptions can echo request credentials, input or response
            # bodies. Sanitize before the event runner records the exception.
            status = getattr(getattr(exc, "response", None), "status_code", None)
            detail = f"HTTP {status}" if isinstance(status, int) else type(exc).__name__
            raise AIResponseError(f"AI 请求失败 ({detail})") from None
        if not isinstance(answer, str) or not answer.strip():
            raise AIResponseError("AI 未返回有效文本")
        return answer

    async def _openai(self, client, model, system, text, image, json_mode, temperature):
        responses = self.api_type == "openai_responses"
        content = text
        if image is not None:
            url = f"data:{_image_mime(image)};base64,{encode_image(image)}"
            content = [
                {"type": "input_text" if responses else "text", "text": text},
                {"type": "input_image", "image_url": url}
                if responses
                else {"type": "image_url", "image_url": {"url": url}},
            ]
        user = {"role": "user", "content": content}
        params = {}
        if responses:
            if self.effort:
                params["reasoning"] = {"effort": self.effort}
            if json_mode:
                params["text"] = {"format": {"type": "json_object"}}
            result = await client.responses.create(
                model=model, instructions=system, input=[user], store=False, **params
            )
            return _response_text(result)

        if self.effort:
            params["reasoning_effort"] = self.effort
        elif temperature is not None and not re.match(r"^(gpt-[5-9]|o\d)", model):
            params["temperature"] = temperature
        if json_mode:
            params["response_format"] = {"type": "json_object"}
        result = await client.chat.completions.create(
            model=model,
            messages=[{"role": "system", "content": system}, user],
            stream=False,
            **params,
        )
        choice = result.choices[0]
        _require_finished(choice, "finish_reason", "stop")
        if getattr(choice.message, "refusal", None):
            raise AIResponseError("AI 拒绝回答")
        return choice.message.content

    async def _messages(self, client, model, system, text, image):
        content = [{"type": "text", "text": text}]
        if image is not None:
            content.append(
                {
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": _image_mime(image),
                        "data": encode_image(image),
                    },
                }
            )
        body = {
            "model": model,
            "max_tokens": 8192,
            "system": system,
            "messages": [{"role": "user", "content": content}],
        }
        if self.effort == "none":
            body["thinking"] = {"type": "disabled"}
        elif self.effort:
            body["thinking"] = {"type": "adaptive"}
            body["output_config"] = {"effort": self.effort}
        response = await client.post("messages", json=body)
        response.raise_for_status()
        data = response.json()
        _require_finished(data, "stop_reason", "end_turn", "stop_sequence")
        return "".join(
            block["text"]
            for block in data.get("content", [])
            if block.get("type") == "text"
        )

    async def _contents(self, client, model, system, text, image, json_mode):
        model = model.removeprefix("models/")
        parts = [{"text": text}]
        if image is not None:
            parts.append(
                {
                    "inlineData": {
                        "mimeType": _image_mime(image),
                        "data": encode_image(image),
                    }
                }
            )
        generation = {}
        if json_mode:
            generation["responseMimeType"] = "application/json"
        if self.effort:
            if model.startswith("gemini-2.5-"):
                # 2.5 accepts token budgets only. Stay within the Pro and Flash ranges.
                budgets = {
                    "minimal": 128,
                    "low": 1024,
                    "medium": 4096,
                    "high": 8192,
                    "xhigh": 16384,
                }
                generation["thinkingConfig"] = {"thinkingBudget": budgets[self.effort]}
            else:
                generation["thinkingConfig"] = {"thinkingLevel": self.effort.upper()}
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": parts}],
        }
        if generation:
            body["generationConfig"] = generation
        response = await client.post(
            f"models/{quote(model, safe='')}:generateContent", json=body
        )
        response.raise_for_status()
        candidates = response.json().get("candidates") or []
        if not candidates:
            return ""
        _require_finished(candidates[0], "finishReason", "STOP")
        return "".join(
            part.get("text", "")
            for part in candidates[0].get("content", {}).get("parts", [])
            if not part.get("thought")
        )

    async def choose_option_by_image(
        self,
        image: bytes,
        query: str,
        options: list[tuple[int, str]],
        client: "AsyncOpenAI | AsyncClient | None" = None,
        model: str | None = None,
        temperature=0.1,
    ) -> int | None:
        sys_prompt = """你是图片识别助手。根据图片和问题选择唯一正确或最符合的选项。
只输出有效 JSON，格式为 {"option": 1, "reason": "选择原因，30字以内"}。
option 必须是与输入选项编号一致的整数，从 1 开始。"""
        text_query = (
            f"问题为：{query}, 选项为：{json.dumps(options)}。请以 JSON 格式回答。"
        )
        content = await self._completion(
            client,
            model,
            sys_prompt,
            text_query,
            image=image,
            json_mode=True,
            temperature=temperature,
        )
        result = _action_payload(content)
        if result is None:
            # Some compatible endpoints return a bare option label.
            result = content.strip()
        return _option_index_from_ai_response(result, options)

    async def extract_text_by_image(
        self,
        image: bytes,
        query: str = "",
        client: "AsyncOpenAI | AsyncClient | None" = None,
        model: str | None = None,
        temperature=0.1,
    ) -> str:
        sys_prompt = (
            "You are an OCR assistant. Extract the most relevant text from the image. "
            "Return plain text only, no markdown, no explanation. "
            "If the image contains a short code, captcha, verification code, or alphanumeric token, "
            "output the characters continuously without spaces, line breaks, or separators."
        )
        answer = await self._completion(
            client,
            model,
            sys_prompt,
            query or "Extract the key text from this image.",
            image=image,
            temperature=temperature,
        )
        return answer.strip()

    async def calculate_problem(
        self,
        query: str,
        client: "AsyncOpenAI | AsyncClient | None" = None,
        model: str | None = None,
        temperature=0.1,
    ) -> str:
        sys_prompt = """你是一个**答题助手**，可以根据用户的问题给出正确的回答，只需要回复答案，不要解释，不要输出任何其他内容。"""
        text = f"问题是: {query}\n\n只需要给出答案，不要解释，不要输出任何其他内容。The answer is:"
        answer = await self._completion(
            client, model, sys_prompt, text, temperature=temperature
        )
        return answer.strip()

    async def solve_poetry_fill(
        self,
        query: str,
        options: list[str],
        client: "AsyncOpenAI | AsyncClient | None" = None,
        model: str | None = None,
        temperature=0.1,
    ) -> str:
        sys_prompt = (
            "你是一个古诗词填空助手。根据题干中的缺字诗句和候选按钮，"
            "只返回最应该点击的那一个候选文字，不要解释，不要输出其他内容。"
        )
        text = (
            f"题目如下：\n{query}\n\n"
            f"可选按钮：{json.dumps(options, ensure_ascii=False)}\n\n"
            "只回复一个候选文字。"
        )
        answer = await self._completion(
            client, model, sys_prompt, text, temperature=temperature
        )
        return answer.strip()

    async def get_reply(
        self,
        prompt: str,
        query: str,
        client: "AsyncOpenAI | AsyncClient | None" = None,
        model: str | None = None,
    ) -> str:
        return await self._completion(client, model, prompt, query)

    async def infer_sign_interaction(
        self,
        text: str,
        buttons: list[str],
        client: "AsyncOpenAI | AsyncClient | None" = None,
        model: str | None = None,
    ) -> dict:
        prompt = (
            "你是 Telegram 签到流程助手。根据机器人消息判断下一步动作。\n"
            "只允许输出 JSON，不要解释。\n"
            "可选动作：\n"
            "- click: 需要点击候选按钮之一\n"
            "- send: 需要发送一段简短文本\n"
            "- status: 这是签到状态或结果，无需操作\n"
            "- noop: 无需操作或不确定\n"
            'JSON 格式：{"action":"click|send|status|noop","value":"..."}。\n'
            "如果 action=click，value 必须等于候选按钮中的一个。"
        )
        query = json.dumps(
            {"message": text or "", "buttons": buttons or []},
            ensure_ascii=False,
        )
        answer = await self.get_reply(prompt, query, client=client, model=model)
        data = _action_payload(answer)
        if not isinstance(data, dict):
            return {"action": "noop", "value": ""}
        action = str(data.get("action") or "noop").strip().lower()
        value = str(data.get("value") or "").strip()
        if action not in {"click", "send", "status", "noop"}:
            action = "noop"
        if action == "click" and value not in (buttons or []):
            value = _best_button_match(value, buttons or [])
            if not value:
                action = "noop"
        if action == "send":
            value = value[:128].strip()
            if not value:
                action = "noop"
        return {"action": action, "value": value}


def _best_button_match(value: str, buttons: list[str]) -> str:
    target = _compact(value)
    if not target:
        return ""
    for button in buttons:
        compact_button = _compact(button)
        if (
            target == compact_button
            or target in compact_button
            or compact_button in target
        ):
            return button
    return ""


def _compact(value: str) -> str:
    return re.sub(r"\s+", "", str(value or "")).lower()
