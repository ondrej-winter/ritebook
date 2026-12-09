"""Test builders for contribution boundary values."""

from ritebook.features.skill_contribution.application.dtos import (
    ContributionLockfileEntry,
    ContributionWorkspace,
    PreparedContribution,
)


def contribution_lockfile_entry(
    *,
    requirement: str = "platform-skills/code-review",
    index_name: str = "platform-skills",
    skill_name: str = "code-review",
    target: str = ".agents/skills/code-review",
    source: str = "git@example.com:example/skills.git",
    source_type: str = "git_url",
    source_revision: str = "a" * 40,
    source_branch: str = "refs/heads/main",
    index_digest: str = f"sha256:{'b' * 64}",
    skill_path: str = "skills/code-review",
    skill_file: str = "skills/code-review/SKILL.md",
    index_schema_version: int = 1,
    installed_tree_digest: str = f"sha256:{'c' * 64}",
) -> ContributionLockfileEntry:
    return ContributionLockfileEntry(
        requirement=requirement,
        index_name=index_name,
        skill_name=skill_name,
        target=target,
        source=source,
        source_type=source_type,
        source_revision=source_revision,
        source_branch=source_branch,
        index_digest=index_digest,
        skill_path=skill_path,
        skill_file=skill_file,
        index_schema_version=index_schema_version,
        installed_tree_digest=installed_tree_digest,
    )


def contribution_workspace() -> ContributionWorkspace:
    return ContributionWorkspace(
        checkout_path="/tmp/ritebook/contributions/platform-skills-code-review",
        source_skill_path="skills/code-review",
        current_base_revision="def456",
        locked_revision="abc123",
        has_usable_origin=True,
    )


def prepared_contribution() -> PreparedContribution:
    return PreparedContribution(
        skill_reference="platform-skills/code-review",
        checkout_path="/tmp/ritebook/contributions/platform-skills-code-review",
        branch_name="ritebook/code-review-20260718201534",
        commit_hash="abc1234",
        push_command="git push origin ritebook/code-review-20260718201534",
    )
