"""Descriptor-bound filesystem primitives for installation mutation boundaries."""

from __future__ import annotations

import errno
import hashlib
import os
import shutil
import stat
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

from ritebook.features.skill_installation.application.errors import (
    InstallationPersistenceError,
    UnsafeInstallPathError,
)

if TYPE_CHECKING:
    from collections.abc import Generator, Iterator
    from typing import BinaryIO


def absolute_path(path: Path) -> Path:
    """Return a lexical absolute path without resolving symlinks."""
    # Path.resolve() would follow symlinks before descriptor validation.
    return Path(os.path.abspath(path.expanduser()))  # noqa: PTH100


def directory_identity(path: Path, *, follow_symlinks: bool = False) -> tuple[int, int] | None:
    """Return the device and inode of an existing directory, never for a non-directory."""
    try:
        metadata = path.stat(follow_symlinks=follow_symlinks)
    except (FileNotFoundError, NotADirectoryError):
        return None
    return (metadata.st_dev, metadata.st_ino) if stat.S_ISDIR(metadata.st_mode) else None


def require_unprotected_install_target(path: Path) -> None:
    """Refuse to replace protected directories directly or through an ancestor."""
    try:
        actual = directory_identity(path)
        for label, protected in (
            ("filesystem root", Path(path.anchor)),
            ("the home directory", Path.home()),
            ("the current working directory", Path.cwd()),
        ):
            if path == protected or (
                actual is not None and actual == directory_identity(protected, follow_symlinks=True)
            ):
                msg = f"target {path} resolves to {label}"
                raise UnsafeInstallPathError(msg)
            if actual is not None and any(
                actual == directory_identity(parent, follow_symlinks=True)
                for parent in (*protected.parents, *protected.resolve().parents)
            ):
                msg = f"target {path} contains {label}"
                raise UnsafeInstallPathError(msg)
    except OSError as err:
        msg = "installation target cannot be checked against protected directories"
        raise UnsafeInstallPathError(msg) from err


def installation_backup_path(target: Path, identifier: str) -> Path:
    """Bind a bounded adjacent backup name to its target and operation identifier."""
    target_digest = hashlib.sha256(target.name.encode()).hexdigest()[:32]
    return target.with_name(f".ritebook-{identifier}-{target_digest}.previous")


def paths_overlap(first: Path, second: Path) -> bool:
    """Compare ancestry lexically and through shared existing filesystem entries."""
    if first.is_relative_to(second) or second.is_relative_to(first):
        return True
    first_anchors = tuple(_path_anchors(first))
    for identity, suffix in _path_anchors(second):
        for known_identity, known_suffix in first_anchors:
            if identity == known_identity and (
                suffix[: len(known_suffix)] == known_suffix or known_suffix[: len(suffix)] == suffix
            ):
                return True
    return False


def _path_anchors(path: Path) -> Iterator[tuple[tuple[int, int], tuple[str, ...]]]:
    # Compare unresolved suffixes exactly; only actual filesystem identity can
    # establish that distinct spellings name an existing common prefix.
    for prefix in (path, *path.parents):
        try:
            metadata = prefix.stat(follow_symlinks=False)
        except (FileNotFoundError, NotADirectoryError):
            continue
        yield (metadata.st_dev, metadata.st_ino), path.relative_to(prefix).parts


@contextmanager
def open_verified_directory(
    path: Path,
    *,
    create: bool,
    label: str,
) -> Generator[int]:
    """Open every directory component without following symlinks."""
    absolute = absolute_path(path)
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(absolute.anchor, flags)
        try:
            for part in absolute.parts[1:]:
                try:
                    child_descriptor = os.open(part, flags, dir_fd=descriptor)
                except FileNotFoundError:
                    if not create:
                        raise
                    os.mkdir(part, dir_fd=descriptor)
                    try:
                        sync_directory_descriptor(descriptor)
                    except OSError as err:
                        msg = f"directory creation for {label} is visible but its durability was not confirmed"
                        raise InstallationPersistenceError(msg) from err
                    child_descriptor = os.open(part, flags, dir_fd=descriptor)
                os.close(descriptor)
                descriptor = child_descriptor
        except BaseException:
            os.close(descriptor)
            raise
    except OSError as err:
        msg = f"{label} contains a symlink or is not a directory and cannot be used safely"
        raise UnsafeInstallPathError(msg) from err

    try:
        yield descriptor
    finally:
        os.close(descriptor)


def require_directory_identity(path: Path, descriptor: int) -> None:
    """Fail when a stable directory descriptor no longer matches its path."""
    with open_verified_directory(
        path,
        create=False,
        label=f"directory {path}",
    ) as current_descriptor:
        if not same_directory(descriptor, current_descriptor):
            msg = f"directory {path} changed and cannot be used safely"
            raise UnsafeInstallPathError(msg)


def same_directory(first_fd: int, second_fd: int) -> bool:
    """Return whether two descriptors refer to the same directory object."""
    first = os.fstat(first_fd)
    second = os.fstat(second_fd)
    return (first.st_dev, first.st_ino) == (second.st_dev, second.st_ino)


def entry_metadata(parent_fd: int, name: str) -> os.stat_result | None:
    """Inspect one child entry without following a symlink."""
    try:
        return os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    except FileNotFoundError:
        return None


def rename_entry(
    source_parent_fd: int,
    source_name: str,
    destination_parent_fd: int,
    destination_name: str,
) -> None:
    """Rename one entry relative to stable source and destination descriptors."""
    os.rename(
        source_name,
        destination_name,
        src_dir_fd=source_parent_fd,
        dst_dir_fd=destination_parent_fd,
    )


def remove_entry(parent_fd: int, name: str, metadata: os.stat_result) -> None:
    """Remove one inspected child without following it through a path lookup."""
    if stat.S_ISDIR(metadata.st_mode):
        shutil.rmtree(name, dir_fd=parent_fd)
        return
    os.unlink(name, dir_fd=parent_fd)


def sync_directory_descriptor(descriptor: int) -> None:
    """Synchronize one directory descriptor where the platform supports it."""
    try:
        os.fsync(descriptor)
    except OSError as err:
        if err.errno not in {errno.EINVAL, errno.ENOTSUP, errno.ENOSYS}:
            raise


def write_complete_bytes(file: BinaryIO, content: bytes) -> None:
    """Reject an incomplete generated-state write before publication."""
    if file.write(content) != len(content):
        msg = "incomplete generated-state write"
        raise OSError(errno.EIO, msg)


def remove_path(path: Path, *, missing_parent_ok: bool = True) -> None:
    """Remove one path through a verified parent descriptor without following links."""
    absolute = absolute_path(path)
    if absolute == Path(absolute.anchor):
        msg = f"refusing to remove filesystem root: {path}"
        raise UnsafeInstallPathError(msg)
    try:
        with open_verified_directory(
            absolute.parent,
            create=False,
            label=f"parent for {absolute}",
        ) as parent_fd:
            metadata = entry_metadata(parent_fd, absolute.name)
            if metadata is None:
                return
            require_directory_identity(absolute.parent, parent_fd)
            remove_entry(parent_fd, absolute.name, metadata)
            sync_directory_descriptor(parent_fd)
    except UnsafeInstallPathError as err:
        if missing_parent_ok and isinstance(err.__cause__, FileNotFoundError):
            return
        raise
