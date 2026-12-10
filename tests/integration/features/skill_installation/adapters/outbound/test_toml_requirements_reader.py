import os
import subprocess
import sys
from pathlib import Path

import pytest

from ritebook.features.skill_installation.adapters.outbound.toml_requirements import (
    TomlRequirementsReader,
)
from ritebook.features.skill_installation.application.errors import (
    RequirementsReadError,
)
from tests.integration.sync_support import HELPER


def test_toml_requirements_reader_reads_targets_and_skill_entries(
    tmp_path: Path,
) -> None:
    requirements_file = write_requirements(
        tmp_path,
        """
        [targets]
        claude = ".claude/skills"
        shared = "shared-agent-skills"

        [[skills]]
        name = "platform-skills/code-review"
        target = "claude"

        [[skills]]
        name = "company-skills/security-review"
        target = "shared"
        """,
    )

    result = TomlRequirementsReader().read_requirements(str(requirements_file))

    assert result.targets == {
        "claude": ".claude/skills",
        "shared": "shared-agent-skills",
    }
    assert [skill.name for skill in result.skills] == [
        "platform-skills/code-review",
        "company-skills/security-review",
    ]
    assert result.skills[0].target == "claude"
    assert result.skills[0].target_path is None


def test_toml_requirements_reader_supports_target_paths_without_targets(
    tmp_path: Path,
) -> None:
    requirements_file = write_requirements(
        tmp_path,
        """
        [[skills]]
        name = "platform-skills/code-review"
        target_path = ".claude/skills/code-review"
        """,
    )

    result = TomlRequirementsReader().read_requirements(str(requirements_file))

    assert result.targets == {}
    assert result.skills[0].target is None
    assert result.skills[0].target_path == ".claude/skills/code-review"


@pytest.mark.parametrize(
    "declaration",
    [
        '[indexes.bad-]\nsource = "https://example.invalid/repo.git"',
        '[indexes.example]\nsource = "../local-path"',
        '[indexes.example]\nsource = "ext::unsupported"',
        '[indexes.example]\nsource = "https://user:fixture-token@example.invalid/repo.git"',
        '[indexes.example]\nsource = "https://example.invalid/repo.git"\nbranch = "refs/tags/not-a-branch"',
        '[indexes.example]\nsource = "https://example.invalid/repo.git"\nbranch = "bad..branch"',
        '[indexes.example]\nsource = "https://example.invalid/repo.git"\nwhen = "later"',
    ],
)
def test_toml_requirements_reader_rejects_an_invalid_unused_index_declaration(
    tmp_path: Path,
    declaration: str,
) -> None:
    requirements_file = write_requirements(tmp_path, f"skills = []\n{declaration}\n")

    with pytest.raises(RequirementsReadError) as failure:
        TomlRequirementsReader().read_requirements(str(requirements_file))

    assert "fixture-token" not in str(failure.value)


def test_toml_requirements_reader_rejects_missing_file(tmp_path: Path) -> None:
    requirements_file = tmp_path / "missing.toml"

    with pytest.raises(RequirementsReadError, match="does not exist"):
        TomlRequirementsReader().read_requirements(str(requirements_file))


def test_toml_requirements_reader_rejects_invalid_toml(tmp_path: Path) -> None:
    requirements_file = write_requirements(tmp_path, "[[skills]")

    with pytest.raises(RequirementsReadError, match="invalid TOML"):
        TomlRequirementsReader().read_requirements(str(requirements_file))


def test_toml_requirements_reader_rejects_non_utf8_manifest(tmp_path: Path) -> None:
    requirements_file = tmp_path / "ritebook.toml"
    requirements_file.write_bytes(b"skills = []\n# \xff\n")

    with pytest.raises(RequirementsReadError, match=r"invalid TOML: .*ritebook\.toml"):
        TomlRequirementsReader().read_requirements(str(requirements_file))


def test_sync_refuses_a_nonregular_manifest_without_blocking(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    manifest = tmp_path / "ritebook.toml"
    os.mkfifo(manifest)
    monkeypatch.setenv("HOME", str(tmp_path))

    result = subprocess.run(  # noqa: S603 - isolated source CLI with a temporary manifest.
        [sys.executable, str(HELPER), "skills", "sync", "--file", str(manifest)],
        capture_output=True,
        text=True,
        check=False,
        timeout=5,
    )

    assert result.returncode == 1
    assert "requirements file must be a readable regular file" in result.stderr
    assert "Traceback" not in result.stderr
    assert not (tmp_path / "ritebook.lock").exists()


def test_toml_requirements_reader_rejects_unknown_root_fields(
    tmp_path: Path,
) -> None:
    requirements_file = write_requirements(
        tmp_path,
        """
        version = 1

        [[skills]]
        name = "platform-skills/code-review"
        target_path = ".claude/skills/code-review"
        """,
    )

    with pytest.raises(RequirementsReadError, match=r"unknown field.*version"):
        TomlRequirementsReader().read_requirements(str(requirements_file))


@pytest.mark.parametrize(
    "targets_toml",
    [
        'targets = "claude"',
        '[targets]\nclaude = ""',
        "[targets]\n'bad nickname' = \".claude/skills\"",
        "[targets]\nclaude = 42",
    ],
)
def test_toml_requirements_reader_rejects_malformed_targets(
    tmp_path: Path,
    targets_toml: str,
) -> None:
    requirements_file = write_requirements(
        tmp_path,
        f"""
        {targets_toml}

        [[skills]]
        name = "platform-skills/code-review"
        target_path = ".claude/skills/code-review"
        """,
    )

    with pytest.raises(RequirementsReadError):
        TomlRequirementsReader().read_requirements(str(requirements_file))


def test_toml_requirements_reader_rejects_missing_skills_array(
    tmp_path: Path,
) -> None:
    requirements_file = write_requirements(
        tmp_path,
        """
        [targets]
        claude = ".claude/skills"
        """,
    )

    with pytest.raises(RequirementsReadError, match=r"\[\[skills\]\]"):
        TomlRequirementsReader().read_requirements(str(requirements_file))


def test_toml_requirements_reader_rejects_unknown_skill_fields(
    tmp_path: Path,
) -> None:
    requirements_file = write_requirements(
        tmp_path,
        """
        [[skills]]
        name = "platform-skills/code-review"
        target_path = ".claude/skills/code-review"
        extra = true
        """,
    )

    with pytest.raises(RequirementsReadError, match=r"unknown field.*extra"):
        TomlRequirementsReader().read_requirements(str(requirements_file))


@pytest.mark.parametrize(
    "skill_toml",
    [
        'target_path = ".claude/skills/code-review"',
        'name = "code-review"\ntarget_path = ".claude/skills/code-review"',
        'name = 42\ntarget_path = ".claude/skills/code-review"',
        'name = "platform-skills/code-review"',
        ('name = "platform-skills/code-review"\ntarget = "claude"\ntarget_path = ".claude/skills/code-review"'),
        'name = "platform-skills/code-review"\ntarget_path = ""',
    ],
)
def test_toml_requirements_reader_rejects_malformed_skill_entries(
    tmp_path: Path,
    skill_toml: str,
) -> None:
    requirements_file = write_requirements(
        tmp_path,
        f"""
        [[skills]]
        {skill_toml}
        """,
    )

    with pytest.raises(RequirementsReadError):
        TomlRequirementsReader().read_requirements(str(requirements_file))


def test_toml_requirements_reader_rejects_unknown_target_nickname(
    tmp_path: Path,
) -> None:
    requirements_file = write_requirements(
        tmp_path,
        """
        [targets]
        claude = ".claude/skills"

        [[skills]]
        name = "platform-skills/code-review"
        target = "missing"
        """,
    )

    with pytest.raises(RequirementsReadError, match="target nickname missing"):
        TomlRequirementsReader().read_requirements(str(requirements_file))


def write_requirements(tmp_path: Path, content: str) -> Path:
    requirements_file = tmp_path / "ritebook.toml"
    requirements_file.write_text(content, encoding="utf-8")
    return requirements_file
