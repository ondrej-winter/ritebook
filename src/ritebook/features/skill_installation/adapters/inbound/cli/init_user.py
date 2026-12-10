"""CLI adapter for personal requirements initialization."""

from __future__ import annotations

from typing import TYPE_CHECKING, TextIO

from ritebook.features.skill_installation.application.errors import SkillInstallationError
from ritebook.shared_kernel import escape_terminal_control_characters

if TYPE_CHECKING:
    from ritebook.features.skill_installation.application.ports import InitializeUserRequirementsPort


def run_init_user(*, initialize: InitializeUserRequirementsPort, stdout: TextIO, stderr: TextIO) -> int:
    """Create the personal requirements file without overwriting an entry."""
    try:
        path = initialize.execute()
    except SkillInstallationError as err:
        print(f"ritebook: error: {escape_terminal_control_characters(str(err))}", file=stderr)
        return 1
    location = escape_terminal_control_characters(path)
    print(f"Created {location}. Add skill requirements, then run ritebook skills sync --user.", file=stdout)
    return 0
