from __future__ import annotations

import json
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from tests.integration.sync_support import REFERENCE, create_sync_project

if TYPE_CHECKING:
    from tests.integration.conftest import GitRepositoryFactory


def test_init_user_requirements_creates_a_non_overwriting_template(
    tmp_path: Path,
    git_repository: GitRepositoryFactory,
) -> None:
    project = create_sync_project(tmp_path, git_repository, register=False)
    home = Path(project.environment["HOME"])
    manifest = home / ".config/ritebook.toml"
    initial = project.cli("skills", "init", "--user")
    assert initial.returncode == 0, initial.stderr
    content = manifest.read_bytes()
    assert tomllib.loads(content.decode()) == {
        "skills": [],
        "targets": {"claude": ".claude/skills", "copilot": ".copilot/skills", "codex": ".agents/skills"},
    }
    assert not (home / ".config/ritebook.lock").exists()
    assert not (home / ".claude").exists()
    assert not (home / ".copilot").exists()
    assert not (home / ".agents").exists()

    retry = project.cli("skills", "init", "--user")
    assert retry.returncode == 1
    assert "already exists" in retry.stderr
    assert manifest.read_bytes() == content


def test_sync_user_skills_installs_updates_and_preserves_local_edits(
    tmp_path: Path,
    git_repository: GitRepositoryFactory,
) -> None:
    project = create_sync_project(tmp_path, git_repository)
    home = Path(project.environment["HOME"])
    initialized = project.cli("skills", "init", "--user")
    assert initialized.returncode == 0, initialized.stderr
    manifest = home / ".config/ritebook.toml"
    manifest.write_text(
        "skills = [\n"
        f'  {{ name = "{REFERENCE}", target = "claude" }},\n'
        f'  {{ name = "{REFERENCE}", target = "copilot" }},\n'
        ']\n[targets]\nclaude = ".claude/skills"\ncopilot = ".copilot/skills"\n'
    )
    args = ("skills", "sync", "--user", "--registry-path", str(project.registry))
    claude = home / ".claude/skills/code-review/guide.md"
    copilot = home / ".copilot/skills/code-review/guide.md"
    lockfile = home / ".config/ritebook.lock"

    installed = project.cli(*args)
    assert installed.returncode == 0, installed.stderr
    assert "installed 2" in installed.stdout
    assert claude.read_text() == copilot.read_text() == "original verified guide\n"
    assert not project.target.exists()
    assert not (project.consumer / "ritebook.lock").exists()
    initial_lock = lockfile.read_bytes()
    assert {entry["target"] for entry in json.loads(initial_lock)["skills"]} == {
        ".claude/skills/code-review",
        ".copilot/skills/code-review",
    }
    assert str(home).encode() not in initial_lock

    unchanged = project.cli(*args, cwd=project.upstream.path)
    assert unchanged.returncode == 0, unchanged.stderr
    assert "unchanged 2" in unchanged.stdout
    assert lockfile.read_bytes() == initial_lock

    project.advance_source("new verified guide\n")
    claude.write_text("personal edit\n")
    updated = project.cli(*args)
    assert updated.returncode == 1
    assert "updated 1" in updated.stdout
    assert "local-changes" in updated.stderr
    assert "multiple destinations" in updated.stderr
    assert "skills contribute" not in updated.stderr
    assert claude.read_text() == "personal edit\n"
    assert copilot.read_text() == "new verified guide\n"
    ambiguous = project.cli("skills", "contribute", REFERENCE, "--lockfile", str(lockfile))
    assert ambiguous.returncode == 1
    assert "multiple lockfile entries" in ambiguous.stderr

    local = project.cli("skills", "sync", "--registry-path", str(project.registry))
    assert local.returncode == 0, local.stderr
    assert project.target.joinpath("guide.md").read_text() == "new verified guide\n"
    assert (project.consumer / "ritebook.lock").exists()
    assert claude.read_text() == "personal edit\n"


@pytest.mark.parametrize(
    ("target", "message"),
    [
        ("../.claude/skills/code-review", "safe portable relative POSIX path"),
        ("~/.claude/skills/code-review", "not a home path"),
        (".config", "overlaps user configuration"),
    ],
)
def test_user_sync_rejects_targets_that_escape_home_or_overlap_the_manifest(
    tmp_path: Path,
    git_repository: GitRepositoryFactory,
    target: str,
    message: str,
) -> None:
    project = create_sync_project(tmp_path, git_repository, register=False)
    home = Path(project.environment["HOME"])
    manifest = home / ".config/ritebook.toml"
    manifest.parent.mkdir()
    content = f'[[skills]]\nname = "{REFERENCE}"\ntarget_path = "{target}"\n'
    manifest.write_text(content)

    rejected = project.cli("skills", "sync", "--user", "--force")
    assert rejected.returncode == 1
    assert message in rejected.stderr
    assert manifest.read_text() == content
    assert not (home / ".config/ritebook.lock").exists()


def test_project_sync_cannot_select_user_paths_through_links_or_lockfile_override(
    tmp_path: Path,
    git_repository: GitRepositoryFactory,
) -> None:
    project = create_sync_project(tmp_path, git_repository, register=False)
    home = Path(project.environment["HOME"])
    manifest = home / ".config/ritebook.toml"
    manifest.parent.mkdir()
    manifest.write_text("skills = []\n")
    alternate = project.consumer / "user.toml"
    alternate.symlink_to(manifest)

    linked = project.cli("skills", "sync", "--file", str(alternate))
    assert linked.returncode == 1
    assert "user requirements" in linked.stderr
    reserved = project.cli("skills", "sync", "--lockfile", str(home / ".config/ritebook.lock"))
    assert reserved.returncode == 1
    assert "user configuration" in reserved.stderr
    assert not (home / ".config/ritebook.lock").exists()

    user_lockfile = home / ".config/ritebook.lock"
    unrelated = project.consumer / "unrelated.json"
    unrelated.write_text("unchanged")
    user_lockfile.symlink_to(unrelated)
    redirected = project.cli("skills", "sync", "--lockfile", str(user_lockfile))
    assert redirected.returncode == 1
    assert "user configuration" in redirected.stderr
    assert unrelated.read_text() == "unchanged"


def test_user_commands_reject_a_symlinked_config_directory(
    tmp_path: Path,
    git_repository: GitRepositoryFactory,
) -> None:
    project = create_sync_project(tmp_path, git_repository, register=False)
    home = Path(project.environment["HOME"])
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (home / ".config").symlink_to(elsewhere, target_is_directory=True)

    initialized = project.cli("skills", "init", "--user")
    assert initialized.returncode == 1
    assert not list(elsewhere.iterdir())
    (elsewhere / "ritebook.toml").write_text("skills = []\n")
    synced = project.cli("skills", "sync", "--user")
    assert synced.returncode == 1
    assert "must not use symbolic links" in synced.stderr
    assert not (elsewhere / "ritebook.lock").exists()


def test_project_sync_rejects_a_hard_link_to_the_user_manifest(
    tmp_path: Path, git_repository: GitRepositoryFactory
) -> None:
    project = create_sync_project(tmp_path, git_repository, register=False)
    home = Path(project.environment["HOME"])
    manifest = home / ".config/ritebook.toml"
    manifest.parent.mkdir()
    manifest.write_text("skills = []\n")
    alternate = project.consumer / "user.toml"
    alternate.hardlink_to(manifest)

    result = project.cli("skills", "sync", "--file", str(alternate))

    assert result.returncode == 1
    assert "select user requirements directly" in result.stderr
    assert manifest.read_text() == "skills = []\n"
    assert not (project.consumer / "ritebook.lock").exists()
    assert not (home / ".config/ritebook.lock").exists()


def test_project_sync_does_not_read_a_hard_link_to_the_user_lockfile(
    tmp_path: Path, git_repository: GitRepositoryFactory
) -> None:
    project = create_sync_project(tmp_path, git_repository, register=False)
    home = Path(project.environment["HOME"])
    assert project.cli("skills", "init", "--user").returncode == 0
    assert project.cli("skills", "sync", "--user").returncode == 0
    personal = home / ".config/ritebook.lock"
    original = personal.read_bytes()
    project.requirements.write_text("skills = []\n")
    alternate = project.consumer / "ritebook.lock"
    alternate.hardlink_to(personal)

    result = project.cli("skills", "sync", "--force")

    assert result.returncode == 1
    assert "project lockfile must not select user configuration" in result.stderr
    assert alternate.samefile(personal)
    assert personal.read_bytes() == original


def test_user_contribution_reads_the_installed_skill_from_home(
    tmp_path: Path,
    git_repository: GitRepositoryFactory,
) -> None:
    project = create_sync_project(tmp_path, git_repository)
    home = Path(project.environment["HOME"])
    manifest = home / ".config/ritebook.toml"
    manifest.parent.mkdir()
    manifest.write_text(f'[[skills]]\nname = "{REFERENCE}"\ntarget_path = ".agents/skills/code-review"\n')
    installed = project.cli("skills", "sync", "--file", str(manifest), "--registry-path", str(project.registry))
    assert installed.returncode == 0, installed.stderr
    (home / ".agents/skills/code-review/guide.md").write_text("personal contribution\n")

    lockfile = home / ".config/ritebook.lock"
    mismatched = project.cli(
        "skills", "contribute", REFERENCE, "--lockfile", str(lockfile), "--file", str(project.requirements)
    )
    assert mismatched.returncode == 1
    assert "must be selected together" in mismatched.stderr

    contribution_root = tmp_path / "contributions"
    result = project.cli(
        "skills",
        "contribute",
        REFERENCE,
        "--lockfile",
        str(lockfile),
        "--contribution-root",
        str(contribution_root),
    )
    assert result.returncode == 0, result.stderr
    [changed] = contribution_root.glob("*/*/skills/code-review/guide.md")
    assert changed.read_text() == "personal contribution\n"
