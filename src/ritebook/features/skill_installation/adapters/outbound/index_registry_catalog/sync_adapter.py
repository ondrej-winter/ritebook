"""Adapt the registry's deferred sync catalog boundary for installation."""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING

from ritebook.features.index_registry.application.dtos import SyncCatalogQuery
from ritebook.features.index_registry.application.errors import IndexRegistryError
from ritebook.features.skill_installation.application.dtos import SyncCatalog
from ritebook.features.skill_installation.application.errors import IndexRefreshError

from .adapter import to_installable_skill, to_installation_index

if TYPE_CHECKING:
    from collections.abc import Generator

    from ritebook.features.index_registry.application.ports import SyncCatalogPort, SyncCatalogSession
    from ritebook.features.skill_installation.application.dtos import InstallFromRequirementsCommand, SkillRequirements


class IndexRegistrySyncCatalogAdapter:
    """Map the catalog lifecycle and DTOs across the registry application port."""

    def __init__(self, *, catalog: SyncCatalogPort) -> None:
        """Receive the registry's published sync boundary."""
        self._catalog = catalog

    @contextmanager
    def prepare(
        self,
        command: InstallFromRequirementsCommand,
        requirements: SkillRequirements,
        aliases: tuple[str, ...],
    ) -> Generator[_Selection]:
        """Prepare scoped candidates and translate registry failures."""
        query = SyncCatalogQuery(
            requirements_file=command.requirements_file,
            aliases=aliases,
            declarations=requirements.indexes,
            registry_path=command.registry_path,
            skip_refresh=command.skip_refresh,
        )
        try:
            with self._catalog.prepare(query) as session:
                yield _Selection(session)
        except IndexRegistryError as err:
            raise IndexRefreshError(str(err)) from err


class _Selection:
    def __init__(self, session: SyncCatalogSession) -> None:
        self._registry_session = session

    @property
    def catalogs(self) -> tuple[SyncCatalog, ...]:
        """Map verified catalog data while retaining the registry lifecycle."""
        return tuple(
            SyncCatalog(
                index=to_installation_index(candidate.index),
                skills=tuple(to_installable_skill(skill) for skill in candidate.skills),
            )
            for candidate in self._registry_session.candidates
        )

    def activate(self) -> None:
        """Commit the selected bindings after installation planning succeeds."""
        self._registry_session.activate()
