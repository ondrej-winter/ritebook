import hashlib
import os
from pathlib import Path
from typing import BinaryIO

import pytest

from ritebook.features.index_registry.adapters.outbound.index_cache import (
    FilesystemIndexCache,
    adapter,
)
from ritebook.features.index_registry.application.errors import IndexCacheError


def test_index_cache_writes_content_addressed_generation(tmp_path: Path) -> None:
    cache = FilesystemIndexCache()
    content = b'{"schema_version":1}\n'
    digest = _digest(content)

    path = cache.write_index(
        name="company-skills",
        content=content,
        index_digest=digest,
        cache_root=str(tmp_path),
        registry_path=str(tmp_path / "config" / "indexes.json"),
        preserve_path=None,
    )

    namespace = hashlib.sha256(
        str((tmp_path / "config" / "indexes.json").resolve()).encode(),
    ).hexdigest()
    expected = (
        tmp_path
        / "registries"
        / namespace
        / "indexes"
        / "company-skills"
        / digest.removeprefix("sha256:")
        / "ritebook-index.json"
    )
    assert path == str(expected)
    assert expected.read_bytes() == content


def test_index_cache_preserves_current_generation_while_staging_next(
    tmp_path: Path,
) -> None:
    cache = FilesystemIndexCache()
    old_content = b"old"
    old_path = cache.write_index(
        name="company-skills",
        content=old_content,
        index_digest=_digest(old_content),
        cache_root=str(tmp_path),
        preserve_path=None,
    )

    new_content = b"new"
    new_path = cache.write_index(
        name="company-skills",
        content=new_content,
        index_digest=_digest(new_content),
        cache_root=str(tmp_path),
        preserve_path=old_path,
    )

    assert Path(old_path).read_bytes() == old_content
    assert Path(new_path).read_bytes() == new_content


def test_staging_pins_previous_generation_under_an_equivalent_cache_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = FilesystemIndexCache()
    root = tmp_path / "Cache"
    alias = tmp_path / "cache"
    settings = {"name": "company-skills", "cache_root": str(root)}
    previous = Path(
        cache.write_index(content=b"existing", index_digest=_digest(b"existing"), preserve_path=None, **settings)
    )
    if not alias.is_dir():
        pytest.skip("requires a case-insensitive filesystem")
    protected_paths: list[str | None] = []

    def observe_preservation(_alias_root: Path, *, preserve_path: str | None, candidate_path: str) -> None:
        protected_paths.append(preserve_path)
        assert candidate_path != str(previous)

    monkeypatch.setattr(adapter, "_recover_alias_root", observe_preservation)
    cache.write_index(
        content=b"candidate",
        index_digest=_digest(b"candidate"),
        preserve_path=str(alias / previous.relative_to(root)),
        **settings,
    )

    assert protected_paths == [str(previous)]
    assert previous.read_bytes() == b"existing"


def test_index_cache_rejects_content_that_does_not_match_digest(tmp_path: Path) -> None:
    cache = FilesystemIndexCache()

    with pytest.raises(IndexCacheError, match="does not match"):
        cache.write_index(
            name="company-skills",
            content=b"candidate",
            index_digest=_digest(b"different"),
            cache_root=str(tmp_path),
            preserve_path=None,
        )

    assert not (tmp_path / "registries").exists()


def test_index_cache_sync_failure_leaves_no_visible_generation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cache = FilesystemIndexCache()
    content = b"candidate"

    def fail_sync(_descriptor: int) -> None:
        message = "injected cache sync failure"
        raise OSError(message)

    monkeypatch.setattr(os, "fsync", fail_sync)

    with pytest.raises(IndexCacheError, match="unable to write"):
        cache.write_index(
            name="company-skills",
            content=content,
            index_digest=_digest(content),
            cache_root=str(tmp_path),
            preserve_path=None,
        )

    alias_root = Path(
        cache.cached_index_path(
            name="company-skills",
            index_digest=_digest(content),
            cache_root=str(tmp_path),
        ),
    ).parent.parent
    assert list(alias_root.rglob("*")) == []


def test_index_cache_recovers_abandoned_generation_before_next_write(
    tmp_path: Path,
) -> None:
    cache = FilesystemIndexCache()
    current_content = b"current"
    current_path = cache.write_index(
        name="company-skills",
        content=current_content,
        index_digest=_digest(current_content),
        cache_root=str(tmp_path),
        preserve_path=None,
    )
    orphan_directory = Path(current_path).parent.parent / ("f" * 64)
    orphan_directory.mkdir()
    (orphan_directory / "ritebook-index.json").write_text("orphan", encoding="utf-8")
    current_directory = Path(current_path).parent
    abandoned_temporary = current_directory / f".ritebook-index.json.ritebook-{'a' * 32}.tmp"
    abandoned_temporary.write_text("partial", encoding="utf-8")
    unrelated = current_directory / ".ritebook-index.json.local-notes.tmp"
    unrelated.write_text("keep", encoding="utf-8")

    cache.write_index(
        name="company-skills",
        content=current_content,
        index_digest=_digest(current_content),
        cache_root=str(tmp_path),
        preserve_path=current_path,
    )

    assert Path(current_path).exists()
    assert not abandoned_temporary.exists()
    assert not orphan_directory.exists()
    assert unrelated.read_text(encoding="utf-8") == "keep"


def test_cache_directory_sync_failure_preserves_the_referenced_generation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cache = FilesystemIndexCache()
    options = {"name": "company-skills", "cache_root": str(tmp_path)}
    previous = cache.write_index(content=b"old", index_digest=_digest(b"old"), preserve_path=None, **options)

    def fail_directory_sync(_directory: int) -> None:
        msg = "injected generation directory synchronization failure"
        raise OSError(msg)

    monkeypatch.setattr(adapter, "_sync_generation_directory", fail_directory_sync)
    with pytest.raises(IndexCacheError, match="unable to write"):
        cache.write_index(content=b"new", index_digest=_digest(b"new"), preserve_path=previous, **options)
    assert Path(previous).read_bytes() == b"old"
    assert list(tmp_path.rglob("ritebook-index.json")) == [Path(previous)]


def test_short_cache_write_does_not_replace_the_referenced_generation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = FilesystemIndexCache()
    options = {"name": "company-skills", "cache_root": str(tmp_path)}
    content = b"validated index bytes"
    digest = _digest(content)
    previous = cache.write_index(content=content, index_digest=digest, preserve_path=None, **options)
    open_descriptor = os.fdopen

    def open_with_short_write(descriptor: int, mode: str) -> BinaryIO:
        stream = open_descriptor(descriptor, mode)
        write = stream.write
        monkeypatch.setattr(stream, "write", lambda payload: write(payload[:-1]))
        return stream

    monkeypatch.setattr(os, "fdopen", open_with_short_write)
    with pytest.raises(IndexCacheError, match="unable to write"):
        cache.write_index(content=content, index_digest=digest, preserve_path=previous, force=True, **options)

    assert Path(previous).read_bytes() == content
    assert not list(Path(previous).parent.glob(".ritebook-index.json.ritebook-*.tmp"))


def test_index_cache_continues_when_abandoned_generation_cleanup_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cache = FilesystemIndexCache()
    content = b"candidate"

    def fail_cleanup(*_args: object, **_kwargs: object) -> None:
        message = "injected cleanup failure"
        raise IndexCacheError(message)

    monkeypatch.setattr(adapter, "_recover_alias_root", fail_cleanup)

    path = cache.write_index(
        name="company-skills",
        content=content,
        index_digest=_digest(content),
        cache_root=str(tmp_path),
        preserve_path=None,
    )

    assert Path(path).read_bytes() == content


def test_index_cache_discards_only_owned_generation(tmp_path: Path) -> None:
    cache = FilesystemIndexCache()
    content = b"candidate"
    path = cache.write_index(
        name="company-skills",
        content=content,
        index_digest=_digest(content),
        cache_root=str(tmp_path),
        preserve_path=None,
    )

    cache.discard_index(
        name="company-skills",
        cached_index_path=path,
        cache_root=str(tmp_path),
    )

    assert not Path(path).exists()


def _digest(content: str | bytes) -> str:
    encoded = content.encode() if isinstance(content, str) else content
    return f"sha256:{hashlib.sha256(encoded).hexdigest()}"


def test_index_cache_force_rewrites_existing_generation(tmp_path: Path) -> None:
    cache = FilesystemIndexCache()
    content = b"validated index"
    digest = _digest(content)
    path = Path(
        cache.cached_index_path(
            name="company-skills",
            index_digest=digest,
            cache_root=str(tmp_path),
        ),
    )
    path.parent.mkdir(parents=True)
    path.write_bytes(b"corrupt local bytes")

    rewritten = cache.write_index(
        name="company-skills",
        content=content,
        index_digest=digest,
        cache_root=str(tmp_path),
        preserve_path=str(path),
        force=True,
    )

    assert rewritten == str(path)
    assert path.read_bytes() == content
