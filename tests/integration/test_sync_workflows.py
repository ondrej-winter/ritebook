from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from ritebook.cli import main
from ritebook.features.skill_installation.adapters.outbound.filesystem_installer import FilesystemSkillInstallerAdapter
from tests.integration.sync_support import REFERENCE, create_sync_project

if TYPE_CHECKING:
    from ritebook.features.skill_installation.application.dtos import (
        InstallableSkill,
        PlannedInstallTarget,
        ResolvedSkillSource,
        StagedSkillTree,
    )
    from tests.integration.conftest import GitRepositoryFactory
    from tests.integration.sync_support import SyncProject


# Produced by the earlier writer for the committed tree in _historical_digest_project.
HISTORICAL_DIGEST = "sha256:67f0544e3a9049ae08cc3670b505cb2fa53a11ecf48440c27c2ba2fe7ac2bceb"


@pytest.mark.parametrize("option", ["--file", "--lockfile"])
def test_sync_reports_path_resolution_permission_errors_without_a_traceback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    option: str,
) -> None:
    unreadable = tmp_path / "unreadable"
    real_resolve = Path.resolve

    def deny_resolution(path: Path, *, strict: bool = False) -> Path:
        if path == unreadable:
            msg = "raw test filesystem diagnostics"
            raise PermissionError(msg)
        return real_resolve(path, strict=strict)

    arguments = ["skills", "sync", "--file", str(tmp_path / "ritebook.toml")]
    if option == "--file":
        arguments[-1] = str(unreadable)
    else:
        arguments.extend(("--lockfile", str(unreadable)))
    monkeypatch.setattr(Path, "resolve", deny_resolution)

    assert main(arguments) == 1

    diagnostic = capsys.readouterr().err
    assert "unable to resolve the selected" in diagnostic
    assert "raw test filesystem diagnostics" not in diagnostic
    assert "Traceback" not in diagnostic
    assert list(tmp_path.iterdir()) == []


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


@pytest.mark.parametrize("direct", [False, True])
@pytest.mark.parametrize("change", ["target", "candidate"])
def test_force_installation_rejects_changes_after_inspection_or_staging(
    tmp_path: Path,
    git_repository: GitRepositoryFactory,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    change: str,
    *,
    direct: bool,
) -> None:
    project = create_sync_project(tmp_path, git_repository)
    if direct:
        ownership = tmp_path / "state" / "installations.json"
        arguments = [
            "skills",
            "install",
            REFERENCE,
            "--target",
            str(project.target),
            "--registry-path",
            str(project.registry),
            "--installation-registry-path",
            str(ownership),
        ]
    else:
        ownership = project.lockfile
        arguments = project.sync_arguments()
    project.cli(*arguments).check_returncode()
    prior_ownership = ownership.read_bytes()
    for key, value in project.environment.items():
        monkeypatch.setenv(key, value)
    monkeypatch.chdir(project.consumer)
    original_stage = FilesystemSkillInstallerAdapter.stage
    original = tmp_path / "original-installed-tree"
    expected_inode = project.target.stat().st_ino

    def stage_with_change(
        installer: FilesystemSkillInstallerAdapter,
        *,
        source: ResolvedSkillSource,
        skill: InstallableSkill,
        target: PlannedInstallTarget,
    ) -> StagedSkillTree:
        nonlocal expected_inode
        live = Path(target.canonical_target)
        if change == "target":
            live.rename(original)
            shutil.copytree(original, live)
            expected_inode = live.stat().st_ino
            assert not original.samefile(live)
        staged = original_stage(installer, source=source, skill=skill, target=target)
        if change == "candidate":
            (Path(staged.staged_path) / "guide.md").write_text("unverified bytes\n")
        return staged

    monkeypatch.setattr(FilesystemSkillInstallerAdapter, "stage", stage_with_change)
    status = main([*arguments, "--force"])

    assert status == 1
    diagnostic = capsys.readouterr().err
    expected_diagnostic = "changed after inspection" if change == "target" else "changed after staging"
    assert expected_diagnostic in diagnostic
    assert "Traceback" not in diagnostic
    assert project.target.stat().st_ino == expected_inode
    assert (project.target / "guide.md").read_text() == "original verified guide\n"
    assert ownership.read_bytes() == prior_ownership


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


@pytest.mark.parametrize("selection", ["target", "target-base", "lockfile", "lockfile-alias", "new-lockfile"])
def test_project_sync_reserves_legacy_state_before_catalog_activation(
    tmp_path: Path, git_repository: GitRepositoryFactory, selection: str
) -> None:
    project = create_sync_project(tmp_path, git_repository)
    legacy = project.consumer / ".ritebook"
    previous: dict[Path, bytes] = {}
    lockfile = project.lockfile
    if selection != "new-lockfile":
        legacy.mkdir()
        previous[legacy / "installation-transaction.json"] = b"unresolved legacy journal"
        previous[legacy / "user-note.txt"] = b"unrelated user file"
        for path, content in previous.items():
            path.write_bytes(content)
    if selection == "target":
        project.requirements.write_text(f'[[skills]]\nname = "{REFERENCE}"\ntarget_path = ".ritebook"\n')
    elif selection == "target-base":
        project.requirements.write_text(
            f'[targets]\nlegacy = ".ritebook"\n[[skills]]\nname = "{REFERENCE}"\ntarget = "legacy"\n'
        )
    else:
        lockfile = legacy / "new.lock"
        if selection == "lockfile-alias":
            alias = project.consumer / "metadata"
            alias.symlink_to(legacy, target_is_directory=True)
            lockfile = alias / "new.lock"
    before_registry = project.registry.read_bytes()
    project.advance_source("Updated source must not activate\n")

    result = project.cli(
        "skills",
        "sync",
        "--force",
        "--file",
        str(project.requirements),
        "--registry-path",
        str(project.registry),
        "--lockfile",
        str(lockfile),
    )

    assert result.returncode == 1
    assert "legacy .ritebook" in result.stderr
    assert "Traceback" not in result.stderr
    assert project.registry.read_bytes() == before_registry
    assert not project.target.exists()
    assert not lockfile.exists()
    assert {path: path.read_bytes() for path in legacy.rglob("*")} == previous
    assert legacy.exists() is bool(previous)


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
