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
"""Run real installers on real processes to prove an upgrade is one reversible step.

The rehearsal installer shares ``upgrade-guard.iss`` with the product installer.
It works only inside a temporary folder, on stand-in programs whose names no
installed Cortex uses, so that no mistake here can close a real one.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import shutil
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

import pytest

ROOT: Final[Path] = Path(__file__).resolve().parents[1]
WINDOWS_PACKAGING: Final[Path] = ROOT / "packaging" / "windows"
REHEARSAL_SCRIPT: Final[Path] = WINDOWS_PACKAGING / "upgrade-rehearsal.iss"
PROGRAM_SOURCE: Final[Path] = ROOT / "tests" / "fixtures" / "installer_rehearsal" / "program.cs"
SETUP_STAND_IN_SOURCE: Final[Path] = PROGRAM_SOURCE.with_name("setup_output.cs")
# Far below the lifetime of the child that holds the output open.
SETUP_WITH_HELD_OUTPUT_SECONDS: Final[int] = 30
REQUIRE_VARIABLE: Final[str] = "CORTEX_REQUIRE_INSTALLER_REHEARSAL"

CORTEX_EXE: Final[str] = "rh-cortex.exe"
COMPANION_EXE: Final[str] = "rh-companion.exe"
CONVERTER_EXE: Final[str] = "rh-converter.exe"
FOREIGN_EXE: Final[str] = "rh-foreign.exe"

OLD_VERSION: Final[str] = "2026.0101.01"
NEW_VERSION: Final[str] = "2026.0202.02"

SETUP_TIMEOUT_SECONDS: Final[int] = 90
COMPILE_TIMEOUT_SECONDS: Final[int] = 120
RELAUNCH_SECONDS: Final[float] = 0.2
CLIENT_LIFETIME_SECONDS: Final[str] = "4"
RETIRE_TIMEOUT_MS: Final[int] = 8000
LOCK_WAIT_MS: Final[int] = 2000
PAUSE_MS: Final[int] = 60000
NOTHING_CHANGED_EXIT: Final[int] = 7
SETUP_VARIABLES: Final[tuple[str, ...]] = (
    "CORTEX_KB_PATH",
    "CORTEX_INDEX_MODE",
    "CORTEX_INDEX_SECTIONS",
    "CORTEX_SERVER_MODE",
)
ABSENT_VALUE: Final[str] = "<absent>"
# What a person saved among the models: a file, and a folder of files.
MODEL_DOCUMENTS: Final[tuple[str, ...]] = ("mine.txt", "my folder/nested/notes.md")
RESTORED_SENTENCE: Final[str] = "The previous version is back in place."
ONE_SESSION_SENTENCE: Final[str] = "Sessions closed: 1."


def _program_files_compiler() -> Path:
    return Path(os.environ.get("PROGRAMFILES(X86)", "")) / "Inno Setup 6" / "ISCC.exe"


def _dotnet_compiler() -> Path:
    windows = Path(os.environ.get("WINDIR", ""))
    return windows / "Microsoft.NET" / "Framework64" / "v4.0.30319" / "csc.exe"


ISCC: Final[Path] = _program_files_compiler()
CSC: Final[Path] = _dotnet_compiler()

if sys.platform != "win32" or not (ISCC.is_file() and CSC.is_file()):
    _REASON = "the upgrade rehearsal needs Windows, Inno Setup 6 and the C# compiler"
    if os.environ.get(REQUIRE_VARIABLE) == "1":
        pytest.fail(f"{REQUIRE_VARIABLE}=1 but {_REASON}", pytrace=False)
    pytest.skip(_REASON, allow_module_level=True)


def _run_checked(command: list[str]) -> None:
    completed = subprocess.run(  # noqa: S603
        command,
        capture_output=True,
        text=True,
        errors="replace",
        check=False,
        timeout=COMPILE_TIMEOUT_SECONDS,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr


def _build_payload(root: Path, version: str) -> Path:
    """Compile the stand-in programs of one version and lay out its payload."""
    payload = root / f"payload-{version}"
    folders = {
        name: payload / name
        for name in ("cortex", "companion", "converters", "licenses", "models")
    }
    # Like the frozen build, the program folder holds the program and _internal only.
    folders["cortex"].mkdir(parents=True, exist_ok=True)
    folders["runtime"] = folders.pop("cortex") / "_internal"
    for folder in folders.values():
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "version.txt").write_text(version, encoding="ascii")

    stamp = root / f"build-{version}.cs"
    stamp.write_text(
        f'internal static class Build {{ public const string Version = "{version}"; }}\n',
        encoding="ascii",
    )
    weights = folders["models"] / "models--rehearsal" / "snapshots" / "weights.bin"
    weights.parent.mkdir(parents=True, exist_ok=True)
    weights.write_text(version, encoding="ascii")
    library = payload / "cortex" / "_internal" / "runtime.dll"
    _run_checked(
        [str(CSC), "/nologo", "/target:library", f"/out:{library}", str(stamp)]
    )
    program = payload / "cortex" / CORTEX_EXE
    _run_checked(
        [
            str(CSC),
            "/nologo",
            "/target:winexe",
            f"/out:{program}",
            str(PROGRAM_SOURCE),
            str(stamp),
        ]
    )
    shutil.copy2(program, folders["companion"] / COMPANION_EXE)
    shutil.copy2(program, folders["converters"] / CONVERTER_EXE)
    return payload


def _build_setup(root: Path, payload: Path, version: str, name: str, *defines: str) -> Path:
    output = root / f"setup-{name}"
    _run_checked(
        [
            str(ISCC),
            "/Qp",
            f"/O{output}",
            f"/DPayloadDir={payload}",
            f"/DPayloadVersion={version}",
            f"/DGuardCortexExe={CORTEX_EXE}",
            f"/DGuardCompanionExe={COMPANION_EXE}",
            f"/DGuardConverterExe={CONVERTER_EXE}",
            f"/DGuardRetireTimeoutMs={RETIRE_TIMEOUT_MS}",
            f"/DGuardLockWaitMs={LOCK_WAIT_MS}",
            "/DGuardSkipPackagedAppTest",
            *defines,
            str(REHEARSAL_SCRIPT),
        ]
    )
    return output / "rehearsal.exe"


@dataclass(frozen=True)
class Installers:
    payloads: dict[str, Path]
    old: Path
    new: Path
    new_failing: Path
    new_pausing: Path


@pytest.fixture(scope="module")
def installers(tmp_path_factory: pytest.TempPathFactory) -> Installers:
    root = tmp_path_factory.mktemp("rehearsal-build")
    payloads = {
        version: _build_payload(root, version) for version in (OLD_VERSION, NEW_VERSION)
    }
    new = payloads[NEW_VERSION]
    return Installers(
        payloads=payloads,
        old=_build_setup(root, payloads[OLD_VERSION], OLD_VERSION, "old"),
        new=_build_setup(root, new, NEW_VERSION, "new"),
        new_failing=_build_setup(root, new, NEW_VERSION, "failing", "/DCopyFault"),
        new_pausing=_build_setup(
            root, new, NEW_VERSION, "pausing", f"/DPauseBeforeProgram={PAUSE_MS}"
        ),
    )


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _tree(folder: Path) -> dict[str, str]:
    return {
        path.relative_to(folder).as_posix(): _digest(path)
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


def _save_documents(models: Path) -> dict[str, str]:
    for name in MODEL_DOCUMENTS:
        document = models / name
        document.parent.mkdir(parents=True, exist_ok=True)
        document.write_bytes(f"written by hand: {name}".encode())
    return {name: _digest(models / name) for name in MODEL_DOCUMENTS}


def _kill_tree(process: subprocess.Popen[bytes]) -> None:
    subprocess.run(  # noqa: S603
        ["taskkill", "/T", "/F", "/PID", str(process.pid)],  # noqa: S607
        capture_output=True,
        check=False,
        timeout=SETUP_TIMEOUT_SECONDS,
    )
    process.wait(timeout=SETUP_TIMEOUT_SECONDS)


@dataclass
class Sandbox:
    """One installation folder, its data folder and every process started for it."""

    root: Path
    processes: list[subprocess.Popen[bytes]]
    runs: int = 0
    variables: dict[str, str] = field(default_factory=dict)

    @property
    def app(self) -> Path:
        return self.root / "app"

    @property
    def data(self) -> Path:
        return self.root / "data"

    def start(self, program: Path, seconds: str = "60", cwd: Path | None = None) -> (
        subprocess.Popen[bytes]
    ):
        process = subprocess.Popen(  # noqa: S603
            [str(program), seconds], cwd=cwd or self.root
        )
        self.processes.append(process)
        return process

    def running(self, program: Path, cwd: Path | None = None) -> subprocess.Popen[bytes]:
        process = self.start(program, cwd=cwd)
        time.sleep(0.5)
        assert process.poll() is None, f"{program} did not stay alive"
        return process

    @contextlib.contextmanager
    def relaunching_client(self) -> Iterator[None]:
        """Behave like an AI application that restarts its server at once."""
        stop = threading.Event()

        def loop() -> None:
            while not stop.is_set():
                # Refused while the program is moved aside or half written.
                with contextlib.suppress(OSError):
                    self.start(self.app / CORTEX_EXE, CLIENT_LIFETIME_SECONDS)
                stop.wait(RELAUNCH_SECONDS)

        thread = threading.Thread(target=loop, daemon=True)
        thread.start()
        try:
            time.sleep(1)
            yield
        finally:
            stop.set()
            thread.join(timeout=SETUP_TIMEOUT_SECONDS)

    def command(self, program: Path, *switches: str) -> tuple[list[str], Path]:
        self.runs += 1
        log = self.root / f"setup-{self.runs}.log"
        return (
            [
                str(program),
                "/VERYSILENT",
                "/SUPPRESSMSGBOXES",
                "/NORESTART",
                f"/DIR={self.app}",
                f"/GUARDDATA={self.data}",
                f"/LOG={log}",
                *switches,
            ],
            log,
        )

    def environment(self) -> dict[str, str]:
        temporary = self.root / "tmp"
        temporary.mkdir(exist_ok=True)
        inherited = {
            name: value
            for name, value in os.environ.items()
            if name.upper() not in SETUP_VARIABLES
        }
        return {
            **inherited,
            **self.variables,
            "TEMP": str(temporary),
            "TMP": str(temporary),
        }

    def run(self, program: Path, *switches: str) -> tuple[int, str]:
        command, log = self.command(program, *switches)
        process = subprocess.Popen(command, env=self.environment())  # noqa: S603
        try:
            code = process.wait(timeout=SETUP_TIMEOUT_SECONDS)
        finally:
            if process.poll() is None:
                _kill_tree(process)
        return self.finished(program, code, log)

    def finished(self, program: Path, code: int, log: Path) -> tuple[int, str]:
        text = log.read_text(encoding="utf-8-sig", errors="replace") if log.is_file() else ""
        print(f"{program.parent.name} exit code {code}")
        return code, text

    def kill_before_the_last_file(self, program: Path) -> None:
        """Stop Setup and everything it started while the program is still missing."""
        command, _log = self.command(program)
        setup = subprocess.Popen(command, env=self.environment())  # noqa: S603
        try:
            self.wait_for(self.data / "paused", setup)
        finally:
            _kill_tree(setup)
        assert not (self.app / CORTEX_EXE).exists()
        assert (self.app / "upgrade-state.ini").is_file()
        (self.data / "paused").unlink()

    def wait_for(self, signal: Path, setup: subprocess.Popen[bytes]) -> None:
        deadline = time.monotonic() + SETUP_TIMEOUT_SECONDS
        while not signal.is_file():
            assert setup.poll() is None and time.monotonic() < deadline
            time.sleep(0.1)

    @contextlib.contextmanager
    def index_update(self) -> Iterator[None]:
        """Hold the index write lock as a running update does."""
        import msvcrt

        handle = os.open(self.data / "chroma_db.write.lock", os.O_RDWR | os.O_CREAT)
        try:
            msvcrt.locking(handle, msvcrt.LK_NBLCK, 1)
            yield
        finally:
            os.close(handle)

    def uninstall(self) -> str:
        code, log = self.run(self.app / "unins000.exe")
        assert code == 0, log
        # The first phase of the uninstaller removes itself after it returns.
        deadline = time.monotonic() + SETUP_TIMEOUT_SECONDS / 6
        while self.app.exists() and time.monotonic() < deadline:
            time.sleep(0.2)
        return log

    def install(self, program: Path) -> str:
        code, log = self.run(program)
        assert code == 0, log
        return log

    def assert_holds(
        self,
        payload: Path,
        *,
        restored: bool = False,
        documents: dict[str, str] | None = None,
    ) -> None:
        """Every installed file is the one of this payload, and nothing is left over.

        The licence texts and the models are overwritten in place, so a restored
        version only has to keep their folder and every model file. The documents
        a person saved among the models are unchanged in both cases.
        """
        installed = {
            name: digest
            for name, digest in _tree(self.app).items()
            if not name.startswith(("unins", "licenses/"))
        }
        assert (self.app / "licenses").is_dir()
        if not restored:
            assert _tree(self.app / "licenses") == _tree(payload / "licenses")
        expected = _tree(payload / "cortex")
        for source, target in (
            ("companion", "Companion"),
            ("converters", "Converters"),
        ):
            expected.update(
                {f"{target}/{name}": value for name, value in _tree(payload / source).items()}
            )
        assert installed == expected
        documents = documents or {}
        models = _tree(self.data / "models")
        shipped = _tree(payload / "models")
        if restored:
            assert set(models) == set(shipped) | set(documents)
            assert documents.items() <= models.items()
        else:
            assert models == {**shipped, **documents}
        self.assert_no_leftover()

    def assert_no_leftover(self) -> None:
        leftovers = [
            path
            for folder in (self.app, self.data)
            for path in folder.rglob("*")
            if ".retired" in path.name or path.name.startswith("upgrade-state")
        ]
        assert leftovers == []

    def installed_version(self) -> str:
        completed = subprocess.run(  # noqa: S603
            [str(self.app / CORTEX_EXE), "--version"],
            capture_output=True,
            text=True,
            check=True,
            timeout=SETUP_TIMEOUT_SECONDS,
        )
        return completed.stdout.strip()


@pytest.fixture
def sandbox(tmp_path: Path) -> Iterator[Sandbox]:
    box = Sandbox(root=tmp_path, processes=[])
    box.data.mkdir()
    try:
        yield box
    finally:
        for process in box.processes:
            if process.poll() is None:
                process.kill()
        for process in box.processes:
            process.wait(timeout=SETUP_TIMEOUT_SECONDS)


def test_upgrade_succeeds_while_a_client_keeps_relaunching(
    installers: Installers, sandbox: Sandbox
) -> None:
    sandbox.install(installers.old)
    client = sandbox.running(sandbox.app / CORTEX_EXE)
    companion = sandbox.running(
        sandbox.app / "Companion" / COMPANION_EXE, cwd=sandbox.app / "Companion"
    )

    with sandbox.relaunching_client():
        code, log = sandbox.run(installers.new)

    assert code == 0, log
    sandbox.assert_holds(installers.payloads[NEW_VERSION])
    assert client.poll() is not None
    assert companion.poll() is not None
    assert "Sessions closed:" in log


def test_failure_in_the_middle_of_the_copy_brings_the_old_version_back(
    installers: Installers, sandbox: Sandbox
) -> None:
    sandbox.install(installers.old)
    (sandbox.data / "copy-fault").mkdir()
    sandbox.running(sandbox.app / CORTEX_EXE)

    code, log = sandbox.run(installers.new_failing)

    assert code != 0, log
    sandbox.assert_holds(installers.payloads[OLD_VERSION], restored=True)
    assert sandbox.installed_version() == OLD_VERSION
    assert RESTORED_SENTENCE in log
    assert ONE_SESSION_SENTENCE in log


@pytest.mark.parametrize("next_run_fails", [False, True], ids=["then-succeeds", "then-fails"])
def test_setup_killed_before_the_last_file_is_recovered_by_the_next_run(
    installers: Installers, sandbox: Sandbox, next_run_fails: bool
) -> None:
    sandbox.install(installers.old)
    sandbox.kill_before_the_last_file(installers.new_pausing)

    if next_run_fails:
        (sandbox.data / "copy-fault").mkdir()
        code, log = sandbox.run(installers.new_failing)
        assert code != 0, log
        sandbox.assert_holds(installers.payloads[OLD_VERSION], restored=True)
    else:
        code, log = sandbox.run(installers.new)
        assert code == 0, log
        assert "Installed program replaced: yes" in log
        sandbox.assert_holds(installers.payloads[NEW_VERSION])


def test_a_folder_in_use_stops_setup_and_keeps_the_old_version(
    installers: Installers, sandbox: Sandbox
) -> None:
    sandbox.install(installers.old)
    foreign = sandbox.root / FOREIGN_EXE
    shutil.copy2(installers.payloads[OLD_VERSION] / "cortex" / CORTEX_EXE, foreign)
    holder = sandbox.running(foreign, cwd=sandbox.app / "_internal")
    sandbox.running(sandbox.app / CORTEX_EXE)

    code, log = sandbox.run(installers.new)

    assert code != 0, log
    assert f"could not replace {sandbox.app / '_internal'} ".lower() in log.lower()
    sandbox.assert_holds(installers.payloads[OLD_VERSION])
    assert holder.poll() is None
    # The text is built after the restore: it says how that ended.
    assert RESTORED_SENTENCE in log
    assert ONE_SESSION_SENTENCE in log


def test_a_cortex_running_from_another_folder_is_left_alone(
    installers: Installers, sandbox: Sandbox
) -> None:
    sandbox.install(installers.old)
    other = sandbox.root / "other"
    other.mkdir()
    shutil.copy2(installers.payloads[OLD_VERSION] / "cortex" / CORTEX_EXE, other)
    bystander = sandbox.running(other / CORTEX_EXE)

    code, log = sandbox.run(installers.new)

    assert code == 0, log
    assert bystander.poll() is None


def test_an_index_update_in_progress_changes_nothing(
    installers: Installers, sandbox: Sandbox
) -> None:
    sandbox.install(installers.old)
    client = sandbox.running(sandbox.app / CORTEX_EXE)
    with sandbox.index_update():
        code, log = sandbox.run(installers.new)

    assert code == NOTHING_CHANGED_EXIT, log
    assert client.poll() is None
    sandbox.assert_holds(installers.payloads[OLD_VERSION])


def test_an_index_update_that_starts_after_the_checks_stops_setup(
    installers: Installers, sandbox: Sandbox
) -> None:
    sandbox.install(installers.old)
    client = sandbox.running(sandbox.app / CORTEX_EXE)
    command, log_path = sandbox.command(installers.new, "/HOLDBEFORERETIRE=1")
    setup = subprocess.Popen(command, env=sandbox.environment())  # noqa: S603
    try:
        sandbox.wait_for(sandbox.data / "holding", setup)
        with sandbox.index_update():
            (sandbox.data / "resume").write_bytes(b"resume")
            code = setup.wait(timeout=SETUP_TIMEOUT_SECONDS)
    finally:
        if setup.poll() is None:
            _kill_tree(setup)
    code, log = sandbox.finished(installers.new, code, log_path)

    assert code != 0, log
    assert "An index update is running." in log
    assert client.poll() is None
    sandbox.assert_holds(installers.payloads[OLD_VERSION])


def test_a_silent_uninstall_waits_for_an_index_update_and_goes_on(
    installers: Installers, sandbox: Sandbox
) -> None:
    sandbox.install(installers.old)

    with sandbox.index_update():
        log = sandbox.uninstall()

    assert "an index update is running; continuing." in log
    assert not sandbox.app.exists(), log


def test_uninstall_after_a_killed_upgrade_restores_the_program_first(
    installers: Installers, sandbox: Sandbox
) -> None:
    sandbox.install(installers.old)
    sandbox.kill_before_the_last_file(installers.new_pausing)

    log = sandbox.uninstall()

    assert "Program present before the clean-up: yes" in log
    assert not sandbox.app.exists(), log


@pytest.mark.parametrize("previous", [None, "kept"], ids=["no-variable", "own-variable"])
def test_a_program_started_by_setup_inherits_none_of_its_variables(
    installers: Installers, sandbox: Sandbox, previous: str | None
) -> None:
    if previous is not None:
        sandbox.variables = {name: f"{previous}-{name}" for name in SETUP_VARIABLES}

    sandbox.install(installers.old)

    seen = (sandbox.data / "environment.txt").read_text(encoding="utf-8-sig").splitlines()
    assert seen == [
        f"{name}={sandbox.variables.get(name, ABSENT_VALUE)}" for name in SETUP_VARIABLES
    ]


def test_the_list_of_sections_is_cleaned(
    installers: Installers, sandbox: Sandbox
) -> None:
    code, log = sandbox.run(installers.old, "/SECTIONS=a, b,")

    assert code == 0, log
    assert "Sections: [a,b]" in log


def test_a_section_that_is_not_one_folder_is_refused_before_any_change(
    installers: Installers, sandbox: Sandbox
) -> None:
    sandbox.install(installers.old)
    client = sandbox.running(sandbox.app / CORTEX_EXE)

    for name in ("docs/2026", "..", "a?b"):
        code, log = sandbox.run(installers.new, f"/SECTIONS=notes,{name}")

        assert code == NOTHING_CHANGED_EXIT, log
        assert f'"{name}" cannot be used as a section.' in log
    assert client.poll() is None
    sandbox.assert_holds(installers.payloads[OLD_VERSION])


def test_a_first_installation_keeps_the_folders_of_the_user(
    installers: Installers, sandbox: Sandbox
) -> None:
    mine = [
        sandbox.app / folder / "mine.txt"
        for folder in ("Companion", "Converters", "_internal")
    ]
    for path in mine:
        path.parent.mkdir(parents=True)
        path.write_text("mine", encoding="ascii")

    log = sandbox.install(installers.old)

    assert [path.read_text(encoding="ascii") for path in mine] == ["mine"] * len(mine)
    assert "Installed program replaced: no" in log
    assert sandbox.installed_version() == OLD_VERSION
    sandbox.assert_no_leftover()


def test_uninstall_removes_the_folder_while_a_client_relaunches(
    installers: Installers, sandbox: Sandbox
) -> None:
    sandbox.install(installers.old)
    # A server that would outlive the uninstaller unless it is closed.
    client = sandbox.running(sandbox.app / CORTEX_EXE)

    with sandbox.relaunching_client():
        code, log = sandbox.run(sandbox.app / "unins000.exe")
        # The first phase of the uninstaller removes itself after it returns.
        deadline = time.monotonic() + SETUP_TIMEOUT_SECONDS / 6
        while sandbox.app.exists() and time.monotonic() < deadline:
            time.sleep(0.2)
        assert code == 0, log
        assert not sandbox.app.exists(), log
    assert client.poll() is not None


def test_leftovers_of_an_earlier_run_are_removed(
    installers: Installers, sandbox: Sandbox
) -> None:
    sandbox.install(installers.old)
    (sandbox.app / f"{CORTEX_EXE}.retired").write_bytes(b"leftover")
    folder = sandbox.app / "Companion.retired-1"
    folder.mkdir()
    (folder / "leftover.bin").write_bytes(b"leftover")

    sandbox.install(installers.new)

    sandbox.assert_holds(installers.payloads[NEW_VERSION])


def test_only_a_real_upgrade_reports_a_replaced_program(
    installers: Installers, sandbox: Sandbox
) -> None:
    assert "Installed program replaced: no" in sandbox.install(installers.old)
    assert "Installed program replaced: yes" in sandbox.install(installers.new)

    code, log = sandbox.run(sandbox.app / "unins000.exe")
    assert code == 0, log
    deadline = time.monotonic() + SETUP_TIMEOUT_SECONDS / 6
    while sandbox.app.exists() and time.monotonic() < deadline:
        time.sleep(0.2)

    assert "Installed program replaced: no" in sandbox.install(installers.new)


def test_installing_and_upgrading_keep_an_unrelated_licenses_file(
    installers: Installers, sandbox: Sandbox
) -> None:
    mine = sandbox.app / "licenses" / "mine.txt"
    mine.parent.mkdir(parents=True)
    mine.write_text("mine", encoding="ascii")

    sandbox.install(installers.old)
    assert mine.read_text(encoding="ascii") == "mine"

    sandbox.install(installers.new)
    assert mine.read_text(encoding="ascii") == "mine"


def test_upgrades_and_uninstall_keep_documents_saved_among_the_models(
    installers: Installers, sandbox: Sandbox
) -> None:
    sandbox.install(installers.old)
    documents = _save_documents(sandbox.data / "models")

    sandbox.install(installers.new)
    sandbox.assert_holds(installers.payloads[NEW_VERSION], documents=documents)
    sandbox.install(installers.new)
    sandbox.assert_holds(installers.payloads[NEW_VERSION], documents=documents)
    sandbox.uninstall()

    assert not sandbox.app.exists()
    assert _tree(sandbox.data / "models") == documents
    assert list(sandbox.data.glob("models.retired*")) == []


def test_a_blocked_upgrade_keeps_documents_saved_among_the_models(
    installers: Installers, sandbox: Sandbox
) -> None:
    sandbox.install(installers.old)
    documents = _save_documents(sandbox.data / "models")
    foreign = sandbox.root / FOREIGN_EXE
    shutil.copy2(installers.payloads[OLD_VERSION] / "cortex" / CORTEX_EXE, foreign)
    sandbox.running(foreign, cwd=sandbox.app / "_internal")

    code, log = sandbox.run(installers.new)

    assert code != 0, log
    sandbox.assert_holds(installers.payloads[OLD_VERSION], documents=documents)


def test_a_restored_upgrade_keeps_documents_and_every_model_file(
    installers: Installers, sandbox: Sandbox
) -> None:
    sandbox.install(installers.old)
    documents = _save_documents(sandbox.data / "models")
    (sandbox.data / "copy-fault").mkdir()

    code, log = sandbox.run(installers.new_failing)

    assert code != 0, log
    sandbox.assert_holds(
        installers.payloads[OLD_VERSION], restored=True, documents=documents
    )


def test_an_interrupted_upgrade_finished_by_the_next_setup_keeps_documents(
    installers: Installers, sandbox: Sandbox
) -> None:
    sandbox.install(installers.old)
    documents = _save_documents(sandbox.data / "models")
    sandbox.kill_before_the_last_file(installers.new_pausing)
    assert documents.items() <= _tree(sandbox.data / "models").items()

    sandbox.install(installers.new)

    sandbox.assert_holds(installers.payloads[NEW_VERSION], documents=documents)


def test_a_folder_named_like_retired_models_is_left_alone(
    installers: Installers, sandbox: Sandbox
) -> None:
    sandbox.install(installers.old)
    retired = sandbox.data / "models.retired"
    documents = _save_documents(retired)

    sandbox.install(installers.new)
    assert _tree(retired) == documents
    sandbox.uninstall()

    assert _tree(retired) == documents
    assert list(sandbox.data.glob("models.retired*")) == [retired]


def _is_junction(path: Path) -> bool:
    """Tell a junction from a folder, also on Python 3.11 that has no isjunction."""
    try:
        status = os.lstat(path)
    except FileNotFoundError:
        return False
    return getattr(status, "st_reparse_tag", 0) == stat.IO_REPARSE_TAG_MOUNT_POINT


def test_a_models_junction_stays_a_junction_and_receives_the_new_files(
    installers: Installers, sandbox: Sandbox
) -> None:
    import _winapi

    target = sandbox.root / "models elsewhere"
    target.mkdir()
    models = sandbox.data / "models"
    _winapi.CreateJunction(str(target), str(models))
    try:
        sandbox.install(installers.old)
        documents = _save_documents(models)

        sandbox.install(installers.new)

        assert _is_junction(models)
        assert _tree(target) == {
            **_tree(installers.payloads[NEW_VERSION] / "models"),
            **documents,
        }
        assert list(sandbox.data.glob("models.retired*")) == []
    finally:
        # Only the link: the clean-up of the test folder must not walk through it.
        if _is_junction(models):
            os.rmdir(models)


def test_product_installer_compiles(tmp_path: Path) -> None:
    """Compile the real script on tiny payloads. The result is never run."""
    repository = tmp_path / "repository"
    packaging = repository / "packaging" / "windows"
    packaging.mkdir(parents=True)
    for name in (
        "cortex-installer.iss",
        "upgrade-guard.iss",
        "setup-environment.iss",
        "section-list.iss",
        "setup-output.iss",
    ):
        shutil.copy2(WINDOWS_PACKAGING / name, packaging)
    for name in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
        shutil.copy2(ROOT / name, repository)
    version = NEW_VERSION
    for name in (
        "dist/licenses/notice.txt",
        "payload/cortex/cortex.exe",
        "payload/cortex/_internal/library.bin",
        "payload/companion/CortexCompanion.exe",
        "payload/converters/ConfluenceRAGBuilder.Console.exe",
        "payload/models/manifest.json",
    ):
        (repository / name).parent.mkdir(parents=True, exist_ok=True)
        (repository / name).write_bytes(b"placeholder")
    payload = repository / "payload"

    _run_checked(
        [
            str(ISCC),
            "/Qp",
            f"/O{tmp_path / 'output'}",
            f"/DAppVersion={version}",
            f"/DCortexPayloadDir={payload / 'cortex'}",
            f"/DPayloadVersionVerified={version}",
            f"/DCompanionPayloadDir={payload / 'companion'}",
            f"/DCompanionPayloadVersionVerified={version}",
            f"/DConverterPayloadDir={payload / 'converters'}",
            "/DConverterPayloadVerified=1",
            f"/DModelPayloadDir={payload / 'models'}",
            str(packaging / "cortex-installer.iss"),
        ]
    )

    assert (tmp_path / "output" / "Cortex-Setup.exe").is_file()


@pytest.fixture(scope="module")
def setup_stand_in(tmp_path_factory: pytest.TempPathFactory) -> Path:
    program = tmp_path_factory.mktemp("setup-stand-in") / "rh-setup-output.exe"
    _run_checked(
        [str(CSC), "/nologo", "/target:exe", f"/out:{program}", str(SETUP_STAND_IN_SOURCE)]
    )
    return program


def _is_running(process_id: int) -> bool:
    completed = subprocess.run(  # noqa: S603
        ["tasklist", "/NH", "/FI", f"PID eq {process_id}"],  # noqa: S607
        capture_output=True,
        text=True,
        errors="replace",
        check=True,
        timeout=SETUP_TIMEOUT_SECONDS,
    )
    return str(process_id) in completed.stdout.split()


@pytest.mark.parametrize("exit_code", [1, 0], ids=["failed", "succeeded"])
def test_setup_reads_the_output_without_waiting_for_the_children(
    installers: Installers, sandbox: Sandbox, setup_stand_in: Path, exit_code: int
) -> None:
    pid_file = sandbox.data / "grandchild.pid"
    started = time.monotonic()
    try:
        code, log = sandbox.run(
            installers.new, f"/SETUPSTUB={setup_stand_in}", f"/STUBEXIT={exit_code}"
        )
        elapsed = time.monotonic() - started
        # The point of the test: the child still holds the output at this time.
        assert _is_running(int(pid_file.read_text(encoding="ascii")))
    finally:
        if pid_file.is_file():
            subprocess.run(  # noqa: S603
                ["taskkill", "/F", "/PID", pid_file.read_text(encoding="ascii")],  # noqa: S607
                capture_output=True,
                check=False,
                timeout=SETUP_TIMEOUT_SECONDS,
            )

    assert code == 0, log
    assert elapsed < SETUP_WITH_HELD_OUTPUT_SECONDS, log
    failure = "[FAIL] vscode: acc\u00e8s refus\u00e9 \u00e0 Dossiers\\Zo\u00e9"
    warning = "[WARN] " + "x" * 400 + " fin \u00e9t\u00e9"
    assert f"Stand-in exit code: {exit_code}" in log
    for line in (
        failure,
        warning,
        "[SKIP not installed] cursor: client not installed",
        "journal: d\u00e9j\u00e0 vu",
        "child: holds the output",
    ):
        assert f"cortex setup: {line}" in log
    assert "Reset done: yes" in log
    assert f"Failures shown: <{failure}>" in log
    assert f"Remarks shown: <{warning[:300]}...>" in log
