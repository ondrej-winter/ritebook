"""Verify sync catalog selection and activation at real Git boundaries."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from tests.integration.conftest import GitRepository, run_git, valid_skill_content
from tests.integration.sync_support import REFERENCE, create_sync_project

if TYPE_CHECKING:
    from tests.integration.conftest import GitRepositoryFactory


@pytest.mark.parametrize(
    ("first", "second"),
    [("café", "cafe\u0301"), ("\u03b1\u0345\u0301", "\u03b1\u0301\u0345")],
)
def test_sync_rejects_equivalent_unicode_targets_before_refresh(
    tmp_path: Path, git_repository: GitRepositoryFactory, first: str, second: str
) -> None:
    project = create_sync_project(tmp_path.resolve(), git_repository)
    before = project.registry.read_bytes()
    project.advance_source("New revision\n")
    project.requirements.write_text(
        f'[[skills]]\nname="company-skills/code-review"\ntarget_path="{first}"\n'
        f'[[skills]]\nname="company-skills/testing"\ntarget_path="{second}"\n'
    )
    result = project.sync(force=True)
    assert result.returncode == 1
    assert "duplicate" in result.stderr.lower()
    assert project.registry.read_bytes() == before
    assert not project.lockfile.exists()
    assert not (project.consumer / first).exists()


@pytest.mark.parametrize("use_nickname", [False, True])
def test_sync_rejects_a_lockfile_inside_the_selected_tree(
    tmp_path: Path, git_repository: GitRepositoryFactory, *, use_nickname: bool
) -> None:
    project = create_sync_project(tmp_path.resolve(), git_repository)
    if not use_nickname:
        project.requirements.write_text(f'[[skills]]\nname="{REFERENCE}"\ntarget_path="skills/code-review"\n')
    before = project.registry.read_bytes()
    project.advance_source("Later revision\n")
    result = project.cli(
        "skills", "sync", "--registry-path", str(project.registry), "--lockfile", str(project.target / "state.lock")
    )
    assert result.returncode == 1
    assert "overlap" in result.stderr.lower()
    assert project.registry.read_bytes() == before
    assert not project.target.exists()


def test_sync_declared_catalog_installs_and_reuses_binding_without_global_registration(
    tmp_path: Path,
    git_repository: GitRepositoryFactory,
) -> None:
    project = create_sync_project(tmp_path, git_repository, register=False)
    with project.requirements.open("a") as manifest:
        manifest.write(f'\n[indexes.company-skills]\nsource = "{project.upstream.url}"\n')

    result = project.sync()
    assert result.returncode == 0, result.stderr
    assert not project.registry.exists()
    assert not (project.consumer / ".ritebook").exists()
    before = project.lockfile.read_bytes()
    assert json.loads(before)["skills"][0]["source"] == project.upstream.url
    assert str(tmp_path).encode() not in before

    project.advance_source("New source content\n")
    result = project.cli(*project.sync_arguments(), "--skip-index-refresh")
    assert result.returncode == 0, result.stderr
    assert project.lockfile.read_bytes() == before
    assert (project.target / "guide.md").read_text() == "original verified guide\n"

    refreshed = project.sync()
    assert refreshed.returncode == 0, refreshed.stderr
    assert (project.target / "guide.md").read_text() == "New source content\n"
    assert (
        json.loads(project.lockfile.read_bytes())["skills"][0]["source_revision"]
        != (json.loads(before)["skills"][0]["source_revision"])
    )
    assert not project.registry.exists()


@pytest.mark.parametrize(
    ("declarations", "message"),
    [
        (
            (
                f'[[skills]]\nname = "{REFERENCE}"\ntarget_path = "skills/one"\n'
                f'[[skills]]\nname = "{REFERENCE}"\ntarget_path = "skills/two"\n'
            ),
            "duplicate",
        ),
        (
            f"[[skills]]\nname = '{REFERENCE}'\ntarget_path = 'non\\portable'\n",
            "portable",
        ),
    ],
)
def test_sync_rejects_declaration_errors_before_advancing_binding(
    tmp_path: Path,
    git_repository: GitRepositoryFactory,
    declarations: str,
    message: str,
) -> None:
    project = create_sync_project(tmp_path, git_repository)
    before = project.registry.read_bytes()
    project.advance_source("New source content\n")
    project.requirements.write_text(declarations)

    result = project.sync(force=True)

    assert result.returncode != 0
    assert message in result.stderr.lower()
    assert project.registry.read_bytes() == before
    assert not project.lockfile.exists()
    assert sorted(path.name for path in project.consumer.iterdir()) == ["ritebook.toml"]


def test_sync_conflict_after_collection_expansion_activates_neither_project_nor_global_candidate(
    tmp_path: Path,
    git_repository: GitRepositoryFactory,
) -> None:
    project = create_sync_project(tmp_path, git_repository)
    before = project.registry.read_bytes()
    existing_index_path = Path(json.loads(before)["indexes"][0]["cached_index_path"])
    existing_index = existing_index_path.read_bytes()
    child = project.upstream.path / "skills" / "collection" / "extra"
    child.mkdir(parents=True)
    (child / "SKILL.md").write_text(valid_skill_content("extra", "Helps with an extra example."))
    published = project.cli(
        "indexes", "publish", "--skills-root", "skills", "--name", "company-skills", cwd=project.upstream.path
    )
    assert published.returncode == 0, published.stderr
    revision = project.upstream.commit_all("Publish a new collection child")
    conflict = f"""
[indexes.declared]
source = "{project.upstream.url}"
[targets]
shared = "installed"
[[skills]]
name = "company-skills/collection"
target = "shared"
[[skills]]
name = "declared/code-review"
target_path = "installed/extra/nested"
"""
    project.requirements.write_text(conflict)

    failed = project.sync(force=True)

    assert failed.returncode == 1
    assert "installed/extra/nested" in failed.stderr
    assert project.registry.read_bytes() == before
    assert existing_index_path.read_bytes() == existing_index
    assert not list((Path(project.environment["HOME"]) / ".cache/ritebook/projects").glob("*/indexes.json"))
    assert not (project.consumer / "installed").exists()
    assert not project.lockfile.exists()

    project.requirements.write_text(conflict.replace("installed/extra/nested", "installed/review"))
    succeeded = project.sync()
    assert succeeded.returncode == 0, succeeded.stderr
    assert (project.consumer / "installed/extra/SKILL.md").is_file()
    assert (project.consumer / "installed/review/SKILL.md").is_file()
    [binding] = json.loads(project.registry.read_bytes())["indexes"]
    assert binding["name"] == "company-skills"
    assert binding["source_revision"] == revision
    bindings = json.loads(project.lockfile.read_bytes())["skills"]
    assert {item["source_revision"] for item in bindings} == {revision}


def test_project_catalog_follows_current_default_and_keeps_explicit_branch_selection_isolated(
    tmp_path: Path,
    git_repository: GitRepositoryFactory,
) -> None:
    project = create_sync_project(tmp_path, git_repository)
    global_registry = project.registry.read_bytes()
    [global_binding] = json.loads(global_registry)["indexes"]
    original_branch = global_binding["source_branch"]
    declarations = f'\n[indexes.company-skills]\nsource = "{project.upstream.url}"\n'
    manifest = project.requirements.read_text()
    project.requirements.write_text(manifest + declarations)
    first = project.sync()
    assert first.returncode == 0, first.stderr

    run_git(project.upstream.path, "switch", "-c", "next-default")
    project.advance_source("New default branch content\n")
    second = project.sync()
    assert second.returncode == 0, second.stderr
    assert (project.target / "guide.md").read_text() == "New default branch content\n"
    assert json.loads(project.lockfile.read_bytes())["skills"][0]["source_branch"] == "refs/heads/next-default"
    assert project.registry.read_bytes() == global_registry

    project.requirements.write_text(manifest + declarations + f'branch = "{original_branch}"\n')
    stale = project.cli(*project.sync_arguments(), "--skip-index-refresh")
    assert stale.returncode == 1
    assert "run normal skills sync" in stale.stderr
    explicit = project.sync()
    assert explicit.returncode == 0, explicit.stderr
    assert (project.target / "guide.md").read_text() == "original verified guide\n"
    assert json.loads(project.lockfile.read_bytes())["skills"][0]["source_branch"] == original_branch
    assert project.registry.read_bytes() == global_registry

    before_unavailable = project.lockfile.read_bytes()
    run_git(project.upstream.path, "branch", "-D", original_branch.removeprefix("refs/heads/"))
    unavailable = project.sync(force=True)
    assert unavailable.returncode == 1
    assert "unable to read the selected project Git branch" in unavailable.stderr
    assert project.lockfile.read_bytes() == before_unavailable
    assert (project.target / "guide.md").read_text() == "original verified guide\n"
    assert project.registry.read_bytes() == global_registry


def test_project_bindings_do_not_follow_manifest_relocation_or_removal(
    tmp_path: Path,
    git_repository: GitRepositoryFactory,
) -> None:
    project = create_sync_project(tmp_path, git_repository, register=False)
    manifest = project.requirements.read_text()
    project.requirements.write_text(
        manifest
        + f'\n[indexes.company-skills]\nsource = "{project.upstream.url}"\n'
        + '\n[indexes.unused]\nsource = "https://fixtures.invalid/unused-catalog"\n',
    )
    populated = project.sync()
    assert populated.returncode == 0, populated.stderr
    original = project.consumer
    project.consumer = tmp_path / "second-checkout"
    project.consumer.mkdir()
    shutil.copyfile(original / "ritebook.toml", project.requirements)

    skipped = project.cli(*project.sync_arguments(), "--skip-index-refresh")
    assert skipped.returncode == 1
    assert "company-skills" in skipped.stderr
    assert "run normal skills sync" in skipped.stderr
    assert not project.target.exists()
    assert not project.lockfile.exists()

    first = project.sync()
    assert first.returncode == 0, first.stderr
    before = project.lockfile.read_bytes()
    project.requirements.write_text(manifest)
    removed = project.sync()
    assert removed.returncode == 1
    assert "is not registered" in removed.stderr
    assert project.lockfile.read_bytes() == before
    assert not project.registry.exists()


@pytest.mark.parametrize("skip_refresh", [False, True])
def test_declared_catalog_refuses_conflicting_global_locator_before_fetch(
    tmp_path: Path,
    git_repository: GitRepositoryFactory,
    *,
    skip_refresh: bool,
) -> None:
    project = create_sync_project(tmp_path, git_repository)
    original = project.registry.read_bytes()
    with project.requirements.open("a") as manifest:
        manifest.write('\n[indexes.company-skills]\nsource = "https://fixtures.invalid/other-catalog"\n')
    arguments = project.sync_arguments(force=True)
    if skip_refresh:
        arguments.append("--skip-index-refresh")

    failed = project.cli(*arguments)

    assert failed.returncode == 1
    assert "company-skills has a different global source" in failed.stderr
    assert project.registry.read_bytes() == original
    assert not project.target.exists()
    assert not project.lockfile.exists()


def test_skip_global_refresh_can_retrieve_exact_bound_commit_without_advancing(
    tmp_path: Path,
    git_repository: GitRepositoryFactory,
) -> None:
    project = create_sync_project(tmp_path, git_repository)
    original = project.registry.read_bytes()
    [binding] = json.loads(original)["indexes"]
    clone = Path(binding["source_cache_path"])
    project.advance_source("Later commit content must not be used\n")
    shutil.rmtree(clone)
    run_git(clone.parent, "clone", "--depth=1", "--no-tags", project.upstream.path.as_uri(), str(clone))
    refs_before = run_git(clone, "show-ref").stdout

    skipped = project.cli(*project.sync_arguments(), "--skip-index-refresh")

    assert skipped.returncode == 0, skipped.stderr
    assert (project.target / "guide.md").read_text() == "original verified guide\n"
    assert run_git(clone, "show-ref").stdout == refs_before
    assert project.registry.read_bytes() == original
    assert json.loads(project.lockfile.read_bytes())["skills"][0]["source_revision"] == binding["source_revision"]


def test_normal_sync_repairs_only_after_skip_refuses_a_damaged_project_generation(
    tmp_path: Path,
    git_repository: GitRepositoryFactory,
) -> None:
    project = create_sync_project(tmp_path, git_repository, register=False)
    with project.requirements.open("a") as manifest:
        manifest.write(f'\n[indexes.company-skills]\nsource = "{project.upstream.url}"\n')
    first = project.sync()
    assert first.returncode == 0, first.stderr
    before = project.lockfile.read_bytes()
    [binding] = (Path(project.environment["HOME"]) / ".cache/ritebook/projects").glob("*/indexes.json")
    registry_bytes = binding.read_bytes()
    cache = Path(json.loads(registry_bytes)["indexes"][0]["cached_index_path"])
    expected = cache.read_bytes()
    cache.write_text("invalid generation")

    skipped = project.cli(*project.sync_arguments(force=True), "--skip-index-refresh")
    assert skipped.returncode == 1
    assert "run normal skills sync" in skipped.stderr
    assert binding.read_bytes() == registry_bytes
    assert project.lockfile.read_bytes() == before

    repaired = project.sync()
    assert repaired.returncode == 0, repaired.stderr
    assert cache.read_bytes() == expected
    assert project.lockfile.read_bytes() == before


@pytest.mark.parametrize("file_url", [False, True])
def test_sync_refuses_machine_local_global_source_without_target_effects(
    tmp_path: Path,
    git_repository: GitRepositoryFactory,
    *,
    file_url: bool,
) -> None:
    project = create_sync_project(tmp_path, git_repository, register=False)
    source = project.upstream.path.as_uri() if file_url else str(project.upstream.path)
    registered = project.cli("indexes", "add", "--source", source, "--registry-path", str(project.registry))
    assert registered.returncode == 0, registered.stderr
    registered_bytes = project.registry.read_bytes()

    failed = project.sync(force=True)

    assert failed.returncode == 1
    assert "requires a portable Git URL source for company-skills" in failed.stderr
    assert project.registry.read_bytes() == registered_bytes
    assert not project.target.exists()
    assert not project.lockfile.exists()


@pytest.mark.parametrize("authority", ["", "localhost"])
def test_project_sync_rejects_file_url_declarations_before_git(
    tmp_path: Path, git_repository: GitRepositoryFactory, authority: str
) -> None:
    project = create_sync_project(tmp_path, git_repository, register=False)
    with project.requirements.open("a") as manifest:
        manifest.write(f'\n[indexes.company-skills]\nsource = "file://{authority}{project.upstream.path}"\n')
    trace = tmp_path / "git-trace"
    project.environment["GIT_TRACE"] = str(trace)

    result = project.sync(force=True)

    assert result.returncode == 1
    assert "Git URL" in result.stderr
    assert not trace.exists()
    assert not project.target.exists()
    assert not project.lockfile.exists()


def test_existing_file_url_lock_requires_repair_before_sync_or_contribution(
    tmp_path: Path, git_repository: GitRepositoryFactory
) -> None:
    project = create_sync_project(tmp_path, git_repository)
    initial = project.sync()
    assert initial.returncode == 0, initial.stderr
    lock = json.loads(project.lockfile.read_bytes())
    lock["skills"][0]["source"] = project.upstream.path.as_uri()
    old_lock = json.dumps(lock).encode()
    project.lockfile.write_bytes(old_lock)
    guide = project.target / "guide.md"
    guide.write_text("Preserve my edit.")
    review_root = tmp_path / "reviews"
    registry = project.registry.read_bytes()

    sync = project.sync(force=True)
    contribute = project.cli(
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

    assert sync.returncode == contribute.returncode == 1
    assert "Git URL" in sync.stderr
    assert "Git URL" in contribute.stderr
    assert project.lockfile.read_bytes() == old_lock
    assert project.registry.read_bytes() == registry
    assert guide.read_text() == "Preserve my edit."
    assert not review_root.exists()


@pytest.mark.parametrize("redirect", ["source_cache_path", "cached_index_path"])
def test_project_sync_does_not_follow_a_binding_outside_managed_scope(
    tmp_path: Path,
    git_repository: GitRepositoryFactory,
    redirect: str,
) -> None:
    project = create_sync_project(tmp_path, git_repository, register=False)
    with project.requirements.open("a") as manifest:
        manifest.write(f'\n[indexes.company-skills]\nsource = "{project.upstream.url}"\n')
    first = project.sync()
    assert first.returncode == 0, first.stderr
    lock_before = project.lockfile.read_bytes()
    [binding] = (Path(project.environment["HOME"]) / ".cache/ritebook/projects").glob("*/indexes.json")
    data = json.loads(binding.read_bytes())
    [entry] = data["indexes"]
    managed_path = entry[redirect]
    redirected = project.upstream.path
    if redirect == "cached_index_path":
        redirected = redirected / "ritebook-index.json"
    entry[redirect] = str(redirected)
    tampered = json.dumps(data).encode()
    binding.write_bytes(tampered)
    project.advance_source("New source content\n")
    refs_before = run_git(project.upstream.path, "show-ref").stdout
    trace = tmp_path / "sync-git-trace"
    project.environment["GIT_TRACE"] = str(trace)

    skipped = project.cli(*project.sync_arguments(), "--skip-index-refresh")

    assert skipped.returncode == 1
    assert "run normal skills sync" in skipped.stderr
    assert not trace.exists()
    assert binding.read_bytes() == tampered
    assert project.lockfile.read_bytes() == lock_before

    normal = project.sync()
    assert normal.returncode == 0, normal.stderr
    assert (project.target / "guide.md").read_text() == "New source content\n"
    assert run_git(project.upstream.path, "show-ref").stdout == refs_before
    assert json.loads(binding.read_bytes())["indexes"][0][redirect] == managed_path


def test_project_sync_initial_clone_uses_remote_sha256_object_format(tmp_path: Path) -> None:
    def sha256_repository(path: Path) -> GitRepository:
        path.mkdir()
        run_git(path, "init", "--object-format=sha256")
        run_git(path, "config", "user.name", "Ritebook Integration")
        run_git(path, "config", "user.email", "ritebook-integration@example.invalid")
        return GitRepository(path)

    project = create_sync_project(tmp_path, sha256_repository, register=False)
    with project.requirements.open("a") as manifest:
        manifest.write(f'\n[indexes.company-skills]\nsource = "{project.upstream.url}"\n')

    normal = project.sync()
    assert normal.returncode == 0, normal.stderr
    revision = run_git(project.upstream.path, "rev-parse", "HEAD").stdout.strip()
    assert len(revision) == 64
    assert json.loads(project.lockfile.read_bytes())["skills"][0]["source_revision"] == revision
    skipped = project.cli(*project.sync_arguments(), "--skip-index-refresh")
    assert skipped.returncode == 0, skipped.stderr


def test_project_sync_does_not_follow_symlink_at_managed_clone_path(
    tmp_path: Path,
    git_repository: GitRepositoryFactory,
) -> None:
    project = create_sync_project(tmp_path, git_repository, register=False)
    with project.requirements.open("a") as manifest:
        manifest.write(f'\n[indexes.company-skills]\nsource = "{project.upstream.url}"\n')
    first = project.sync()
    assert first.returncode == 0, first.stderr
    lock_before = project.lockfile.read_bytes()
    [binding] = (Path(project.environment["HOME"]) / ".cache/ritebook/projects").glob("*/indexes.json")
    saved = binding.read_bytes()
    clone = Path(json.loads(saved)["indexes"][0]["source_cache_path"])
    clone.rename(clone.with_name(f"{clone.name}.retained"))
    clone.symlink_to(project.upstream.path, target_is_directory=True)
    trace = tmp_path / "sync-git-trace"
    project.environment["GIT_TRACE"] = str(trace)

    skipped = project.cli(*project.sync_arguments(), "--skip-index-refresh")
    normal = project.sync()

    assert skipped.returncode == normal.returncode == 1
    assert "managed project Git clone path is unsafe" in skipped.stderr
    assert "managed project Git clone path is unsafe" in normal.stderr
    assert not trace.exists()
    assert binding.read_bytes() == saved
    assert project.lockfile.read_bytes() == lock_before
