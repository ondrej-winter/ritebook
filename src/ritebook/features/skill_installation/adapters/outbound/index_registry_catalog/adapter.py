"""Bridge index-registry catalog data into skill-installation DTOs."""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING

from ritebook.features.index_registry.application.errors import IndexRegistryError
from ritebook.features.skill_installation.application.dtos import (
    InstallableSkill,
    RegisteredSkillIndex,
)
from ritebook.features.skill_installation.application.errors import SkillSourceResolutionError

if TYPE_CHECKING:
    from collections.abc import Generator

    from ritebook.features.index_registry.application.dtos import CachedSkillSummary, RegisteredIndex
    from ritebook.features.index_registry.application.ports import (
        CachedIndexReaderPort,
        IndexRegistryPort,
    )


class IndexRegistrySkillCatalogAdapter:
    """Map index-registry read ports into the installation catalog port."""

    def __init__(
        self,
        *,
        registry: IndexRegistryPort,
        index_reader: CachedIndexReaderPort,
    ) -> None:
        """Initialize the bridge with index-registry-owned read dependencies."""
        self._registry = registry
        self._index_reader = index_reader

    @contextmanager
    def open_index(
        self,
        name: str,
        registry_path: str | None,
    ) -> Generator[RegisteredSkillIndex | None]:
        """Keep the selected cache generation and managed clone available to installation."""
        try:
            with self._registry.read_transaction(registry_path) as registry:
                entry = registry.get(name)
                yield to_installation_index(entry) if entry is not None else None
        except IndexRegistryError as err:
            msg = f"unable to read the registry for {name}: {err}"
            raise SkillSourceResolutionError(msg) from err

    def read_skills(
        self,
        cached_index_path: str,
        index_digest: str,
    ) -> tuple[InstallableSkill, ...]:
        """Return installation-owned skill metadata from a cached index."""
        try:
            skills = self._index_reader.read_skills(cached_index_path, index_digest)
        except IndexRegistryError as err:
            msg = f"unable to read the registered skill catalog: {err}"
            raise SkillSourceResolutionError(msg) from err
        return tuple(to_installable_skill(skill) for skill in skills)


def to_installation_index(entry: RegisteredIndex) -> RegisteredSkillIndex:
    """Translate a registry-owned verified binding into the installation contract."""
    return RegisteredSkillIndex(
        name=entry.name,
        source=entry.source,
        source_type=entry.source_type.value,
        source_revision=entry.source_revision,
        source_branch=entry.source_branch,
        index_digest=entry.index_digest,
        source_cache_path=entry.source_cache_path,
        cached_index_path=entry.cached_index_path,
        index_schema_version=entry.source_schema_version,
    )


def to_installable_skill(skill: CachedSkillSummary) -> InstallableSkill:
    """Translate validated registry skill metadata into the installation contract."""
    return InstallableSkill(
        name=skill.name,
        path=skill.path,
        skill_file=skill.skill_file,
        description=skill.description,
        source_root=skill.source_root,
    )
