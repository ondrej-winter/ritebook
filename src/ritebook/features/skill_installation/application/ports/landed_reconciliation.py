"""Application and persistence contracts for targeted lockfile reconciliation."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from ritebook.features.skill_installation.application.dtos import (
        GeneratedStateFile,
        InstalledTreeCheck,
        LandedLockfileSnapshot,
        OwnedInstallation,
        ReconcileLandedSkillsCommand,
        ReconciliationIssue,
    )


class ReconcileLandedSkillsPort(Protocol):
    """Installation-owned API for advancing selected already-landed edits."""

    def execute(self, command: ReconcileLandedSkillsCommand) -> None:
        """Reconcile the selected lockfile without writing installed files."""


class LandedLockfileStatePort(Protocol):
    """Read and render a full schema-v3 document without writing it."""

    def read_landed_lockfile(self, lockfile_path: str, *, requirements_file: str) -> LandedLockfileSnapshot:
        """Read the exact lockfile snapshot including entries unrelated to the update."""

    def lockfile(
        self,
        entries: tuple[OwnedInstallation, ...],
        issues: tuple[ReconciliationIssue, ...],
        lockfile_path: str,
        *,
        requirements_file: str,
    ) -> GeneratedStateFile:
        """Render deterministic lockfile bytes without filesystem changes."""


class ReconciledLockfileWriterPort(Protocol):
    """Commit a targeted reconciliation under the serialized-writer boundary."""

    def write_reconciled_lockfile(
        self,
        candidate: GeneratedStateFile,
        targets: tuple[InstalledTreeCheck, ...],
    ) -> None:
        """Recheck the snapshot and trees before replacing the lockfile."""
