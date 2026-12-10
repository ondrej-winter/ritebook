import errno
import hashlib
import json
import os
import stat
from dataclasses import dataclass, replace
from pathlib import Path

import pytest

from ritebook.features.skill_installation.adapters.outbound.filesystem_sync_writer import adapter as sync_writer
from ritebook.features.skill_installation.adapters.outbound.json_installation_state import JsonInstallationStateAdapter
from ritebook.features.skill_installation.adapters.outbound.tree_digest import canonical_tree_digest
from ritebook.features.skill_installation.application.dtos import (
    InstallationStatus,
    LandedSkillUpdate,
    ReconcileLandedSkillsCommand,
    ReconciliationIssue,
)
from ritebook.features.skill_installation.application.errors import InstallationPersistenceError
from ritebook.features.skill_installation.application.use_cases.reconcile_landed_skills import ReconcileLandedSkills
from tests.skill_installation_support import owned_installation


@dataclass(frozen=True)
class _Project:
    manifest: Path
    lockfile: Path
    installed_skill: Path
    original_lock: bytes


@pytest.fixture
def project(tmp_path: Path) -> _Project:
    manifest = tmp_path / "project" / "config" / "skills.toml"
    manifest.parent.mkdir(parents=True)
    manifest.write_text("# Fixture manifest\n")
    selected = owned_installation(target="skills/code-review", status=InstallationStatus.LOCAL_CHANGES)
    unrelated = owned_installation(target="skills/other", skill_name="other", status=InstallationStatus.LOCAL_CHANGES)
    lockfile = tmp_path / "metadata" / "shared.lock"
    lockfile.parent.mkdir()
    document = JsonInstallationStateAdapter().lockfile(
        (selected, unrelated),
        (
            ReconciliationIssue("local-changes", selected.target, "Selected change.", selected.requirement),
            ReconciliationIssue("other-issue", selected.target, "Unrelated issue on selected target."),
            ReconciliationIssue("local-changes", unrelated.target, "Unrelated change.", unrelated.requirement),
        ),
        str(lockfile),
        requirements_file="../project/config/skills.toml",
    )
    lockfile.write_bytes(document.content)
    skill_file = manifest.parent / selected.target / "SKILL.md"
    skill_file.parent.mkdir(parents=True)
    skill_file.write_text("Committed upstream content.\n")
    return _Project(manifest, lockfile, skill_file.parent, document.content)


def _reconcile(
    project: _Project,
    *,
    expected_tree_digest: str | None = None,
    skill_names: tuple[str, ...] = ("code-review",),
) -> None:
    updates = []
    for name in skill_names:
        entry = owned_installation(target=f"skills/{name}", skill_name=name)
        installed = project.manifest.parent / entry.target
        updates.append(
            LandedSkillUpdate(
                requirement=entry.requirement,
                target_id=entry.target_id,
                canonical_target=str(installed),
                source=entry.source,
                source_branch=entry.source_branch,
                previous_source_revision=entry.source_revision,
                previous_index_digest=entry.index_digest,
                previous_installed_tree_digest=entry.installed_tree_digest,
                source_revision="f" * 40,
                index_digest=f"sha256:{'d' * 64}",
                skill_path=f"new-catalog/{name}",
                skill_file=f"new-catalog/{name}/SKILL.md",
                installed_tree_digest=expected_tree_digest or canonical_tree_digest(installed),
            )
        )
    command = ReconcileLandedSkillsCommand(
        lockfile_path=str(project.lockfile),
        requirements_file=str(project.manifest),
        expected_lockfile_digest=f"sha256:{hashlib.sha256(project.original_lock).hexdigest()}",
        skills=tuple(updates),
    )
    use_case = ReconcileLandedSkills(
        state=JsonInstallationStateAdapter(), writer=sync_writer.FilesystemSyncWriterAdapter()
    )
    use_case.execute(command)


def test_reconciliation_advances_only_selected_entry_and_issue(project: _Project) -> None:
    previous = json.loads(project.original_lock)
    installed_before = (project.installed_skill / "SKILL.md").read_bytes()

    _reconcile(project)

    actual = json.loads(project.lockfile.read_bytes())
    old_entries = {entry["requirement"]: entry for entry in previous["skills"]}
    new_entries = {entry["requirement"]: entry for entry in actual["skills"]}
    assert new_entries["platform-skills/code-review"] == old_entries["platform-skills/code-review"] | {
        "status": "materialized",
        "source_revision": "f" * 40,
        "index_digest": f"sha256:{'d' * 64}",
        "skill_path": "new-catalog/code-review",
        "skill_file": "new-catalog/code-review/SKILL.md",
        "installed_tree_digest": canonical_tree_digest(project.installed_skill),
    }
    assert new_entries["platform-skills/other"] == old_entries["platform-skills/other"]
    assert actual["issues"] == [
        issue
        for issue in previous["issues"]
        if (issue["code"], issue.get("requirement")) != ("local-changes", "platform-skills/code-review")
    ]
    assert actual["state"] == "partial"
    assert (project.installed_skill / "SKILL.md").read_bytes() == installed_before
    assert sorted(path.name for path in project.lockfile.parent.iterdir()) == [project.lockfile.name]


def test_reconciliation_completes_when_every_outstanding_edit_landed(project: _Project) -> None:
    document = json.loads(project.original_lock)
    document["issues"] = [issue for issue in document["issues"] if issue["code"] == "local-changes"]
    prior = json.dumps(document).encode()
    project.lockfile.write_bytes(prior)
    other = project.manifest.parent / "skills" / "other" / "SKILL.md"
    other.parent.mkdir()
    other.write_text("Another committed upstream skill.\n")

    _reconcile(
        _Project(project.manifest, project.lockfile, project.installed_skill, prior),
        skill_names=("code-review", "other"),
    )

    actual = json.loads(project.lockfile.read_bytes())
    assert actual["state"] == "complete"
    assert actual["issues"] == []
    assert [entry["status"] for entry in actual["skills"]] == ["materialized", "materialized"]
    assert [entry["source_revision"] for entry in actual["skills"]] == ["f" * 40, "f" * 40]


def test_reconciliation_detects_changed_lockfile(project: _Project) -> None:
    concurrent = project.original_lock + b"\n"
    project.lockfile.write_bytes(concurrent)

    with pytest.raises(InstallationPersistenceError, match="lockfile changed"):
        _reconcile(project)

    assert project.lockfile.read_bytes() == concurrent


def test_reconciliation_refuses_another_manifest_with_the_same_target_root(project: _Project) -> None:
    other_manifest = project.manifest.with_name("other.toml")
    other_manifest.write_bytes(project.manifest.read_bytes())
    installed_before = (project.installed_skill / "SKILL.md").read_bytes()

    with pytest.raises(InstallationPersistenceError, match=r"not replaced.*different requirements file"):
        _reconcile(replace(project, manifest=other_manifest))

    assert project.lockfile.read_bytes() == project.original_lock
    assert (project.installed_skill / "SKILL.md").read_bytes() == installed_before


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (b'"schema_version": 3', b'"schema_version": 3.0'),
        (b'"state": "partial"', b'"state": []'),
        (b'"state": "partial"', b'"state": "partial", "state": "partial"'),
        (
            b'"requirements_file": "../project/config/skills.toml"',
            b'"requirements_file": "/machine/config/skills.toml"',
        ),
        (b'"requirements_file": "../project/config/skills.toml"', b'"requirements_file": "bad\\nname.toml"'),
    ],
)
def test_reconciliation_rejects_malformed_lock_metadata(project: _Project, before: bytes, after: bytes) -> None:
    malformed = project.original_lock.replace(before, after)
    assert malformed != project.original_lock
    project.lockfile.write_bytes(malformed)
    project = _Project(project.manifest, project.lockfile, project.installed_skill, malformed)

    with pytest.raises(InstallationPersistenceError, match="not replaced"):
        _reconcile(project)

    assert project.lockfile.read_bytes() == malformed


def test_reconciliation_revalidates_installed_tree(project: _Project) -> None:
    digest = canonical_tree_digest(project.installed_skill)
    (project.installed_skill / "SKILL.md").write_text("New local work.\n")

    with pytest.raises(InstallationPersistenceError, match="target changed"):
        _reconcile(project, expected_tree_digest=digest)

    assert project.lockfile.read_bytes() == project.original_lock


def test_reconciliation_rechecks_lockfile_after_syncing_candidate(
    project: _Project,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    newer = project.original_lock + b"\n"
    original_fsync = os.fsync

    def change_lockfile_during_stage(descriptor: int) -> None:
        original_fsync(descriptor)
        if stat.S_ISREG(os.fstat(descriptor).st_mode):
            project.lockfile.write_bytes(newer)

    monkeypatch.setattr(os, "fsync", change_lockfile_during_stage)

    with pytest.raises(InstallationPersistenceError, match="lockfile changed"):
        _reconcile(project)

    assert project.lockfile.read_bytes() == newer
    assert list(project.lockfile.parent.iterdir()) == [project.lockfile]


def test_reconciliation_reports_prior_state_on_rename_failure(
    project: _Project,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_rename(*_args: object) -> None:
        msg = "injected replacement error"
        raise OSError(msg)

    monkeypatch.setattr(sync_writer, "rename_entry", fail_rename)

    with pytest.raises(InstallationPersistenceError, match="not replaced"):
        _reconcile(project)

    assert project.lockfile.read_bytes() == project.original_lock
    assert list(project.lockfile.parent.iterdir()) == [project.lockfile]


@pytest.mark.parametrize("error_number", [errno.EIO, errno.EINVAL])
def test_reconciliation_reports_visible_state_after_durability_failure(
    project: _Project,
    monkeypatch: pytest.MonkeyPatch,
    error_number: int,
) -> None:
    original_fsync = os.fsync

    def fail_directory_fsync(descriptor: int) -> None:
        if stat.S_ISDIR(os.fstat(descriptor).st_mode):
            msg = "injected directory error"
            raise OSError(error_number, msg)
        original_fsync(descriptor)

    monkeypatch.setattr(os, "fsync", fail_directory_fsync)

    with pytest.raises(InstallationPersistenceError, match=r"may already be visible.*durability"):
        _reconcile(project)

    assert project.lockfile.read_bytes() != project.original_lock
    assert list(project.lockfile.parent.iterdir()) == [project.lockfile]
