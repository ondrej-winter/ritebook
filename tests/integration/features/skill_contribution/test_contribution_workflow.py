"""Verify contribution against real, isolated Git and installation state."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from pathlib import Path
from subprocess import CalledProcessError
from typing import TYPE_CHECKING

import pytest

from ritebook.shared_kernel.strict_json import MAX_STRICT_JSON_INPUT_BYTES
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


@pytest.mark.parametrize("override", ["--lockfile", "--file", "--contribution-root"])
def test_contribution_reports_unresolvable_home_in_path_override(
    tmp_path: Path, git_repository: GitRepositoryFactory, override: str
) -> None:
    root = tmp_path.resolve()
    project = create_sync_project(root, git_repository)
    project.sync().check_returncode()
    (project.target / "guide.md").write_text("Review edit\n")
    before = project.lockfile.read_bytes()
    reviews = root / "reviews"
    paths = {
        "--lockfile": str(project.lockfile),
        "--file": str(project.requirements),
        "--contribution-root": str(reviews),
    }
    paths[override] = "~ritebook:nonexistent/path"

    result = project.cli("skills", "contribute", REFERENCE, *(part for pair in paths.items() for part in pair))

    assert result.returncode == 1, result.stdout
    assert "ritebook: error:" in result.stderr
    assert override in result.stderr
    assert "Traceback" not in result.stderr
    assert project.lockfile.read_bytes() == before
    assert not reviews.exists()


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


@pytest.mark.parametrize("override", ["--lockfile", "--file"])
def test_contribution_reports_paths_the_filesystem_cannot_inspect(
    tmp_path: Path, git_repository: GitRepositoryFactory, override: str
) -> None:
    root = tmp_path.resolve()
    project = create_sync_project(root, git_repository)
    project.sync().check_returncode()
    (project.target / "guide.md").write_text("Review edit\n")
    before = project.lockfile.read_bytes()
    reviews = root / "reviews"
    oversized_component = "x" * (os.pathconf(root, "PC_NAME_MAX") + 1)
    paths = {"--lockfile": str(project.lockfile), "--file": str(project.requirements)}
    paths[override] = str(root / oversized_component)

    result = project.cli(
        "skills",
        "contribute",
        REFERENCE,
        "--contribution-root",
        str(reviews),
        *(part for pair in paths.items() for part in pair),
    )

    assert result.returncode == 1, result.stdout
    assert "ritebook: error:" in result.stderr
    assert override in result.stderr
    assert "Traceback" not in result.stderr
    assert project.lockfile.read_bytes() == before
    assert not reviews.exists()


def test_contribution_reports_unavailable_git_without_modifying_review_state(
    tmp_path: Path, git_repository: GitRepositoryFactory
) -> None:
    root = tmp_path.resolve()
    project = create_sync_project(root, git_repository)
    project.sync().check_returncode()
    (project.target / "guide.md").write_text("Review edit\n")
    before = project.lockfile.read_bytes()
    reviews = root / "reviews"
    project.environment["PATH"] = str(root)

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

    assert result.returncode == 1, result.stdout
    assert "Git is installed and available on PATH" in result.stderr
    assert REFERENCE in result.stderr
    assert "Traceback" not in result.stderr
    assert project.lockfile.read_bytes() == before
    assert not reviews.exists()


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
    recorded_tip = run_git(project.upstream.path, "rev-parse", "HEAD").stdout.strip()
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
    with pytest.raises(CalledProcessError) as merge_error:
        run_git(
            checkout,
            "-c",
            "user.name=Ritebook Integration",
            "-c",
            "user.email=ritebook-integration@example.invalid",
            "-c",
            "rerere.enabled=false",
            "merge",
            "--no-commit",
            "--no-ff",
            recorded_tip,
        )
    assert merge_error.value.returncode == 1
    unresolved = run_git(checkout, "diff", "--name-only", "--diff-filter=U").stdout.splitlines()
    assert unresolved == ["skills/code-review/guide.md"]


@pytest.mark.parametrize(
    ("invalid_baseline", "diagnostic"),
    [
        ("index", "locked source index does not match"),
        ("branch", "could not fetch recorded branch"),
        ("revision", "locked source revision is unavailable"),
    ],
)
def test_contribution_reports_selection_when_baseline_is_unverifiable(
    tmp_path: Path, git_repository: GitRepositoryFactory, invalid_baseline: str, diagnostic: str
) -> None:
    root = tmp_path.resolve()
    project = create_sync_project(root, git_repository)
    project.sync().check_returncode()
    (project.target / "guide.md").write_text("local review edit\n")
    lock = json.loads(project.lockfile.read_bytes())
    [entry] = lock["skills"]
    if invalid_baseline == "branch":
        run_git(project.upstream.path, "switch", "-c", "replacement-default")
        run_git(project.upstream.path, "branch", "-D", entry["source_branch"].removeprefix("refs/heads/"))
    else:
        if invalid_baseline == "index":
            # Keep the original digest so provenance failure takes precedence
            # over attempting to parse the mismatched committed content.
            (project.upstream.path / "ritebook-index.json").write_bytes(b"not a catalog\n")
            entry["source_revision"] = project.upstream.commit_all("Replace the bound index")
        else:
            entry["source_revision"] = "1" * len(entry["source_revision"])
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
    assert diagnostic in result.stderr
    assert "reinstall" in result.stderr
    assert not review_root.exists()
    assert project.lockfile.read_bytes() == baseline


def test_contribution_rejects_rewritten_history_without_a_shared_review_base(
    tmp_path: Path, git_repository: GitRepositoryFactory
) -> None:
    root = tmp_path.resolve()
    project = create_sync_project(root, git_repository)
    project.sync().check_returncode()
    before_lock = project.lockfile.read_bytes()
    [entry] = json.loads(before_lock)["skills"]
    source = project.upstream.path
    run_git(source, "branch", "preserved-installation-base", entry["source_revision"])
    unrelated = run_git(source, "commit-tree", "HEAD^{tree}", "-m", "Rewrite source history").stdout.strip()
    run_git(source, "update-ref", entry["source_branch"], unrelated, entry["source_revision"])
    (project.target / "guide.md").write_text("local review edit\n")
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
    assert "locked revision is not an ancestor of the recorded branch; restore history or reinstall" in result.stderr
    assert not reviews.exists()
    assert project.lockfile.read_bytes() == before_lock
    assert run_git(source, "rev-parse", entry["source_branch"]).stdout.strip() == unrelated


def test_contribution_rejects_oversized_committed_baseline_catalog(
    tmp_path: Path, git_repository: GitRepositoryFactory
) -> None:
    root = tmp_path.resolve()
    project = create_sync_project(root, git_repository)
    project.sync().check_returncode()
    (project.target / "guide.md").write_text("local review edit\n")
    index = project.upstream.path / "ritebook-index.json"
    oversized = index.read_bytes().ljust(MAX_STRICT_JSON_INPUT_BYTES + 1)
    index.write_bytes(oversized)
    revision = project.upstream.commit_all("Record an oversized index")
    lock = json.loads(project.lockfile.read_bytes())
    [entry] = lock["skills"]
    entry.update(source_revision=revision, index_digest=f"sha256:{hashlib.sha256(oversized).hexdigest()}")
    before_lock = json.dumps(lock).encode()
    project.lockfile.write_bytes(before_lock)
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
    assert REFERENCE in result.stderr
    assert "exceeds the 16 MiB size limit" in result.stderr
    assert "republish" in result.stderr
    assert "reinstall" in result.stderr
    assert not reviews.exists()
    assert project.lockfile.read_bytes() == before_lock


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
