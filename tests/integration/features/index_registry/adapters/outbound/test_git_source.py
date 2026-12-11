import hashlib
import subprocess
from collections.abc import Sequence
from functools import partial
from pathlib import Path

import pytest

from ritebook.features.index_registry.adapters.outbound import durable_directories
from ritebook.features.index_registry.adapters.outbound.git import GitSourceAdapter
from ritebook.features.index_registry.application.dtos import DeclaredIndex, IndexSourceType
from ritebook.features.index_registry.application.errors import IndexSourceError
from ritebook.shared_kernel.strict_json import MAX_STRICT_JSON_INPUT_BYTES
from tests.git_fixtures import configure_fixture_remotes
from tests.integration.conftest import GitRepositoryFactory, run_git

_BLOB_ID = "c" * 40


class RecordingRunner:
    def __init__(
        self,
        returncode: int = 0,
        *,
        dirty: bool = False,
        revision: bytes = b"a" * 40,
        index_content: bytes = b'{"schema_version":1}',
        failing_operation: str | None = None,
    ) -> None:
        self.returncode = returncode
        self.dirty = dirty
        self.revision = revision
        self.index_content = index_content
        self.failing_operation = failing_operation
        self.commands: list[list[str]] = []

    def __call__(self, command: Sequence[str]) -> subprocess.CompletedProcess[bytes]:
        self.commands.append(list(command))
        returncode = self.returncode
        if self.failing_operation and self.failing_operation in command:
            returncode = 1
        stdout = b""
        if "status" in command and self.dirty:
            stdout = b"?? untracked.txt\n"
        elif "rev-parse" in command:
            stdout = self.revision + b"\n"
        elif "symbolic-ref" in command:
            stdout = b"refs/remotes/origin/main\n" if "refs/remotes/origin/HEAD" in command else b"refs/heads/main\n"
        elif "ls-tree" in command:
            stdout = b"100644 blob " + _BLOB_ID.encode() + b" " + str(len(self.index_content)).encode()
            stdout += b"\tritebook-index.json\0"
        elif "cat-file" in command:
            stdout = self.index_content
        return subprocess.CompletedProcess(command, returncode, stdout, b"")


def _read_committed_index_commands(path: str) -> list[list[str]]:
    git = ["git", "-C", path]
    revision = "a" * 40
    return [
        [*git, "ls-tree", "-z", "-l", "--full-tree", revision, "--", "ritebook-index.json"],
        [*git, "cat-file", "blob", _BLOB_ID],
    ]


def test_git_source_adapter_accepts_local_git_repo(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()
    runner = RecordingRunner()

    result = GitSourceAdapter(runner).prepare_source(
        str(tmp_path),
        str(tmp_path / "cache"),
    )

    assert result.source_type is IndexSourceType.LOCAL_GIT_REPO
    assert result.repository_path == str(tmp_path)
    assert result.source_cache_path is None
    assert result.source_revision == "a" * 40
    assert result.source_branch == "refs/heads/main"
    assert result.index_content == b'{"schema_version":1}'
    assert runner.commands == [
        [
            "git",
            "-C",
            str(tmp_path),
            "status",
            "--porcelain=v1",
            "--untracked-files=all",
        ],
        [
            "git",
            "-C",
            str(tmp_path),
            "symbolic-ref",
            "--quiet",
            "HEAD",
        ],
        [
            "git",
            "-C",
            str(tmp_path),
            "rev-parse",
            "--verify",
            "refs/heads/main^{commit}",
        ],
        *_read_committed_index_commands(str(tmp_path)),
    ]


def test_local_source_reads_its_own_index_without_refreshing_it(
    tmp_path: Path, git_repository: GitRepositoryFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = git_repository(tmp_path / "source")
    index = source.path / "ritebook-index.json"
    index.write_bytes(b"committed index")
    revision = source.commit_all("Add catalog")
    git_index = source.path / ".git" / "index"
    previous_index = git_index.read_bytes()
    index.touch()
    monkeypatch.setenv("GIT_INDEX_FILE", str(tmp_path / "caller-index"))
    result = GitSourceAdapter().prepare_source(str(source.path), None)
    assert result.source_revision == revision
    assert result.index_content == b"committed index"
    assert git_index.read_bytes() == previous_index
    assert not (tmp_path / "caller-index").exists()


def test_local_source_preserves_the_exact_canonical_branch(
    tmp_path: Path, git_repository: GitRepositoryFactory
) -> None:
    source = git_repository(tmp_path / "source")
    (source.path / "ritebook-index.json").write_bytes(b"committed index")
    revision = source.commit_all("Add catalog")
    branch = "topic\u00a0"
    run_git(source.path, "branch", "-m", branch)

    result = GitSourceAdapter().prepare_source(str(source.path), None)

    assert result.source_branch == f"refs/heads/{branch}"
    assert result.source_revision == revision


@pytest.mark.parametrize("entry_type", ["directory", "symlink"])
def test_source_rejects_an_index_entry_that_is_not_a_regular_file(
    tmp_path: Path, git_repository: GitRepositoryFactory, entry_type: str
) -> None:
    source = git_repository(tmp_path / "source")
    index = source.path / "ritebook-index.json"
    if entry_type == "directory":
        index.mkdir()
        (index / "data").write_bytes(b"index entry")
    else:
        (source.path / "catalog.json").write_bytes(b"index entry")
        index.symlink_to("catalog.json")
    source.commit_all("Commit non-file index entry")

    with pytest.raises(IndexSourceError, match=r"committed ritebook-index\.json must be a regular file"):
        GitSourceAdapter().prepare_source(str(source.path), None)


def test_source_rejects_an_oversized_committed_index(tmp_path: Path, git_repository: GitRepositoryFactory) -> None:
    source = git_repository(tmp_path / "source")
    with (source.path / "ritebook-index.json").open("wb") as stream:
        stream.truncate(MAX_STRICT_JSON_INPUT_BYTES + 1)
    source.commit_all("Commit oversized index")

    with pytest.raises(IndexSourceError, match=r"committed ritebook-index\.json exceeds the 16 MiB size limit"):
        GitSourceAdapter().prepare_source(str(source.path), None)


def test_source_accepts_a_committed_index_at_the_exact_size_limit(
    tmp_path: Path, git_repository: GitRepositoryFactory
) -> None:
    source = git_repository(tmp_path / "source")
    with (source.path / "ritebook-index.json").open("wb") as stream:
        stream.truncate(MAX_STRICT_JSON_INPUT_BYTES)
    revision = source.commit_all("Commit size-limit index")

    candidate = GitSourceAdapter().prepare_source(str(source.path), None)

    assert candidate.source_revision == revision
    assert len(candidate.index_content) == MAX_STRICT_JSON_INPUT_BYTES


def test_git_source_adapter_rejects_dirty_local_git_repo(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()

    with pytest.raises(IndexSourceError, match="commit or discard"):
        GitSourceAdapter(RecordingRunner(dirty=True)).prepare_source(
            str(tmp_path),
            None,
        )


def test_git_source_adapter_rejects_local_non_git_repo(tmp_path: Path) -> None:
    with pytest.raises(IndexSourceError, match="must be a Git repository"):
        GitSourceAdapter(RecordingRunner()).prepare_source(str(tmp_path), None)


def test_git_source_adapter_clones_git_url_to_hashed_cache(tmp_path: Path) -> None:
    runner = RecordingRunner()

    result = GitSourceAdapter(runner).prepare_source(
        "git@example.com:company/skills.git",
        str(tmp_path),
    )

    assert result.source_type is IndexSourceType.GIT_URL
    assert result.source_cache_path is not None
    assert result.source_branch == "refs/heads/main"
    assert "git@example.com" not in result.source_cache_path
    assert runner.commands == [
        [
            "git",
            "clone",
            "--",
            "git@example.com:company/skills.git",
            result.source_cache_path,
        ],
        [
            "git",
            "-C",
            result.source_cache_path,
            "symbolic-ref",
            "--quiet",
            "refs/remotes/origin/HEAD",
        ],
        [
            "git",
            "-C",
            result.source_cache_path,
            "rev-parse",
            "--verify",
            "refs/remotes/origin/main^{commit}",
        ],
        *_read_committed_index_commands(result.source_cache_path),
    ]


@pytest.mark.parametrize("kind", ["registered", "declared"])
def test_managed_clone_requires_durable_ancestors_and_retries_a_directory_sync_failure(
    tmp_path: Path, git_repository: GitRepositoryFactory, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    root = tmp_path.resolve()
    home = root / "home"
    home.mkdir()
    configure_fixture_remotes(home, root)
    monkeypatch.setenv("HOME", str(home))
    repository = git_repository(root / "source")
    (repository.path / "ritebook-index.json").write_bytes(b"test index")
    repository.commit_all("Add catalog")
    synchronized: dict[Path, set[str]] = {}
    real_sync = durable_directories.sync_directory
    fail_clone_sync = True

    def observe_sync(path: Path) -> None:
        if fail_clone_sync and path.name == "git":
            msg = "injected clone directory synchronization failure"
            raise OSError(msg)
        real_sync(path)
        synchronized[path] = {child.name for child in path.iterdir()}

    monkeypatch.setattr(durable_directories, "sync_directory", observe_sync)
    adapter = GitSourceAdapter()
    registry = str(home / "indexes.json")
    if kind == "declared":
        prepare = partial(adapter.prepare_declared, DeclaredIndex("sample", repository.url), registry)
    else:
        prepare = partial(adapter.prepare_source, repository.url, None, registry)

    with pytest.raises(IndexSourceError):
        prepare()
    fail_clone_sync = False
    binding = prepare()
    clone = Path(binding.repository_path)
    for location in (clone, clone.parent, clone.parents[1], clone.parents[2], clone.parents[3]):
        assert location.name in synchronized[location.parent]


@pytest.mark.parametrize(
    "source",
    [
        "https://user:sentinel-secret@example.com/company/skills.git",
        "https://sentinel-token@example.com/company/skills.git",
        "https://user%40example.com:sentinel-secret@example.com/company/skills.git",
        "ssh://git@example.com/company/skills.git",
    ],
)
def test_git_source_adapter_rejects_url_user_info_before_git_or_cache_mutation(
    tmp_path: Path,
    source: str,
) -> None:
    runner = RecordingRunner()

    with pytest.raises(IndexSourceError) as exc_info:
        GitSourceAdapter(runner).prepare_source(source, str(tmp_path))

    assert "credentials" in str(exc_info.value)
    assert "sentinel" not in str(exc_info.value)
    assert runner.commands == []
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("source", ["https:///missing-host.git", "unsupported::opaque-locator"])
def test_git_source_adapter_rejects_invalid_locators_before_git_or_cache_writes(tmp_path: Path, source: str) -> None:
    runner = RecordingRunner()

    with pytest.raises(IndexSourceError, match="Git URL or an existing local clone path"):
        GitSourceAdapter(runner).prepare_source(source, str(tmp_path))

    assert runner.commands == []
    assert list(tmp_path.iterdir()) == []


def test_git_source_adapter_accepts_scp_like_ssh_username(tmp_path: Path) -> None:
    runner = RecordingRunner()

    result = GitSourceAdapter(runner).prepare_source(
        "git@example.com:company/skills.git",
        str(tmp_path),
    )

    assert result.source == "git@example.com:company/skills.git"
    assert runner.commands[0][3] == "git@example.com:company/skills.git"


def test_git_refresh_declines_unrecognized_cache_path_before_dispatch(tmp_path: Path) -> None:
    runner = RecordingRunner()

    with pytest.raises(IndexSourceError, match="managed Git clone"):
        GitSourceAdapter(runner).refresh_source(
            source="git@example.com:company/skills.git",
            source_type=IndexSourceType.GIT_URL,
            source_cache_path=str(tmp_path / "not-managed"),
            cache_root=str(tmp_path / "cache"),
            registry_path=str(tmp_path / "indexes.json"),
            source_branch="refs/heads/main",
        )

    assert runner.commands == []


def test_git_refresh_refuses_a_managed_clone_with_an_external_object_store(tmp_path: Path) -> None:
    registry = tmp_path / "indexes.json"
    clone_path = _existing_managed_clone(tmp_path, registry)
    alternates = clone_path / ".git" / "objects" / "info" / "alternates"
    alternates.parent.mkdir(parents=True)
    external_objects = tmp_path / "separate-object-store"
    external_objects.mkdir()
    alternates.write_text(f"{external_objects}\n", encoding="utf-8")
    runner = RecordingRunner()

    with pytest.raises(IndexSourceError, match="managed Git clone"):
        GitSourceAdapter(runner).refresh_source(
            source="git@example.com:company/skills.git",
            source_type=IndexSourceType.GIT_URL,
            source_cache_path=str(clone_path),
            cache_root=str(tmp_path),
            source_branch="refs/heads/main",
            registry_path=str(registry),
        )

    assert runner.commands == []


def test_git_source_adapter_refreshes_existing_clone(tmp_path: Path) -> None:
    registry = tmp_path / "indexes.json"
    clone_path = _existing_managed_clone(tmp_path, registry)
    runner = RecordingRunner()

    GitSourceAdapter(runner).refresh_source(
        source="git@example.com:company/skills.git",
        source_type=IndexSourceType.GIT_URL,
        source_cache_path=str(clone_path),
        cache_root=str(tmp_path),
        source_branch="refs/heads/main",
        registry_path=str(registry),
    )

    assert runner.commands == [
        [
            "git",
            "-C",
            str(clone_path),
            "fetch",
            "--prune",
            "--tags",
            "--no-recurse-submodules",
            "--",
            "git@example.com:company/skills.git",
            "+refs/heads/main:refs/remotes/origin/main",
        ],
        [
            "git",
            "-C",
            str(clone_path),
            "rev-parse",
            "--verify",
            "refs/remotes/origin/main^{commit}",
        ],
        *_read_committed_index_commands(str(clone_path)),
    ]


def test_git_source_adapter_reads_index_from_selected_revision(tmp_path: Path) -> None:
    registry = tmp_path / "indexes.json"
    clone_path = _existing_managed_clone(tmp_path, registry)
    runner = RecordingRunner(revision=b"b" * 40, index_content=b"committed bytes")

    result = GitSourceAdapter(runner).refresh_source(
        source="git@example.com:company/skills.git",
        source_type=IndexSourceType.GIT_URL,
        source_cache_path=str(clone_path),
        cache_root=str(tmp_path),
        source_branch="refs/heads/main",
        registry_path=str(registry),
    )

    assert result.source_revision == "b" * 40
    assert result.index_content == b"committed bytes"
    assert runner.commands[-2][-3:] == ["b" * 40, "--", "ritebook-index.json"]
    assert runner.commands[-1][-1] == _BLOB_ID


def test_git_source_adapter_rejects_unavailable_source_revision(tmp_path: Path) -> None:
    registry = tmp_path / "indexes.json"
    clone_path = _existing_managed_clone(tmp_path, registry)

    with pytest.raises(IndexSourceError, match="git source operation failed"):
        GitSourceAdapter(RecordingRunner(failing_operation="rev-parse")).refresh_source(
            source="git@example.com:company/skills.git",
            source_type=IndexSourceType.GIT_URL,
            source_cache_path=str(clone_path),
            cache_root=str(tmp_path),
            source_branch="refs/heads/main",
            registry_path=str(registry),
        )


def _existing_managed_clone(cache_root: Path, registry: Path) -> Path:
    namespace = hashlib.sha256(str(registry.resolve()).encode()).hexdigest()
    source_id = hashlib.sha256(b"git@example.com:company/skills.git").hexdigest()[:16]
    clone_path = cache_root / "registries" / namespace / "git" / source_id
    (clone_path / ".git").mkdir(parents=True)
    return clone_path


def test_git_source_adapter_translates_git_failures(tmp_path: Path) -> None:
    with pytest.raises(IndexSourceError, match="git source operation failed"):
        GitSourceAdapter(RecordingRunner(returncode=1)).prepare_source(
            "git@example.com:company/skills.git",
            str(tmp_path),
        )


def test_git_source_adapter_does_not_expose_credential_bearing_git_failure(
    tmp_path: Path,
) -> None:
    sentinel = "sentinel-secret"

    def failing_runner(command: Sequence[str]) -> subprocess.CompletedProcess[bytes]:
        return subprocess.CompletedProcess(
            command,
            1,
            f"remote output {sentinel}".encode(),
            f"fatal: authentication failed for {sentinel}".encode(),
        )

    with pytest.raises(IndexSourceError) as exc_info:
        GitSourceAdapter(failing_runner).prepare_source(
            "https://example.com/company/skills.git",
            str(tmp_path),
        )

    assert str(exc_info.value) == "git source operation failed"
    assert sentinel not in str(exc_info.value)


def test_git_source_force_refresh_uses_fresh_managed_clone(tmp_path: Path) -> None:
    clone_path = tmp_path / "registries" / ("a" * 64) / "git" / ("b" * 16)
    clone_path.mkdir(parents=True)
    runner = RecordingRunner()

    result = GitSourceAdapter(runner).refresh_source(
        source="git@example.com:company/skills.git",
        source_type=IndexSourceType.GIT_URL,
        source_cache_path=str(clone_path),
        cache_root=str(tmp_path),
        registry_path=str(tmp_path / "indexes.json"),
        source_branch="refs/heads/main",
        force=True,
    )

    assert clone_path.exists()
    assert result.source_cache_path != str(clone_path)
    assert runner.commands[0][:2] == ["git", "clone"]
    assert runner.commands[0][-1] == result.source_cache_path


def test_git_source_discards_only_registry_owned_managed_clone(tmp_path: Path) -> None:
    registry_path = tmp_path / "indexes.json"
    cache_root = tmp_path / "cache"
    runner = RecordingRunner()
    adapter = GitSourceAdapter(runner)
    candidate = adapter.refresh_source(
        source="git@example.com:company/skills.git",
        source_type=IndexSourceType.GIT_URL,
        source_cache_path=None,
        cache_root=str(cache_root),
        registry_path=str(registry_path),
        source_branch="refs/heads/main",
        force=True,
    )
    candidate_path = Path(candidate.source_cache_path or "")
    candidate_path.mkdir(parents=True)
    (candidate_path / "managed").write_text("owned", encoding="utf-8")
    unrelated = tmp_path / "unrelated"
    unrelated.mkdir()
    sibling = candidate_path.with_name("0" * 16)
    sibling.mkdir()

    adapter.discard_source(
        source="git@example.com:company/skills.git",
        source_cache_path=str(candidate_path),
        cache_root=str(cache_root),
        registry_path=str(registry_path),
    )
    adapter.discard_source(
        source="git@example.com:company/skills.git",
        source_cache_path=str(unrelated),
        cache_root=str(cache_root),
        registry_path=str(registry_path),
    )
    adapter.discard_source(
        source="git@example.com:company/skills.git",
        source_cache_path=str(sibling),
        cache_root=str(cache_root),
        registry_path=str(registry_path),
    )

    assert not candidate_path.exists()
    assert sibling.exists()
    assert unrelated.exists()
