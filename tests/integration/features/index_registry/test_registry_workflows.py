import json
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from ritebook.cli import main
from ritebook.features.index_registry.adapters.outbound.filesystem_registry import FilesystemIndexRegistry
from ritebook.features.index_registry.adapters.outbound.filesystem_registry import adapter as registry_files
from ritebook.features.index_registry.adapters.outbound.json_index import JsonIndexReader
from ritebook.features.index_registry.adapters.outbound.sync_catalog import FilesystemSyncCatalogStorage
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
from tests.integration.conftest import GitRepositoryFactory, run_git
from tests.integration.sync_support import create_sync_project


def test_sync_reports_catalog_staging_cleanup_failure_after_activation(
    tmp_path: Path,
    git_repository: GitRepositoryFactory,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project = create_sync_project(tmp_path.resolve(), git_repository)
    for key in ("HOME", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM"):
        monkeypatch.setenv(key, project.environment[key])
    before = project.registry.read_bytes()
    project.advance_source("A newer bound revision\n")
    clean = TemporaryDirectory.cleanup
    failed_paths: list[Path] = []

    def fail_catalog_cleanup(directory: TemporaryDirectory[str]) -> None:
        path = Path(directory.name)
        if path.name.startswith("ritebook-catalog-"):
            failed_paths.append(path)
            msg = "raw test filesystem diagnostics"
            raise OSError(msg)
        clean(directory)

    monkeypatch.setattr(TemporaryDirectory, "cleanup", fail_catalog_cleanup)

    assert main(project.sync_arguments()) == 1
    error = capsys.readouterr().err
    assert len(failed_paths) == 1
    assert "unable to clean up verified catalog staging" in error
    assert str(failed_paths[0]) in error
    assert "binding may already have advanced" in error
    assert "raw test filesystem diagnostics" not in error
    assert project.registry.read_bytes() != before
    assert not project.target.exists()
    assert not project.lockfile.exists()


def test_catalog_cleanup_failure_does_not_replace_primary_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    primary = IndexRegistryBusyError("original registry error")

    def fail_cleanup(_directory: TemporaryDirectory[str]) -> None:
        msg = "raw test filesystem diagnostics"
        raise OSError(msg)

    monkeypatch.setattr(TemporaryDirectory, "cleanup", fail_cleanup)

    with (
        pytest.raises(IndexRegistryBusyError) as failure,
        FilesystemSyncCatalogStorage().stage_index(b"verified bytes") as staged,
    ):
        raise primary

    assert failure.value is primary
    assert len(primary.__notes__) == 1
    assert str(Path(staged).parent) in primary.__notes__[0]
    assert "raw test filesystem diagnostics" not in primary.__notes__[0]


def test_add_rejects_url_user_info_before_creating_registry_files(tmp_path: Path) -> None:
    registry = tmp_path / "config" / "indexes.json"
    result = main(
        [
            "indexes",
            "add",
            "--source",
            "https://user@example.invalid/index",
            "--registry-path",
            str(registry),
            "--cache-root",
            str(tmp_path / "cache"),
        ]
    )
    assert result != 0
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    ("option", "diagnostic"),
    [
        ("--source", "unable to resolve the local Git source path"),
        ("--registry-path", "unable to resolve the selected index registry path"),
        ("--cache-root", "unable to resolve the managed index cache namespace"),
    ],
)
def test_add_reports_unresolvable_home_expansion_without_exposing_input(
    tmp_path: Path, git_repository: GitRepositoryFactory, option: str, diagnostic: str
) -> None:
    project = create_sync_project(tmp_path.resolve(), git_repository, register=False)
    unresolvable = "~ritebook-test-user-who-does-not-exist/catalog"
    paths = {
        "--source": str(project.upstream.path),
        "--registry-path": str(project.registry),
        "--cache-root": str(tmp_path / "cache"),
    }
    paths[option] = unresolvable
    arguments = [value for pair in paths.items() for value in pair]

    rejected = project.cli("indexes", "add", *arguments)

    assert rejected.returncode != 0
    assert diagnostic in rejected.stderr
    assert "Traceback" not in rejected.stderr
    assert unresolvable not in rejected.stderr
    assert not project.registry.exists()


def test_force_add_rejects_malformed_catalog_with_republish_guidance(
    tmp_path: Path, git_repository: GitRepositoryFactory
) -> None:
    project = create_sync_project(tmp_path.resolve(), git_repository, register=False)
    cache = tmp_path / "cache"
    flags = ("--registry-path", str(project.registry), "--cache-root", str(cache))
    arguments = ("indexes", "add", "--source", str(project.upstream.path), *flags)
    added = project.cli(*arguments)
    assert added.returncode == 0, added.stderr
    original_registry = project.registry.read_bytes()
    entry = json.loads(original_registry)["indexes"][0]
    generation = Path(entry["cached_index_path"])
    original_cache = generation.read_bytes()

    catalog = project.upstream.path / "ritebook-index.json"
    invalid = json.loads(catalog.read_bytes())
    del invalid["skills"][0]["skill_file"]
    catalog.write_text(json.dumps(invalid), encoding="utf-8")
    project.upstream.commit_all("Remove a required catalog member")

    rejected = project.cli(*arguments, "--force")

    assert rejected.returncode != 0
    assert "missing required members" in rejected.stderr
    assert "Republish" in rejected.stderr
    assert "indexes publish" in rejected.stderr
    assert project.registry.read_bytes() == original_registry
    assert generation.read_bytes() == original_cache
    assert list(cache.rglob("ritebook-index.json")) == [generation]


def test_refresh_uses_remembered_locator_after_managed_origin_is_removed(
    tmp_path: Path, git_repository: GitRepositoryFactory
) -> None:
    project = create_sync_project(tmp_path.resolve(), git_repository, register=False)
    flags = ["--registry-path", str(project.registry), "--cache-root", str(tmp_path / "cache")]
    assert main(["indexes", "add", "--source", project.upstream.path.as_uri(), *flags]) == 0
    before = json.loads(project.registry.read_bytes())["indexes"][0]
    run_git(Path(before["source_cache_path"]), "remote", "remove", "origin")
    project.advance_source("New guide\n")
    assert main(["indexes", "update", before["name"], *flags]) == 0
    after = json.loads(project.registry.read_bytes())["indexes"][0]
    assert after["source_revision"] != before["source_revision"]
    assert after["source"] == before["source"]
    assert main(["indexes", "add", "--source", after["source"], "--alias", "second-alias", *flags]) == 0
    aliases = json.loads(project.registry.read_bytes())["indexes"]
    assert aliases[1]["source_revision"] == after["source_revision"]


@pytest.mark.parametrize("bulk", [False, True])
def test_post_replace_sync_failure_retains_both_bindings_for_retry(
    tmp_path: Path,
    git_repository: GitRepositoryFactory,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    *,
    bulk: bool,
) -> None:
    project = create_sync_project(tmp_path.resolve(), git_repository, register=False)
    flags = ["--registry-path", str(project.registry), "--cache-root", str(tmp_path / "cache")]
    assert main(["indexes", "add", "--source", project.upstream.path.as_uri(), *flags]) == 0
    before = json.loads(project.registry.read_bytes())["indexes"][0]
    index = project.upstream.path / "ritebook-index.json"
    index.write_bytes(index.read_bytes() + b"\n")
    next_revision = project.upstream.commit_all("Change exact catalog bytes")
    real_sync = registry_files.sync_directory

    def fail_after_replacement(path: Path) -> None:
        entry = json.loads(project.registry.read_bytes())["indexes"][0]
        if entry["source_revision"] == next_revision:
            msg = "injected registry directory sync failure"
            raise OSError(msg)
        real_sync(path)

    with monkeypatch.context() as patch:
        patch.setattr(registry_files, "sync_directory", fail_after_replacement)
        assert main(["indexes", "update", "--all" if bulk else before["name"], "--force", *flags]) != 0
    assert "directory synchronization failed" in capsys.readouterr().err
    after = json.loads(project.registry.read_bytes())["indexes"][0]
    assert after["source_revision"] == next_revision
    assert before["cached_index_path"] != after["cached_index_path"]
    for entry in (before, after):
        assert Path(entry["cached_index_path"]).is_file()
        assert Path(entry["source_cache_path"]).is_dir()
    assert main(["indexes", "update", before["name"], *flags]) == 0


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
def test_missing_local_source_is_not_reclassified_as_a_remote(
    tmp_path: Path, git_repository: GitRepositoryFactory, force_flags: tuple[str, ...]
) -> None:
    root = tmp_path.resolve()
    project = create_sync_project(root, git_repository, register=False)
    flags = ("--registry-path", str(project.registry), "--cache-root", str(root / "index cache"))
    added = project.cli("indexes", "add", "--source", str(project.upstream.path), *flags)
    assert added.returncode == 0, added.stderr
    original_registry = project.registry.read_bytes()
    entry = json.loads(original_registry)["indexes"][0]
    project.upstream.path.rename(root / "moved-source")

    updated = project.cli("indexes", "update", entry["name"], *force_flags, *flags)

    assert updated.returncode != 0
    assert "restore" in updated.stderr
    assert "local Git" in updated.stderr
    assert project.registry.read_bytes() == original_registry
    assert not list((root / "index cache").rglob("git"))


def test_project_catalog_scope_uses_canonical_manifest_spelling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path.resolve()
    home = root / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    manifest = root / "Ritebook.toml"
    alias = root / "ritebook.toml"
    manifest.touch()
    if not alias.exists():
        pytest.skip("requires a case-insensitive filesystem")
    storage = FilesystemSyncCatalogStorage()

    canonical = storage.registry_paths(str(manifest), None, uses_project_registry=True)
    equivalent = storage.registry_paths(str(alias), None, uses_project_registry=True)

    assert canonical.project_registry == equivalent.project_registry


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


def test_batch_continues_after_unreadable_source(
    tmp_path: Path,
    git_repository: GitRepositoryFactory,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = tmp_path.resolve()
    project = create_sync_project(root, git_repository, register=False)
    flags = ["--registry-path", str(project.registry), "--cache-root", str(root / "cache")]
    inaccessible = root / "inaccessible"
    inaccessible.symlink_to(project.upstream.path, target_is_directory=True)
    for alias, source in [("a-broken", inaccessible), ("z-healthy", project.upstream.path)]:
        assert main(["indexes", "add", "--source", str(source), "--alias", alias, *flags]) == 0
    before = json.loads(project.registry.read_bytes())["indexes"]
    project.advance_source("New committed guide\n")
    exists = Path.exists

    def check_path(path: Path, *, follow_symlinks: bool = True) -> bool:
        if path == inaccessible:
            msg = "injected source permission error"
            raise PermissionError(msg)
        return exists(path, follow_symlinks=follow_symlinks)

    capsys.readouterr()
    monkeypatch.setattr(Path, "exists", check_path)
    assert main(["indexes", "update", "--all", *flags]) == 1
    output = capsys.readouterr()
    assert "Failed to update 1 index(es): a-broken" in output.err
    assert "Updated 1 index(es)" in output.out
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
