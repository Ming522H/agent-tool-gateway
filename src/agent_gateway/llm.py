"""Small dependency-free OpenAI-compatible chat client with hard usage caps.

Only the non-streaming Chat Completions tool-calling subset needed by the
gateway experiments is implemented. The API key is never logged or included in
exceptions.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import time
from typing import Any, Mapping, Sequence
import urllib.error
import urllib.request


@dataclass(frozen=True)
class ModelUsage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0

    def __add__(self, other: "ModelUsage") -> "ModelUsage":
        return ModelUsage(
            prompt_tokens=self.prompt_tokens + other.prompt_tokens,
            completion_tokens=self.completion_tokens + other.completion_tokens,
            total_tokens=self.total_tokens + other.total_tokens,
        )

    def as_dict(self) -> dict[str, int]:
        return {
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
        }


@dataclass(frozen=True)
class ModelToolCall:
    id: str
    name: str
    arguments_json: str


@dataclass(frozen=True)
class ModelReply:
    content: str
    tool_calls: tuple[ModelToolCall, ...]
    usage: ModelUsage
    finish_reason: str | None
    assistant_message: Mapping[str, Any]


@dataclass
class UsageBudget:
    """Call-count and token limits for one experiment run.

    The budget is checked before every request. If a response pushes the
    accumulated tokens over the limit, no further request is sent.
    """

    max_model_calls: int = 80
    max_total_tokens: int = 250_000
    model_calls: int = 0
    usage: ModelUsage = field(default_factory=ModelUsage)

    def ensure_available(self) -> None:
        if self.model_calls >= self.max_model_calls:
            raise BudgetExceeded(
                f"model-call budget reached ({self.model_calls}/{self.max_model_calls})"
            )
        if self.usage.total_tokens >= self.max_total_tokens:
            raise BudgetExceeded(
                f"token budget reached ({self.usage.total_tokens}/{self.max_total_tokens})"
            )

    def record(self, usage: ModelUsage) -> None:
        self.model_calls += 1
        self.usage = self.usage + usage

    def exhausted(self) -> bool:
        return (
            self.model_calls >= self.max_model_calls
            or self.usage.total_tokens >= self.max_total_tokens
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "max_model_calls": self.max_model_calls,
            "max_total_tokens": self.max_total_tokens,
            "model_calls": self.model_calls,
            **self.usage.as_dict(),
        }


class LLMClientError(RuntimeError):
    """A model request failed; the message never includes credentials."""


class BudgetExceeded(LLMClientError):
    """The configured call-count or token budget would be exceeded."""


def _read_usage(payload: Mapping[str, Any]) -> ModelUsage:
    raw = payload.get("usage")
    if not isinstance(raw, Mapping):
        return ModelUsage()
    prompt = int(raw.get("prompt_tokens") or 0)
    completion = int(raw.get("completion_tokens") or 0)
    total = int(raw.get("total_tokens") or prompt + completion)
    return ModelUsage(prompt_tokens=prompt, completion_tokens=completion, total_tokens=total)


class OpenAICompatibleClient:
    """Minimal non-streaming client for OpenAI-compatible chat completions."""

    def __init__(
        self,
        api_key: str,
        model: str,
        base_url: str = "https://api.deepseek.com",
        temperature: float = 0.0,
        max_output_tokens: int = 600,
        timeout_seconds: float = 90.0,
        max_retries: int = 2,
        retry_backoff_seconds: float = 1.0,
        disable_thinking: bool = True,
        budget: UsageBudget | None = None,
    ) -> None:
        if not api_key or api_key == "replace_me":
            raise ValueError("A real API key is required (empty/placeholder key rejected).")
        if not base_url.lower().startswith(("https://", "http://")):
            raise ValueError("base_url must start with http:// or https://")
        self._api_key = api_key
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.temperature = temperature
        self.max_output_tokens = max_output_tokens
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries
        self.retry_backoff_seconds = retry_backoff_seconds
        self.disable_thinking = disable_thinking
        self.budget = budget or UsageBudget()

    def __repr__(self) -> str:
        return (
            f"OpenAICompatibleClient(model={self.model!r}, base_url={self.base_url!r}, "
            f"budget={self.budget.as_dict()!r})"
        )

    @property
    def chat_completions_url(self) -> str:
        return f"{self.base_url}/chat/completions"

    def _payload(
        self, messages: Sequence[Mapping[str, Any]], tools: Sequence[Mapping[str, Any]] | None
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": list(messages),
            "temperature": self.temperature,
            "max_tokens": self.max_output_tokens,
            "stream": False,
        }
        if self.disable_thinking:
            # DeepSeek's OpenAI-compatible endpoint enables thinking by default.
            # Non-thinking mode makes temperature meaningful for this controlled run.
            payload["thinking"] = {"type": "disabled"}
        if tools:
            payload["tools"] = list(tools)
            payload["tool_choice"] = "auto"
        return payload

    def _post_once(self, payload: Mapping[str, Any]) -> Mapping[str, Any]:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            self.chat_completions_url,
            data=data,
            method="POST",
            headers={
                "Authorization": f"Bearer {self._api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": "agent-tool-gateway/0.1",
            },
        )
        with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
            raw = response.read().decode("utf-8")
        result = json.loads(raw)
        if not isinstance(result, Mapping):
            raise LLMClientError("model response is not a JSON object")
        return result

    def chat(
        self,
        messages: Sequence[Mapping[str, Any]],
        tools: Sequence[Mapping[str, Any]] | None = None,
    ) -> ModelReply:
        """Request one assistant turn, retrying only transient failures."""

        self.budget.ensure_available()
        payload = self._payload(messages, tools)
        last_error: str | None = None
        for attempt in range(self.max_retries + 1):
            try:
                result = self._post_once(payload)
                break
            except urllib.error.HTTPError as exc:
                status = exc.code
                try:
                    body = exc.read().decode("utf-8", "replace")
                except Exception:
                    body = ""
                detail = body[:600].replace("\n", " ")
                last_error = f"HTTP {status}: {detail}"
                if status not in {408, 409, 429} and status < 500:
                    raise LLMClientError(last_error) from None
            except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
                reason = getattr(exc, "reason", exc)
                last_error = f"{type(exc).__name__}: {reason}"
            except json.JSONDecodeError as exc:
                raise LLMClientError(f"invalid JSON from model provider: {exc}") from None

            if attempt < self.max_retries:
                time.sleep(self.retry_backoff_seconds * (2**attempt))
        else:
            raise LLMClientError(last_error or "model request failed")

        choices = result.get("choices")
        if not isinstance(choices, list) or not choices:
            raise LLMClientError("model response contains no choices")
        first = choices[0] if isinstance(choices[0], Mapping) else {}
        raw_message = first.get("message") if isinstance(first, Mapping) else None
        if not isinstance(raw_message, Mapping):
            raise LLMClientError("model response contains no assistant message")

        content = raw_message.get("content")
        if content is None:
            content = ""
        if not isinstance(content, str):
            content = str(content)

        tool_calls: list[ModelToolCall] = []
        raw_tool_calls = raw_message.get("tool_calls") or []
        if not isinstance(raw_tool_calls, list):
            raise LLMClientError("assistant tool_calls is not a list")
        normalized_tool_calls: list[dict[str, Any]] = []
        for index, raw_call in enumerate(raw_tool_calls):
            if not isinstance(raw_call, Mapping):
                raise LLMClientError("malformed tool call in assistant message")
            function = raw_call.get("function")
            if not isinstance(function, Mapping):
                raise LLMClientError("tool call has no function object")
            name = function.get("name")
            arguments_json = function.get("arguments")
            if not isinstance(name, str) or not name:
                raise LLMClientError("tool call has no function name")
            if isinstance(arguments_json, Mapping):
                arguments_json = json.dumps(arguments_json, ensure_ascii=False)
            elif arguments_json is None or arguments_json == "":
                arguments_json = "{}"
            elif not isinstance(arguments_json, str):
                raise LLMClientError("tool call arguments are not JSON text")
            call_id = str(raw_call.get("id") or f"call_{index}")
            tool_calls.append(ModelToolCall(id=call_id, name=name, arguments_json=arguments_json))
            normalized_tool_calls.append(
                {
                    "id": call_id,
                    "type": "function",
                    "function": {"name": name, "arguments": arguments_json},
                }
            )

        usage = _read_usage(result)
        self.budget.record(usage)
        assistant_message: dict[str, Any] = {"role": "assistant", "content": content}
        if normalized_tool_calls:
            assistant_message["tool_calls"] = normalized_tool_calls
        finish_reason = first.get("finish_reason")
        return ModelReply(
            content=content,
            tool_calls=tuple(tool_calls),
            usage=usage,
            finish_reason=str(finish_reason) if finish_reason is not None else None,
            assistant_message=assistant_message,
        )
