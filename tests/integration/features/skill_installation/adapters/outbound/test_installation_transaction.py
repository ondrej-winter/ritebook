import errno
import json
import os
import stat
from pathlib import Path
from typing import BinaryIO, TextIO

import pytest

from ritebook.features.skill_installation.adapters.outbound import (
    FilesystemInstallationTransactionAdapter,
    installation_transaction,
)
from ritebook.features.skill_installation.adapters.outbound.safe_filesystem import paths_overlap
from ritebook.features.skill_installation.application.dtos import GeneratedStateFile
from ritebook.features.skill_installation.application.errors import (
    InstallationBusyError,
    InstallationPersistenceError,
    UnsafeInstallPathError,
)
from tests.integration.conftest import GitRepositoryFactory
from tests.integration.installation_support import inspect_install_target, inspect_staged_tree
from tests.integration.sync_support import REFERENCE, create_sync_project


def test_ancestry_comparison_uses_the_host_filesystem_directory_identity(tmp_path: Path) -> None:
    directory = tmp_path / "Area"
    directory.mkdir()
    alternate = directory.with_name("area")
    same_directory = alternate.exists()
    alternate.mkdir(exist_ok=True)

    assert paths_overlap(directory, alternate / "missing") is same_directory
    assert paths_overlap(directory / "missing", alternate / "missing" / "nested") is same_directory
    assert not paths_overlap(directory / "one", alternate / "two")


def test_direct_install_ownership_tracks_actual_destination_on_host_filesystem(
    tmp_path: Path, git_repository: GitRepositoryFactory
) -> None:
    project = create_sync_project(tmp_path, git_repository)
    ownership = tmp_path / "state" / "installations.json"
    first = project.consumer / "Review"
    second = first.with_name("review")

    def install(target: Path) -> None:
        result = project.cli(
            "skills",
            "install",
            REFERENCE,
            "--target",
            str(target),
            "--force",
            "--registry-path",
            str(project.registry),
            "--installation-registry-path",
            str(ownership),
        )
        assert result.returncode == 0, result.stderr

    install(first)
    same_destination = second.exists() and first.samefile(second)
    install(second)
    records = json.loads(ownership.read_bytes())["installations"]
    assert len(records) == (1 if same_destination else 2)
    assert all((target / "SKILL.md").is_file() for target in (first, second))


def test_direct_install_force_replaces_target_at_the_filesystem_name_limit(
    tmp_path: Path, git_repository: GitRepositoryFactory
) -> None:
    project = create_sync_project(tmp_path, git_repository)
    target = project.consumer / ("a" * os.pathconf(project.consumer, "PC_NAME_MAX"))
    target.mkdir()
    (target / "prior.txt").write_text("old tree")
    ownership = tmp_path / "state" / "installations.json"

    result = project.cli(
        "skills",
        "install",
        REFERENCE,
        "--target",
        str(target),
        "--force",
        "--registry-path",
        str(project.registry),
        "--installation-registry-path",
        str(ownership),
    )

    assert result.returncode == 0, result.stderr
    assert (target / "guide.md").read_text() == "original verified guide\n"
    assert not (target / "prior.txt").exists()
    assert set(project.consumer.iterdir()) == {target, project.requirements}


def test_direct_install_writes_an_ownership_registry_at_the_filesystem_name_limit(
    tmp_path: Path, git_repository: GitRepositoryFactory
) -> None:
    project = create_sync_project(tmp_path, git_repository)
    state = tmp_path / "state"
    state.mkdir()
    ownership = state / ("a" * os.pathconf(state, "PC_NAME_MAX"))
    target = project.consumer / "direct"

    result = project.cli(
        "skills",
        "install",
        REFERENCE,
        "--target",
        str(target),
        "--registry-path",
        str(project.registry),
        "--installation-registry-path",
        str(ownership),
    )

    assert result.returncode == 0, result.stderr
    assert (target / "guide.md").read_text() == "original verified guide\n"
    [record] = json.loads(ownership.read_bytes())["installations"]
    assert record["canonical_target"] == str(target)
    assert stat.S_IMODE(ownership.stat().st_mode) == 0o600
    transactions = state / "transactions"
    assert set(state.iterdir()) == {ownership, state / "installation.lock", transactions}
    assert not list(transactions.iterdir())


def test_direct_install_translates_an_unresolvable_registry_home(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from ritebook.cli import main  # noqa: PLC0415

    target = tmp_path / "skill"
    result = main(
        [
            "skills",
            "install",
            REFERENCE,
            "--target",
            str(target),
            "--installation-registry-path",
            "~ritebook-nonexistent-account/installation.json",
        ]
    )
    assert result == 1
    diagnostic = capsys.readouterr().err
    assert "registry path" in diagnostic
    assert "Traceback" not in diagnostic
    assert not target.exists()


@pytest.mark.parametrize("failure_point", ["short-write", "directory-sync"])
def test_direct_install_rolls_back_after_ownership_write_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure_point: str
) -> None:
    state = tmp_path / "state"
    state.mkdir()
    ownership = state / "installations.json"
    ownership.write_bytes(b"old ownership")
    target = tmp_path / "skill"
    target.mkdir()
    (target / "guide").write_text("old skill")
    staged = tmp_path / "candidate"
    staged.mkdir()
    (staged / "guide").write_text("new skill")
    journal = state / "installation-transaction.json"
    real_fsync = os.fsync
    open_descriptor = os.fdopen
    failed = False

    def fail_ownership_sync_once(fd: int) -> None:
        nonlocal failed
        if not failed and stat.S_ISDIR(os.fstat(fd).st_mode) and ownership.read_bytes() == b"new ownership":
            failed = True
            raise OSError(errno.EIO, "simulated storage error")
        real_fsync(fd)

    def open_with_short_write(descriptor: int, mode: str, *, encoding: str | None = None) -> BinaryIO | TextIO:
        if mode != "wb":
            return open_descriptor(descriptor, mode, encoding=encoding)
        staged = open_descriptor(descriptor, "wb")
        write = staged.write

        def short_write(content: bytes) -> int:
            nonlocal failed
            if content == b"new ownership":
                failed = True
                return write(content[:-1])
            return write(content)

        monkeypatch.setattr(staged, "write", short_write)
        return staged

    if failure_point == "directory-sync":
        monkeypatch.setattr(os, "fsync", fail_ownership_sync_once)
    else:
        monkeypatch.setattr(os, "fdopen", open_with_short_write)
    candidate = GeneratedStateFile(
        str(ownership), b"new ownership", private=True, expected_digest=_digest(b"old ownership")
    )
    with pytest.raises(InstallationPersistenceError, match="commit generated installation state"):
        _replace_and_commit(
            FilesystemInstallationTransactionAdapter(),
            lock_path=state / "installation.lock",
            journal_path=journal,
            staged=staged,
            target=target,
            files=(candidate,),
        )

    assert failed
    assert ownership.read_bytes() == b"old ownership"
    assert (target / "guide").read_text() == "old skill"
    assert not journal.exists()


def test_direct_install_reports_journal_io_failure_and_preserves_prior_target(
    tmp_path: Path,
    git_repository: GitRepositoryFactory,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from ritebook.cli import main  # noqa: PLC0415

    project = create_sync_project(tmp_path, git_repository)
    target = tmp_path / "direct"
    target.mkdir()
    (target / "prior.txt").write_text("keep this tree")
    ownership = tmp_path / "state" / "installations.json"

    def fail_journal_write(_transaction: object) -> None:
        msg = "simulated journal I/O failure"
        raise OSError(msg)

    monkeypatch.setattr(
        installation_transaction.adapter.FilesystemInstallationTransaction, "_write_journal", fail_journal_write
    )
    result = main(
        [
            "skills",
            "install",
            REFERENCE,
            "--target",
            str(target),
            "--force",
            "--registry-path",
            str(project.registry),
            "--installation-registry-path",
            str(ownership),
        ]
    )
    output = capsys.readouterr()

    assert result == 1
    assert "installation transaction I/O failed" in output.err
    assert "Traceback" not in output.err
    assert "simulated journal" not in output.err
    assert (target / "prior.txt").read_text() == "keep this tree"
    assert not ownership.exists()


@pytest.mark.parametrize(
    ("field", "replacement"), [("transaction_id", "incomplete"), ("phase", "unknown"), ("schema_version", True)]
)
def test_direct_install_preserves_incomplete_recovery_records(
    tmp_path: Path, field: str, *, replacement: str | bool
) -> None:
    lock_file = tmp_path / "installation.lock"
    journal = tmp_path / "installation-transaction.json"
    identifier = "a" * 32
    root = tmp_path / "transactions" / identifier
    target = tmp_path / "skills" / "review"
    document = {
        "schema_version": 1,
        "transaction_id": identifier,
        "phase": "targets_applied",
        "transaction_root": str(root),
        "mutations": [
            {
                "kind": "replace",
                "target_path": str(target),
                "had_prior": False,
                "backup_path": str(target.with_name(f".{target.name}.ritebook-{identifier}.previous")),
            }
        ],
        "state_files": [],
    }
    document[field] = replacement
    journal.write_text(json.dumps(document))
    journal.chmod(0o600)
    recorded = journal.read_bytes()

    with (
        pytest.raises(InstallationPersistenceError, match="invalid installation recovery journal"),
        FilesystemInstallationTransactionAdapter().open(
            lock_path=str(lock_file),
            journal_path=str(journal),
            ownership_path=str(tmp_path / "installations.json"),
        ),
    ):
        pass

    assert journal.read_bytes() == recorded


def test_installation_transaction_refuses_concurrent_operation(tmp_path: Path) -> None:
    adapter = FilesystemInstallationTransactionAdapter(lock_timeout_seconds=0.01)
    lock_path = tmp_path / "state" / "install.lock"
    journal_path = tmp_path / "state" / "transaction.json"

    with (
        adapter.open(lock_path=str(lock_path), journal_path=str(journal_path)),
        pytest.raises(InstallationBusyError, match="another installation"),
    ):
        _open_and_close(adapter, lock_path=lock_path, journal_path=journal_path)


def test_installation_transaction_rolls_back_uncommitted_replacement(
    tmp_path: Path,
) -> None:
    adapter = FilesystemInstallationTransactionAdapter()
    target = tmp_path / "skills" / "code-review"
    staged = tmp_path / "candidate"
    target.mkdir(parents=True)
    staged.mkdir()
    (target / "SKILL.md").write_text("old\n", encoding="utf-8")
    (staged / "SKILL.md").write_text("new\n", encoding="utf-8")

    with pytest.raises(RuntimeError, match="injected"):
        _replace_then_fail(
            adapter,
            lock_path=tmp_path / "state" / "install.lock",
            journal_path=tmp_path / "state" / "transaction.json",
            staged=staged,
            target=target,
        )

    assert (target / "SKILL.md").read_text(encoding="utf-8") == "old\n"
    assert not (tmp_path / "state" / "transaction.json").exists()


def test_installation_transaction_commits_target_and_multiple_state_files(
    tmp_path: Path,
) -> None:
    adapter = FilesystemInstallationTransactionAdapter()
    target = tmp_path / "skills" / "code-review"
    staged = tmp_path / "candidate"
    staged.mkdir()
    (staged / "SKILL.md").write_text("new\n", encoding="utf-8")
    lockfile = tmp_path / "ritebook.lock"
    ownership = tmp_path / ".ritebook" / "installations.json"

    with adapter.open(
        lock_path=str(tmp_path / ".ritebook" / "install.lock"),
        journal_path=str(tmp_path / ".ritebook" / "transaction.json"),
    ) as transaction:
        transaction.replace_tree(
            staged_tree=inspect_staged_tree(staged),
            inspection=inspect_install_target(target),
        )
        transaction.commit_state(
            (
                GeneratedStateFile(
                    path=str(lockfile),
                    content=b'{"schema_version":3}\n',
                    private=False,
                ),
                GeneratedStateFile(
                    path=str(ownership),
                    content=b'{"schema_version":3,"installations":[]}\n',
                    private=True,
                ),
            ),
        )

    assert (target / "SKILL.md").read_text(encoding="utf-8") == "new\n"
    assert lockfile.read_bytes() == b'{"schema_version":3}\n'
    assert ownership.read_bytes() == b'{"schema_version":3,"installations":[]}\n'
    assert not (tmp_path / ".ritebook" / "transaction.json").exists()


def test_installation_transaction_rejects_stale_generated_state_snapshot(
    tmp_path: Path,
) -> None:
    adapter = FilesystemInstallationTransactionAdapter()
    state_path = tmp_path / "ritebook.lock"
    expected = b"expected\n"
    state_path.write_bytes(expected)
    candidate = GeneratedStateFile(
        path=str(state_path),
        content=b"candidate\n",
        private=False,
        expected_digest=_digest(expected),
    )
    state_path.write_bytes(b"concurrent update\n")

    with (
        adapter.open(
            lock_path=str(tmp_path / ".ritebook" / "install.lock"),
            journal_path=str(tmp_path / ".ritebook" / "transaction.json"),
        ) as transaction,
        pytest.raises(InstallationPersistenceError, match="changed concurrently"),
    ):
        transaction.commit_state((candidate,))

    assert state_path.read_bytes() == b"concurrent update\n"
    assert not (tmp_path / ".ritebook" / "transaction.json").exists()


def test_installation_transaction_rolls_back_target_and_state_write_failure(
    tmp_path: Path,
) -> None:
    target = tmp_path / "skills" / "code-review"
    staged = tmp_path / "candidate"
    target.mkdir(parents=True)
    staged.mkdir()
    (target / "SKILL.md").write_text("old\n", encoding="utf-8")
    (staged / "SKILL.md").write_text("new\n", encoding="utf-8")
    lockfile = tmp_path / "ritebook.lock"
    ownership = tmp_path / ".ritebook" / "installations.json"
    lockfile.write_text("old-lock\n", encoding="utf-8")
    ownership.parent.mkdir()
    ownership.write_text("old-ownership\n", encoding="utf-8")
    failed = False

    def fail_second_state_write(
        path: Path,
        content: bytes,
        *,
        private: bool,
    ) -> None:
        nonlocal failed
        if path == ownership and not failed:
            failed = True
            message = "injected state failure"
            raise OSError(message)
        _write_file(path, content, private=private)

    adapter = FilesystemInstallationTransactionAdapter(
        state_writer=fail_second_state_write,
    )

    with pytest.raises(
        InstallationPersistenceError,
        match="generated installation state",
    ):
        _replace_and_commit(
            adapter,
            lock_path=tmp_path / ".ritebook" / "install.lock",
            journal_path=tmp_path / ".ritebook" / "transaction.json",
            staged=staged,
            target=target,
            files=(
                GeneratedStateFile(
                    path=str(lockfile),
                    content=b"new-lock\n",
                    private=False,
                ),
                GeneratedStateFile(
                    path=str(ownership),
                    content=b"new-ownership\n",
                    private=True,
                ),
            ),
        )

    assert (target / "SKILL.md").read_text(encoding="utf-8") == "old\n"
    assert lockfile.read_text(encoding="utf-8") == "old-lock\n"
    assert ownership.read_text(encoding="utf-8") == "old-ownership\n"


def test_installation_transaction_rolls_back_when_state_parent_is_file(
    tmp_path: Path,
) -> None:
    adapter = FilesystemInstallationTransactionAdapter()
    target = tmp_path / "skills" / "code-review"
    staged = tmp_path / "candidate"
    staged.mkdir()
    (staged / "SKILL.md").write_text("new\n", encoding="utf-8")
    blocked_parent = tmp_path / "blocked"
    blocked_parent.write_text("not a directory\n", encoding="utf-8")

    with pytest.raises(
        InstallationPersistenceError,
        match="generated installation state",
    ):
        _replace_and_commit(
            adapter,
            lock_path=tmp_path / ".ritebook" / "install.lock",
            journal_path=tmp_path / ".ritebook" / "transaction.json",
            staged=staged,
            target=target,
            files=(
                GeneratedStateFile(
                    path=str(blocked_parent / "ritebook.lock"),
                    content=b"new-lock\n",
                    private=False,
                ),
            ),
        )

    assert not target.exists()
    assert blocked_parent.read_text(encoding="utf-8") == "not a directory\n"
    assert not (tmp_path / ".ritebook" / "transaction.json").exists()


def test_transaction_rejects_symlink_ancestor_race_without_touching_outside(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = FilesystemInstallationTransactionAdapter()
    target_root = tmp_path / "targets"
    target_parent = target_root / "skills"
    target_parent.mkdir(parents=True)
    displaced_root = tmp_path / "displaced-targets"
    outside = tmp_path / "outside"
    outside.mkdir()
    target = target_parent / "code-review"
    staged = tmp_path / "candidate"
    staged.mkdir()
    (staged / "SKILL.md").write_text("new\n", encoding="utf-8")

    with adapter.open(
        lock_path=str(tmp_path / ".ritebook" / "install.lock"),
        journal_path=str(tmp_path / ".ritebook" / "transaction.json"),
    ) as transaction:
        write_journal = transaction._write_journal  # noqa: SLF001

        def replace_ancestor_after_validation() -> None:
            write_journal()
            target_root.rename(displaced_root)
            target_root.symlink_to(outside, target_is_directory=True)

        monkeypatch.setattr(
            transaction,
            "_write_journal",
            replace_ancestor_after_validation,
        )

        with pytest.raises(UnsafeInstallPathError, match=r"symlink|safely"):
            transaction.replace_tree(
                staged_tree=inspect_staged_tree(staged),
                inspection=inspect_install_target(target),
            )
        target_root.unlink()
        displaced_root.rename(target_root)

    assert list(outside.iterdir()) == []
    assert staged.is_dir()


def test_transaction_rejects_ancestor_swap_after_target_rename(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = FilesystemInstallationTransactionAdapter()
    target_root = tmp_path / "targets"
    target_parent = target_root / "skills"
    target_parent.mkdir(parents=True)
    displaced_root = tmp_path / "displaced-targets"
    outside = tmp_path / "outside"
    outside.mkdir()
    target = target_parent / "code-review"
    staged = tmp_path / "candidate"
    staged.mkdir()
    (staged / "SKILL.md").write_text("new\n", encoding="utf-8")
    state_root = tmp_path / ".ritebook"
    journal_path = state_root / "transaction.json"
    rename_entry = installation_transaction.adapter.rename_entry

    def swap_ancestor_after_rename(
        source_parent_fd: int,
        source_name: str,
        destination_parent_fd: int,
        destination_name: str,
    ) -> None:
        rename_entry(
            source_parent_fd,
            source_name,
            destination_parent_fd,
            destination_name,
        )
        if destination_name == target.name:
            target_root.rename(displaced_root)
            target_root.symlink_to(outside, target_is_directory=True)

    monkeypatch.setattr(
        installation_transaction.adapter,
        "rename_entry",
        swap_ancestor_after_rename,
    )

    with (
        pytest.raises(InstallationPersistenceError, match="rollback failed"),
        adapter.open(
            lock_path=str(state_root / "install.lock"),
            journal_path=str(journal_path),
        ) as transaction,
    ):
        transaction.replace_tree(
            staged_tree=inspect_staged_tree(staged),
            inspection=inspect_install_target(target),
        )

    assert list(outside.iterdir()) == []
    assert journal_path.is_file()
    assert (displaced_root / "skills" / "code-review" / "SKILL.md").read_text(
        encoding="utf-8",
    ) == "new\n"


def test_transaction_rejects_ancestor_swap_before_state_commit(
    tmp_path: Path,
) -> None:
    adapter = FilesystemInstallationTransactionAdapter()
    target_root = tmp_path / "targets"
    target = target_root / "skills" / "code-review"
    staged = tmp_path / "candidate"
    staged.mkdir()
    (staged / "SKILL.md").write_text("new\n", encoding="utf-8")
    state_root = tmp_path / ".ritebook"
    journal_path = state_root / "transaction.json"
    lockfile = tmp_path / "ritebook.lock"
    displaced_root = tmp_path / "displaced-targets"
    outside = tmp_path / "outside"
    outside.mkdir()

    with pytest.raises(InstallationPersistenceError, match="rollback failed"):
        _replace_swap_ancestor_then_commit(
            adapter,
            lock_path=state_root / "install.lock",
            journal_path=journal_path,
            staged=staged,
            target=target,
            target_root=target_root,
            displaced_root=displaced_root,
            outside=outside,
            state_file=GeneratedStateFile(
                path=str(lockfile),
                content=b"new-lock\n",
                private=False,
            ),
        )

    assert list(outside.iterdir()) == []
    assert not lockfile.exists()
    assert journal_path.is_file()
    assert (displaced_root / "skills" / "code-review" / "SKILL.md").read_text(
        encoding="utf-8",
    ) == "new\n"


def test_transaction_rollback_rejects_symlink_ancestor_and_retains_evidence(
    tmp_path: Path,
) -> None:
    adapter = FilesystemInstallationTransactionAdapter()
    target_root = tmp_path / "targets"
    target = target_root / "skills" / "code-review"
    staged = tmp_path / "candidate"
    target.mkdir(parents=True)
    staged.mkdir()
    (target / "SKILL.md").write_text("old\n", encoding="utf-8")
    (staged / "SKILL.md").write_text("new\n", encoding="utf-8")
    state_root = tmp_path / ".ritebook"
    journal_path = state_root / "transaction.json"
    displaced_root = tmp_path / "displaced-targets"
    outside = tmp_path / "outside"
    outside.mkdir()

    with pytest.raises(InstallationPersistenceError, match="rollback failed"):
        _replace_swap_ancestor_then_fail(
            adapter,
            lock_path=state_root / "install.lock",
            journal_path=journal_path,
            staged=staged,
            target=target,
            target_root=target_root,
            displaced_root=displaced_root,
            outside=outside,
        )

    assert list(outside.iterdir()) == []
    assert journal_path.is_file()
    assert (displaced_root / "skills" / "code-review" / "SKILL.md").read_text(
        encoding="utf-8",
    ) == "new\n"
    journal = json.loads(journal_path.read_text(encoding="utf-8"))
    backup = Path(journal["mutations"][0]["backup_path"])
    retained_backup = displaced_root / "skills" / backup.name
    assert (retained_backup / "SKILL.md").read_text(encoding="utf-8") == "old\n"


def test_transaction_recovery_rejects_symlink_ancestor_and_retains_evidence(
    tmp_path: Path,
) -> None:
    state_root = tmp_path / ".ritebook"
    identifier = "a" * 32
    transaction_root = state_root / "transactions" / identifier
    outside = tmp_path / "outside"
    outside.mkdir()
    target_root = tmp_path / "targets"
    target = target_root / "skills" / "code-review"
    backup = target.with_name(f".{target.name}.ritebook-{identifier}.previous")
    backup.mkdir(parents=True)
    (backup / "SKILL.md").write_text("old\n", encoding="utf-8")
    displaced = tmp_path / "displaced"
    target_root.rename(displaced)
    target_root.symlink_to(outside, target_is_directory=True)
    journal_path = state_root / "transaction.json"
    journal_path.parent.mkdir(parents=True, exist_ok=True)
    journal_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "transaction_id": identifier,
                "phase": "targets_applied",
                "transaction_root": str(transaction_root),
                "mutations": [
                    {
                        "kind": "replace",
                        "target_path": str(target),
                        "backup_path": str(backup),
                        "had_prior": True,
                    },
                ],
                "state_files": [],
            },
        ),
        encoding="utf-8",
    )
    journal_path.chmod(0o600)

    with (
        pytest.raises(
            InstallationPersistenceError,
            match="interrupted installation recovery failed",
        ),
        FilesystemInstallationTransactionAdapter().open(
            lock_path=str(state_root / "install.lock"),
            journal_path=str(journal_path),
        ),
    ):
        pass

    assert list(outside.iterdir()) == []
    assert journal_path.is_file()
    assert (displaced / "skills" / backup.name / "SKILL.md").read_text(encoding="utf-8") == "old\n"


@pytest.mark.parametrize("live_candidate", [False, True])
@pytest.mark.parametrize(("had_prior", "backup_present"), [(False, False), (True, True), (True, False)])
def test_v1_journal_recovers_only_when_live_candidate_does_not_need_removal(
    tmp_path: Path,
    *,
    live_candidate: bool,
    had_prior: bool,
    backup_present: bool,
) -> None:
    state_root = tmp_path / ".ritebook"
    identifier = "a" * 32
    transaction_root = state_root / "transactions" / identifier
    target = tmp_path / "skills" / "code-review"
    backup = target.with_name(f".{target.name}.ritebook-{identifier}.previous")
    target.parent.mkdir(parents=True)
    if backup_present:
        backup.mkdir()
        (backup / "SKILL.md").write_text("old\n", encoding="utf-8")
    if live_candidate:
        target.mkdir()
        (target / "SKILL.md").write_text("new\n", encoding="utf-8")
    # Earlier v1 writers could leave a complete backup before journaling the
    # state location. The selected ownership bytes corroborate this backup.
    orphan = transaction_root / "state" / "0" / "previous"
    orphan.parent.mkdir(parents=True)
    original_state = b'{"schema_version":3,"installations":[]}\n'
    orphan.write_bytes(original_state)
    ownership = state_root / "installations.json"
    ownership.write_bytes(original_state)
    journal_path = state_root / "transaction.json"
    journal_path.parent.mkdir(parents=True, exist_ok=True)
    journal_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "transaction_id": identifier,
                "phase": "targets_applied",
                "transaction_root": str(transaction_root),
                "mutations": [
                    {
                        "kind": "replace",
                        "target_path": str(target),
                        "backup_path": str(backup),
                        "had_prior": had_prior,
                    },
                ],
                "state_files": [],
            },
        ),
        encoding="utf-8",
    )
    journal_path.chmod(0o600)

    adapter = FilesystemInstallationTransactionAdapter()
    recovery = adapter.open(
        lock_path=str(state_root / "install.lock"),
        journal_path=str(journal_path),
        ownership_path=str(state_root / "installations.json"),
    )
    if live_candidate or (had_prior and not backup_present):
        with pytest.raises(InstallationPersistenceError, match="interrupted installation recovery failed"), recovery:
            pass
        if live_candidate:
            assert (target / "SKILL.md").read_text() == "new\n"
        if backup_present:
            assert (backup / "SKILL.md").read_text() == "old\n"
        assert journal_path.is_file()
        return
    with recovery:
        pass

    if had_prior:
        assert (target / "SKILL.md").read_text(encoding="utf-8") == "old\n"
    else:
        assert not target.exists()
    assert ownership.read_bytes() == original_state
    assert not journal_path.exists()
    assert not transaction_root.exists()


@pytest.mark.parametrize("next_registry", ["installations.json", "other.json"])
@pytest.mark.parametrize("state_sync_fails", [False, True])
def test_installation_transaction_finalizes_interrupted_committed_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    next_registry: str,
    *,
    state_sync_fails: bool,
) -> None:
    state_root = tmp_path / ".ritebook"
    identifier = "a" * 32
    transaction_root = state_root / "transactions" / identifier
    target = tmp_path / "skills" / "code-review"
    backup = target.with_name(f".{target.name}.ritebook-{identifier}.previous")
    lockfile = state_root / "installations.json"
    candidate = b'{"schema_version":3,"installations":[]}\n'
    target.mkdir(parents=True)
    backup.mkdir(parents=True)
    (target / "SKILL.md").write_text("new\n", encoding="utf-8")
    (backup / "SKILL.md").write_text("old\n", encoding="utf-8")
    state_root.mkdir()
    lockfile.write_bytes(candidate)
    journal_path = state_root / "transaction.json"
    journal_path.parent.mkdir(parents=True, exist_ok=True)
    journal_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "transaction_id": identifier,
                "phase": "state_committed",
                "transaction_root": str(transaction_root),
                "mutations": [
                    {
                        "kind": "replace",
                        "target_path": str(target),
                        "backup_path": str(backup),
                        "had_prior": True,
                    },
                ],
                "state_files": [
                    {
                        "path": str(lockfile),
                        "backup_path": str(transaction_root / "state/0/previous"),
                        "had_prior": False,
                        "candidate_digest": _digest(candidate),
                        "private": True,
                    },
                ],
            },
        ),
        encoding="utf-8",
    )
    journal_path.chmod(0o600)

    adapter = FilesystemInstallationTransactionAdapter()
    recovery = adapter.open(
        lock_path=str(state_root / "install.lock"),
        journal_path=str(journal_path),
        ownership_path=str(state_root / next_registry),
    )
    if state_sync_fails:
        real_fsync = os.fsync
        state_directory = state_root.stat()

        def fail_state_directory(fd: int) -> None:
            if os.path.samestat(os.fstat(fd), state_directory):
                raise OSError(errno.EIO, "simulated storage error")
            real_fsync(fd)

        monkeypatch.setattr(os, "fsync", fail_state_directory)
        with pytest.raises(InstallationPersistenceError, match="manual recovery"), recovery:
            pass
        assert (backup / "SKILL.md").read_text() == "old\n"
        assert journal_path.is_file()
        return
    with recovery:
        pass

    assert (target / "SKILL.md").read_text(encoding="utf-8") == "new\n"
    assert lockfile.read_bytes() == candidate
    assert not journal_path.exists()
    assert not transaction_root.exists()


def _open_and_close(
    adapter: FilesystemInstallationTransactionAdapter,
    *,
    lock_path: Path,
    journal_path: Path,
) -> None:
    with adapter.open(lock_path=str(lock_path), journal_path=str(journal_path)):
        pass


def _replace_then_fail(
    adapter: FilesystemInstallationTransactionAdapter,
    *,
    lock_path: Path,
    journal_path: Path,
    staged: Path,
    target: Path,
) -> None:
    with adapter.open(
        lock_path=str(lock_path),
        journal_path=str(journal_path),
    ) as transaction:
        transaction.replace_tree(
            staged_tree=inspect_staged_tree(staged),
            inspection=inspect_install_target(target),
        )
        message = "injected"
        raise RuntimeError(message)


def _replace_and_commit(
    adapter: FilesystemInstallationTransactionAdapter,
    *,
    lock_path: Path,
    journal_path: Path,
    staged: Path,
    target: Path,
    files: tuple[GeneratedStateFile, ...],
) -> None:
    with adapter.open(
        lock_path=str(lock_path),
        journal_path=str(journal_path),
    ) as transaction:
        transaction.replace_tree(
            staged_tree=inspect_staged_tree(staged),
            inspection=inspect_install_target(target),
        )
        transaction.commit_state(files)


def _replace_swap_ancestor_then_fail(
    adapter: FilesystemInstallationTransactionAdapter,
    *,
    lock_path: Path,
    journal_path: Path,
    staged: Path,
    target: Path,
    target_root: Path,
    displaced_root: Path,
    outside: Path,
) -> None:
    with adapter.open(
        lock_path=str(lock_path),
        journal_path=str(journal_path),
    ) as transaction:
        transaction.replace_tree(
            staged_tree=inspect_staged_tree(staged),
            inspection=inspect_install_target(target),
        )
        target_root.rename(displaced_root)
        target_root.symlink_to(outside, target_is_directory=True)
        message = "injected"
        raise RuntimeError(message)


def _replace_swap_ancestor_then_commit(
    adapter: FilesystemInstallationTransactionAdapter,
    *,
    lock_path: Path,
    journal_path: Path,
    staged: Path,
    target: Path,
    target_root: Path,
    displaced_root: Path,
    outside: Path,
    state_file: GeneratedStateFile,
) -> None:
    with adapter.open(
        lock_path=str(lock_path),
        journal_path=str(journal_path),
    ) as transaction:
        transaction.replace_tree(
            staged_tree=inspect_staged_tree(staged),
            inspection=inspect_install_target(target),
        )
        target_root.rename(displaced_root)
        target_root.symlink_to(outside, target_is_directory=True)
        transaction.commit_state((state_file,))


def _write_file(path: Path, content: bytes, *, private: bool) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    if private:
        path.chmod(0o600)


def _digest(content: bytes) -> str:
    import hashlib  # noqa: PLC0415

    return f"sha256:{hashlib.sha256(content).hexdigest()}"
