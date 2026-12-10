"""Descriptor-relative access to the direct installer's journal and state."""

import os
import stat
from contextlib import ExitStack
from pathlib import Path
from uuid import uuid4

from ritebook.features.skill_installation.adapters.outbound.safe_filesystem import (
    entry_metadata,
    open_verified_directory,
    require_directory_identity,
    sync_directory_descriptor,
    write_complete_bytes,
)
from ritebook.features.skill_installation.application.errors import UnsafeInstallPathError


def read_regular_file(path: Path, *, private_journal: bool = False, sync_parent: bool = False) -> bytes | None:
    """Read a regular file, optionally confirming its directory entry before recovery finalizes."""
    with ExitStack() as stack:
        parent_fd = _existing_parent(path, stack)
        if parent_fd is None:
            return None
        metadata = entry_metadata(parent_fd, path.name)
        if metadata is None:
            return None
        _require_regular(metadata)
        flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
        with os.fdopen(os.open(path.name, flags, dir_fd=parent_fd), "rb") as file:
            opened = os.fstat(file.fileno())
            _require_regular(opened)
            if not os.path.samestat(metadata, opened):
                msg = "installation state changed while opening it"
                raise UnsafeInstallPathError(msg)
            if private_journal and (opened.st_uid != os.geteuid() or opened.st_mode & 0o077 or opened.st_nlink != 1):
                msg = "installation recovery requires an installer-owned private journal"
                raise UnsafeInstallPathError(msg)
            content = file.read()
        require_directory_identity(path.parent, parent_fd)
        if sync_parent:
            sync_directory_descriptor(parent_fd)
        return content


def write_regular_file(path: Path, content: bytes, *, private: bool) -> None:
    """Replace a complete regular file within its verified parent directory."""
    with open_verified_directory(path.parent, create=True, label="installation state directory") as parent_fd:
        temporary = f".ritebook-state-{uuid4().hex}.tmp"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        descriptor = os.open(temporary, flags, 0o600, dir_fd=parent_fd)
        try:
            with os.fdopen(descriptor, "wb") as file:
                write_complete_bytes(file, content)
                file.flush()
                if private:
                    os.fchmod(file.fileno(), 0o600)
                os.fsync(file.fileno())
            require_directory_identity(path.parent, parent_fd)
            metadata = entry_metadata(parent_fd, path.name)
            if metadata is not None:
                _require_regular(metadata)
            os.replace(temporary, path.name, src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
            sync_directory_descriptor(parent_fd)
        finally:
            if entry_metadata(parent_fd, temporary) is not None:
                os.unlink(temporary, dir_fd=parent_fd)


def create_state_backup(path: Path, content: bytes) -> None:
    """Create one journaled backup; preparing-state recovery may discard a partial copy."""
    with open_verified_directory(path.parent, create=True, label="installation backup directory") as parent_fd:
        descriptor = os.open(path.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent_fd)
        with os.fdopen(descriptor, "wb") as file:
            write_complete_bytes(file, content)
            file.flush()
            os.fsync(file.fileno())
        require_directory_identity(path.parent, parent_fd)
        sync_directory_descriptor(parent_fd)


def remove_state_entry(path: Path, *, empty_directory: bool = False) -> None:
    """Remove a regular file or an empty directory, preserving unknown contents."""
    with ExitStack() as stack:
        parent_fd = _existing_parent(path, stack)
        if parent_fd is None:
            return
        metadata = entry_metadata(parent_fd, path.name)
        if metadata is None:
            return
        require_directory_identity(path.parent, parent_fd)
        if empty_directory:
            os.rmdir(path.name, dir_fd=parent_fd)
        else:
            _require_regular(metadata)
            os.unlink(path.name, dir_fd=parent_fd)
        sync_directory_descriptor(parent_fd)


def _existing_parent(path: Path, stack: ExitStack) -> int | None:
    try:
        return stack.enter_context(
            open_verified_directory(path.parent, create=False, label="installation state directory")
        )
    except UnsafeInstallPathError as err:
        if isinstance(err.__cause__, FileNotFoundError):
            return None
        raise


def _require_regular(metadata: os.stat_result) -> None:
    if not stat.S_ISREG(metadata.st_mode):
        msg = "installation state must use regular files without symbolic links"
        raise UnsafeInstallPathError(msg)
