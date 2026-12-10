"""Filesystem adapter for cached index contents."""

from __future__ import annotations

import hashlib
import os
import tempfile
from contextlib import suppress
from pathlib import Path

from ritebook.features.index_registry.adapters.outbound.cache_paths import (
    registry_cache_root,
)
from ritebook.features.index_registry.adapters.outbound.durable_directories import (
    ensure_durable_directory,
    sync_directory,
)
from ritebook.features.index_registry.application.errors import DamagedIndexGenerationError, IndexCacheError

SHA256_HEX_LENGTH = 64


class FilesystemIndexCache:
    """Write cached ritebook-index.json contents under the local index alias."""

    def cached_index_path(
        self,
        *,
        name: str,
        index_digest: str,
        cache_root: str | None,
        registry_path: str | None = None,
    ) -> str:
        """Return a content-addressed cache path for a local index alias."""
        digest = _digest_hex(index_digest)
        return str(
            registry_cache_root(cache_root, registry_path) / "indexes" / name / digest / "ritebook-index.json",
        )

    def write_index(  # noqa: PLR0913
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
        """Write and synchronize one content-addressed cache generation."""
        _require_matching_digest(content, index_digest)
        path = Path(
            self.cached_index_path(
                name=name,
                index_digest=index_digest,
                cache_root=cache_root,
                registry_path=registry_path,
            ),
        )
        alias_root = path.parent.parent
        temp_path: Path | None = None
        try:
            with suppress(IndexCacheError):
                _recover_alias_root(
                    alias_root,
                    preserve_path=preserve_path,
                    candidate_path=str(path),
                )
            ensure_durable_directory(path.parent)
            if path.exists() and not force:
                if path.read_bytes() != content:
                    msg = f"cached index generation does not match digest for {name}"
                    raise DamagedIndexGenerationError(msg)
                sync_directory(path.parent)
                return str(path)
            descriptor, temp_name = tempfile.mkstemp(
                dir=path.parent,
                prefix=f".{path.name}.",
                suffix=".tmp",
            )
            temp_path = Path(temp_name)
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            temp_path.replace(path)
            try:
                sync_directory(path.parent)
            except OSError:
                if str(path) != preserve_path:
                    with suppress(OSError):
                        path.unlink()
                raise
        except OSError as err:
            msg = f"unable to write cached index for {name}"
            raise IndexCacheError(msg) from err
        finally:
            if temp_path is not None:
                with suppress(OSError):
                    temp_path.unlink(missing_ok=True)
            with suppress(OSError):
                if not path.exists():
                    path.parent.rmdir()
        return str(path)

    def discard_index(
        self,
        *,
        name: str,
        cached_index_path: str,
        cache_root: str | None,
        registry_path: str | None = None,
    ) -> None:
        """Remove a content-addressed generation owned by this cache root."""
        alias_root = registry_cache_root(cache_root, registry_path) / "indexes" / name
        path = Path(cached_index_path)
        if not _is_owned_generation(path, alias_root):
            return
        try:
            path.unlink(missing_ok=True)
            path.parent.rmdir()
        except OSError as err:
            msg = f"unable to discard cached index generation for {name}"
            raise IndexCacheError(msg) from err


def _digest_hex(index_digest: str) -> str:
    prefix = "sha256:"
    digest = index_digest.removeprefix(prefix)
    if not index_digest.startswith(prefix) or len(digest) != SHA256_HEX_LENGTH:
        msg = "Index digest must use sha256 with 64 lowercase hexadecimal characters."
        raise IndexCacheError(msg)
    try:
        int(digest, 16)
    except ValueError as err:
        msg = "Index digest must use sha256 with 64 lowercase hexadecimal characters."
        raise IndexCacheError(msg) from err
    if digest != digest.lower():
        msg = "Index digest must use lowercase hexadecimal characters."
        raise IndexCacheError(msg)
    return digest


def _require_matching_digest(content: bytes, index_digest: str) -> None:
    actual = hashlib.sha256(content).hexdigest()
    if actual != _digest_hex(index_digest):
        msg = "Cached index content does not match its validated digest."
        raise IndexCacheError(msg)


def _recover_alias_root(
    alias_root: Path,
    *,
    preserve_path: str | None,
    candidate_path: str,
) -> None:
    if not alias_root.exists():
        return
    preserved = {candidate_path}
    if preserve_path is not None:
        preserved.add(preserve_path)
    try:
        for child in alias_root.iterdir():
            if child.is_symlink():
                continue
            if child.is_dir():
                index_path = child / "ritebook-index.json"
                for temporary_path in child.glob(".ritebook-index.json.*.tmp"):
                    temporary_path.unlink(missing_ok=True)
                if str(index_path) not in preserved and _is_digest_directory(child):
                    with suppress(FileNotFoundError):
                        index_path.unlink()
                    with suppress(OSError):
                        child.rmdir()
                continue
            if child.name.startswith(".ritebook-index.json.") and child.name.endswith(
                ".tmp",
            ):
                child.unlink(missing_ok=True)
    except OSError as err:
        msg = f"unable to recover index cache for {alias_root.name}"
        raise IndexCacheError(msg) from err


def _is_owned_generation(path: Path, alias_root: Path) -> bool:
    return path.name == "ritebook-index.json" and path.parent.parent == alias_root and _is_digest_directory(path.parent)


def _is_digest_directory(path: Path) -> bool:
    return len(path.name) == SHA256_HEX_LENGTH and all(character in "0123456789abcdef" for character in path.name)
