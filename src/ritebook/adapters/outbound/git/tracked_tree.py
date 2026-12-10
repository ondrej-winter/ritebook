"""Materialize exact Git tree objects without worktree or export filters."""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from ritebook.shared_kernel import validate_portable_relative_posix_path

if TYPE_CHECKING:
    from typing import IO

_OBJECT_ID = re.compile(rb"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
_CHUNK_SIZE = 64 * 1024
_TREE_MODE = b"040000"
_REGULAR_MODE = b"100644"
_EXECUTABLE_MODE = b"100755"


class GitTrackedTreeError(Exception):
    """Report a safe failure to materialize a committed Git tree."""


@dataclass(frozen=True)
class _TreeEntry:
    mode: bytes
    object_id: bytes
    path: PurePosixPath


def export_tracked_tree(
    repository: Path,
    revision: str,
    destination: Path,
    *,
    tree_path: str | None = None,
) -> None:
    """Copy exact objects into an existing empty, private scratch directory.

    With a tree path, the output is relative to that subtree. Symlinks and
    gitlinks in the selected tree are refused rather than resolved or omitted.
    No Git ref, working tree, or network source is modified or consulted as a
    substitute for the supplied full commit ID.
    """
    try:
        if not _OBJECT_ID.fullmatch(revision.encode("ascii")):
            msg = "a full Git commit ID is required for tracked-tree materialization"
            raise GitTrackedTreeError(msg)
        if tree_path is not None:
            validate_portable_relative_posix_path(tree_path, field_name="Git tree path")
        if destination.is_symlink() or not destination.is_dir() or any(destination.iterdir()):
            msg = "tracked-tree destination must be an empty scratch directory"
            raise GitTrackedTreeError(msg)

        git = ["git", "-C", str(repository)]
        environment = offline_git_environment()
        tree = f"{revision}^{{commit}}" if tree_path is None else f"{revision}^{{commit}}:{tree_path}"
        result = subprocess.run(  # noqa: S603 - arguments are fixed or validated.
            [*git, "ls-tree", "-rzt", "--full-tree", tree],
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        if result.returncode:
            msg = "unable to read the selected committed Git tree"
            raise GitTrackedTreeError(msg)
        entries = _parse_entries(result.stdout)
        _write_entries(git, environment, destination, entries)
    except (OSError, ValueError, subprocess.SubprocessError) as err:
        msg = "unable to materialize the selected committed Git tree"
        raise GitTrackedTreeError(msg) from err


def offline_git_environment() -> dict[str, str]:
    """Use the selected Git repository and disable substitution and lazy retrieval."""
    environment = os.environ.copy()
    # Hooks and tooling can export local repository selectors and an alternate index.
    for key in (
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_COMMON_DIR",
        "GIT_DIR",
        "GIT_GRAFT_FILE",
        "GIT_IMPLICIT_WORK_TREE",
        "GIT_INDEX_FILE",
        "GIT_NAMESPACE",
        "GIT_OBJECT_DIRECTORY",
        "GIT_REPLACE_REF_BASE",
        "GIT_SHALLOW_FILE",
        "GIT_WORK_TREE",
    ):
        environment.pop(key, None)
    environment["GIT_NO_REPLACE_OBJECTS"] = "1"
    environment["GIT_NO_LAZY_FETCH"] = "1"
    return environment


def _parse_entries(payload: bytes) -> tuple[_TreeEntry, ...]:
    entries: list[_TreeEntry] = []
    records = payload.split(b"\0")
    if records.pop():
        raise _malformed_tree()
    for record in records:
        metadata, separator, raw_path = record.partition(b"\t")
        match metadata.split():
            case [mode, kind, object_id] if separator:
                pass
            case _:
                raise _malformed_tree()
        if (mode, kind) not in {(_TREE_MODE, b"tree"), (_REGULAR_MODE, b"blob"), (_EXECUTABLE_MODE, b"blob")}:
            msg = "selected committed Git tree contains a symlink, gitlink, or unsupported entry type"
            raise GitTrackedTreeError(msg)
        if not _OBJECT_ID.fullmatch(object_id):
            raise _malformed_tree()
        path = raw_path.decode("utf-8")
        if any(part in {"", ".", ".."} or Path(part).name != part for part in path.split("/")):
            raise _malformed_tree()
        entries.append(_TreeEntry(mode=mode, object_id=object_id, path=PurePosixPath(path)))
    return tuple(entries)


def _malformed_tree() -> GitTrackedTreeError:
    return GitTrackedTreeError("selected committed Git tree contains malformed entries")


def _write_entries(
    git: list[str],
    environment: dict[str, str],
    destination: Path,
    entries: tuple[_TreeEntry, ...],
) -> None:
    with subprocess.Popen(  # noqa: S603 - object requests are validated full IDs.
        [*git, "cat-file", "--batch"],
        env=environment,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    ) as process:
        try:
            requests, replies = process.stdin, process.stdout
            if requests is None or replies is None:
                raise _unavailable_blob()
            for entry in entries:
                target = destination.joinpath(*entry.path.parts)
                if entry.mode == _TREE_MODE:
                    target.mkdir()
                    continue
                _write_blob(requests, replies, entry, target)
            requests.close()
            if process.wait():
                raise _unavailable_blob()
        finally:
            if process.poll() is None:
                process.kill()


def _write_blob(requests: IO[bytes], replies: IO[bytes], entry: _TreeEntry, target: Path) -> None:
    requests.write(entry.object_id + b"\n")
    requests.flush()
    header = replies.readline(128)
    match header.split():
        case [object_id, b"blob", size] if header.endswith(b"\n") and object_id == entry.object_id and size.isdigit():
            remaining = int(size)
        case _:
            raise _unavailable_blob()
    with target.open("xb") as file:
        while remaining:
            content = replies.read(min(remaining, _CHUNK_SIZE))
            if not content:
                raise _unavailable_blob()
            file.write(content)
            remaining -= len(content)
    if replies.read(1) != b"\n":
        raise _unavailable_blob()
    target.chmod(0o755 if entry.mode == _EXECUTABLE_MODE else 0o644)


def _unavailable_blob() -> GitTrackedTreeError:
    return GitTrackedTreeError("unable to read a tracked blob from the selected committed Git tree")
