# Copyright 2026 Julien Bombled
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Read-only Windows Credential Manager access and expiry assessment."""

from __future__ import annotations

import ctypes
import logging
import os
from collections.abc import Callable
from ctypes import wintypes
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol, cast, final

from ingestion.constants import (
    ACTION_RENEW_CREDENTIAL,
    ERROR_AUTH_EXPIRED,
    ERROR_AUTH_EXPIRES_SOON,
)
from ingestion.models import HealthStatus

_CRED_TYPE_GENERIC = 1
_CRED_PERSIST_LOCAL_MACHINE = 2
_ERROR_NOT_FOUND = 1168
CORTEX_CREDENTIAL_USER_NAME = "Cortex"
_LOG = logging.getLogger("cortex.ingestion.credentials")


def _load_windows_library(name: str) -> ctypes.CDLL | None:
    """Load one Windows library without exposing platform-only ctypes attributes."""
    if os.name != "nt":
        return None
    loader = cast(
        "Callable[..., ctypes.CDLL] | None",
        getattr(ctypes, "WinDLL", None),
    )
    if loader is None:
        return None
    return loader(name, use_last_error=True)


def _windows_last_error() -> int:
    """Return the native Windows error code, or zero if ctypes cannot provide it."""
    getter = cast(
        "Callable[[], int] | None",
        getattr(ctypes, "get_last_error", None),
    )
    return getter() if getter is not None else 0


class CredentialReadError(RuntimeError):
    """Raised without secret material when a credential cannot be read."""


class CredentialWriteError(RuntimeError):
    """Raised without secret material when a credential cannot be stored."""


class CredentialDeleteError(RuntimeError):
    """Raised without secret material when a credential cannot be deleted."""


@final
class SecretValue:
    """A secret value whose string representations are always redacted."""

    def __init__(self, value: str) -> None:
        """Wrap a non-empty value read from the operating-system vault."""
        if not value:
            raise CredentialReadError("Windows Credential Manager returned an empty value.")
        self._value = value

    def reveal(self) -> str:
        """Return the value only to the source adapter that needs authentication."""
        return self._value

    def __repr__(self) -> str:
        return "SecretValue('[REDACTED]')"

    def __str__(self) -> str:
        return "[REDACTED]"


class CredentialReader(Protocol):
    """Read a generic credential without offering any write operation."""

    def read(self, target_name: str) -> SecretValue:
        """Read one named credential from the operating-system vault."""
        ...


class CredentialWriter(Protocol):
    """Store a generic credential without accepting clear text as a CLI argument."""

    def write(self, target_name: str, secret: SecretValue) -> None:
        """Write one named credential to the operating-system vault."""
        ...


class CredentialDeleter(Protocol):
    """Remove a generic credential without exposing secret material."""

    def delete(self, target_name: str) -> bool:
        """Delete one named credential; return False when already absent."""
        ...


class CredentialOwnerReader(Protocol):
    """Read who wrote a generic credential, never its secret."""

    def read_user_name(self, target_name: str) -> str | None:
        """Return the stored UserName, or None when the credential is absent."""
        ...


class _CredentialW(ctypes.Structure):
    _fields_ = [
        ("Flags", wintypes.DWORD),
        ("Type", wintypes.DWORD),
        ("TargetName", wintypes.LPWSTR),
        ("Comment", wintypes.LPWSTR),
        ("LastWritten", wintypes.FILETIME),
        ("CredentialBlobSize", wintypes.DWORD),
        ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
        ("Persist", wintypes.DWORD),
        ("AttributeCount", wintypes.DWORD),
        ("Attributes", ctypes.c_void_p),
        ("TargetAlias", wintypes.LPWSTR),
        ("UserName", wintypes.LPWSTR),
    ]


@final
class WindowsCredentialReader:
    """Read generic credentials through the native CredReadW API."""

    def read(self, target_name: str) -> SecretValue:
        """Read one generic credential and free the native allocation."""
        advapi32 = _load_windows_library("Advapi32.dll")
        if advapi32 is None:
            raise CredentialReadError("Windows Credential Manager is unavailable.")
        if not target_name.strip():
            raise CredentialReadError("Credential target name must not be empty.")
        credential_pointer = ctypes.POINTER(_CredentialW)()
        cred_read = advapi32.CredReadW
        cred_read.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.POINTER(ctypes.POINTER(_CredentialW)),
        ]
        cred_read.restype = wintypes.BOOL
        cred_free = advapi32.CredFree
        cred_free.argtypes = [ctypes.c_void_p]
        cred_free.restype = None
        if not cred_read(
            target_name,
            _CRED_TYPE_GENERIC,
            0,
            ctypes.byref(credential_pointer),
        ):
            error_code = _windows_last_error()
            _LOG.error(
                "credential_read_failed target=%s system_error=%d",
                target_name,
                error_code,
            )
            raise CredentialReadError(
                f"Windows Credential Manager read failed with system error {error_code}."
            )
        try:
            credential = credential_pointer.contents
            raw = ctypes.string_at(
                credential.CredentialBlob,
                credential.CredentialBlobSize,
            )
            try:
                value = raw.decode("utf-16-le")
            except UnicodeDecodeError:
                value = raw.decode("utf-8", errors="strict")
            _LOG.info("credential_read_succeeded target=%s", target_name)
            return SecretValue(value)
        finally:
            cred_free(credential_pointer)


@final
class WindowsCredentialOwnerReader:
    """Read only the UserName of a generic credential through CredReadW."""

    def read_user_name(self, target_name: str) -> str | None:
        """Return the stored UserName ('' when unset), or None when absent.

        The secret blob is never copied out of the native allocation.

        Raises:
            CredentialReadError: when the vault is unavailable or the read fails.
        """
        advapi32 = _load_windows_library("Advapi32.dll")
        if advapi32 is None:
            raise CredentialReadError("Windows Credential Manager is unavailable.")
        if not target_name.strip():
            raise CredentialReadError("Credential target name must not be empty.")
        credential_pointer = ctypes.POINTER(_CredentialW)()
        cred_read = advapi32.CredReadW
        cred_read.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.POINTER(ctypes.POINTER(_CredentialW)),
        ]
        cred_read.restype = wintypes.BOOL
        cred_free = advapi32.CredFree
        cred_free.argtypes = [ctypes.c_void_p]
        cred_free.restype = None
        if not cred_read(target_name, _CRED_TYPE_GENERIC, 0, ctypes.byref(credential_pointer)):
            error_code = _windows_last_error()
            if error_code == _ERROR_NOT_FOUND:
                return None
            _LOG.error(
                "credential_owner_read_failed target=%s system_error=%d",
                target_name,
                error_code,
            )
            raise CredentialReadError(
                f"Windows Credential Manager read failed with system error {error_code}."
            )
        try:
            user_name = credential_pointer.contents.UserName
            return user_name if user_name is not None else ""
        finally:
            cred_free(credential_pointer)


@final
class WindowsCredentialWriter:
    """Write generic credentials through the native CredWriteW API."""

    def write(self, target_name: str, secret: SecretValue) -> None:
        """Persist one UTF-16 generic credential for the current Windows user."""
        advapi32 = _load_windows_library("Advapi32.dll")
        if advapi32 is None:
            raise CredentialWriteError("Windows Credential Manager is unavailable.")
        if not target_name.strip():
            raise CredentialWriteError("Credential target name must not be empty.")
        raw = secret.reveal().encode("utf-16-le", errors="strict")
        if len(raw) > 2560:
            raise CredentialWriteError("Credential value exceeds the Windows generic limit.")
        blob = ctypes.create_string_buffer(raw)
        credential = _CredentialW()
        credential.Type = _CRED_TYPE_GENERIC
        credential.TargetName = target_name
        credential.Comment = "Cortex Confluence personal access token"
        credential.CredentialBlobSize = len(raw)
        credential.CredentialBlob = ctypes.cast(blob, ctypes.POINTER(ctypes.c_ubyte))
        credential.Persist = _CRED_PERSIST_LOCAL_MACHINE
        credential.UserName = CORTEX_CREDENTIAL_USER_NAME
        cred_write = advapi32.CredWriteW
        cred_write.argtypes = [ctypes.POINTER(_CredentialW), wintypes.DWORD]
        cred_write.restype = wintypes.BOOL
        if not cred_write(ctypes.byref(credential), 0):
            error_code = _windows_last_error()
            _LOG.error(
                "credential_write_failed target=%s system_error=%d",
                target_name,
                error_code,
            )
            raise CredentialWriteError(
                f"Windows Credential Manager write failed with system error {error_code}."
            )
        _LOG.info("credential_write_succeeded target=%s", target_name)


@final
class WindowsCredentialDeleter:
    """Remove generic credentials through the native CredDeleteW API."""

    def delete(self, target_name: str) -> bool:
        """Delete one named generic credential; return False when already absent."""
        cleaned = target_name.strip()
        if not cleaned or any(ord(ch) < 32 for ch in target_name):
            raise CredentialDeleteError(
                "Credential target name must be a non-empty printable value."
            )
        advapi32 = _load_windows_library("Advapi32.dll")
        if advapi32 is None:
            raise CredentialDeleteError("Windows Credential Manager is unavailable.")
        cred_delete = advapi32.CredDeleteW
        cred_delete.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
        cred_delete.restype = wintypes.BOOL
        if cred_delete(cleaned, _CRED_TYPE_GENERIC, 0):
            _LOG.info("credential_delete_succeeded target=%s", cleaned)
            return True
        error_code = _windows_last_error()
        if error_code == _ERROR_NOT_FOUND:
            _LOG.info("credential_delete_absent target=%s", cleaned)
            return False
        _LOG.error(
            "credential_delete_failed target=%s system_error=%d",
            cleaned,
            error_code,
        )
        raise CredentialDeleteError(
            f"Windows Credential Manager delete failed with system error {error_code}."
        )


@dataclass(frozen=True)
class CredentialCheck:
    """Credential availability and expiry without serialized secret material."""

    status: HealthStatus
    error_code: str | None
    action_required: str | None
    secret: SecretValue | None


def check_credential(
    reader: CredentialReader,
    *,
    target_name: str,
    auth_expires_at: datetime,
    warning_days: int,
    now: datetime,
) -> CredentialCheck:
    """Read a secret and fail closed when its declared lifetime has ended."""
    if warning_days < 1:
        raise ValueError("warning_days must be at least one")
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must include a UTC offset")
    if auth_expires_at.tzinfo is None or auth_expires_at.utcoffset() is None:
        raise ValueError("auth_expires_at must include a UTC offset")
    secret = reader.read(target_name)
    if auth_expires_at <= now:
        _LOG.error(
            "credential_expired target=%s auth_expires_at=%s",
            target_name,
            auth_expires_at.isoformat(),
        )
        return CredentialCheck(
            status=HealthStatus.ERROR,
            error_code=ERROR_AUTH_EXPIRED,
            action_required=ACTION_RENEW_CREDENTIAL,
            secret=None,
        )
    if auth_expires_at - now <= timedelta(days=warning_days):
        _LOG.warning(
            "credential_expires_soon target=%s auth_expires_at=%s warning_days=%d",
            target_name,
            auth_expires_at.isoformat(),
            warning_days,
        )
        return CredentialCheck(
            status=HealthStatus.DEGRADED,
            error_code=ERROR_AUTH_EXPIRES_SOON,
            action_required=ACTION_RENEW_CREDENTIAL,
            secret=secret,
        )
    _LOG.info(
        "credential_valid target=%s auth_expires_at=%s",
        target_name,
        auth_expires_at.isoformat(),
    )
    return CredentialCheck(
        status=HealthStatus.OK,
        error_code=None,
        action_required=None,
        secret=secret,
    )


__all__ = [
    "CORTEX_CREDENTIAL_USER_NAME",
    "CredentialCheck",
    "CredentialDeleteError",
    "CredentialDeleter",
    "CredentialOwnerReader",
    "CredentialReadError",
    "CredentialReader",
    "CredentialWriteError",
    "CredentialWriter",
    "SecretValue",
    "WindowsCredentialDeleter",
    "WindowsCredentialOwnerReader",
    "WindowsCredentialReader",
    "WindowsCredentialWriter",
    "check_credential",
]
