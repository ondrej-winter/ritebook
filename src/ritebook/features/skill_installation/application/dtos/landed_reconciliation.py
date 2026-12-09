"""Installation boundary values for edits verified as already upstream."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from ritebook.features.skill_installation.application.dtos.install_skill import (
    GIT_OBJECT_ID_PATTERN,
    INDEX_DIGEST_PATTERN,
    SkillReference,
)
from ritebook.shared_kernel import require_canonical_git_branch, require_safe_persisted_source
from ritebook.shared_kernel.portable_paths import validate_portable_relative_posix_path

if TYPE_CHECKING:
    from ritebook.features.skill_installation.application.dtos.install_skill import (
        OwnedInstallation,
        ReconciliationIssue,
    )


@dataclass(frozen=True)
class LandedSkillUpdate:
    """Verified candidate and exact installed baseline for one locked entry."""

    requirement: str
    target_id: str
    canonical_target: str
    source: str
    source_branch: str
    previous_source_revision: str
    previous_index_digest: str
    previous_installed_tree_digest: str
    source_revision: str
    index_digest: str
    skill_path: str
    skill_file: str
    installed_tree_digest: str

    def __post_init__(self) -> None:
        """Check candidate identity without interpreting machine-specific paths."""
        reference = SkillReference.parse(self.requirement)
        require_safe_persisted_source(self.source, "git_url")
        require_canonical_git_branch(self.source_branch, field_name="Source branch")
        skill_path = validate_portable_relative_posix_path(self.skill_path, field_name="Source skill path")
        selector = reference.skill_path.split("/")
        if list(skill_path.parts[-len(selector) :]) != selector or self.skill_file != f"{self.skill_path}/SKILL.md":
            msg = "Landed skill source paths do not match the selected reference."
            raise ValueError(msg)
        if not self.canonical_target:
            msg = "Canonical target must not be empty."
            raise ValueError(msg)
        revisions = (self.previous_source_revision, self.source_revision)
        if not all(GIT_OBJECT_ID_PATTERN.fullmatch(value) for value in revisions):
            msg = "Landed skill revisions must be full Git commit IDs."
            raise ValueError(msg)
        for digest in (
            self.target_id,
            self.previous_index_digest,
            self.previous_installed_tree_digest,
            self.index_digest,
            self.installed_tree_digest,
        ):
            _require_digest(digest)


@dataclass(frozen=True)
class ReconcileLandedSkillsCommand:
    """Advance only selected baselines from one exact lockfile snapshot."""

    lockfile_path: str
    requirements_file: str
    expected_lockfile_digest: str
    skills: tuple[LandedSkillUpdate, ...]

    def __post_init__(self) -> None:
        """Require one nonempty, unambiguous selection and snapshot identity."""
        _require_digest(self.expected_lockfile_digest)
        if not self.lockfile_path or not self.requirements_file or not self.skills:
            msg = "Lockfile reconciliation requires a lockfile, a manifest, and selected skills."
            raise ValueError(msg)
        if len({skill.target_id for skill in self.skills}) != len(self.skills):
            msg = "Lockfile reconciliation cannot contain duplicate targets."
            raise ValueError(msg)


@dataclass(frozen=True)
class LandedLockfileSnapshot:
    """Complete lock state, including unrelated entries and issues."""

    requirements_file: str
    digest: str
    entries: tuple[OwnedInstallation, ...]
    issues: tuple[ReconciliationIssue, ...]


@dataclass(frozen=True)
class InstalledTreeCheck:
    """Installed content identity to recheck immediately before replacement."""

    canonical_target: str
    installed_tree_digest: str


def _require_digest(value: str) -> None:
    if not INDEX_DIGEST_PATTERN.fullmatch(value):
        msg = "Lockfile reconciliation requires canonical SHA-256 digests."
        raise ValueError(msg)
