"""Staged per-target replacement and atomic lockfile writes without recovery."""

from __future__ import annotations

import hashlib
import os
import secrets
import stat
from pathlib import Path
from typing import TYPE_CHECKING

from ritebook.features.skill_installation.adapters.outbound.filesystem_installer import FilesystemSkillInstallerAdapter
from ritebook.features.skill_installation.adapters.outbound.safe_filesystem import (
    absolute_path,
    entry_metadata,
    installation_backup_path,
    open_verified_directory,
    remove_entry,
    rename_entry,
    require_directory_identity,
    sync_directory_descriptor,
    write_complete_bytes,
)
from ritebook.features.skill_installation.adapters.outbound.tree_digest import (
    canonical_tree_digest,
    canonical_tree_digest_at,
)
from ritebook.features.skill_installation.application.errors import (
    InstallationPersistenceError,
    LockfileReconciliationError,
    UnsafeInstallPathError,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from ritebook.features.skill_installation.application.dtos import (
        GeneratedStateFile,
        InstalledTreeCheck,
        StagedSkillTree,
        TargetInspection,
    )


class FilesystemSyncWriterAdapter:
    """Write sync results without operation locks, journals, or batch rollback."""

    def replace_tree(
        self,
        *,
        staged_tree: StagedSkillTree,
        inspection: TargetInspection,
    ) -> None:
        """Place a fully staged tree after revalidating the target."""
        staged = absolute_path(Path(staged_tree.staged_path))
        target = Path(FilesystemSkillInstallerAdapter().plan_target(inspection.canonical_target).canonical_target)
        if staged == target or staged in target.parents or target in staged.parents:
            msg = "staged and target trees must not overlap"
            raise UnsafeInstallPathError(msg)
        try:
            with (
                open_verified_directory(target.parent, create=True, label=f"target parent for {target}") as target_fd,
                open_verified_directory(staged.parent, create=False, label=f"staging parent for {staged}") as staged_fd,
            ):
                candidate_digest = canonical_tree_digest_at(staged_fd, staged.name, display_path=staged)
                if candidate_digest != staged_tree.installed_tree_digest:
                    msg = "installation candidate changed after staging"
                    raise InstallationPersistenceError(msg)
                _revalidate_target(target, target_fd, inspection)
                require_directory_identity(target.parent, target_fd)
                require_directory_identity(staged.parent, staged_fd)
                _place_tree(staged, staged_fd, target, target_fd, had_prior=inspection.exists)
        except OSError as err:
            msg = f"unable to replace installation target: {target}"
            raise InstallationPersistenceError(msg) from err

    def write_lockfile(self, candidate: GeneratedStateFile) -> None:
        """Atomically replace a complete lockfile document."""
        path = absolute_path(Path(candidate.path))
        try:
            with open_verified_directory(path.parent, create=True, label=f"lockfile parent for {path}") as parent_fd:
                _write_lockfile(path, parent_fd, candidate)
        except OSError as err:
            msg = f"unable to write sync lockfile: {path}"
            raise InstallationPersistenceError(msg) from err

    def write_reconciled_lockfile(
        self,
        candidate: GeneratedStateFile,
        targets: tuple[InstalledTreeCheck, ...],
    ) -> None:
        """Replace one inspected lockfile with no target or ownership-state writes."""
        expected_digest = candidate.expected_digest
        if expected_digest is None or not targets:
            msg = "an exact lockfile snapshot and installed tree checks are required"
            raise LockfileReconciliationError(msg)
        path = absolute_path(Path(candidate.path))
        try:
            with open_verified_directory(path.parent, create=False, label=f"lockfile parent for {path}") as parent_fd:
                _write_lockfile(
                    path,
                    parent_fd,
                    candidate,
                    before_replace=lambda: _recheck_reconciliation(path, parent_fd, expected_digest, targets),
                )
        except (OSError, UnsafeInstallPathError) as err:
            msg = "could not stage the replacement safely; inspect the lockfile and retry"
            raise LockfileReconciliationError(msg) from err


def _revalidate_target(target: Path, parent_fd: int, inspection: TargetInspection) -> None:
    metadata = entry_metadata(parent_fd, target.name)
    if not inspection.exists:
        if metadata is not None:
            msg = f"target {target} exists without an expected tree digest"
            raise UnsafeInstallPathError(msg)
        return
    if metadata is None:
        msg = f"inspected target is missing: {target}"
        raise InstallationPersistenceError(msg)
    if (metadata.st_dev, metadata.st_ino) != inspection.directory_identity:
        msg = f"installation target changed after inspection: {target}"
        raise InstallationPersistenceError(msg)
    digest = canonical_tree_digest_at(parent_fd, target.name, display_path=target)
    visible = entry_metadata(parent_fd, target.name)
    if digest != inspection.installed_tree_digest or visible is None or not os.path.samestat(metadata, visible):
        msg = f"installation target changed after inspection: {target}"
        raise InstallationPersistenceError(msg)


def _place_tree(staged: Path, staged_fd: int, target: Path, target_fd: int, *, had_prior: bool) -> None:
    backup = installation_backup_path(target, secrets.token_hex(16))
    moved_prior = False
    placed = False
    placement_synced = False
    try:
        if had_prior:
            _move_to_backup(target, backup, target_fd)
            moved_prior = True
            sync_directory_descriptor(target_fd)
        rename_entry(staged_fd, staged.name, target_fd, target.name)
        placed = True
        sync_directory_descriptor(target_fd)
        sync_directory_descriptor(staged_fd)
        placement_synced = True
        require_directory_identity(target.parent, target_fd)
        require_directory_identity(staged.parent, staged_fd)
    except (OSError, UnsafeInstallPathError) as err:
        if moved_prior and not placed:
            _restore_backup(target, backup, target_fd)
        if placed and not placement_synced:
            msg = f"target {target} was placed but its durability was not confirmed"
            if moved_prior:
                msg += f". Inspect the prior tree retained at {backup}"
            raise InstallationPersistenceError(msg) from err
        if placed and moved_prior:
            try:
                _remove_backup(backup, target_fd)
            except (OSError, UnsafeInstallPathError) as cleanup_error:
                msg = f"target {target} was placed but finalization failed. Inspect the prior-tree location {backup}"
                raise InstallationPersistenceError(msg) from cleanup_error
        msg = f"unable to replace installation target: {target}"
        raise InstallationPersistenceError(msg) from err
    # Placement succeeded: cleanup failure must never restore the old tree.
    if moved_prior:
        try:
            _remove_backup(backup, target_fd)
        except (OSError, UnsafeInstallPathError) as err:
            msg = f"unable to clean up prior tree after placing {target}. Inspect {backup}"
            raise InstallationPersistenceError(msg) from err


def _move_to_backup(target: Path, backup: Path, parent_fd: int) -> None:
    if entry_metadata(parent_fd, backup.name) is not None:
        msg = f"installation backup already exists; inspect {backup} before retrying"
        raise InstallationPersistenceError(msg)
    rename_entry(parent_fd, target.name, parent_fd, backup.name)


def _remove_backup(backup: Path, parent_fd: int) -> None:
    require_directory_identity(backup.parent, parent_fd)
    metadata = entry_metadata(parent_fd, backup.name)
    if metadata is not None:
        remove_entry(parent_fd, backup.name, metadata)
        sync_directory_descriptor(parent_fd)


def _restore_backup(target: Path, backup: Path, parent_fd: int) -> None:
    try:
        require_directory_identity(target.parent, parent_fd)
        rename_entry(parent_fd, backup.name, parent_fd, target.name)
    except (OSError, UnsafeInstallPathError) as err:
        msg = f"restoration failed for target {target}. Inspect the prior tree retained at {backup}"
        raise InstallationPersistenceError(msg) from err
    try:
        sync_directory_descriptor(parent_fd)
    except OSError as err:
        msg = f"prior tree restored at {target} but its durability was not confirmed"
        raise InstallationPersistenceError(msg) from err


def _write_lockfile(
    path: Path,
    parent_fd: int,
    candidate: GeneratedStateFile,
    *,
    before_replace: Callable[[], None] | None = None,
) -> None:
    temporary_name = f".ritebook-lock-{secrets.token_hex(16)}.tmp"
    temporary = path.with_name(temporary_name)
    # Create relative to the verified directory so an ancestor swap cannot redirect I/O.
    descriptor = os.open(
        temporary_name,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
        0o600 if candidate.private else 0o644,
        dir_fd=parent_fd,
    )
    failure: BaseException | None = None
    replaced = False
    try:
        with os.fdopen(descriptor, "wb") as file:
            write_complete_bytes(file, candidate.content)
            file.flush()
            os.fsync(file.fileno())
        if before_replace is not None:
            before_replace()
        require_directory_identity(path.parent, parent_fd)
        rename_entry(parent_fd, temporary_name, parent_fd, path.name)
        replaced = True
        if before_replace is None:
            sync_directory_descriptor(parent_fd)
        else:
            os.fsync(parent_fd)
        require_directory_identity(path.parent, parent_fd)
    except BaseException as err:
        failure = err
        is_write_failure = isinstance(err, (OSError, UnsafeInstallPathError, InstallationPersistenceError))
        if before_replace is not None and is_write_failure:
            detail = (
                str(err)
                if isinstance(err, InstallationPersistenceError)
                else "could not complete the lockfile write safely; inspect the lockfile before retrying"
            )
            raise LockfileReconciliationError(detail, replacement_visible=replaced) from err
        if replaced and is_write_failure:
            msg = f"the new lockfile may already be visible but its durability was not confirmed: {path}"
            raise InstallationPersistenceError(msg) from err
        raise
    finally:
        try:
            metadata = entry_metadata(parent_fd, temporary_name)
            if metadata is not None:
                remove_entry(parent_fd, temporary_name, metadata)
                sync_directory_descriptor(parent_fd)
        except (OSError, UnsafeInstallPathError) as err:
            primary = "lockfile write failed; " if failure is not None else "lockfile may already be replaced; "
            msg = f"{primary}temporary lockfile cleanup failed; inspect {temporary}"
            if failure is not None and not isinstance(failure, Exception):
                failure.add_note(msg)
                raise failure from err
            if before_replace is not None:
                raise LockfileReconciliationError(msg, replacement_visible=replaced) from (failure or err)
            raise InstallationPersistenceError(msg) from (failure or err)


def _recheck_reconciliation(
    path: Path,
    parent_fd: int,
    expected_digest: str,
    targets: tuple[InstalledTreeCheck, ...],
) -> None:
    for target in targets:
        try:
            actual_digest = canonical_tree_digest(Path(target.canonical_target))
        except UnsafeInstallPathError as err:
            msg = "installed target changed or is no longer safe to inspect"
            raise InstallationPersistenceError(msg) from err
        if actual_digest != target.installed_tree_digest:
            msg = "installed target changed since it matched the upstream skill"
            raise InstallationPersistenceError(msg)

    msg = "lockfile changed since it was read; review the current state and retry"
    try:
        if _lockfile_digest(path.name, parent_fd) != expected_digest:
            raise InstallationPersistenceError(msg)
    except OSError as err:
        raise InstallationPersistenceError(msg) from err


def _lockfile_digest(name: str, parent_fd: int) -> str:
    flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
    with os.fdopen(os.open(name, flags, dir_fd=parent_fd), "rb") as file:
        inspected = os.fstat(file.fileno())
        current = entry_metadata(parent_fd, name)
        if not stat.S_ISREG(inspected.st_mode) or current is None or not os.path.samestat(inspected, current):
            msg = "lockfile changed or is no longer a regular file"
            raise InstallationPersistenceError(msg)
        digest = hashlib.file_digest(file, "sha256")
        visible = entry_metadata(parent_fd, name)
        if visible is None or not os.path.samestat(inspected, visible):
            msg = "lockfile changed since it was read"
            raise InstallationPersistenceError(msg)
    return f"sha256:{digest.hexdigest()}"
