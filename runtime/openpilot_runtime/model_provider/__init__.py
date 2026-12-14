"""Transport-independent model provider configuration and contracts."""

from .contracts import (
    ChannelConfig, ChannelCreate, ChannelUpdate, GenerationRequest, GenerationResult,
    Message, ModelAdapter, ModelCapabilities, ModelProviderError, ProviderDefinition, RoutingConfig,
)
from .credentials import CredentialManager, WindowsCredentialManager
from .registry import ProviderRegistry
from .service import ModelProviderService
from .storage import ModelStore, default_data_path

__all__ = [
    "ChannelConfig", "ChannelCreate", "ChannelUpdate", "GenerationRequest", "GenerationResult",
    "Message", "ModelAdapter", "ModelCapabilities", "ModelProviderError", "ProviderDefinition", "RoutingConfig",
    "CredentialManager", "WindowsCredentialManager", "ProviderRegistry", "ModelProviderService", "ModelStore", "default_data_path",
]
