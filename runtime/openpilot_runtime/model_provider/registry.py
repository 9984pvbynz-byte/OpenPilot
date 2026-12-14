"""Truthful provider definitions; an implemented protocol is not a live verified service."""

from pydantic import ValidationError
from threading import RLock

from .contracts import ModelAdapter, ModelProviderError, ProviderDefinition, safe_label


class ProviderRegistry:
    def __init__(self, providers: list[ProviderDefinition] | None = None):
        self._providers = {}
        self._adapters: dict[str, ModelAdapter] = {}
        self._lock = RLock()
        definitions = [
            ProviderDefinition(
                id=identifier, display_name=name,
                status="implemented_unverified" if identifier == "openai-compatible" else "planned",
                adapter_capabilities=["text_generation", "tool_calling", "structured_output"] if identifier == "openai-compatible" else [],
            )
            for identifier, name in (
                ("openai", "OpenAI"), ("anthropic", "Anthropic"), ("gemini", "Gemini"),
                ("openai-compatible", "OpenAI Compatible"), ("ollama", "Ollama"),
            )
        ] if providers is None else providers
        for definition in definitions:
            self.register(definition)

    @staticmethod
    def _validate_adapter(definition: ProviderDefinition, adapter: ModelAdapter) -> None:
        if definition.status == "planned":
            raise ModelProviderError("PROVIDER_NOT_IMPLEMENTED", "A planned provider cannot attach an adapter.")
        if not callable(getattr(adapter, "generate", None)) or not callable(getattr(adapter, "list_models", None)):
            raise ModelProviderError("INVALID_ADAPTER", "An adapter must implement generation and model listing.")

    def register(self, definition: ProviderDefinition, adapter: ModelAdapter | None = None) -> None:
        try:
            validated = ProviderDefinition.model_validate(definition.model_dump())
            if not validated.display_name.strip() or len(validated.display_name) > 200:
                raise ValueError()
            safe_label(validated.display_name)
            if len(set(validated.adapter_capabilities)) != len(validated.adapter_capabilities):
                raise ValueError()
            if validated.status == "planned" and validated.adapter_capabilities:
                raise ValueError()
            if validated.status == "implemented_unverified" and not validated.adapter_capabilities:
                raise ValueError()
        except (ValidationError, ValueError, TypeError, AttributeError):
            raise ModelProviderError("INVALID_PROVIDER_DEFINITION", "The provider definition is invalid.") from None
        with self._lock:
            if validated.id in self._providers:
                raise ModelProviderError("PROVIDER_ALREADY_REGISTERED", "This provider type is already registered.")
            if adapter is not None:
                self._validate_adapter(validated, adapter)
            self._providers[validated.id] = validated.model_copy(deep=True)
            if adapter is not None:
                self._adapters[validated.id] = adapter

    def attach_adapter(self, provider_id: str, adapter: ModelAdapter) -> None:
        with self._lock:
            definition = self.get(provider_id)
            self._validate_adapter(definition, adapter)
            if provider_id in self._adapters:
                raise ModelProviderError("ADAPTER_ALREADY_REGISTERED", "This provider already has a registered adapter.")
            self._adapters[provider_id] = adapter

    def get_adapter(self, provider_id: str) -> ModelAdapter:
        with self._lock:
            definition = self.get(provider_id)
            if definition.status == "planned":
                raise ModelProviderError("PROVIDER_NOT_IMPLEMENTED", "The selected provider has no implemented adapter.")
            if provider_id not in self._adapters:
                raise ModelProviderError("ADAPTER_NOT_REGISTERED", "The provider adapter has not been registered for this Runtime.")
            return self._adapters[provider_id]

    def list_providers(self) -> list[ProviderDefinition]:
        with self._lock:
            return [provider.model_copy(deep=True) for provider in self._providers.values()]

    def get(self, provider_id: str) -> ProviderDefinition:
        with self._lock:
            if provider_id not in self._providers:
                raise ModelProviderError("PROVIDER_NOT_FOUND", "This provider type is not defined.")
            return self._providers[provider_id].model_copy(deep=True)
