"""Canonical registry-owned cache namespace paths."""

from __future__ import annotations

import errno
import hashlib
import os
import secrets
import stat
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING
from unicodedata import normalize

if TYPE_CHECKING:
    from collections.abc import Generator

DEFAULT_CACHE_ROOT = "~/.cache/ritebook"
DEFAULT_REGISTRY_PATH = "~/.config/ritebook/indexes.json"
REGISTRY_LOCK_SUFFIX = ".lock"
_TEMPORARY_TOKEN_BYTES = 16
_TEMPORARY_SUFFIX = ".tmp"


class UnsafeCachePathError(OSError):
    """A managed cache path leaves its expected physical directory tree."""


def temporary_artifact_name(filename: str) -> str:
    """Allocate a unique name in the registry's temporary artifact namespace."""
    return f".{filename}.ritebook-{secrets.token_hex(_TEMPORARY_TOKEN_BYTES)}{_TEMPORARY_SUFFIX}"


def is_temporary_artifact_name(filename: str, candidate: str) -> bool:
    """Identify reserved temporary names without matching unrelated dotfiles."""
    prefix = f".{filename}.ritebook-"
    token = candidate.removeprefix(prefix).removesuffix(_TEMPORARY_SUFFIX)
    return (
        candidate.startswith(prefix)
        and candidate.endswith(_TEMPORARY_SUFFIX)
        and len(token) == _TEMPORARY_TOKEN_BYTES * 2
        and all(character in "0123456789abcdef" for character in token)
    )


def canonical_registry_path(registry_path: str | None) -> Path:
    """Return the absolute normalized path identifying one registry owner."""
    selected = Path(registry_path or DEFAULT_REGISTRY_PATH).expanduser().resolve(strict=False)
    parent = _canonical_existing_components(selected.parent)
    existing = _existing_entry_name(parent, selected.name)
    if existing is not None:
        return parent / existing
    lock = _existing_entry_name(parent, selected.name + REGISTRY_LOCK_SUFFIX)
    # A writer can already have opened the sidecar before its first registry commit.
    return parent / (lock[: -len(REGISTRY_LOCK_SUFFIX)] if lock is not None else selected.name)


def registry_cache_root(cache_root: str | None, registry_path: str | None) -> Path:
    """Return the cache namespace owned by one canonical registry path."""
    return canonical_cache_root(cache_root) / "registries" / registry_namespace_id(registry_path)


def canonical_cache_root(cache_root: str | None) -> Path:
    """Resolve the selected cache root without following managed descendants."""
    return canonical_filesystem_location(Path(cache_root or DEFAULT_CACHE_ROOT).expanduser())


def canonical_filesystem_location(path: Path) -> Path:
    """Resolve equivalent filesystem spellings without conflating distinct files."""
    return _canonical_existing_components(path.resolve(strict=False))


def registry_namespace_id(registry_path: str | None) -> str:
    """Identify a registry consistently in every configured cache root."""
    return hashlib.sha256(str(canonical_registry_path(registry_path)).encode("utf-8")).hexdigest()


def _canonical_existing_components(path: Path) -> Path:
    current = Path(path.anchor)
    for component in path.parts[1:]:
        current /= _existing_entry_name(current, component) or component
    return current


def _existing_entry_name(parent: Path, name: str) -> str | None:
    try:
        expected = (parent / name).lstat()
    except FileNotFoundError:
        return None
    comparison = _filename_key(name)
    matching = None
    with os.scandir(parent) as entries:
        for entry in entries:
            if entry.name == name:
                return name
            if _filename_key(entry.name) == comparison and os.path.samestat(
                expected, entry.stat(follow_symlinks=False)
            ):
                matching = entry.name
    return matching or name


def _filename_key(name: str) -> str:
    return normalize("NFC", normalize("NFD", name).casefold())


def require_owned_cache_path(path: Path, cache_root: Path, *, regular_file: bool = False) -> None:
    """Require a generated descendant with no symlink or special-file components."""
    parts = _relative_cache_parts(path, cache_root)
    current = cache_root
    for index, part in enumerate(parts):
        current /= part
        try:
            mode = current.lstat().st_mode
        except FileNotFoundError:
            # Missing components can be created, but existing ones cannot
            # redirect operations or stand in for the required entry type.
            return
        expected = stat.S_ISREG if regular_file and index == len(parts) - 1 else stat.S_ISDIR
        if not expected(mode):
            msg = "managed cache path contains an unsafe entry type"
            raise UnsafeCachePathError(msg)


@contextmanager
def open_owned_cache_directory(path: Path, cache_root: Path, *, create: bool = False) -> Generator[int]:
    """Keep mutations anchored to verified directories, never a later symlink."""
    _relative_cache_parts(path, cache_root)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    descriptor = os.open(path.anchor, flags)
    try:
        for index, component in enumerate(path.parts[1:], start=1):
            created = False
            try:
                child = _open_cache_component(component, flags, descriptor)
            except FileNotFoundError:
                if not create:
                    raise
                try:
                    os.mkdir(component, dir_fd=descriptor)
                    created = True
                except FileExistsError:
                    # A different registry can create a shared cache ancestor.
                    pass
                child = _open_cache_component(component, flags, descriptor)
            try:
                if created or (create and index >= len(cache_root.parts) - 1):
                    # Also cover a directory created by an interrupted writer.
                    os.fsync(descriptor)
            except BaseException:
                os.close(child)
                raise
            os.close(descriptor)
            descriptor = child
        yield descriptor
    finally:
        os.close(descriptor)


def _open_cache_component(name: str, flags: int, parent: int) -> int:
    try:
        return os.open(name, flags, dir_fd=parent)
    except OSError as err:
        if err.errno in {errno.ENOTDIR, errno.ELOOP}:
            msg = "managed cache directory contains an unsafe entry type"
            raise UnsafeCachePathError(msg) from err
        raise


def _relative_cache_parts(path: Path, cache_root: Path) -> tuple[str, ...]:
    if not path.is_absolute() or not path.is_relative_to(cache_root):
        msg = "path is outside the managed cache root"
        raise UnsafeCachePathError(msg)
    parts = path.relative_to(cache_root).parts
    if not parts or ".." in path.parts:
        msg = "path must be a strict managed cache descendant"
        raise UnsafeCachePathError(msg)
    return parts


def is_symlink_free_under_home(path: Path) -> bool:
    """Check that managed project state cannot redirect writes through symlinks."""
    current = Path.home()
    try:
        relative = path.relative_to(current)
        for component in relative.parts:
            if component == "..":
                return False
            current /= component
            if current.is_symlink():
                return False
    except (OSError, ValueError):
        return False
    return True
