"""Verify and materialize commit-bound installation sources without mutating Git."""

from __future__ import annotations

import hashlib
import subprocess
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

from ritebook.adapters.outbound.filesystem.regular_file import read_regular_file
from ritebook.adapters.outbound.git.committed_index import GitCommittedIndexError, read_committed_index
from ritebook.adapters.outbound.git.tracked_tree import (
    GitTrackedTreeError,
    export_tracked_tree,
    offline_git_environment,
)
from ritebook.features.skill_installation.application.dtos import (
    ResolvedSkillSource,
)
from ritebook.features.skill_installation.application.errors import (
    InstallationPersistenceError,
    SkillInstallationError,
    SkillSourceResolutionError,
)
from ritebook.shared_kernel import validate_portable_relative_posix_path
from ritebook.shared_kernel.strict_json import MAX_STRICT_JSON_INPUT_BYTES

if TYPE_CHECKING:
    from ritebook.features.skill_installation.application.dtos import InstallableSkill, RegisteredSkillIndex

GIT_URL_SOURCE_TYPE = "git_url"
LOCAL_GIT_REPO_SOURCE_TYPE = "local_git_repo"
GitRunner = Callable[[Sequence[str]], subprocess.CompletedProcess[bytes]]


class SourceRepositoryAdapter:
    """Verify provenance and expose a temporary snapshot of the bound commit."""

    def __init__(self, runner: GitRunner | None = None) -> None:
        """Initialize injectable read-only Git operations."""
        self._runner = runner or _run_git

    @contextmanager
    def open_source(
        self,
        index: RegisteredSkillIndex,
    ) -> Generator[ResolvedSkillSource]:
        """Verify both index copies before exposing a private snapshot workspace."""
        self._verify_cached_index(index)
        repository_path = self._repository_path(index)
        self._require_bound_commit(repository_path, index)
        self._verify_committed_index(repository_path, index)

        try:
            scratch = TemporaryDirectory(prefix="ritebook-source-")
        except OSError as err:
            msg = "unable to create a private workspace for the selected commit"
            raise SkillSourceResolutionError(msg) from err
        snapshot = Path(scratch.name)
        failure: BaseException | None = None
        try:
            snapshot = snapshot.resolve()
            yield ResolvedSkillSource(
                source=index.source,
                source_type=index.source_type,
                repository_path=str(snapshot),
                source_revision=index.source_revision,
                source_branch=index.source_branch,
                index_digest=index.index_digest,
            )
        except BaseException as err:
            failure = err
            raise
        finally:
            try:
                scratch.cleanup()
            except OSError as err:
                msg = f"unable to clean up the private source snapshot; inspect {snapshot}"
                if failure is None:
                    raise InstallationPersistenceError(msg) from err
                if isinstance(failure, SkillInstallationError):
                    combined = f"{failure}; {msg}"
                    raise InstallationPersistenceError(combined) from failure
                failure.add_note(msg)

    def materialize_skill(
        self,
        index: RegisteredSkillIndex,
        source: ResolvedSkillSource,
        skill: InstallableSkill,
    ) -> None:
        """Read only the selected skill's exact committed regular tree."""
        try:
            root = validate_portable_relative_posix_path(
                skill.source_root,
                field_name="skill source root",
                allow_current_directory=True,
            )
            path = validate_portable_relative_posix_path(skill.path, field_name="skill path")
            tree_path = root / path
            destination = Path(source.repository_path) / tree_path
            # An exact requirement and a collection may select the same skill
            # for different targets. This directory was filled by this workspace.
            if destination.is_dir():
                return
            repository_path = self._repository_path(index)
            destination.parent.mkdir(parents=True, exist_ok=True)
            with TemporaryDirectory(prefix="ritebook-skill-", dir=destination.parent) as staged:
                staging_dir = Path(staged)
                export_tracked_tree(repository_path, index.source_revision, staging_dir, tree_path=tree_path.as_posix())
                staging_dir.rename(destination)
        except GitTrackedTreeError as err:
            msg = f"could not materialize skill {index.name}/{skill.path}: {err}"
            raise SkillSourceResolutionError(msg) from err
        except (OSError, ValueError) as err:
            msg = "unable to prepare the selected skill snapshot safely"
            raise SkillSourceResolutionError(msg) from err

    def _verify_cached_index(self, index: RegisteredSkillIndex) -> None:
        repair = f"`ritebook indexes update {index.name} --force`"
        try:
            content = read_regular_file(Path(index.cached_index_path), limit=MAX_STRICT_JSON_INPUT_BYTES + 1)
        except OSError as err:
            msg = f"unable to read the cached index; run {repair} to regenerate it"
            raise SkillSourceResolutionError(msg) from err
        if len(content) > MAX_STRICT_JSON_INPUT_BYTES:
            msg = f"cached index exceeds the 16 MiB size limit; run {repair} to regenerate it"
            raise SkillSourceResolutionError(msg)
        if _digest(content) != index.index_digest:
            msg = f"cached index digest mismatch; run {repair} to regenerate it"
            raise SkillSourceResolutionError(msg)

    def _repository_path(self, index: RegisteredSkillIndex) -> Path:
        update = f"`ritebook indexes update {index.name}`"
        if index.source_type == GIT_URL_SOURCE_TYPE:
            if index.source_cache_path is None:
                msg = f"registered Git URL index has no source cache path; run {update}"
                raise SkillSourceResolutionError(msg)
            return _existing_repository(
                index.source_cache_path,
                message=f"source repository cache is unavailable; run {update}",
            )
        if index.source_type == LOCAL_GIT_REPO_SOURCE_TYPE:
            return _existing_repository(
                index.source,
                message=(
                    "local source repository is unavailable; restore it or run "
                    f"{update} to select a new validated source"
                ),
            )
        msg = f"unsupported source type for installation: {index.source_type}"
        raise SkillSourceResolutionError(msg)

    def _require_bound_commit(
        self,
        repository_path: Path,
        index: RegisteredSkillIndex,
    ) -> None:
        result = self._runner(
            [
                "git",
                "-C",
                str(repository_path),
                "cat-file",
                "-t",
                index.source_revision,
            ],
        )
        if result.returncode != 0 or result.stdout != b"commit\n":
            msg = f"bound source commit is unavailable; restore it or run `ritebook indexes update {index.name}`"
            raise SkillSourceResolutionError(msg)

    def _verify_committed_index(
        self,
        repository_path: Path,
        index: RegisteredSkillIndex,
    ) -> None:
        try:
            content = read_committed_index(repository_path, index.source_revision, runner=self._runner)
        except GitCommittedIndexError as err:
            msg = f"{err}; restore it or run `ritebook indexes update {index.name}` to revalidate the source"
            raise SkillSourceResolutionError(msg) from err
        if _digest(content) != index.index_digest:
            msg = f"bound commit index mismatch; run `ritebook indexes update {index.name}` to revalidate the source"
            raise SkillSourceResolutionError(msg)


def _existing_repository(value: str, *, message: str) -> Path:
    path = Path(value).expanduser()
    if not path.is_dir():
        raise SkillSourceResolutionError(message)
    return path


def _digest(content: bytes) -> str:
    return f"sha256:{hashlib.sha256(content).hexdigest()}"


def _run_git(command: Sequence[str]) -> subprocess.CompletedProcess[bytes]:
    try:
        return subprocess.run(  # noqa: S603
            command,
            env=offline_git_environment(),
            stdin=subprocess.DEVNULL,
            check=False,
            capture_output=True,
        )
    except (OSError, subprocess.SubprocessError) as err:
        msg = "unable to read the bound source with Git; verify Git is available on PATH"
        raise SkillSourceResolutionError(msg) from err
