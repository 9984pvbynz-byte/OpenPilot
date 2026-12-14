"""Credential native-boundary tests using fabricated records, never existing credentials."""

import ctypes
from ctypes import wintypes
from uuid import uuid4

import pytest

from openpilot_runtime.model_provider import ModelProviderError, WindowsCredentialManager
from openpilot_runtime.model_provider.contracts import CREDENTIAL_PREFIX
from openpilot_runtime.model_provider.credentials import _Credential


def reference():
    return CREDENTIAL_PREFIX + str(uuid4())


@pytest.mark.parametrize("bad", ["foreign-service", "OpenPilot/Other/secret", CREDENTIAL_PREFIX + "not-a-uuid", CREDENTIAL_PREFIX + str(uuid4()).upper()])
def test_all_operations_reject_references_outside_the_exact_namespace(bad):
    manager = WindowsCredentialManager()
    for call in (lambda: manager.get(bad), lambda: manager.put(bad, "fixture"), lambda: manager.delete(bad), lambda: manager.exists(bad)):
        with pytest.raises(ModelProviderError) as error:
            call()
        assert error.value.code == "INVALID_CREDENTIAL_REFERENCE"
        assert manager._functions is None


@pytest.mark.parametrize("secret", ["", "line\nbreak", "embedded\0null", "delete\x7f", "\ud800", "x" * 2049])
def test_invalid_credential_values_are_rejected_before_native_write(secret):
    manager = WindowsCredentialManager()
    with pytest.raises(ModelProviderError) as error:
        manager.put(reference(), secret)
    assert error.value.code == "INVALID_CREDENTIAL" and manager._functions is None


def test_native_read_returns_only_the_named_dummy_credential_and_always_frees_record():
    manager = WindowsCredentialManager()
    key = reference()
    encoded = "fabricated-dummy-value".encode("utf-8")
    buffer = (wintypes.BYTE * len(encoded)).from_buffer_copy(encoded)
    record = _Credential(CredentialBlobSize=len(encoded), CredentialBlob=ctypes.cast(buffer, ctypes.POINTER(wintypes.BYTE)))
    targets, freed = [], []

    def read(target, kind, flags, output):
        targets.append(target)
        ctypes.cast(output, ctypes.POINTER(ctypes.POINTER(_Credential)))[0] = ctypes.pointer(record)
        return True

    manager._functions = (read, None, None, freed.append)
    assert manager.get(key) == "fabricated-dummy-value"
    assert manager.exists(key) is True
    assert targets == ["OpenPilot/ModelProvider/" + key.split(":")[-1]] * 2
    assert len(freed) == 2
    buffer[0] = 255
    with pytest.raises(ModelProviderError) as malformed:
        manager.get(key)
    assert malformed.value.code == "CREDENTIAL_READ_FAILED" and len(freed) == 3


def test_missing_credential_is_not_substituted_with_any_fallback(monkeypatch):
    manager = WindowsCredentialManager()
    manager._functions = (lambda *args: False, None, lambda *args: False, None)
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 1168, raising=False)
    key = reference()
    assert manager.get(key) is None and manager.exists(key) is False
    manager.delete(key)
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 5, raising=False)
    for call, code in ((lambda: manager.get(key), "CREDENTIAL_READ_FAILED"), (lambda: manager.delete(key), "CREDENTIAL_DELETE_FAILED")):
        with pytest.raises(ModelProviderError) as error:
            call()
        assert error.value.code == code


def test_write_uses_generic_current_user_native_record_and_clears_the_temporary_buffer(monkeypatch):
    manager = WindowsCredentialManager()
    writes, cleared = [], []
    original_memset = ctypes.memset

    def write(pointer, flags):
        record = ctypes.cast(pointer, ctypes.POINTER(_Credential)).contents
        writes.append((record.Type, record.Persist, record.TargetName, ctypes.string_at(record.CredentialBlob, record.CredentialBlobSize).decode("utf-8")))
        return True

    def clear(buffer, value, count):
        cleared.append(count)
        return original_memset(buffer, value, count)

    monkeypatch.setattr(ctypes, "memset", clear)
    manager._functions = (None, write, None, None)
    manager.put(reference(), "dummy-write-value")
    assert writes[0][0:2] == (1, 2) and writes[0][2].startswith("OpenPilot/ModelProvider/")
    assert writes[0][3] == "dummy-write-value" and cleared == [len("dummy-write-value".encode("utf-8"))]


def test_credential_limit_is_2048_utf8_bytes_including_multibyte_text():
    manager = WindowsCredentialManager()
    writes = []
    manager._functions = (None, lambda *args: writes.append(True) or True, None, None)
    manager.put(reference(), "x" * 2048)
    manager.put(reference(), "字" * 682)
    with pytest.raises(ModelProviderError) as too_large:
        manager.put(reference(), "字" * 683)
    assert too_large.value.code == "INVALID_CREDENTIAL" and len(writes) == 2


def test_platform_unavailability_fails_closed_without_creating_memory_or_file_fallback(monkeypatch):
    import openpilot_runtime.model_provider.credentials as credentials
    monkeypatch.setattr(credentials.sys, "platform", "unsupported-test-platform")
    with pytest.raises(ModelProviderError) as error:
        WindowsCredentialManager().put(reference(), "fixture-value")
    assert error.value.code == "CREDENTIAL_STORE_UNAVAILABLE"
