import errno
import hashlib
import os
import stat
from pathlib import Path
from typing import BinaryIO
from unittest.mock import patch

import pytest

from ritebook.cli import main
from ritebook.features.skill_installation.adapters.outbound.filesystem_sync_writer import (
    FilesystemSyncWriterAdapter,
)
from ritebook.features.skill_installation.adapters.outbound.filesystem_sync_writer import (
    adapter as writer_module,
)
from ritebook.features.skill_installation.adapters.outbound.tree_digest import canonical_tree_digest
from ritebook.features.skill_installation.application.dtos import (
    GeneratedStateFile,
    InstalledTreeCheck,
    TargetInspection,
)
from ritebook.features.skill_installation.application.errors import (
    InstallationPersistenceError,
    LockfileReconciliationError,
    UnsafeInstallPathError,
)
from tests.integration.conftest import GitRepositoryFactory, valid_skill_content
from tests.integration.installation_support import inspect_install_target, inspect_staged_tree
from tests.integration.sync_support import REFERENCE, create_sync_project


def test_sync_writer_replaces_one_tree_without_bookkeeping(tmp_path: Path) -> None:
    target = _tree(tmp_path / "target", "old")
    staged = _tree(tmp_path / "staged", "new")
    writer = FilesystemSyncWriterAdapter()
    writer.replace_tree(staged_tree=inspect_staged_tree(staged), inspection=inspect_install_target(target))
    assert (target / "SKILL.md").read_text() == "new"
    assert set(tmp_path.iterdir()) == {target}


def test_sync_installs_and_updates_a_target_at_the_filesystem_name_limit(
    tmp_path: Path, git_repository: GitRepositoryFactory
) -> None:
    project = create_sync_project(tmp_path, git_repository)
    name = "a" * os.pathconf(project.consumer, "PC_NAME_MAX")
    target = project.consumer / name
    project.requirements.write_text(f'[[skills]]\nname = "{REFERENCE}"\ntarget_path = "{name}"\n')

    result = project.sync()
    assert result.returncode == 0, result.stderr
    assert (target / "guide.md").read_text() == "original verified guide\n"

    project.advance_source("new verified guide\n")
    result = project.sync()
    assert result.returncode == 0, result.stderr
    assert (target / "guide.md").read_text() == "new verified guide\n"
    assert set(project.consumer.iterdir()) == {target, project.requirements, project.lockfile.parent}


@pytest.mark.parametrize("reconcile", [False, True])
def test_sync_writer_replaces_a_lockfile_at_the_filesystem_name_limit(tmp_path: Path, *, reconcile: bool) -> None:
    lock = tmp_path / ("a" * os.pathconf(tmp_path, "PC_NAME_MAX"))
    previous = b"old complete document"
    lock.write_bytes(previous)
    target = _tree(tmp_path / "target", "installed")
    target_check = InstalledTreeCheck(str(target), canonical_tree_digest(target))
    digest = f"sha256:{hashlib.sha256(previous).hexdigest()}"
    candidate = GeneratedStateFile(str(lock), b"new complete document", private=False, expected_digest=digest)

    writer = FilesystemSyncWriterAdapter()
    if reconcile:
        writer.write_reconciled_lockfile(candidate, (target_check,))
    else:
        writer.write_lockfile(candidate)

    assert lock.read_bytes() == candidate.content
    assert set(tmp_path.iterdir()) == {lock, target}


def test_sync_reports_storage_failure_after_an_earlier_target_was_installed(
    tmp_path: Path, git_repository: GitRepositoryFactory, capsys: pytest.CaptureFixture[str]
) -> None:
    project = create_sync_project(tmp_path, git_repository)
    extra = project.upstream.path / "skills" / "write-docs"
    extra.mkdir()
    (extra / "SKILL.md").write_text(valid_skill_content("write-docs", "Writes docs."))
    published = project.cli(
        "indexes", "publish", "--skills-root", "skills", "--name", "company-skills", cwd=project.upstream.path
    )
    assert published.returncode == 0, published.stderr
    project.upstream.commit_all("Publish second skill")
    project.requirements.write_text(
        f'[[skills]]\nname = "{REFERENCE}"\ntarget_path = "first"\n'
        '[[skills]]\nname = "company-skills/write-docs"\ntarget_path = "second"\n'
    )
    original_mkdir = os.mkdir
    stage_dirs = 0

    def fail_second_stage(path: str | os.PathLike[str], mode: int = 0o777, *, dir_fd: int | None = None) -> None:
        nonlocal stage_dirs
        if dir_fd is not None and ".ritebook-stage-" in Path(path).name:
            stage_dirs += 1
            if stage_dirs == 2:
                raise OSError(errno.ENOSPC, "injected storage error")
        original_mkdir(path, mode, dir_fd=dir_fd)

    with patch.dict(os.environ, project.environment), patch.object(os, "mkdir", fail_second_stage):
        status = main(project.sync_arguments())

    diagnostic = capsys.readouterr().err
    assert status == 1
    assert "unable to stage replacement" in diagnostic
    assert "second" in diagnostic
    assert "sync may have partially completed" in diagnostic
    assert "Inspect targets and the lockfile" in diagnostic
    assert "Traceback" not in diagnostic
    assert (project.consumer / "first" / "SKILL.md").is_file()
    assert not (project.consumer / "second").exists()
    assert not project.lockfile.exists()


def test_sync_writer_rejects_changed_target(tmp_path: Path) -> None:
    target = _tree(tmp_path / "target", "old")
    inspection = inspect_install_target(target)
    (target / "SKILL.md").write_text("edited")
    staged = _tree(tmp_path / "staged", "new")
    with pytest.raises(InstallationPersistenceError, match="changed after inspection"):
        FilesystemSyncWriterAdapter().replace_tree(staged_tree=inspect_staged_tree(staged), inspection=inspection)
    assert (target / "SKILL.md").read_text() == "edited"
    assert staged.is_dir()


@pytest.mark.parametrize("exists", [False, True])
def test_sync_writer_lockfile_is_atomic_on_rename_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    exists: bool,
) -> None:
    lock = tmp_path / "ritebook.lock"
    if exists:
        lock.write_bytes(b"old whole document")
    monkeypatch.setattr(writer_module, "rename_entry", _fail)
    with pytest.raises(InstallationPersistenceError, match="lockfile"):
        FilesystemSyncWriterAdapter().write_lockfile(
            GeneratedStateFile(str(lock), b"new whole document", private=False)
        )
    assert lock.read_bytes() == b"old whole document" if exists else not lock.exists()
    assert set(tmp_path.iterdir()) == ({lock} if exists else set())


def test_sync_writer_lock_failure_keeps_completed_target(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "target"
    writer = FilesystemSyncWriterAdapter()
    staged = _tree(tmp_path / "staged", "new")
    writer.replace_tree(staged_tree=inspect_staged_tree(staged), inspection=inspect_install_target(target))
    monkeypatch.setattr(writer_module, "rename_entry", _fail)
    with pytest.raises(InstallationPersistenceError):
        writer.write_lockfile(GeneratedStateFile(str(tmp_path / "ritebook.lock"), b"new", private=False))
    assert (target / "SKILL.md").read_text() == "new"
    assert set(tmp_path.iterdir()) == {target}


@pytest.mark.parametrize("reconcile", [False, True])
def test_short_lockfile_write_preserves_the_previous_complete_document(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, reconcile: bool
) -> None:
    previous = b"old whole document"
    lock = tmp_path / "ritebook.lock"
    lock.write_bytes(previous)
    target = _tree(tmp_path / "target", "installed")
    target_check = InstalledTreeCheck(str(target), canonical_tree_digest(target))
    digest = f"sha256:{hashlib.sha256(previous).hexdigest()}"
    candidate = GeneratedStateFile(str(lock), b"new whole document", private=False, expected_digest=digest)
    open_descriptor = os.fdopen

    def open_with_short_write(descriptor: int, mode: str) -> BinaryIO:
        staged = open_descriptor(descriptor, mode)
        if mode == "wb":
            write = staged.write
            monkeypatch.setattr(staged, "write", lambda content: write(content[:-1]))
        return staged

    monkeypatch.setattr(os, "fdopen", open_with_short_write)

    writer = FilesystemSyncWriterAdapter()
    if reconcile:
        with pytest.raises(LockfileReconciliationError, match="not replaced"):
            writer.write_reconciled_lockfile(candidate, (target_check,))
    else:
        with pytest.raises(InstallationPersistenceError, match="lockfile"):
            writer.write_lockfile(candidate)
    assert lock.read_bytes() == previous
    assert set(tmp_path.iterdir()) == {lock, target}


@pytest.mark.parametrize("fail_restore", [False, True])
def test_sync_writer_placement_failure_restores_only_current_target(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    fail_restore: bool,
) -> None:
    writer = FilesystemSyncWriterAdapter()
    earlier = tmp_path / "earlier"
    first = _tree(tmp_path / "first", "first")
    writer.replace_tree(staged_tree=inspect_staged_tree(first), inspection=inspect_install_target(earlier))
    target = _tree(tmp_path / "target", "old")
    staged = _tree(tmp_path / "staged", "new")
    original = writer_module.rename_entry

    def fail_placement(source_fd: int, source: str, destination_fd: int, destination: str) -> None:
        if source == staged.name or (fail_restore and source.endswith(".previous")):
            _fail()
        original(source_fd, source, destination_fd, destination)

    monkeypatch.setattr(writer_module, "rename_entry", fail_placement)
    with pytest.raises(InstallationPersistenceError) as error:
        writer.replace_tree(staged_tree=inspect_staged_tree(staged), inspection=inspect_install_target(target))
    assert (earlier / "SKILL.md").read_text() == "first"
    assert (staged / "SKILL.md").read_text() == "new"
    backups = list(tmp_path.glob("*.previous"))
    if fail_restore:
        assert not target.exists()
        assert len(backups) == 1
        assert (backups[0] / "SKILL.md").read_text() == "old"
        assert str(backups[0]) in str(error.value)
        assert "restoration failed" in str(error.value)
    else:
        assert (target / "SKILL.md").read_text() == "old"
        assert backups == []


def test_sync_writer_backup_cleanup_failure_keeps_new_target_and_reports_backup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = _tree(tmp_path / "target", "old")
    staged = _tree(tmp_path / "staged", "new")
    monkeypatch.setattr(writer_module, "remove_entry", _fail)
    with pytest.raises(InstallationPersistenceError, match="clean up prior tree") as error:
        FilesystemSyncWriterAdapter().replace_tree(
            staged_tree=inspect_staged_tree(staged),
            inspection=inspect_install_target(target),
        )
    assert (target / "SKILL.md").read_text() == "new"
    [backup] = tmp_path.glob("*.previous")
    assert (backup / "SKILL.md").read_text() == "old"
    assert str(backup) in str(error.value)


def test_sync_writer_temp_cleanup_failure_preserves_primary_failure_and_whole_lock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lock = tmp_path / "ritebook.lock"
    lock.write_bytes(b"old")
    monkeypatch.setattr(writer_module, "rename_entry", _fail)
    monkeypatch.setattr(writer_module, "remove_entry", _fail)
    with pytest.raises(InstallationPersistenceError, match="lockfile write failed") as error:
        FilesystemSyncWriterAdapter().write_lockfile(GeneratedStateFile(str(lock), b"new", private=False))
    assert lock.read_bytes() == b"old"
    [temporary] = tmp_path.glob("*.tmp")
    assert temporary.read_bytes() == b"new"
    assert str(temporary) in str(error.value)


def test_sync_writer_error_after_lock_replacement_keeps_whole_new_document(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lock = tmp_path / "ritebook.lock"
    lock.write_bytes(b"old")
    calls = 0
    original = writer_module.require_directory_identity

    def fail_after_replace(path: Path, descriptor: int) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            _fail()
        original(path, descriptor)

    monkeypatch.setattr(writer_module, "require_directory_identity", fail_after_replace)
    with pytest.raises(InstallationPersistenceError):
        FilesystemSyncWriterAdapter().write_lockfile(
            GeneratedStateFile(str(lock), b"whole new document", private=False)
        )
    assert lock.read_bytes() == b"whole new document"
    assert set(tmp_path.iterdir()) == {lock}


def test_sync_writer_reports_visible_lockfile_after_directory_io_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock = tmp_path / "ritebook.lock"
    lock.write_bytes(b"old")
    real_fsync = os.fsync

    def fail_directory_sync(fd: int) -> None:
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            raise OSError(errno.EIO, "simulated storage error")
        real_fsync(fd)

    monkeypatch.setattr(os, "fsync", fail_directory_sync)
    with pytest.raises(InstallationPersistenceError, match=r"may already be visible.*durability"):
        FilesystemSyncWriterAdapter().write_lockfile(GeneratedStateFile(str(lock), b"new", private=False))
    assert lock.read_bytes() == b"new"
    assert set(tmp_path.iterdir()) == {lock}


def test_sync_writer_keeps_previous_tree_when_new_target_durability_is_unconfirmed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = _tree(tmp_path / "target", "old")
    staged = _tree(tmp_path / "staged", "new")
    real_fsync = os.fsync

    def fail_directory_sync_after_placement(fd: int) -> None:
        if stat.S_ISDIR(os.fstat(fd).st_mode) and not staged.exists():
            raise OSError(errno.EIO, "simulated storage error")
        real_fsync(fd)

    monkeypatch.setattr(os, "fsync", fail_directory_sync_after_placement)
    with pytest.raises(InstallationPersistenceError, match="durability was not confirmed") as error:
        FilesystemSyncWriterAdapter().replace_tree(
            staged_tree=inspect_staged_tree(staged), inspection=inspect_install_target(target)
        )
    assert (target / "SKILL.md").read_text() == "new"
    [backup] = tmp_path.glob("*.previous")
    assert (backup / "SKILL.md").read_text() == "old"
    assert str(backup) in str(error.value)


def test_sync_writer_cleanup_error_after_lock_replacement_returns_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lock = tmp_path / "ritebook.lock"
    monkeypatch.setattr(writer_module, "entry_metadata", _fail)
    with pytest.raises(InstallationPersistenceError, match="lockfile may already be replaced"):
        FilesystemSyncWriterAdapter().write_lockfile(
            GeneratedStateFile(str(lock), b"new whole document", private=False)
        )
    assert lock.read_bytes() == b"new whole document"
    assert set(tmp_path.iterdir()) == {lock}


def test_sync_writer_post_placement_error_does_not_restore_completed_target(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = _tree(tmp_path / "target", "old")
    staged = _tree(tmp_path / "staged", "new")
    original = writer_module.require_directory_identity
    calls = 0

    def fail_once_after_placement(path: Path, descriptor: int) -> None:
        nonlocal calls
        calls += 1
        if calls == 3:
            _fail()
        original(path, descriptor)

    monkeypatch.setattr(writer_module, "require_directory_identity", fail_once_after_placement)
    with pytest.raises(InstallationPersistenceError):
        FilesystemSyncWriterAdapter().replace_tree(
            staged_tree=inspect_staged_tree(staged),
            inspection=inspect_install_target(target),
        )
    assert (target / "SKILL.md").read_text() == "new"
    assert set(tmp_path.iterdir()) == {target}


def test_sync_writer_rejects_symlink_ancestor_and_special_staged_entry(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(outside, target_is_directory=True)
    staged = _tree(tmp_path / "staged", "new")
    candidate = inspect_staged_tree(staged)
    with pytest.raises(UnsafeInstallPathError):
        FilesystemSyncWriterAdapter().replace_tree(
            staged_tree=candidate, inspection=TargetInspection(str(alias / "target"), exists=False)
        )
    assert list(outside.iterdir()) == []
    (staged / "link").symlink_to(outside)
    with pytest.raises(UnsafeInstallPathError):
        FilesystemSyncWriterAdapter().replace_tree(
            staged_tree=candidate, inspection=inspect_install_target(tmp_path / "target")
        )
    assert not (tmp_path / "target").exists()


def _tree(path: Path, text: str) -> Path:
    path.mkdir(parents=True)
    (path / "SKILL.md").write_text(text)
    return path


def _fail(*_args: object, **_kwargs: object) -> None:
    msg = "injected I/O failure"
    raise OSError(msg)
