"""Windows Credential Manager only; no file, database or environment fallback."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import sys
from typing import Protocol

from .contracts import CREDENTIAL_PREFIX, ModelProviderError, credential_reference

_TARGET_PREFIX = "OpenPilot/ModelProvider/"
_CRED_TYPE_GENERIC = 1
_CRED_PERSIST_LOCAL_MACHINE = 2
_ERROR_NOT_FOUND = 1168
_MAX_CREDENTIAL_BYTES = 2048


class CredentialManager(Protocol):
    def get(self, reference: str) -> str | None: ...
    def put(self, reference: str, secret: str) -> None: ...
    def delete(self, reference: str) -> None: ...
    def exists(self, reference: str) -> bool: ...


class _Credential(ctypes.Structure):
    _fields_ = [
        ("Flags", wintypes.DWORD), ("Type", wintypes.DWORD), ("TargetName", wintypes.LPWSTR),
        ("Comment", wintypes.LPWSTR), ("LastWritten", wintypes.FILETIME),
        ("CredentialBlobSize", wintypes.DWORD), ("CredentialBlob", ctypes.POINTER(wintypes.BYTE)),
        ("Persist", wintypes.DWORD), ("AttributeCount", wintypes.DWORD), ("Attributes", ctypes.c_void_p),
        ("TargetAlias", wintypes.LPWSTR), ("UserName", wintypes.LPWSTR),
    ]


def validated_secret(secret: str) -> bytes:
    try:
        if not isinstance(secret, str) or not secret or any(ord(item) < 32 or ord(item) == 127 or 0xD800 <= ord(item) <= 0xDFFF for item in secret):
            raise ValueError()
        encoded = secret.encode("utf-8")
        if len(encoded) > _MAX_CREDENTIAL_BYTES:
            raise ValueError()
        return encoded
    except (ValueError, UnicodeError):
        raise ModelProviderError("INVALID_CREDENTIAL", "A non-empty, bounded credential without control characters is required.") from None


class WindowsCredentialManager:
    def __init__(self):
        self._functions = None

    @staticmethod
    def _target(reference: str) -> str:
        credential_reference(reference)
        return _TARGET_PREFIX + reference[len(CREDENTIAL_PREFIX):]

    def _api(self):
        if self._functions is not None:
            return self._functions
        if sys.platform != "win32":
            raise ModelProviderError("CREDENTIAL_STORE_UNAVAILABLE", "Windows Credential Manager is unavailable on this platform.")
        try:
            library = ctypes.WinDLL("advapi32", use_last_error=True)
            read, write, delete, free = library.CredReadW, library.CredWriteW, library.CredDeleteW, library.CredFree
            read.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.POINTER(_Credential)))
            read.restype = wintypes.BOOL
            write.argtypes, write.restype = (ctypes.POINTER(_Credential), wintypes.DWORD), wintypes.BOOL
            delete.argtypes, delete.restype = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD), wintypes.BOOL
            free.argtypes, free.restype = (ctypes.c_void_p,), None
            self._functions = (read, write, delete, free)
            return self._functions
        except (OSError, AttributeError):
            raise ModelProviderError("CREDENTIAL_STORE_UNAVAILABLE", "Windows Credential Manager could not be initialized.") from None

    def _read(self, reference: str, *, include_secret: bool):
        target = self._target(reference)
        read, _, _, free = self._api()
        result = ctypes.POINTER(_Credential)()
        if not read(target, _CRED_TYPE_GENERIC, 0, ctypes.byref(result)):
            if ctypes.get_last_error() == _ERROR_NOT_FOUND:
                return None if include_secret else False
            raise ModelProviderError("CREDENTIAL_READ_FAILED", "The channel credential could not be read.")
        try:
            if not include_secret:
                return True
            credential = result.contents
            if credential.CredentialBlobSize > _MAX_CREDENTIAL_BYTES:
                raise ValueError()
            data = ctypes.string_at(credential.CredentialBlob, credential.CredentialBlobSize)
            secret = data.decode("utf-8")
            validated_secret(secret)
            return secret
        except (ValueError, UnicodeError, ModelProviderError):
            raise ModelProviderError("CREDENTIAL_READ_FAILED", "The stored channel credential is invalid.") from None
        finally:
            free(result)

    def get(self, reference: str) -> str | None:
        return self._read(reference, include_secret=True)

    def exists(self, reference: str) -> bool:
        return self._read(reference, include_secret=False)

    def put(self, reference: str, secret: str) -> None:
        target, data = self._target(reference), validated_secret(secret)
        _, write, _, _ = self._api()
        buffer = (wintypes.BYTE * len(data)).from_buffer_copy(data)
        credential = _Credential(
            Type=_CRED_TYPE_GENERIC, TargetName=target, CredentialBlobSize=len(data),
            CredentialBlob=ctypes.cast(buffer, ctypes.POINTER(wintypes.BYTE)),
            Persist=_CRED_PERSIST_LOCAL_MACHINE, UserName="OpenPilot",
        )
        try:
            if not write(ctypes.byref(credential), 0):
                raise ModelProviderError("CREDENTIAL_WRITE_FAILED", "The channel credential could not be stored securely.")
        finally:
            ctypes.memset(buffer, 0, len(data))

    def delete(self, reference: str) -> None:
        target = self._target(reference)
        _, _, delete, _ = self._api()
        if not delete(target, _CRED_TYPE_GENERIC, 0) and ctypes.get_last_error() != _ERROR_NOT_FOUND:
            raise ModelProviderError("CREDENTIAL_DELETE_FAILED", "The channel credential could not be deleted.")
