"""Verify independent Git review branch allocation and commit preparation."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from threading import Barrier
from typing import TYPE_CHECKING

import pytest

from ritebook.features.skill_contribution.adapters.outbound import git_review
from ritebook.features.skill_contribution.adapters.outbound.git_review import GitReviewAdapter
from ritebook.features.skill_contribution.adapters.outbound.review_workspace import REVIEW_MARKER_NAME
from ritebook.features.skill_contribution.application.dtos import ContributionWorkspace, ReviewSkill
from ritebook.features.skill_contribution.application.errors import ContributionGitError
from ritebook.features.skill_installation.adapters.outbound.filesystem_installer.adapter import snapshot_installed_skill
from ritebook.features.skill_installation.adapters.outbound.tree_digest import (
    canonical_tree_digest,
    inspect_tree_baseline,
)
from ritebook.features.skill_linter.adapters.outbound.filesystem import FilesystemSkillHeaderDiscovery
from ritebook.features.skill_linter.application.use_cases import ValidateSkillFile, ValidateSkillHeaders
from tests.integration.conftest import run_git
from tests.unit.features.skill_contribution.application.fakes import contribution_lockfile_entry

if TYPE_CHECKING:
    from collections.abc import Callable

    from tests.integration.conftest import GitRepositoryFactory


_NOW = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)
_TIMESTAMP_BRANCH = "ritebook/skills-code-review-20261210120000"


def test_review_does_not_repeat_a_packed_branch(tmp_path: Path, git_repository: GitRepositoryFactory) -> None:
    root = tmp_path / "reviews"
    first = _prepared_review(root / "review-first", git_repository, contents="First edit")
    second = _prepared_review(root / "review-second", git_repository, contents="Different edit")
    review = _review_adapter(lambda: _NOW)

    previous = review.commit(*first)
    assert previous.branch_name == _TIMESTAMP_BRANCH
    previous_checkout = root / "review-first"
    run_git(previous_checkout, "pack-refs", "--all", "--prune")
    assert not (previous_checkout / ".git" / "refs" / "heads" / previous.branch_name).exists()
    proposal = review.commit(*second)

    assert proposal.branch_name != previous.branch_name
    assert proposal.push_command != previous.push_command
    assert run_git(previous_checkout, "rev-parse", previous.branch_name).stdout.strip() == previous.commit_hash


def test_review_preserves_a_long_available_timestamp_branch(
    tmp_path: Path, git_repository: GitRepositoryFactory
) -> None:
    root = tmp_path / "reviews"
    skill_path = f"{'a' * 110}/{'b' * 110}/code-review"
    first = _prepared_review(root / "review-first", git_repository, contents="First edit", skill_path=skill_path)
    second = _prepared_review(root / "review-second", git_repository, contents="Second edit", skill_path=skill_path)
    review = _review_adapter(lambda: _NOW)

    previous = review.commit(*first)
    proposal = review.commit(*second)

    assert previous.branch_name == f"ritebook/{skill_path.replace('/', '-')}-20261210120000"
    assert proposal.branch_name != previous.branch_name
    assert "-20261210120000-" in proposal.branch_name
    assert run_git(root / "review-first", "rev-parse", previous.branch_name).stdout.strip() == previous.commit_hash
    assert run_git(root / "review-second", "rev-parse", proposal.branch_name).stdout.strip() == proposal.commit_hash


def test_simultaneous_reviews_keep_distinct_branches(tmp_path: Path, git_repository: GitRepositoryFactory) -> None:
    root = tmp_path / "reviews"
    proposals = [
        _prepared_review(root / f"review-{position}", git_repository, contents=f"Edit {position}")
        for position in range(4)
    ]
    simultaneous = Barrier(len(proposals))

    def clock() -> datetime:
        simultaneous.wait(timeout=10)
        return _NOW

    review = _review_adapter(clock)
    with ThreadPoolExecutor(max_workers=len(proposals)) as pool:
        pending = [pool.submit(review.commit, *proposal) for proposal in proposals]
        results = [future.result(timeout=10) for future in pending]

    branches = {result.branch_name for result in results}
    assert _TIMESTAMP_BRANCH in branches
    assert len(branches) == len(proposals)
    for (workspace, _), prepared in zip(proposals, results, strict=True):
        assert run_git(Path(workspace.checkout_path), "branch", "--show-current").stdout.strip() == prepared.branch_name


def test_review_staging_io_failure_identifies_the_phase_and_preserves_the_base(
    tmp_path: Path, git_repository: GitRepositoryFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    checkout = tmp_path / "reviews" / "review-first"
    workspace, skills = _prepared_review(checkout, git_repository, contents="Review edit")
    review = _review_adapter(lambda: _NOW)
    raw_error = "low-level filesystem detail"

    def fail_staging(*_args: object, **_kwargs: object) -> None:
        raise OSError(raw_error)

    monkeypatch.setattr(git_review, "stage_review_files", fail_staging)

    with pytest.raises(ContributionGitError, match=r"stage.*checkout remains available") as err:
        review.commit(workspace, skills)

    assert raw_error not in str(err.value)
    assert run_git(checkout, "rev-parse", "HEAD").stdout.strip() == workspace.locked_revision
    assert (checkout / "skills" / "code-review" / "guide.md").read_text() == "Review edit"


def _prepared_review(
    checkout: Path, git_repository: GitRepositoryFactory, *, contents: str, skill_path: str = "skills/code-review"
) -> tuple[ContributionWorkspace, tuple[ReviewSkill, ...]]:
    repository = git_repository(checkout)
    (checkout / ".git" / REVIEW_MARKER_NAME).write_text("managed by Ritebook\n")
    candidate = checkout / skill_path
    candidate.mkdir(parents=True)
    guide = candidate / "guide.md"
    guide.write_text("Committed baseline\n")
    (checkout / "ritebook-index.json").write_text("{}\n")
    baseline = repository.commit_all("Prepare locked checkout")
    guide.write_text(contents)
    entry = contribution_lockfile_entry(
        source_revision=baseline, skill_path=skill_path, skill_file=f"{skill_path}/SKILL.md"
    )
    return (
        ContributionWorkspace(str(checkout), skill_path, baseline, baseline, has_usable_origin=True),
        (ReviewSkill(entry, str(candidate)),),
    )


def _review_adapter(clock: Callable[[], datetime]) -> GitReviewAdapter:
    return GitReviewAdapter(
        digest_tree=canonical_tree_digest,
        inspect_baseline=inspect_tree_baseline,
        snapshot_tree=snapshot_installed_skill,
        validator=ValidateSkillFile(
            header_reader=FilesystemSkillHeaderDiscovery(), header_validator=ValidateSkillHeaders()
        ),
        clock=clock,
    )
