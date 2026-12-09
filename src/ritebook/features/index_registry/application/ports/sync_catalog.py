"""Boundaries for selecting and activating sync index bindings."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

from .git_source import GitSourcePort
from .index_registry import IndexRegistryPort

if TYPE_CHECKING:
    from contextlib import AbstractContextManager

    from ritebook.features.index_registry.application.dtos import (
        DeclaredIndex,
        PreparedIndexSource,
        RegisteredIndex,
        SyncCatalogCandidate,
        SyncCatalogQuery,
        SyncRegistryPaths,
    )

    from .index_registry import IndexRegistryTransaction


class SyncCatalogSession(Protocol):
    """Expose candidates without advancing their selected bindings."""

    @property
    def candidates(self) -> tuple[SyncCatalogCandidate, ...]:
        """Return verified entries available within the scope of this session."""

    def activate(self) -> None:
        """Make verified bindings current after caller confirms the full target set."""


class SyncCatalogPort(Protocol):
    """Inbound project-sync catalog selection service."""

    def prepare(self, query: SyncCatalogQuery) -> AbstractContextManager[SyncCatalogSession]:
        """Prepare scoped candidates or verify existing bindings for skip-refresh."""


class SyncCatalogStoragePort(Protocol):
    """Resolve registry ownership and stage exact candidate bytes."""

    def registry_paths(
        self, requirements_file: str, registry_path: str | None, *, uses_project_registry: bool
    ) -> SyncRegistryPaths:
        """Resolve the global and manifest-scoped registries."""

    def require_managed_project_path(self, path: str) -> None:
        """Reject a project path that can redirect access through external links."""

    def stage_index(self, content: bytes) -> AbstractContextManager[str]:
        """Keep verified candidate bytes stable and separate from bound generations."""


class SyncGitSourcePort(GitSourcePort, Protocol):
    """Outbound Git operations unique to project-sync catalog selection."""

    def prepare_declared(
        self,
        declaration: DeclaredIndex,
        registry_path: str,
    ) -> PreparedIndexSource:
        """Read a project branch, freshly discovering the default when omitted."""

    def verify_bound_commit(self, index: RegisteredIndex, *, project_registry_path: str | None) -> None:
        """Check committed index bytes, retrieving only the recorded commit if necessary."""


class SyncIndexRegistryPort(IndexRegistryPort, Protocol):
    """Registry access including a locked, read-only snapshot."""

    def read_transaction(self, registry_path: str | None) -> AbstractContextManager[IndexRegistryTransaction]:
        """Hold an immutable snapshot while verifying its referenced cache."""
