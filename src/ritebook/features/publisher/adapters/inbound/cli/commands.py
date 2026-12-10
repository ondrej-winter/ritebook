"""Publisher command handlers for the Ritebook CLI adapter."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, TextIO

from ritebook.features.publisher.application.dtos import (
    PublishIndexCommand,
    PublishIndexValidationError,
)
from ritebook.features.publisher.application.errors import PublisherError, PublishIndexWriteError
from ritebook.shared_kernel import escape_terminal_control_characters

if TYPE_CHECKING:
    import argparse

    from ritebook.features.publisher.application.ports import PublishIndexPort


def run_publish_index(
    args: argparse.Namespace,
    *,
    publisher: PublishIndexPort,
    stdout: TextIO,
    stderr: TextIO,
) -> int:
    """Run the publish-index command against the injected application port."""
    try:
        command = _publish_command(args)
        result = publisher.execute(command)
    except PublishIndexValidationError as err:
        for issue in err.issues:
            print(escape_terminal_control_characters(issue.format()), file=stderr)
        return 1
    except (PublisherError, ValueError) as err:
        detail = escape_terminal_control_characters(str(err))
        print(f"ritebook: error: {detail}", file=stderr)
        if isinstance(err, PublishIndexWriteError) and err.temporary_filename is not None:
            filename = escape_terminal_control_characters(err.temporary_filename)
            print(
                f"ritebook: warning: Could not remove temporary file '{filename}'. "
                "Remove it manually from the working-tree root when permissions allow.",
                file=stderr,
            )
        return 1

    print(
        f"Published skill index with {result.discovered_skill_count} skill(s) to {result.output_path}",
        file=stdout,
    )
    return 0


def _publish_command(args: argparse.Namespace) -> PublishIndexCommand:
    if len(args.skills_root) != 1:
        msg = "Provide --skills-root exactly once."
        raise ValueError(msg)
    if not args.skills_root[0]:
        msg = "--skills-root must not be empty. Use '.' for the working-tree root."
        raise ValueError(msg)

    try:
        output_root = Path.cwd().resolve()
    except OSError as err:
        msg = "Unable to read the current directory. Run indexes publish from the root of a Git working tree."
        raise ValueError(msg) from err
    _require_worktree_root(output_root)
    skills_root = (output_root / args.skills_root[0]).resolve()
    try:
        published_root = skills_root.relative_to(output_root)
    except ValueError as err:
        msg = "Skills root must be inside the index output directory."
        raise ValueError(msg) from err
    return PublishIndexCommand(
        index_name=args.index_name,
        skills_root=str(skills_root),
        published_skills_root=published_root.as_posix(),
    )


def _require_worktree_root(directory: Path) -> None:
    """Verify local Git discovery without environment redirects or remote access."""
    environment = os.environ.copy()
    for key in ("GIT_COMMON_DIR", "GIT_DIR", "GIT_IMPLICIT_WORK_TREE", "GIT_WORK_TREE"):
        environment.pop(key, None)
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--is-inside-work-tree", "--show-prefix"],  # noqa: S607
            cwd=directory,
            env=environment,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
        )
    except OSError as err:
        msg = "Could not run Git. Ensure Git is installed and available on PATH."
        raise ValueError(msg) from err
    # Git emits an empty prefix only when invoked at the working-tree root.
    if result.returncode != 0 or result.stdout.splitlines() != [b"true", b""]:
        msg = "Run indexes publish from the root of a Git working tree."
        raise ValueError(msg)
