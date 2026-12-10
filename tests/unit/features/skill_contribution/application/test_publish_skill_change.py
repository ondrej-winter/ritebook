import pytest

from ritebook.features.skill_contribution.application.dtos import (
    ContributionLockfileEntry,
    ContributionSkillReference,
    PublishSkillChangeCommand,
    PublishSkillChangeResult,
    SkillChangeStatus,
)
from tests.unit.features.skill_contribution.application.fakes import contribution_lockfile_entry, prepared_contribution


def test_contribution_skill_reference_parses_flat_selector() -> None:
    reference = ContributionSkillReference.parse("platform-skills/code-review")

    assert reference.requirement == "platform-skills/code-review"
    assert reference.index_name == "platform-skills"
    assert reference.skill_selector == "code-review"
    assert reference.skill_name == "code-review"


def test_contribution_skill_reference_parses_nested_selector() -> None:
    reference = ContributionSkillReference.parse(
        "platform-skills/browser/runtime-verification",
    )

    assert reference.index_name == "platform-skills"
    assert reference.skill_selector == "browser/runtime-verification"
    assert reference.skill_name == "runtime-verification"


@pytest.mark.parametrize(
    "skill_reference",
    [
        "code-review",
        "InvalidIndex/code-review",
        "platform-skills//code-review",
        "platform-skills/code-review/",
        "platform-skills/../code-review",
        "platform-skills/browser/../code-review",
        "platform-skills/browser\\code-review",
        "platform-skills/browser/runtime/verification",
        "platform-skills/Browser/runtime-verification",
    ],
)
def test_contribution_skill_reference_rejects_invalid_values(
    skill_reference: str,
) -> None:
    with pytest.raises(ValueError, match=r"Skill reference|Local alias|Catalog path"):
        ContributionSkillReference.parse(skill_reference)


def test_publish_skill_change_command_validates_reference_and_overrides() -> None:
    command = PublishSkillChangeCommand(
        skill_reference="platform-skills/code-review",
        lockfile_path="custom.lock",
        contribution_root=".ritebook/contributions",
    )

    assert command.skill_reference == "platform-skills/code-review"
    assert command.lockfile_path == "custom.lock"
    assert command.contribution_root == ".ritebook/contributions"


@pytest.mark.parametrize("field", ["lockfile_path", "contribution_root"])
def test_publish_skill_change_command_rejects_empty_optional_paths(field: str) -> None:
    kwargs = {field: ""}

    with pytest.raises(ValueError, match="must not be empty"):
        PublishSkillChangeCommand(
            skill_reference="platform-skills/code-review",
            **kwargs,
        )


def test_contribution_lockfile_entry_requires_verified_provenance() -> None:
    entry = contribution_lockfile_entry()

    assert entry.requirement == "platform-skills/code-review"
    assert entry.source_revision == "a" * 40
    assert entry.source_branch == "refs/heads/main"
    assert entry.index_digest == f"sha256:{'b' * 64}"
    assert entry.installed_tree_digest == f"sha256:{'c' * 64}"
    assert entry.skill_path == "skills/code-review"
    assert entry.skill_file == "skills/code-review/SKILL.md"


@pytest.mark.parametrize("skills_root", ["agent_skills", "skills.v1"])
def test_contribution_lockfile_entry_accepts_safe_repository_path_segments(
    skills_root: str,
) -> None:
    kwargs = _entry_kwargs()
    kwargs["skill_path"] = f"{skills_root}/code-review"
    kwargs["skill_file"] = f"{skills_root}/code-review/SKILL.md"

    entry = ContributionLockfileEntry(**kwargs)

    assert entry.skill_path == f"{skills_root}/code-review"
    assert entry.skill_file == f"{skills_root}/code-review/SKILL.md"


@pytest.mark.parametrize(
    "field",
    [
        "requirement",
        "index_name",
        "skill_name",
        "target",
        "source",
        "source_type",
        "source_revision",
        "index_digest",
        "installed_tree_digest",
        "skill_path",
        "skill_file",
    ],
)
def test_contribution_lockfile_entry_rejects_missing_required_fields(
    field: str,
) -> None:
    kwargs = _entry_kwargs()
    kwargs[field] = ""

    with pytest.raises(
        ValueError,
        match=(
            r"must not be empty|Local alias|Skill name|Source revision|"
            r"Index digest|Installed tree digest|relative POSIX path"
        ),
    ):
        ContributionLockfileEntry(**kwargs)


@pytest.mark.parametrize(
    "skill_path",
    [
        "../skills/code-review",
        "skills/./code-review",
        "/skills/code-review",
        "skills//code-review",
        "skills/code-review/",
        "skills\\code-review",
        "skills/CON",
    ],
)
def test_contribution_lockfile_entry_rejects_unsafe_source_paths(
    skill_path: str,
) -> None:
    kwargs = _entry_kwargs()
    kwargs["skill_path"] = skill_path

    with pytest.raises(ValueError, match=r"portable path segment|literal relative POSIX path"):
        ContributionLockfileEntry(**kwargs)


def test_publish_result_allows_no_change_without_prepared_contribution() -> None:
    result = PublishSkillChangeResult(
        skill_reference="platform-skills/code-review",
        status=SkillChangeStatus.NO_CHANGES,
    )

    assert result.prepared_contribution is None


def test_contribution_lockfile_entry_rejects_inconsistent_provenance_before_regeneration() -> None:
    kwargs = _entry_kwargs()
    kwargs.update(skill_path="skills/security-review", skill_file="skills/security-review/SKILL.md")
    with pytest.raises(ValueError, match="inconsistent lockfile identity"):
        ContributionLockfileEntry(**kwargs)


def test_publish_result_requires_prepared_contribution_for_changed_status() -> None:
    with pytest.raises(ValueError, match="prepared metadata"):
        PublishSkillChangeResult(
            skill_reference="platform-skills/code-review",
            status=SkillChangeStatus.CHANGED,
        )


def test_publish_result_rejects_prepared_contribution_for_no_change_status() -> None:
    with pytest.raises(ValueError, match="Only changed"):
        PublishSkillChangeResult(
            skill_reference="platform-skills/code-review",
            status=SkillChangeStatus.NO_CHANGES,
            prepared_contribution=prepared_contribution(),
        )


def test_publish_result_accepts_changed_result_with_prepared_metadata() -> None:
    prepared = prepared_contribution()
    result = PublishSkillChangeResult(
        skill_reference="platform-skills/code-review",
        status=SkillChangeStatus.CHANGED,
        prepared_contribution=prepared,
    )

    assert result.prepared_contribution == prepared


def _entry_kwargs() -> dict[str, object]:
    return {
        "requirement": "platform-skills/code-review",
        "index_name": "platform-skills",
        "skill_name": "code-review",
        "target": ".agents/skills/code-review",
        "source": "git@example.com:example/skills.git",
        "source_type": "git_url",
        "source_revision": "a" * 40,
        "source_branch": "refs/heads/main",
        "index_digest": f"sha256:{'b' * 64}",
        "skill_path": "skills/code-review",
        "skill_file": "skills/code-review/SKILL.md",
        "index_schema_version": 1,
        "installed_tree_digest": f"sha256:{'c' * 64}",
    }
