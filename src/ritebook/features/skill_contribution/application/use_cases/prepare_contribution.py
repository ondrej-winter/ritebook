"""Prepare one review and close only the selected edits already upstream."""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from ritebook.features.skill_contribution.application.dtos import (
    ContributionSkillReference,
    PublishSkillChangeResult,
    SkillChangeStatus,
)
from ritebook.features.skill_contribution.application.errors import (
    ContributionLockfileReadError,
    LandedContributionUpdateError,
)

if TYPE_CHECKING:
    from ritebook.features.skill_contribution.application.dtos import (
        ContributionLockfileEntry,
        PublishSkillChangeCommand,
    )
    from ritebook.features.skill_contribution.application.ports import IndexRegeneratorPort
    from ritebook.features.skill_contribution.application.ports.review import (
        ContributionReviewPort,
        ContributionSelectionPort,
        LandedContributionPort,
    )


class PrepareContribution:
    """Orchestrate one selected group without changing the source or installed tree."""

    def __init__(
        self,
        *,
        selection: ContributionSelectionPort,
        review: ContributionReviewPort,
        index_regenerator: IndexRegeneratorPort,
        landed: LandedContributionPort,
    ) -> None:
        """Bind selection, Git, publisher, and installation reconciliation ports."""
        self._selection = selection
        self._review = review
        self._index_regenerator = index_regenerator
        self._landed = landed

    def execute(self, command: PublishSkillChangeCommand) -> PublishSkillChangeResult:
        """Verify the entire baseline, then prepare a review before writing lock state."""
        selection = self._selection.select(
            tuple(ContributionSkillReference.parse(value) for value in command.skill_references),
            command.lockfile_path,
            command.requirements_file,
        )
        entries = selection.entries
        first = entries[0]
        for entry in entries[1:]:
            if _binding(entry) != _binding(first):
                msg = f"incompatible source, branch, or baseline for {entry.requirement}; submit it separately"
                raise ContributionLockfileReadError(msg)

        with self._review.inspect(entries) as classified:
            prepared = None
            if classified.needs_review:
                workspace = self._review.prepare(
                    classified.repository,
                    classified.needs_review,
                    command.contribution_root,
                    selection.installed_targets,
                )
                self._index_regenerator.regenerate_index(classified.needs_review[0].entry, workspace)
                prepared = self._review.commit(workspace, classified.needs_review)

            lockfile_error = None
            if classified.landed:
                try:
                    self._landed.reconcile(selection, classified.landed)
                except LandedContributionUpdateError as err:
                    lockfile_error = str(err)

            return PublishSkillChangeResult(
                skill_reference=first.requirement,
                status=SkillChangeStatus.CHANGED if prepared is not None else SkillChangeStatus.NO_CHANGES,
                prepared_contribution=prepared,
                unchanged=classified.unchanged,
                already_upstream=tuple(skill.entry.requirement for skill in classified.landed),
                review_target=first.source_branch.removeprefix("refs/heads/"),
                updated_lockfile=(
                    PurePosixPath(selection.lockfile_path).name
                    if classified.landed and lockfile_error is None
                    else None
                ),
                lockfile_error=lockfile_error,
            )


def _binding(entry: ContributionLockfileEntry) -> tuple[str, str, str, str, str]:
    return entry.source, entry.source_type, entry.source_branch, entry.source_revision, entry.index_digest
