"""Installation-side view of a verified sync catalog."""

from dataclasses import dataclass

from .install_skill import InstallableSkill, RegisteredSkillIndex


@dataclass(frozen=True)
class SyncCatalog:
    """A verified binding and validated skills used for target planning."""

    index: RegisteredSkillIndex
    skills: tuple[InstallableSkill, ...]
