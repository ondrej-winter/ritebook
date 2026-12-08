"""Skill installation test data shared by the unit and integration suites."""

import hashlib
from pathlib import PurePosixPath

from ritebook.features.skill_installation.application.dtos import (
    InstallationStatus,
    InstallationWorkflow,
    OwnedInstallation,
)


def owned_installation(
    *,
    target: str = ".agents/skills/code-review",
    skill_name: str = "code-review",
    source: str = "git@example.com:company/skills.git",
    source_type: str = "git_url",
    desired: bool = True,
    status: InstallationStatus = InstallationStatus.MATERIALIZED,
) -> OwnedInstallation:
    """Build a managed skill record using a fixed, portable project root."""
    target_id = f"sha256:{hashlib.sha256(target.encode()).hexdigest()}"
    requirement = f"platform-skills/{skill_name}"
    return OwnedInstallation(
        workflow=InstallationWorkflow.SYNC,
        requirement=requirement,
        index_name="platform-skills",
        skill_name=skill_name,
        target=target,
        target_id=target_id,
        canonical_target=str(PurePosixPath("/project") / target),
        source=source,
        source_type=source_type,
        source_revision="a" * 40,
        source_branch="refs/heads/main",
        index_digest=f"sha256:{'b' * 64}",
        index_schema_version=1,
        skill_path=f"skills/{skill_name}",
        skill_file=f"skills/{skill_name}/SKILL.md",
        installed_tree_digest=f"sha256:{'c' * 64}",
        desired=desired,
        status=status,
        target_ref="agents",
    )
