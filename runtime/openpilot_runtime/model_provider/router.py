"""Deterministic routing with validation and no implicit fallback after selection."""

import re

from .contracts import CAPABILITY_NAMES, MODEL_ROLES, TASK_TYPE_PATTERN, ChannelConfig, ModelProviderError, canonical_id
from .registry import ProviderRegistry
from .storage import ModelStore


class ModelRouter:
    def __init__(self, store: ModelStore, registry: ProviderRegistry):
        self.store, self.registry = store, registry

    def resolve(self, *, channel_id=None, role=None, task_type=None, required_capabilities=None) -> ChannelConfig:
        if role is not None and role not in MODEL_ROLES:
            raise ModelProviderError("INVALID_ROLE", "The requested model role is not defined.")
        if task_type is not None and (not isinstance(task_type, str) or not re.fullmatch(TASK_TYPE_PATTERN, task_type)):
            raise ModelProviderError("INVALID_TASK_TYPE", "The requested task type is invalid.")
        required = ["text_generation"] if required_capabilities is None else required_capabilities
        if not isinstance(required, (list, tuple, set, frozenset)) or any(item not in CAPABILITY_NAMES for item in required):
            raise ModelProviderError("INVALID_CAPABILITY", "The requested model capability is not defined.")
        with self.store.lock:
            routes = self.store.get_routing()
            if channel_id is not None:
                selected = canonical_id(channel_id)
            elif role is not None and role in routes.roles:
                selected = routes.roles[role]
            elif task_type is not None and task_type in routes.task_types:
                selected = routes.task_types[task_type]
            else:
                selected = routes.default_channel_id
            if selected is None:
                raise ModelProviderError("ROUTE_NOT_CONFIGURED", "No model channel is configured for this route.")
            return self.validate_channel(self.store.get_channel(selected), required)

    def validate_channel(self, channel: ChannelConfig, required) -> ChannelConfig:
        if not channel.enabled:
            raise ModelProviderError("CHANNEL_DISABLED", "The selected model channel is disabled; no fallback was attempted.")
        provider = self.registry.get(channel.provider_id)
        if provider.status == "planned":
            raise ModelProviderError("PROVIDER_NOT_IMPLEMENTED", "The selected provider has no implemented adapter.")
        if any(item not in provider.adapter_capabilities for item in required):
            raise ModelProviderError("ADAPTER_CAPABILITY_UNSUPPORTED", "The selected adapter does not implement a required capability.")
        if any(not getattr(channel.model_capabilities, item) for item in required):
            raise ModelProviderError("MODEL_CAPABILITY_UNAVAILABLE", "The selected channel has not declared a required capability.")
        return channel
