"""Provider-neutral configuration and generation contracts; no transport or SDK imports."""

from __future__ import annotations

import ipaddress
import json
import os
from pathlib import Path
import re
import stat
from typing import Annotated, Any, Literal, Protocol
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

ProviderId = Literal["openai", "anthropic", "gemini", "openai-compatible", "ollama"]
ModelRole = Literal["main", "planning", "execution", "verification"]
CapabilityName = Literal["text_generation", "tool_calling", "structured_output", "vision", "streaming"]
CAPABILITY_NAMES = ("text_generation", "tool_calling", "structured_output", "vision", "streaming")
MODEL_ROLES = ("main", "planning", "execution", "verification")
TASK_TYPE_PATTERN = r"^[a-z][a-z0-9_-]{0,63}$"
CREDENTIAL_PREFIX = "openpilot:model-channel:"
_LAN_NETWORKS = tuple(ipaddress.IPv4Network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
Identifier = Annotated[str, StringConstraints(min_length=36, max_length=36)]
ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class ModelProviderError(Exception):
    """Public errors carry only explicit safe messages, never an upstream exception."""

    def __init__(self, code: str, message: str, retry_after_seconds: float | None = None):
        super().__init__(message)
        self.code, self.message, self.retry_after_seconds = code, message, retry_after_seconds


def canonical_id(value: str) -> str:
    try:
        if str(UUID(value)) != value:
            raise ValueError()
    except (ValueError, AttributeError, TypeError):
        raise ModelProviderError("INVALID_CHANNEL_ID", "A canonical channel UUID is required.") from None
    return value


def credential_reference(value: str) -> str:
    if not isinstance(value, str) or not value.startswith(CREDENTIAL_PREFIX):
        raise ModelProviderError("INVALID_CREDENTIAL_REFERENCE", "The credential reference is outside the OpenPilot namespace.")
    try:
        canonical_id(value[len(CREDENTIAL_PREFIX):])
    except ModelProviderError:
        raise ModelProviderError("INVALID_CREDENTIAL_REFERENCE", "The credential reference is invalid.") from None
    return value


def safe_text(value: str) -> str:
    if "\0" in value or any(0xD800 <= ord(item) <= 0xDFFF for item in value):
        raise ValueError("Text contains an invalid character.")
    return value


def safe_label(value: str) -> str:
    safe_text(value)
    if any(ord(item) < 32 or ord(item) == 127 for item in value):
        raise ValueError("Labels cannot contain control characters.")
    return value


def _parse_base_url(value: str) -> tuple[str, bool]:
    """Validate stored syntax independently of the current machine's permission."""
    try:
        if not isinstance(value, str) or len(value) > 2048 or any(item.isspace() for item in value) or "?" in value or "#" in value or "\\" in value:
            raise ValueError()
        safe_text(value)
        parts = urlsplit(value)
        if parts.scheme not in ("https", "http") or not parts.hostname or parts.username is not None or parts.password is not None or "@" in parts.netloc:
            raise ValueError()
        host, port = parts.hostname, parts.port
        if port is not None and not 1 <= port <= 65535:
            raise ValueError()
        try:
            address = ipaddress.ip_address(host)
            local = address.is_loopback
            normalized_host = f"[{address.compressed}]" if address.version == 6 else address.compressed
        except ValueError:
            address = None
            normalized_host = host.encode("idna").decode("ascii").lower()
            if not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?", normalized_host) or ".." in normalized_host:
                raise ValueError()
            local = normalized_host == "localhost"
        netloc = normalized_host + (f":{port}" if port is not None else "")
        normalized = urlunsplit((parts.scheme, netloc, parts.path.rstrip("/"), "", ""))
        needs_permission = parts.scheme == "http" and not local
        if needs_permission and (
            not isinstance(address, ipaddress.IPv4Address) or not any(address in network for network in _LAN_NETWORKS)
            or port is None or value.removesuffix("/") != normalized
            or not re.fullmatch(r"(?:/[A-Za-z0-9_-]+)*/?", parts.path)
        ):
            raise ValueError()
        return normalized, needs_permission
    except (ValueError, UnicodeError):
        raise ValueError("Invalid model endpoint. Use HTTPS, local HTTP or a trusted private IPv4 endpoint.") from None


def _stored_base_url(value: str) -> str:
    # A revoked channel must still be readable so its credential and record can be removed.
    return _parse_base_url(value)[0]


def _has_local_consent(endpoint: str) -> bool:
    root = Path(os.environ.get("LOCALAPPDATA", ""))
    if os.name != "nt" or not root.is_absolute() or not re.fullmatch(r"[A-Za-z]:", root.drive):
        return False
    path = root / "OpenPilot" / "trusted-model-http.txt"
    try:
        # Reject junctions, symlinks and devices before following or opening the file.
        directory = path.parent.lstat()
        if not stat.S_ISDIR(directory.st_mode) or directory.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            return False
        entry = path.lstat()
        if not stat.S_ISREG(entry.st_mode) or entry.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            return False
        with path.open("rb") as file:
            info = os.fstat(file.fileno())
            if not stat.S_ISREG(info.st_mode) or not 1 <= info.st_size <= 2048:
                return False
            data = file.read(info.st_size + 1)
        return len(data) == info.st_size and data.strip() == endpoint.encode("ascii")
    except OSError:
        return False


def validated_base_url(value: str) -> str:
    """Recheck local consent on the worker at configuration and dispatch time."""
    normalized, needs_permission = _parse_base_url(value)
    if needs_permission and not _has_local_consent(normalized):
        raise ValueError("This HTTP model endpoint is not trusted on this machine.")
    return normalized


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class ModelCapabilities(StrictModel):
    text_generation: bool = False
    tool_calling: bool = False
    structured_output: bool = False
    vision: bool = False
    streaming: bool = False
    source: Literal["user"] = "user"


class ChannelCreate(StrictModel):
    provider_id: ProviderId
    model_id: ShortText
    display_name: ShortText
    base_url: str
    model_capabilities: ModelCapabilities = Field(default_factory=ModelCapabilities)
    context_window: Annotated[int, Field(ge=1, le=20_000_000)] | None = None
    enabled: bool = True

    _safe_strings = field_validator("model_id", "display_name")(safe_label)
    _safe_endpoint = field_validator("base_url")(_stored_base_url)


class ChannelUpdate(StrictModel):
    provider_id: ProviderId | None = None
    model_id: ShortText | None = None
    display_name: ShortText | None = None
    base_url: str | None = None
    model_capabilities: ModelCapabilities | None = None
    context_window: Annotated[int, Field(ge=1, le=20_000_000)] | None = None
    enabled: bool | None = None

    @field_validator("model_id", "display_name")
    @classmethod
    def safe_optional_text(cls, value):
        return safe_label(value) if value is not None else value

    @field_validator("base_url")
    @classmethod
    def safe_optional_url(cls, value):
        return _stored_base_url(value) if value is not None else value

    @model_validator(mode="after")
    def prevent_null_required_fields(self):
        if any(getattr(self, key) is None for key in self.model_fields_set if key != "context_window"):
            raise ValueError("Only context_window may be explicitly cleared.")
        return self


class ChannelConfig(ChannelCreate):
    id: Identifier
    api_key_reference: str | None = None
    created_at: AwareDatetime
    updated_at: AwareDatetime

    @field_validator("id")
    @classmethod
    def valid_id(cls, value):
        try:
            return canonical_id(value)
        except ModelProviderError:
            raise ValueError("Invalid channel ID.") from None

    @field_validator("api_key_reference")
    @classmethod
    def valid_reference(cls, value):
        try:
            return credential_reference(value) if value is not None else None
        except ModelProviderError:
            raise ValueError("Invalid credential reference.") from None


class ProviderDefinition(StrictModel):
    id: ProviderId
    display_name: str
    status: Literal["planned", "implemented_unverified"]
    adapter_capabilities: list[CapabilityName]


class RoutingConfig(StrictModel):
    default_channel_id: str | None = None
    roles: dict[str, str] = Field(default_factory=dict)
    task_types: dict[str, str] = Field(default_factory=dict)


class Message(StrictModel):
    role: Literal["system", "user", "assistant"]
    content: Annotated[str, StringConstraints(max_length=65_536)]

    _safe_content = field_validator("content")(safe_text)


class GenerationRequest(StrictModel):
    messages: Annotated[list[Message], Field(min_length=1, max_length=128)]
    max_output_tokens: Annotated[int, Field(ge=1, le=131_072)] = 1024
    timeout_ms: Annotated[int, Field(ge=100, le=120_000)] = 30_000
    required_capabilities: Annotated[list[CapabilityName], Field(max_length=5)] = Field(default_factory=lambda: ["text_generation"])
    tools: Annotated[list[dict[str, Any]], Field(max_length=32)] | None = None
    output_schema: dict[str, Any] | None = None

    @model_validator(mode="after")
    def bound_json_options(self):
        try:
            encoded = json.dumps({"tools": self.tools, "output_schema": self.output_schema}, allow_nan=False, ensure_ascii=True)
            if len(encoded) > 131_072:
                raise ValueError()
        except (ValueError, TypeError, RecursionError):
            raise ValueError("Generation options must be bounded, finite JSON values.") from None
        return self

    def effective_required_capabilities(self) -> list[CapabilityName]:
        required = set(self.required_capabilities) | {"text_generation"}
        if self.tools:
            required.add("tool_calling")
        if self.output_schema is not None:
            required.add("structured_output")
        return [name for name in CAPABILITY_NAMES if name in required]


class GenerationResult(StrictModel):
    text: str
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    usage: dict[str, int] | None = None
    finish_reason: str | None = None


class ModelAdapter(Protocol):
    """A caller-facing adapter contract without any vendor SDK dependency."""

    def generate(self, channel: ChannelConfig, request: GenerationRequest, api_key: str | None = None) -> GenerationResult: ...

    def list_models(self, channel: ChannelConfig, api_key: str | None = None, timeout_ms: int = 30_000) -> list[dict[str, str]]: ...
