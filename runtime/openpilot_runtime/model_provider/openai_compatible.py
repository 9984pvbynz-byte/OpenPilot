"""A bounded Chat Completions transport, not a verified provider integration.

Protocol references actually read during implementation:
https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create
https://developers.openai.com/api/reference/resources/models/methods/list

Only configured endpoints are contacted. Standard-library HTTP deliberately does
not consult proxy settings, follow redirects, retry, or execute returned tools.
"""

from __future__ import annotations

from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
import http.client
import json
import math
import re
import socket
import ssl
from threading import Event, Lock, Timer
from time import monotonic
from typing import Any
from urllib.parse import urlsplit

from .contracts import ChannelConfig, GenerationRequest, GenerationResult, ModelProviderError, validated_base_url

MAX_RESPONSE_BYTES = 1024 * 1024
_MAX_REQUEST_BYTES = 2 * 1024 * 1024
_FUNCTION_NAME = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_SUPPORTED = frozenset(("text_generation", "tool_calling", "structured_output"))


def _failure(code: str, message: str) -> ModelProviderError:
    return ModelProviderError(code, message)


def _json_loads(value: str | bytes) -> Any:
    def reject_constant(_value: str) -> None:
        raise ValueError()

    def finite_float(number: str) -> float:
        parsed = float(number)
        if not math.isfinite(parsed):
            raise ValueError()
        return parsed

    return json.loads(value, parse_constant=reject_constant, parse_float=finite_float)


def _valid_text(value: Any, *, maximum: int, empty: bool = False) -> bool:
    return isinstance(value, str) and (empty or bool(value.strip())) and len(value) <= maximum and "\0" not in value and not any(
        0xD800 <= ord(character) <= 0xDFFF for character in value
    )


def _assert_no_credential(value: Any, api_key: str | None) -> None:
    if not api_key:
        return
    pending = [value]
    while pending:
        current = pending.pop()
        if isinstance(current, str) and api_key in current:
            raise _failure("SENSITIVE_PROVIDER_RESPONSE", "The provider response contained a credential and was withheld.")
        if isinstance(current, dict):
            pending.extend(current.keys())
            pending.extend(current.values())
        elif isinstance(current, list):
            pending.extend(current)


def _retry_after(value: str | None) -> float | None:
    if value is None or len(value) > 128:
        return None
    try:
        seconds = float(value)
    except ValueError:
        try:
            when = parsedate_to_datetime(value)
            if when.tzinfo is None:
                return None
            seconds = max(0.0, (when - datetime.now(UTC)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return None
    return seconds if math.isfinite(seconds) and 0 <= seconds <= 86_400 else None


class OpenAICompatibleAdapter:
    """Implemented protocol candidate; individual channels remain unverified."""

    def generate(self, channel: ChannelConfig, request: GenerationRequest, api_key: str | None = None) -> GenerationResult:
        if not set(request.effective_required_capabilities()) <= _SUPPORTED:
            raise _failure("CAPABILITY_NOT_SUPPORTED", "This adapter does not implement the requested capability.")
        names = self._tool_names(request.tools)
        payload: dict[str, Any] = {
            "model": channel.model_id,
            "messages": [message.model_dump() for message in request.messages],
            "max_completion_tokens": request.max_output_tokens,
            "stream": False,
            "n": 1,
        }
        if request.tools:
            payload["tools"] = request.tools
        if request.output_schema is not None:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "openpilot_output", "schema": request.output_schema, "strict": True},
            }
        body = self._exchange(channel, "/chat/completions", "POST", api_key, request.timeout_ms, payload)
        result = self._generation_result(body, names, request.output_schema is not None)
        _assert_no_credential(result.model_dump(), api_key)
        return result

    def list_models(self, channel: ChannelConfig, api_key: str | None = None, timeout_ms: int = 30_000) -> list[dict[str, str]]:
        body = self._exchange(channel, "/models", "GET", api_key, timeout_ms)
        if not isinstance(body, dict) or body.get("object") != "list" or not isinstance(body.get("data"), list) or len(body["data"]) > 2048:
            raise _failure("INVALID_PROVIDER_RESPONSE", "The provider returned an unexpected model list.")
        result = []
        seen = set()
        for model in body["data"]:
            if not isinstance(model, dict) or not _valid_text(model.get("id"), maximum=200) or any(ord(item) < 32 or ord(item) == 127 for item in model["id"]) or model["id"] in seen:
                raise _failure("INVALID_PROVIDER_RESPONSE", "The provider returned an unexpected model list.")
            seen.add(model["id"])
            result.append({"id": model["id"]})
        _assert_no_credential(result, api_key)
        return result

    @staticmethod
    def _tool_names(tools: list[dict[str, Any]] | None) -> set[str]:
        names: set[str] = set()
        for tool in tools or []:
            function = tool.get("function")
            if tool.get("type") != "function" or set(tool) != {"type", "function"} or not isinstance(function, dict):
                raise _failure("INVALID_MODEL_REQUEST", "Only function tool definitions are supported.")
            name = function.get("name")
            if not isinstance(name, str) or not _FUNCTION_NAME.fullmatch(name) or name in names or not set(function) <= {"name", "description", "parameters", "strict"}:
                raise _failure("INVALID_MODEL_REQUEST", "The function tool definition is invalid.")
            if "parameters" in function and not isinstance(function["parameters"], dict) or "description" in function and not _valid_text(function["description"], maximum=8192, empty=True) or "strict" in function and type(function["strict"]) is not bool:
                raise _failure("INVALID_MODEL_REQUEST", "The function tool definition is invalid.")
            names.add(name)
        return names

    @staticmethod
    def _generation_result(body: Any, requested_tools: set[str], structured: bool) -> GenerationResult:
        invalid = lambda: _failure("INVALID_PROVIDER_RESPONSE", "The provider returned an unexpected completion.")
        if not isinstance(body, dict) or "model" in body and not _valid_text(body["model"], maximum=512):
            raise invalid()
        choices = body.get("choices")
        if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
            raise invalid()
        choice = choices[0]
        if "index" in choice and (type(choice["index"]) is not int or choice["index"] != 0):
            raise invalid()
        message = choice.get("message")
        if not isinstance(message, dict) or message.get("role") != "assistant":
            raise invalid()
        text, refusal = message.get("content"), message.get("refusal")
        if refusal is not None and not _valid_text(refusal, maximum=MAX_RESPONSE_BYTES, empty=True):
            raise invalid()
        if refusal:
            raise _failure("PROVIDER_REFUSAL", "The provider declined the generation request.")
        if text is not None and not _valid_text(text, maximum=MAX_RESPONSE_BYTES, empty=True):
            raise invalid()
        tool_calls = message.get("tool_calls")
        if tool_calls is None:
            tool_calls = []
        if not isinstance(tool_calls, list) or len(tool_calls) > 128:
            raise invalid()
        normalized_calls, seen = [], set()
        for tool in tool_calls:
            if not isinstance(tool, dict) or tool.get("type") != "function" or not _valid_text(tool.get("id"), maximum=256) or tool["id"] in seen:
                raise invalid()
            function = tool.get("function")
            if not isinstance(function, dict) or not isinstance(function.get("name"), str) or function["name"] not in requested_tools or not _valid_text(function.get("arguments"), maximum=MAX_RESPONSE_BYTES):
                raise invalid()
            try:
                arguments = _json_loads(function["arguments"])
                if not isinstance(arguments, dict):
                    raise ValueError()
            except (ValueError, TypeError, RecursionError):
                raise invalid() from None
            seen.add(tool["id"])
            normalized_calls.append({"id": tool["id"], "type": "function", "function": {
                "name": function["name"], "arguments": function["arguments"],
            }})
        if not (isinstance(text, str) and text.strip()) and not normalized_calls:
            raise _failure("EMPTY_PROVIDER_RESPONSE", "The provider returned no generated text or tool calls.")
        if structured and text:
            try:
                if not isinstance(_json_loads(text), dict):
                    raise ValueError()
            except (ValueError, TypeError, RecursionError):
                raise _failure("INVALID_PROVIDER_RESPONSE", "The provider did not return the requested JSON output.") from None
        usage = body.get("usage")
        normalized_usage = None
        if usage is not None:
            if not isinstance(usage, dict) or not all(type(usage.get(key)) is int and 0 <= usage[key] <= 2**53 - 1 for key in ("prompt_tokens", "completion_tokens", "total_tokens")):
                raise invalid()
            normalized_usage = {key: usage[key] for key in ("prompt_tokens", "completion_tokens", "total_tokens")}
        finish_reason = choice.get("finish_reason")
        if finish_reason is not None and not _valid_text(finish_reason, maximum=64):
            raise invalid()
        return GenerationResult(text=text or "", tool_calls=normalized_calls, usage=normalized_usage, finish_reason=finish_reason)

    @staticmethod
    def _exchange(
        channel: ChannelConfig, endpoint: str, method: str, api_key: str | None,
        timeout_ms: int, payload: dict[str, Any] | None = None,
    ) -> Any:
        if channel.provider_id != "openai-compatible":
            raise _failure("PROVIDER_NOT_IMPLEMENTED", "This provider does not have an implemented adapter.")
        if type(timeout_ms) is not int or not 100 <= timeout_ms <= 120_000:
            raise _failure("INVALID_MODEL_REQUEST", "The model request timeout is invalid.")
        try:
            parts = urlsplit(validated_base_url(channel.base_url))
        except ValueError:
            raise _failure("INVALID_BASE_URL", "The configured provider endpoint is invalid.") from None
        headers = {"Accept": "application/json", "Accept-Encoding": "identity"}
        if api_key is not None:
            if not isinstance(api_key, str) or not 1 <= len(api_key) <= 8192 or any(not 0x21 <= ord(character) <= 0x7E for character in api_key):
                raise _failure("INVALID_CREDENTIAL", "The configured credential cannot be used as a bearer token.")
            headers["Authorization"] = f"Bearer {api_key}"
        try:
            raw = None if payload is None else json.dumps(payload, ensure_ascii=True, allow_nan=False).encode("ascii")
            if raw is not None and len(raw) > _MAX_REQUEST_BYTES:
                raise ValueError()
        except (ValueError, TypeError, RecursionError):
            raise _failure("INVALID_MODEL_REQUEST", "The model request is not bounded, finite JSON.") from None
        if raw is not None:
            headers["Content-Type"] = "application/json"
        host = "127.0.0.1" if parts.scheme == "http" and parts.hostname == "localhost" else parts.hostname
        headers["Host"] = parts.netloc
        connection: http.client.HTTPConnection
        if parts.scheme == "https":
            connection = http.client.HTTPSConnection(host, parts.port, timeout=timeout_ms / 1000, context=ssl.create_default_context())
        else:
            connection = http.client.HTTPConnection(host, parts.port, timeout=timeout_ms / 1000)
        deadline = monotonic() + timeout_ms / 1000
        expired, lock, sockets = Event(), Lock(), []

        def interrupt() -> None:
            expired.set()
            with lock:
                for active in sockets:
                    try:
                        active.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
                    active.close()

        def remaining() -> float:
            seconds = deadline - monotonic()
            if expired.is_set() or seconds <= 0:
                raise TimeoutError()
            return seconds

        timer = Timer(timeout_ms / 1000, interrupt)
        timer.daemon = True
        timer.start()
        try:
            connection.connect()
            with lock:
                if connection.sock is not None:
                    sockets.append(connection.sock)
                remaining()
            # No implicit reconnect if the deadline watchdog closed this socket.
            connection.auto_open = 0
            connection.sock.settimeout(remaining())
            connection.request(method, parts.path.rstrip("/") + endpoint, body=raw, headers=headers)
            connection.sock.settimeout(remaining())
            with connection.getresponse() as response:
                remaining()
                if 300 <= response.status < 400:
                    raise _failure("PROVIDER_REDIRECT_REFUSED", "The provider returned a redirect; no redirected request was made.")
                if response.status == 401:
                    raise _failure("PROVIDER_AUTH_FAILED", "The provider rejected the configured credential.")
                if response.status == 403:
                    raise _failure("PROVIDER_ACCESS_DENIED", "The provider denied access to this request.")
                if response.status == 429:
                    raise ModelProviderError("PROVIDER_RATE_LIMITED", "The provider rate limited the request; it was not retried.", _retry_after(response.getheader("Retry-After")))
                if not 200 <= response.status < 300:
                    raise _failure("PROVIDER_HTTP_ERROR", "The provider returned an unsuccessful HTTP status.")
                if response.getheader("Content-Encoding", "identity").lower() != "identity":
                    raise _failure("INVALID_PROVIDER_RESPONSE", "The provider returned an unsupported content encoding.")
                length = response.getheader("Content-Length")
                if length is not None:
                    try:
                        if int(length) < 0 or int(length) > MAX_RESPONSE_BYTES:
                            raise ValueError()
                    except ValueError:
                        raise _failure("PROVIDER_RESPONSE_TOO_LARGE", "The provider response exceeded the permitted size.") from None
                chunks, size = [], 0
                while True:
                    remaining()
                    chunk = response.read(min(65_536, MAX_RESPONSE_BYTES + 1 - size))
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > MAX_RESPONSE_BYTES:
                        raise _failure("PROVIDER_RESPONSE_TOO_LARGE", "The provider response exceeded the permitted size.")
                    chunks.append(chunk)
                remaining()
            try:
                return _json_loads(b"".join(chunks))
            except (ValueError, TypeError, RecursionError):
                raise _failure("INVALID_PROVIDER_RESPONSE", "The provider returned invalid JSON.") from None
        except ModelProviderError:
            raise
        except ssl.SSLCertVerificationError:
            raise _failure("PROVIDER_TLS_FAILED", "The provider TLS certificate could not be verified.") from None
        except (OSError, http.client.HTTPException, ValueError):
            if expired.is_set() or monotonic() >= deadline:
                raise _failure("PROVIDER_TIMEOUT", "The provider request timed out; no automatic retry was made.") from None
            raise _failure("PROVIDER_NETWORK_ERROR", "The provider request could not be completed.") from None
        finally:
            timer.cancel()
            connection.close()
            with lock:
                for active in sockets:
                    active.close()
