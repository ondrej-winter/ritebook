"""Subprocess-backed Git source adapter."""

from __future__ import annotations

import hashlib
import shutil
import subprocess
import uuid
from collections.abc import Callable, Sequence
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING

from ritebook.adapters.outbound.git.tracked_tree import offline_git_environment
from ritebook.features.index_registry.adapters.outbound import durable_directories
from ritebook.features.index_registry.adapters.outbound.cache_paths import (
    is_symlink_free_under_home,
    registry_cache_root,
)
from ritebook.features.index_registry.application.dtos import (
    IndexSourceType,
    PreparedIndexSource,
)
from ritebook.features.index_registry.application.errors import IndexSourceError
from ritebook.shared_kernel import require_canonical_git_branch, require_safe_persisted_source
from ritebook.shared_kernel.git_sources import require_portable_git_url

if TYPE_CHECKING:
    from ritebook.features.index_registry.application.dtos import DeclaredIndex, RegisteredIndex

GitRunner = Callable[[Sequence[str]], subprocess.CompletedProcess[bytes]]


class GitSourceAdapter:
    """Prepare and refresh Git URL and local Git repository sources."""

    def __init__(self, runner: GitRunner | None = None) -> None:
        """Initialize the adapter with an injectable Git command runner."""
        self._runner = runner or _run_git

    def prepare_source(
        self,
        source: str,
        cache_root: str | None,
        registry_path: str | None = None,
    ) -> PreparedIndexSource:
        """Prepare a source for add-index."""
        source_path = Path(source).expanduser()
        if source_path.exists():
            return self._local_source(source_path.absolute())
        _require_safe_git_url(source)
        clone_path = _managed_clone_path(source, cache_root, registry_path)
        if clone_path.exists():
            source_branch = self._remote_default_branch(source)
            self._refresh_clone(clone_path, source_branch, source=source)
        else:
            self._clone_source(source, clone_path)
            source_branch = self._canonical_branch(clone_path)
        source_revision, index_content = self._capture_clone_candidate(clone_path, source_branch)
        return PreparedIndexSource(
            source=source,
            source_type=IndexSourceType.GIT_URL,
            repository_path=str(clone_path),
            source_revision=source_revision,
            source_branch=source_branch,
            index_content=index_content,
            source_cache_path=str(clone_path),
        )

    def refresh_source(  # noqa: PLR0913
        self,
        *,
        source: str,
        source_cache_path: str | None,
        cache_root: str | None,
        source_branch: str | None = None,
        registry_path: str | None = None,
        force: bool = False,
    ) -> PreparedIndexSource:
        """Refresh or rebuild a remembered source for update-index."""
        source_path = Path(source).expanduser()
        if source_cache_path is None and source_path.exists():
            if source_branch is None and not force:
                msg = "registered local Git index has no canonical source branch"
                raise IndexSourceError(msg)
            return self._local_source(source_path, source_branch=source_branch)
        if source_branch is None and not force:
            msg = "registered Git URL index has no canonical source branch"
            raise IndexSourceError(msg)
        _require_safe_git_url(source)
        clone_path = (
            _fresh_managed_clone_path(source, cache_root, registry_path)
            if force
            else (
                Path(source_cache_path).expanduser()
                if source_cache_path
                else _managed_clone_path(source, cache_root, registry_path)
            )
        )
        try:
            if clone_path.exists() and not force and source_branch is not None:
                self._refresh_clone(clone_path, source_branch, source=source)
            else:
                self._clone_source(source, clone_path)
            if source_branch is None:
                source_branch = self._canonical_branch(clone_path)
            source_revision, index_content = self._capture_clone_candidate(clone_path, source_branch)
        except (IndexSourceError, OSError) as err:
            if force:
                with suppress(OSError):
                    _discard_managed_clone(clone_path, source, cache_root, registry_path)
            if isinstance(err, OSError):
                msg = "unable to prepare managed Git source"
                raise IndexSourceError(msg) from err
            raise
        return PreparedIndexSource(
            source=source,
            source_type=IndexSourceType.GIT_URL,
            repository_path=str(clone_path),
            source_revision=source_revision,
            source_branch=source_branch,
            index_content=index_content,
            source_cache_path=str(clone_path),
        )

    def discard_source(
        self,
        *,
        source: str,
        source_cache_path: str,
        cache_root: str | None,
        registry_path: str | None = None,
    ) -> None:
        """Remove an unreferenced managed clone when it belongs to this registry."""
        try:
            _discard_managed_clone(
                Path(source_cache_path).expanduser(),
                source,
                cache_root,
                registry_path,
            )
        except OSError as err:
            msg = "unable to discard managed Git source"
            raise IndexSourceError(msg) from err

    def prepare_declared(
        self,
        declaration: DeclaredIndex,
        registry_path: str,
    ) -> PreparedIndexSource:
        """Fetch only the selected branch into a project-owned clone."""
        source = declaration.source
        clone = _project_clone_path(source, registry_path)
        branch = declaration.branch or self._remote_default_branch(source)
        created = not clone.exists()
        try:
            if created:
                self._clone_source(source, clone, options=("--no-checkout", "--no-tags"))
            self._refresh_clone(clone, branch, source=source)
            revision, content = self._capture_clone_candidate(clone, branch)
        except (IndexSourceError, OSError) as err:
            if created:
                with suppress(OSError):
                    _discard_managed_clone(clone, source, None, registry_path)
            msg = "unable to read the selected project Git branch"
            raise IndexSourceError(msg) from err
        return PreparedIndexSource(
            source=source,
            source_type=IndexSourceType.GIT_URL,
            repository_path=str(clone),
            source_revision=revision,
            source_branch=branch,
            index_content=content,
            source_cache_path=str(clone),
        )

    def verify_bound_commit(self, index: RegisteredIndex, *, project_registry_path: str | None) -> None:
        """Verify the exact committed index, fetching only its recorded object if needed."""
        path = index.source_cache_path
        if project_registry_path is not None and path != str(_project_clone_path(index.source, project_registry_path)):
            msg = "project binding does not refer to its managed Git clone"
            raise IndexSourceError(msg)
        if path is None or not Path(path).is_dir():
            msg = "bound source repository is unavailable"
            raise IndexSourceError(msg)
        command = ["git", "-C", path, "cat-file", "-t", index.source_revision]
        try:
            current = self._runner(command)
            if current.returncode != 0:
                require_portable_git_url(index.source)
                self._run(
                    [
                        "git",
                        "-C",
                        path,
                        "fetch",
                        "--no-tags",
                        "--no-write-fetch-head",
                        "--no-recurse-submodules",
                        "--",
                        index.source,
                        index.source_revision,
                    ],
                )
                current = self._run(command)
        except (IndexSourceError, ValueError, OSError) as err:
            msg = "unable to retrieve the exact bound Git commit"
            raise IndexSourceError(msg) from err
        if current.stdout != b"commit\n":
            msg = "bound Git object is not a commit"
            raise IndexSourceError(msg)
        _, content = self._capture_candidate(Path(path), index.source_revision)
        if f"sha256:{hashlib.sha256(content).hexdigest()}" != index.index_digest:
            msg = "bound commit's index does not match the recorded digest"
            raise IndexSourceError(msg)

    def _remote_default_branch(self, source: str) -> str:
        """Discover the current remote default without trusting an old clone ref."""
        output = self._run(["git", "ls-remote", "--symref", "--", source, "HEAD"]).stdout
        for line in output.splitlines():
            if line.startswith(b"ref: ") and line.endswith(b"\tHEAD"):
                try:
                    ref = line.removeprefix(b"ref: ").removesuffix(b"\tHEAD").decode("utf-8")
                    return require_canonical_git_branch(ref, field_name="Remote default branch")
                except ValueError:
                    break
        msg = "git source default branch is unavailable"
        raise IndexSourceError(msg)

    def _local_source(
        self,
        source_path: Path,
        *,
        source_branch: str | None = None,
    ) -> PreparedIndexSource:
        if not (source_path / ".git").exists():
            msg = "local index source must be a Git repository"
            raise IndexSourceError(msg)
        status = self._run(
            [
                "git",
                "-C",
                str(source_path),
                "status",
                "--porcelain=v1",
                "--untracked-files=all",
            ],
        )
        if status.stdout:
            msg = "local index source has uncommitted changes; commit or discard them before registration"
            raise IndexSourceError(msg)
        selected_branch = source_branch or self._local_branch(source_path)
        source_revision, index_content = self._capture_candidate(
            source_path,
            selected_branch,
        )
        return PreparedIndexSource(
            source=str(source_path),
            source_type=IndexSourceType.LOCAL_GIT_REPO,
            repository_path=str(source_path),
            source_revision=source_revision,
            source_branch=selected_branch,
            index_content=index_content,
        )

    def _clone_source(self, source: str, clone_path: Path, *, options: tuple[str, ...] = ()) -> None:
        try:
            durable_directories.ensure_durable_directory(clone_path.parent)
        except OSError as err:
            msg = "unable to prepare the managed Git clone directory"
            raise IndexSourceError(msg) from err
        self._run(["git", "clone", *options, "--", source, str(clone_path)])

    def _capture_clone_candidate(self, clone_path: Path, source_branch: str) -> tuple[str, bytes]:
        # A fresh clone and one left by an interrupted add both need a durable directory entry.
        try:
            durable_directories.sync_directory(clone_path.parent)
        except OSError as err:
            msg = "unable to synchronize the managed Git clone directory; retry the operation"
            raise IndexSourceError(msg) from err
        return self._capture_candidate(clone_path, _remote_tracking_ref(source_branch))

    def _refresh_clone(self, clone_path: Path, source_branch: str, *, source: str) -> None:
        branch_name = source_branch.removeprefix("refs/heads/")
        self._run(
            [
                "git",
                "-C",
                str(clone_path),
                "fetch",
                "--prune",
                "--tags",
                "--",
                source,
                f"+{source_branch}:refs/remotes/origin/{branch_name}",
            ],
        )

    def _capture_candidate(
        self,
        repository_path: Path,
        revision: str,
    ) -> tuple[str, bytes]:
        result = self._run(
            [
                "git",
                "-C",
                str(repository_path),
                "rev-parse",
                "--verify",
                f"{revision}^{{commit}}",
            ],
        )
        try:
            source_revision = result.stdout.decode("ascii").strip()
        except UnicodeDecodeError as err:
            msg = "git source revision is not a valid object ID"
            raise IndexSourceError(msg) from err
        index_result = self._run(
            [
                "git",
                "-C",
                str(repository_path),
                "show",
                f"{source_revision}:ritebook-index.json",
            ],
        )
        if not index_result.stdout:
            msg = "committed ritebook-index.json is empty"
            raise IndexSourceError(msg)
        return source_revision, index_result.stdout

    def _canonical_branch(self, repository_path: Path) -> str:
        result = self._run(
            [
                "git",
                "-C",
                str(repository_path),
                "symbolic-ref",
                "--quiet",
                "refs/remotes/origin/HEAD",
            ],
        )
        try:
            remote_reference = result.stdout.decode("utf-8").strip()
        except UnicodeDecodeError as err:
            msg = "git source default branch is invalid"
            raise IndexSourceError(msg) from err
        prefix = "refs/remotes/origin/"
        if not remote_reference.startswith(prefix):
            msg = "git source default branch is unavailable"
            raise IndexSourceError(msg)
        branch_name = remote_reference.removeprefix(prefix)
        if not branch_name:
            msg = "git source default branch is unavailable"
            raise IndexSourceError(msg)
        return f"refs/heads/{branch_name}"

    def _local_branch(self, repository_path: Path) -> str:
        result = self._run(
            [
                "git",
                "-C",
                str(repository_path),
                "symbolic-ref",
                "--quiet",
                "HEAD",
            ],
        )
        try:
            branch = result.stdout.decode("utf-8").strip()
        except UnicodeDecodeError as err:
            msg = "local index source branch is invalid"
            raise IndexSourceError(msg) from err
        if not branch.startswith("refs/heads/"):
            msg = "local index source must have a checked-out branch"
            raise IndexSourceError(msg)
        return branch

    def _run(self, command: Sequence[str]) -> subprocess.CompletedProcess[bytes]:
        try:
            result = self._runner(command)
        except OSError as err:
            msg = "git source operation could not run"
            raise IndexSourceError(msg) from err
        if result.returncode != 0:
            msg = "git source operation failed"
            raise IndexSourceError(msg)
        return result


def _managed_clone_path(
    source: str,
    cache_root: str | None,
    registry_path: str | None,
) -> Path:
    digest = hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]
    return registry_cache_root(cache_root, registry_path) / "git" / digest


def _project_clone_path(source: str, registry_path: str) -> Path:
    path = _managed_clone_path(source, None, registry_path)
    if not is_symlink_free_under_home(path / ".git") or (path.exists() and not (path / ".git").is_dir()):
        msg = "managed project Git clone path is unsafe or is not a clone"
        raise IndexSourceError(msg)
    return path


def _fresh_managed_clone_path(
    source: str,
    cache_root: str | None,
    registry_path: str | None,
) -> Path:
    base = _managed_clone_path(source, cache_root, registry_path)
    return base.with_name(f"{base.name}.rebuild-{uuid.uuid4().hex}")


def _discard_managed_clone(
    path: Path,
    source: str,
    cache_root: str | None,
    registry_path: str | None,
) -> None:
    expected_base = _managed_clone_path(source, cache_root, registry_path)
    if path.parent != expected_base.parent or (
        path.name != expected_base.name and not path.name.startswith(f"{expected_base.name}.rebuild-")
    ):
        return
    if path.is_symlink():
        path.unlink(missing_ok=True)
    elif path.exists():
        shutil.rmtree(path)


def _remote_tracking_ref(source_branch: str) -> str:
    branch_name = source_branch.removeprefix("refs/heads/")
    return f"refs/remotes/origin/{branch_name}"


def _require_safe_git_url(source: str) -> None:
    try:
        require_safe_persisted_source(source, IndexSourceType.GIT_URL.value)
    except ValueError as err:
        raise IndexSourceError(str(err)) from err


def _run_git(command: Sequence[str]) -> subprocess.CompletedProcess[bytes]:
    environment = offline_git_environment()
    # Hooks and tooling can export local repository selectors and an alternate index.
    for key in (
        "GIT_INDEX_FILE",
        "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_GRAFT_FILE",
        "GIT_SHALLOW_FILE",
        "GIT_NAMESPACE",
        "GIT_IMPLICIT_WORK_TREE",
    ):
        environment.pop(key, None)
    environment["GIT_OPTIONAL_LOCKS"] = "0"
    environment["GIT_TERMINAL_PROMPT"] = "0"
    return subprocess.run(  # noqa: S603
        command,
        check=False,
        capture_output=True,
        stdin=subprocess.DEVNULL,
        env=environment,
    )
