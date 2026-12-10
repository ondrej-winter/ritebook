"""Git operations shared by isolated integration and installed-wheel fixtures."""

import shlex
import subprocess
from pathlib import Path
from urllib.parse import quote

FIXTURE_REMOTE_ROOT = "https://fixtures.invalid/"


def fixture_remote_url(repository: Path) -> str:
    """Return the portable URL of a direct child of the test repository root."""
    return FIXTURE_REMOTE_ROOT + quote(repository.name)


def configure_fixture_remotes(home: Path, repository_root: Path) -> None:
    """Route fixture URLs to this test's local repositories without using the network."""
    fixture_git_output(
        repository_root,
        "config",
        "--file",
        str(home / ".gitconfig"),
        f"url.{repository_root.as_uri()}/.insteadOf",
        FIXTURE_REMOTE_ROOT,
    )


def fixture_git_output(repository: Path, *arguments: str) -> bytes:
    """Run Git locally, preserving binary stdout and reporting captured failures."""
    command = ["git", "-C", str(repository), *arguments]
    result = subprocess.run(command, capture_output=True, check=False)  # noqa: S603 - isolated Git fixtures.
    assert result.returncode == 0, (
        f"command: {shlex.join(command)}\nreturncode: {result.returncode}\n"
        f"stdout:\n{result.stdout.decode(errors='replace')}\nstderr:\n{result.stderr.decode(errors='replace')}"
    )
    return result.stdout


def committed_blob(repository: Path, path: str) -> bytes:
    """Return a review commit's raw blob without checkout filters or text decoding."""
    return fixture_git_output(repository, "cat-file", "blob", f"HEAD:{path}")
