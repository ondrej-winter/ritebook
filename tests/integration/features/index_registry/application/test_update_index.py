import hashlib
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ritebook.features.index_registry.adapters.outbound.filesystem_registry import (
    FilesystemIndexRegistry,
)
from ritebook.features.index_registry.adapters.outbound.index_cache import (
    FilesystemIndexCache,
)
from ritebook.features.index_registry.application.dtos import UpdateIndexCommand
from ritebook.features.index_registry.application.errors import InvalidPublishedIndexError
from ritebook.features.index_registry.application.use_cases import UpdateIndex
from tests.unit.features.index_registry.application.fakes import FailingIndexReader, FakeGitSource, registered_index


def test_update_index_validation_failure_preserves_filesystem_state(
    tmp_path: Path,
) -> None:
    registry_path = tmp_path / "indexes.json"
    cache_root = tmp_path / "cache"
    cached_content = b'{"schema_version":1,"skills":[{"path":"code-review"}]}\n'
    cached_digest = f"sha256:{hashlib.sha256(cached_content).hexdigest()}"
    cache = FilesystemIndexCache()
    cached_index_path = cache.write_index(
        name="company-skills",
        content=cached_content,
        index_digest=cached_digest,
        cache_root=str(cache_root),
        preserve_path=None,
        registry_path=str(registry_path),
    )
    existing = replace(
        registered_index(),
        source_revision="1" * 40,
        index_digest=cached_digest,
        cached_index_path=cached_index_path,
        published_name="published-before-failure",
        skill_count=1,
        added_at="2026-07-01T10:00:00Z",
        updated_at="2026-07-02T11:00:00Z",
    )
    registry = FilesystemIndexRegistry()
    registry.upsert(existing, str(registry_path))
    registry_bytes_before = registry_path.read_bytes()
    cache_bytes_before = Path(cached_index_path).read_bytes()
    use_case = UpdateIndex(
        git_source=FakeGitSource(),
        index_reader=FailingIndexReader(InvalidPublishedIndexError("invalid index")),
        registry=registry,
        cache=cache,
        clock=lambda: datetime(2026, 7, 8, 19, 0, tzinfo=UTC),
    )

    with pytest.raises(InvalidPublishedIndexError, match="invalid index"):
        use_case.execute(
            UpdateIndexCommand(
                name="company-skills",
                registry_path=str(registry_path),
                cache_root=str(cache_root),
            ),
        )

    assert registry_path.read_bytes() == registry_bytes_before
    assert Path(cached_index_path).read_bytes() == cache_bytes_before
    assert registry.get("company-skills", str(registry_path)) == existing
    assert tuple(cache_root.rglob("ritebook-index.json")) == (Path(cached_index_path),)
