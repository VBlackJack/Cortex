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
"""Atomic generation and fail-closed ingestion tests."""

from __future__ import annotations

import ctypes
import hashlib
import os
import stat
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from ingestion.constants import ERROR_ATTEMPT_IN_PROGRESS
from ingestion.engine import GenerationEngine
from ingestion.models import (
    CollectedArtifact,
    CollectedDocument,
    DocumentFailure,
    DocumentStatus,
    GenerationAttempt,
    HealthCounts,
    HealthStatus,
    SourceHealth,
    TombstoneKind,
)
from ingestion.storage import IngestionStorage, IngestionStorageError

_NOW = datetime(2026, 8, 3, 12, 0, tzinfo=UTC)
_WORKER = Path(__file__).parent / "fixtures" / "ingestion_publish_worker.py"


def _storage(tmp_path: Path, retention: int = 2) -> IngestionStorage:
    return IngestionStorage(tmp_path / "state", "doc", retention)


def test_storage_rejects_free_form_source_kind() -> None:
    with pytest.raises(IngestionStorageError, match="unsupported source_kind"):
        IngestionStorage(Path("state"), "typo", retention_generations=2)


def _document(source_uid: str, body: bytes | None = None) -> CollectedDocument:
    content = body if body is not None else f"content for {source_uid}\n".encode()
    return CollectedDocument(
        source_uid=source_uid,
        path=f"published/{source_uid}.md",
        content=content,
    )


def _publish_initial(storage: IngestionStorage) -> str:
    result = GenerationEngine(storage).run(
        GenerationAttempt(
            documents=(_document("document-1"), _document("document-2")),
            remote_seen_source_uids=frozenset({"document-1", "document-2"}),
            enumeration_complete=True,
            enumeration_succeeded=True,
        ),
        now=_NOW,
    )
    assert result.published
    assert result.generation_id is not None
    return result.generation_id


def _filesystem_name(path: Path) -> str:
    assert os.name == "nt"
    root = Path(path.resolve().anchor)
    filesystem = ctypes.create_unicode_buffer(32)
    kernel32 = ctypes.WinDLL("Kernel32.dll", use_last_error=True)
    success = kernel32.GetVolumeInformationW(
        str(root),
        None,
        0,
        None,
        None,
        None,
        filesystem,
        len(filesystem),
    )
    assert success
    return filesystem.value


@pytest.mark.skipif(
    os.name != "nt",
    reason="process-kill durability contract requires the Windows NTFS implementation",
)
def test_killed_process_preserves_served_generation_and_coherent_health(
    tmp_path: Path,
) -> None:
    assert _filesystem_name(tmp_path) == "NTFS"
    storage = _storage(tmp_path)
    original_id = _publish_initial(storage)
    original_manifest = storage.load_current_manifest()
    ready = tmp_path / "ready.txt"
    process = subprocess.Popen(
        [sys.executable, str(_WORKER), str(storage.root), str(ready)],
        cwd=Path(__file__).parents[1],
    )
    deadline = time.monotonic() + 10.0
    while not ready.exists() and process.poll() is None and time.monotonic() < deadline:
        time.sleep(0.05)
    assert ready.exists()
    process.kill()
    assert process.wait(timeout=10.0) != 0

    assert storage.current_generation_id() == original_id
    assert storage.load_current_manifest() == original_manifest
    health = storage.load_health()
    assert health is not None
    assert health.status is HealthStatus.DEGRADED
    assert health.error_code == ERROR_ATTEMPT_IN_PROGRESS

    # A new process-equivalent engine must recover without serving the abandoned staging tree.
    recovered_storage = _storage(tmp_path)
    recovered = GenerationEngine(recovered_storage).run(
        GenerationAttempt(
            documents=(_document("document-1", b"recovered\n"),),
            remote_seen_source_uids=frozenset({"document-1"}),
            enumeration_complete=True,
            enumeration_succeeded=True,
        ),
        now=_NOW + timedelta(days=1),
    )
    assert recovered.published
    assert recovered_storage.current_generation_id() == recovered.generation_id
    assert recovered.health.status is HealthStatus.OK


def test_existing_failure_is_carried_forward_stale_and_new_failure_is_absent(
    tmp_path: Path,
) -> None:
    storage = _storage(tmp_path)
    initial_id = _publish_initial(storage)
    original = storage.document_path(initial_id, "published/document-1.md").read_bytes()

    result = GenerationEngine(storage).run(
        GenerationAttempt(
            documents=(_document("document-2", b"updated\n"),),
            failures=(
                DocumentFailure(source_uid="document-1", error_code="conversion_failed"),
                DocumentFailure(source_uid="document-new", error_code="conversion_failed"),
            ),
            remote_seen_source_uids=frozenset({"document-1", "document-2", "document-new"}),
            enumeration_complete=True,
            enumeration_succeeded=True,
        ),
        now=_NOW + timedelta(hours=1),
    )

    assert result.generation_id is not None
    manifest = storage.load_current_manifest()
    assert manifest is not None
    by_uid = {document.source_uid: document for document in manifest.documents}
    assert by_uid["document-1"].status is DocumentStatus.STALE
    assert "document-new" not in by_uid
    assert (
        storage.document_path(
            result.generation_id,
            "published/document-1.md",
        ).read_bytes()
        == original
    )
    assert result.health.counts == HealthCounts(
        seen=3,
        converted=1,
        failed=2,
        carry_forward=1,
        tombstones=0,
    )


def test_partial_enumeration_creates_zero_tombstones_and_preserves_documents(
    tmp_path: Path,
) -> None:
    storage = _storage(tmp_path)
    _publish_initial(storage)

    GenerationEngine(storage).run(
        GenerationAttempt(
            documents=(_document("document-2", b"updated\n"),),
            remote_seen_source_uids=frozenset({"document-2"}),
            enumeration_complete=False,
            enumeration_succeeded=True,
        ),
        now=_NOW + timedelta(hours=1),
    )

    manifest = storage.load_current_manifest()
    health = storage.load_health()
    assert manifest is not None
    assert health is not None
    assert manifest.tombstones == ()
    assert {document.source_uid for document in manifest.documents} == {
        "document-1",
        "document-2",
    }
    assert health.counts.tombstones == 0


def test_reappearing_document_supersedes_its_tombstone(tmp_path: Path) -> None:
    storage = _storage(tmp_path)
    _publish_initial(storage)
    engine = GenerationEngine(storage)
    engine.run(
        GenerationAttempt(
            remote_seen_source_uids=frozenset({"document-2"}),
            enumeration_complete=True,
            enumeration_succeeded=True,
        ),
        now=_NOW + timedelta(hours=1),
    )
    deleted = storage.load_current_manifest()
    assert deleted is not None
    assert any(
        item.source_uid == "document-1" and item.kind is TombstoneKind.DOCUMENT
        for item in deleted.tombstones
    )

    engine.run(
        GenerationAttempt(
            documents=(_document("document-1", b"restored\n"),),
            remote_seen_source_uids=frozenset({"document-1", "document-2"}),
            enumeration_complete=True,
            enumeration_succeeded=True,
        ),
        now=_NOW + timedelta(hours=2),
    )
    restored = storage.load_current_manifest()
    assert restored is not None
    assert {item.source_uid for item in restored.documents} == {
        "document-1",
        "document-2",
    }
    assert all(item.source_uid != "document-1" for item in restored.tombstones)


def test_failed_or_threshold_attempt_preserves_pointer_and_manifest(tmp_path: Path) -> None:
    storage = _storage(tmp_path)
    initial_id = _publish_initial(storage)
    manifest_path = storage.generation_path(initial_id) / "manifest.json"
    manifest_hash = hashlib.sha256(manifest_path.read_bytes()).hexdigest()

    result = GenerationEngine(storage).run(
        GenerationAttempt(
            enumeration_complete=False,
            enumeration_succeeded=True,
            failure_threshold_exceeded=True,
        ),
        now=_NOW + timedelta(hours=1),
    )

    assert not result.published
    assert storage.current_generation_id() == initial_id
    assert hashlib.sha256(manifest_path.read_bytes()).hexdigest() == manifest_hash
    assert result.health.status is HealthStatus.ERROR


def test_source_tombstone_blocks_documents_while_disabled(tmp_path: Path) -> None:
    storage = _storage(tmp_path)
    _publish_initial(storage)
    engine = GenerationEngine(storage)
    engine.run(
        GenerationAttempt(
            documents=(_document("document-1", b"ignored\n"),),
            remote_seen_source_uids=frozenset({"document-1"}),
            enumeration_complete=True,
            enumeration_succeeded=True,
            source_disabled=True,
        ),
        now=_NOW + timedelta(hours=1),
    )
    disabled = storage.load_current_manifest()
    assert disabled is not None
    assert disabled.documents == ()
    assert len(disabled.tombstones) == 1
    assert disabled.tombstones[0].kind is TombstoneKind.SOURCE

    engine.run(
        GenerationAttempt(
            documents=(_document("document-1", b"restored\n"),),
            remote_seen_source_uids=frozenset({"document-1"}),
            enumeration_complete=True,
            enumeration_succeeded=True,
        ),
        now=_NOW + timedelta(hours=2),
    )
    enabled = storage.load_current_manifest()
    assert enabled is not None
    assert [document.source_uid for document in enabled.documents] == ["document-1"]
    assert enabled.tombstones == ()


def test_retention_runs_only_after_successful_publication(tmp_path: Path) -> None:
    storage = _storage(tmp_path, retention=2)
    engine = GenerationEngine(storage)
    for index in range(3):
        engine.run(
            GenerationAttempt(
                documents=(_document("document-1", f"version {index}\n".encode()),),
                remote_seen_source_uids=frozenset({"document-1"}),
                enumeration_complete=True,
                enumeration_succeeded=True,
            ),
            now=_NOW + timedelta(hours=index),
        )
        time.sleep(0.01)
    retained = [
        path
        for path in storage.generations_root.iterdir()
        if path.is_dir() and not path.name.startswith(".pending-")
    ]
    assert len(retained) == 2


def test_retention_failure_preserves_committed_generation_and_reports_maintenance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = _storage(tmp_path, retention=1)
    previous = _publish_initial(storage)

    def refuse_cleanup(*args: object, **kwargs: object) -> None:
        raise PermissionError("retention denied")

    monkeypatch.setattr("ingestion.storage._remove_file", refuse_cleanup)
    result = GenerationEngine(storage).run(GenerationAttempt(
        documents=(_document("document-1", b"new"),),
        remote_seen_source_uids=frozenset({"document-1"}),
        enumeration_complete=True, enumeration_succeeded=True,
    ), now=_NOW + timedelta(hours=1))
    assert result.published
    assert result.generation_id != previous
    assert storage.current_generation_id() == result.generation_id
    assert result.health.status == HealthStatus.DEGRADED
    assert result.health.error_code == "retention_cleanup_failed"
    assert result.health.last_success_at == _NOW + timedelta(hours=1)
    assert result.health.action_required is not None
    assert storage.load_health() == result.health


def test_health_is_independent_from_immutable_manifest(tmp_path: Path) -> None:
    storage = _storage(tmp_path)
    generation_id = _publish_initial(storage)
    manifest_path = storage.generation_path(generation_id) / "manifest.json"
    before = manifest_path.read_bytes()
    storage.write_health(
        SourceHealth(
            schema_version=1,
            source_kind="doc",
            last_attempt_at=_NOW + timedelta(days=1),
            last_success_at=_NOW,
            remote_cursor=None,
            auth_expires_at=None,
            status=HealthStatus.ERROR,
            error_code="remote_unavailable",
            action_required=None,
            counts=HealthCounts(),
        )
    )
    assert manifest_path.read_bytes() == before


def test_disk_full_before_pointer_preserves_previous_then_recovers(tmp_path: Path) -> None:
    import errno

    storage = _storage(tmp_path)
    previous = _publish_initial(storage)
    before = storage.current_pointer_path.read_bytes()
    attempt = GenerationAttempt(
        documents=(_document("document-1", b"new\n"),),
        remote_seen_source_uids=frozenset({"document-1"}),
        enumeration_complete=True, enumeration_succeeded=True,
    )

    def full_disk() -> None:
        raise OSError(errno.ENOSPC, "Injected disk full before pointer publication")

    with pytest.raises(OSError):
        GenerationEngine(storage).run(attempt, now=_NOW + timedelta(hours=1),
                                      before_pointer_switch=full_disk)
    assert storage.current_pointer_path.read_bytes() == before
    assert storage.current_generation_id() == previous
    recovered = GenerationEngine(_storage(tmp_path)).run(attempt, now=_NOW + timedelta(hours=2))
    assert recovered.published
    assert storage.current_generation_id() == recovered.generation_id


def test_network_enumeration_failure_then_retry_does_not_delete_sources(tmp_path: Path) -> None:
    storage = _storage(tmp_path)
    previous = _publish_initial(storage)
    failed = GenerationEngine(storage).run(GenerationAttempt(
        documents=(), remote_seen_source_uids=frozenset(),
        enumeration_complete=False, enumeration_succeeded=False,
    ), now=_NOW + timedelta(hours=1))
    assert not failed.published
    assert storage.current_generation_id() == previous
    recovered = GenerationEngine(_storage(tmp_path)).run(GenerationAttempt(
        documents=(_document("document-1"), _document("document-2")),
        remote_seen_source_uids=frozenset({"document-1", "document-2"}),
        enumeration_complete=True, enumeration_succeeded=True,
    ), now=_NOW + timedelta(hours=2))
    assert recovered.published
    assert recovered.health.counts.tombstones == 0


@pytest.mark.parametrize(
    "path",
    ["C:/escape.md", "C:" + chr(92) + "escape.md", "../escape.md"],
)
def test_collected_document_rejects_windows_absolute_or_traversal_paths(path: str) -> None:
    with pytest.raises(ValueError, match="normalized relative POSIX path"):
        CollectedDocument(source_uid="document-1", path=path, content=b"fixture\n")


def _publish(storage: IngestionStorage, index: int) -> str:
    result = GenerationEngine(storage).run(
        GenerationAttempt(
            documents=(_document("document-1", f"version {index}\n".encode()),),
            remote_seen_source_uids=frozenset({"document-1"}),
            enumeration_complete=True,
            enumeration_succeeded=True,
        ),
        now=_NOW + timedelta(hours=index),
    )
    assert result.published and result.generation_id is not None
    assert result.health.error_code is None
    time.sleep(0.01)
    return result.generation_id


def _foreign_folder(storage: IngestionStorage, kind: str, age_seconds: int) -> Path:
    """Make a folder that is no generation, dated ``age_seconds`` from now."""
    folder = storage.generations_root / f"my-{kind}"
    folder.mkdir(parents=True)
    (folder / "notes.txt").write_text("mine\n", encoding="utf-8")
    manifest = folder / "manifest.json"
    if kind == "invalid":
        manifest.write_text("{}", encoding="utf-8")
    elif kind == "not-text":
        manifest.write_bytes(b"\xff\xfe\x00")
    elif kind == "folder":
        manifest.mkdir()
    elif kind == "other-identifier":
        other = storage.current_generation_id()
        assert other is not None
        manifest.write_bytes((storage.generation_path(other) / "manifest.json").read_bytes())
    stamp = time.time() + age_seconds
    os.utime(folder, (stamp, stamp))
    return folder


@pytest.mark.parametrize("age_seconds", [3600, -3600], ids=["newer", "older"])
@pytest.mark.parametrize(
    "kind", ["no-manifest", "invalid", "not-text", "folder", "other-identifier"]
)
def test_retention_leaves_a_folder_that_is_no_generation(
    tmp_path: Path, kind: str, age_seconds: int
) -> None:
    storage = _storage(tmp_path, retention=2)
    first = _publish(storage, 0)
    foreign = _foreign_folder(storage, kind, age_seconds)

    second = _publish(storage, 1)
    third = _publish(storage, 2)

    assert (foreign / "notes.txt").read_text(encoding="utf-8") == "mine\n"
    assert not storage.generation_path(first).exists()
    assert sorted(path.name for path in storage.generations_root.iterdir()) == sorted(
        [foreign.name, second, third]
    )
    assert storage.current_generation_id() == third


def test_retention_goes_on_past_a_folder_that_cannot_be_looked_at(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    storage = _storage(tmp_path, retention=1)
    first = _publish(storage, 0)
    closed = _foreign_folder(storage, "no-manifest", 3600)
    original = Path.is_dir

    def refuse(self: Path) -> bool:
        if self == closed:
            raise PermissionError("Access is denied")
        return original(self)

    monkeypatch.setattr(Path, "is_dir", refuse)
    with caplog.at_level("INFO", logger="cortex"):
        caplog.clear()
        second = _publish(storage, 1)

    assert not storage.generation_path(first).exists()
    assert storage.generation_path(second).exists()
    assert closed.exists()
    about_it = [record for record in caplog.records if "retention_left" in record.message]
    assert [record.levelname for record in about_it] == ["INFO"]


_ARTIFACT = "published/attachments/document-1/scheme.bin"
_PAGE = "published/document-1.md"


def _publish_with_artifact(storage: IngestionStorage, index: int) -> str:
    content = f"version {index}\n".encode()
    document = CollectedDocument(
        source_uid="document-1",
        path=_PAGE,
        content=content,
        artifacts=(CollectedArtifact(path=_ARTIFACT, content=content),),
    )
    result = GenerationEngine(storage).run(
        GenerationAttempt(
            documents=(document,),
            remote_seen_source_uids=frozenset({"document-1"}),
            enumeration_complete=True,
            enumeration_succeeded=True,
        ),
        now=_NOW + timedelta(hours=index),
    )
    assert result.published and result.generation_id is not None
    assert result.health.error_code is None
    time.sleep(0.01)
    return result.generation_id


def _publish_many(storage: IngestionStorage, start: int, count: int = 5) -> None:
    for index in range(start, start + count):
        _publish_with_artifact(storage, index)


def _link_folder(link: Path, target: Path) -> None:
    """Link a folder to another the way a person can without any privilege."""
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


def _tree(folder: Path) -> dict[str, bytes]:
    return {
        path.relative_to(folder).as_posix(): path.read_bytes()
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


def test_retention_deletes_only_what_the_manifest_lists(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    storage = _storage(tmp_path, retention=2)
    first = storage.generation_path(_publish_with_artifact(storage, 0))
    saved = [
        "notes beside the manifest.txt",
        "documents/saved by me.docx",
        "documents/my folder/deep/keep.txt",
        "documents/published/remarks.md",
        "documents/published/attachments/document-1/mine.bin",
        # The name of a listed page, at a place the manifest does not list.
        "published/document-1.md",
    ]
    for name in saved:
        (first / name).parent.mkdir(parents=True, exist_ok=True)
        (first / name).write_bytes(f"mine: {name}\n".encode())
    before = {name: (first / name).read_bytes() for name in saved}

    with caplog.at_level("INFO", logger="cortex.ingestion.storage"):
        _publish_many(storage, 1)

    assert _tree(first) == before
    assert not (first / "manifest.json").exists()
    assert f"generation_id={first.name} files={len(saved)}" in caplog.text
    assert not any(Path(name).name in caplog.text for name in saved if "document-1" not in name)


def test_retention_removes_an_ordinary_old_generation_whole(tmp_path: Path) -> None:
    storage = _storage(tmp_path, retention=1)
    first = storage.generation_path(_publish_with_artifact(storage, 0))

    _publish_with_artifact(storage, 1)

    assert not first.exists()


def test_retention_removes_read_only_and_renamed_case_pages(tmp_path: Path) -> None:
    storage = _storage(tmp_path, retention=1)
    first = storage.generation_path(_publish_with_artifact(storage, 0))
    documents = first / "documents"
    (documents / _ARTIFACT).chmod(stat.S_IREAD)
    (first / "manifest.json").chmod(stat.S_IREAD)
    renamed = documents / "published" / "DOCUMENT-1.MD"
    (documents / _PAGE).rename(renamed)

    _publish_with_artifact(storage, 1)

    # Where the case of a name counts, the renamed file is not the listed one.
    assert renamed.exists() == (os.path.normcase("A") == "A")
    assert not (documents / _ARTIFACT).exists()
    assert not (first / "manifest.json").exists()


def test_retention_removes_the_empty_folders_of_an_old_generation(tmp_path: Path) -> None:
    storage = _storage(tmp_path, retention=1)
    first = storage.generation_path(_publish_with_artifact(storage, 0))
    (first / "documents" / "empty of mine" / "below").mkdir(parents=True)
    empty = storage.generations_root / "my-empty-folder"
    empty.mkdir()

    _publish_with_artifact(storage, 1)

    assert not first.exists()
    assert not empty.exists()


def test_retention_empties_the_folders_around_a_saved_file(tmp_path: Path) -> None:
    storage = _storage(tmp_path, retention=1)
    first = storage.generation_path(_publish_with_artifact(storage, 0))
    (first / "documents" / "saved.docx").write_bytes(b"mine")

    _publish_with_artifact(storage, 1)

    assert sorted(path.relative_to(first).as_posix() for path in first.rglob("*")) == [
        "documents",
        "documents/saved.docx",
    ]


def test_retention_keeps_the_manifest_while_a_listed_file_cannot_go(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = _storage(tmp_path, retention=3)
    first, second = (
        storage.generation_path(_publish_with_artifact(storage, index)) for index in (0, 1)
    )
    _publish_with_artifact(storage, 2)
    storage = _storage(tmp_path, retention=1)
    held = second / "documents" / _PAGE
    unlink = Path.unlink

    def refuse_one(path: Path, missing_ok: bool = False) -> None:
        if path == held:
            raise PermissionError("held by a program")
        unlink(path, missing_ok=missing_ok)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", refuse_one)
        with pytest.raises(PermissionError):
            storage.purge_old_generations(dry_run=False)

    assert held.exists()
    assert not (second / "documents" / _ARTIFACT).exists()
    assert storage.load_manifest(second.name)
    assert not first.exists(), "one held file does not stop the other generations"

    storage.purge_old_generations(dry_run=False)

    assert not second.exists()


def test_retention_takes_up_a_folder_that_a_program_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = _storage(tmp_path, retention=1)
    first = storage.generation_path(_publish_with_artifact(storage, 0))
    held = first / "documents" / "published"
    rmdir = Path.rmdir

    def refuse_one(path: Path) -> None:
        if path == held:
            raise PermissionError("current folder of a program")
        rmdir(path)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "rmdir", refuse_one)
        _publish_with_artifact(storage, 1)

    assert held.is_dir()
    assert _tree(first) == {}

    _publish_with_artifact(storage, 2)

    assert not first.exists()


@pytest.mark.parametrize("place", ["documents", "documents/published", "documents/mine"])
def test_retention_never_follows_a_link_inside_a_generation(tmp_path: Path, place: str) -> None:
    storage = _storage(tmp_path, retention=1)
    first = storage.generation_path(_publish_with_artifact(storage, 0))
    outside = tmp_path / "outside"
    link = first / place
    if link.exists():
        link.rename(outside)
    else:
        outside.mkdir()
        (outside / "mine.txt").write_bytes(b"mine\n")
    _link_folder(link, outside)
    before = _tree(outside)

    _publish_many(storage, 1, count=3)

    assert before and _tree(outside) == before
    assert os.path.lexists(link)


def test_retention_leaves_a_generation_folder_that_is_a_link(tmp_path: Path) -> None:
    storage = _storage(tmp_path, retention=1)
    first = storage.generation_path(_publish_with_artifact(storage, 0))
    outside = tmp_path / "outside"
    first.rename(outside)
    _link_folder(first, outside)
    before = _tree(outside)

    _publish_many(storage, 1, count=3)

    assert _tree(outside) == before
    assert os.path.lexists(first)


def test_retention_dry_run_changes_nothing(tmp_path: Path) -> None:
    storage = _storage(tmp_path, retention=2)
    first = storage.generation_path(_publish_with_artifact(storage, 0))
    _publish_with_artifact(storage, 1)
    empty = storage.generations_root / "hollow" / "below"
    empty.mkdir(parents=True)
    before = _tree(storage.source_root)

    planned = _storage(tmp_path, retention=1).purge_old_generations(dry_run=True)

    assert planned == (first,)
    assert _tree(storage.source_root) == before
    assert empty.is_dir()
