"""Application boundaries for personal requirements initialization."""

from collections.abc import Mapping
from typing import Protocol


class InitializeUserRequirementsPort(Protocol):
    """Create the personal starter manifest and return its location."""

    def execute(self) -> str:
        """Return the created manifest location or raise an installation error."""


class UserRequirementsWriterPort(Protocol):
    """Persist an empty skill list and the initial personal targets."""

    def create(self, targets: Mapping[str, str]) -> str:
        """Create the manifest exclusively or raise an installation error."""
