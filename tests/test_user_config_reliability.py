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
"""Rendering of the write lock timeout."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

import user_config
from user_config import load_user_config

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
