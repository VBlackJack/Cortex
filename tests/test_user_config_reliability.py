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
"""Rendering of the lock timeout and creation of the config under the mutation lock."""

from __future__ import annotations

import dataclasses
import threading
from pathlib import Path
from typing import Any

import filelock
import pytest

import user_config
from confluence_writer.constants import CONFIG_MUTATION_LOCK_SUFFIX
from user_config import CortexConfigError, load_user_config

_THREAD_JOIN_TIMEOUT_SECONDS = 10.0
_SHORT_LOCK_TIMEOUT_SECONDS = 0.2
_DEFAULT_TIMEOUT_LINE = "write_lock_timeout_seconds = 30\n"


def _config(tmp_path: Path, timeout: float | None = None) -> user_config.CortexUserConfig:
    source = tmp_path / "source.toml"
    source.write_text('schema_version = 1\nkb_path = "kb"\n', encoding="utf-8")
    config = load_user_config(path=source, environ={})
    if timeout is not None:
        config = dataclasses.replace(config, write_lock_timeout_seconds=timeout)
    return config


def test_default_timeout_renders_byte_identically(tmp_path: Path) -> None:
    assert _DEFAULT_TIMEOUT_LINE in user_config.render_user_config(_config(tmp_path))


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (30.0, "30"),
        (0.5, "0.5"),
        (12.3456789, "12.3456789"),
        (1234567.0, "1234567.0"),
        (1234567.5, "1234567.5"),
    ],
)
def test_timeout_renders_exactly_and_round_trips(
    tmp_path: Path, value: float, expected: str
) -> None:
    config = _config(tmp_path, value)

    rendered = user_config.render_user_config(config)

    assert f"write_lock_timeout_seconds = {expected}\n" in rendered
    target = tmp_path / "round" / "config.toml"
    assert user_config.write_user_config_atomic(target, config) is True
    assert load_user_config(path=target, environ={}).write_lock_timeout_seconds == value


def _lock_path(target: Path) -> Path:
    return target.with_name(target.name + CONFIG_MUTATION_LOCK_SUFFIX)


def test_atomic_write_waits_for_a_concurrent_creator_and_does_not_overwrite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _config(tmp_path)
    target = tmp_path / "written" / "config.toml"
    target.parent.mkdir()
    holder = filelock.FileLock(_lock_path(target))
    holder.acquire()
    waiting = threading.Event()
    real_acquire = filelock.FileLock.acquire

    def signalling_acquire(self: filelock.FileLock, *args: Any, **kwargs: Any) -> Any:
        waiting.set()
        return real_acquire(self, *args, **kwargs)

    monkeypatch.setattr(filelock.FileLock, "acquire", signalling_acquire)
    outcome: list[bool] = []
    worker = threading.Thread(
        target=lambda: outcome.append(user_config.write_user_config_atomic(target, config)),
        daemon=True,
    )
    worker.start()
    # The writer has passed its first existence check and is about to take the lock;
    # the competing creator wins while it is blocked there.
    assert waiting.wait(_THREAD_JOIN_TIMEOUT_SECONDS)
    target.write_text("schema_version = 1\n# creator\n", encoding="utf-8")
    holder.release()
    worker.join(_THREAD_JOIN_TIMEOUT_SECONDS)

    assert not worker.is_alive()
    assert outcome == [False]
    assert "# creator" in target.read_text(encoding="utf-8")


def test_atomic_write_reports_a_lock_that_stays_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _config(tmp_path)
    target = tmp_path / "written" / "config.toml"
    target.parent.mkdir()
    monkeypatch.setattr(
        user_config, "DEFAULT_CONFIG_MUTATION_LOCK_TIMEOUT_SECONDS", _SHORT_LOCK_TIMEOUT_SECONDS
    )
    holder = filelock.FileLock(_lock_path(target))
    with holder:
        with pytest.raises(CortexConfigError, match="Another process"):
            user_config.write_user_config_atomic(target, config)

    assert not target.exists()
    assert user_config.write_user_config_atomic(target, config) is True
