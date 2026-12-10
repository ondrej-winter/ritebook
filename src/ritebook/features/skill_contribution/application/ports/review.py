"""Boundaries for grouped review and landed edit reconciliation."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from contextlib import AbstractContextManager

    from ritebook.features.skill_contribution.application.dtos import (
        ContributionLockfileEntry,
        ContributionSelection,
        ContributionSkillReference,
        ContributionWorkspace,
        LandedSkill,
        PreparedContribution,
        ReviewedSelection,
        ReviewSkill,
    )


class ContributionSelectionPort(Protocol):
    """Read strict selected lockfile provenance and resolve local targets."""

    def select(
        self,
        references: tuple[ContributionSkillReference, ...],
        lockfile_path: str | None,
        requirements_file: str | None,
    ) -> ContributionSelection:
        """Return one verified lockfile snapshot for the full selection."""


class ContributionReviewPort(Protocol):
    """Verify source/target content and create independent local reviews."""

    def inspect(self, entries: tuple[ContributionLockfileEntry, ...]) -> AbstractContextManager[ReviewedSelection]:
        """Keep verified Git objects available through proposal creation."""

    def prepare(
        self,
        repository: str,
        skills: tuple[ReviewSkill, ...],
        contribution_root: str | None,
        installed_targets: tuple[str, ...],
    ) -> ContributionWorkspace:
        """Create a fresh checkout and apply only the requested edits."""

    def commit(self, workspace: ContributionWorkspace, skills: tuple[ReviewSkill, ...]) -> PreparedContribution:
        """Commit the selected edits and regenerated index without pushing."""


class LandedContributionPort(Protocol):
    """Use installation-owned lockfile reconciliation."""

    def reconcile(self, selection: ContributionSelection, skills: tuple[LandedSkill, ...]) -> None:
        """Advance only the verified selected landed candidates."""
