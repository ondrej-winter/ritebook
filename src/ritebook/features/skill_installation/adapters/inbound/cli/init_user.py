"""Create a starter manifest without changing installations or catalog state."""

import os
from typing import TextIO

from ritebook.adapters.outbound.filesystem.user_requirements import user_requirements_path
from ritebook.features.skill_installation.adapters.outbound.safe_filesystem import (
    open_verified_directory,
    require_directory_identity,
)
from ritebook.features.skill_installation.application.errors import UnsafeInstallPathError
from ritebook.shared_kernel import escape_terminal_control_characters

_USER_TEMPLATE = """\
# Add exact skills or collections from an index registered with ritebook indexes add.
# Refresh the selected skills from any directory with ritebook skills sync --user.
skills = [
  # { name = "my-index/code-review", target = "claude" },
  # { name = "my-index/code-review", target = "copilot" },
]

# Paths are relative to your home directory.
[targets]
claude = ".claude/skills"
copilot = ".copilot/skills"
codex = ".agents/skills"
"""


def run_init_user(*, stdout: TextIO, stderr: TextIO) -> int:
    """Create the personal requirements file without overwriting an entry."""
    try:
        path = user_requirements_path()
        with open_verified_directory(path.parent, create=True, label="user config directory") as parent_fd:
            require_directory_identity(path.parent, parent_fd)
            descriptor = os.open(path.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=parent_fd)
            with os.fdopen(descriptor, "w", encoding="utf-8") as file:
                file.write(_USER_TEMPLATE)
    except FileExistsError:
        location = escape_terminal_control_characters(str(path))
        print(f"ritebook: error: user requirements file already exists: {location}", file=stderr)
        return 1
    except (OSError, RuntimeError, UnsafeInstallPathError):
        print("ritebook: error: unable to safely create ~/.config/ritebook.toml", file=stderr)
        return 1
    location = escape_terminal_control_characters(str(path))
    print(f"Created {location}. Add skill requirements, then run ritebook skills sync --user.", file=stdout)
    return 0
