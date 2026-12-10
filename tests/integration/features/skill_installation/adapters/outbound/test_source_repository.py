from __future__ import annotations

import hashlib
import stat
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

import pytest

from ritebook.features.skill_installation.adapters.outbound.source_repository import (
    SourceRepositoryAdapter,
)
from ritebook.features.skill_installation.application.dtos import InstallableSkill, RegisteredSkillIndex
from ritebook.features.skill_installation.application.errors import (
    InstallationPersistenceError,
    SkillSourceResolutionError,
)
from ritebook.shared_kernel.strict_json import MAX_STRICT_JSON_INPUT_BYTES

if TYPE_CHECKING:
    from collections.abc import Sequence

    from tests.integration.conftest import GitRepositoryFactory

REVISION = "a" * 40
BLOB_ID = "b" * 40
INDEX_CONTENT = b'{"schema_version":1,"skills":[]}'
INDEX_DIGEST = f"sha256:{hashlib.sha256(INDEX_CONTENT).hexdigest()}"


class GitObjectRunner:
    def __init__(self, *, committed_index: bytes = INDEX_CONTENT) -> None:
        self.committed_index = committed_index
        self.missing_revision = False
        self.commands: list[list[str]] = []

    def __call__(self, command: Sequence[str]) -> subprocess.CompletedProcess[bytes]:
        self.commands.append(list(command))
        if command[3:5] == ["cat-file", "-t"]:
            returncode = 1 if self.missing_revision else 0
            return subprocess.CompletedProcess(command, returncode, b"commit\n", b"")
        if command[3] == "ls-tree":
            entry = f"100644 blob {BLOB_ID} {len(self.committed_index)}\tritebook-index.json\0".encode()
            return subprocess.CompletedProcess(command, 0, entry, b"")
        return subprocess.CompletedProcess(command, 0, self.committed_index, b"")


def registered_skill_index(
    tmp_path: Path,
    *,
    source_type: str = "git_url",
    source: str = "git@example.com:company/skills.git",
    source_revision: str = REVISION,
    source_branch: str = "refs/heads/main",
    index_digest: str = INDEX_DIGEST,
) -> RegisteredSkillIndex:
    repository = tmp_path / "repository"
    repository.mkdir(exist_ok=True)
    cached_index = tmp_path / "ritebook-index.json"
    cached_index.write_bytes(INDEX_CONTENT)
    return RegisteredSkillIndex(
        name="company-skills",
        source=source,
        source_type=source_type,
        source_revision=source_revision,
        source_branch=source_branch,
        index_digest=index_digest,
        source_cache_path=str(repository) if source_type == "git_url" else None,
        cached_index_path=str(cached_index),
        index_schema_version=1,
    )


def test_source_repository_verifies_bound_commit_and_cleans_snapshot(
    tmp_path: Path,
) -> None:
    runner = GitObjectRunner()
    index = registered_skill_index(tmp_path)

    adapter = SourceRepositoryAdapter(runner)
    with adapter.open_source(index) as source:
        snapshot = Path(source.repository_path)
        assert source.source_revision == REVISION
        assert source.source_branch == "refs/heads/main"
        assert snapshot.exists()
        assert not list(snapshot.iterdir())

    assert not snapshot.exists()
    repository = Path(index.source_cache_path or "")
    assert runner.commands == [
        ["git", "-C", str(repository), "cat-file", "-t", REVISION],
        ["git", "-C", str(repository), "ls-tree", "-z", "-l", "--full-tree", REVISION, "--", "ritebook-index.json"],
        ["git", "-C", str(repository), "cat-file", "blob", BLOB_ID],
    ]


@pytest.mark.parametrize("already_failed", [False, True])
def test_source_repository_reports_snapshot_cleanup_failure_without_losing_primary_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, already_failed: bool
) -> None:
    def fail_cleanup(_scratch: TemporaryDirectory[str]) -> None:
        msg = "raw filesystem diagnostics"
        raise OSError(msg)

    monkeypatch.setattr(TemporaryDirectory, "cleanup", fail_cleanup)
    adapter = SourceRepositoryAdapter(GitObjectRunner())
    primary = SkillSourceResolutionError("primary source error")

    def finish() -> None:
        if already_failed:
            raise primary

    with (
        pytest.raises(InstallationPersistenceError, match="unable to clean up the private source snapshot") as exc,
        adapter.open_source(registered_skill_index(tmp_path)) as source,
    ):
        finish()

    assert source.repository_path in str(exc.value)
    assert ("primary source error" in str(exc.value)) == already_failed
    assert "raw filesystem diagnostics" not in str(exc.value)


def test_source_repository_rejects_cached_index_digest_mismatch_before_git(
    tmp_path: Path,
) -> None:
    runner = GitObjectRunner()
    index = registered_skill_index(tmp_path)
    Path(index.cached_index_path).write_bytes(b"tampered cache")

    with (
        pytest.raises(SkillSourceResolutionError, match="cached index digest mismatch"),
        SourceRepositoryAdapter(runner).open_source(index),
    ):
        pytest.fail("unreachable")

    assert runner.commands == []


def test_source_repository_rejects_oversized_cached_index_before_git(tmp_path: Path) -> None:
    runner = GitObjectRunner()
    content = b" " * (MAX_STRICT_JSON_INPUT_BYTES + 1)
    index = registered_skill_index(tmp_path, index_digest=f"sha256:{hashlib.sha256(content).hexdigest()}")
    Path(index.cached_index_path).write_bytes(content)

    with (
        pytest.raises(SkillSourceResolutionError, match=r"cached index exceeds the 16 MiB size limit"),
        SourceRepositoryAdapter(runner).open_source(index),
    ):
        pytest.fail("oversized cached index was accepted")

    assert runner.commands == []


def test_source_repository_rejects_bound_commit_index_digest_mismatch(
    tmp_path: Path,
) -> None:
    runner = GitObjectRunner(committed_index=b"different committed index")

    with (
        pytest.raises(SkillSourceResolutionError, match="bound commit index mismatch"),
        SourceRepositoryAdapter(runner).open_source(
            registered_skill_index(tmp_path),
        ),
    ):
        pytest.fail("unreachable")


def test_source_repository_rejects_nonregular_committed_index_even_with_matching_digest(
    tmp_path: Path,
    git_repository: GitRepositoryFactory,
) -> None:
    repository = git_repository(tmp_path / "source")
    link_target = "other-index.json"
    (repository.path / "ritebook-index.json").symlink_to(link_target)
    revision = repository.commit_all("Record an index link rather than a regular index")
    content = link_target.encode()
    index = registered_skill_index(
        tmp_path,
        source_type="local_git_repo",
        source=str(repository.path),
        source_revision=revision,
        index_digest=f"sha256:{hashlib.sha256(content).hexdigest()}",
    )
    Path(index.cached_index_path).write_bytes(content)

    with (
        pytest.raises(SkillSourceResolutionError, match=r"regular file.*indexes update company-skills"),
        SourceRepositoryAdapter().open_source(index),
    ):
        pytest.fail("nonregular committed index was accepted")


def test_source_repository_rejects_unavailable_bound_commit_with_guidance(
    tmp_path: Path,
) -> None:
    runner = GitObjectRunner()
    runner.missing_revision = True

    with (
        pytest.raises(SkillSourceResolutionError, match="run `ritebook indexes update company-skills`"),
        SourceRepositoryAdapter(runner).open_source(
            registered_skill_index(tmp_path),
        ),
    ):
        pytest.fail("unreachable")


@pytest.mark.parametrize("override", ["GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES"])
def test_source_repository_rejects_an_object_only_in_a_callers_repository(
    tmp_path: Path,
    git_repository: GitRepositoryFactory,
    monkeypatch: pytest.MonkeyPatch,
    override: str,
) -> None:
    registered = git_repository(tmp_path / "registered")
    other = git_repository(tmp_path / "other")
    (other.path / "ritebook-index.json").write_bytes(INDEX_CONTENT)
    revision = other.commit_all("Record an index in a different repository")
    index = registered_skill_index(
        tmp_path, source_type="local_git_repo", source=str(registered.path), source_revision=revision
    )
    monkeypatch.setenv(override, str(other.path / ".git" / "objects"))

    with (
        pytest.raises(SkillSourceResolutionError, match="bound source commit is unavailable"),
        SourceRepositoryAdapter().open_source(index),
    ):
        pytest.fail("an object outside the selected repository was accepted")


def test_source_repository_reads_local_commit_without_mutating_repository(
    tmp_path: Path,
) -> None:
    local_repo = tmp_path / "local"
    local_repo.mkdir()
    index = registered_skill_index(
        tmp_path,
        source_type="local_git_repo",
        source=str(local_repo),
    )
    runner = GitObjectRunner()

    adapter = SourceRepositoryAdapter(runner)
    with adapter.open_source(index) as source:
        assert source.source_revision == REVISION

    assert all("checkout" not in command and "fetch" not in command for command in runner.commands)
    assert all(command[2] == str(local_repo) for command in runner.commands)


def test_source_repository_materializes_raw_committed_bytes_and_executable_mode(
    tmp_path: Path,
    git_repository: GitRepositoryFactory,
) -> None:
    repository = git_repository(tmp_path / "source")
    (repository.path / "ritebook-index.json").write_bytes(INDEX_CONTENT)
    skill = repository.path / "skills" / "code-review"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: code-review\ndescription: Code review.\n---\n", encoding="utf-8")
    (skill / "notes.bin").write_bytes(b"\x00\xff\xfe\n")
    executable = skill / "helper.sh"
    executable.write_bytes(b"#!/bin/sh\n# $Format:%H$\n")
    executable.chmod(0o755)
    (repository.path / ".gitattributes").write_text(
        "skills/code-review/notes.bin export-ignore\nskills/code-review/helper.sh export-subst\n",
        encoding="utf-8",
    )
    (repository.path / "unrelated-link").symlink_to(tmp_path / "outside")
    revision = repository.commit_all("Record skill and export attributes")
    index = registered_skill_index(
        tmp_path,
        source_type="local_git_repo",
        source=str(repository.path),
        source_revision=revision,
    )
    executable.write_bytes(b"dirty worktree\n")

    adapter = SourceRepositoryAdapter()
    with adapter.open_source(index) as source:
        adapter.materialize_skill(index, source, _code_review_skill())
        adapter.materialize_skill(index, source, _code_review_skill())
        snapshot = Path(source.repository_path) / "skills" / "code-review"
        assert not (Path(source.repository_path) / "unrelated-link").is_symlink()
        assert (snapshot / "notes.bin").read_bytes() == b"\x00\xff\xfe\n"
        helper = snapshot / "helper.sh"
        assert helper.read_bytes() == b"#!/bin/sh\n# $Format:%H$\n"
        assert helper.stat().st_mode & stat.S_IXUSR


def test_source_repository_does_not_materialize_symlink_in_selected_tree(
    tmp_path: Path,
    git_repository: GitRepositoryFactory,
) -> None:
    repository = git_repository(tmp_path / "source")
    (repository.path / "ritebook-index.json").write_bytes(INDEX_CONTENT)
    skill = repository.path / "skills" / "code-review"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: code-review\ndescription: Code review.\n---\n", encoding="utf-8")
    (skill / "link").symlink_to("SKILL.md")
    index = registered_skill_index(
        tmp_path,
        source_type="local_git_repo",
        source=str(repository.path),
        source_revision=repository.commit_all("Record skill candidate"),
    )
    adapter = SourceRepositoryAdapter()

    with adapter.open_source(index) as source:
        snapshot = Path(source.repository_path)
        with pytest.raises(SkillSourceResolutionError, match="symlink"):
            adapter.materialize_skill(index, source, _code_review_skill())
        assert not (snapshot / "skills" / "code-review" / "link").is_symlink()
    assert not snapshot.exists()


def test_source_repository_rejects_missing_local_repository_with_guidance(
    tmp_path: Path,
) -> None:
    missing = tmp_path / "missing"
    index = registered_skill_index(
        tmp_path,
        source_type="local_git_repo",
        source=str(missing),
    )

    with (
        pytest.raises(SkillSourceResolutionError, match=r"restore.*indexes update company-skills"),
        SourceRepositoryAdapter(GitObjectRunner()).open_source(index),
    ):
        pytest.fail("unreachable")


def _code_review_skill() -> InstallableSkill:
    return InstallableSkill(
        name="code-review",
        path="code-review",
        skill_file="code-review/SKILL.md",
        description="Code review.",
        source_root="skills",
    )
