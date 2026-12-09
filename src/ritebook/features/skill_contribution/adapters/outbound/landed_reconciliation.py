"""Map verified landed contribution facts into installation's public update port."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ritebook.features.skill_contribution.application.errors import LandedContributionUpdateError
from ritebook.features.skill_installation.application.dtos import (
    LandedSkillUpdate,
    ReconcileLandedSkillsCommand,
)
from ritebook.features.skill_installation.application.errors import InstallationPersistenceError

if TYPE_CHECKING:
    from ritebook.features.skill_contribution.application.dtos import ContributionSelection, LandedSkill
    from ritebook.features.skill_installation.application.ports import ReconcileLandedSkillsPort


class InstallationLandedReconciliation:
    """Delegate selected already-upstream edits to the lockfile owner."""

    def __init__(self, installer: ReconcileLandedSkillsPort) -> None:
        """Bind the installation-owned inbound application port."""
        self._installer = installer

    def reconcile(self, selection: ContributionSelection, skills: tuple[LandedSkill, ...]) -> None:
        """Translate selected candidates and preserve installation's failure phase."""
        updates = tuple(
            LandedSkillUpdate(
                requirement=skill.entry.requirement,
                target_id=skill.entry.target_id,
                canonical_target=skill.entry.target,
                source=skill.entry.source,
                source_branch=skill.entry.source_branch,
                previous_source_revision=skill.entry.source_revision,
                previous_index_digest=skill.entry.index_digest,
                previous_installed_tree_digest=skill.entry.installed_tree_digest,
                source_revision=skill.revision,
                index_digest=skill.index_digest,
                skill_path=skill.skill_path,
                skill_file=skill.skill_file,
                installed_tree_digest=skill.installed_tree_digest,
            )
            for skill in skills
        )
        try:
            self._installer.execute(
                ReconcileLandedSkillsCommand(
                    lockfile_path=selection.lockfile_path,
                    requirements_file=selection.requirements_file,
                    expected_lockfile_digest=selection.lockfile_digest,
                    skills=updates,
                )
            )
        except InstallationPersistenceError as err:
            raise LandedContributionUpdateError(str(err)) from err
