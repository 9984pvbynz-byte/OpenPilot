"""Versioned settings endpoints; credentials have a write-only public surface."""

import asyncio
import json
import logging
import math
import re
from collections.abc import Callable
from threading import Thread
from typing import Annotated, Any, Literal
from uuid import uuid4

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints, ValidationError
from starlette.responses import JSONResponse

from .model_provider.contracts import (
    MODEL_ROLES, ChannelCreate, ChannelUpdate, GenerationRequest, Message, ModelAdapter,
    ModelProviderError, ProviderId, RoutingConfig,
)
from .model_provider.credentials import WindowsCredentialManager
from .model_provider.openai_compatible import OpenAICompatibleAdapter
from .model_provider.service import ModelProviderService
from .model_provider.storage import ModelStore, default_data_path
from .model_worker import ModelWorker

LOGGER = logging.getLogger(__name__)
PREFIX = "/v1/models/"
SUFFIXES = (
    "providers/list", "channels/list", "channels/create", "channels/update", "channels/delete",
    "channels/test", "models/list", "routing/get", "routing/default", "routing/role", "routing/task",
    "credentials/set", "credentials/delete", "credentials/status",
)
MODEL_PATHS = frozenset(PREFIX + suffix for suffix in SUFFIXES)
MAX_REQUEST_BYTES = 65_536
UUID_PATTERN = r"^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$"
UUIDText = Annotated[str, StringConstraints(pattern=UUID_PATTERN, min_length=36, max_length=36)]
TaskType = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{0,63}$")]
ERROR_MESSAGES = {
    "UNAUTHORIZED": "Unauthorized.",
    "INVALID_REQUEST": "Model request parameters are invalid.",
    "INVALID_BASE_URL": "This model endpoint is not trusted on this machine.",
    "PAYLOAD_TOO_LARGE": "Model request is too large.",
    "CHANNEL_NOT_FOUND": "The configured model channel does not exist.",
    "CHANNEL_DISABLED": "The configured model channel is disabled.",
    "PROVIDER_NOT_IMPLEMENTED": "This provider adapter has not been implemented.",
    "MODEL_TIMEOUT": "The model request timed out. It will not be automatically retried.",
    "MODEL_BUSY": "The model request limit has been reached.",
    "MODEL_JSON_INVALID": "The model did not return the expected JSON test result.",
    "MODEL_STOPPING": "Model services are stopping.",
    "MODEL_UNAUTHORIZED": "The model service rejected the credentials.",
    "MODEL_RATE_LIMITED": "The model service rate limit was reached. No retry was sent.",
    "CREDENTIAL_REBIND_BLOCKED": "Remove the credential before changing the provider endpoint.",
    "CREDENTIAL_NOT_FOUND": "The channel credential is missing from secure storage.",
    "CHANNEL_IN_USE": "Remove this channel's routing assignments before deleting it.",
    "ROUTE_NOT_CONFIGURED": "Configure a default model or select a model channel.",
    "MODEL_CAPABILITY_UNAVAILABLE": "The selected model channel has not declared the required capability.",
    "ADAPTER_CAPABILITY_UNSUPPORTED": "The selected adapter does not support the required capability.",
    "PROVIDER_RATE_LIMITED": "The model service rate limit was reached. No retry was sent.",
    "PROVIDER_TIMEOUT": "The model service timed out. No retry was sent.",
    "PROVIDER_AUTH_FAILED": "The model service rejected the credentials.",
    "PROVIDER_ACCESS_DENIED": "The model service denied access to this model.",
    "STORAGE_UNAVAILABLE": "Model configuration storage is unavailable.",
    "CREDENTIAL_COMPENSATION_FAILED": "Credential rollback could not be confirmed. Review the channel credential before continuing.",
}


class ModelRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    request_id: UUIDText


class CreateRequest(ModelRequest, ChannelCreate):
    pass


class ChannelRequest(ModelRequest):
    channel_id: UUIDText


class UpdateRequest(ChannelRequest):
    changes: ChannelUpdate


class ConnectionRequest(ChannelRequest):
    timeout_ms: Annotated[int, Field(ge=1000, le=120_000)] = 30_000


class TestRequest(ConnectionRequest):
    probe: Literal["text", "json"] = "text"


class DefaultRequest(ModelRequest):
    channel_id: UUIDText | None


class RoleRequest(DefaultRequest):
    role: Literal["main", "planning", "execution", "verification"]


class TaskRequest(DefaultRequest):
    task_type: TaskType


class CredentialRequest(ChannelRequest):
    api_key: SecretStr
    expected_provider_id: ProviderId | None = None
    expected_base_url: Annotated[str, Field(min_length=1, max_length=2048)] | None = None

    def binding(self) -> tuple[str, str] | None:
        if "expected_provider_id" not in self.model_fields_set and "expected_base_url" not in self.model_fields_set:
            return None  # Legacy authenticated callers don't use a native prompt.
        if self.expected_provider_id is None or self.expected_base_url is None:
            raise ModelProviderError("INVALID_REQUEST", "The endpoint binding is incomplete.")
        return self.expected_provider_id, self.expected_base_url


def model_error(request_id: str, status: int, code: str, retry_after: float | None = None) -> JSONResponse:
    safe_code = code if re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", code) else "MODEL_INTERNAL_ERROR"
    error: dict[str, Any] = {
        "code": safe_code,
        "message": ERROR_MESSAGES.get(safe_code, "The model provider request could not be completed."),
    }
    if isinstance(retry_after, (int, float)) and not isinstance(retry_after, bool) and math.isfinite(retry_after) and 0 <= retry_after <= 86_400:
        error["retry_after_seconds"] = retry_after
    return JSONResponse({"request_id": request_id, "status": "error", "data": None, "error": error}, status_code=status)


def _error_status(code: str) -> int:
    if code.endswith("NOT_FOUND"):
        return 404
    if code in ("MODEL_BUSY", "MODEL_STOPPING", "MODEL_UNAVAILABLE", "CREDENTIAL_STORE_UNAVAILABLE", "STORAGE_UNAVAILABLE"):
        return 503
    if code in ("MODEL_RATE_LIMITED", "RATE_LIMITED", "PROVIDER_RATE_LIMITED"):
        return 429
    if code in ("MODEL_TIMEOUT", "REQUEST_TIMEOUT", "PROVIDER_TIMEOUT"):
        return 504
    if code == "PROVIDER_NOT_IMPLEMENTED":
        return 501
    if "IN_USE" in code or code in ("CREDENTIAL_REBIND_BLOCKED", "ROUTING_CONFLICT"):
        return 409
    if code in ("MODEL_CAPABILITY_UNAVAILABLE", "ADAPTER_CAPABILITY_UNSUPPORTED", "ROUTE_NOT_CONFIGURED"):
        return 422
    return 422 if code.startswith(("INVALID_", "CAPABILITY_", "CHANNEL_", "MODEL_NOT_", "NO_DEFAULT", "CREDENTIAL_")) else 502


class ModelApi:
    """Own lazy persistence and a separate bounded I/O worker, never UIA state."""

    def __init__(self, service: ModelProviderService | None = None, adapter: ModelAdapter | None = None) -> None:
        self._service = service
        self._adapter = adapter
        self._worker = ModelWorker()
        self._closed = False
        self._adapter_registered = False
        # Service creation happens before dispatch, on the HTTP event loop.

    def service(self) -> ModelProviderService:
        if self._closed:
            raise ModelProviderError("MODEL_STOPPING", "Model services are stopping.")
        if self._service is None:
            self._service = ModelProviderService(ModelStore(default_data_path()), WindowsCredentialManager())
        if not self._adapter_registered:
            try:
                existing = self._service.registry.get_adapter("openai-compatible")
            except ModelProviderError as error:
                if error.code != "ADAPTER_NOT_REGISTERED":
                    raise
                self._service.registry.attach_adapter("openai-compatible", self._adapter or OpenAICompatibleAdapter())
            else:
                if self._adapter is not None and self._adapter is not existing:
                    raise ModelProviderError("ADAPTER_ALREADY_REGISTERED", "A different adapter is already registered.")
            self._adapter_registered = True
        return self._service

    def planner(self):
        from .agent.planner import ModelPlanner
        return ModelPlanner(self.service(), self._worker)

    def close(self, *, background: bool = False) -> None:
        self._closed = True
        active = self._worker.close()
        if self._service is not None:
            if active or background:
                # Native credential/storage calls can hold the store lock indefinitely.
                # Cleanup waits on that lock off the event loop and cannot hold up exit.
                Thread(target=self._service.close, name="model-cleanup", daemon=True).start()
            else:
                self._service.close()

    def _connection(self, service: ModelProviderService, data: ConnectionRequest) -> dict[str, Any]:
        # Only these fixed probes are available to the desktop. No prompts, tools or
        # task data from the renderer are forwarded to a model.
        generation = None
        if isinstance(data, TestRequest):
            structured = data.probe == "json"
            generation = GenerationRequest(
                messages=[Message(role="user", content='Return only the JSON object {"ok":true}.' if structured else "Reply with OK.")],
                output_schema={
                    "type": "object", "properties": {"ok": {"type": "boolean"}},
                    "required": ["ok"], "additionalProperties": False,
                } if structured else None,
                max_output_tokens=64 if structured else 16, timeout_ms=data.timeout_ms,
            )
        required = generation.effective_required_capabilities() if generation else []
        channel = service.resolve(channel_id=data.channel_id, required_capabilities=required)
        adapter = service.registry.get_adapter(channel.provider_id)
        secret = service.credentials.get(channel.api_key_reference) if channel.api_key_reference else None
        if channel.api_key_reference and secret is None:
            raise ModelProviderError("CREDENTIAL_NOT_FOUND", "The channel credential is missing.")
        if generation is None:
            models = adapter.list_models(channel, secret, data.timeout_ms)
            service.remember_models(channel, models)
            return {"models": models}
        result = adapter.generate(channel, generation, secret)
        if not result.text.strip():
            raise ModelProviderError("MODEL_RESPONSE_INVALID", "The model produced no text for the test.")
        if generation.output_schema is not None:
            # Preserve duplicate keys and distinguish a boolean from the integer 1.
            try:
                pairs = json.loads(result.text, object_pairs_hook=tuple)
            except (ValueError, RecursionError):
                pairs = None
            if (not isinstance(pairs, tuple) or len(pairs) != 1 or pairs[0][0] != "ok"
                    or pairs[0][1] is not True or result.finish_reason not in (None, "stop")):
                raise ModelProviderError("MODEL_JSON_INVALID", "Unexpected structured test result.")
        return {
            "channel_id": channel.id, "verified": True, "adapter_status": service.registry.get(channel.provider_id).status,
            "model_id": channel.model_id, "usage": result.usage,
            **({"probe": data.probe} if isinstance(data, TestRequest) and "probe" in data.model_fields_set else {}),
        }

    def router(self) -> APIRouter:
        router = APIRouter()

        async def execute(request: Request, model: type[ModelRequest], operation: str, callback: Callable[[ModelProviderService, Any], Any]) -> JSONResponse:
            request_id = str(uuid4())
            raw = bytearray()
            async for chunk in request.stream():
                if len(raw) + len(chunk) > MAX_REQUEST_BYTES:
                    return model_error(request_id, 413, "PAYLOAD_TOO_LARGE")
                raw.extend(chunk)
            try:
                body = json.loads(raw)
                if isinstance(body, dict) and isinstance(body.get("request_id"), str) and re.fullmatch(UUID_PATTERN, body["request_id"]):
                    request_id = body["request_id"]
                data = model.model_validate(body)
                if isinstance(data, CredentialRequest):
                    secret = data.api_key.get_secret_value()
                    if not secret or len(secret.encode("utf-8")) > 2048 or any(ord(character) < 32 or ord(character) == 127 for character in secret):
                        return model_error(request_id, 422, "INVALID_REQUEST")
                service = self.service()
                future = asyncio.wrap_future(self._worker.submit(lambda: callback(service, data)))
                deadline = getattr(data, "timeout_ms", 10_000) / 1000 + 0.1
                done, _ = await asyncio.wait((future,), timeout=deadline)
                if not done:
                    return model_error(request_id, 504, "MODEL_TIMEOUT")
                result = future.result()
                if isinstance(result, ModelProviderError):
                    return model_error(request_id, _error_status(result.code), result.code, result.retry_after_seconds)
                LOGGER.info("Model request_id=%s operation=%s result=ok", request_id, operation)
                return JSONResponse({"request_id": request_id, "status": "ok", "data": result, "error": None})
            except asyncio.CancelledError:
                # Uvicorn cancels active HTTP tasks at its graceful shutdown deadline.
                # The daemon operation can still be running; never retry it here.
                return model_error(request_id, 503, "MODEL_STOPPING")
            except (ValueError, ValidationError, RecursionError, UnicodeError):
                return model_error(request_id, 422, "INVALID_REQUEST")
            except ModelProviderError as error:
                return model_error(request_id, _error_status(error.code), error.code, error.retry_after_seconds)
            except Exception:
                return model_error(request_id, 500, "MODEL_INTERNAL_ERROR")

        def dump(value: Any) -> Any:
            result = value.model_dump(mode="json")
            if isinstance(value, RoutingConfig):
                result["roles"] = {role: value.roles.get(role) for role in MODEL_ROLES}
            return result

        def changed_id(_action: Any, channel_id: str) -> dict[str, str]:
            return {"channel_id": channel_id}

        actions: tuple[tuple[str, type[ModelRequest], Callable[[ModelProviderService, Any], Any]], ...] = (
            ("providers/list", ModelRequest, lambda service, data: {"providers": [dump(value) for value in service.list_providers()]}),
            ("channels/list", ModelRequest, lambda service, data: {"channels": [dump(value) for value in service.list_channels()]}),
            ("channels/create", CreateRequest, lambda service, data: dump(service.create_channel(data.model_dump(exclude={"request_id"})))),
            ("channels/update", UpdateRequest, lambda service, data: dump(service.update_channel(data.channel_id, data.changes))),
            ("channels/delete", ChannelRequest, lambda service, data: changed_id(service.delete_channel(data.channel_id), data.channel_id)),
            ("channels/test", TestRequest, self._connection),
            ("models/list", ConnectionRequest, self._connection),
            ("routing/get", ModelRequest, lambda service, data: dump(service.get_routing())),
            ("routing/default", DefaultRequest, lambda service, data: dump(service.set_default(data.channel_id))),
            ("routing/role", RoleRequest, lambda service, data: dump(service.assign_role(data.role, data.channel_id))),
            ("routing/task", TaskRequest, lambda service, data: dump(service.assign_task_type(data.task_type, data.channel_id))),
            ("credentials/set", CredentialRequest, lambda service, data: changed_id(service.set_credential(
                data.channel_id, data.api_key.get_secret_value(), expected_endpoint=data.binding(),
            ), data.channel_id)),
            ("credentials/delete", ChannelRequest, lambda service, data: changed_id(service.delete_credential(data.channel_id), data.channel_id)),
            ("credentials/status", ChannelRequest, lambda service, data: {"configured": service.credential_status(data.channel_id), "storage": "windows-credential-manager"}),
        )

        def handler_for(model: type[ModelRequest], suffix: str, action: Callable[[ModelProviderService, Any], Any]):
            async def handler(request: Request) -> JSONResponse:
                return await execute(request, model, suffix, action)
            return handler

        for suffix, model, action in actions:
            router.add_api_route(PREFIX + suffix, handler_for(model, suffix, action), methods=["POST"])
        return router
