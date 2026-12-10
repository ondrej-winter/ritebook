"""Reconcile verified upstream matches into the selected lockfile only."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from ritebook.features.skill_installation.application.dtos import InstallationStatus, InstalledTreeCheck
from ritebook.features.skill_installation.application.errors import (
    InstallationPersistenceError,
    LockfileManifestMismatchError,
    LockfileReconciliationError,
)

if TYPE_CHECKING:
    from ritebook.features.skill_installation.application.dtos import (
        GeneratedStateFile,
        LandedSkillUpdate,
        OwnedInstallation,
        ReconcileLandedSkillsCommand,
        ReconciliationIssue,
    )
    from ritebook.features.skill_installation.application.ports.landed_reconciliation import (
        LandedLockfileStatePort,
        ReconciledLockfileWriterPort,
    )


class ReconcileLandedSkills:
    """Advance exact, still-current baselines without updating installed files."""

    def __init__(self, *, state: LandedLockfileStatePort, writer: ReconciledLockfileWriterPort) -> None:
        """Receive the strictly parsed state and atomic replacement boundaries."""
        self._state = state
        self._writer = writer

    def execute(self, command: ReconcileLandedSkillsCommand) -> None:
        """Check every baseline, then replace the one selected lockfile."""
        try:
            candidate = self._replacement(command)
        except (InstallationPersistenceError, LockfileManifestMismatchError) as err:
            raise LockfileReconciliationError(str(err)) from err
        self._writer.write_reconciled_lockfile(
            candidate,
            tuple(InstalledTreeCheck(skill.canonical_target, skill.installed_tree_digest) for skill in command.skills),
        )

    def _replacement(self, command: ReconcileLandedSkillsCommand) -> GeneratedStateFile:
        snapshot = self._state.read_landed_lockfile(
            command.lockfile_path,
            requirements_file=command.requirements_file,
        )
        if snapshot.digest != command.expected_lockfile_digest:
            msg = "lockfile changed since contribution inspected it; retry after reviewing the current state"
            raise InstallationPersistenceError(msg)

        by_id = {entry.target_id: entry for entry in snapshot.entries}
        updated_targets: dict[str, str] = {}
        for skill in command.skills:
            previous = by_id.get(skill.target_id)
            if previous is None or not _matches_baseline(previous, skill):
                msg = f"selected lockfile baseline no longer matches {skill.requirement}; review and retry"
                raise InstallationPersistenceError(msg)
            updated_targets[previous.target] = previous.requirement
            by_id[skill.target_id] = _advance_entry(previous, skill)

        issues = tuple(issue for issue in snapshot.issues if not _is_closed_issue(issue, updated_targets))
        candidate = self._state.lockfile(
            tuple(by_id.values()),
            issues,
            command.lockfile_path,
            requirements_file=snapshot.requirements_file,
        )
        return replace(candidate, expected_digest=snapshot.digest)


def _matches_baseline(entry: OwnedInstallation, skill: LandedSkillUpdate) -> bool:
    return (
        entry.desired
        and entry.status in {InstallationStatus.MATERIALIZED, InstallationStatus.LOCAL_CHANGES}
        and entry.requirement == skill.requirement
        and entry.canonical_target == skill.canonical_target
        and entry.source == skill.source
        and entry.source_branch == skill.source_branch
        and entry.source_revision == skill.previous_source_revision
        and entry.index_digest == skill.previous_index_digest
        and entry.installed_tree_digest == skill.previous_installed_tree_digest
    )


def _advance_entry(entry: OwnedInstallation, skill: LandedSkillUpdate) -> OwnedInstallation:
    return replace(
        entry,
        status=InstallationStatus.MATERIALIZED,
        source_revision=skill.source_revision,
        index_digest=skill.index_digest,
        skill_path=skill.skill_path,
        skill_file=skill.skill_file,
        installed_tree_digest=skill.installed_tree_digest,
    )


def _is_closed_issue(issue: ReconciliationIssue, updated_targets: dict[str, str]) -> bool:
    requirement = updated_targets.get(issue.target)
    return requirement is not None and issue.code == "local-changes" and issue.requirement in {None, requirement}
