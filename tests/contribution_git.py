"""Read exact Git object bytes in contribution integration and installed-wheel tests."""

import subprocess
from pathlib import Path


def committed_blob(repository: Path, path: str) -> bytes:
    """Return a review commit's raw blob without checkout filters or text decoding."""
    result = subprocess.run(  # noqa: S603 - fixed Git command in an isolated test repository.
        ["git", "-C", str(repository), "cat-file", "blob", f"HEAD:{path}"],  # noqa: S607
        capture_output=True,
        check=True,
    )
    return result.stdout
