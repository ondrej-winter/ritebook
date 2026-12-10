"""Verify grouped orchestration and retained review status at the public port."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest

from ritebook.features.skill_contribution.application.dtos import (
    ContributionSelection,
    LandedSkill,
    PublishSkillChangeCommand,
    ReviewedSelection,
    ReviewSkill,
)
from ritebook.features.skill_contribution.application.errors import (
    ContributionGitError,
    ContributionIndexRegenerationError,
    ContributionLockfileReadError,
    LandedContributionUpdateError,
    SkillContributionValidationError,
)
from ritebook.features.skill_contribution.application.use_cases.prepare_contribution import PrepareContribution
from tests.unit.features.skill_contribution.application.fakes import (
    contribution_lockfile_entry,
    contribution_workspace,
    prepared_contribution,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from ritebook.features.skill_contribution.application.dtos import (
        ContributionLockfileEntry,
        ContributionSkillReference,
        ContributionWorkspace,
        PreparedContribution,
        PublishSkillChangeResult,
    )

FIRST = "platform-skills/code-review"
SECOND = "platform-skills/testing"


class ReviewScenario:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.failure: Exception | None = None
        self.primary = contribution_lockfile_entry()
        self.secondary = replace(
            self.primary,
            requirement=SECOND,
            skill_name="testing",
            skill_file="skills/testing/SKILL.md",
            skill_path="skills/testing",
        )

    def select(
        self,
        references: tuple[ContributionSkillReference, ...],
        lockfile_path: str | None,
        requirements_file: str | None,
    ) -> ContributionSelection:
        assert [ref.requirement for ref in references] == [FIRST, SECOND]
        assert lockfile_path is None
        assert requirements_file is None
        self.calls.append("select")
        return ContributionSelection(
            (self.primary, self.secondary),
            "ritebook.lock",
            "ritebook.toml",
            "digest",
            (self.primary.target, self.secondary.target),
        )

    @contextmanager
    def inspect(self, entries: tuple[ContributionLockfileEntry, ...]) -> Iterator[ReviewedSelection]:
        self.calls.append("inspect")
        first, second = entries
        landed = LandedSkill(second, "abc", "index", second.skill_path, second.skill_file, "tree")
        yield ReviewedSelection((), (landed,), (ReviewSkill(first, "isolated"),), "repository")

    def prepare(
        self,
        repository: str,
        skills: tuple[ReviewSkill, ...],
        contribution_root: str | None,
        installed_targets: tuple[str, ...],
    ) -> ContributionWorkspace:
        self.calls.append("prepare")
        assert repository == "repository"
        assert installed_targets == (self.primary.target, self.secondary.target)
        assert contribution_root is None
        assert len(skills) == 1
        assert skills[0].entry.requirement == FIRST
        return contribution_workspace()

    def regenerate_index(self, entry: ContributionLockfileEntry, workspace: ContributionWorkspace) -> None:
        self.calls.append("publish")
        assert entry.requirement == FIRST
        assert workspace == contribution_workspace()
        if isinstance(self.failure, (SkillContributionValidationError, ContributionIndexRegenerationError)):
            raise self.failure

    def commit(self, workspace: ContributionWorkspace, skills: tuple[ReviewSkill, ...]) -> PreparedContribution:
        self.calls.append("commit")
        assert workspace == contribution_workspace()
        assert skills[0].entry.requirement == FIRST
        if isinstance(self.failure, ContributionGitError):
            raise self.failure
        return prepared_contribution()

    def reconcile(self, selection: ContributionSelection, skills: tuple[LandedSkill, ...]) -> None:
        self.calls.append("reconcile")
        assert selection.lockfile_digest == "digest"
        assert len(skills) == 1
        assert skills[0].entry.requirement == SECOND
        if self.failure is not None:
            raise self.failure

    def execute(self) -> PublishSkillChangeResult:
        return PrepareContribution(selection=self, review=self, index_regenerator=self, landed=self).execute(
            PublishSkillChangeCommand(FIRST, additional_skill_references=(SECOND,))
        )


def test_group_publishes_once_and_reconciles_after_review_commit() -> None:
    scenario = ReviewScenario()
    result = scenario.execute()
    assert result.prepared_contribution == prepared_contribution()
    assert result.already_upstream == (SECOND,)
    assert result.updated_lockfile == "ritebook.lock"
    assert scenario.calls == ["select", "inspect", "prepare", "publish", "commit", "reconcile"]


@pytest.mark.parametrize(
    "failure",
    [
        SkillContributionValidationError("validation failed"),
        ContributionIndexRegenerationError("publication failed"),
        ContributionGitError("commit failed"),
    ],
)
def test_group_does_not_update_lockfile_when_review_preparation_fails(failure: Exception) -> None:
    scenario = ReviewScenario()
    scenario.failure = failure
    with pytest.raises(type(failure), match=str(failure)):
        scenario.execute()
    assert ("commit" in scenario.calls) == isinstance(failure, ContributionGitError)
    assert "reconcile" not in scenario.calls


def test_group_returns_prepared_review_when_lockfile_update_fails() -> None:
    scenario = ReviewScenario()
    scenario.failure = LandedContributionUpdateError("replacement may be visible")
    result = scenario.execute()
    assert result.prepared_contribution == prepared_contribution()
    assert result.lockfile_error == "replacement may be visible"
    assert result.updated_lockfile is None


def test_group_rejects_mismatched_baseline_before_remote_checkout() -> None:
    scenario = ReviewScenario()
    scenario.secondary = replace(scenario.secondary, source_branch="refs/heads/another")
    with pytest.raises(ContributionLockfileReadError, match="submit it separately"):
        scenario.execute()
    assert scenario.calls == ["select"]
