"""Outbound writes for sync with no operation lock or durable recovery state."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from ritebook.features.skill_installation.application.dtos import (
        GeneratedStateFile,
        StagedSkillTree,
        TargetInspection,
    )


class SyncWriterPort(Protocol):
    """Place individual staged trees and atomically replace a complete lockfile."""

    def replace_tree(
        self,
        *,
        staged_tree: StagedSkillTree,
        inspection: TargetInspection,
    ) -> None:
        """Revalidate the staged tree and inspected target, then replace without batch backups."""

    def write_lockfile(self, candidate: GeneratedStateFile) -> None:
        """Atomically persist lock bytes without snapshot comparison or rollback."""
