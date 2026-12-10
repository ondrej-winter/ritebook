"""Exercise the proposed catalog and review directory through the source CLI."""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from tests.git_fixtures import committed_blob
from tests.integration.conftest import run_git, valid_skill_content
from tests.integration.sync_support import REFERENCE, create_sync_project

if TYPE_CHECKING:
    from subprocess import CompletedProcess

    from tests.integration.conftest import GitRepositoryFactory
    from tests.integration.sync_support import SyncProject


def _install_two_skills(tmp_path: Path, git_repository: GitRepositoryFactory) -> SyncProject:
    project = create_sync_project(tmp_path.resolve(), git_repository)
    repo = project.upstream.path
    header = repo / "skills" / "other" / "SKILL.md"
    header.parent.mkdir()
    header.write_text(valid_skill_content("other", "Uses $Id$ tags."))
    (repo / ".gitattributes").write_text("skills/other/SKILL.md ident text eol=crlf\nritebook-index.json ident\n")
    published = project.cli("indexes", "publish", "--skills-root", "skills", "--name", "company-skills", cwd=repo)
    assert published.returncode == 0, published.stderr
    project.upstream.commit_all("Publish a skill whose normal checkout expands its header")
    with project.requirements.open("a") as manifest:
        manifest.write('\n[[skills]]\nname = "company-skills/other"\ntarget = "agents"\n')
    installed = project.sync()
    assert installed.returncode == 0, installed.stderr
    (project.target / "guide.md").write_text("Proposed review edit.\n")
    return project


def _contribute(project: SyncProject, review_root: Path) -> CompletedProcess[str]:
    return project.cli(
        "skills",
        "contribute",
        REFERENCE,
        "--lockfile",
        str(project.lockfile),
        "--file",
        str(project.requirements),
        "--contribution-root",
        str(review_root),
    )


def test_review_publishes_untouched_skill_metadata_from_its_exact_committed_blob(
    tmp_path: Path, git_repository: GitRepositoryFactory
) -> None:
    project = _install_two_skills(tmp_path, git_repository)
    # A consumer checkout may itself publish an unrelated catalog and still
    # host its explicit, separate review directory.
    consumer = git_repository(project.consumer)
    (consumer.path / "ritebook-index.json").write_bytes((project.upstream.path / "ritebook-index.json").read_bytes())
    consumer.commit_all("Record consumer's independent catalog")
    review_root = consumer.path / "reviews"
    review = _contribute(project, review_root)
    assert review.returncode == 0, review.stderr
    [checkout] = review_root.glob("*/review-*")
    header = "skills/other/SKILL.md"
    assert committed_blob(checkout, header) == committed_blob(project.upstream.path, header)
    index = json.loads(committed_blob(checkout, "ritebook-index.json"))
    assert next(row["description"] for row in index["skills"] if row["name"] == "other") == "Uses $Id$ tags."
    assert run_git(checkout, "check-attr", "ident", "--", header).stdout.strip().endswith(": set")
    registered = project.cli(
        "indexes", "add", "--source", str(checkout), "--alias", "review", "--registry-path", str(project.registry)
    )
    assert registered.returncode == 0, registered.stderr
    destination = tmp_path / "installed-from-review"
    installed = project.cli(
        "skills", "install", "review/other", "--target", str(destination), "--registry-path", str(project.registry)
    )
    assert installed.returncode == 0, installed.stderr
    assert (destination / "SKILL.md").read_bytes() == committed_blob(checkout, header)


@pytest.mark.parametrize("area", ["selected", "unselected", "source", "cache"])
def test_review_rejects_protected_root_before_creating_any_workspace(
    tmp_path: Path, git_repository: GitRepositoryFactory, area: str
) -> None:
    project = _install_two_skills(tmp_path, git_repository)
    cache = Path(json.loads(project.registry.read_bytes())["indexes"][0]["source_cache_path"])
    unselected = project.target.parent / "other"
    # Ownership still protects an unselected installation whose header was removed.
    (unselected / "SKILL.md").unlink()
    protected = {"selected": project.target, "unselected": unselected, "source": project.upstream.path, "cache": cache}
    review_root = protected[area] / "new-reviews"
    previous_lock = project.lockfile.read_bytes()
    rejected = _contribute(project, review_root)
    assert rejected.returncode == 1, rejected.stderr
    assert "choose a contribution root outside" in rejected.stderr
    assert not review_root.exists()
    assert project.lockfile.read_bytes() == previous_lock


def test_review_namespace_cannot_enclose_an_installed_target(
    tmp_path: Path, git_repository: GitRepositoryFactory
) -> None:
    project = create_sync_project(tmp_path.resolve(), git_repository)
    namespace = hashlib.sha256(project.upstream.url.encode()).hexdigest()[:16]
    target = f"reviews/{namespace}/installed"
    project.requirements.write_text(f'[[skills]]\nname = "{REFERENCE}"\ntarget_path = "{target}"\n')
    project.sync().check_returncode()
    (project.consumer / target / "guide.md").write_text("Edited skill\n")
    rejected = _contribute(project, project.consumer / "reviews")
    assert rejected.returncode == 1, rejected.stderr
    assert "choose a contribution root outside" in rejected.stderr
    assert not list((project.consumer / "reviews" / namespace).glob("review-*"))


def test_review_workspace_leaves_unmanaged_target_untouched(
    tmp_path: Path, git_repository: GitRepositoryFactory
) -> None:
    project = _install_two_skills(tmp_path, git_repository)
    project.requirements.write_text(
        project.requirements.read_text().replace(
            'name = "company-skills/other"\ntarget = "agents"',
            'name = "company-skills/other"\ntarget_path = "existing-directory"',
        )
    )
    unmanaged = project.consumer / "existing-directory"
    unmanaged.mkdir()
    note = unmanaged / "notes.md"
    note.write_text("The owner keeps these files.\n")
    synced = project.sync()
    assert synced.returncode == 1, synced.stderr
    assert "unmanaged-target" in synced.stderr
    previous_lock = project.lockfile.read_bytes()

    result = _contribute(project, unmanaged / "reviews")

    assert result.returncode == 1, result.stdout
    assert "choose a contribution root outside" in result.stderr
    assert list(unmanaged.iterdir()) == [note]
    assert note.read_text() == "The owner keeps these files.\n"
    assert project.lockfile.read_bytes() == previous_lock


def test_historical_target_can_host_a_review_after_its_skill_tree_is_removed(
    tmp_path: Path, git_repository: GitRepositoryFactory
) -> None:
    project = _install_two_skills(tmp_path, git_repository)
    lock = json.loads(project.lockfile.read_bytes())
    old = next(entry for entry in lock["skills"] if entry["skill_name"] == "other")
    old.update(desired=False, status="retained")
    project.lockfile.write_text(json.dumps(lock))
    old_target = project.consumer / old["target"]
    reviews = old_target / "reviews"
    assert _contribute(project, reviews).returncode == 1
    assert not reviews.exists()
    shutil.rmtree(old_target)
    allowed = _contribute(project, reviews)
    assert allowed.returncode == 0, allowed.stderr
    assert list(reviews.glob("*/review-*"))
