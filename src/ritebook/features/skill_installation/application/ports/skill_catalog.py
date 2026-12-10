"""Outbound port for registered index and cached skill metadata."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from contextlib import AbstractContextManager

    from ritebook.features.skill_installation.application.dtos import (
        InstallableSkill,
        RegisteredSkillIndex,
    )


class SkillCatalogPort(Protocol):
    """Outbound dependency for installation-owned catalog lookup."""

    def open_index(
        self,
        name: str,
        registry_path: str | None,
    ) -> AbstractContextManager[RegisteredSkillIndex | None]:
        """Hold the selected binding until the caller has exported the verified skill."""

    def read_skills(
        self,
        cached_index_path: str,
        index_digest: str,
    ) -> tuple[InstallableSkill, ...]:
        """Return verified installable skills from a cached index path."""
