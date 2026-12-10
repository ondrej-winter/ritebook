"""Initialize personal skill configuration with the supported client targets."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ritebook.features.skill_installation.application.ports.initialize_user_requirements import (
        UserRequirementsWriterPort,
    )


class InitializeUserRequirements:
    """Create an empty personal manifest without performing catalog or installation work."""

    def __init__(self, *, writer: UserRequirementsWriterPort) -> None:
        """Initialize the use case with an exclusive personal manifest writer."""
        self._writer = writer

    def execute(self) -> str:
        """Return the location of the new personal manifest."""
        return self._writer.create(
            {"claude": ".claude/skills", "copilot": ".copilot/skills", "codex": ".agents/skills"}
        )
