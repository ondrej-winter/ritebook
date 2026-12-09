"""Published project-sync catalog selection contracts."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from ritebook.shared_kernel import require_canonical_git_branch, require_index_name
from ritebook.shared_kernel.git_sources import require_portable_git_url
from ritebook.shared_kernel.text_safety import require_portable_text

if TYPE_CHECKING:
    from .index_registry import CachedSkillSummary, RegisteredIndex


@dataclass(frozen=True)
class DeclaredIndex:
    """Portable Git source for the named project alias."""

    alias: str
    source: str
    branch: str | None = None

    def __post_init__(self) -> None:
        """Validate all declarations, including those not fetched by this sync."""
        require_index_name(self.alias, field_name="Declared index alias")
        require_portable_git_url(self.source)
        if self.branch is None:
            return
        prefix = "refs/heads/"
        short = self.branch.removeprefix(prefix)
        if (self.branch.startswith("refs/") and not self.branch.startswith(prefix)) or short.startswith("-"):
            msg = "Declared index branch must name a Git branch, not another ref."
            raise ValueError(msg)
        if any(part.startswith(".") for part in short.split("/")) or short == "@":
            msg = "Declared index branch must be a valid Git branch name."
            raise ValueError(msg)
        require_portable_text(short, field_name="Declared index branch")
        canonical = require_canonical_git_branch(f"{prefix}{short}", field_name="Declared index branch")
        object.__setattr__(self, "branch", canonical)


@dataclass(frozen=True)
class SyncCatalogQuery:
    """Select project and global candidates for one requirements file."""

    requirements_file: str
    aliases: tuple[str, ...]
    declarations: tuple[DeclaredIndex, ...]
    registry_path: str | None
    skip_refresh: bool


@dataclass(frozen=True)
class SyncCatalogCandidate:
    """Verified binding and its validated catalog available during planning."""

    index: RegisteredIndex
    skills: tuple[CachedSkillSummary, ...]


@dataclass(frozen=True)
class SyncRegistryPaths:
    """Canonical identity of the global registry and selected manifest's registry."""

    global_registry: str
    project_registry: str
