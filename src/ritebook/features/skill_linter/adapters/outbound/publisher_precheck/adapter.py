"""Adapter that exposes linter validation as publisher prechecks."""

from ritebook.features.publisher.application.dtos import (
    SkillEntry,
    SkillPrecheckIssue,
    SkillPrecheckResult,
)
from ritebook.features.publisher.application.errors import PublishIndexDiscoveryError
from ritebook.features.skill_linter.application.dtos import LintSkillsCommand
from ritebook.features.skill_linter.application.errors import LintSkillsDiscoveryError
from ritebook.features.skill_linter.application.ports import LintSkillsPort


class LinterPublisherPrecheck:
    """Run publisher prechecks by delegating to the linter application port."""

    def __init__(self, *, linter: LintSkillsPort) -> None:
        """Initialize the adapter with the published linter boundary."""
        self._linter = linter

    def run_prechecks(self, skills_root: str) -> SkillPrecheckResult:
        """Run linter validation and map its report to publisher precheck DTOs."""
        try:
            result = self._linter.execute(LintSkillsCommand(skills_root=skills_root))
        except LintSkillsDiscoveryError as err:
            raise PublishIndexDiscoveryError(str(err)) from err
        return SkillPrecheckResult.create(
            checked_skill_count=result.discovered_skill_count,
            skills=[
                SkillEntry(
                    path=skill.path,
                    name=skill.name,
                    skill_file=skill.skill_file,
                    description=skill.description,
                )
                for skill in result.validated_skills
            ],
            issues=[
                SkillPrecheckIssue(
                    skill_file=issue.skill_file,
                    message=issue.message,
                )
                for issue in result.issues
            ],
        )
