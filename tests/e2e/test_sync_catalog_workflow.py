"""Installed-wheel verification for checkout-driven sync."""

from __future__ import annotations

import json
import os
import shutil
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from pathlib import Path

    from tests.e2e.conftest import CliRunner, GitRepositoryFactory, SkillWriter


@pytest.mark.parametrize("at_name_limit", [False, True], ids=["ordinary-target", "name-limit-target"])
def test_checkout_driven_sync_installs_and_reuses_project_binding_without_registration(
    tmp_path: Path,
    run_cli: CliRunner,
    git_repository: GitRepositoryFactory,
    write_valid_skill: SkillWriter,
    registry_path: Path,
    *,
    at_name_limit: bool,
) -> None:
    source = git_repository(tmp_path / "source")
    skill = write_valid_skill("example", "Helps with an example.")
    source_skills = source.path / "skills"
    shutil.copytree(skill.parent.parent, source_skills)
    guide = source_skills / "example" / "guide.md"
    guide.write_text("first revision\n", encoding="utf-8")
    run_cli(["indexes", "publish", "--name", "publisher", "--skills-root", "skills"], cwd=source.path).assert_success()
    source.commit_all("Publish example")
    consumer = tmp_path / "consumer"
    consumer.mkdir()
    target_name = "s" * os.pathconf(consumer, "PC_NAME_MAX") if at_name_limit else "installed"
    manifest = consumer / "skills.toml"
    manifest.write_text(
        f"""
[indexes.local]
source = "{source.url}"
[[skills]]
name = "local/example"
target_path = "{target_name}"
""".lstrip(),
        encoding="utf-8",
    )
    arguments = ["skills", "sync", "--file", str(manifest), "--registry-path", str(registry_path)]
    selected_lock = consumer / "ritebook.lock"
    target_guide = consumer / target_name / "guide.md"

    missing = run_cli([*arguments, "--skip-index-refresh"], cwd=consumer)
    missing.assert_failure()
    assert "run normal skills sync" in missing.stderr
    assert not selected_lock.exists()
    run_cli(arguments, cwd=consumer).assert_success()
    before = selected_lock.read_bytes()
    assert target_guide.read_text(encoding="utf-8") == "first revision\n"

    guide.write_text("advanced revision\n", encoding="utf-8")
    source.commit_all("Advance the skill")
    run_cli([*arguments, "--skip-index-refresh"], cwd=consumer).assert_success()
    assert selected_lock.read_bytes() == before
    assert target_guide.read_text(encoding="utf-8") == "first revision\n"

    run_cli(arguments, cwd=consumer).assert_success()
    assert target_guide.read_text(encoding="utf-8") == "advanced revision\n"
    assert (
        json.loads(selected_lock.read_bytes())["skills"][0]["source_revision"]
        != (json.loads(before)["skills"][0]["source_revision"])
    )
    assert not registry_path.exists()
    assert not (consumer / ".ritebook").exists()
    listing = run_cli(["indexes", "list", "--registry-path", str(registry_path)], cwd=consumer)
    listing.assert_success()
    assert listing.stdout == "No indexes registered\n"


def test_personal_sync_uses_its_manifest_and_lockfile_from_another_directory(
    tmp_path: Path,
    run_cli: CliRunner,
    git_repository: GitRepositoryFactory,
    write_valid_skill: SkillWriter,
) -> None:
    source = git_repository(tmp_path / "source")
    skill = write_valid_skill("example", "Helps with an example.")
    shutil.copytree(skill.parent.parent, source.path / "skills")
    run_cli(["indexes", "publish", "--name", "publisher", "--skills-root", "skills"], cwd=source.path).assert_success()
    source.commit_all("Publish example")

    run_cli(["skills", "init", "--user"], cwd=source.path).assert_success()
    home = tmp_path / "home"
    manifest = home / ".config/ritebook.toml"
    manifest.write_text(
        f'skills = [{{ name = "local/example", target = "codex" }}]\n'
        f'[targets]\ncodex = ".agents/skills"\n[indexes.local]\nsource = "{source.url}"\n',
        encoding="utf-8",
    )
    first = run_cli(["skills", "sync", "--user"], cwd=tmp_path)
    first.assert_success()
    assert "installed 1" in first.stdout
    assert (home / ".agents/skills/example/SKILL.md").read_bytes() == skill.read_bytes()
    assert not (tmp_path / "ritebook.lock").exists()
    lockfile = home / ".config/ritebook.lock"
    before = lockfile.read_bytes()
    rerun = run_cli(["skills", "sync", "--user"], cwd=source.path)
    rerun.assert_success()
    assert "unchanged 1" in rerun.stdout
    assert lockfile.read_bytes() == before
