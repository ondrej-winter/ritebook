from __future__ import annotations

import json
import shutil
from typing import TYPE_CHECKING

import pytest

from tests.integration.sync_support import REFERENCE, create_sync_project

if TYPE_CHECKING:
    from pathlib import Path

    from tests.integration.conftest import GitRepositoryFactory
    from tests.integration.sync_support import SyncProject


# Produced by the earlier writer for the committed tree in _historical_digest_project.
HISTORICAL_DIGEST = "sha256:67f0544e3a9049ae08cc3670b505cb2fa53a11ecf48440c27c2ba2fe7ac2bceb"


def _historical_digest_project(tmp_path: Path, git_repository: GitRepositoryFactory) -> SyncProject:
    project = create_sync_project(tmp_path.resolve(), git_repository)
    skill = project.upstream.path / "skills" / "code-review"
    (skill / "a").mkdir()
    (skill / "a/z").touch()
    (skill / "a.txt").touch()
    project.upstream.commit_all("Include paths whose canonical and historical ordering differ")
    result = project.sync()
    assert result.returncode == 0, result.stderr
    return project


@pytest.mark.parametrize("edited", [False, True])
def test_historical_tree_digest_preserves_edits_and_migrates_verified_baselines(
    tmp_path: Path, git_repository: GitRepositoryFactory, *, edited: bool
) -> None:
    project = _historical_digest_project(tmp_path, git_repository)
    lock = json.loads(project.lockfile.read_bytes())
    canonical = lock["skills"][0]["installed_tree_digest"]
    assert canonical != HISTORICAL_DIGEST
    lock["skills"][0]["installed_tree_digest"] = HISTORICAL_DIGEST
    project.lockfile.write_text(json.dumps(lock))

    guide = project.target / "guide.md"
    if edited:
        guide.write_text("local edit\n")
    identity = guide.stat().st_ino
    contribution = project.cli(
        "skills",
        "contribute",
        REFERENCE,
        "--lockfile",
        str(project.lockfile),
        "--file",
        str(project.requirements),
        "--contribution-root",
        str(tmp_path / "reviews"),
    )
    assert contribution.returncode == 0, contribution.stderr
    assert ("Prepared contribution" if edited else "No local changes") in contribution.stdout
    result = project.sync()
    stored = json.loads(project.lockfile.read_bytes())["skills"][0]
    assert guide.stat().st_ino == identity
    if edited:
        assert result.returncode == 1
        assert "local-changes" in result.stderr
        assert stored["installed_tree_digest"] == HISTORICAL_DIGEST
        assert guide.read_text() == "local edit\n"
    else:
        assert result.returncode == 0, result.stderr
        assert "unchanged 1" in result.stdout
        assert stored["installed_tree_digest"] == canonical


def test_direct_install_recognizes_an_unchanged_historical_baseline_and_preserves_a_later_edit(
    tmp_path: Path, git_repository: GitRepositoryFactory
) -> None:
    project = _historical_digest_project(tmp_path, git_repository)
    target = project.consumer / "direct"
    ownership = project.registry.with_name("installations.json")
    args = (
        "skills",
        "install",
        REFERENCE,
        "--target",
        str(target),
        "--registry-path",
        str(project.registry),
        "--installation-registry-path",
        str(ownership),
    )
    initial = project.cli(*args)
    assert initial.returncode == 0, initial.stderr
    state = json.loads(ownership.read_bytes())
    canonical = state["installations"][0]["installed_tree_digest"]
    assert canonical != HISTORICAL_DIGEST
    state["installations"][0]["installed_tree_digest"] = HISTORICAL_DIGEST
    ownership.write_text(json.dumps(state))
    unchanged = project.cli(*args)
    assert unchanged.returncode == 1
    assert "already exists" in unchanged.stderr

    guide = target / "guide.md"
    guide.write_text("direct local edit\n")
    edited = project.cli(*args)
    assert edited.returncode == 1
    assert "has local changes and was preserved" in edited.stderr
    assert guide.read_text() == "direct local edit\n"
    forced = project.cli(*args, "--force")
    assert forced.returncode == 0, forced.stderr
    assert json.loads(ownership.read_bytes())["installations"][0]["installed_tree_digest"] == canonical


def test_direct_install_rejects_state_overlap_before_creating_staging_parents(
    tmp_path: Path, git_repository: GitRepositoryFactory
) -> None:
    project = create_sync_project(tmp_path, git_repository)
    state = project.consumer / "installer-state"
    target = state / "transactions" / "nested" / "code-review"

    result = project.cli(
        "skills",
        "install",
        REFERENCE,
        "--target",
        str(target),
        "--force",
        "--registry-path",
        str(project.registry),
        "--installation-registry-path",
        str(state / "installations.json"),
    )

    assert result.returncode == 1
    assert "overlaps the installer's state" in result.stderr
    assert not (state / "transactions").exists()
    assert not (state / "installations.json").exists()
    assert not (state / "installation-transaction.json").exists()


@pytest.mark.parametrize("ledger", ["conflicting", "malformed"])
def test_sync_custom_lockfile_survives_relocation_and_ignores_legacy_artifacts(
    tmp_path: Path,
    git_repository: GitRepositoryFactory,
    ledger: str,
) -> None:
    project = create_sync_project(tmp_path, git_repository)
    assert project.sync().returncode == 0
    before = project.lockfile.read_bytes()
    legacy = project.consumer / ".ritebook"
    legacy.mkdir()
    for name, content in {
        "installations.json": b"malformed ledger",
        "transaction.json": b"malformed journal",
        "install.lock": b"old lock",
        "user.txt": b"unrelated sentinel",
    }.items():
        (legacy / name).write_bytes(content)
    if ledger == "conflicting":
        entry = json.loads(before)["skills"][0]
        entry.update(workflow="sync", canonical_target=str(project.target), installed_tree_digest=f"sha256:{'0' * 64}")
        (legacy / "installations.json").write_text(json.dumps({"schema_version": 3, "installations": [entry]}))
    old = {path.name: path.read_bytes() for path in legacy.iterdir()}
    relocated = tmp_path / "relocated"
    shutil.move(str(project.consumer), relocated)
    project.consumer = relocated
    result = project.sync()
    assert result.returncode == 0, result.stderr
    assert "unchanged 1" in result.stdout
    assert project.lockfile.read_bytes() == before
    assert {path.name: path.read_bytes() for path in (relocated / ".ritebook").iterdir()} == old


@pytest.mark.parametrize("force", [False, True])
def test_sync_refuses_another_manifests_lockfile_without_mutating_state(
    tmp_path: Path, git_repository: GitRepositoryFactory, *, force: bool
) -> None:
    project = create_sync_project(tmp_path, git_repository)
    project.sync().check_returncode()
    original_lockfile = project.lockfile.read_bytes()
    original_registry = project.registry.read_bytes()
    project.advance_source("A new upstream version.\n")
    other_project = tmp_path / "other-project"
    other_project.mkdir()
    other_manifest = other_project / project.requirements.name
    other_manifest.write_bytes(project.requirements.read_bytes())
    arguments = project.sync_arguments(force=force)
    arguments[arguments.index("--file") + 1] = str(other_manifest)

    result = project.cli(*arguments, cwd=other_project)

    assert result.returncode == 1, result.stdout
    assert "lockfile was recorded for a different requirements file" in result.stderr
    assert "Traceback" not in result.stderr
    assert "partially completed" not in result.stderr
    assert project.lockfile.read_bytes() == original_lockfile
    assert project.registry.read_bytes() == original_registry
    assert not (other_project / "skills").exists()


def test_preserved_edit_remains_contributable_with_custom_lockfile_and_manifest(
    tmp_path: Path,
    git_repository: GitRepositoryFactory,
) -> None:
    project = create_sync_project(tmp_path, git_repository)
    assert project.sync().returncode == 0
    baseline = json.loads(project.lockfile.read_bytes())["skills"][0]
    edited = project.target / "guide.md"
    edited.write_text("local contribution\n")
    skipped = project.sync()
    assert skipped.returncode == 1
    assert f"skills contribute {REFERENCE} --lockfile {project.lockfile}" in skipped.stderr
    assert f"--file {project.requirements}" in skipped.stderr
    preserved = json.loads(project.lockfile.read_bytes())["skills"][0]
    assert preserved["installed_tree_digest"] == baseline["installed_tree_digest"]
    assert preserved["source_revision"] == baseline["source_revision"]
    assert preserved["status"] == "local_changes"
    contribution_root = tmp_path / "contributions"
    result = project.cli(
        "skills",
        "contribute",
        REFERENCE,
        "--lockfile",
        str(project.lockfile),
        "--file",
        str(project.requirements),
        "--contribution-root",
        str(contribution_root),
    )
    assert result.returncode == 0, result.stderr
    assert f"Prepared contribution for {REFERENCE}" in result.stdout
    assert "git push origin" in result.stdout
    [changed] = contribution_root.glob("*/*/skills/code-review/guide.md")
    assert changed.read_text() == "local contribution\n"
    assert (project.upstream.path / "skills/code-review/guide.md").read_text() == "original verified guide\n"
    assert not (project.consumer / ".ritebook").exists()


@pytest.mark.parametrize("content", ['{"schema_version":1}', "malformed"])
@pytest.mark.parametrize("force", [False, True])
def test_invalid_selected_lockfile_remains_fatal_despite_old_ledger(
    tmp_path: Path,
    git_repository: GitRepositoryFactory,
    content: str,
    *,
    force: bool,
) -> None:
    project = create_sync_project(tmp_path, git_repository)
    legacy = project.consumer / ".ritebook"
    legacy.mkdir()
    (legacy / "installations.json").write_bytes(b"malformed old ledger")
    project.lockfile.parent.mkdir()
    project.lockfile.write_text(content)
    result = project.sync(force=force)
    assert result.returncode == 1
    assert not project.target.exists()
    assert project.lockfile.read_text() == content
    assert (legacy / "installations.json").read_bytes() == b"malformed old ledger"
