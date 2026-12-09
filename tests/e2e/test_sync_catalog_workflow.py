"""Installed-wheel verification for checkout-driven sync."""

from __future__ import annotations

import json
import shutil
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

    from tests.e2e.conftest import CliRunner, GitRepositoryFactory, SkillWriter


def test_checkout_driven_sync_installs_and_reuses_project_binding_without_registration(
    tmp_path: Path,
    run_cli: CliRunner,
    git_repository: GitRepositoryFactory,
    write_valid_skill: SkillWriter,
    registry_path: Path,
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
    manifest = consumer / "skills.toml"
    manifest.write_text(
        f"""
[indexes.local]
source = "{source.path.as_uri()}"
[[skills]]
name = "local/example"
target_path = "installed"
""".lstrip(),
        encoding="utf-8",
    )
    arguments = ["skills", "sync", "--file", str(manifest), "--registry-path", str(registry_path)]
    selected_lock = consumer / "ritebook.lock"
    target_guide = consumer / "installed" / "guide.md"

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
