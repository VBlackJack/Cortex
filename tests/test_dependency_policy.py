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
"""Bind the audited pins to the advisories the CI scan suppresses.

The four chromadb advisories were assessed against one exact chromadb release:
they all need the ChromaDB HTTP server, which Cortex never starts.

The four orjson advisories were assessed against one exact orjson release. They
sit in `loads` and `dumps`. chromadb is the only runtime package that requires
orjson, it mentions it only in its HTTP client and server code, and the embedded
client Cortex uses calls none of it. The tests below check those three facts.

The pillow advisory was assessed against one exact pillow release. It sits in
the integer divide and modulo of ImageMath, which neither Cortex nor any package
that requires pillow mentions.

Each assessment is only valid for the version it was made against, so bumping a
pin must fail here and force the ignore list to be re-derived. The release
workflow replays the CI scan, so both workflows must suppress the same
advisories for the same lock file.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from importlib import metadata
from importlib.util import find_spec
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

_REPO_ROOT = Path(__file__).resolve().parent.parent
_WORKFLOWS = _REPO_ROOT / ".github" / "workflows"
_AUDITED_CHROMADB_PIN = "chromadb==1.5.7"
_AUDITED_ORJSON_PIN = "orjson==3.13.0"
_AUDITED_PILLOW_PIN = "pillow==13.0.0"
# The public module of the affected code and the compiled one behind it.
_IMAGEMATH_RE = re.compile(r"ImageMath|_imagingmath")
# Directories of the repository that hold no Cortex production source.
_NON_SOURCE_DIRECTORIES = frozenset({"tests", "local", "build", "venv", "site-packages"})
_ORJSON_LOCK_FILES = ("requirements.lock", "requirements-dev.lock")
# Files of the audited chromadb release that mention orjson: its HTTP clients
# and its HTTP server, none of which the embedded client runs.
_CHROMADB_ORJSON_SOURCES = frozenset(
    {
        "api/async_fastapi.py",
        "api/base_http_client.py",
        "api/fastapi.py",
        "server/fastapi/__init__.py",
    }
)
_STUB_TIMEOUT_SECONDS = 120
_MINIMUM_PILLOW_VERSION = Version("13.0.0")
_LOCK_FILES = ("requirements.lock", "requirements-dev.lock", "requirements-model.lock")
_CHROMADB_ADVISORIES = frozenset(
    {
        "PYSEC-2026-311",
        "CVE-2026-45830",
        "CVE-2026-45831",
        "CVE-2026-45833",
    }
)
_ORJSON_ADVISORIES = frozenset(
    {
        "PYSEC-2026-4403",
        "PYSEC-2026-4404",
        "PYSEC-2026-4405",
        "PYSEC-2026-4406",
    }
)
_PILLOW_ADVISORIES = frozenset({"CVE-2026-137940"})
_APPLICATION_ADVISORIES = _CHROMADB_ADVISORIES | _ORJSON_ADVISORIES | _PILLOW_ADVISORIES
_ASSESSED_BY_LOCK = {
    "requirements.lock": _APPLICATION_ADVISORIES,
    "requirements-dev.lock": _APPLICATION_ADVISORIES,
    "requirements-model.lock": _PILLOW_ADVISORIES,
}
_ASSESSED_ADVISORIES = frozenset().union(*_ASSESSED_BY_LOCK.values())
_AUDIT_INVOCATION_RE = re.compile(
    r"pip_audit -r (?P<lock>\S+)(?P<ignores>(?:\s*\\\s*--ignore-vuln\s+\S+)*)"
)
_IGNORE_RE = re.compile(r"--ignore-vuln\s+(\S+)")
# Runs the embedded operations in a fresh interpreter where `orjson` is replaced,
# before anything is imported, by a module that records every function used.
_STUB_SCENARIO = """
import json
import sys
import types
from pathlib import Path

calls = []
stub = types.ModuleType("orjson")


def _stub_attribute(name):
    if name.startswith("__"):
        raise AttributeError(name)

    def _record(*args, **kwargs):
        calls.append(name)
        return b"{}"

    return _record


stub.__getattr__ = _stub_attribute
sys.modules["orjson"] = stub

from chroma_client import create_persistent_client
from chromadb.api.types import EmbeddingFunction
from lexical_index import prepare_lexical_index


class LengthEmbedding(EmbeddingFunction):
    def __init__(self):
        pass

    def __call__(self, input):
        return [[float(len(text)), 1.0] for text in input]

    @staticmethod
    def name():
        return "length-embedding"

    def get_config(self):
        return {}

    @staticmethod
    def build_from_config(config):
        return LengthEmbedding()


root = Path(sys.argv[1])
embedding = LengthEmbedding()
client = create_persistent_client(root / "chroma")
collection = client.get_or_create_collection("probe", embedding_function=embedding)
collection.upsert(ids=["a"], documents=["alpha note"], metadatas=[{"path": "a.md"}])
queried = collection.query(query_texts=["alpha"], n_results=1, where={"path": "a.md"})
read = collection.get(where={"path": "a.md"}, include=["documents", "metadatas"])
collection.update(ids=["a"], documents=["beta note"])
updated = collection.get(ids=["a"])["documents"]
collection.modify(metadata={"revision": 2})
client.get_collection("probe", embedding_function=embedding)
lexical = prepare_lexical_index(collection, root / "lexical.db")
collection.delete(ids=["a"])
remaining = collection.count()
client.delete_collection("probe")
client.close()

lexical.replace_file([{"id": "a", "text": "alpha note", "metadata": {"path": "a.md"}}])
hits = lexical.search("alpha")

print(
    json.dumps(
        {
            "stub_bound": sys.modules["chromadb.api.base_http_client"].json is stub,
            "queried": queried["ids"],
            "read": read["documents"],
            "updated": updated,
            "remaining": remaining,
            "hits": [hit["id"] for hit in hits],
            "calls": calls,
        }
    )
)
"""


def _requirements() -> list[str]:
    return (_REPO_ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()


def _workflow(name: str = "ci.yml") -> str:
    return (_WORKFLOWS / name).read_text(encoding="utf-8")


def _ignores_by_lock(workflow: str) -> dict[str, frozenset[str]]:
    invocations: dict[str, frozenset[str]] = {}
    for match in _AUDIT_INVOCATION_RE.finditer(workflow):
        lock = match.group("lock")
        assert lock not in invocations, f"{lock} is audited twice in one workflow."
        invocations[lock] = frozenset(_IGNORE_RE.findall(match.group("ignores")))
    return invocations


def test_chromadb_pin_matches_the_assessed_release() -> None:
    assert _AUDITED_CHROMADB_PIN in _requirements(), (
        "The chromadb pin changed. Re-audit the suppressed advisories in ci.yml "
        f"against the new release before updating {_AUDITED_CHROMADB_PIN!r} here."
    )


def test_orjson_pin_matches_the_assessed_release_in_every_lock() -> None:
    for lock in _ORJSON_LOCK_FILES:
        lines = (_REPO_ROOT / lock).read_text(encoding="utf-8").splitlines()
        pins = [line.split()[0] for line in lines if line.startswith("orjson==")]
        assert pins == [_AUDITED_ORJSON_PIN], (
            f"The orjson pin in {lock} changed to {pins!r}. Check whether the "
            "new release fixes the suppressed advisories and re-audit them "
            f"before updating {_AUDITED_ORJSON_PIN!r} here."
        )


def test_chromadb_uses_orjson_only_in_its_http_code() -> None:
    assert f"chromadb=={metadata.version('chromadb')}" == _AUDITED_CHROMADB_PIN
    spec = find_spec("chromadb")
    assert spec is not None and spec.origin is not None
    package = Path(spec.origin).parent
    mentioning = {
        path.relative_to(package).as_posix()
        for path in package.rglob("*.py")
        if "orjson" in path.read_text(encoding="utf-8")
    }
    assert mentioning == _CHROMADB_ORJSON_SOURCES


def test_only_chromadb_requires_orjson_outside_an_extra() -> None:
    requiring = set()
    for distribution in metadata.distributions():
        for text in distribution.requires or []:
            requirement = Requirement(text)
            if canonicalize_name(requirement.name) != "orjson":
                continue
            if "extra" not in str(requirement.marker or ""):
                requiring.add(canonicalize_name(distribution.metadata["Name"]))
    assert requiring == {"chromadb"}


def test_embedded_chroma_and_lexical_operations_never_call_orjson(
    tmp_path: Path,
) -> None:
    environment = {
        name: value for name, value in os.environ.items() if not name.startswith("CORTEX_")
    }
    for name in ("USERPROFILE", "HOME", "LOCALAPPDATA", "APPDATA"):
        environment[name] = str(tmp_path)
    environment["PYTHONPATH"] = str(_REPO_ROOT)

    completed = subprocess.run(
        [sys.executable, "-c", _STUB_SCENARIO, str(tmp_path)],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        timeout=_STUB_TIMEOUT_SECONDS,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout.splitlines()[-1]) == {
        "stub_bound": True,
        "queried": [["a"]],
        "read": ["alpha note"],
        "updated": ["beta note"],
        "remaining": 0,
        "hits": ["a"],
        "calls": [],
    }


def _requirers(dependency: str) -> set[str]:
    """Installed distributions that declare `dependency`, extras included."""
    requiring = set()
    for distribution in metadata.distributions():
        for text in distribution.requires or []:
            if canonicalize_name(Requirement(text).name) == dependency:
                requiring.add(canonicalize_name(distribution.metadata["Name"]))
    return requiring


def _imagemath_mentions(distribution: str) -> set[str]:
    """Python files of one installed distribution that mention ImageMath."""
    files = metadata.distribution(distribution).files
    assert files, f"No installed file list for {distribution}."
    return {
        f"{distribution}: {file}"
        for file in files
        if file.suffix == ".py"
        and _IMAGEMATH_RE.search(Path(file.locate()).read_text(encoding="utf-8", errors="replace"))
    }


def test_pillow_pin_matches_the_assessed_release_in_every_lock() -> None:
    for lock in _LOCK_FILES:
        lines = (_REPO_ROOT / lock).read_text(encoding="utf-8").splitlines()
        pins = [line.split()[0] for line in lines if line.startswith("pillow==")]
        assert pins == [_AUDITED_PILLOW_PIN], (
            f"The pillow pin in {lock} changed to {pins!r}. Check whether the "
            "new release fixes the suppressed advisory and re-audit it before "
            f"updating {_AUDITED_PILLOW_PIN!r} here."
        )


def test_no_distribution_requiring_pillow_mentions_imagemath() -> None:
    # Control: the search does find the module in pillow itself.
    assert _imagemath_mentions("pillow"), "The ImageMath search finds nothing."
    requiring = _requirers("pillow")
    assert {"fastembed", "pdfplumber"} <= requiring
    mentions = set().union(*(_imagemath_mentions(name) for name in requiring))
    assert mentions == set()


def test_no_cortex_source_mentions_imagemath() -> None:
    sources = [
        path
        for path in _REPO_ROOT.rglob("*.py")
        if not any(
            part.startswith((".", "dist")) or part in _NON_SOURCE_DIRECTORIES
            for part in path.relative_to(_REPO_ROOT).parts[:-1]
        )
    ]
    assert _REPO_ROOT / "indexer.py" in sources
    mentions = [
        path.relative_to(_REPO_ROOT).as_posix()
        for path in sources
        if _IMAGEMATH_RE.search(path.read_text(encoding="utf-8"))
    ]
    assert mentions == []


def test_pillow_is_at_least_v13_in_every_lock() -> None:
    for lock in _LOCK_FILES:
        lines = (_REPO_ROOT / lock).read_text(encoding="utf-8").splitlines()
        pins = [line.split()[0] for line in lines if line.startswith("pillow==")]
        assert len(pins) == 1, f"Expected one Pillow pin in {lock}, found {pins!r}."
        version = Version(pins[0].split("==", 1)[1])
        assert version >= _MINIMUM_PILLOW_VERSION, (
            f"Pillow in {lock} ({version}) must stay >= {_MINIMUM_PILLOW_VERSION}."
        )


def test_build_backend_pin_matches_the_locked_toolchain() -> None:
    """The wheel is built with --no-isolation from requirements-dev.lock.

    `python -m build --no-isolation` checks `[build-system] requires` against the
    installed environment and stops on any mismatch, so the setuptools pin declared in
    pyproject.toml must be the one the dev lock installs. 2026.1021.01 failed there after
    a lock refresh moved setuptools while pyproject still required the previous version.
    """
    pyproject = (_REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    declared = re.search(r'requires = \["setuptools==(?P<version>[^"]+)"\]', pyproject)
    assert declared is not None, "pyproject.toml must pin setuptools in [build-system]."
    lines = (_REPO_ROOT / "requirements-dev.lock").read_text(encoding="utf-8").splitlines()
    locked = [line.split()[0] for line in lines if line.startswith("setuptools==")]
    assert locked == [f"setuptools=={declared.group('version')}"], (
        "The build backend pin in pyproject.toml must equal the setuptools version "
        f"requirements-dev.lock installs; declared {declared.group('version')!r}, "
        f"locked {locked!r}."
    )


def test_ci_suppresses_exactly_the_assessed_advisories() -> None:
    suppressed = set(_IGNORE_RE.findall(_workflow()))
    assert suppressed == _ASSESSED_ADVISORIES, (
        "The pip-audit ignore list drifted from the assessed advisories. Record "
        "the new assessment in ci.yml and in this test together."
    )


def test_ci_audits_every_lock_with_its_assessed_ignores() -> None:
    assert _ignores_by_lock(_workflow()) == _ASSESSED_BY_LOCK


def test_release_audit_suppresses_the_same_advisories_as_ci() -> None:
    ci = _ignores_by_lock(_workflow("ci.yml"))
    release = _ignores_by_lock(_workflow("release.yml"))
    assert set(ci) == set(_LOCK_FILES), f"ci.yml audits {sorted(ci)}."
    assert release == ci, (
        "release.yml replays the CI vulnerability scan; its pip-audit ignore "
        "lists must match ci.yml lock file by lock file."
    )


def test_every_workflow_declares_least_privilege_permissions() -> None:
    workflows = sorted((_REPO_ROOT / ".github" / "workflows").glob("*.yml"))
    assert workflows, "No workflow was discovered."
    missing = [
        path.name
        for path in workflows
        if not re.search(r"^permissions:", path.read_text(encoding="utf-8"), re.MULTILINE)
    ]
    assert not missing, f"Workflows without a top-level permissions block: {missing}"
