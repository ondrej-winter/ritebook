"""Verify the installation bridge uses registry-owned candidate lifecycles."""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING

import pytest

from ritebook.features.index_registry.application.dtos import DeclaredIndex, SyncCatalogQuery
from ritebook.features.index_registry.application.errors import IndexSourceError
from ritebook.features.skill_installation.adapters.outbound import IndexRegistrySyncCatalogAdapter
from ritebook.features.skill_installation.application.dtos import InstallFromRequirementsCommand, SkillRequirements
from ritebook.features.skill_installation.application.errors import IndexRefreshError

if TYPE_CHECKING:
    from collections.abc import Iterator

    from ritebook.features.index_registry.application.dtos import SyncCatalogCandidate


class _RegistrySession:
    def __init__(self) -> None:
        self.candidates: tuple[SyncCatalogCandidate, ...] = ()
        self.activated = False

    def activate(self) -> None:
        self.activated = True


class _RegistryCatalog:
    def __init__(self, failure: Exception | None = None) -> None:
        self.failure = failure
        self.queries: list[SyncCatalogQuery] = []
        self.session = _RegistrySession()

    @contextmanager
    def prepare(self, query: SyncCatalogQuery) -> Iterator[_RegistrySession]:
        self.queries.append(query)
        if self.failure is not None:
            raise self.failure
        yield self.session


def test_sync_catalog_bridge_forwards_selection_without_activating_early() -> None:
    registry = _RegistryCatalog()
    adapter = IndexRegistrySyncCatalogAdapter(catalog=registry)
    declared = DeclaredIndex(alias="example", source="https://example.invalid/skills", branch="stable")
    command = InstallFromRequirementsCommand(
        requirements_file="manifest.toml",
        registry_path="indexes.json",
        skip_refresh=True,
    )

    with adapter.prepare(command, SkillRequirements({}, (), (declared,)), ("example",)) as selection:
        assert not registry.session.activated
        selection.activate()

    assert registry.session.activated
    assert registry.queries == [
        SyncCatalogQuery("manifest.toml", ("example",), (declared,), "indexes.json", skip_refresh=True),
    ]


def test_sync_catalog_bridge_translates_registry_failure_without_stale_fallback() -> None:
    adapter = IndexRegistrySyncCatalogAdapter(catalog=_RegistryCatalog(IndexSourceError("refresh failed")))

    with (
        pytest.raises(IndexRefreshError, match="refresh failed"),
        adapter.prepare(InstallFromRequirementsCommand(), SkillRequirements({}, ()), ("example",)),
    ):
        pytest.fail("A failed prepare must not produce a stale selection")
