import hashlib
import json
from pathlib import Path

import pytest

from ritebook.features.skill_contribution.adapters.outbound.json_lockfile import (
    JsonContributionLockfileReader,
)
from ritebook.features.skill_contribution.application.dtos import (
    ContributionLockfileEntry,
    ContributionSkillReference,
)
from ritebook.features.skill_contribution.application.errors import (
    ContributionLockfileEntryNotFoundError,
    ContributionLockfileReadError,
)


def test_json_lockfile_reader_resolves_exact_requirement(tmp_path: Path) -> None:
    lockfile_path = write_lockfile(tmp_path, skills=[lockfile_entry()])

    result = resolve_entry(
        ContributionSkillReference.parse("platform-skills/code-review"),
        str(lockfile_path),
    )

    assert result.requirement == "platform-skills/code-review"
    assert result.source_revision == "a" * 40
    assert result.source_branch == "refs/heads/main"
    assert result.index_digest == f"sha256:{'b' * 64}"
    assert result.installed_tree_digest == f"sha256:{'c' * 64}"
    assert result.target == str(tmp_path / ".agents/skills/code-review")


def test_lockfile_selection_protects_unmanaged_targets_without_making_them_eligible(tmp_path: Path) -> None:
    unmanaged = ".agents/skills/example"
    unknown_reference = ContributionSkillReference.parse("platform-skills/example")
    lockfile = write_lockfile(
        tmp_path,
        overrides={
            "state": "partial",
            "issues": [
                {
                    "code": "unmanaged-target",
                    "target": unmanaged,
                    "requirement": unknown_reference.requirement,
                    "detail": "target exists but is not owned by Ritebook",
                }
            ],
        },
    )
    reader = JsonContributionLockfileReader()
    reference = ContributionSkillReference.parse("platform-skills/code-review")

    result = reader.select((reference,), str(lockfile), None)

    assert str(tmp_path / unmanaged) in result.installed_targets
    with pytest.raises(ContributionLockfileEntryNotFoundError, match="no lockfile entry"):
        reader.select((unknown_reference,), str(lockfile), None)


def test_json_lockfile_reader_defaults_to_repo_lockfile(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    write_lockfile(tmp_path, skills=[lockfile_entry()])
    monkeypatch.chdir(tmp_path)

    result = resolve_entry(
        ContributionSkillReference.parse("platform-skills/code-review"),
        None,
    )

    assert result.skill_name == "code-review"


@pytest.mark.parametrize("filename", ["ritebook.toml", "ritebook.lock"])
def test_json_lockfile_reader_rejects_project_alias_of_personal_state(
    filename: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    user_config = home / ".config"
    user_config.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    personal_lockfile = write_lockfile(user_config)
    project = tmp_path / "checkout"
    project.mkdir()
    project_lockfile = write_lockfile(project)
    project_file = project / filename
    project_file.unlink()
    project_file.hardlink_to(user_config / filename)
    reference = ContributionSkillReference.parse("platform-skills/code-review")

    assert resolve_entry(reference, str(personal_lockfile)).target == str(home / ".agents/skills/code-review")
    with pytest.raises(ContributionLockfileReadError, match="selected together"):
        resolve_entry(reference, str(project_lockfile))


def test_json_lockfile_reader_never_uses_personal_state_as_project_state_by_case_alias(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    user_config = home / ".config"
    user_config.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    write_lockfile(user_config)
    alias = home / ".CONFIG" / "ritebook.lock"
    if not alias.is_file():
        pytest.skip("filesystem does not resolve alternate case spellings")
    reference = ContributionSkillReference.parse("platform-skills/code-review")

    with pytest.raises(ContributionLockfileReadError, match="selected together"):
        resolve_entry(reference, str(alias))


def test_json_lockfile_reader_resolves_exact_collection_child_requirement(
    tmp_path: Path,
) -> None:
    lockfile_path = write_lockfile(
        tmp_path,
        skills=[
            lockfile_entry(requirement="platform-skills/code-review"),
            lockfile_entry(
                requirement="platform-skills/software-development/code-review",
                skill_path="skills/software-development/code-review",
                skill_file="skills/software-development/code-review/SKILL.md",
            ),
        ],
    )

    result = resolve_entry(
        ContributionSkillReference.parse(
            "platform-skills/software-development/code-review",
        ),
        str(lockfile_path),
    )

    assert result.skill_path == "skills/software-development/code-review"


@pytest.mark.parametrize("skills_root", ["agent_skills", "skills.v1"])
def test_json_lockfile_reader_accepts_safe_repository_path_segments(
    tmp_path: Path,
    skills_root: str,
) -> None:
    lockfile_path = write_lockfile(
        tmp_path,
        skills=[
            lockfile_entry(
                skill_path=f"{skills_root}/code-review",
                skill_file=f"{skills_root}/code-review/SKILL.md",
            ),
        ],
    )

    result = resolve_entry(
        ContributionSkillReference.parse("platform-skills/code-review"),
        str(lockfile_path),
    )

    assert result.skill_path == f"{skills_root}/code-review"
    assert result.skill_file == f"{skills_root}/code-review/SKILL.md"


def test_json_lockfile_reader_does_not_resolve_nested_skill_by_name(
    tmp_path: Path,
) -> None:
    lockfile_path = write_lockfile(
        tmp_path,
        skills=[
            lockfile_entry(
                requirement="platform-skills/security-review",
                skill_name="security-review",
                skill_path="skills/security-review",
                skill_file="skills/security-review/SKILL.md",
            ),
            lockfile_entry(
                requirement="platform-skills/software-development/code-review",
                skill_path="skills/software-development/code-review",
                skill_file="skills/software-development/code-review/SKILL.md",
            ),
        ],
    )

    with pytest.raises(ContributionLockfileEntryNotFoundError, match="no lockfile"):
        resolve_entry(
            ContributionSkillReference.parse("platform-skills/code-review"),
            str(lockfile_path),
        )


def test_json_lockfile_reader_rejects_mismatched_index_alias(
    tmp_path: Path,
) -> None:
    lockfile_path = write_lockfile(
        tmp_path,
        skills=[
            lockfile_entry(
                requirement="platform-skills/code-review",
                index_name="other-skills",
            ),
        ],
    )

    with pytest.raises(ContributionLockfileReadError, match="inconsistent lockfile identity"):
        resolve_entry(
            ContributionSkillReference.parse("platform-skills/code-review"),
            str(lockfile_path),
        )


def test_json_lockfile_reader_does_not_expand_path_prefixes(tmp_path: Path) -> None:
    lockfile_path = write_lockfile(
        tmp_path,
        skills=[
            lockfile_entry(
                requirement="platform-skills/software-development/code-review",
                skill_path="skills/software-development/code-review",
                skill_file="skills/software-development/code-review/SKILL.md",
            ),
        ],
    )

    with pytest.raises(ContributionLockfileEntryNotFoundError, match="no lockfile"):
        resolve_entry(
            ContributionSkillReference.parse("platform-skills/software-development"),
            str(lockfile_path),
        )


def test_json_lockfile_reader_requires_exact_requirement_for_duplicate_names(
    tmp_path: Path,
) -> None:
    lockfile_path = write_lockfile(
        tmp_path,
        skills=[
            lockfile_entry(
                requirement="platform-skills/software-development/code-review",
                skill_path="skills/software-development/code-review",
                skill_file="skills/software-development/code-review/SKILL.md",
            ),
            lockfile_entry(
                requirement="platform-skills/review/code-review",
                skill_path="skills/review/code-review",
                skill_file="skills/review/code-review/SKILL.md",
            ),
        ],
    )

    result = resolve_entry(
        ContributionSkillReference.parse("platform-skills/review/code-review"),
        str(lockfile_path),
    )

    assert result.requirement == "platform-skills/review/code-review"
    assert result.skill_path == "skills/review/code-review"


def test_json_lockfile_reader_does_not_fall_back_to_repository_skill_path(
    tmp_path: Path,
) -> None:
    lockfile_path = write_lockfile(
        tmp_path,
        skills=[
            lockfile_entry(
                requirement="other-skills/code-review",
                index_name="other-skills",
                skill_path="platform-skills/code-review",
                skill_file="platform-skills/code-review/SKILL.md",
            ),
        ],
    )

    with pytest.raises(ContributionLockfileEntryNotFoundError, match="no lockfile"):
        resolve_entry(
            ContributionSkillReference.parse("platform-skills/code-review"),
            str(lockfile_path),
        )


def test_json_lockfile_reader_rejects_missing_lockfile(tmp_path: Path) -> None:
    with pytest.raises(ContributionLockfileReadError, match="cannot be read"):
        resolve_entry(
            ContributionSkillReference.parse("platform-skills/code-review"),
            str(tmp_path / "missing.lock"),
        )


def test_json_lockfile_reader_rejects_invalid_json(tmp_path: Path) -> None:
    lockfile_path = tmp_path / "ritebook.lock"
    lockfile_path.write_text("not-json", encoding="utf-8")

    with pytest.raises(ContributionLockfileReadError, match="not valid JSON"):
        resolve_entry(
            ContributionSkillReference.parse("platform-skills/code-review"),
            str(lockfile_path),
        )


def test_json_lockfile_reader_rejects_non_object_payload(tmp_path: Path) -> None:
    lockfile_path = tmp_path / "ritebook.lock"
    lockfile_path.write_text("[]", encoding="utf-8")

    with pytest.raises(ContributionLockfileReadError, match="JSON object"):
        resolve_entry(
            ContributionSkillReference.parse("platform-skills/code-review"),
            str(lockfile_path),
        )


def test_json_lockfile_reader_rejects_credential_bearing_source(tmp_path: Path) -> None:
    sentinel = "sentinel-secret"
    lockfile_path = write_lockfile(
        tmp_path,
        skills=[
            lockfile_entry(
                source=f"https://user:{sentinel}@example.com/company/skills.git",
            ),
        ],
    )

    with pytest.raises(ContributionLockfileReadError) as exc_info:
        resolve_entry(
            ContributionSkillReference.parse("platform-skills/code-review"),
            str(lockfile_path),
        )

    assert "credentials" in str(exc_info.value)
    assert sentinel not in str(exc_info.value)


@pytest.mark.parametrize(
    "source",
    [
        "../internal-skills",
        "/Users/example/internal-skills",
        "missing/internal-skills",
        "/Volumes/moved/internal-skills",
    ],
)
def test_json_lockfile_reader_rejects_local_sources(
    tmp_path: Path,
    source: str,
) -> None:
    lockfile_path = write_lockfile(
        tmp_path,
        skills=[
            lockfile_entry(
                source=source,
                source_type="local_git_repo",
            ),
        ],
    )

    with pytest.raises(ContributionLockfileReadError) as exc_info:
        resolve_entry(
            ContributionSkillReference.parse("platform-skills/code-review"),
            str(lockfile_path),
        )

    assert "Git URL" in str(exc_info.value)
    assert "regenerate ritebook.lock" in str(exc_info.value)
    assert "ritebook skills sync" in str(exc_info.value)
    assert source not in str(exc_info.value)


@pytest.mark.parametrize("schema_version", [1, 2])
def test_json_lockfile_reader_rejects_unsupported_schema(
    tmp_path: Path,
    schema_version: int,
) -> None:
    lockfile_path = write_lockfile(
        tmp_path,
        overrides={"schema_version": schema_version},
    )

    with pytest.raises(
        ContributionLockfileReadError,
        match=rf"unsupported lockfile schema_version: {schema_version}",
    ):
        resolve_entry(
            ContributionSkillReference.parse("platform-skills/code-review"),
            str(lockfile_path),
        )


def test_json_lockfile_reader_rejects_missing_skills_array(tmp_path: Path) -> None:
    lockfile_path = write_lockfile(tmp_path, overrides={"skills": None})

    with pytest.raises(ContributionLockfileReadError, match="skills array"):
        resolve_entry(
            ContributionSkillReference.parse("platform-skills/code-review"),
            str(lockfile_path),
        )


def test_json_lockfile_reader_rejects_non_object_skill_entries(tmp_path: Path) -> None:
    lockfile_path = write_lockfile(tmp_path, skills=["code-review"])

    with pytest.raises(ContributionLockfileReadError, match="JSON objects"):
        resolve_entry(
            ContributionSkillReference.parse("platform-skills/code-review"),
            str(lockfile_path),
        )


@pytest.mark.parametrize(
    "field_name",
    [
        "requirement",
        "index_name",
        "skill_name",
        "target",
        "source",
        "source_type",
        "source_revision",
        "source_branch",
        "index_digest",
        "target_id",
        "installed_tree_digest",
        "skill_path",
        "skill_file",
    ],
)
def test_json_lockfile_reader_rejects_missing_required_string_fields(
    tmp_path: Path,
    field_name: str,
) -> None:
    entry = lockfile_entry()
    del entry[field_name]
    lockfile_path = write_lockfile(tmp_path, skills=[entry])

    with pytest.raises(ContributionLockfileReadError, match=field_name):
        resolve_entry(
            ContributionSkillReference.parse("platform-skills/code-review"),
            str(lockfile_path),
        )


def test_json_lockfile_reader_rejects_missing_index_schema_version(
    tmp_path: Path,
) -> None:
    entry = lockfile_entry()
    del entry["index_schema_version"]
    lockfile_path = write_lockfile(tmp_path, skills=[entry])

    with pytest.raises(ContributionLockfileReadError, match="index_schema_version"):
        resolve_entry(
            ContributionSkillReference.parse("platform-skills/code-review"),
            str(lockfile_path),
        )


@pytest.mark.parametrize(
    "overrides",
    [
        {"desired": False},
        {"desired": False, "status": "retained"},
    ],
)
def test_json_lockfile_reader_does_not_select_non_publishable_entry(
    tmp_path: Path,
    overrides: dict[str, object],
) -> None:
    lockfile_path = write_lockfile(
        tmp_path,
        skills=[lockfile_entry(**overrides)],
    )

    with pytest.raises(ContributionLockfileEntryNotFoundError, match="no lockfile"):
        resolve_entry(
            ContributionSkillReference.parse("platform-skills/code-review"),
            str(lockfile_path),
        )


def test_json_lockfile_reader_rejects_retained_status_for_a_desired_entry(tmp_path: Path) -> None:
    path = write_lockfile(tmp_path, skills=[lockfile_entry(status="retained")])
    with pytest.raises(ContributionLockfileReadError, match="invalid status"):
        resolve_entry(ContributionSkillReference.parse("platform-skills/code-review"), str(path))


@pytest.mark.parametrize(
    "payload_override",
    [
        {"unexpected": True},
        {"issues": None},
        {"issues": [{"code": "invalid code", "detail": "preserved", "target": "tools/review"}]},
        {
            "issues": [
                {"code": "local-changes", "detail": "preserved", "target": "tools/review", "requirement": "review"}
            ]
        },
        {"issues": [{"code": "local-changes", "detail": "preserved", "target": "tools/review", "requirement": None}]},
        {"issues": [{"code": "local-changes", "detail": "preserved", "target": "/machine/tools/review"}]},
        {"issues": [{"code": "local-changes", "detail": "unsafe\rtext", "target": "tools/review"}]},
    ],
)
def test_json_lockfile_reader_rejects_malformed_schema_v3_root(
    tmp_path: Path,
    payload_override: dict[str, object],
) -> None:
    lockfile_path = write_lockfile(tmp_path, overrides=payload_override)

    with pytest.raises(ContributionLockfileReadError, match="malformed"):
        resolve_entry(
            ContributionSkillReference.parse("platform-skills/code-review"),
            str(lockfile_path),
        )


def test_json_lockfile_reader_rejects_unknown_schema_v3_entry_fields(
    tmp_path: Path,
) -> None:
    lockfile_path = write_lockfile(
        tmp_path,
        skills=[lockfile_entry(unexpected=True)],
    )

    with pytest.raises(ContributionLockfileReadError, match="malformed"):
        resolve_entry(
            ContributionSkillReference.parse("platform-skills/code-review"),
            str(lockfile_path),
        )


def test_json_lockfile_reader_rejects_malformed_entry_fields(tmp_path: Path) -> None:
    lockfile_path = write_lockfile(
        tmp_path,
        skills=[lockfile_entry(skill_path="../code-review")],
    )

    with pytest.raises(ContributionLockfileReadError, match="literal relative POSIX path"):
        resolve_entry(
            ContributionSkillReference.parse("platform-skills/code-review"),
            str(lockfile_path),
        )


@pytest.mark.parametrize("target_ref", [4, None, "not a nickname"])
def test_json_lockfile_reader_requires_valid_target_nickname(tmp_path: Path, target_ref: object) -> None:
    lockfile = write_lockfile(tmp_path, skills=[lockfile_entry(target_ref=target_ref)])
    with pytest.raises(ContributionLockfileReadError, match=r"target_ref|nickname"):
        resolve_entry(ContributionSkillReference.parse("platform-skills/code-review"), str(lockfile))


def test_json_lockfile_reader_rejects_invalid_manifest_reference_even_with_explicit_file(tmp_path: Path) -> None:
    lockfile = write_lockfile(tmp_path, overrides={"requirements_file": str(tmp_path / "manifest.toml")})
    reference = ContributionSkillReference.parse("platform-skills/code-review")

    with pytest.raises(ContributionLockfileReadError, match="requires a portable manifest reference"):
        JsonContributionLockfileReader().select((reference,), str(lockfile), str(tmp_path / "ritebook.toml"))


def test_json_lockfile_reader_rejects_explicit_manifest_at_wrong_relative_location(tmp_path: Path) -> None:
    state = tmp_path / "state"
    state.mkdir()
    lockfile = write_lockfile(state, overrides={"requirements_file": "../config/ritebook.toml"})
    wrong_manifest = state / "ritebook.toml"
    reference = ContributionSkillReference.parse("platform-skills/code-review")
    reader = JsonContributionLockfileReader()

    with pytest.raises(ContributionLockfileReadError, match=r"does not match.*--file"):
        reader.select((reference,), str(lockfile), str(wrong_manifest))

    correct_manifest = tmp_path / "config" / "ritebook.toml"
    correct_manifest.parent.mkdir()
    correct_manifest.write_text("", encoding="utf-8")
    result = reader.select((reference,), str(lockfile), str(correct_manifest))
    assert result.entries[0].target == str(correct_manifest.parent / ".agents/skills/code-review")


def test_json_lockfile_reader_does_not_echo_unknown_schema_version(tmp_path: Path) -> None:
    unsupported_version = 123456789012345678901234567890
    lockfile = write_lockfile(tmp_path, overrides={"schema_version": unsupported_version})
    reference = ContributionSkillReference.parse("platform-skills/code-review")

    with pytest.raises(ContributionLockfileReadError, match="unsupported lockfile schema_version; regenerate") as err:
        resolve_entry(reference, str(lockfile))

    assert str(unsupported_version) not in str(err.value)


def test_json_lockfile_reader_rejects_target_id_inconsistent_with_portable_target(tmp_path: Path) -> None:
    lockfile = write_lockfile(tmp_path, skills=[lockfile_entry(target_id=f"sha256:{'d' * 64}")])
    reference = ContributionSkillReference.parse("platform-skills/code-review")

    with pytest.raises(ContributionLockfileReadError, match="target_id does not match"):
        resolve_entry(reference, str(lockfile))


def resolve_entry(reference: ContributionSkillReference, lockfile: str | None) -> ContributionLockfileEntry:
    return JsonContributionLockfileReader().select((reference,), lockfile, None).entries[0]


def write_lockfile(
    tmp_path: Path,
    *,
    skills: list[object] | None = None,
    overrides: dict[str, object] | None = None,
) -> Path:
    payload: dict[str, object] = {
        "schema_version": 3,
        "requirements_file": "ritebook.toml",
        "state": "complete",
        "skills": skills if skills is not None else [lockfile_entry()],
        "issues": [],
    }
    if overrides is not None:
        payload.update(overrides)
    lockfile_path = tmp_path / "ritebook.lock"
    (tmp_path / "ritebook.toml").write_text("", encoding="utf-8")
    lockfile_path.write_text(json.dumps(payload), encoding="utf-8")
    return lockfile_path


def lockfile_entry(**overrides: object) -> dict[str, object]:
    entry: dict[str, object] = {
        "requirement": "platform-skills/code-review",
        "index_name": "platform-skills",
        "skill_name": "code-review",
        "target": ".agents/skills/code-review",
        "target_id": f"sha256:{'d' * 64}",
        "source": "git@example.com:example/skills.git",
        "source_type": "git_url",
        "source_revision": "a" * 40,
        "source_branch": "refs/heads/main",
        "index_digest": f"sha256:{'b' * 64}",
        "index_schema_version": 1,
        "skill_path": "skills/code-review",
        "skill_file": "skills/code-review/SKILL.md",
        "installed_tree_digest": f"sha256:{'c' * 64}",
        "desired": True,
        "status": "materialized",
    }
    entry.update(overrides)
    if "target" not in overrides:
        entry["target"] = f".agents/skills/{str(entry['requirement']).split('/', 1)[-1]}"
    if "target_id" not in overrides:
        entry["target_id"] = f"sha256:{hashlib.sha256(str(entry['target']).encode()).hexdigest()}"
    return entry
