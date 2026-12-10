"""List-skills application use case."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ritebook.features.index_registry.application.dtos import (
    CachedSkillSummary,
    ListedIndexSkills,
    ListSkillsCommand,
    ListSkillsResult,
    RegisteredIndex,
)
from ritebook.features.index_registry.application.errors import UnknownIndexNameError
from ritebook.features.index_registry.application.ports import ListSkillsPort

if TYPE_CHECKING:
    from ritebook.features.index_registry.application.ports import (
        CachedIndexReaderPort,
        IndexRegistryPort,
        IndexRegistryTransaction,
    )


class ListSkills(ListSkillsPort):
    """List skills from registered cached indexes."""

    def __init__(
        self,
        *,
        registry: IndexRegistryPort,
        cached_index_reader: CachedIndexReaderPort,
    ) -> None:
        """Initialize list-skills dependencies."""
        self._registry = registry
        self._cached_index_reader = cached_index_reader

    def execute(self, command: ListSkillsCommand) -> ListSkillsResult:
        """Return cached skills grouped by local index alias."""
        with self._registry.read_transaction(command.registry_path) as registry:
            entries = self._selected_entries(registry, command)
            return ListSkillsResult(indexes=tuple(self._listed_index(entry) for entry in entries))

    def _selected_entries(
        self,
        registry: IndexRegistryTransaction,
        command: ListSkillsCommand,
    ) -> tuple[RegisteredIndex, ...]:
        if command.index_name is not None:
            entry = registry.get(command.index_name)
            if entry is None:
                raise UnknownIndexNameError(command.index_name)
            return (entry,)
        return registry.list()

    def _listed_index(self, entry: RegisteredIndex) -> ListedIndexSkills:
        return ListedIndexSkills(
            index_name=entry.name,
            skills=_sorted_skills(
                self._cached_index_reader.read_skills(
                    entry.cached_index_path,
                    entry.index_digest,
                ),
            ),
        )


def _sorted_skills(
    skills: tuple[CachedSkillSummary, ...],
) -> tuple[CachedSkillSummary, ...]:
    return tuple(sorted(skills, key=lambda skill: skill.path))
