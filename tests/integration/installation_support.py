"""Fixture helpers for filesystem installation replacement tests."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ritebook.features.skill_installation.adapters.outbound.filesystem_installer import FilesystemSkillInstallerAdapter
from ritebook.features.skill_installation.adapters.outbound.tree_digest import canonical_tree_digest
from ritebook.features.skill_installation.application.dtos import StagedSkillTree

if TYPE_CHECKING:
    from pathlib import Path

    from ritebook.features.skill_installation.application.dtos import TargetInspection


def inspect_install_target(path: Path) -> TargetInspection:
    """Observe the replacement target using the production inspector."""
    installer = FilesystemSkillInstallerAdapter()
    return installer.inspect_target(installer.plan_target(str(path)))


def inspect_staged_tree(path: Path) -> StagedSkillTree:
    """Capture a fixture candidate's digest before submitting it for placement."""
    return StagedSkillTree(str(path), str(path), canonical_tree_digest(path))
