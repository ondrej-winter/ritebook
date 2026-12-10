"""Verified contribution selection and content facts."""

from dataclasses import dataclass

from ritebook.features.skill_contribution.application.dtos.publish_skill_change import ContributionLockfileEntry


@dataclass(frozen=True)
class ContributionSelection:
    """Selected entries from one exact lockfile snapshot and manifest."""

    entries: tuple[ContributionLockfileEntry, ...]
    lockfile_path: str
    requirements_file: str
    lockfile_digest: str
    installed_targets: tuple[str, ...]


@dataclass(frozen=True)
class LandedSkill:
    """A selected edit whose canonical digest exactly matches recorded-branch content."""

    entry: ContributionLockfileEntry
    revision: str
    index_digest: str
    skill_path: str
    skill_file: str
    installed_tree_digest: str


@dataclass(frozen=True)
class ReviewSkill:
    """A selected installed tree still requiring a review proposal."""

    entry: ContributionLockfileEntry
    snapshot_path: str


@dataclass(frozen=True)
class ReviewedSelection:
    """Full classification from the verified baseline and recorded branch."""

    unchanged: tuple[str, ...]
    landed: tuple[LandedSkill, ...]
    needs_review: tuple[ReviewSkill, ...]
    repository: str
