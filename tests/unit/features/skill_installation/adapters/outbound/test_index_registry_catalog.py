from collections.abc import Iterator
from contextlib import contextmanager

import pytest

from ritebook.features.index_registry.application.dtos import (
    AliasOrigin,
    CachedSkillSummary,
    IndexSourceType,
    RegisteredIndex,
)
from ritebook.features.index_registry.application.errors import IndexRegistryPersistenceError
from ritebook.features.skill_installation.adapters.outbound import (
    IndexRegistrySkillCatalogAdapter,
)
from ritebook.features.skill_installation.application.dtos import (
    InstallableSkill,
    RegisteredSkillIndex,
)
from ritebook.features.skill_installation.application.errors import SkillSourceResolutionError


class FakeIndexRegistry:
    def __init__(self, entry: RegisteredIndex | None) -> None:
        self.entry = entry
        self.get_calls: list[tuple[str, str | None]] = []
        self.registry_path: str | None = None

    @contextmanager
    def read_transaction(self, registry_path: str | None) -> Iterator["FakeIndexRegistry"]:
        self.registry_path = registry_path
        yield self

    def get(self, name: str) -> RegisteredIndex | None:
        self.get_calls.append((name, self.registry_path))
        return self.entry

    def list(self, registry_path: str | None) -> tuple[RegisteredIndex, ...]:
        del registry_path
        return (self.entry,) if self.entry is not None else ()

    def upsert(self, entry: RegisteredIndex, registry_path: str | None) -> None:
        del registry_path
        self.entry = entry


class FakeCachedIndexReader:
    def __init__(self, skills: tuple[CachedSkillSummary, ...] = ()) -> None:
        self.skills = skills
        self.read_skills_calls: list[tuple[str, str]] = []

    def read_skills(
        self,
        cached_index_path: str,
        index_digest: str,
    ) -> tuple[CachedSkillSummary, ...]:
        self.read_skills_calls.append((cached_index_path, index_digest))
        return self.skills


def test_index_registry_catalog_maps_registered_index_to_installation_dto() -> None:
    registry = FakeIndexRegistry(
        registered_index(
            name="platform-skills",
            source_type=IndexSourceType.GIT_URL,
            source_cache_path="/cache/git/platform-skills",
        ),
    )

    adapter = IndexRegistrySkillCatalogAdapter(
        registry=registry,
        index_reader=FakeCachedIndexReader(),
    )
    with adapter.open_index("platform-skills", "/tmp/indexes.json") as result:
        assert result == RegisteredSkillIndex(
            name="platform-skills",
            source="git@example.com:company/skills.git",
            source_type="git_url",
            source_revision="a" * 40,
            source_branch="refs/heads/main",
            index_digest=f"sha256:{'b' * 64}",
            source_cache_path="/cache/git/platform-skills",
            cached_index_path="/cache/indexes/platform-skills/ritebook-index.json",
            index_schema_version=1,
        )
    assert registry.get_calls == [("platform-skills", "/tmp/indexes.json")]


def test_index_registry_catalog_returns_none_for_missing_index() -> None:
    registry = FakeIndexRegistry(None)

    adapter = IndexRegistrySkillCatalogAdapter(
        registry=registry,
        index_reader=FakeCachedIndexReader(),
    )
    with adapter.open_index("missing-skills", None) as result:
        assert result is None
    assert registry.get_calls == [("missing-skills", None)]


def test_index_registry_catalog_translates_registry_read_error() -> None:
    class MalformedRegistry(FakeIndexRegistry):
        def get(self, name: str) -> RegisteredIndex | None:
            del name
            msg = "Index registry contains invalid JSON."
            raise IndexRegistryPersistenceError(msg)

    adapter = IndexRegistrySkillCatalogAdapter(registry=MalformedRegistry(None), index_reader=FakeCachedIndexReader())

    with (
        pytest.raises(SkillSourceResolutionError, match="Index registry contains invalid JSON"),
        adapter.open_index("platform-skills", "/tmp/indexes.json"),
    ):
        pytest.fail("invalid registry yielded a snapshot")


def test_index_registry_catalog_maps_cached_skills_to_installation_dtos() -> None:
    index_reader = FakeCachedIndexReader(
        (
            CachedSkillSummary(
                name="code-review",
                path="skills/code-review",
                skill_file="skills/code-review/SKILL.md",
                description="Ignored by installation.",
                source_root="skills-root",
            ),
            CachedSkillSummary(
                name="test-writer",
                path="skills/test-writer",
                skill_file="skills/test-writer/SKILL.md",
                description="Ignored by installation.",
            ),
        ),
    )

    result = IndexRegistrySkillCatalogAdapter(
        registry=FakeIndexRegistry(None),
        index_reader=index_reader,
    ).read_skills(
        "/cache/indexes/platform-skills/ritebook-index.json",
        f"sha256:{'b' * 64}",
    )

    assert result == (
        InstallableSkill(
            name="code-review",
            path="skills/code-review",
            skill_file="skills/code-review/SKILL.md",
            description="Ignored by installation.",
            source_root="skills-root",
        ),
        InstallableSkill(
            name="test-writer",
            path="skills/test-writer",
            skill_file="skills/test-writer/SKILL.md",
            description="Ignored by installation.",
        ),
    )
    assert index_reader.read_skills_calls == [
        (
            "/cache/indexes/platform-skills/ritebook-index.json",
            f"sha256:{'b' * 64}",
        ),
    ]


def registered_index(
    *,
    name: str = "company-skills",
    source: str = "git@example.com:company/skills.git",
    source_type: IndexSourceType = IndexSourceType.GIT_URL,
    source_cache_path: str | None = "/cache/git/company-skills",
) -> RegisteredIndex:
    return RegisteredIndex(
        name=name,
        published_name=name,
        alias_origin=AliasOrigin.PUBLISHED_NAME,
        source=source,
        source_type=source_type,
        source_revision="a" * 40,
        source_branch="refs/heads/main",
        index_digest=f"sha256:{'b' * 64}",
        source_cache_path=source_cache_path,
        cached_index_path=f"/cache/indexes/{name}/ritebook-index.json",
        source_schema_version=1,
        skill_count=2,
        added_at="2026-07-10T21:00:00Z",
        updated_at="2026-07-10T21:00:00Z",
    )
