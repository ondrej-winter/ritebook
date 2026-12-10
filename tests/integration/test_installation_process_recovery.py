from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from ritebook.features.skill_installation.adapters.outbound import (
    FilesystemInstallationTransactionAdapter,
)
from ritebook.features.skill_installation.application.errors import InstallationPersistenceError

HELPER = Path(__file__).with_name("installation_process_helper.py")


def test_installation_lock_excludes_real_concurrent_process(tmp_path: Path) -> None:
    lock_path = tmp_path / ".ritebook" / "install.lock"
    journal_path = tmp_path / ".ritebook" / "transaction.json"
    ready_path = tmp_path / "holder.ready"
    release_path = tmp_path / "holder.release"
    holder = subprocess.Popen(  # noqa: S603
        [
            sys.executable,
            str(HELPER),
            "hold-lock",
            str(lock_path),
            str(journal_path),
            str(ready_path),
            str(release_path),
        ],
        env=_subprocess_environment(),
    )
    try:
        _wait_for_path(ready_path)
        contender = subprocess.run(  # noqa: S603
            [
                sys.executable,
                str(HELPER),
                "try-lock",
                str(lock_path),
                str(journal_path),
            ],
            check=False,
            env=_subprocess_environment(),
            timeout=5,
        )

        assert contender.returncode == 23
    finally:
        release_path.touch()
        assert holder.wait(timeout=5) == 0


@pytest.mark.parametrize("had_prior", [False, True])
@pytest.mark.parametrize("intervention", ["untouched", "edited", "replaced"])
def test_next_operation_recovers_after_real_process_kill(tmp_path: Path, intervention: str, *, had_prior: bool) -> None:
    lock_path = tmp_path / ".ritebook" / "install.lock"
    journal_path = tmp_path / ".ritebook" / "transaction.json"
    target = tmp_path / "skills" / "code-review"
    staged = tmp_path / "candidate"
    ready_path = tmp_path / "mutation.ready"
    if had_prior:
        target.mkdir(parents=True)
        (target / "SKILL.md").write_text("old\n", encoding="utf-8")
    staged.mkdir()
    (staged / "SKILL.md").write_text("new\n", encoding="utf-8")
    process = subprocess.Popen(  # noqa: S603
        [
            sys.executable,
            str(HELPER),
            "replace-and-wait",
            str(lock_path),
            str(journal_path),
            str(target),
            str(staged),
            str(ready_path),
        ],
        env=_subprocess_environment(),
    )
    try:
        _wait_for_path(ready_path)
        assert (target / "SKILL.md").read_text(encoding="utf-8") == "new\n"
        assert journal_path.is_file()
        process.send_signal(signal.SIGKILL)
        assert process.wait(timeout=5) == -signal.SIGKILL
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)

    recovery = FilesystemInstallationTransactionAdapter().open(
        lock_path=str(lock_path),
        journal_path=str(journal_path),
        ownership_path=str(lock_path.with_name("installations.json")),
    )
    if intervention != "untouched":
        if intervention == "edited":
            (target / "SKILL.md").write_text("resumed editing\n")
        else:
            target.rename(tmp_path / "saved-candidate")
            target.mkdir()
            (target / "SKILL.md").write_text("new\n")
        expected = (target / "SKILL.md").read_bytes()
        with pytest.raises(InstallationPersistenceError, match="interrupted installation recovery failed"), recovery:
            pass
        assert (target / "SKILL.md").read_bytes() == expected
        assert journal_path.is_file()
        assert bool(list(target.parent.glob(".code-review.ritebook-*.previous"))) == had_prior
        return
    with recovery:
        pass
    if had_prior:
        assert (target / "SKILL.md").read_text(encoding="utf-8") == "old\n"
    else:
        assert not target.exists()
    assert not journal_path.exists()
    assert not list(target.parent.glob(".code-review.ritebook-*.previous"))


def _wait_for_path(path: Path) -> None:
    deadline = time.monotonic() + 5
    while not path.exists():
        if time.monotonic() >= deadline:
            message = f"timed out waiting for subprocess marker: {path}"
            raise TimeoutError(message)
        time.sleep(0.01)


@pytest.mark.parametrize(
    ("mode", "phase"), [("interrupt-backup", "preparing_state"), ("interrupt-cleanup", "rolled_back")]
)
def test_next_install_resumes_interrupted_state_backup_or_rollback_cleanup(
    tmp_path: Path, mode: str, phase: str
) -> None:
    state = tmp_path / "state"
    state.mkdir()
    lock = state / "installation.lock"
    journal = state / "installation-transaction.json"
    ownership = state / "installations.json"
    ownership.write_text("original state")
    target = tmp_path / "target"
    target.mkdir()
    (target / "SKILL.md").write_text("original tree")
    staged = tmp_path / "candidate"
    staged.mkdir()
    (staged / "SKILL.md").write_text("new tree")

    result = subprocess.run(  # noqa: S603 - isolated local recovery process.
        [sys.executable, str(HELPER), mode, str(lock), str(journal), str(target), str(staged), str(ownership)],
        check=False,
        env=_subprocess_environment(),
        timeout=10,
    )
    assert result.returncode == 25
    assert json.loads(journal.read_bytes())["phase"] == phase
    with FilesystemInstallationTransactionAdapter().open(
        lock_path=str(lock), journal_path=str(journal), ownership_path=str(ownership)
    ):
        pass

    assert (target / "SKILL.md").read_text() == "original tree"
    assert ownership.read_text() == "original state"
    assert not journal.exists()
    assert list((state / "transactions").iterdir()) == []


def _subprocess_environment() -> dict[str, str]:
    environment = os.environ.copy()
    source_root = Path(__file__).parents[2] / "src"
    environment["PYTHONPATH"] = str(source_root)
    return environment
