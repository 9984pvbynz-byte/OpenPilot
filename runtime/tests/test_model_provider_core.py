"""Provider-neutral configuration/routing tests; memory credentials exist only here."""

from concurrent.futures import ThreadPoolExecutor
import os
import sqlite3
from uuid import uuid4

import pytest
from pydantic import ValidationError

from openpilot_runtime.model_provider import (
    ChannelCreate, GenerationRequest, Message, ModelCapabilities, ModelProviderError,
    ModelProviderService, ModelStore, ProviderDefinition, ProviderRegistry,
)
from openpilot_runtime.model_provider.contracts import CREDENTIAL_PREFIX, credential_reference
from openpilot_runtime.model_provider.openai_compatible import OpenAICompatibleAdapter


class MemoryCredentials:
    """Test-only storage, deliberately not shipped as a production fallback."""

    def __init__(self):
        self.values = {}
        self.fail_put_once = False
        self.fail_delete_once = False
        self.fail_all_puts = False

    def get(self, reference):
        credential_reference(reference)
        return self.values.get(reference)

    def put(self, reference, secret):
        credential_reference(reference)
        self.values[reference] = secret
        if self.fail_put_once or self.fail_all_puts:
            self.fail_put_once = False
            raise OSError("sensitive credential provider detail")

    def delete(self, reference):
        credential_reference(reference)
        self.values.pop(reference, None)
        if self.fail_delete_once:
            self.fail_delete_once = False
            raise OSError("sensitive credential provider detail")

    def exists(self, reference):
        credential_reference(reference)
        return reference in self.values


def configuration(**changes):
    return {
        "provider_id": "openai-compatible", "model_id": "fixture-model", "display_name": "Development fixture",
        "base_url": "http://127.0.0.1:12345/v1",
        "model_capabilities": {"text_generation": True}, **changes,
    }


@pytest.fixture
def service(tmp_path):
    service = ModelProviderService(ModelStore(tmp_path / "models.sqlite3"), MemoryCredentials())
    yield service
    service.close()


def assert_error(code, callback):
    with pytest.raises(ModelProviderError) as error:
        callback()
    assert error.value.code == code
    return error.value


def test_registry_reports_five_types_without_claiming_live_verification():
    providers = ProviderRegistry().list_providers()
    assert {item.id for item in providers} == {"openai", "anthropic", "gemini", "openai-compatible", "ollama"}
    candidate = next(item for item in providers if item.id == "openai-compatible")
    assert candidate.status == "implemented_unverified"
    assert candidate.adapter_capabilities == ["text_generation", "tool_calling", "structured_output"]
    assert all(item.status == "planned" and item.adapter_capabilities == [] for item in providers if item.id != candidate.id)
    assert set(candidate.model_dump()) == {"id", "display_name", "status", "adapter_capabilities"}
    candidate.adapter_capabilities.clear()
    assert ProviderRegistry().get("openai-compatible").adapter_capabilities


def test_capabilities_are_user_declarations_and_default_false():
    capabilities = ModelCapabilities()
    assert capabilities.model_dump() == {
        "text_generation": False, "tool_calling": False, "structured_output": False,
        "vision": False, "streaming": False, "source": "user",
    }
    with pytest.raises(ValidationError):
        ModelCapabilities(source="detected")


def test_registry_supports_explicit_adapter_registration_and_rejects_invalid_extensions():
    class Adapter:
        def generate(self, channel, request, api_key=None):
            raise AssertionError("Registration must not run generation")

        def list_models(self, channel, api_key=None, timeout_ms=30000):
            raise AssertionError("Registration must not make a network request")

    adapter = Adapter()
    definition = ProviderDefinition(id="openai-compatible", display_name="Compatible fixture", status="implemented_unverified", adapter_capabilities=["text_generation"])
    registry = ProviderRegistry(providers=[])
    registry.register(definition, adapter)
    assert registry.get_adapter("openai-compatible") is adapter
    assert_error("PROVIDER_ALREADY_REGISTERED", lambda: registry.register(definition))
    assert_error("ADAPTER_ALREADY_REGISTERED", lambda: registry.attach_adapter("openai-compatible", Adapter()))
    default = ProviderRegistry()
    assert_error("ADAPTER_NOT_REGISTERED", lambda: default.get_adapter("openai-compatible"))
    assert_error("PROVIDER_NOT_IMPLEMENTED", lambda: default.attach_adapter("openai", adapter))
    assert_error("PROVIDER_NOT_IMPLEMENTED", lambda: default.get_adapter("openai"))
    assert_error("INVALID_ADAPTER", lambda: default.attach_adapter("openai-compatible", object()))
    assert_error("PROVIDER_NOT_FOUND", lambda: default.get_adapter("unknown"))
    default.attach_adapter("openai-compatible", adapter)
    assert default.get_adapter("openai-compatible") is adapter
    invalid = definition.model_copy(update={"adapter_capabilities": ["vision", "vision"]})
    assert_error("INVALID_PROVIDER_DEFINITION", lambda: ProviderRegistry(providers=[]).register(invalid))


@pytest.mark.parametrize("url", [
    "http://public.example/v1", "https://user:password@example.com/v1", "https://example.com/v1?key=private",
    "https://example.com/v1#private", "https://example.com/?", "https://example.com/#",
    "https://example.com:99999", "file:///tmp/model", "https://example.com/\npath", "https://example.com\\evil",
    "http://127.0.0.1.evil.example/v1", "http://192.168.1.1/v1", "https://",
])
def test_unsafe_base_urls_are_rejected_without_persisting(service, url):
    assert_error("INVALID_CONFIGURATION", lambda: service.create_channel(configuration(base_url=url)))
    assert service.list_channels() == []


@pytest.mark.parametrize("url", ["https://api.example.com/v1", "http://localhost:1234/v1/", "http://127.0.0.1/v1", "http://[::1]:1234/v1"])
def test_https_and_loopback_http_endpoints_are_supported(service, url):
    channel = service.create_channel(configuration(base_url=url))
    assert channel.base_url == url.rstrip("/")


@pytest.fixture
def local_consent(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    path = tmp_path / "OpenPilot" / "trusted-model-http.txt"
    path.parent.mkdir()
    return path


@pytest.mark.skipif(os.name != "nt", reason="HTTP LAN consent is Windows-only")
def test_lan_consent_is_exact_and_revocation_blocks_even_cached_channels(service, local_consent, monkeypatch):
    url = "http://10.23.45.67:8080/custom/v1"
    assert_error("INVALID_BASE_URL", lambda: service.create_channel(configuration(base_url=url)))
    local_consent.write_bytes(b" \t" + url.encode("ascii") + b"\r\n")
    channel = service.create_channel(configuration(base_url=url + "/"))
    assert channel.base_url == url
    assert service.resolve(channel_id=channel.id) == channel
    for other in (url + "/extra", url[:-1], url.replace("8080", "8081"), url.replace(".67:", ".68:")):
        assert_error("INVALID_BASE_URL", lambda: service.update_channel(channel.id, {"base_url": other}))
    service.set_credential(channel.id, uuid4().hex)
    local_consent.unlink()
    assert_error("INVALID_BASE_URL", lambda: service.set_credential(channel.id, uuid4().hex))
    assert_error("INVALID_BASE_URL", lambda: service.resolve(channel_id=channel.id))
    monkeypatch.setattr("http.client.HTTPConnection", lambda *a, **kw: pytest.fail("No outbound connection expected"))
    assert_error("INVALID_BASE_URL", lambda: OpenAICompatibleAdapter().list_models(channel))
    assert service.list_channels()[0].base_url == url
    service.delete_credential(channel.id)
    assert not service.credentials.values
    service.delete_channel(channel.id)
    assert service.list_channels() == []


@pytest.mark.parametrize("url", [
    "http://172.15.255.255:80", "http://172.32.0.1:80", "http://192.169.0.1:80",
    "http://169.254.1.1:80", "http://100.64.0.1:80", "http://203.0.113.1:80",
    "http://[fd00::1]:80", "http://[::ffff:a00:1]:80", "http://model.local:80",
    "http://10.0.0.01:80", "http://10.0.0.1:080", "http://10.0.0.1:0", "http://10.0.0.1:65536",
    "HTTP://10.0.0.1:80", "http://10.0.0.1:80/v1//", "http://10.0.0.1:80/../v1",
    "http://10.0.0.1:80/%2Fv1", "http://10.0.0.1:80/v1?key=x",
])
def test_consent_cannot_allow_non_lan_or_ambiguous_urls(service, local_consent, url):
    local_consent.write_bytes(url.encode("ascii"))
    assert_error("INVALID_CONFIGURATION", lambda: service.create_channel(configuration(base_url=url)))
    assert service.list_channels() == []


def test_missing_or_relative_local_app_data_never_trusts_a_project_file(service, tmp_path, monkeypatch):
    url = "http://10.0.0.1:8080"
    monkeypatch.chdir(tmp_path)
    (tmp_path / "OpenPilot").mkdir()
    (tmp_path / "OpenPilot" / "trusted-model-http.txt").write_bytes(url.encode("ascii"))
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    assert_error("INVALID_BASE_URL", lambda: service.create_channel(configuration(base_url=url)))
    monkeypatch.setenv("LOCALAPPDATA", ".")
    assert_error("INVALID_BASE_URL", lambda: service.create_channel(configuration(base_url=url)))


@pytest.mark.skipif(os.name != "nt", reason="HTTP LAN consent is Windows-only")
def test_malformed_or_unreadable_lan_consent_fails_closed(service, local_consent):
    url = "http://172.31.255.254:65535"
    encoded = url.encode("ascii")
    for content in (b"", encoded + b"/", encoded + b"\n" + encoded, encoded + b"\xff", encoded.ljust(2049)):
        local_consent.write_bytes(content)
        assert_error("INVALID_BASE_URL", lambda: service.create_channel(configuration(base_url=url)))
    local_consent.unlink()
    local_consent.mkdir()
    assert_error("INVALID_BASE_URL", lambda: service.create_channel(configuration(base_url=url)))
    local_consent.rmdir()
    local_consent.write_bytes(encoded.ljust(2048))
    assert service.create_channel(configuration(base_url=url)).base_url == url


def test_configuration_persistence_keeps_timestamps_and_safe_references_only(tmp_path):
    path = tmp_path / "models.sqlite3"
    credentials = MemoryCredentials()
    service = ModelProviderService(ModelStore(path), credentials)
    channel = service.create_channel(configuration(context_window=32000))
    secret = "only-a-generated-test-secret-" + uuid4().hex
    service.set_credential(channel.id, secret)
    configured = service.get_channel(channel.id)
    assert configured.api_key_reference.startswith(CREDENTIAL_PREFIX)
    assert configured.created_at == channel.created_at and configured.updated_at >= channel.updated_at
    service.set_default(channel.id)
    service.assign_role("planning", channel.id)
    service.assign_task_type("summarize", channel.id)
    service.close()
    restored = ModelProviderService(ModelStore(path), credentials)
    try:
        assert restored.list_channels() == [configured]
        assert restored.get_routing().default_channel_id == channel.id
        assert restored.resolve(role="planning").id == channel.id
        assert secret not in path.read_bytes().decode("utf-8", errors="ignore")
        assert secret not in configured.model_dump_json()
        assert restored.credential_status(channel.id) is True
        with sqlite3.connect(path) as connection:
            assert connection.execute("SELECT value FROM schema_metadata WHERE name='schema_version'").fetchone() == (1,)
    finally:
        restored.close()


def test_lazy_store_and_service_construction_do_not_touch_user_storage(tmp_path):
    path = tmp_path / "new-folder" / "models.sqlite3"
    service = ModelProviderService(ModelStore(path), MemoryCredentials())
    assert len(service.list_providers()) == 5 and not path.exists()
    service.close()
    assert not path.exists()


def test_future_schema_is_rejected_without_overwriting_it(tmp_path):
    path = tmp_path / "future.sqlite3"
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE schema_metadata(name TEXT PRIMARY KEY, value INTEGER)")
        connection.execute("INSERT INTO schema_metadata VALUES ('schema_version',99)")
    store = ModelStore(path)
    assert_error("SCHEMA_VERSION_UNSUPPORTED", store.list_channels)
    with sqlite3.connect(path) as connection:
        assert connection.execute("SELECT value FROM schema_metadata").fetchone() == (99,)
    store.close()


def test_explicit_role_task_and_default_route_precedence(service):
    default, task, role, explicit = [service.create_channel(configuration(display_name=name)) for name in ("default", "task", "role", "explicit")]
    service.set_default(default.id)
    service.assign_task_type("summarize", task.id)
    service.assign_role("planning", role.id)
    assert service.resolve(channel_id=explicit.id, role="planning", task_type="summarize").id == explicit.id
    assert service.resolve(role="planning", task_type="summarize").id == role.id
    assert service.resolve(role="execution", task_type="summarize").id == task.id
    assert service.resolve(role="execution", task_type="unknown").id == default.id


def test_missing_invalid_disabled_or_incapable_explicit_channel_never_falls_back(service):
    default = service.create_channel(configuration())
    bad = service.create_channel(configuration(model_capabilities={}))
    service.set_default(default.id)
    assert_error("CHANNEL_NOT_FOUND", lambda: service.resolve(channel_id=str(uuid4())))
    assert_error("INVALID_CHANNEL_ID", lambda: service.resolve(channel_id="bad"))
    assert_error("MODEL_CAPABILITY_UNAVAILABLE", lambda: service.resolve(channel_id=bad.id))
    service.assign_role("planning", bad.id)
    service.update_channel(bad.id, {"enabled": False})
    assert_error("CHANNEL_DISABLED", lambda: service.resolve(role="planning"))
    assert_error("CHANNEL_DISABLED", lambda: service.assign_task_type("summarize", bad.id))
    assert service.resolve().id == default.id


@pytest.mark.parametrize("provider", ["openai", "anthropic", "gemini", "ollama"])
def test_planned_provider_configuration_does_not_become_an_executable_adapter(service, provider):
    channel = service.create_channel(configuration(provider_id=provider))
    assert_error("PROVIDER_NOT_IMPLEMENTED", lambda: service.resolve(channel_id=channel.id))


@pytest.mark.parametrize("capability", ["vision", "streaming"])
def test_user_declaration_cannot_enable_unimplemented_adapter_features(service, capability):
    channel = service.create_channel(configuration(model_capabilities={"text_generation": True, capability: True}))
    assert_error("ADAPTER_CAPABILITY_UNSUPPORTED", lambda: service.resolve(channel_id=channel.id, required_capabilities=[capability]))


def test_routes_protect_channel_deletion_until_every_reference_is_removed(service):
    channel = service.create_channel(configuration())
    service.set_credential(channel.id, "fixture-secret")
    service.set_default(channel.id)
    service.assign_role("verification", channel.id)
    service.assign_task_type("check", channel.id)
    for remove in (lambda: service.set_default(None), lambda: service.assign_role("verification", None), lambda: service.assign_task_type("check", None)):
        assert_error("CHANNEL_IN_USE", lambda: service.delete_channel(channel.id))
        assert service.credential_status(channel.id) is True
        remove()
    service.delete_channel(channel.id)
    assert service.list_channels() == [] and service.credentials.values == {}


def test_credentials_cannot_be_supplied_as_configuration_or_rebound(service):
    assert_error("INVALID_CONFIGURATION", lambda: service.create_channel(configuration(api_key="private")))
    assert_error("INVALID_CONFIGURATION", lambda: service.create_channel(configuration(api_key_reference=CREDENTIAL_PREFIX + str(uuid4()))))
    channel = service.create_channel(configuration())
    assert_error("INVALID_CONFIGURATION", lambda: service.update_channel(channel.id, {"api_key_reference": "foreign"}))
    service.set_credential(channel.id, "fixture-secret")
    assert_error("CREDENTIAL_REBIND_BLOCKED", lambda: service.update_channel(channel.id, {"provider_id": "openai"}))
    assert_error("CREDENTIAL_REBIND_BLOCKED", lambda: service.update_channel(channel.id, {"base_url": "https://other.example/v1"}))
    assert service.update_channel(channel.id, {"display_name": "Renamed", "context_window": None}).context_window is None
    service.delete_credential(channel.id)
    assert service.update_channel(channel.id, {"base_url": "https://other.example/v1"}).base_url == "https://other.example/v1"


def test_new_credential_is_removed_when_reference_cannot_be_persisted(service, monkeypatch):
    channel = service.create_channel(configuration())
    monkeypatch.setattr(service.store, "set_key_reference", lambda *args: (_ for _ in ()).throw(OSError("private database path")))
    error = assert_error("STORAGE_UNAVAILABLE", lambda: service.set_credential(channel.id, "fixture-secret"))
    assert "private" not in str(error) and service.credentials.values == {}
    assert service.get_channel(channel.id).api_key_reference is None


def test_original_credential_is_restored_when_database_update_fails(service, monkeypatch):
    channel = service.create_channel(configuration())
    service.set_credential(channel.id, "original-test-secret")
    reference = service.get_channel(channel.id).api_key_reference
    monkeypatch.setattr(service.store, "set_key_reference", lambda *args: (_ for _ in ()).throw(OSError("private path")))
    assert_error("STORAGE_UNAVAILABLE", lambda: service.set_credential(channel.id, "replacement-test-secret"))
    assert service.credentials.get(reference) == "original-test-secret"
    assert_error("STORAGE_UNAVAILABLE", lambda: service.delete_credential(channel.id))
    assert service.credentials.get(reference) == "original-test-secret"


def test_credential_provider_failure_after_mutation_is_compensated(service):
    channel = service.create_channel(configuration())
    service.set_credential(channel.id, "original-test-secret")
    reference = service.get_channel(channel.id).api_key_reference
    service.credentials.fail_put_once = True
    error = assert_error("CREDENTIAL_WRITE_FAILED", lambda: service.set_credential(channel.id, "replacement-test-secret"))
    assert "sensitive" not in str(error) and service.credentials.get(reference) == "original-test-secret"
    service.credentials.fail_delete_once = True
    assert_error("CREDENTIAL_DELETE_FAILED", lambda: service.delete_credential(channel.id))
    assert service.credentials.get(reference) == "original-test-secret"


def test_failed_credential_compensation_is_reported_without_plaintext_fallback(service):
    channel = service.create_channel(configuration())
    service.set_credential(channel.id, "original-test-secret")
    service.credentials.fail_all_puts = True
    error = assert_error("CREDENTIAL_COMPENSATION_FAILED", lambda: service.set_credential(channel.id, "replacement-test-secret"))
    assert "secret" not in str(error) and "sensitive" not in str(error)


def test_task_and_role_parameters_are_validated_before_any_fallback(service):
    channel = service.create_channel(configuration())
    service.set_default(channel.id)
    assert_error("INVALID_ROLE", lambda: service.resolve(role="administrator"))
    assert_error("INVALID_TASK_TYPE", lambda: service.resolve(task_type="bad task"))
    assert_error("INVALID_ROUTING", lambda: service.assign_task_type("bad task", channel.id))
    assert_error("INVALID_CAPABILITY", lambda: service.resolve(required_capabilities=["secret_feature"]))


def test_independent_connections_concurrently_preserve_channels_and_routes(tmp_path):
    path = tmp_path / "concurrent.sqlite3"
    services = [ModelProviderService(ModelStore(path), MemoryCredentials()) for _ in range(4)]
    try:
        # Initialize before the stress round so the test targets transactions.
        services[0].list_channels()
        def create(index):
            service = services[index % 4]
            channel = service.create_channel(configuration(display_name=f"Channel {index}"))
            service.assign_task_type(f"task-{index}", channel.id)
            return channel.id
        with ThreadPoolExecutor(max_workers=4) as executor:
            identifiers = list(executor.map(create, range(20)))
        assert len(services[0].list_channels()) == 20
        assert set(services[0].get_routing().task_types.values()) == set(identifiers)
    finally:
        for service in services:
            service.close()


def test_concurrent_endpoint_change_cannot_receive_a_credential_prepared_for_the_old_endpoint(tmp_path):
    path = tmp_path / "binding-race.sqlite3"
    credentials = MemoryCredentials()
    first = ModelProviderService(ModelStore(path), credentials)
    second = ModelProviderService(ModelStore(path), credentials)
    try:
        channel = first.create_channel(configuration())
        original_put = credentials.put

        def concurrent_put(reference, secret):
            original_put(reference, secret)
            second.update_channel(channel.id, {"base_url": "https://different.example/v1"})

        credentials.put = concurrent_put
        assert_error("CREDENTIAL_REBIND_BLOCKED", lambda: first.set_credential(channel.id, "prepared-for-original-endpoint"))
        current = second.get_channel(channel.id)
        assert current.base_url == "https://different.example/v1" and current.api_key_reference is None
        assert credentials.values == {}
    finally:
        first.close()
        second.close()


def test_generation_contract_tracks_implicit_capabilities_without_claiming_support():
    request = GenerationRequest(messages=[Message(role="user", content="Fixture")], tools=[{"type": "function"}], output_schema={"type": "object"})
    assert request.effective_required_capabilities() == ["text_generation", "tool_calling", "structured_output"]
    with pytest.raises(ValidationError):
        GenerationRequest(messages=[], max_output_tokens=0)
    with pytest.raises(ValidationError):
        GenerationRequest(messages=[Message(role="user", content="Fixture")], output_schema={"minimum": float("nan")})


def test_storage_and_channel_capacity_fail_with_safe_errors(service, monkeypatch):
    import openpilot_runtime.model_provider.storage as storage
    monkeypatch.setattr(storage, "MAX_CHANNELS", 1)
    service.create_channel(configuration())
    assert_error("CHANNEL_LIMIT_REACHED", lambda: service.create_channel(configuration()))
    service.close()
    assert_error("STORAGE_CLOSED", service.list_channels)
