"""Ownership checks for registry-managed Git checkout paths."""

from __future__ import annotations

import hashlib
import shutil
import uuid
from contextlib import suppress
from pathlib import Path

from ritebook.features.index_registry.adapters.outbound.cache_paths import (
    DEFAULT_CACHE_ROOT,
    canonical_cache_root,
    is_symlink_free_under_home,
    open_owned_cache_directory,
    registry_cache_root,
    registry_namespace_id,
    require_owned_cache_path,
)
from ritebook.features.index_registry.application.errors import IndexSourceError

REBUILD_ID_LENGTH = 32


def managed_clone_path(
    source: str,
    cache_root: str | None,
    registry_path: str | None,
) -> Path:
    """Derive a deterministic clone location from the source and registry."""
    return registry_cache_root(cache_root, registry_path) / "git" / _source_cache_id(source)


def _source_cache_id(source: str) -> str:
    return hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]


def project_clone_path(source: str, registry_path: str) -> Path:
    """Require the project clone to remain in its standard cache under home."""
    try:
        path = Path(DEFAULT_CACHE_ROOT).expanduser()
        path /= Path("registries") / registry_namespace_id(registry_path) / "git" / _source_cache_id(source)
        if not is_symlink_free_under_home(path / ".git"):
            msg = "managed project Git clone path is unsafe"
            raise IndexSourceError(msg)
        return checked_clone_path(path, source, registry_path)
    except (OSError, RuntimeError) as err:
        raise unavailable_clone() from err


def _fresh_managed_clone_path(
    source: str,
    cache_root: str | None,
    registry_path: str | None,
) -> Path:
    base = managed_clone_path(source, cache_root, registry_path)
    return base.with_name(f"{base.name}.rebuild-{uuid.uuid4().hex}")


def refresh_clone_path(
    source: str,
    source_cache_path: str | None,
    cache_root: str | None,
    registry_path: str | None,
    *,
    force: bool,
) -> Path:
    """Choose fresh storage for rebuild, or reuse the recorded path."""
    if force:
        return _fresh_managed_clone_path(source, cache_root, registry_path)
    if source_cache_path is not None:
        return Path(source_cache_path)
    return managed_clone_path(source, cache_root, registry_path)


def checked_clone_path(path: Path, source: str, registry_path: str | None) -> Path:
    """Keep legitimate historical cache-root overrides without trusting arbitrary paths."""
    namespace = registry_namespace_id(registry_path)
    base = _source_cache_id(source)
    rebuild = path.name.removeprefix(f"{base}.rebuild-")
    valid_rebuild = len(rebuild) == REBUILD_ID_LENGTH and all(character in "0123456789abcdef" for character in rebuild)
    if (
        not path.is_absolute()
        or ".." in path.parts
        or path.parts[-4:-1] != ("registries", namespace, "git")
        or (path.name != base and not valid_rebuild)
    ):
        raise unavailable_clone()
    root = path.parents[3]
    if root.resolve(strict=False) != root:
        raise unavailable_clone()
    require_owned_cache_path(path, root)
    return path


def require_standalone_clone(path: Path) -> None:
    """Refuse a Git directory that delegates metadata or object storage."""
    metadata = path / ".git"
    require_owned_cache_path(metadata, path)
    if not metadata.is_dir() or (metadata / "commondir").exists(follow_symlinks=False):
        raise unavailable_clone()
    for directory in ("logs", "objects/info", "refs"):
        require_owned_cache_path(metadata / directory, path)
    for filename in ("alternates", "http-alternates"):
        if (metadata / "objects" / "info" / filename).exists(follow_symlinks=False):
            raise unavailable_clone()
    for filename in ("config", "FETCH_HEAD", "packed-refs"):
        require_owned_cache_path(metadata / filename, path, regular_file=True)


def unavailable_clone() -> IndexSourceError:
    """Provide safe guidance without displaying an untrusted cache location."""
    return IndexSourceError("managed Git clone path is unavailable or unsafe; run indexes update --force to rebuild")


def discard_managed_clone(
    path: Path,
    source: str,
    cache_root: str | None,
    registry_path: str | None,
) -> None:
    """Remove only a clone proven to be inside the selected cache namespace."""
    if path.parent != managed_clone_path(source, cache_root, registry_path).parent:
        return
    try:
        checked = checked_clone_path(path, source, registry_path)
    except IndexSourceError:
        return
    root = canonical_cache_root(cache_root)
    with suppress(FileNotFoundError), open_owned_cache_directory(checked.parent, root) as parent:
        shutil.rmtree(checked.name, dir_fd=parent)
