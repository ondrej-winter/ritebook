"""Non-interactive Git commands for the private contribution checkout."""

import os
import subprocess
from pathlib import Path

from ritebook.features.skill_contribution.application.errors import ContributionGitError


def git_output(repository: Path, *args: str, failure: str, input_bytes: bytes | None = None) -> bytes:
    """Return Git output or report the supplied operation without exposing raw diagnostics."""
    result = run_git(repository, *args, input_bytes=input_bytes)
    if result.returncode != 0:
        raise ContributionGitError(failure)
    return result.stdout


def run_git(repository: Path, *args: str, input_bytes: bytes | None = None) -> subprocess.CompletedProcess[bytes]:
    """Run Git against the selected local repository without environment redirects."""
    environment = os.environ.copy()
    environment["GIT_TERMINAL_PROMPT"] = "0"
    environment["GIT_NO_REPLACE_OBJECTS"] = "1"
    environment["GIT_NO_LAZY_FETCH"] = "1"
    for key in (
        "GIT_COMMON_DIR",
        "GIT_DIR",
        "GIT_INDEX_FILE",
        "GIT_WORK_TREE",
        "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    ):
        environment.pop(key, None)
    environment.setdefault("GIT_SSH_COMMAND", "ssh -o BatchMode=yes")
    try:
        return subprocess.run(  # noqa: S603 - fixed Git program and isolated arguments.
            ("git", "--no-pager", "-c", "core.hooksPath=/dev/null", "-C", str(repository), *args),  # noqa: S607
            check=False,
            capture_output=True,
            stdin=subprocess.DEVNULL if input_bytes is None else None,
            input=input_bytes,
            env=environment,
        )
    except OSError as err:
        msg = "could not run Git; ensure Git is installed and available on PATH"
        raise ContributionGitError(msg) from err
