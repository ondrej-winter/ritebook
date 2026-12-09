"""Outbound port for resolving installation source repositories."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from contextlib import AbstractContextManager

    from ritebook.features.skill_installation.application.dtos import (
        InstallableSkill,
        RegisteredSkillIndex,
        ResolvedSkillSource,
    )


class SkillSourcePort(Protocol):
    """Outbound dependency for source repository resolution."""

    def open_source(
        self,
        index: RegisteredSkillIndex,
    ) -> AbstractContextManager[ResolvedSkillSource]:
        """Verify the registered source commit and open a temporary workspace."""

    def materialize_skill(
        self,
        index: RegisteredSkillIndex,
        source: ResolvedSkillSource,
        skill: InstallableSkill,
    ) -> None:
        """Place one selected skill in its repository-relative workspace path."""
