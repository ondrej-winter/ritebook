"""Application DTOs for consumer index registration."""

from ritebook.features.index_registry.application.dtos.index_registry import (
    AddIndexCommand,
    AddIndexResult,
    AliasOrigin,
    CachedSkillSummary,
    IndexSourceType,
    ListedIndexSkills,
    ListIndexesCommand,
    ListIndexesResult,
    ListSkillsCommand,
    ListSkillsResult,
    PreparedIndexSource,
    PublishedIndex,
    RegisteredIndex,
    RegisteredIndexSummary,
    UpdateIndexCommand,
    UpdateIndexResult,
)
from ritebook.features.index_registry.application.dtos.recovery import RecoverableIndex
from ritebook.features.index_registry.application.dtos.sync_catalog import (
    DeclaredIndex,
    SyncCatalogCandidate,
    SyncCatalogQuery,
    SyncRegistryPaths,
)

__all__ = [
    "AddIndexCommand",
    "AddIndexResult",
    "AliasOrigin",
    "CachedSkillSummary",
    "DeclaredIndex",
    "IndexSourceType",
    "ListIndexesCommand",
    "ListIndexesResult",
    "ListSkillsCommand",
    "ListSkillsResult",
    "ListedIndexSkills",
    "PreparedIndexSource",
    "PublishedIndex",
    "RecoverableIndex",
    "RegisteredIndex",
    "RegisteredIndexSummary",
    "SyncCatalogCandidate",
    "SyncCatalogQuery",
    "SyncRegistryPaths",
    "UpdateIndexCommand",
    "UpdateIndexResult",
]
