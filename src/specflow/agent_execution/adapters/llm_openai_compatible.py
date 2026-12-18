from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx
from jsonschema import Draft202012Validator
from pydantic import BaseModel, ConfigDict, Field

from ..application.llm_contracts import LlmRequest, LlmResponse, LlmUsage
from ..application.llm_errors import (
    LlmAuthenticationError,
    LlmContextTooLargeError,
    LlmInvalidResponseError,
    LlmNetworkError,
    LlmProviderError,
    LlmRateLimitError,
    LlmStructuredOutputError,
    LlmTimeoutError,
)
from ..application.ports import LlmGateway

StructuredOutputMode = Literal["json_schema", "json_object", "none"]


class _LlmHttpConfig(BaseModel):
    """Configuration sérialisable d'un endpoint OpenAI-compatible (sans secret dans le schéma public)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    base_url: str = Field(min_length=1, max_length=500)
    model: str = Field(min_length=1, max_length=128)
    provider_name: str = Field(default="openai_compatible", min_length=1, max_length=128)
    chat_completions_path: str = Field(default="/chat/completions", min_length=1, max_length=200)
    structured_output_mode: StructuredOutputMode = "json_schema"
    max_tokens_field: Literal["max_tokens", "max_completion_tokens"] = "max_tokens"


@dataclass(frozen=True, slots=True)
class OpenAICompatibleLlmConfig:
    base_url: str
    model: str
    api_key: str = field(repr=False)
    provider_name: str = "openai_compatible"
    chat_completions_path: str = "/chat/completions"
    structured_output_mode: StructuredOutputMode = "json_schema"
    max_tokens_field: Literal["max_tokens", "max_completion_tokens"] = "max_tokens"
    input_cost_per_million_tokens: float | None = None
    output_cost_per_million_tokens: float | None = None

    def __post_init__(self) -> None:
        validated = _LlmHttpConfig(
            base_url=self.base_url,
            model=self.model,
            provider_name=self.provider_name,
            chat_completions_path=self.chat_completions_path,
            structured_output_mode=self.structured_output_mode,
            max_tokens_field=self.max_tokens_field,
        )
        if not self.api_key or not self.api_key.strip():
            raise ValueError("LLM API key is required")
        if not validated.base_url.strip() or not validated.model.strip():
            raise ValueError("LLM base_url and model are required")
        if self.input_cost_per_million_tokens is not None and self.input_cost_per_million_tokens < 0:
            raise ValueError("input cost price must be non-negative")
        if self.output_cost_per_million_tokens is not None and self.output_cost_per_million_tokens < 0:
            raise ValueError("output cost price must be non-negative")


class OpenAICompatibleLlmAdapter(LlmGateway):
    """Adaptateur HTTP OpenAI-compatible (chat completions + JSON schema).

    Aucun SDK fournisseur n'est requis ; l'URL de base, la clé et le modèle sont fournis par la
    configuration. Les secrets ne sont jamais inclus dans les exceptions, logs ou traces.
    """

    def __init__(
        self,
        config: OpenAICompatibleLlmConfig,
        *,
        timeout_seconds: float = 30.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        self._config = config
        self._timeout_seconds = timeout_seconds
        self._transport = transport

    @property
    def provider(self) -> str:
        return self._config.provider_name

    @property
    def model(self) -> str:
        return self._config.model

    def complete(self, request: LlmRequest) -> LlmResponse:
        started = time.perf_counter()
        payload = self._build_payload(request)
        headers = {
            "Authorization": f"Bearer {self._config.api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        url = f"{self._config.base_url.rstrip('/')}/{self._config.chat_completions_path.lstrip('/')}"
        try:
            with httpx.Client(timeout=self._timeout_seconds, transport=self._transport) as client:
                http_response = client.post(url, json=payload, headers=headers)
        except httpx.TimeoutException as exc:
            raise LlmTimeoutError("LLM provider request timed out") from exc
        except httpx.NetworkError as exc:
            raise LlmNetworkError("LLM provider network error") from exc
        except httpx.HTTPError as exc:
            raise LlmNetworkError("LLM provider transport error") from exc
        latency_ms = round((time.perf_counter() - started) * 1000.0, 3)
        self._raise_for_status(http_response)
        try:
            body = http_response.json()
        except (ValueError, json.JSONDecodeError) as exc:
            raise LlmInvalidResponseError("LLM provider response is not valid JSON") from exc
        if not isinstance(body, dict):
            raise LlmInvalidResponseError("LLM provider response body must be an object")
        choice = self._first_choice(body)
        content = self._extract_content(choice)
        finish_reason = choice.get("finish_reason")
        finish_reason_str = str(finish_reason) if finish_reason is not None else None
        usage = self._parse_usage(body)
        structured_output: dict[str, Any] | None = None
        if request.response_schema is not None:
            if finish_reason_str == "length":
                raise LlmStructuredOutputError("structured output was truncated by the provider")
            try:
                parsed = json.loads(content)
            except (json.JSONDecodeError, TypeError) as exc:
                raise LlmStructuredOutputError("structured output is not valid JSON") from exc
            if not isinstance(parsed, dict):
                raise LlmStructuredOutputError("structured output must be a JSON object")
            self._validate_schema(parsed, request.response_schema)
            structured_output = parsed
        request_id_raw = http_response.headers.get("x-request-id") or body.get("id")
        request_id = str(request_id_raw) if isinstance(request_id_raw, str) and request_id_raw else None
        model = body.get("model")
        response_model = str(model) if isinstance(model, str) and model else (request.model or self.model)
        return LlmResponse(
            text=content,
            structured_output=structured_output,
            provider=self.provider,
            model=response_model,
            usage=usage,
            finish_reason=finish_reason_str,
            request_id=request_id,
            latency_ms=latency_ms,
            attempts=1,
        )

    def _build_payload(self, request: LlmRequest) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": request.model or self._config.model,
            "messages": [{"role": message.role.value, "content": message.content} for message in request.messages],
            "temperature": request.temperature,
            self._config.max_tokens_field: request.max_output_tokens,
            "stream": False,
        }
        if request.response_schema is not None and self._config.structured_output_mode != "none":
            if self._config.structured_output_mode == "json_schema":
                payload["response_format"] = {
                    "type": "json_schema",
                    "json_schema": {
                        "name": request.schema_name or "agent_output",
                        "strict": True,
                        "schema": request.response_schema,
                    },
                }
            else:
                payload["response_format"] = {"type": "json_object"}
        return payload

    @staticmethod
    def _raise_for_status(response: httpx.Response) -> None:
        status = response.status_code
        if 200 <= status < 300:
            return
        if status in (401, 403):
            raise LlmAuthenticationError("LLM provider authentication failed", status_code=status)
        if status == 429:
            raise LlmRateLimitError("LLM provider rate limit reached", status_code=status)
        if status == 408:
            raise LlmTimeoutError("LLM provider request timeout", status_code=status)
        if status == 400:
            error_text = ""
            try:
                payload = response.json()
                if isinstance(payload, dict):
                    error = payload.get("error")
                    if isinstance(error, dict):
                        for key in ("code", "type", "message"):
                            value = error.get(key)
                            if isinstance(value, str):
                                error_text += f" {value.lower()}"
            except ValueError:
                error_text = ""
            if any(
                token in error_text
                for token in (
                    "context_length_exceeded",
                    "context length",
                    "maximum context",
                    "too many tokens",
                    "prompt is too long",
                )
            ):
                raise LlmContextTooLargeError("LLM prompt exceeds provider context window", status_code=status)
            raise LlmProviderError("LLM provider rejected the request", retryable=False, status_code=status)
        if status >= 500:
            raise LlmProviderError("LLM provider server error", retryable=True, status_code=status)
        raise LlmProviderError("LLM provider request failed", retryable=False, status_code=status)

    @staticmethod
    def _first_choice(body: dict[str, Any]) -> dict[str, Any]:
        choices = body.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise LlmInvalidResponseError("LLM provider response has no choice")
        return choices[0]

    @staticmethod
    def _extract_content(choice: dict[str, Any]) -> str:
        message = choice.get("message")
        if not isinstance(message, dict):
            raise LlmInvalidResponseError("LLM provider choice has no message")
        content = message.get("content")
        if isinstance(content, str):
            text = content
        elif isinstance(content, list):
            parts: list[str] = []
            for part in content:
                if isinstance(part, dict) and isinstance(part.get("text"), str):
                    parts.append(str(part["text"]))
            text = "".join(parts)
        else:
            text = ""
        if not text.strip():
            raise LlmInvalidResponseError("LLM provider returned empty content")
        return text

    def _parse_usage(self, body: dict[str, Any]) -> LlmUsage:
        raw_usage = body.get("usage")
        if not isinstance(raw_usage, dict):
            return LlmUsage()
        prompt_tokens = max(0, int(raw_usage.get("prompt_tokens") or 0))
        completion_tokens = max(0, int(raw_usage.get("completion_tokens") or 0))
        total_raw = raw_usage.get("total_tokens")
        total_tokens = max(0, int(total_raw)) if isinstance(total_raw, int) else prompt_tokens + completion_tokens
        cost: float | None = None
        if (
            self._config.input_cost_per_million_tokens is not None
            and self._config.output_cost_per_million_tokens is not None
        ):
            cost = round(
                prompt_tokens / 1_000_000 * self._config.input_cost_per_million_tokens
                + completion_tokens / 1_000_000 * self._config.output_cost_per_million_tokens,
                8,
            )
        return LlmUsage(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            estimated_cost_usd=cost,
        )

    @staticmethod
    def _validate_schema(parsed: dict[str, Any], schema: dict[str, Any]) -> None:
        try:
            validator = Draft202012Validator(schema)
        except Exception as exc:  # pragma: no cover - local schema errors should not happen
            raise LlmProviderError("invalid local response schema", retryable=False) from exc
        first_error = next(iter(validator.iter_errors(parsed)), None)
        if first_error is not None:
            path = ".".join(str(part) for part in first_error.absolute_path) or "$"
            raise LlmStructuredOutputError(f"structured output does not match schema at {path}")
