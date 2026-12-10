"""Reconcile journaled directory renames with their independent runtime evidence."""

from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast

from ritebook.features.skill_installation.adapters.outbound.safe_filesystem import (
    entry_metadata,
    open_verified_directory,
    remove_entry,
    rename_entry,
    require_directory_identity,
    sync_directory_descriptor,
)
from ritebook.features.skill_installation.application.errors import InstallationPersistenceError

from .target_evidence import TargetEvidence, TreeIdentity, inspect_tree, read_evidence


@dataclass(frozen=True)
class _Target:
    path: Path
    backup: Path
    had_prior: bool
    proof: TargetEvidence | None


def recover_targets(
    root: Path, mutations: list[dict[str, object]], *, mode: Literal["finalize", "rollback", "inspect"]
) -> None:
    """Revalidate each affected tree before deleting or replacing it."""
    for position in reversed(range(len(mutations))):
        mutation = mutations[position]
        target = Path(cast("str", mutation["target_path"]))
        backup = Path(cast("str", mutation["backup_path"]))
        had_prior = mutation["had_prior"] is True
        proof = read_evidence(root, position, target, had_prior=had_prior)
        with open_verified_directory(target.parent, create=False, label="installation target parent") as parent_fd:
            if mode == "finalize":
                _finish_target(parent_fd, backup, proof=proof, had_prior=had_prior)
            else:
                _restore_target(parent_fd, _Target(target, backup, had_prior, proof), inspect_only=mode == "inspect")


def _finish_target(parent_fd: int, backup: Path, *, proof: TargetEvidence | None, had_prior: bool) -> None:
    if entry_metadata(parent_fd, backup.name) is None:
        return
    identity = inspect_tree(parent_fd, backup)
    if not had_prior or (proof is not None and proof.prior != identity):
        raise _unverified(backup)
    # A legacy, private v1 journal and matching committed state establish that
    # its named backup may be finalized without removing a live target.
    _remove_tree(parent_fd, backup, identity)


def _restore_target(parent_fd: int, record: _Target, *, inspect_only: bool) -> None:
    target, backup, proof = record.path, record.backup, record.proof
    current = inspect_tree(parent_fd, target)
    saved = inspect_tree(parent_fd, backup)
    if not record.had_prior:
        if saved is not None:
            raise _unverified(backup)
        _remove_candidate(parent_fd, target, current, proof, inspect_only=inspect_only)
        return
    if saved is None:
        # A journal is durable before the first rename. The old tree can still
        # occupy its original path; no deletion or restoration is needed.
        if current is None or (proof is not None and current != proof.prior):
            raise _unverified(target)
        return
    if proof is not None and saved != proof.prior:
        raise _unverified(backup)
    _remove_candidate(parent_fd, target, current, proof, inspect_only=inspect_only)
    if inspect_only:
        return
    require_directory_identity(target.parent, parent_fd)
    if entry_metadata(parent_fd, target.name) is not None:
        raise _unverified(target)
    rename_entry(parent_fd, backup.name, parent_fd, target.name)
    sync_directory_descriptor(parent_fd)


def _remove_candidate(
    parent_fd: int, target: Path, current: TreeIdentity | None, proof: TargetEvidence | None, *, inspect_only: bool
) -> None:
    if current is None:
        return
    if proof is None or current != proof.candidate:
        raise _unverified(target)
    if not inspect_only:
        _remove_tree(parent_fd, target, current)


def _remove_tree(parent_fd: int, path: Path, expected: TreeIdentity | None) -> None:
    require_directory_identity(path.parent, parent_fd)
    metadata = entry_metadata(parent_fd, path.name)
    if expected is None or metadata is None or (metadata.st_dev, metadata.st_ino) != (expected.device, expected.inode):
        raise _unverified(path)
    remove_entry(parent_fd, path.name, metadata)
    sync_directory_descriptor(parent_fd)


def _unverified(path: Path) -> InstallationPersistenceError:
    return InstallationPersistenceError(
        f"cannot verify transaction ownership of {path}; inspect retained recovery data"
    )
