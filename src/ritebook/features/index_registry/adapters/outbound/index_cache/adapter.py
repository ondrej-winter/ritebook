"""Filesystem adapter for cached index contents."""

from __future__ import annotations

import hashlib
import os
import stat
from contextlib import suppress
from pathlib import Path

from ritebook.features.index_registry.adapters.outbound.cache_paths import (
    UnsafeCachePathError,
    canonical_filesystem_location,
    is_temporary_artifact_name,
    open_owned_cache_directory,
    registry_cache_root,
    require_owned_cache_path,
    temporary_artifact_name,
)
from ritebook.features.index_registry.application.errors import DamagedIndexGenerationError, IndexCacheError
from ritebook.shared_kernel.identifiers import require_index_name

SHA256_HEX_LENGTH = 64
INDEX_NAME = "ritebook-index.json"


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
        return str(_alias_cache_root(name, cache_root, registry_path) / digest / INDEX_NAME)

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
        root = alias_root.parents[3]
        directory_prepared = False
        try:
            if preserve_path is not None:
                preserve_path = str(canonical_filesystem_location(Path(preserve_path)))
            require_owned_cache_path(path, root, regular_file=True)
            with suppress(IndexCacheError):
                _recover_alias_root(
                    alias_root,
                    preserve_path=preserve_path,
                    candidate_path=str(path),
                )
            directory_prepared = True
            with open_owned_cache_directory(path.parent, root, create=True) as generation:
                if _index_exists(generation) and not force:
                    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                    with os.fdopen(os.open(INDEX_NAME, flags, dir_fd=generation), "rb") as stream:
                        if stream.read() != content:
                            msg = f"cached index generation does not match digest for {name}"
                            raise DamagedIndexGenerationError(msg)
                    _sync_generation_directory(generation)
                else:
                    _replace_index(generation, content, preserve=str(path) == preserve_path)
        except OSError as err:
            msg = f"unable to write cached index for {name}"
            raise IndexCacheError(msg) from err
        finally:
            if directory_prepared:
                with suppress(OSError), open_owned_cache_directory(alias_root, root) as alias:
                    os.rmdir(path.parent.name, dir_fd=alias)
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
        alias_root = _alias_cache_root(name, cache_root, registry_path)
        path = Path(cached_index_path)
        if not _is_owned_generation(path, alias_root):
            return
        try:
            with open_owned_cache_directory(alias_root, alias_root.parents[3]) as alias:
                _discard_generation(alias, path.parent.name)
        except FileNotFoundError:
            return
        except OSError as err:
            msg = f"unable to discard cached index generation for {name}"
            raise IndexCacheError(msg) from err


def _alias_cache_root(name: str, cache_root: str | None, registry_path: str | None) -> Path:
    try:
        require_index_name(name, field_name="Index alias")
        return registry_cache_root(cache_root, registry_path) / "indexes" / name
    except (OSError, RuntimeError, ValueError) as err:
        msg = "unable to resolve the managed index cache namespace"
        raise IndexCacheError(msg) from err


def _index_exists(directory: int) -> bool:
    try:
        mode = os.stat(INDEX_NAME, dir_fd=directory, follow_symlinks=False).st_mode
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(mode):
        msg = "managed cache index is not a regular file"
        raise UnsafeCachePathError(msg)
    return True


def _replace_index(directory: int, content: bytes, *, preserve: bool) -> None:
    name = temporary_artifact_name(INDEX_NAME)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    descriptor = os.open(name, flags, mode=0o600, dir_fd=directory)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            if stream.write(content) != len(content):
                msg = "temporary cache write did not include the full payload"
                raise OSError(msg)
            stream.flush()
            os.fsync(stream.fileno())
        _index_exists(directory)
        os.replace(name, INDEX_NAME, src_dir_fd=directory, dst_dir_fd=directory)
        try:
            _sync_generation_directory(directory)
        except OSError:
            if not preserve:
                with suppress(OSError):
                    os.unlink(INDEX_NAME, dir_fd=directory)
            raise
    finally:
        with suppress(OSError):
            os.unlink(name, dir_fd=directory)


def _sync_generation_directory(directory: int) -> None:
    os.fsync(directory)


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
    preserved = {candidate_path}
    if preserve_path is not None:
        preserved.add(preserve_path)
    try:
        with open_owned_cache_directory(alias_root, alias_root.parents[3]) as alias, os.scandir(alias) as children:
            for child in children:
                with suppress(OSError):
                    if child.is_dir(follow_symlinks=False) and _is_digest_directory(child.name):
                        if str(alias_root / child.name / INDEX_NAME) in preserved:
                            generation = _open_generation(alias, child.name)
                            try:
                                _discard_temporaries(generation)
                            finally:
                                os.close(generation)
                        else:
                            _discard_generation(alias, child.name)
                    else:
                        _discard_temporary(alias, child)
    except FileNotFoundError:
        return
    except OSError as err:
        msg = f"unable to recover index cache for {alias_root.name}"
        raise IndexCacheError(msg) from err


def _is_owned_generation(path: Path, alias_root: Path) -> bool:
    return path.name == INDEX_NAME and path.parent.parent == alias_root and _is_digest_directory(path.parent.name)


def _is_digest_directory(name: str) -> bool:
    return len(name) == SHA256_HEX_LENGTH and all(character in "0123456789abcdef" for character in name)


def _discard_generation(alias: int, name: str) -> None:
    generation = _open_generation(alias, name)
    try:
        has_index = _index_exists(generation)
        _discard_temporaries(generation)
        if has_index:
            os.unlink(INDEX_NAME, dir_fd=generation)
    finally:
        os.close(generation)
    os.rmdir(name, dir_fd=alias)


def _open_generation(alias: int, name: str) -> int:
    return os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=alias)


def _discard_temporaries(directory: int) -> None:
    with os.scandir(directory) as children:
        for child in children:
            with suppress(OSError):
                _discard_temporary(directory, child)


def _discard_temporary(directory: int, entry: os.DirEntry[str]) -> None:
    if is_temporary_artifact_name(INDEX_NAME, entry.name) and entry.is_file(follow_symlinks=False):
        os.unlink(entry.name, dir_fd=directory)
