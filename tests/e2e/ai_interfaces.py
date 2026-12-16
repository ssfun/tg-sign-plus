"""Run python tests/e2e/ai_interfaces.py --output /tmp/tg-ai-e2e.

Exercise the authenticated panel, SQLite, worker and CLI against a local HTTP
provider. Catch lost settings, wrong URLs/auth, incompatible effort or image
formats, leaked thoughts/keys and false success on empty or failed replies.
Check that partial output cannot drive Telegram actions, commentary cannot
pollute answers, and CLI gateway fallbacks never affect the panel.
"""

import argparse
import asyncio
import json
import os
import subprocess
import sys
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from types import SimpleNamespace

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
KEY = "synthetic-api-secret"
AI = "/api/config/ai"
calls = []


class Provider(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        calls.append((self.path, self.headers, body))
        text = self.server.answer
        mode = self.server.mode
        status = 200
        if text == "error":
            status = 400
            response = {"error": {"message": KEY}}
        elif self.path.endswith("/chat/completions"):
            response = {
                "choices": [
                    {
                        "finish_reason": "length" if mode == "partial" else "stop",
                        "message": {"role": "assistant", "content": text},
                    }
                ]
            }
            if mode == "legacy":
                del response["choices"][0]["finish_reason"]
        elif self.path.endswith("/responses"):
            response = {
                "status": "incomplete" if mode == "partial" else "completed",
                "output": [
                    {"type": "reasoning", "summary": []},
                    {
                        "type": "message",
                        "role": "assistant",
                        "phase": "commentary",
                        "status": "completed",
                        "content": [{"type": "output_text", "text": "working..."}],
                    },
                    {
                        "type": "message",
                        "role": "assistant",
                        "phase": "final_answer",
                        "status": "incomplete"
                        if mode == "partial_message"
                        else "completed",
                        "content": [{"type": "output_text", "text": text}],
                    },
                ],
            }
            if mode == "legacy":
                response["output"].pop(1)
                del response["output"][-1]["phase"]
            elif mode == "commentary_only":
                response["output"].pop()
        elif self.path.endswith("/messages"):
            response = {
                "stop_reason": "max_tokens" if mode == "partial" else "end_turn",
                "content": [
                    {"type": "thinking", "thinking": "private"},
                    {"type": "text", "text": text},
                ],
            }
        else:
            response = {
                "candidates": [
                    {
                        "finishReason": "MAX_TOKENS" if mode == "partial" else "STOP",
                        "content": {
                            "parts": [
                                {"text": "private", "thought": True},
                                {"text": text},
                            ]
                        },
                    }
                ]
            }
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(response).encode())

    def log_message(self, *args):
        pass


async def verify_event_failures(server, kind):
    from backend.services.sign_task_runtime import BackendUserSigner
    from tg_signer.ai_tools import AITools
    from tg_signer.config import SignChatV3
    from tg_signer.event_runner import EventRunStatus, SignEventRunner

    tools = AITools(BackendUserSigner._load_backend_ai_config())
    chat = SignChatV3.model_validate(
        {
            "chat_id": 123,
            "event_ai_fallback": True,
            "actions": [
                {"action": 1, "text": "/sign"},
                {"action": 9, "keywords": ["done"]},
            ],
        }
    )
    message = SimpleNamespace(
        id=12,
        chat=SimpleNamespace(id=123),
        text="question",
        caption=None,
        reply_markup=None,
        date=None,
        edit_date=None,
    )
    effects, logs = [], []

    async def record(*args, **kwargs):
        effects.append(args)
        return SimpleNamespace(id=13, date=None)

    modes = ["partial", "error", "malformed"]
    if kind == "openai_responses":
        modes.extend(["partial_message", "commentary_only"])
    try:
        for mode in [*modes, "normal"]:
            server.mode = mode
            server.answer = {
                "error": "error",
                "malformed": '{"action":"send","value":"4',
            }.get(mode, '{"action":"send","value":"42"}')
            logs.clear()
            runner = SignEventRunner(
                chat=chat,
                app=None,
                get_ai_tools=lambda: tools,
                log=lambda *args, **kw: logs.append((args, kw)),
                send_message=record,
                send_dice=record,
                request_callback_answer=record,
            )
            before = len(calls)
            await runner.handle_message(message)
            assert len(calls) == before + 1, mode
            assert effects == ([(123, "42")] if mode == "normal" else []), mode
            assert KEY not in repr((runner.result, logs)), mode
            if mode not in ("malformed", "normal"):
                assert (
                    runner.result and runner.result.status == EventRunStatus.FAILED
                ), mode
            if mode == "error":
                assert "HTTP 400" in runner.result.message
        server.mode = "partial"
        server.answer = '{"option":2'
        try:
            await tools.choose_option_by_image(b"jpeg", "pick", [(1, "a"), (2, "b")])
        except RuntimeError:
            pass
        else:
            raise AssertionError("truncated option accepted")
        server.mode = "normal"
        assert (
            await tools.choose_option_by_image(b"jpeg", "pick", [(1, "a"), (2, "b")])
            is None
        )
        server.mode = "legacy"
        server.answer = "42"
        assert await tools.calculate_problem("41+1") == "42"
    finally:
        server.mode = "normal"
        await tools.close()


async def worker_actions(server):
    from backend.services.sign_task_runtime import BackendUserSigner
    from tg_signer.ai_tools import AITools

    tools = AITools(BackendUserSigner._load_backend_ai_config())
    try:
        server.answer = '{"option":2}'
        assert (
            await tools.choose_option_by_image(
                b"\x89PNG\r\n\x1a\n", "pick", [(1, "a"), (2, "b")]
            )
            == 2
        )
        server.answer = " 42 "
        assert await tools.extract_text_by_image(b"jpeg") == "42"
        assert await tools.calculate_problem("41+1") == "42"
        server.answer = "月"
        assert await tools.solve_poetry_fill("明_", ["月"]) == "月"
        server.answer = '{"action":"click","value":"ok"}'
        assert await tools.infer_sign_interaction("sign", ["ok"]) == {
            "action": "click",
            "value": "ok",
        }
    finally:
        await tools.close()


def verify(http, server, data):
    login = http.post(
        "/api/auth/login",
        json={"username": "admin", "password": os.environ["ADMIN_PASSWORD"]},
    )
    assert login.status_code == 200, login.text
    http.headers.update(
        {
            "Authorization": "Bearer " + login.json()["access_token"],
            "X-CSRF-Token": http.cookies["tg-signer-csrf"],
        }
    )
    base = f"http://127.0.0.1:{server.server_port}/proxy"
    os.environ["OPENAI_BASE_URL"] = base + "/cli-only"
    server.mode = "legacy"
    legacy = {"api_key": KEY, "base_url": base + "/v1"}
    assert not http.get(AI).json()["has_config"]
    assert http.post(AI, json=legacy).is_success
    server.answer = "ok"
    assert http.post(AI + "/test").json()["success"]
    assert calls[-1][0] == "/proxy/v1/chat/completions"
    assert "reasoning_effort" not in calls[-1][2] and calls[-1][2]["model"] == "gpt-4o"
    server.mode = "normal"
    receipt = {}
    for kind, model, level, path in [
        ("openai_chat", "gpt-5", "low", "/v1/chat/completions"),
        ("openai_responses", "gpt-5", "medium", "/v1/responses"),
        ("anthropic_messages", "claude-sonnet-4-6", "high", "/v1/messages"),
        (
            "gemini_contents",
            "gemini-3.6-flash",
            "minimal",
            "/v1beta/models/gemini-3.6-flash:generateContent",
        ),
        (
            "gemini_contents",
            "models/gemini-2.5-pro",
            "low",
            "/v1beta/models/gemini-2.5-pro:generateContent",
        ),
    ]:
        config = {
            "api_key": KEY,
            "api_type": kind,
            "model": model,
            "reasoning_effort": level,
            "base_url": base + ("/v1beta/" if kind == "gemini_contents" else "/v1/"),
        }
        assert http.post(AI, json=config).is_success
        assert http.post(AI, json={**config, "api_key": ""}).is_success
        saved = http.get(AI)
        assert KEY not in saved.text and saved.json()["reasoning_effort"] == level
        assert saved.json()["api_type"] == kind and saved.json()["api_key_masked"]
        backup = http.get("/api/config/export/all").json()["settings"]["ai"]
        assert http.delete(AI).is_success
        restore = http.post(
            "/api/config/import/all",
            json={"config_json": json.dumps({"settings": {"ai": backup}})},
        )
        assert not restore.json()["errors"] and http.get(AI).json() == saved.json()
        start = len(calls)
        server.answer = "ok"
        test = http.post(AI + "/test").json()
        assert test["success"] and "private" not in test["message"], test
        asyncio.run(worker_actions(server))
        assert len(calls) == start + 6
        for i, (url, headers, body) in enumerate(calls[start:]):
            assert url == "/proxy" + path and "temperature" not in body
            if kind.startswith("openai"):
                assert headers["Authorization"] == "Bearer " + KEY
                if kind == "openai_chat":
                    assert body["reasoning_effort"] == level
                    content = body["messages"][-1]["content"]
                else:
                    assert (
                        body["reasoning"] == {"effort": level}
                        and body["store"] is False
                    )
                    content = body["input"][0]["content"]
                if i == 1:
                    assert "data:image/png;base64,iVBORw0KGgo=" in json.dumps(content)
                    assert "json_object" in json.dumps(body)
            elif kind == "anthropic_messages":
                assert (
                    headers["x-api-key"] == KEY
                    and headers["anthropic-version"] == "2023-06-01"
                )
                assert (
                    body["thinking"]["type"] == "adaptive"
                    and body["output_config"]["effort"] == level
                )
                assert body["max_tokens"] > 0
                if i == 1:
                    assert (
                        body["messages"][0]["content"][1]["source"]["media_type"]
                        == "image/png"
                    )
            else:
                assert headers["x-goog-api-key"] == KEY
                thinking = body["generationConfig"]["thinkingConfig"]
                if "2.5" in model:
                    assert (
                        thinking["thinkingBudget"] >= 128
                        and "thinkingLevel" not in thinking
                    )
                else:
                    assert thinking == {"thinkingLevel": "MINIMAL"}
                if i == 1:
                    assert (
                        body["contents"][0]["parts"][1]["inlineData"]["mimeType"]
                        == "image/png"
                    )
                    assert (
                        body["generationConfig"]["responseMimeType"]
                        == "application/json"
                    )
        asyncio.run(verify_event_failures(server, kind))
        server.mode = "partial"
        server.answer = "test ok"
        assert not http.post(AI + "/test").json()["success"]
        server.mode = "normal"
        for server.answer in ("", "error"):
            failed = http.post(AI + "/test").json()
            assert not failed["success"] and KEY not in failed["message"]
        assert http.post(AI, json={**config, "reasoning_effort": None}).is_success
        server.answer = "ok"
        assert http.post(AI + "/test").json()["success"]
        assert (
            not {"reasoning", "reasoning_effort", "thinking", "output_config"}
            & calls[-1][2].keys()
        )
        assert "thinkingConfig" not in calls[-1][2].get("generationConfig", {})
        receipt[kind + "/" + model] = {
            "path": path,
            "effort": level,
            "requests": len(calls) - start,
        }
    for invalid in (
        {"api_type": "unknown"},
        {"api_type": "gemini_contents", "reasoning_effort": "max"},
    ):
        assert http.post(AI, json={**legacy, **invalid}).status_code in (400, 422)
    assert http.post(AI, json={"base_url": "https://other.invalid"}).status_code == 400
    from tg_signer.ai_tools import AITools, OpenAIConfigManager

    manager = OpenAIConfigManager(data)
    subprocess.run(
        [sys.executable, "-m", "tg_signer", "--workdir", data, "llm-config"],
        input=f"anthropic_messages\n{KEY}\n{base}/v1\n\nlow\n",
        text=True,
        check=True,
        cwd=ROOT,
    )

    async def cli_reply():
        tools = AITools(manager.load_config())
        try:
            assert str(tools.client.base_url).startswith(base + "/")
            assert await tools.get_reply("test", "answer") == "ok"
        finally:
            await tools.close()

    asyncio.run(cli_reply())
    assert (
        calls[-1][0] == "/proxy/v1/messages"
        and calls[-1][2]["output_config"]["effort"] == "low"
    )
    manager.get_config_file().write_text(json.dumps({"api_key": KEY, "base_url": None}))
    asyncio.run(cli_reply())
    assert calls[-1][0] == "/proxy/cli-only/chat/completions"
    manager.save_config(KEY, base + "/explicit")
    asyncio.run(cli_reply())
    assert calls[-1][0] == "/proxy/explicit/chat/completions"

    # Saved panel configurations with no URL must never borrow the CLI gateway.
    assert http.post(AI, json={"api_key": KEY}).is_success
    from backend.services.sign_task_runtime import BackendUserSigner

    web = AITools(BackendUserSigner._load_backend_ai_config())
    try:
        assert str(web.client.base_url).rstrip("/") == "https://api.openai.com/v1"
    finally:
        asyncio.run(web.close())
    os.environ.update(OPENAI_API_KEY=KEY, OPENAI_BASE_URL=base + "/v1")
    for sdk_type in ("openai", "azure"):
        os.environ["OPENAI_API_TYPE"] = sdk_type
        asyncio.run(cli_reply())
        assert calls[-1][0] == "/proxy/v1/chat/completions"
    os.environ["OPENAI_API_TYPE"] = "anthropic_messages"
    asyncio.run(cli_reply())
    assert calls[-1][0] == "/proxy/v1/messages"
    os.environ.update(
        TG_AI_API_TYPE="openai_responses",
        OPENAI_REASONING_EFFORT="low",
    )
    asyncio.run(cli_reply())
    assert (
        calls[-1][0] == "/proxy/v1/responses"
        and calls[-1][2]["reasoning"]["effort"] == "low"
    )
    return {
        "interfaces": receipt,
        "legacy": True,
        "cli": True,
        "cli_gateway_and_web_isolation": True,
        "sdk_environment_compatibility": True,
        "partial_outputs_rejected": True,
        "commentary_filtered": True,
        "event_errors_redacted": True,
        "backup": True,
        "invalid_config_rejected": True,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    with (
        tempfile.TemporaryDirectory() as data,
        ThreadingHTTPServer(("127.0.0.1", 0), Provider) as server,
    ):
        for name in list(os.environ):
            if name.startswith("OPENAI_") or name == "TG_AI_API_TYPE":
                del os.environ[name]
        os.environ.update(
            APP_DATA_DIR=data,
            APP_DATABASE_URL=f"sqlite:///{data}/ai.db",
            APP_SECRET_KEY="isolated-ai-interface-e2e-secret",
            ADMIN_PASSWORD="Interfaces123!",
            NO_PROXY="127.0.0.1",
        )
        from backend.main import app

        Thread(target=server.serve_forever, daemon=True).start()
        try:
            with TestClient(app) as http:
                result = verify(http, server, data)
        finally:
            server.shutdown()
        args.output.mkdir(parents=True, exist_ok=True)
        (args.output / "ai-interfaces.json").write_text(
            json.dumps(result, indent=2) + "\n"
        )
