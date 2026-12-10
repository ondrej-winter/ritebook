"""Read exact, bounded publisher index bytes from a Git commit."""

from __future__ import annotations

import re
import subprocess
from typing import TYPE_CHECKING

from ritebook.adapters.outbound.git.tracked_tree import offline_git_environment
from ritebook.shared_kernel.strict_json import MAX_STRICT_JSON_INPUT_BYTES

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

    type GitRunner = Callable[[Sequence[str]], subprocess.CompletedProcess[bytes]]

_INDEX_NAME = "ritebook-index.json"
_OBJECT_ID = re.compile(rb"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
_REGULAR_FILE_MODES = {b"100644", b"100755"}


class GitCommittedIndexError(Exception):
    """Report a safe failure to read the committed root index."""


def read_committed_index(repository_path: Path, revision: str, *, runner: GitRunner | None = None) -> bytes:
    """Read the regular root index from a verified full commit, without fetching.

    Enforce the catalog's byte limit before asking Git to return the blob. The
    caller checks any bound digest and interprets the returned bytes.
    """
    if not revision.isascii() or not _OBJECT_ID.fullmatch(revision.encode("ascii")):
        msg = "a full Git commit ID is required to read the committed root index"
        raise GitCommittedIndexError(msg)

    git = ["git", "-C", str(repository_path)]
    run = runner or _run_offline_git
    tree = _git_output(run, [*git, "ls-tree", "-z", "-l", "--full-tree", revision, "--", _INDEX_NAME])
    blob, size = _parse_index_entry(tree)
    content = _git_output(run, [*git, "cat-file", "blob", blob])
    if len(content) != size:
        msg = "could not read the complete committed ritebook-index.json"
        raise GitCommittedIndexError(msg)
    return content


def _parse_index_entry(entry: bytes) -> tuple[str, int]:
    if not entry:
        msg = "ritebook-index.json was not found at the repository root; publish and commit the index"
        raise GitCommittedIndexError(msg)
    metadata, _, path = entry.partition(b"\t")
    match metadata.split():
        case [mode, b"blob", blob, size] if (
            mode in _REGULAR_FILE_MODES
            and path == b"ritebook-index.json\0"
            and _OBJECT_ID.fullmatch(blob)
            and size.isdigit()
        ):
            pass
        case _:
            msg = "committed ritebook-index.json must be a regular file; republish and commit the index"
            raise GitCommittedIndexError(msg)
    if len(size) > len(str(MAX_STRICT_JSON_INPUT_BYTES)):
        msg = "committed ritebook-index.json exceeds the 16 MiB size limit"
        raise GitCommittedIndexError(msg)
    length = int(size)
    if length > MAX_STRICT_JSON_INPUT_BYTES:
        msg = "committed ritebook-index.json exceeds the 16 MiB size limit"
        raise GitCommittedIndexError(msg)
    if length == 0:
        msg = "committed ritebook-index.json is empty"
        raise GitCommittedIndexError(msg)
    return blob.decode("ascii"), length


def _git_output(runner: GitRunner, command: Sequence[str]) -> bytes:
    try:
        result = runner(command)
    except (OSError, subprocess.SubprocessError) as err:
        msg = "could not run Git to read the committed root index"
        raise GitCommittedIndexError(msg) from err
    if result.returncode:
        msg = "could not read the committed root index"
        raise GitCommittedIndexError(msg)
    return result.stdout


def _run_offline_git(command: Sequence[str]) -> subprocess.CompletedProcess[bytes]:
    environment = offline_git_environment()
    for key in ("GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES"):
        environment.pop(key, None)
    environment["GIT_TERMINAL_PROMPT"] = "0"
    return subprocess.run(  # noqa: S603 - fixed Git commands and validated object IDs.
        command, check=False, capture_output=True, stdin=subprocess.DEVNULL, env=environment
    )
