"""Outbound dependency for deferred catalog activation."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from contextlib import AbstractContextManager

    from ritebook.features.skill_installation.application.dtos import (
        InstallFromRequirementsCommand,
        SkillRequirements,
        SyncCatalog,
    )


class SyncCatalogSelection(Protocol):
    """Verified catalogs held for this sync operation."""

    @property
    def catalogs(self) -> tuple[SyncCatalog, ...]:
        """Return the catalogs by local alias for selector resolution."""

    def activate(self) -> None:
        """Commit confirmed catalogs following successful target checks."""


class SyncCatalogPort(Protocol):
    """Prepare a set of scoped catalogs without advancing active bindings."""

    def prepare(
        self,
        command: InstallFromRequirementsCommand,
        requirements: SkillRequirements,
        aliases: tuple[str, ...],
    ) -> AbstractContextManager[SyncCatalogSelection]:
        """Select candidates or verify reusable bindings for skip-refresh."""
