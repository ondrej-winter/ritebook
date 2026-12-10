"""Verify contribution against real, isolated Git and installation state."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import TYPE_CHECKING

from tests.git_fixtures import committed_blob
from tests.integration.conftest import GitRepository, run_git
from tests.integration.sync_support import REFERENCE, create_sync_project

if TYPE_CHECKING:
    from tests.integration.conftest import GitRepositoryFactory


def test_repeat_contribution_keeps_existing_review_edits(tmp_path: Path, git_repository: GitRepositoryFactory) -> None:
    root = tmp_path.resolve()
    project = create_sync_project(root, git_repository)
    assert project.sync().returncode == 0
    (project.target / "guide.md").write_text("local review edit\n")
    reviews = root / "reviews"
    args = (
        "skills",
        "contribute",
        REFERENCE,
        "--lockfile",
        str(project.lockfile),
        "--file",
        str(project.requirements),
        "--contribution-root",
        str(reviews),
    )
    first = project.cli(*args)
    assert first.returncode == 0, first.stderr
    first_checkout = _checkout(first.stdout)
    pending = first_checkout / "uncommitted-review-notes"
    pending.write_text("pending notes\n")
    second = project.cli(*args)
    assert second.returncode == 0, second.stderr
    assert _checkout(second.stdout) != first_checkout
    assert pending.read_text() == "pending notes\n"


def test_landed_edit_advances_only_lockfile(tmp_path: Path, git_repository: GitRepositoryFactory) -> None:
    root = tmp_path.resolve()
    project = create_sync_project(root, git_repository)
    assert project.sync().returncode == 0
    (project.target / "guide.md").write_text("landed edit\n")
    project.advance_source("landed edit\n")
    prior = json.loads(project.lockfile.read_bytes())["skills"][0]
    contribution = project.cli(
        "skills",
        "contribute",
        REFERENCE,
        "--lockfile",
        str(project.lockfile),
        "--file",
        str(project.requirements),
        "--contribution-root",
        str(root / "reviews"),
    )
    assert contribution.returncode == 0, contribution.stderr
    assert "Already upstream on" in contribution.stdout
    assert not (root / "reviews").exists()
    entry = json.loads(project.lockfile.read_bytes())["skills"][0]
    assert entry["source_revision"] != prior["source_revision"]
    assert entry["installed_tree_digest"] != prior["installed_tree_digest"]
    assert (project.target / "guide.md").read_text() == "landed edit\n"


def test_dislocated_lockfile_uses_explicit_manifest_instead_of_decoy_targets(
    tmp_path: Path, git_repository: GitRepositoryFactory
) -> None:
    root = tmp_path.resolve()
    project = create_sync_project(root, git_repository)
    assert project.sync().returncode == 0
    (project.target / "guide.md").write_text("already landed in the correct checkout\n")
    project.advance_source("already landed in the correct checkout\n")
    invocation = root / "other-project"
    invocation.mkdir()
    for decoy in (invocation, project.lockfile.parent):
        (decoy / "ritebook.toml").write_text("[targets]\n")
        decoy_target = decoy / "skills" / "code-review"
        shutil.copytree(project.target, decoy_target)
        (decoy_target / "guide.md").write_text("decoy\n")

    before = project.lockfile.read_bytes()
    args = (
        "skills",
        "contribute",
        REFERENCE,
        "--lockfile",
        str(project.lockfile),
        "--contribution-root",
        str(root / "reviews"),
    )
    ambiguous = project.cli(*args, cwd=invocation)
    assert ambiguous.returncode != 0
    assert "supply --file" in ambiguous.stderr
    assert project.lockfile.read_bytes() == before

    result = project.cli(*args, "--file", "../consumer/ritebook.toml", cwd=invocation)
    assert result.returncode == 0, result.stderr
    assert "Already upstream on" in result.stdout
    assert project.lockfile.read_bytes() != before
    assert not (root / "reviews").exists()


def test_contribution_targets_the_recorded_branch_after_source_default_changes(
    tmp_path: Path, git_repository: GitRepositoryFactory
) -> None:
    root = tmp_path.resolve()
    project = create_sync_project(root, git_repository, register=False)
    run_git(project.upstream.path, "switch", "-c", "recorded-branch")
    added = project.cli("indexes", "add", "--source", project.upstream.url, "--registry-path", str(project.registry))
    assert added.returncode == 0, added.stderr
    assert project.sync().returncode == 0
    baseline = json.loads(project.lockfile.read_bytes())["skills"][0]
    project.advance_source("upstream overlapping edit\n")
    run_git(project.upstream.path, "switch", "-c", "new-default")
    project.advance_source("unrelated default branch edit\n")
    (project.target / "guide.md").write_text("local overlapping edit\n")
    result = project.cli(
        "skills",
        "contribute",
        REFERENCE,
        "--lockfile",
        str(project.lockfile),
        "--file",
        str(project.requirements),
        "--contribution-root",
        str(root / "reviews"),
    )
    assert result.returncode == 0, result.stderr
    assert "Review target: recorded-branch" in result.stdout
    checkout = _checkout(result.stdout)
    assert run_git(checkout, "rev-parse", "HEAD^").stdout.strip() == baseline["source_revision"]
    assert (checkout / "skills" / "code-review" / "guide.md").read_text() == "local overlapping edit\n"


def test_contribution_reports_selection_when_bound_index_cannot_be_verified(
    tmp_path: Path, git_repository: GitRepositoryFactory
) -> None:
    root = tmp_path.resolve()
    project = create_sync_project(root, git_repository)
    project.sync().check_returncode()
    (project.target / "guide.md").write_text("local review edit\n")
    lock = json.loads(project.lockfile.read_bytes())
    lock["skills"][0]["index_digest"] = f"sha256:{'0' * 64}"
    project.lockfile.write_text(json.dumps(lock))
    baseline = project.lockfile.read_bytes()
    review_root = root / "reviews"

    result = project.cli(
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

    assert result.returncode == 1
    assert REFERENCE in result.stderr
    assert "reinstall" in result.stderr
    assert not review_root.exists()
    assert project.lockfile.read_bytes() == baseline


def test_mode_only_difference_is_not_already_upstream(tmp_path: Path, git_repository: GitRepositoryFactory) -> None:
    root = tmp_path.resolve()
    project = create_sync_project(root, git_repository)
    assert project.sync().returncode == 0
    (project.target / "guide.md").write_text("landed edit\n")
    (project.target / "guide.md").chmod(0o755)
    project.advance_source("landed edit\n")
    baseline = project.lockfile.read_bytes()
    result = project.cli(
        "skills",
        "contribute",
        REFERENCE,
        "--lockfile",
        str(project.lockfile),
        "--file",
        str(project.requirements),
        "--contribution-root",
        str(root / "reviews"),
    )
    assert result.returncode == 0, result.stderr
    assert "Already upstream" not in result.stdout
    assert project.lockfile.read_bytes() == baseline
    checkout = _checkout(result.stdout)
    assert run_git(checkout, "ls-tree", "HEAD", "skills/code-review/guide.md").stdout.startswith("100755 ")


def test_review_commit_retains_raw_files_and_deletions_under_git_attributes(
    tmp_path: Path, git_repository: GitRepositoryFactory
) -> None:
    root = tmp_path.resolve()
    project = create_sync_project(root, git_repository)
    (project.upstream.path / ".gitattributes").write_text("*.txt text eol=lf ident\nritebook-index.json ident\n")
    project.upstream.commit_all("Set repository attributes")
    assert project.sync().returncode == 0
    header = project.target / "SKILL.md"
    header.write_text(header.read_text().replace("Helps review changes.", '"Reviews $Id: local edits $ carefully."'))
    (project.target / "guide.md").unlink()
    notes = project.target / "line\tbreak.txt"
    notes.write_bytes(b"edited $Id: installed copy $\r\n")
    notes.chmod(0o755)
    project.environment.update(GIT_CONFIG_COUNT="3", GIT_CONFIG_KEY_2="core.filemode", GIT_CONFIG_VALUE_2="false")

    result = project.cli(
        "skills",
        "contribute",
        REFERENCE,
        "--lockfile",
        str(project.lockfile),
        "--file",
        str(project.requirements),
        "--contribution-root",
        str(root / "reviews"),
    )

    assert result.returncode == 0, result.stderr
    checkout = _checkout(result.stdout)
    notes_path = f"skills/code-review/{notes.name}"
    assert committed_blob(checkout, notes_path) == notes.read_bytes()
    assert run_git(checkout, "ls-tree", "HEAD", notes_path).stdout.startswith("100755 ")
    assert not run_git(checkout, "ls-tree", "HEAD", "skills/code-review/guide.md").stdout
    assert committed_blob(checkout, "ritebook-index.json") == (checkout / "ritebook-index.json").read_bytes()


def test_review_rejects_empty_directories_before_committing_or_updating_lockfile(
    tmp_path: Path, git_repository: GitRepositoryFactory
) -> None:
    root = tmp_path.resolve()
    project = create_sync_project(root, git_repository)
    assert project.sync().returncode == 0
    (project.target / "empty").mkdir()
    baseline = project.lockfile.read_bytes()
    reviews = root / "reviews"
    result = project.cli(
        "skills",
        "contribute",
        REFERENCE,
        "--lockfile",
        str(project.lockfile),
        "--file",
        str(project.requirements),
        "--contribution-root",
        str(reviews),
    )

    assert result.returncode == 1
    assert "empty director" in result.stderr
    assert REFERENCE in result.stderr
    assert project.lockfile.read_bytes() == baseline
    for checkout in reviews.glob("*/review-*"):
        revision = json.loads(baseline)["skills"][0]["source_revision"]
        assert run_git(checkout, "rev-parse", "HEAD").stdout.strip() == revision


def test_review_with_invalid_header_reports_how_to_lint_the_retained_catalog(
    tmp_path: Path, git_repository: GitRepositoryFactory
) -> None:
    root = tmp_path.resolve()
    project = create_sync_project(root, git_repository)
    project.sync().check_returncode()
    header = project.target / "SKILL.md"
    sample = "review-only body content"
    header.write_text(f"---\nname: code-review\ndescription: 42\n---\n{sample}\n")
    previous_lock = project.lockfile.read_bytes()
    reviews = root / "reviews"
    result = project.cli(
        "skills",
        "contribute",
        REFERENCE,
        "--lockfile",
        str(project.lockfile),
        "--file",
        str(project.requirements),
        "--contribution-root",
        str(reviews),
    )

    [checkout] = reviews.glob("*/review-*")
    assert result.returncode == 1
    assert "ritebook skills lint --root" in result.stderr
    assert str(checkout / "skills") in result.stderr
    assert sample not in result.stderr
    assert "Traceback" not in result.stderr
    assert run_git(checkout, "branch", "--list", "ritebook/*").stdout == ""
    assert project.lockfile.read_bytes() == previous_lock


def test_contribution_rejects_symlinked_review_root_without_writing_through_it(
    tmp_path: Path, git_repository: GitRepositoryFactory
) -> None:
    root = tmp_path.resolve()
    project = create_sync_project(root, git_repository)
    assert project.sync().returncode == 0
    (project.target / "guide.md").write_text("local review edit\n")
    unowned = root / "unowned"
    unowned.mkdir()
    review_root = root / "reviews"
    review_root.symlink_to(unowned, target_is_directory=True)
    prior = project.lockfile.read_bytes()
    result = project.cli(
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
    assert result.returncode != 0
    assert "workspace path contains a symlink" in result.stderr
    assert list(unowned.iterdir()) == []
    assert project.lockfile.read_bytes() == prior


def test_contribution_verifies_a_sha256_git_commit(
    tmp_path: Path,
) -> None:
    def create_sha256_repository(path: Path) -> GitRepository:
        path.mkdir()
        run_git(path, "init", "--object-format=sha256")
        run_git(path, "config", "user.name", "Ritebook Integration")
        run_git(path, "config", "user.email", "ritebook-integration@example.invalid")
        return GitRepository(path)

    root = tmp_path.resolve()
    project = create_sync_project(root, create_sha256_repository)
    assert project.sync().returncode == 0
    lock = json.loads(project.lockfile.read_bytes())
    assert len(lock["skills"][0]["source_revision"]) == 64
    (project.target / "guide.md").write_text("local review edit\n")
    result = project.cli(
        "skills",
        "contribute",
        REFERENCE,
        "--lockfile",
        str(project.lockfile),
        "--file",
        str(project.requirements),
        "--contribution-root",
        str(root / "reviews"),
    )
    assert result.returncode == 0, result.stderr
    assert (
        run_git(_checkout(result.stdout), "rev-parse", "HEAD^").stdout.strip() == lock["skills"][0]["source_revision"]
    )


def _checkout(output: str) -> Path:
    return Path(next(line.removeprefix("Checkout: ") for line in output.splitlines() if line.startswith("Checkout: ")))
