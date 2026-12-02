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
"""Platform-boundary tests for Windows Credential Manager access."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

import ingestion.credentials as credentials
from ingestion.credentials import (
    CredentialDeleteError,
    CredentialReadError,
    CredentialWriteError,
    SecretValue,
    WindowsCredentialDeleter,
    WindowsCredentialReader,
    WindowsCredentialWriter,
)


@pytest.fixture
def non_windows_boundary(monkeypatch: pytest.MonkeyPatch) -> None:
    """Expose a non-Windows platform and forbid every native library load."""
    monkeypatch.setattr(credentials, "os", SimpleNamespace(name="posix"))

    def unexpected_native_load(*_args: object, **_kwargs: object) -> None:
        pytest.fail("non-Windows credential access attempted to load a native library")

    monkeypatch.setattr(credentials.ctypes, "WinDLL", unexpected_native_load, raising=False)


def test_windows_credential_reader_fails_closed_off_windows(
    non_windows_boundary: None,
) -> None:
    with pytest.raises(CredentialReadError, match="unavailable"):
        WindowsCredentialReader().read("fixture-target")


def test_windows_credential_writer_fails_closed_off_windows(
    non_windows_boundary: None,
) -> None:
    with pytest.raises(CredentialWriteError, match="unavailable"):
        WindowsCredentialWriter().write("fixture-target", SecretValue("fixture-secret"))


def test_windows_credential_deleter_fails_closed_off_windows(
    non_windows_boundary: None,
) -> None:
    with pytest.raises(CredentialDeleteError, match="unavailable"):
        WindowsCredentialDeleter().delete("fixture-target")


def test_windows_credential_deleter_rejects_blank_or_control_target() -> None:
    deleter = WindowsCredentialDeleter()
    with pytest.raises(CredentialDeleteError, match="non-empty printable"):
        deleter.delete("   ")
    with pytest.raises(CredentialDeleteError, match="non-empty printable"):
        deleter.delete("target\nbad")


def test_windows_credential_deleter_maps_not_found_and_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeCredDelete:
        argtypes: list[object]
        restype: object

        def __init__(self, result: int) -> None:
            self._result = result

        def __call__(self, _target: str, _cred_type: int, _flags: int) -> int:
            return self._result

    monkeypatch.setattr(
        credentials,
        "_load_windows_library",
        lambda _name: SimpleNamespace(CredDeleteW=FakeCredDelete(1)),
    )
    assert WindowsCredentialDeleter().delete("cortex-spike") is True

    monkeypatch.setattr(
        credentials,
        "_load_windows_library",
        lambda _name: SimpleNamespace(CredDeleteW=FakeCredDelete(0)),
    )
    monkeypatch.setattr(credentials, "_windows_last_error", lambda: 1168)
    assert WindowsCredentialDeleter().delete("cortex-spike") is False

    monkeypatch.setattr(credentials, "_windows_last_error", lambda: 5)
    with pytest.raises(CredentialDeleteError, match="system error 5"):
        WindowsCredentialDeleter().delete("cortex-spike")
