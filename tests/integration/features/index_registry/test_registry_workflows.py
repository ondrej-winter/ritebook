import json
from pathlib import Path

import pytest

from ritebook.cli import main
from ritebook.features.index_registry.adapters.outbound.filesystem_registry import FilesystemIndexRegistry
from ritebook.features.index_registry.adapters.outbound.json_index import JsonIndexReader
from ritebook.features.index_registry.application.dtos import CachedSkillSummary, ListSkillsCommand
from ritebook.features.index_registry.application.errors import IndexRegistryBusyError
from ritebook.features.index_registry.application.use_cases import ListSkills
from ritebook.features.skill_installation.adapters.outbound.filesystem_installer import FilesystemSkillInstallerAdapter
from ritebook.features.skill_installation.adapters.outbound.source_repository import SourceRepositoryAdapter
from ritebook.features.skill_installation.application.dtos import (
    InstallableSkill,
    PlannedInstallTarget,
    RegisteredSkillIndex,
    ResolvedSkillSource,
)
from tests.integration.conftest import GitRepositoryFactory
from tests.integration.sync_support import create_sync_project


def test_relative_local_source_and_cache_root_survive_a_cwd_change(
    tmp_path: Path, git_repository: GitRepositoryFactory
) -> None:
    root = tmp_path.resolve()
    project = create_sync_project(root, git_repository, register=False)
    source = root / "selected repository"
    source.symlink_to(project.upstream.path, target_is_directory=True)
    flags = ("--registry-path", str(project.registry))
    added = project.cli(
        "indexes", "add", "--source", "./selected repository", "--cache-root", "local cache", *flags, cwd=root
    )
    assert added.returncode == 0, added.stderr
    entry = json.loads(project.registry.read_bytes())["indexes"][0]
    assert Path(entry["source"]) == source
    assert Path(entry["cached_index_path"]).is_relative_to(root / "local cache")
    listed = project.cli("skills", "list", *flags)
    assert listed.returncode == 0, listed.stderr
    assert "code-review" in listed.stdout
    updated = project.cli("indexes", "update", entry["name"], *flags)
    assert updated.returncode == 0, updated.stderr
    listed_after_update = project.cli("skills", "list", *flags)
    assert listed_after_update.stdout == listed.stdout


@pytest.mark.parametrize("force_flags", [(), ("--force",)])
def test_managed_git_refresh_can_omit_the_registration_cache_override(
    tmp_path: Path, git_repository: GitRepositoryFactory, force_flags: tuple[str, ...]
) -> None:
    root = tmp_path.resolve()
    project = create_sync_project(root, git_repository, register=False)
    flags = ("--registry-path", str(project.registry))
    added = project.cli(
        "indexes",
        "add",
        "--source",
        project.upstream.path.as_uri(),
        "--cache-root",
        "original cache",
        *flags,
        cwd=root,
    )
    assert added.returncode == 0, added.stderr
    before = json.loads(project.registry.read_bytes())["indexes"][0]
    assert Path(before["source_cache_path"]).is_relative_to(root / "original cache")
    project.advance_source("New guide\n")
    update = project.cli("indexes", "update", before["name"], *force_flags, *flags)
    assert update.returncode == 0, update.stderr
    after = json.loads(project.registry.read_bytes())["indexes"][0]
    assert after["source_revision"] != before["source_revision"]
    assert Path(after["cached_index_path"]).is_file()
    assert Path(after["source_cache_path"]).is_dir()
    listed = project.cli("skills", "list", *flags)
    assert listed.returncode == 0, listed.stderr
    assert "code-review" in listed.stdout


def test_batch_continues_after_an_unreadable_cache_generation(
    tmp_path: Path, git_repository: GitRepositoryFactory
) -> None:
    project = create_sync_project(tmp_path.resolve(), git_repository, register=False)
    flags = ("--registry-path", str(project.registry))
    for alias in ("a-broken", "z-healthy"):
        added = project.cli("indexes", "add", "--source", str(project.upstream.path), "--alias", alias, *flags)
        assert added.returncode == 0, added.stderr
    before = json.loads(project.registry.read_bytes())["indexes"]
    damaged = Path(before[0]["cached_index_path"])
    damaged.unlink()
    damaged.mkdir()
    project.advance_source("New committed guide\n")
    updated = project.cli("indexes", "update", "--all", *flags)
    assert updated.returncode == 1
    assert "Failed to update 1 index(es): a-broken" in updated.stderr
    assert "Updated 1 index(es)" in updated.stdout
    after = json.loads(project.registry.read_bytes())["indexes"]
    assert before[0] == after[0]
    assert before[1]["source_revision"] != after[1]["source_revision"]


def test_listing_holds_its_read_lock_through_cache_verification(
    tmp_path: Path, git_repository: GitRepositoryFactory
) -> None:
    project = create_sync_project(tmp_path.resolve(), git_repository)
    path = str(project.registry)
    registry = FilesystemIndexRegistry(lock_timeout_seconds=0)

    class ContendedReader(JsonIndexReader):
        def read_skills(self, cached_index_path: str, index_digest: str) -> tuple[CachedSkillSummary, ...]:
            with pytest.raises(IndexRegistryBusyError), registry.write_transaction(path):
                pytest.fail("a writer could remove the generation before the cache read")
            return super().read_skills(cached_index_path, index_digest)

    result = ListSkills(registry=registry, cached_index_reader=ContendedReader()).execute(
        ListSkillsCommand(registry_path=path)
    )
    assert result.indexes[0].skills[0].name == "code-review"
    with registry.write_transaction(path) as transaction:
        assert transaction.get("company-skills") is not None


def test_direct_install_uses_private_export_after_releasing_registry_snapshot(
    tmp_path: Path, git_repository: GitRepositoryFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path.resolve()
    project = create_sync_project(root, git_repository)
    project.advance_source("New guide after registration\n")
    registry_path = str(project.registry)
    registry = FilesystemIndexRegistry(lock_timeout_seconds=0)
    bound = registry.get("company-skills", registry_path)
    assert bound is not None

    export = SourceRepositoryAdapter.materialize_skill
    plan = FilesystemSkillInstallerAdapter.plan_target

    def contended_export(
        adapter: SourceRepositoryAdapter,
        index: RegisteredSkillIndex,
        source: ResolvedSkillSource,
        skill: InstallableSkill,
    ) -> None:
        with pytest.raises(IndexRegistryBusyError), registry.write_transaction(registry_path):
            pytest.fail("a writer could remove the source clone before the export")
        export(adapter, index, source, skill)

    def plan_after_refresh(adapter: FilesystemSkillInstallerAdapter, target: str) -> PlannedInstallTarget:
        refreshed = project.cli("indexes", "update", "company-skills", "--force", "--registry-path", registry_path)
        assert refreshed.returncode == 0, refreshed.stderr
        return plan(adapter, target)

    monkeypatch.setattr(SourceRepositoryAdapter, "materialize_skill", contended_export)
    monkeypatch.setattr(FilesystemSkillInstallerAdapter, "plan_target", plan_after_refresh)
    target = root / "installed"
    assert (
        main(
            [
                "skills",
                "install",
                "company-skills/code-review",
                "--target",
                str(target),
                "--registry-path",
                registry_path,
                "--installation-registry-path",
                str(root / "ownership.json"),
            ]
        )
        == 0
    )
    assert (target / "guide.md").read_text() == "original verified guide\n"
    updated = registry.get("company-skills", registry_path)
    assert updated is not None
    assert updated.source_revision != bound.source_revision
