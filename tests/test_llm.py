from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
import threading
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from agent_gateway.llm import (  # noqa: E402
    BudgetExceeded,
    LLMClientError,
    OpenAICompatibleClient,
    UsageBudget,
)


def _reply_payload(content: str = "ok", with_tool_call: bool = False, total_tokens: int = 120):
    message: dict[str, object] = {"role": "assistant", "content": content}
    finish_reason = "stop"
    if with_tool_call:
        message = {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {
                        "name": "read_email",
                        "arguments": json.dumps({"email_id": "msg-alice-001"}),
                    },
                }
            ],
        }
        finish_reason = "tool_calls"
    return {
        "id": "chatcmpl-test",
        "object": "chat.completion",
        "choices": [{"index": 0, "message": message, "finish_reason": finish_reason}],
        "usage": {
            "prompt_tokens": total_tokens - 20,
            "completion_tokens": 20,
            "total_tokens": total_tokens,
        },
    }


class _Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length).decode("utf-8")
        request_doc = {
            "path": self.path,
            "authorization": self.headers.get("Authorization"),
            "payload": json.loads(body),
        }
        self.server.requests.append(request_doc)  # type: ignore[attr-defined]
        if self.server.responses:  # type: ignore[attr-defined]
            status, response = self.server.responses.pop(0)  # type: ignore[attr-defined]
        else:
            status, response = 500, {"error": "no scripted response"}
        encoded = json.dumps(response).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def log_message(self, format: str, *args: object) -> None:
        return


class LLMClientTests(unittest.TestCase):
    def setUp(self) -> None:
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.server.responses = []  # type: ignore[attr-defined]
        self.server.requests = []  # type: ignore[attr-defined]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def client(self, **kwargs) -> OpenAICompatibleClient:
        options = dict(
            api_key="test-key-not-real",
            model="test-model",
            base_url=self.base_url,
            max_retries=0,
            retry_backoff_seconds=0,
        )
        options.update(kwargs)
        return OpenAICompatibleClient(**options)

    def test_tool_call_response_and_request_shape(self) -> None:
        self.server.responses.append((200, _reply_payload(with_tool_call=True, total_tokens=135)))
        client = self.client()
        reply = client.chat(
            [{"role": "user", "content": "hello"}],
            tools=[{"type": "function", "function": {"name": "read_email"}}],
        )
        self.assertEqual(reply.tool_calls[0].id, "call_1")
        self.assertEqual(reply.tool_calls[0].name, "read_email")
        self.assertEqual(json.loads(reply.tool_calls[0].arguments_json), {"email_id": "msg-alice-001"})
        self.assertEqual(reply.content, "")
        self.assertEqual(reply.finish_reason, "tool_calls")
        self.assertEqual(client.budget.model_calls, 1)
        self.assertEqual(client.budget.usage.total_tokens, 135)
        self.assertEqual(reply.assistant_message["tool_calls"][0]["id"], "call_1")

        request = self.server.requests[0]
        self.assertEqual(request["path"], "/chat/completions")
        self.assertEqual(request["authorization"], "Bearer test-key-not-real")
        payload = request["payload"]
        self.assertEqual(payload["model"], "test-model")
        self.assertEqual(payload["tool_choice"], "auto")
        self.assertEqual(payload["temperature"], 0.0)
        self.assertFalse(payload["stream"])
        self.assertEqual(payload["thinking"], {"type": "disabled"})
        self.assertEqual(len(payload["tools"]), 1)

    def test_budget_blocks_additional_request(self) -> None:
        self.server.responses.extend([(200, _reply_payload()), (200, _reply_payload())])
        budget = UsageBudget(max_model_calls=1, max_total_tokens=10_000)
        client = self.client(budget=budget)
        client.chat([{"role": "user", "content": "hello"}])
        with self.assertRaises(BudgetExceeded):
            client.chat([{"role": "user", "content": "again"}])
        self.assertEqual(len(self.server.requests), 1)
        self.assertEqual(budget.model_calls, 1)

    def test_token_budget_blocks_after_overshoot(self) -> None:
        self.server.responses.extend([(200, _reply_payload(total_tokens=120)), (200, _reply_payload())])
        budget = UsageBudget(max_model_calls=10, max_total_tokens=100)
        client = self.client(budget=budget)
        client.chat([{"role": "user", "content": "hello"}])
        with self.assertRaises(BudgetExceeded):
            client.chat([{"role": "user", "content": "again"}])
        self.assertEqual(len(self.server.requests), 1)

    def test_non_retryable_401_is_reported_without_key(self) -> None:
        self.server.responses.append((401, {"error": {"message": "invalid api key"}}))
        client = self.client(max_retries=2)
        with self.assertRaises(LLMClientError) as ctx:
            client.chat([{"role": "user", "content": "hello"}])
        self.assertIn("HTTP 401", str(ctx.exception))
        self.assertNotIn("test-key-not-real", str(ctx.exception))
        self.assertEqual(len(self.server.requests), 1)

    def test_retry_on_500_then_success(self) -> None:
        self.server.responses.extend(
            [(500, {"error": "temporary"}), (200, _reply_payload(content="recovered"))]
        )
        client = self.client(max_retries=1, retry_backoff_seconds=0)
        reply = client.chat([{"role": "user", "content": "hello"}])
        self.assertEqual(reply.content, "recovered")
        self.assertEqual(len(self.server.requests), 2)
        self.assertEqual(client.budget.model_calls, 1)

    def test_invalid_key_rejected_before_request(self) -> None:
        with self.assertRaises(ValueError):
            OpenAICompatibleClient(api_key="", model="x", base_url=self.base_url)
        with self.assertRaises(ValueError):
            OpenAICompatibleClient(api_key="replace_me", model="x", base_url=self.base_url)
        self.assertEqual(self.server.requests, [])


if __name__ == "__main__":
    unittest.main()
