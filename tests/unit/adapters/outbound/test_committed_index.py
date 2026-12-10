import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest

from ritebook.adapters.outbound.git.committed_index import GitCommittedIndexError, read_committed_index
from ritebook.shared_kernel.strict_json import MAX_STRICT_JSON_INPUT_BYTES

_REVISION = "a" * 40
_BLOB = "b" * 40


@pytest.mark.parametrize(
    ("tree", "diagnostic"),
    [
        (b"", "not found at the repository root"),
        (f"100644 blob {_BLOB} 3\tother.json\0".encode(), "must be a regular file"),
        (
            f"100644 blob {_BLOB} {MAX_STRICT_JSON_INPUT_BYTES + 1}\tritebook-index.json\0".encode(),
            "exceeds the 16 MiB size limit",
        ),
    ],
)
def test_invalid_tree_entry_is_rejected_without_reading_a_blob(tree: bytes, diagnostic: str) -> None:
    def run(command: Sequence[str]) -> subprocess.CompletedProcess[bytes]:
        assert command[3] == "ls-tree"
        return subprocess.CompletedProcess(command, 0, tree)

    with pytest.raises(GitCommittedIndexError, match=diagnostic):
        read_committed_index(Path("source"), _REVISION, runner=run)


def test_incomplete_blob_contents_are_rejected() -> None:
    def run(command: Sequence[str]) -> subprocess.CompletedProcess[bytes]:
        if command[3] == "ls-tree":
            output = f"100644 blob {_BLOB} 3\tritebook-index.json\0".encode()
        else:
            assert tuple(command[3:]) == ("cat-file", "blob", _BLOB)
            output = b"{}"
        return subprocess.CompletedProcess(command, 0, output)

    with pytest.raises(GitCommittedIndexError, match="could not read the complete committed"):
        read_committed_index(Path("source"), _REVISION, runner=run)


def test_git_failure_does_not_expose_raw_output() -> None:
    def run(command: Sequence[str]) -> subprocess.CompletedProcess[bytes]:
        return subprocess.CompletedProcess(command, 128, b"test credential", b"test credential")

    with pytest.raises(GitCommittedIndexError, match="could not read the committed root index") as error:
        read_committed_index(Path("source"), _REVISION, runner=run)

    assert "test credential" not in str(error.value)
