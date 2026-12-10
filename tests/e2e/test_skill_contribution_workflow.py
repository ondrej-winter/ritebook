from __future__ import annotations

import json
import re
import shutil
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import pytest

from tests.e2e.conftest import run_git
from tests.git_fixtures import committed_blob

CATALOG_SKILL_PATH = Path("software-development/code-review")
SKILL_REFERENCE = "company-skills/software-development/code-review"
SOURCE_SKILL_PATH = Path("skills") / CATALOG_SKILL_PATH

if TYPE_CHECKING:
    from tests.e2e.conftest import (
        CliResult,
        CliRunner,
        GitRepository,
        GitRepositoryFactory,
        SkillWriter,
    )


@dataclass(frozen=True)
class InstalledContributionSkill:
    """Paths and repository state for one lockfile-backed installed skill."""

    source_repository: GitRepository
    consumer_repository: Path
    installed_skill: Path
    lockfile: Path
    contribution_root: Path


@pytest.mark.parametrize("dislocated_lock", [False, True])
def test_publish_skill_change_creates_isolated_branch_and_commit(
    tmp_path: Path,
    run_cli: CliRunner,
    write_valid_skill: SkillWriter,
    git_repository: GitRepositoryFactory,
    registry_path: Path,
    cache_root: Path,
    *,
    dislocated_lock: bool,
) -> None:
    installed = _install_contribution_skill(
        tmp_path=tmp_path,
        run_cli=run_cli,
        write_valid_skill=write_valid_skill,
        git_repository=git_repository,
        registry_path=registry_path,
        cache_root=cache_root,
    )
    if dislocated_lock:
        lockfile = tmp_path / "separate-state" / "skills.lock"
        lockfile.parent.mkdir()
        installed = replace(installed, lockfile=installed.lockfile.rename(lockfile))
    skill_file = installed.installed_skill / "SKILL.md"
    _replace_description(
        skill_file,
        replacement="Helps review code changes carefully.",
    )
    (installed.installed_skill / ".gitattributes").write_text("*.txt text eol=lf ident\n", encoding="utf-8")
    notes = installed.installed_skill / "notes.txt"
    notes.write_bytes(b"edited $Id: installed copy $\r\n")
    notes.chmod(0o755)
    baseline = _read_json(installed.lockfile)["skills"][0]
    skipped = run_cli(
        ["skills", "sync", "--registry-path", str(registry_path), "--lockfile", str(installed.lockfile)],
        cwd=installed.consumer_repository,
    )
    skipped.assert_failure()
    assert "local-changes" in skipped.stderr
    assert f"skills contribute {SKILL_REFERENCE} --lockfile {installed.lockfile}" in skipped.stderr
    manifest = installed.consumer_repository / "ritebook.toml"
    if dislocated_lock:
        assert f"--file {manifest}" in skipped.stderr
    else:
        assert "--file" not in skipped.stderr
    assert "Review every current declaration" in skipped.stderr
    preserved = _read_json(installed.lockfile)["skills"][0]
    assert preserved["installed_tree_digest"] == baseline["installed_tree_digest"]
    assert preserved["source_revision"] == baseline["source_revision"]
    assert preserved["status"] == "local_changes"
    assert not (installed.consumer_repository / ".ritebook").exists()

    result = (
        _publish_dislocated_skill_change(run_cli, installed)
        if dislocated_lock
        else _publish_skill_change(run_cli, installed)
    )

    result.assert_success()
    assert result.stderr == ""
    output = _prepared_output(result)
    assert output.skill_reference == SKILL_REFERENCE
    assert re.fullmatch(
        r"ritebook/skills-software-development-code-review-\d{14}",
        output.branch_name,
    )
    assert re.fullmatch(r"[0-9a-f]{40}", output.commit_hash)
    assert output.checkout.is_relative_to(installed.contribution_root)
    assert output.checkout != installed.source_repository.path
    assert output.next_step == (f"Next: cd {output.checkout} && git push origin {output.branch_name}")
    assert _git_output(output.checkout, "branch", "--show-current") == output.branch_name
    assert _git_output(output.checkout, "rev-parse", "HEAD") == output.commit_hash
    assert _git_output(output.checkout, "show", "-s", "--format=%s", "HEAD") == (
        "Update code-review skill from Ritebook contribution"
    )
    assert (output.checkout / SOURCE_SKILL_PATH / "SKILL.md").read_text(
        encoding="utf-8",
    ) == skill_file.read_text(encoding="utf-8")
    _assert_raw_review_blobs(output.checkout, notes)
    generated_index = _read_json(output.checkout / "ritebook-index.json")
    assert generated_index["skills_root"] == "skills"
    assert generated_index["skills"][0]["path"] == CATALOG_SKILL_PATH.as_posix()
    assert generated_index["skills"][0]["skill_file"] == (CATALOG_SKILL_PATH / "SKILL.md").as_posix()
    assert generated_index["skills"][0]["description"] == ("Helps review code changes carefully.")
    _assert_source_repository_unchanged(installed.source_repository)


def test_publish_skill_change_reports_no_local_changes(
    tmp_path: Path,
    run_cli: CliRunner,
    write_valid_skill: SkillWriter,
    git_repository: GitRepositoryFactory,
    registry_path: Path,
    cache_root: Path,
) -> None:
    installed = _install_contribution_skill(
        tmp_path=tmp_path,
        run_cli=run_cli,
        write_valid_skill=write_valid_skill,
        git_repository=git_repository,
        registry_path=registry_path,
        cache_root=cache_root,
    )

    result = _publish_skill_change(run_cli, installed)

    result.assert_success()
    assert result.stdout == (f"No local changes to publish for {SKILL_REFERENCE}\n")
    assert result.stderr == ""
    assert not installed.contribution_root.exists()
    _assert_source_repository_unchanged(installed.source_repository)


def test_publish_skill_change_rejects_collection_only_reference_before_checkout(
    tmp_path: Path,
    run_cli: CliRunner,
    write_valid_skill: SkillWriter,
    git_repository: GitRepositoryFactory,
    registry_path: Path,
    cache_root: Path,
) -> None:
    installed = _install_contribution_skill(
        tmp_path=tmp_path,
        run_cli=run_cli,
        write_valid_skill=write_valid_skill,
        git_repository=git_repository,
        registry_path=registry_path,
        cache_root=cache_root,
    )

    result = run_cli(
        [
            "skills",
            "contribute",
            "company-skills/software-development",
            "--lockfile",
            str(installed.lockfile),
            "--contribution-root",
            str(installed.contribution_root),
        ],
        cwd=installed.consumer_repository,
    )

    result.assert_failure()
    assert "no lockfile entry found for company-skills/software-development" in result.stderr
    assert not installed.contribution_root.exists()


def test_publish_skill_change_preserves_overlapping_branch_changes_for_review(
    tmp_path: Path,
    run_cli: CliRunner,
    write_valid_skill: SkillWriter,
    git_repository: GitRepositoryFactory,
    registry_path: Path,
    cache_root: Path,
) -> None:
    installed = _install_contribution_skill(
        tmp_path=tmp_path,
        run_cli=run_cli,
        write_valid_skill=write_valid_skill,
        git_repository=git_repository,
        registry_path=registry_path,
        cache_root=cache_root,
    )
    locked_commit = _git_output(installed.source_repository.path, "rev-parse", "HEAD")
    locked_branch = _git_output(installed.source_repository.path, "branch", "--show-current")
    _replace_description(installed.installed_skill / "SKILL.md", replacement="Helps review local code changes.")
    _replace_description(
        installed.source_repository.path / SOURCE_SKILL_PATH / "SKILL.md",
        replacement="Helps review upstream code changes.",
    )
    installed.source_repository.commit_all("Update skill upstream")

    result = _publish_skill_change(run_cli, installed)

    result.assert_success()
    output = _prepared_output(result)
    assert output.review_target == locked_branch
    assert _git_output(output.checkout, "rev-parse", "HEAD^") == locked_commit
    assert "Helps review local code changes." in (output.checkout / SOURCE_SKILL_PATH / "SKILL.md").read_text(
        encoding="utf-8"
    )
    _assert_source_repository_unchanged(installed.source_repository)


@pytest.mark.parametrize("testing_is_landed", [False, True])
def test_grouped_contribution_commits_review_edits_and_reconciles_only_landed_edits(
    tmp_path: Path,
    run_cli: CliRunner,
    write_valid_skill: SkillWriter,
    git_repository: GitRepositoryFactory,
    registry_path: Path,
    cache_root: Path,
    *,
    testing_is_landed: bool,
) -> None:
    installed = _install_contribution_skill(
        tmp_path=tmp_path,
        run_cli=run_cli,
        write_valid_skill=write_valid_skill,
        git_repository=git_repository,
        registry_path=registry_path,
        cache_root=cache_root,
        additional_skills=("testing", "documentation"),
    )
    targets = installed.installed_skill.parent
    before = {entry["skill_name"]: entry for entry in _read_json(installed.lockfile)["skills"]}
    (installed.installed_skill / "notes.md").write_text("Local review edit.\n", encoding="utf-8")
    (targets / "testing" / "notes.md").write_text("Already landed.\n", encoding="utf-8")
    (targets / "documentation" / "notes.md").write_text("Not selected.\n", encoding="utf-8")
    testing_path = SOURCE_SKILL_PATH.parent / "testing"
    if testing_is_landed:
        upstream_testing = installed.source_repository.path / testing_path
        (upstream_testing / "notes.md").write_text("Already landed.\n", encoding="utf-8")
        installed.source_repository.commit_all("Land testing notes upstream")

    testing_ref = SKILL_REFERENCE.rsplit("/", 1)[0] + "/testing"
    result = run_cli(
        ["skills", "contribute", SKILL_REFERENCE, testing_ref, "--contribution-root", str(installed.contribution_root)],
        cwd=installed.consumer_repository,
    )

    result.assert_success()
    proposal = _prepared_output(result)
    expected_references = SKILL_REFERENCE if testing_is_landed else f"{SKILL_REFERENCE}, {testing_ref}"
    assert proposal.skill_reference == expected_references
    assert _git_output(proposal.checkout, "rev-parse", "HEAD^") == before["code-review"]["source_revision"]
    expected_paths = {
        "ritebook-index.json",
        f"{SOURCE_SKILL_PATH.as_posix()}/notes.md",
    }
    if not testing_is_landed:
        expected_paths.add(f"{testing_path.as_posix()}/notes.md")
    assert (
        set(_git_output(proposal.checkout, "diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD").splitlines())
        == expected_paths
    )
    after = {entry["skill_name"]: entry for entry in _read_json(installed.lockfile)["skills"]}
    assert after["code-review"] == before["code-review"]
    assert after["documentation"] == before["documentation"]
    if testing_is_landed:
        assert f": {testing_ref}; updated ritebook.lock." in result.stdout
        assert after["testing"]["source_revision"] == _git_output(installed.source_repository.path, "rev-parse", "HEAD")
        assert after["testing"]["installed_tree_digest"] != before["testing"]["installed_tree_digest"]
    else:
        assert "Already upstream" not in result.stdout
        assert after["testing"] == before["testing"]
    assert (targets / "testing" / "notes.md").read_text(encoding="utf-8") == "Already landed.\n"
    assert (targets / "documentation" / "notes.md").read_text(encoding="utf-8") == "Not selected.\n"
    flags = ["--registry-path", str(registry_path)]
    run_cli(["indexes", "add", "--source", str(proposal.checkout), "--alias", "proposal", *flags]).assert_success()
    destination = tmp_path / "documented-skill-from-proposal"
    run_cli(
        ["skills", "install", "proposal/software-development/documentation", "--target", str(destination), *flags]
    ).assert_success()
    assert (destination / "SKILL.md").read_bytes() == committed_blob(
        proposal.checkout, "skills/software-development/documentation/SKILL.md"
    )


@dataclass(frozen=True)
class PreparedOutput:
    """Parsed successful contribution output used for observable assertions."""

    skill_reference: str
    branch_name: str
    commit_hash: str
    checkout: Path
    review_target: str
    next_step: str


def _install_contribution_skill(
    *,
    tmp_path: Path,
    run_cli: CliRunner,
    write_valid_skill: SkillWriter,
    git_repository: GitRepositoryFactory,
    registry_path: Path,
    cache_root: Path,
    additional_skills: tuple[str, ...] = (),
) -> InstalledContributionSkill:
    source_repository = git_repository(tmp_path / "published-index")
    fixture_skill_file = write_valid_skill(
        "code-review",
        "Helps review code changes.",
    )
    source_skills_root = source_repository.path / "skills"
    shutil.copytree(
        fixture_skill_file.parent,
        source_skills_root / CATALOG_SKILL_PATH,
    )
    for name in additional_skills:
        fixture_file = write_valid_skill(name, f"Helps with {name} and $Id$ tags.")
        shutil.copytree(fixture_file.parent, source_skills_root / CATALOG_SKILL_PATH.parent / name)
    if additional_skills:
        (source_repository.path / ".gitattributes").write_text("SKILL.md ident\n", encoding="utf-8")

    publish_result = run_cli(
        [
            "indexes",
            "publish",
            "--skills-root",
            "skills",
            "--name",
            "company-skills",
        ],
        cwd=source_repository.path,
    )
    publish_result.assert_success()
    source_repository.commit_all("Publish skill index")

    add_result = run_cli(
        [
            "indexes",
            "add",
            "--source",
            source_repository.url,
            "--registry-path",
            str(registry_path),
            "--cache-root",
            str(cache_root),
        ],
    )
    add_result.assert_success()

    consumer = tmp_path / "consumer"
    requirements_file = consumer / "ritebook.toml"
    lockfile = consumer / "ritebook.lock"
    contribution_root = tmp_path / "contributions"
    consumer.mkdir()
    requirements_file.write_text(
        """
[targets]
agents = ".agents/skills"

[[skills]]
name = "company-skills/software-development/code-review"
target = "agents"
""".lstrip()
        + "".join(
            f'\n[[skills]]\nname = "company-skills/software-development/{name}"\ntarget = "agents"\n'
            for name in additional_skills
        ),
        encoding="utf-8",
    )
    install_result = run_cli(
        [
            "skills",
            "sync",
            "--file",
            str(requirements_file),
            "--registry-path",
            str(registry_path),
            "--lockfile",
            str(lockfile),
        ],
        cwd=consumer,
    )
    install_result.assert_success()
    return InstalledContributionSkill(
        source_repository=source_repository,
        consumer_repository=consumer,
        installed_skill=consumer / ".agents" / "skills" / "code-review",
        lockfile=lockfile,
        contribution_root=contribution_root,
    )


def _publish_skill_change(
    run_cli: CliRunner,
    installed: InstalledContributionSkill,
) -> CliResult:
    return run_cli(
        [
            "skills",
            "contribute",
            SKILL_REFERENCE,
            "--contribution-root",
            str(installed.contribution_root),
        ],
        cwd=installed.consumer_repository,
    )


def _publish_dislocated_skill_change(run_cli: CliRunner, installed: InstalledContributionSkill) -> CliResult:
    args = [
        "skills",
        "contribute",
        SKILL_REFERENCE,
        "--lockfile",
        str(installed.lockfile),
        "--contribution-root",
        str(installed.contribution_root),
    ]
    ambiguous = run_cli(args, cwd=installed.lockfile.parent)
    ambiguous.assert_failure()
    assert "supply --file" in ambiguous.stderr
    assert not installed.contribution_root.exists()
    return run_cli([*args, "--file", "../consumer/ritebook.toml"], cwd=installed.lockfile.parent)


def _prepared_output(result: CliResult) -> PreparedOutput:
    lines = result.stdout.splitlines()
    assert len(lines) >= 6
    return PreparedOutput(
        skill_reference=lines[0].removeprefix("Prepared contribution for "),
        branch_name=lines[1].removeprefix("Branch: "),
        commit_hash=lines[2].removeprefix("Commit: "),
        checkout=Path(lines[3].removeprefix("Checkout: ")),
        review_target=lines[4].removeprefix("Review target: "),
        next_step=lines[5],
    )


def _replace_description(skill_file: Path, *, replacement: str) -> None:
    content = skill_file.read_text(encoding="utf-8")
    skill_file.write_text(
        content.replace("Helps review code changes.", replacement),
        encoding="utf-8",
    )


def _git_output(repository: Path, *arguments: str) -> str:
    return run_git(repository, *arguments).strip()


def _assert_raw_review_blobs(checkout: Path, notes: Path) -> None:
    notes_path = (SOURCE_SKILL_PATH / notes.name).as_posix()
    assert committed_blob(checkout, notes_path) == notes.read_bytes()
    assert _git_output(checkout, "ls-tree", "HEAD", notes_path).startswith("100755 ")
    assert committed_blob(checkout, "ritebook-index.json") == (checkout / "ritebook-index.json").read_bytes()


def _assert_source_repository_unchanged(repository: GitRepository) -> None:
    assert _git_output(repository.path, "status", "--short") == ""


def _read_json(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as file:
        return cast("dict[str, Any]", json.load(file))
