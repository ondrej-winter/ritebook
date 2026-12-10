from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager

from ritebook.features.index_registry.application.dtos import (
    AliasOrigin,
    CachedSkillSummary,
    IndexSourceType,
    PreparedIndexSource,
    PublishedIndex,
    RegisteredIndex,
)

SOURCE_REVISION = "a" * 40
UPDATED_SOURCE_REVISION = "c" * 40
INDEX_DIGEST = f"sha256:{'b' * 64}"


class FakeGitSource:
    def __init__(self, prepared: PreparedIndexSource | None = None) -> None:
        self.prepared = prepared or PreparedIndexSource(
            source="git@example.com:company/skills.git",
            source_type=IndexSourceType.GIT_URL,
            repository_path="/cache/git/source-id",
            source_revision=SOURCE_REVISION,
            index_content=b'{"schema_version":1}\n',
            source_cache_path="/cache/git/source-id",
            source_branch="refs/heads/main",
        )
        self.prepare_calls: list[tuple[str, str | None, str | None]] = []
        self.refresh_calls: list[tuple[str, str | None, str | None, str | None, str | None]] = []
        self.refresh_force_values: list[bool] = []
        self.discard_calls: list[tuple[str, str, str | None]] = []

    def prepare_source(
        self,
        source: str,
        cache_root: str | None,
        registry_path: str | None = None,
    ) -> PreparedIndexSource:
        self.prepare_calls.append((source, cache_root, registry_path))
        return self.prepared

    def refresh_source(
        self,
        *,
        source: str,
        source_type: IndexSourceType,
        source_cache_path: str | None,
        cache_root: str | None,
        source_branch: str | None = None,
        registry_path: str | None = None,
        force: bool = False,
    ) -> PreparedIndexSource:
        self.refresh_calls.append(
            (source, source_branch, source_cache_path, cache_root, registry_path),
        )
        self.refresh_force_values.append(force)
        if self.prepared.source == "git@example.com:company/skills.git":
            index_name = source.removeprefix("git@example.com:company/").removesuffix(
                ".git",
            )
            return PreparedIndexSource(
                source=source,
                source_type=source_type,
                repository_path=f"/cache/git/{index_name}",
                source_revision=UPDATED_SOURCE_REVISION,
                index_content=index_name.encode(),
                source_cache_path=source_cache_path or f"/cache/git/{index_name}",
                source_branch=source_branch,
            )
        return self.prepared

    def discard_source(
        self,
        *,
        source: str,
        source_cache_path: str,
        cache_root: str | None,
        registry_path: str | None = None,
    ) -> None:
        del cache_root
        self.discard_calls.append((source, source_cache_path, registry_path))


class FakeIndexReader:
    def __init__(
        self,
        published: PublishedIndex | dict[str, PublishedIndex] | None = None,
        failures: dict[str, Exception] | None = None,
    ) -> None:
        self.published = published or PublishedIndex(
            published_name="company-skills",
            schema_version=1,
            skill_count=2,
            cacheable_content=b'{"schema_version":1}\n',
            index_digest=INDEX_DIGEST,
        )
        self.failures = failures or {}
        self.read_contents: list[bytes] = []

    def read_index(self, content: bytes) -> PublishedIndex:
        self.read_contents.append(content)
        index_name = content.decode()
        if index_name in self.failures:
            raise self.failures[index_name]
        if isinstance(self.published, dict):
            return self.published[index_name]
        return self.published


class FailingIndexReader:
    def __init__(self, error: Exception) -> None:
        self.error = error

    def read_index(self, _content: bytes) -> PublishedIndex:
        raise self.error


class FakeCachedIndexReader:
    def __init__(
        self,
        skills_by_path: dict[str, tuple[CachedSkillSummary, ...]] | None = None,
    ) -> None:
        self.skills_by_path = skills_by_path or {}
        self.read_calls: list[tuple[str, str]] = []

    def read_skills(
        self,
        cached_index_path: str,
        index_digest: str,
    ) -> tuple[CachedSkillSummary, ...]:
        self.read_calls.append((cached_index_path, index_digest))
        return self.skills_by_path.get(cached_index_path, ())


class FakeRegistry:
    def __init__(
        self,
        entries: list[RegisteredIndex] | None = None,
        *,
        upsert_error: Exception | None = None,
    ) -> None:
        self.entries = {entry.name: entry for entry in entries or []}
        self.upsert_error = upsert_error
        self.get_calls: list[tuple[str, str | None]] = []
        self.list_calls: list[str | None] = []
        self.upsert_calls: list[tuple[RegisteredIndex, str | None]] = []
        self.transaction_paths: list[str | None] = []
        self._transaction_path: str | None = None

    def get(
        self,
        name: str,
        registry_path: str | None = None,
    ) -> RegisteredIndex | None:
        if registry_path is None:
            registry_path = self._transaction_path
        self.get_calls.append((name, registry_path))
        return self.entries.get(name)

    def upsert(
        self,
        entry: RegisteredIndex,
        registry_path: str | None = None,
    ) -> None:
        if self.upsert_error is not None:
            raise self.upsert_error
        if registry_path is None:
            registry_path = self._transaction_path
        self.entries[entry.name] = entry
        self.upsert_calls.append((entry, registry_path))

    def list(
        self,
        registry_path: str | None = None,
    ) -> tuple[RegisteredIndex, ...]:
        if registry_path is None:
            registry_path = self._transaction_path
        self.list_calls.append(registry_path)
        return tuple(self.entries[name] for name in sorted(self.entries))

    @contextmanager
    def write_transaction(
        self,
        registry_path: str | None,
    ) -> Iterator["FakeRegistry"]:
        self.transaction_paths.append(registry_path)
        previous = self._transaction_path
        self._transaction_path = registry_path
        try:
            yield self
        finally:
            self._transaction_path = previous

    def read_transaction(self, registry_path: str | None) -> AbstractContextManager["FakeRegistry"]:
        return self.write_transaction(registry_path)

    def recovery_transaction(self, registry_path: str | None) -> AbstractContextManager["FakeRegistry"]:
        return self.write_transaction(registry_path)


class FakeCache:
    def __init__(self, *, discard_error: Exception | None = None) -> None:
        self.discard_error = discard_error
        self.write_calls: list[tuple[str, bytes, str, str | None, str | None]] = []
        self.discard_calls: list[tuple[str, str, str | None]] = []
        self.write_force_values: list[bool] = []

    def cached_index_path(
        self,
        *,
        name: str,
        index_digest: str,
        cache_root: str | None,
        registry_path: str | None = None,
    ) -> str:
        del registry_path
        digest = index_digest.removeprefix("sha256:")
        return f"{cache_root or '/cache'}/indexes/{name}/{digest}/ritebook-index.json"

    def write_index(
        self,
        *,
        name: str,
        content: bytes,
        index_digest: str,
        cache_root: str | None,
        preserve_path: str | None,
        registry_path: str | None = None,
        force: bool = False,
    ) -> str:
        del registry_path
        self.write_force_values.append(force)
        self.write_calls.append(
            (name, content, index_digest, cache_root, preserve_path),
        )
        return self.cached_index_path(
            name=name,
            index_digest=index_digest,
            cache_root=cache_root,
        )

    def discard_index(
        self,
        *,
        name: str,
        cached_index_path: str,
        cache_root: str | None,
        registry_path: str | None = None,
    ) -> None:
        del registry_path
        self.discard_calls.append((name, cached_index_path, cache_root))
        if self.discard_error is not None:
            raise self.discard_error


def registered_index(
    *,
    name: str = "company-skills",
    published_name: str = "company-skills",
    alias_origin: AliasOrigin = AliasOrigin.PUBLISHED_NAME,
    source: str = "git@example.com:company/skills.git",
    source_type: IndexSourceType = IndexSourceType.GIT_URL,
    source_cache_path: str | None = "/cache/git/source-id",
    source_revision: str = SOURCE_REVISION,
    source_branch: str | None = "refs/heads/main",
    index_digest: str = INDEX_DIGEST,
    cached_index_path: str = "/cache/indexes/company-skills/ritebook-index.json",
    source_schema_version: int = 1,
    skill_count: int = 2,
    added_at: str = "2026-07-08T18:00:00Z",
    updated_at: str = "2026-07-08T18:00:00Z",
) -> RegisteredIndex:
    return RegisteredIndex(
        name=name,
        published_name=published_name,
        alias_origin=alias_origin,
        source=source,
        source_type=source_type,
        source_revision=source_revision,
        source_branch=source_branch,
        index_digest=index_digest,
        source_cache_path=source_cache_path,
        cached_index_path=cached_index_path,
        source_schema_version=source_schema_version,
        skill_count=skill_count,
        added_at=added_at,
        updated_at=updated_at,
    )
